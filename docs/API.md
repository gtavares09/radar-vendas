# API e integrações

A API do Radar é a mesma que o painel usa. Tudo o que o painel faz, um sistema seu também faz.

- Documentação interativa: <http://localhost:3000/api/docs> (Swagger) e `/api/redoc`.
- Contrato versionado: [`frontend/src/lib/api/openapi.json`](../frontend/src/lib/api/openapi.json),
  gerado da própria API (`uv run python scripts/export_openapi.py`). Um teste falha se o arquivo
  ficar desatualizado, e a CI confere se os tipos do painel batem com ele.
- Versão: tudo fica em `/api/v1`. Campo novo pode aparecer a qualquer momento; remover ou mudar o
  significado de um campo só acontece numa `/api/v2`, com as duas convivendo por um tempo.

## Autenticação

| Quem | Como |
|---|---|
| Pessoas (painel) | `POST /api/v1/auth/login` devolve o token de sessão e grava um cookie `httpOnly`. |
| Sistemas (CRM, N8N, scripts) | Token de API, criado em **Integrações → Tokens de API** ou em `POST /api/v1/api-tokens`. Vai no cabeçalho `Authorization: Bearer rdr_…` (ou `X-API-Key`). |

Escopos dos tokens de API:

| Escopo | Pode |
|---|---|
| `ingest` | mandar conversas (`POST /api/v1/conversations`, `POST /api/v1/imports`) |
| `read` | ler conversas (sempre mascaradas), alertas, indicadores, playbooks e exportar CSV |

O token aparece uma vez, na criação; o Radar guarda só o hash. Token de API nunca recebe dado
pessoal em claro: o "revelar" do painel é só para pessoas autorizadas, e fica na auditoria.

Cada resposta traz só dados da empresa dona do token; o id de outra empresa responde 404.

## Erros, paginação e limites

- Erros sempre como `{"error": {"code": "...", "message": "...", "details": ...}}`, em português.
- Listas aceitam `limit` (até 200) e `offset` e devolvem `{"items", "total", "limit", "offset"}`.
- Limite de requisições por usuário ou token (`RADAR_RATE_LIMIT_PER_MINUTE`, padrão 240/min);
  passou, `429` com `Retry-After`.
- Cada resposta traz `X-Request-ID`, o mesmo do log da API.

## Principais endpoints

| Para quê | Endpoint |
|---|---|
| Enviar um export do WhatsApp (um ou vários) | `POST /api/v1/imports` (multipart, campo `files`) |
| Enviar uma conversa em JSON | `POST /api/v1/conversations` |
| Listar conversas | `GET /api/v1/conversations` (filtros: `seller_id`, `status`, `outcome`, `chance`, `suggested`, `external_id`…) |
| Ler uma conversa (mascarada) | `GET /api/v1/conversations/{id}` |
| Análise: nota, critérios, resumo, sugestão, alertas | `GET /api/v1/conversations/{id}/analysis` |
| Fila de alertas | `GET /api/v1/alerts` (filtros: `severity`, `status`, `type`, `seller_id`, `open_only`) |
| Revisar um alerta | `PATCH /api/v1/alerts/{id}` |
| Marcar a venda como ganha ou perdida | `PUT /api/v1/conversations/{id}/outcome` |
| Reabrir a venda / recusar a sugestão do Radar | `DELETE /api/v1/conversations/{id}/outcome`, `DELETE /api/v1/conversations/{id}/outcome-suggestion` |
| Insights da equipe (vendas, objeções, alertas) | `GET /api/v1/insights/team` |
| Buscar mensagens pelo sentido | `GET /api/v1/search?q=cliente achou caro` |
| Pergunte ao Radar (resposta com conversas citadas) | `POST /api/v1/search/ask` (`{"question": "...", "days": 90}`) |
| Visão geral e desempenho por vendedor | `GET /api/v1/overview`, `GET /api/v1/sellers/{id}/performance` |
| Exportar CSV | `GET /api/v1/reports/alerts.csv`, `GET /api/v1/reports/conversations.csv` |
| Direitos do titular (LGPD) | `POST /api/v1/privacy/subjects/search\|export\|delete` |
| Webhooks, canais de alerta, Cloud API | `/api/v1/integrations/...` |

### Enviar uma conversa em JSON

```bash
curl -X POST http://localhost:3000/api/v1/conversations \
  -H "Authorization: Bearer $RADAR_TOKEN" -H "Content-Type: application/json" \
  -d '{
    "external_id": "crm-4512",
    "seller_name": "Carla Mendes",
    "customer_name": "Cliente do CRM",
    "playbook": "consorcio",
    "messages": [
      {"sent_at": "2025-03-11T10:00:00", "sender": "cliente", "text": "Quanto fica a parcela?", "external_id": "m1"},
      {"sent_at": "2025-03-11T10:04:00", "sender": "vendedor", "text": "Te mando a simulação agora", "external_id": "m2"}
    ]
  }'
```

Reenviar com o mesmo `external_id` acrescenta só as mensagens novas (o `external_id` de cada
mensagem evita duplicata). Horário sem fuso vale o fuso da empresa.

### Resultado da venda (CRM → Radar)

Quando o negócio fecha ou é perdido no CRM, avise o Radar. Ache a conversa pelo `external_id`
que você usou ao enviá-la e marque o resultado (o token precisa dos escopos `read` e `ingest`):

```bash
ID=$(curl -s -H "Authorization: Bearer $RADAR_TOKEN" \
  "http://localhost:3000/api/v1/conversations?external_id=crm-4512" | jq -r '.items[0].id')

curl -X PUT "http://localhost:3000/api/v1/conversations/$ID/outcome" \
  -H "Authorization: Bearer $RADAR_TOKEN" -H "Content-Type: application/json" \
  -d '{"result": "perdida", "reason": "concorrente", "value": 80000, "closed_at": "2025-03-14T16:00:00"}'
```

`result` é `ganha` ou `perdida`; `reason` (só na perdida) é `preco`, `concorrente`, `sumiu`,
`desistiu`, `sem_perfil` ou `outro`; `value` é em reais; sem `closed_at`, vale a hora do envio.
Marcar de novo substitui o resultado, e `DELETE …/outcome` volta a venda para "em aberto". Na
conversa, `outcome_suggestion` traz o resultado que o Radar acha que aconteceu (ainda não
confirmado) e `chance` a chance de fechar da venda em aberto (`alta`, `media`, `baixa`); os
motivos e o trecho da sugestão estão em `GET …/analysis` (`chance`, `outcome_suggestion`).

### Exportar para planilha

```bash
curl -H "Authorization: Bearer $RADAR_TOKEN" -o alertas.csv \
  "http://localhost:3000/api/v1/reports/alerts.csv?severity=critico&open_only=true"
```

O CSV usa ponto e vírgula e BOM UTF-8 (abre direto no Excel em português). Células que começam
com `=`, `+`, `-` ou `@` ganham um apóstrofo, para nenhuma "fórmula" escrita numa conversa rodar
na planilha. Cada exportação fica na trilha de auditoria.

## Webhooks de saída

Cadastre em **Integrações → Webhooks** (ou `POST /api/v1/integrations/webhooks`). O segredo da
assinatura aparece uma vez; dá para gerar outro a qualquer momento.

| Evento | Quando |
|---|---|
| `alerta.criado` | um alerta novo apareceu numa conversa (reanalisar não repete os que já existiam) |
| `analise.concluida` | uma conversa foi analisada ou reanalisada |
| `venda.resultado` | alguém marcou a venda como ganha ou perdida, ou reabriu a venda (`dados.venda`: `resultado`, `quando`, `valor`, `motivo`, `origem`, `marcado_por`) |
| `ping` | botão "Testar" |

Cada evento é um `POST` em JSON com estes cabeçalhos:

```
Content-Type: application/json; charset=utf-8
X-Radar-Event: alerta.criado
X-Radar-Delivery: 6f0e…            (id da entrega; repetido nas retentativas)
X-Radar-Timestamp: 1763500000
X-Radar-Signature: sha256=<hex de HMAC-SHA256(segredo, "<timestamp>.<corpo cru>")>
```

Exemplo de corpo (`alerta.criado`):

```json
{
  "id": "0d3c…",
  "evento": "alerta.criado",
  "criado_em": "2026-11-19T15:29:10+00:00",
  "empresa": "b1f2…",
  "dados": {
    "alerta": {
      "id": "…", "tipo": "promessa_indevida", "rotulo": "Promessa indevida",
      "categoria": "risco", "severidade": "critico", "mensagem": 1,
      "evidencia": "Contemplação garantida", "explicacao": "…", "camadas": ["llm", "regra"]
    },
    "conversa": {
      "id": "…", "cliente": "Cliente 7F3A", "vendedor": {"id": "…", "nome": "Carla Mendes"},
      "origem": "whatsapp_export", "playbook": "consorcio", "nota": 35,
      "alertas_abertos": 3, "severidade_maxima": "critico",
      "resultado": null, "chance": "media",
      "url": "http://localhost:3000/conversas/…"
    }
  }
}
```

Só vai texto mascarado e o pseudônimo do cliente. Mesmo assim, cada campo de texto passa de novo
pela trava de dados pessoais antes de sair; o que tiver CPF, telefone ou e-mail em claro é
trocado por um aviso.

### Conferindo a assinatura

Use o **corpo cru** (os bytes recebidos), não o JSON já interpretado, e recuse timestamp com mais
de 5 minutos de diferença.

```python
import hashlib, hmac, time


def radar_valido(segredo: str, timestamp: str, corpo: bytes, assinatura: str) -> bool:
    if abs(time.time() - int(timestamp)) > 300:
        return False
    esperado = hmac.new(segredo.encode(), f"{timestamp}.".encode() + corpo, hashlib.sha256)
    return hmac.compare_digest("sha256=" + esperado.hexdigest(), assinatura)
```

```js
const crypto = require("crypto");
function radarValido(segredo, timestamp, corpoBuffer, assinatura) {
  if (Math.abs(Date.now() / 1000 - Number(timestamp)) > 300) return false;
  const esperado = "sha256=" + crypto.createHmac("sha256", segredo)
    .update(timestamp + ".").update(corpoBuffer).digest("hex");
  return assinatura.length === esperado.length &&
    crypto.timingSafeEqual(Buffer.from(assinatura), Buffer.from(esperado));
}
```

### Entregas e retentativas

Resposta `2xx` conta como entregue. Qualquer outra coisa (ou 10 s sem resposta) agenda nova
tentativa em 30 s, 2 min, 10 min, 1 h e 6 h; depois disso a entrega fica como `falhou` e pode ser
reenviada pelo painel (`POST /api/v1/integrations/deliveries/{id}/resend`). O Radar não segue
redirecionamento. Use `X-Radar-Delivery` para ignorar repetição do mesmo evento.

Endereços da rede interna (`localhost`, `10.x`, `192.168.x`, metadados de nuvem) são recusados
para evitar SSRF. Para um N8N na mesma máquina ou no mesmo Compose, ligue
`RADAR_WEBHOOK_ALLOW_PRIVATE_HOSTS=true`. Em produção o endereço precisa ser `https://`.

## Avisos de alerta (e-mail e Telegram)

Em **Integrações → Avisos de alerta**, cadastre e-mails ou o `chat_id` de um grupo do Telegram e a
severidade mínima (padrão: só críticos). Cada conversa analisada com alertas novos gera um aviso
com o tipo, o trecho mascarado e o link do painel. O servidor precisa de `RADAR_SMTP_HOST` (e-mail)
ou `RADAR_TELEGRAM_BOT_TOKEN` (bot criado no @BotFather) no `.env`; o painel mostra o que falta e o
botão "Testar" manda um aviso na hora. Para testar e-mail sem servidor: `docker compose --profile
mail up -d`, `RADAR_SMTP_HOST=mailpit`, `RADAR_SMTP_PORT=1025`, `RADAR_SMTP_STARTTLS=false`, e a
caixa fica em <http://localhost:8025>.

### Resumo da semana

Cada canal pode receber também o **resumo semanal**: toda segunda, às 8h no fuso da empresa, o
resumo da semana que acabou (segunda a domingo), com os destaques dos insights, a nota média da
equipe e a da semana anterior, as vendas ganhas e perdidas, a melhor nota e quem pede atenção, e o
que pede ação agora: alertas críticos em aberto, clientes esperando resposta, vendas com chance
alta paradas há mais de 2 dias e resultados de venda para confirmar, cada um com o link do painel.
Semana sem movimento não gera mensagem. Para um canal que só recebe o resumo, escolha "Nenhum" em
alertas (`min_severity: "nenhum"`).

| Para quê | Endpoint |
|---|---|
| Ligar ou desligar o resumo no canal | `POST`/`PATCH /api/v1/integrations/channels` com `weekly_digest` |
| Ver o resumo da última semana | `GET /api/v1/integrations/digest/preview` |
| Mandar o resumo agora para um canal | `POST /api/v1/integrations/channels/{id}/digest` |

O resumo leva só texto mascarado e o pseudônimo do cliente (o trecho dos alertas não entra). A
tarefa `resumo_semanal` do agendador confere a cada 15 minutos quem está na hora; um canal criado
depois das 8h de segunda recebe o primeiro resumo na segunda seguinte.

## N8N

[`integrations/n8n/`](../integrations/n8n) tem dois workflows prontos para importar
(*Workflows → Import from File*):

| Workflow | O que faz |
|---|---|
| `radar-alerta-critico.json` | recebe os eventos do Radar, confere a assinatura e manda os alertas críticos para o canal da equipe (Slack, Discord, Google Chat: qualquer webhook de entrada) |
| `crm-para-radar.json` | recebe uma conversa do seu CRM, converte para o formato do Radar e manda para análise |

Com `docker compose --profile n8n up -d`, o N8N sobe em <http://localhost:5678> já com
`RADAR_URL`, `RADAR_WEBHOOK_SECRET`, `RADAR_TOKEN` e `CANAL_DA_EQUIPE_URL` vindos do `.env` e com
o módulo `crypto` liberado para a verificação. No Radar, cadastre o webhook
`http://n8n:5678/webhook/radar-de-vendas` com `RADAR_WEBHOOK_ALLOW_PRIVATE_HOSTS=true`.

## WhatsApp oficial (Cloud API) em modo espelho

Para quem já usa a API oficial da Meta. O Radar só lê: não envia nem marca nada como lido.

1. No `.env`: `RADAR_WHATSAPP_CLOUD_VERIFY_TOKEN` (um texto que você inventa),
   `RADAR_WHATSAPP_CLOUD_APP_SECRET` (a "chave secreta do app" da Meta) e, para os áudios,
   `RADAR_WHATSAPP_CLOUD_ACCESS_TOKEN`.
2. Na Meta (App → WhatsApp → Configuração), endereço de callback
   `https://<seu domínio>/api/v1/integrations/whatsapp-cloud/webhook`, o mesmo token de
   verificação, e assine os campos `messages` e `smb_message_echoes`.
3. Em **Integrações → WhatsApp oficial**, ligue cada `phone_number_id` ao vendedor que usa o número.

Chegam as mensagens dos clientes e, com o número em coexistência com o app WhatsApp Business, as
que o vendedor manda pelo app. Mensagens enviadas por outra ferramenta via API não chegam como eco
(a Meta só manda o status delas, sem o texto). Cada evento precisa da assinatura
`X-Hub-Signature-256` válida; sem ela, `401`. Como no WhatsApp conectado por QR, a análise roda
depois de uma pausa na conversa, e o telefone do cliente não fica em claro na chave da conversa.

O caminho sem cadastro na Meta (conectar por QR code, via Evolution API) está no
[README](../README.md#whatsapp-ao-vivo-conectar-por-qr-code).
