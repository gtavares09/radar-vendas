"use client";

import { ArrowDown, ArrowUp, CircleCheck, CircleX, Sparkles } from "lucide-react";
import { useState } from "react";

import { api, type Schemas, unwrap } from "@/lib/api/client";
import {
  chanceLabel,
  formatDay,
  formatMoney,
  LOSS_REASONS,
  lossReasonLabel,
  outcomeLabel,
  parseMoney,
} from "@/lib/format";

import { Button, FIELD, Panel } from "./ui";

type Conversation = Schemas["ConversationOut"];
type Analysis = Schemas["AnalysisOut"];
type Result = "ganha" | "perdida";

const CHIP: Record<string, string> = {
  ganha: "bg-ok-marca text-ok",
  perdida: "bg-critico-marca text-critico",
  aberta: "bg-linha/70 text-tinta-suave",
};
const CHANCE_CHIP: Record<string, string> = {
  alta: "bg-ok-marca text-ok",
  media: "bg-atencao-marca text-atencao",
  baixa: "bg-critico-marca text-critico",
};
const SOURCE: Record<string, string> = {
  painel: "",
  api: " pelo sistema da empresa",
  sugestao: ", confirmando a sugestão do Radar",
};

function today(): string {
  const now = new Date();
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}

/** Tag do resultado da venda, usada também na lista de conversas. */
export function OutcomeTag({ outcome }: { outcome: string | null | undefined }) {
  const key = outcome ?? "aberta";
  const Icon = outcome === "ganha" ? CircleCheck : outcome === "perdida" ? CircleX : null;
  return (
    <span
      className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-bold whitespace-nowrap ${CHIP[key]}`}
    >
      {Icon ? <Icon aria-hidden size={13} strokeWidth={2.4} /> : null}
      {outcomeLabel(outcome)}
    </span>
  );
}

export function ChanceTag({ level, short = false }: { level: string | null | undefined; short?: boolean }) {
  if (!level) return null;
  return (
    <span
      className={`inline-flex rounded-full px-2 py-0.5 text-xs font-semibold whitespace-nowrap ${CHANCE_CHIP[level] ?? "bg-linha"}`}
    >
      {short ? chanceLabel(level) : `Chance ${chanceLabel(level).toLowerCase()}`}
    </span>
  );
}

function OutcomeForm({
  result,
  initial,
  busy,
  onSave,
  onCancel,
}: {
  result: Result;
  initial?: Conversation;
  busy: boolean;
  onSave: (body: Schemas["OutcomeIn"]) => void;
  onCancel: () => void;
}) {
  const [value, setValue] = useState(
    initial?.outcome_value != null ? String(initial.outcome_value).replace(".", ",") : "",
  );
  const [day, setDay] = useState(initial?.outcome_at ? initial.outcome_at.slice(0, 10) : today());
  const [reason, setReason] = useState(initial?.outcome_reason ?? "");
  const [note, setNote] = useState(initial?.outcome_note ?? "");
  const [error, setError] = useState<string | null>(null);

  function save() {
    const parsed = parseMoney(value);
    if (parsed === undefined) {
      setError("Valor inválido. Use só números, como 1.150,00.");
      return;
    }
    setError(null);
    onSave({
      result,
      value: parsed,
      // Hoje: a hora é agora (no servidor). Outro dia: meio-dia, no fuso da empresa.
      closed_at: day && day !== today() ? `${day}T12:00:00` : null,
      reason: result === "perdida" && reason ? (reason as Schemas["LossReason"]) : null,
      note: note.trim(),
    });
  }

  return (
    <div className="mt-3 space-y-2.5 rounded-lg border border-linha bg-papel/60 p-3">
      <p className="text-sm font-semibold">{result === "ganha" ? "Marcar como venda ganha" : "Marcar como venda perdida"}</p>
      <div className="grid grid-cols-2 gap-2">
        <label className="flex flex-col gap-1 text-[0.8rem] font-medium text-grafite">
          {result === "ganha" ? "Valor (opcional)" : "Valor perdido (opcional)"}
          <input
            value={value}
            onChange={(e) => setValue(e.target.value)}
            inputMode="decimal"
            placeholder="R$ 0,00"
            className={FIELD}
          />
        </label>
        <label className="flex flex-col gap-1 text-[0.8rem] font-medium text-grafite">
          Quando
          <input type="date" value={day} max={today()} onChange={(e) => setDay(e.target.value)} className={FIELD} />
        </label>
      </div>
      {result === "perdida" ? (
        <label className="flex flex-col gap-1 text-[0.8rem] font-medium text-grafite">
          Motivo (opcional)
          <select value={reason} onChange={(e) => setReason(e.target.value)} className={`campo-select ${FIELD}`}>
            <option value="">Não sei</option>
            {LOSS_REASONS.map((item) => (
              <option key={item.value} value={item.value}>
                {item.label}
              </option>
            ))}
          </select>
        </label>
      ) : null}
      <label className="flex flex-col gap-1 text-[0.8rem] font-medium text-grafite">
        Observação (opcional)
        <input value={note} onChange={(e) => setNote(e.target.value)} maxLength={2000} className={FIELD} />
      </label>
      {error ? (
        <p role="alert" className="text-sm font-medium text-critico">
          {error}
        </p>
      ) : null}
      <div className="flex gap-2">
        <Button variant="primary" disabled={busy} onClick={save}>
          Salvar
        </Button>
        <Button variant="quiet" disabled={busy} onClick={onCancel}>
          Cancelar
        </Button>
      </div>
    </div>
  );
}

/**
 * O resultado da venda na conversa: quem conhece a venda marca ganha ou perdida; o Radar só
 * sugere, com o trecho que indica o resultado, e mostra a chance de fechar enquanto está aberta.
 */
export function SaleOutcomePanel({
  conversation,
  analysis,
  canMark,
  onChanged,
  onShowMessage,
}: {
  conversation: Conversation;
  analysis: Analysis | undefined;
  canMark: boolean;
  onChanged: () => void;
  onShowMessage: (messageId: string) => void;
}) {
  const [form, setForm] = useState<Result | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const path = { params: { path: { conversation_id: conversation.id } } };
  const suggestion = conversation.outcome_suggestion ? analysis?.outcome_suggestion : null;
  // Com resultado (gravado ou sugerido), a chance não acrescenta nada.
  const chance = conversation.outcome || suggestion ? null : analysis?.chance;

  async function run(action: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await action();
      setForm(null);
      onChanged();
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : "Não foi possível salvar.");
    } finally {
      setBusy(false);
    }
  }

  const save = (body: Schemas["OutcomeIn"]) =>
    void run(() => unwrap(api.PUT("/api/v1/conversations/{conversation_id}/outcome", { ...path, body })));
  const reopen = () => void run(() => unwrap(api.DELETE("/api/v1/conversations/{conversation_id}/outcome", path)));
  const confirm = (result: Result) =>
    void run(() =>
      unwrap(
        api.PUT("/api/v1/conversations/{conversation_id}/outcome", {
          ...path,
          body: { result, from_suggestion: true, note: "" },
        }),
      ),
    );
  const reject = () =>
    void run(() => unwrap(api.DELETE("/api/v1/conversations/{conversation_id}/outcome-suggestion", path)));

  const outcome = conversation.outcome;
  return (
    <Panel aria-labelledby="venda" className="p-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id="venda" className="font-bold">
          Venda
        </h2>
        <OutcomeTag outcome={outcome} />
      </div>

      {outcome ? (
        <div className="mt-2 space-y-1 text-sm leading-relaxed">
          <p>
            {outcome === "ganha" ? "Fechou" : "Perdida"}
            {conversation.outcome_at ? ` em ${formatDay(conversation.outcome_at)}` : ""}
            {conversation.outcome_value != null ? `, ${formatMoney(conversation.outcome_value)}` : ""}
            {conversation.outcome_reason ? `. Motivo: ${lossReasonLabel(conversation.outcome_reason).toLowerCase()}` : ""}.
          </p>
          {conversation.outcome_note ? <p className="text-tinta-suave">“{conversation.outcome_note}”</p> : null}
          <p className="text-xs text-grafite">
            Marcado por {conversation.outcome_by_label || "alguém da empresa"}
            {SOURCE[conversation.outcome_source ?? ""] ?? ""}.
          </p>
          {canMark && !form ? (
            <div className="flex gap-4 pt-1 text-sm font-medium">
              <button type="button" className="underline underline-offset-2" onClick={() => setForm(outcome as Result)}>
                Corrigir
              </button>
              <button
                type="button"
                className="underline underline-offset-2"
                onClick={() => setForm(outcome === "ganha" ? "perdida" : "ganha")}
              >
                {outcome === "ganha" ? "Foi perdida" : "Foi ganha"}
              </button>
              <button type="button" className="underline underline-offset-2" disabled={busy} onClick={reopen}>
                Reabrir a venda
              </button>
            </div>
          ) : null}
        </div>
      ) : null}

      {suggestion ? (
        <div
          className={`mt-3 rounded-lg border px-3 py-2.5 text-sm ${
            suggestion.result === "ganha" ? "border-ok/30 bg-ok-marca/50" : "border-critico/25 bg-critico-marca/40"
          }`}
        >
          <p className="flex items-start gap-1.5 font-semibold">
            <Sparkles aria-hidden size={15} className="mt-0.5 shrink-0" />
            {suggestion.result === "ganha"
              ? outcome
                ? "O cliente voltou e a conversa indica que a venda fechou"
                : "A conversa indica que a venda fechou"
              : outcome
                ? "A conversa indica que a venda foi perdida depois"
                : "A conversa indica que a venda foi perdida"}
          </p>
          <p className="mt-1 leading-relaxed">
            “{suggestion.evidence}”
            {suggestion.message_id ? (
              <>
                {" "}
                <button
                  type="button"
                  className="font-medium underline underline-offset-2"
                  onClick={() => onShowMessage(suggestion.message_id as string)}
                >
                  Ver no texto
                </button>
              </>
            ) : null}
          </p>
          {canMark ? (
            <div className="mt-2 flex flex-wrap gap-2">
              <Button variant="primary" disabled={busy} onClick={() => confirm(suggestion.result as Result)}>
                {suggestion.result === "ganha" ? "Confirmar venda ganha" : "Confirmar venda perdida"}
              </Button>
              <Button variant="quiet" disabled={busy} onClick={reject}>
                Não foi isso
              </Button>
            </div>
          ) : (
            <p className="mt-1.5 text-xs text-grafite">Quem atende a conversa confirma o resultado.</p>
          )}
        </div>
      ) : null}

      {chance ? (
        <div className="mt-3">
          <p className="flex flex-wrap items-center gap-2 text-sm">
            <span className="font-semibold">Chance de fechar</span>
            <ChanceTag level={chance.level} short />
          </p>
          <ul className="mt-1.5 space-y-1 text-sm leading-snug">
            {chance.reasons.map((reason) => (
              <li key={reason.text} className="flex items-start gap-1.5">
                {reason.effect > 0 ? (
                  <ArrowUp aria-label="a favor" size={14} className="mt-0.5 shrink-0 text-ok" />
                ) : (
                  <ArrowDown aria-label="contra" size={14} className="mt-0.5 shrink-0 text-critico" />
                )}
                <span>{reason.text}</span>
              </li>
            ))}
          </ul>
          <p className="mt-1.5 text-xs text-grafite">Estimativa a partir da conversa, não uma probabilidade.</p>
        </div>
      ) : null}

      {canMark && !outcome && !form ? (
        <div className="mt-3 flex flex-wrap gap-2">
          <Button onClick={() => setForm("ganha")}>
            <CircleCheck aria-hidden size={15} className="text-ok" /> Ganhou
          </Button>
          <Button onClick={() => setForm("perdida")}>
            <CircleX aria-hidden size={15} className="text-critico" /> Perdeu
          </Button>
        </div>
      ) : null}
      {form ? (
        <OutcomeForm
          result={form}
          initial={outcome === form ? conversation : undefined}
          busy={busy}
          onSave={save}
          onCancel={() => setForm(null)}
        />
      ) : null}
      {error ? (
        <p role="alert" className="mt-2 text-sm font-medium text-critico">
          {error}
        </p>
      ) : null}
    </Panel>
  );
}
