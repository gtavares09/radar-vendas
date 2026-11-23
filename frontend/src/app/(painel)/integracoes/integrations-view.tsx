"use client";

import { CalendarClock, Copy, Eye, Send, Trash2 } from "lucide-react";
import { type FormEvent, type ReactNode, useState } from "react";
import useSWR from "swr";

import { Button, Empty, ErrorNote, FIELD, Loading, PageTitle, Panel, SectionTitle, SelectField } from "@/components/ui";
import { api, type Schemas, unwrap, unwrapEmpty } from "@/lib/api/client";
import { can, useMe, useSellers } from "@/lib/api/hooks";
import { formatDateTime, severityLabel } from "@/lib/format";

const options = { revalidateOnFocus: false };
const LABEL = "flex flex-col gap-1 text-[0.8rem] font-medium text-grafite";

type Notice = { kind: "ok" | "erro"; text: string } | null;

function message(exc: unknown, fallback: string): string {
  return exc instanceof Error ? exc.message : fallback;
}

function NoticeLine({ notice }: { notice: Notice }) {
  if (!notice) return null;
  return (
    <p role={notice.kind === "erro" ? "alert" : "status"} className={`text-sm ${notice.kind === "erro" ? "text-critico" : "text-ok"}`}>
      {notice.text}
    </p>
  );
}

/** Segredo ou token que só aparece uma vez: mostra com botão de copiar e o aviso. */
function OneTimeSecret({ label, value, onClose }: { label: string; value: string; onClose: () => void }) {
  const [copied, setCopied] = useState(false);
  return (
    <div role="status" className="rounded-lg border border-atencao/40 bg-atencao-marca/40 p-4 text-sm">
      <p className="font-semibold">{label}: copie agora, ele não aparece de novo.</p>
      <div className="mt-2 flex flex-wrap items-center gap-2">
        <code className="max-w-full overflow-x-auto rounded bg-folha px-2 py-1 font-mono text-xs break-all">{value}</code>
        <Button
          variant="quiet"
          onClick={async () => {
            await navigator.clipboard?.writeText(value);
            setCopied(true);
          }}
        >
          <Copy aria-hidden size={15} /> {copied ? "Copiado" : "Copiar"}
        </Button>
        <Button variant="quiet" onClick={onClose}>
          Já guardei
        </Button>
      </div>
    </div>
  );
}

function StatusChip({ ok, children }: { ok: boolean; children: ReactNode }) {
  return (
    <span className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-semibold ${ok ? "bg-ok/15 text-ok" : "bg-linha text-grafite"}`}>
      <span aria-hidden className={`size-1.5 rounded-full ${ok ? "bg-ok" : "bg-grafite"}`} />
      {children}
    </span>
  );
}

export function IntegrationsView() {
  const { data: me } = useMe();
  const allowed = can(me, "configurar");
  const status = useSWR(allowed ? "integrations-status" : null, () => unwrap(api.GET("/api/v1/integrations/status")), options);
  if (me && !allowed) return <ErrorNote error={new Error("Só a administração gerencia as integrações.")} />;
  if (status.error) return <ErrorNote error={status.error} />;
  if (!status.data) return <Loading />;
  const s = status.data;
  return (
    <>
      <PageTitle
        title="Integrações"
        lead="Avisos de alerta por e-mail e Telegram, eventos assinados para N8N e CRMs, tokens de API e o WhatsApp oficial (Cloud API). Tudo que sai daqui leva só texto mascarado."
      />
      <div className="mb-6 flex flex-wrap gap-2" aria-label="O que está configurado no servidor">
        <StatusChip ok={s.email}>E-mail {s.email ? "configurado" : "sem RADAR_SMTP_HOST"}</StatusChip>
        <StatusChip ok={s.telegram}>Telegram {s.telegram ? "configurado" : "sem RADAR_TELEGRAM_BOT_TOKEN"}</StatusChip>
        <StatusChip ok={s.whatsapp_cloud}>WhatsApp Cloud API {s.whatsapp_cloud ? "configurada" : "não configurada"}</StatusChip>
      </div>
      <div className="space-y-10">
        <Channels />
        <Webhooks events={s.events} privateHosts={s.webhook_private_hosts} />
        <Tokens />
        <CloudNumbers configured={s.whatsapp_cloud} />
      </div>
    </>
  );
}

// ---------------------------------------------------------------- canais de alerta
function Channels() {
  const channels = useSWR("channels", () => unwrap(api.GET("/api/v1/integrations/channels")), options);
  const [kind, setKind] = useState<"email" | "telegram">("email");
  const [target, setTarget] = useState("");
  const [severity, setSeverity] = useState<"critico" | "atencao" | "info" | "nenhum">("critico");
  const [weekly, setWeekly] = useState(true);
  const [notice, setNotice] = useState<Notice>(null);
  const [pending, setPending] = useState(false);
  const [preview, setPreview] = useState<Schemas["DigestPreviewOut"] | null>(null);

  async function create(event: FormEvent) {
    event.preventDefault();
    setPending(true);
    setNotice(null);
    try {
      await unwrap(
        api.POST("/api/v1/integrations/channels", {
          body: { kind, target, min_severity: severity, weekly_digest: weekly },
        }),
      );
      setTarget("");
      await channels.mutate();
      setNotice({ kind: "ok", text: "Canal criado. Use “Testar” para conferir." });
    } catch (exc) {
      setNotice({ kind: "erro", text: message(exc, "Não foi possível criar o canal.") });
    } finally {
      setPending(false);
    }
  }

  async function test(channel: Schemas["ChannelOut"]) {
    setNotice(null);
    try {
      const result = await unwrap(
        api.POST("/api/v1/integrations/channels/{channel_id}/test", { params: { path: { channel_id: channel.id } } }),
      );
      setNotice({ kind: result.ok ? "ok" : "erro", text: result.detail ?? "" });
      await channels.mutate();
    } catch (exc) {
      setNotice({ kind: "erro", text: message(exc, "O teste falhou.") });
    }
  }

  async function toggle(channel: Schemas["ChannelOut"]) {
    await unwrap(
      api.PATCH("/api/v1/integrations/channels/{channel_id}", {
        params: { path: { channel_id: channel.id } },
        body: { is_active: !channel.is_active },
      }),
    );
    await channels.mutate();
  }

  async function toggleDigest(channel: Schemas["ChannelOut"]) {
    await unwrap(
      api.PATCH("/api/v1/integrations/channels/{channel_id}", {
        params: { path: { channel_id: channel.id } },
        body: { weekly_digest: !channel.weekly_digest },
      }),
    );
    await channels.mutate();
  }

  async function sendDigest(channel: Schemas["ChannelOut"]) {
    setNotice(null);
    try {
      const result = await unwrap(
        api.POST("/api/v1/integrations/channels/{channel_id}/digest", { params: { path: { channel_id: channel.id } } }),
      );
      setNotice({ kind: result.ok ? "ok" : "erro", text: result.detail ?? "" });
      await channels.mutate();
    } catch (exc) {
      setNotice({ kind: "erro", text: message(exc, "O envio do resumo falhou.") });
    }
  }

  async function showPreview() {
    if (preview) {
      setPreview(null);
      return;
    }
    setNotice(null);
    try {
      setPreview(await unwrap(api.GET("/api/v1/integrations/digest/preview")));
    } catch (exc) {
      setNotice({ kind: "erro", text: message(exc, "Não foi possível montar a prévia.") });
    }
  }

  async function remove(channel: Schemas["ChannelOut"]) {
    if (!window.confirm(`Excluir o canal ${channel.name}?`)) return;
    await unwrapEmpty(api.DELETE("/api/v1/integrations/channels/{channel_id}", { params: { path: { channel_id: channel.id } } }));
    await channels.mutate();
  }

  return (
    <section aria-labelledby="canais">
      <SectionTitle
        id="canais"
        aside={
          <Button variant="quiet" onClick={showPreview} aria-expanded={Boolean(preview)}>
            <Eye aria-hidden size={15} /> {preview ? "Fechar a prévia" : "Ver o resumo da semana"}
          </Button>
        }
      >
        Avisos de alerta e resumo semanal
      </SectionTitle>
      <Panel className="space-y-4 p-5">
        <p className="text-sm text-grafite">
          Um aviso por conversa analisada, com os alertas novos a partir da severidade escolhida, o trecho mascarado e o
          link para o painel. Com o resumo semanal ligado, o canal recebe toda segunda, às 8h, o resumo da semana
          anterior: destaques, vendas, nota da equipe e o que pede ação (alertas críticos, clientes esperando, vendas
          com chance alta paradas).
        </p>
        {preview ? (
          <div className="rounded-lg border border-linha bg-papel/60 p-4" aria-label="Prévia do resumo semanal">
            {preview.subject ? <p className="text-sm font-semibold">{preview.subject}</p> : null}
            <pre className="mt-2 font-sans text-sm leading-relaxed whitespace-pre-wrap text-tinta-suave">{preview.body}</pre>
          </div>
        ) : null}
        {channels.error ? <ErrorNote error={channels.error} /> : null}
        {channels.data?.length ? (
          <ul className="divide-y divide-linha rounded-lg border border-linha">
            {channels.data.map((channel) => (
              <li key={channel.id} className="flex flex-wrap items-center gap-x-4 gap-y-2 px-4 py-3 text-sm">
                <div className="min-w-60 flex-1">
                  <p className="font-semibold">
                    {channel.kind === "email" ? "E-mail" : "Telegram"} · {channel.target}
                  </p>
                  <p className="text-xs text-grafite">
                    {channel.min_severity === "nenhum"
                      ? "Sem avisos de alerta"
                      : `Alertas a partir de ${severityLabel(channel.min_severity).toLowerCase()}`}
                    {channel.weekly_digest ? " · resumo toda segunda, 8h" : ""}
                    {channel.last_sent_at ? ` · último envio em ${formatDateTime(channel.last_sent_at)}` : ""}
                    {channel.is_active ? "" : " · pausado"}
                  </p>
                  {channel.last_error ? <p className="text-xs text-critico">Último erro: {channel.last_error}</p> : null}
                </div>
                <Button variant="quiet" onClick={() => test(channel)}>
                  <Send aria-hidden size={15} /> Testar
                </Button>
                <Button variant="quiet" onClick={() => toggleDigest(channel)} aria-pressed={channel.weekly_digest}>
                  <CalendarClock aria-hidden size={15} /> {channel.weekly_digest ? "Tirar o resumo" : "Receber o resumo"}
                </Button>
                {channel.weekly_digest ? (
                  <Button variant="quiet" onClick={() => sendDigest(channel)}>
                    Enviar resumo agora
                  </Button>
                ) : null}
                <Button variant="quiet" onClick={() => toggle(channel)}>
                  {channel.is_active ? "Pausar" : "Retomar"}
                </Button>
                <Button variant="quiet" aria-label={`Excluir ${channel.name}`} onClick={() => remove(channel)}>
                  <Trash2 aria-hidden size={15} />
                </Button>
              </li>
            ))}
          </ul>
        ) : null}
        <form onSubmit={create} className="flex flex-wrap items-end gap-3">
          <SelectField label="Canal" value={kind} onChange={(e) => setKind(e.target.value as "email" | "telegram")}>
            <option value="email">E-mail</option>
            <option value="telegram">Telegram</option>
          </SelectField>
          <label className={LABEL}>
            {kind === "email" ? "E-mails (separados por vírgula)" : "chat_id do Telegram"}
            <input
              required
              value={target}
              onChange={(e) => setTarget(e.target.value)}
              placeholder={kind === "email" ? "gestao@empresa.com.br" : "-1001234567890"}
              className={`w-72 max-w-full ${FIELD}`}
            />
          </label>
          <SelectField label="Alertas" value={severity} onChange={(e) => setSeverity(e.target.value as typeof severity)}>
            <option value="critico">Só críticos</option>
            <option value="atencao">A partir de atenção</option>
            <option value="info">Todos</option>
            <option value="nenhum">Nenhum (só o resumo)</option>
          </SelectField>
          <label className="flex items-center gap-2 pb-2 text-sm">
            <input type="checkbox" checked={weekly} onChange={(e) => setWeekly(e.target.checked)} />
            Resumo toda segunda
          </label>
          <Button type="submit" variant="primary" disabled={pending}>
            Adicionar canal
          </Button>
        </form>
        <NoticeLine notice={notice} />
      </Panel>
    </section>
  );
}

// ---------------------------------------------------------------- webhooks
function Deliveries({ endpointId }: { endpointId: string }) {
  const deliveries = useSWR(["deliveries", endpointId], () =>
    unwrap(
      api.GET("/api/v1/integrations/webhooks/{endpoint_id}/deliveries", {
        params: { path: { endpoint_id: endpointId }, query: { limit: 10 } },
      }),
    ),
  options);
  if (!deliveries.data) return <p className="text-xs text-grafite">Carregando entregas…</p>;
  if (!deliveries.data.length) return <p className="text-xs text-grafite">Nenhuma entrega ainda.</p>;
  return (
    <table className="mt-2 w-full text-left text-xs">
      <thead className="text-grafite">
        <tr>
          <th className="py-1 pr-3 font-medium">Quando</th>
          <th className="py-1 pr-3 font-medium">Evento</th>
          <th className="py-1 pr-3 font-medium">Resultado</th>
          <th className="py-1 font-medium">
            <span className="sr-only">Ações</span>
          </th>
        </tr>
      </thead>
      <tbody>
        {deliveries.data.map((d) => (
          <tr key={d.id} className="border-t border-linha">
            <td className="numeros py-1 pr-3">{formatDateTime(d.created_at)}</td>
            <td className="py-1 pr-3 font-mono">{d.event}</td>
            <td className={`py-1 pr-3 ${d.status === "falhou" ? "text-critico" : d.status === "entregue" ? "text-ok" : ""}`}>
              {d.status}
              {d.attempts > 1 ? ` (${d.attempts} tentativas)` : ""}
              {d.error ? ` · ${d.error}` : ""}
            </td>
            <td className="py-1 text-right">
              {d.status === "falhou" ? (
                <button
                  type="button"
                  className="font-semibold text-tinta underline"
                  onClick={async () => {
                    await unwrap(api.POST("/api/v1/integrations/deliveries/{delivery_id}/resend", { params: { path: { delivery_id: d.id } } }));
                    await deliveries.mutate();
                  }}
                >
                  Reenviar
                </button>
              ) : null}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function Webhooks({ events, privateHosts }: { events: Schemas["EventOut"][]; privateHosts: boolean }) {
  const hooks = useSWR("webhooks", () => unwrap(api.GET("/api/v1/integrations/webhooks")), options);
  const [url, setUrl] = useState("");
  const [description, setDescription] = useState("");
  const [chosen, setChosen] = useState<string[]>(events.map((e) => e.name));
  const [secret, setSecret] = useState<string | null>(null);
  const [notice, setNotice] = useState<Notice>(null);
  const [open, setOpen] = useState<string | null>(null);

  async function create(event: FormEvent) {
    event.preventDefault();
    setNotice(null);
    try {
      const created = await unwrap(api.POST("/api/v1/integrations/webhooks", { body: { url, description, events: chosen } }));
      setSecret(created.secret ?? null);
      setUrl("");
      setDescription("");
      await hooks.mutate();
    } catch (exc) {
      setNotice({ kind: "erro", text: message(exc, "Não foi possível criar o webhook.") });
    }
  }

  async function test(id: string) {
    setNotice(null);
    try {
      const result = await unwrap(api.POST("/api/v1/integrations/webhooks/{endpoint_id}/test", { params: { path: { endpoint_id: id } } }));
      setNotice(
        result.status === "entregue"
          ? { kind: "ok", text: "Evento de teste entregue." }
          : { kind: "erro", text: `O teste falhou: ${result.error || result.status}` },
      );
      setOpen(id);
      await hooks.mutate();
    } catch (exc) {
      setNotice({ kind: "erro", text: message(exc, "O teste falhou.") });
    }
  }

  async function rotate(id: string) {
    if (!window.confirm("Gerar um segredo novo? O atual deixa de valer na hora.")) return;
    const updated = await unwrap(
      api.PATCH("/api/v1/integrations/webhooks/{endpoint_id}", { params: { path: { endpoint_id: id } }, body: { rotate_secret: true } }),
    );
    setSecret(updated.secret ?? null);
  }

  async function remove(id: string) {
    if (!window.confirm("Excluir este webhook e o histórico de entregas?")) return;
    await unwrapEmpty(api.DELETE("/api/v1/integrations/webhooks/{endpoint_id}", { params: { path: { endpoint_id: id } } }));
    await hooks.mutate();
  }

  return (
    <section aria-labelledby="webhooks">
      <SectionTitle id="webhooks">Webhooks (N8N, CRM, automações)</SectionTitle>
      <Panel className="space-y-4 p-5">
        <p className="text-sm text-grafite">
          Cada evento é um POST em JSON assinado com HMAC-SHA256 (cabeçalhos <code>X-Radar-Signature</code> e{" "}
          <code>X-Radar-Timestamp</code>). Falhou? Nova tentativa em 30 s, 2 min, 10 min, 1 h e 6 h. Como conferir a
          assinatura está em <code>docs/API.md</code>.
          {privateHosts ? "" : " Endereços da rede interna são recusados (ligue RADAR_WEBHOOK_ALLOW_PRIVATE_HOSTS para um N8N local)."}
        </p>
        {secret ? <OneTimeSecret label="Segredo da assinatura" value={secret} onClose={() => setSecret(null)} /> : null}
        {hooks.error ? <ErrorNote error={hooks.error} /> : null}
        {hooks.data?.length ? (
          <ul className="divide-y divide-linha rounded-lg border border-linha">
            {hooks.data.map((hook) => (
              <li key={hook.id} className="px-4 py-3 text-sm">
                <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
                  <div className="min-w-0 flex-1">
                    <p className="truncate font-semibold">{hook.description || hook.url}</p>
                    <p className="truncate font-mono text-xs text-grafite">{hook.url}</p>
                    <p className="text-xs text-grafite">
                      {hook.events.join(", ")}
                      {hook.consecutive_failures ? ` · ${hook.consecutive_failures} falhas seguidas` : ""}
                    </p>
                  </div>
                  <Button variant="quiet" onClick={() => test(hook.id)}>
                    <Send aria-hidden size={15} /> Testar
                  </Button>
                  <Button variant="quiet" onClick={() => setOpen(open === hook.id ? null : hook.id)} aria-expanded={open === hook.id}>
                    Entregas
                  </Button>
                  <Button variant="quiet" onClick={() => rotate(hook.id)}>
                    Novo segredo
                  </Button>
                  <Button variant="quiet" aria-label="Excluir webhook" onClick={() => remove(hook.id)}>
                    <Trash2 aria-hidden size={15} />
                  </Button>
                </div>
                {open === hook.id ? <Deliveries endpointId={hook.id} /> : null}
              </li>
            ))}
          </ul>
        ) : null}
        <form onSubmit={create} className="flex flex-wrap items-end gap-3">
          <label className={LABEL}>
            Endereço
            <input required type="url" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://n8n.suaempresa.com.br/webhook/radar" className={`w-96 max-w-full ${FIELD}`} />
          </label>
          <label className={LABEL}>
            Descrição
            <input value={description} onChange={(e) => setDescription(e.target.value)} placeholder="N8N → planilha" className={`w-56 max-w-full ${FIELD}`} />
          </label>
          <fieldset className="text-[0.8rem] font-medium text-grafite">
            <legend>Eventos</legend>
            <div className="mt-1 flex flex-wrap gap-3">
              {events.map((event) => (
                <label key={event.name} title={event.description} className="flex items-center gap-1.5 text-sm text-tinta">
                  <input
                    type="checkbox"
                    className="size-4 accent-tinta"
                    checked={chosen.includes(event.name)}
                    onChange={(e) => setChosen((current) => (e.target.checked ? [...current, event.name] : current.filter((n) => n !== event.name)))}
                  />
                  <code>{event.name}</code>
                </label>
              ))}
            </div>
          </fieldset>
          <Button type="submit" variant="primary" disabled={!chosen.length}>
            Adicionar webhook
          </Button>
        </form>
        <NoticeLine notice={notice} />
      </Panel>
    </section>
  );
}

// ---------------------------------------------------------------- tokens de API
function Tokens() {
  const tokens = useSWR("api-tokens", () => unwrap(api.GET("/api/v1/api-tokens")), options);
  const [name, setName] = useState("");
  const [scopes, setScopes] = useState<Schemas["TokenScope"][]>(["ingest"]);
  const [created, setCreated] = useState<string | null>(null);
  const [notice, setNotice] = useState<Notice>(null);

  async function create(event: FormEvent) {
    event.preventDefault();
    setNotice(null);
    try {
      const token = await unwrap(api.POST("/api/v1/api-tokens", { body: { name, scopes } }));
      setCreated(token.token);
      setName("");
      await tokens.mutate();
    } catch (exc) {
      setNotice({ kind: "erro", text: message(exc, "Não foi possível criar o token.") });
    }
  }

  async function revoke(id: string) {
    if (!window.confirm("Revogar este token? Quem usa deixa de ter acesso na hora.")) return;
    await unwrapEmpty(api.DELETE("/api/v1/api-tokens/{token_id}", { params: { path: { token_id: id } } }));
    await tokens.mutate();
  }

  const active = tokens.data?.filter((t) => !t.revoked_at) ?? [];
  return (
    <section aria-labelledby="tokens">
      <SectionTitle id="tokens">Tokens de API</SectionTitle>
      <Panel className="space-y-4 p-5">
        <p className="text-sm text-grafite">
          Para sistemas que mandam conversas (<code>ingest</code>) ou leem alertas, indicadores e exportações (<code>read</code>).
          Use no cabeçalho <code>Authorization: Bearer rdr_…</code>.
        </p>
        {created ? <OneTimeSecret label="Token de API" value={created} onClose={() => setCreated(null)} /> : null}
        {active.length ? (
          <ul className="divide-y divide-linha rounded-lg border border-linha">
            {active.map((token) => (
              <li key={token.id} className="flex flex-wrap items-center gap-3 px-4 py-2.5 text-sm">
                <span className="min-w-0 flex-1">
                  <span className="font-semibold">{token.name}</span>{" "}
                  <span className="font-mono text-xs text-grafite">{token.prefix}…</span>{" "}
                  <span className="text-xs text-grafite">
                    {token.scopes.join(", ")} · {token.last_used_at ? `usado em ${formatDateTime(token.last_used_at)}` : "nunca usado"}
                  </span>
                </span>
                <Button variant="quiet" onClick={() => revoke(token.id)}>
                  Revogar
                </Button>
              </li>
            ))}
          </ul>
        ) : null}
        <form onSubmit={create} className="flex flex-wrap items-end gap-3">
          <label className={LABEL}>
            Nome
            <input required value={name} onChange={(e) => setName(e.target.value)} placeholder="CRM, N8N…" className={`w-56 ${FIELD}`} />
          </label>
          <fieldset className="text-[0.8rem] font-medium text-grafite">
            <legend>Permissões</legend>
            <div className="mt-1 flex gap-3">
              {(["ingest", "read"] as const).map((scope) => (
                <label key={scope} className="flex items-center gap-1.5 text-sm text-tinta">
                  <input
                    type="checkbox"
                    className="size-4 accent-tinta"
                    checked={scopes.includes(scope)}
                    onChange={(e) => setScopes((current) => (e.target.checked ? [...current, scope] : current.filter((s) => s !== scope)))}
                  />
                  <code>{scope}</code>
                </label>
              ))}
            </div>
          </fieldset>
          <Button type="submit" variant="primary" disabled={!scopes.length}>
            Criar token
          </Button>
        </form>
        <NoticeLine notice={notice} />
      </Panel>
    </section>
  );
}

// ---------------------------------------------------------------- WhatsApp Cloud API
function CloudNumbers({ configured }: { configured: boolean }) {
  const numbers = useSWR("cloud-numbers", () => unwrap(api.GET("/api/v1/integrations/whatsapp-cloud/numbers")), options);
  const sellers = useSellers();
  const [phoneNumberId, setPhoneNumberId] = useState("");
  const [display, setDisplay] = useState("");
  const [seller, setSeller] = useState("");
  const [notice, setNotice] = useState<Notice>(null);

  async function create(event: FormEvent) {
    event.preventDefault();
    setNotice(null);
    try {
      await unwrap(
        api.POST("/api/v1/integrations/whatsapp-cloud/numbers", {
          body: { phone_number_id: phoneNumberId, seller_id: seller, display_phone: display },
        }),
      );
      setPhoneNumberId("");
      setDisplay("");
      await numbers.mutate();
    } catch (exc) {
      setNotice({ kind: "erro", text: message(exc, "Não foi possível ligar o número.") });
    }
  }

  async function remove(id: string) {
    if (!window.confirm("Desligar este número? As conversas que já entraram continuam no Radar.")) return;
    await unwrapEmpty(api.DELETE("/api/v1/integrations/whatsapp-cloud/numbers/{number_id}", { params: { path: { number_id: id } } }));
    await numbers.mutate();
  }

  return (
    <section aria-labelledby="cloud">
      <SectionTitle id="cloud">WhatsApp oficial (Cloud API)</SectionTitle>
      <Panel className="space-y-4 p-5">
        <p className="text-sm text-grafite">
          Modo espelho: o Radar só lê. Chegam as mensagens dos clientes e, com o número em coexistência com o app
          WhatsApp Business, as que o vendedor manda pelo app. Endereço do webhook na Meta:{" "}
          <code>/api/v1/integrations/whatsapp-cloud/webhook</code>.
          {configured ? "" : " Falta configurar no servidor RADAR_WHATSAPP_CLOUD_APP_SECRET e RADAR_WHATSAPP_CLOUD_VERIFY_TOKEN."}
        </p>
        {numbers.data?.length ? (
          <ul className="divide-y divide-linha rounded-lg border border-linha">
            {numbers.data.map((n) => (
              <li key={n.id} className="flex flex-wrap items-center gap-3 px-4 py-2.5 text-sm">
                <span className="min-w-0 flex-1">
                  <span className="font-semibold">{n.seller_name}</span>{" "}
                  <span className="text-xs text-grafite">
                    {n.phone_tail ? `final ${n.phone_tail} · ` : ""}id {n.phone_number_id} ·{" "}
                    {n.last_event_at ? `última mensagem em ${formatDateTime(n.last_event_at)}` : "sem mensagens ainda"}
                  </span>
                </span>
                <Button variant="quiet" aria-label="Desligar número" onClick={() => remove(n.id)}>
                  <Trash2 aria-hidden size={15} />
                </Button>
              </li>
            ))}
          </ul>
        ) : (
          <Empty title="Nenhum número ligado">Ligue o phone_number_id que a Meta mostra ao vendedor que usa o número.</Empty>
        )}
        <form onSubmit={create} className="flex flex-wrap items-end gap-3">
          <label className={LABEL}>
            phone_number_id
            <input required inputMode="numeric" pattern="\d+" value={phoneNumberId} onChange={(e) => setPhoneNumberId(e.target.value)} className={`w-48 ${FIELD}`} />
          </label>
          <label className={LABEL}>
            Número (só para mostrar o final)
            <input value={display} onChange={(e) => setDisplay(e.target.value)} placeholder="+55 11 3000-0000" className={`w-48 ${FIELD}`} />
          </label>
          <SelectField label="Vendedor" required value={seller} onChange={(e) => setSeller(e.target.value)}>
            <option value="">Escolha…</option>
            {sellers.data?.map((s) => (
              <option key={s.id} value={s.id}>
                {s.display_name}
              </option>
            ))}
          </SelectField>
          <Button type="submit" variant="primary">
            Ligar número
          </Button>
        </form>
        <NoticeLine notice={notice} />
      </Panel>
    </section>
  );
}
