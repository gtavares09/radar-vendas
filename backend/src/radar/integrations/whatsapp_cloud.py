"""WhatsApp Cloud API (oficial da Meta) em modo espelho: o Radar só lê.

A Meta entrega por webhook as mensagens que o cliente manda (campo ``messages``) e, com o número
em coexistência com o app WhatsApp Business, as que o vendedor manda pelo app
(``smb_message_echoes``). Cada número (``phone_number_id``) é ligado a um vendedor no painel; cada
contato vira a conversa daquele vendedor com ele. Como no WhatsApp conectado pela Evolution, a
conversa fica ``aguardando`` e é analisada depois de uma pausa.

Segurança: a Meta assina cada evento com a "chave secreta do app" (``X-Hub-Signature-256``);
evento sem assinatura válida é recusado. A verificação do endereço (GET) confere o token que você
combinou com a Meta. O telefone do cliente não fica em claro: a chave da conversa usa o HMAC dele.

Limitação: mensagens enviadas por outra ferramenta via API não chegam como eco (a Meta só manda o
status delas, sem o texto), então só os dois lados das conversas feitas no app aparecem completos.
"""

from __future__ import annotations

import hashlib
import hmac
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import select

from radar.config import Settings
from radar.db.base import utcnow
from radar.db.models import Message, Seller, Tenant, WhatsAppCloudNumber
from radar.db.session import session_scope
from radar.ingest import ParticipantInfo
from radar.logs import get_logger
from radar.privacy.crypto import subject_hash
from radar.services.ingestion import IncomingMessage, ingest_conversation, relative_to_data
from radar.taxonomy import ConversationStatus, ImportSource, MessageKind, SenderRole
from radar.taxonomy import TranscriptionStatus as TS

log = get_logger(__name__)

_KINDS: dict[str, MessageKind] = {
    "text": MessageKind.TEXTO,
    "audio": MessageKind.AUDIO,
    "image": MessageKind.IMAGEM,
    "video": MessageKind.VIDEO,
    "document": MessageKind.DOCUMENTO,
    "sticker": MessageKind.FIGURINHA,
    "contacts": MessageKind.CONTATO,
    "location": MessageKind.LOCALIZACAO,
    "button": MessageKind.TEXTO,
    "interactive": MessageKind.TEXTO,
}

#: Transporte HTTP para baixar áudio (testes trocam por um ``httpx.MockTransport``).
_transport: httpx.BaseTransport | None = None


def set_transport(transport: httpx.BaseTransport | None) -> None:
    global _transport
    _transport = transport


# ---------------------------------------------------------------- verificação
def challenge_response(params: Mapping[str, str], settings: Settings) -> str | None:
    """Resposta à verificação do endereço (``hub.challenge``) ou ``None`` se o token não bate."""
    expected = settings.whatsapp_cloud_verify_token
    if expected is None or params.get("hub.mode") != "subscribe":
        return None
    token = params.get("hub.verify_token", "")
    if not hmac.compare_digest(token.encode(), expected.get_secret_value().encode()):
        return None
    return params.get("hub.challenge", "")


def valid_signature(body: bytes, header: str | None, settings: Settings) -> bool:
    secret = settings.whatsapp_cloud_app_secret
    if secret is None or not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(secret.get_secret_value().encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(header.removeprefix("sha256="), expected)


# ---------------------------------------------------------------- leitura do payload
def content_of(message: Mapping[str, Any]) -> tuple[MessageKind, str, str | None] | None:
    """``(tipo, texto, id da mídia)`` de uma mensagem da Cloud API; ``None`` para reação e afins."""
    kind_name = str(message.get("type") or "")
    if kind_name not in _KINDS:
        return None
    kind = _KINDS[kind_name]
    body = message.get(kind_name)
    body = body if isinstance(body, dict) else {}
    if kind_name == "text":
        return kind, str(body.get("body") or ""), None
    if kind_name == "button":
        return kind, str(body.get("text") or ""), None
    if kind_name == "interactive":
        reply = body.get("button_reply") or body.get("list_reply") or {}
        return kind, str(reply.get("title") or "") if isinstance(reply, dict) else "", None
    caption = str(body.get("caption") or "")
    media_id = str(body.get("id") or "") or None
    return kind, caption, media_id


def timestamp_of(value: Any) -> datetime:
    try:
        seconds = int(str(value))
    except (TypeError, ValueError):
        return utcnow()
    return datetime.fromtimestamp(seconds, UTC) if seconds > 0 else utcnow()


def conversation_key(number_id: uuid.UUID, contact_hash: str) -> str:
    return f"wac:{number_id.hex}:{contact_hash[:48]}"


def _items(body: Mapping[str, Any]) -> list[tuple[str, Mapping[str, Any], bool, str]]:
    """``(phone_number_id, mensagem, do vendedor?, telefone do contato)`` de cada mensagem."""
    found: list[tuple[str, Mapping[str, Any], bool, str]] = []
    for entry in body.get("entry") or []:
        if not isinstance(entry, dict):
            continue
        for change in entry.get("changes") or []:
            if not isinstance(change, dict) or not isinstance(change.get("value"), dict):
                continue
            field, value = str(change.get("field") or ""), change["value"]
            metadata = value.get("metadata") if isinstance(value.get("metadata"), dict) else {}
            number = str(metadata.get("phone_number_id") or "")
            if field == "messages":
                for message in value.get("messages") or []:
                    if isinstance(message, dict) and message.get("from"):
                        found.append((number, message, False, f"+{message['from']}"))
            elif field == "smb_message_echoes":
                for message in value.get("message_echoes") or []:
                    if isinstance(message, dict) and message.get("to"):
                        found.append((number, message, True, f"+{message['to']}"))
    return found


# ---------------------------------------------------------------- gravação
def handle_payload(body: Mapping[str, Any], settings: Settings) -> list[str]:
    """Grava as mensagens do evento. Devolve o que aconteceu com cada uma (log e testes)."""
    from radar.worker.jobs import enqueue_prepare

    outcomes: list[str] = []
    prepared: set[tuple[uuid.UUID, uuid.UUID]] = set()
    for number_id, message, from_me, contact in _items(body):
        content = content_of(message)
        message_id = str(message.get("id") or "")
        if content is None or not message_id:
            outcomes.append("ignorada:tipo")
            continue
        with session_scope() as db:
            number = db.scalar(
                select(WhatsAppCloudNumber).where(
                    WhatsAppCloudNumber.phone_number_id == number_id,
                    WhatsAppCloudNumber.is_active.is_(True),
                )
            )
            if number is None:
                outcomes.append("ignorada:numero_desconhecido")
                continue
            tenant_id, seller_id, row_id = number.tenant_id, number.seller_id, number.id
            number.last_event_at = utcnow()
        outcome, conversation_id = _store(
            tenant_id, seller_id, row_id, content, message, message_id, from_me, contact, settings
        )
        outcomes.append(outcome)
        if conversation_id is not None:
            prepared.add((conversation_id, tenant_id))
    for conversation_id, tenant_id in prepared:
        enqueue_prepare(conversation_id, tenant_id)
    return outcomes


def _store(
    tenant_id: uuid.UUID,
    seller_id: uuid.UUID,
    number_row_id: uuid.UUID,
    content: tuple[MessageKind, str, str | None],
    message: Mapping[str, Any],
    message_id: str,
    from_me: bool,
    contact: str,
    settings: Settings,
) -> tuple[str, uuid.UUID | None]:
    kind, text, media_id = content
    with session_scope(tenant_id) as db:
        tenant = db.get(Tenant, tenant_id)
        seller = db.get(Seller, seller_id)
        if tenant is None or seller is None:
            return "ignorada:vendedor_removido", None
        contact_hash = subject_hash(tenant.id, contact)
        seller_author = seller.display_name
        customer_author = contact if contact != seller_author else f"{contact} (cliente)"
        participants = {
            seller_author: ParticipantInfo(
                seller_author, SenderRole.VENDEDOR, seller.id, "alta", "WhatsApp Cloud API"
            ),
            customer_author: ParticipantInfo(
                customer_author, SenderRole.CLIENTE, None, "alta", "WhatsApp Cloud API"
            ),
        }
        result = ingest_conversation(
            db,
            tenant=tenant,
            source=ImportSource.WHATSAPP_CLOUD,
            participants=participants,
            messages=[
                IncomingMessage(
                    sent_at=timestamp_of(message.get("timestamp")),
                    author=seller_author if from_me else customer_author,
                    text=text.strip(),
                    kind=kind,
                    external_id=message_id,
                )
            ],
            external_id=conversation_key(number_row_id, contact_hash),
        )
        if not result.new_messages:
            return "repetida", None
        row = result.new_messages[0]
        if kind is MessageKind.AUDIO:
            _store_audio(row, media_id, settings)
        result.conversation.status = ConversationStatus.AGUARDANDO
        return "gravada", result.conversation.id


def _store_audio(row: Message, media_id: str | None, settings: Settings) -> None:
    """Baixa o áudio pela Graph API (o link expira) para transcrever na análise."""
    row.transcription_status = TS.IGNORADA
    token = settings.whatsapp_cloud_access_token
    if not media_id or token is None:
        return
    headers = {"Authorization": f"Bearer {token.get_secret_value()}"}
    base = settings.whatsapp_cloud_graph_url.rstrip("/")
    try:
        with httpx.Client(timeout=30, transport=_transport, follow_redirects=True) as client:
            info = client.get(f"{base}/{media_id}", headers=headers)
            info.raise_for_status()
            url = str(info.json().get("url") or "")
            mimetype = str(info.json().get("mime_type") or "")
            if not url:
                return
            audio = client.get(url, headers=headers)
            audio.raise_for_status()
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("whatsapp_cloud_audio_nao_baixado", message_id=str(row.id), erro=str(exc))
        return
    ext = (
        "ogg" if "ogg" in mimetype or "opus" in mimetype else "m4a" if "mp4" in mimetype else "bin"
    )
    destination = (
        settings.media_dir
        / str(row.tenant_id)
        / str(row.conversation_id)
        / f"{uuid.uuid4().hex}.{ext}"
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(audio.content)
    row.media_path = relative_to_data(destination, settings)
    row.transcription_status = TS.PENDENTE


def phone_tail(display: str) -> str:
    digits = "".join(ch for ch in display if ch.isdigit())
    return digits[-4:]


def numbers_for(rows: Sequence[WhatsAppCloudNumber]) -> list[dict[str, Any]]:
    return [
        {
            "id": row.id,
            "phone_number_id": row.phone_number_id,
            "seller_id": row.seller_id,
            "seller_name": row.seller.display_name if row.seller else "",
            "phone_tail": row.phone_tail,
            "is_active": row.is_active,
            "last_event_at": row.last_event_at,
        }
        for row in rows
    ]
