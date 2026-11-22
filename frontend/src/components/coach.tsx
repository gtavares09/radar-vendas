"use client";

import { BookMarked, Lightbulb, MessageSquareQuote, X } from "lucide-react";
import { type FormEvent, useState } from "react";
import useSWR from "swr";

import { api, type Schemas, unwrap } from "@/lib/api/client";
import { formatDateTime } from "@/lib/format";

import { Button, ErrorNote, FIELD, Loading, Panel } from "./ui";

type Reply = Schemas["ReplyOut"];

/** Rótulos de situação que a biblioteca organiza (objeções, pedido, sinal de compra). */
export const COACH_LABELS: { value: string; label: string }[] = [
  { value: "objecao_preco", label: "Objeção: preço" },
  { value: "objecao_confianca", label: "Objeção: confiança" },
  { value: "objecao_prazo", label: "Objeção: prazo" },
  { value: "objecao_vou_pensar", label: "Objeção: vou pensar" },
  { value: "objecao_concorrente", label: "Objeção: concorrente" },
  { value: "objecao_cancelamento", label: "Objeção: cancelamento" },
  { value: "pedido_cliente", label: "Pedido do cliente" },
  { value: "sinal_compra", label: "Sinal de compra" },
  { value: "geral", label: "Geral" },
];

/** Resultado do "como eu responderia isso?": resposta pronta (com LLM), dicas e exemplos. */
export function ReplyResult({ reply }: { reply: Reply }) {
  return (
    <div className="space-y-3 text-sm">
      <p className="text-xs text-grafite">
        Cliente{reply.label_name ? ` · ${reply.label_name}` : ""}: “{reply.customer_text}”
      </p>
      {reply.suggestion ? (
        <div>
          <p className="mb-1 flex items-center gap-1.5 font-semibold">
            <Lightbulb aria-hidden size={15} className="text-sinal-forte" /> Uma resposta possível
          </p>
          <p className="rounded-[var(--radius-bolha)] rounded-tr-sm bg-bolha-vendedor px-3 py-2 leading-relaxed">{reply.suggestion}</p>
        </div>
      ) : null}
      {reply.tips.length ? (
        <div>
          <p className="font-semibold">{reply.source === "llm" ? "Por que funciona" : "O que funciona neste setor"}</p>
          <ul className="mt-1 list-disc space-y-0.5 pl-5">
            {reply.tips.map((tip) => (
              <li key={tip}>{tip}</li>
            ))}
          </ul>
        </div>
      ) : null}
      {reply.avoid.length ? (
        <div>
          <p className="font-semibold text-critico">Evite</p>
          <ul className="mt-1 list-disc space-y-0.5 pl-5">
            {reply.avoid.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </div>
      ) : null}
      {reply.examples.length ? (
        <div>
          <p className="flex items-center gap-1.5 font-semibold">
            <BookMarked aria-hidden size={15} /> Respostas que a gestão aprovou
          </p>
          <ul className="mt-1 space-y-2">
            {reply.examples.map((example) => (
              <li key={example.id} className="rounded-lg bg-papel p-2.5">
                <p className="text-xs text-grafite">Cliente: “{example.situation}”</p>
                <p className="mt-1">“{example.answer}”</p>
                {example.note ? <p className="mt-1 text-xs text-grafite">{example.note}</p> : null}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      {!reply.suggestion && reply.source !== "llm" ? (
        <p className="text-xs text-grafite">
          {reply.llm_error ? "O LLM não respondeu agora: " : "Sem LLM nesta empresa: "}
          dicas do playbook e exemplos da biblioteca.
        </p>
      ) : null}
    </div>
  );
}

/** Painel lateral da conversa: sugestão para responder uma mensagem do cliente. */
export function CoachReplyPanel({
  conversationId,
  messageIndex,
  onClose,
}: {
  conversationId: string;
  messageIndex: number;
  onClose: () => void;
}) {
  const reply = useSWR(["coach-reply", conversationId, messageIndex], () =>
    unwrap(api.POST("/api/v1/coach/reply", { body: { conversation_id: conversationId, message_index: messageIndex } })),
  { revalidateOnFocus: false });
  return (
    <Panel className="p-5" aria-labelledby="coach-reply">
      <div className="mb-3 flex items-start justify-between gap-2">
        <h2 id="coach-reply" className="flex items-center gap-1.5 font-bold">
          <MessageSquareQuote aria-hidden size={17} /> Como eu responderia?
        </h2>
        <button type="button" onClick={onClose} className="rounded p-1 text-grafite hover:text-tinta" aria-label="Fechar">
          <X aria-hidden size={16} />
        </button>
      </div>
      {reply.error ? <ErrorNote error={reply.error} /> : null}
      {!reply.data && !reply.error ? <Loading label="Pensando na resposta…" /> : null}
      {reply.data ? <ReplyResult reply={reply.data} /> : null}
    </Panel>
  );
}

/** Guardar a mensagem do vendedor como boa resposta (gestão). */
export function SaveExampleForm({
  conversationId,
  messageIndex,
  onDone,
}: {
  conversationId: string;
  messageIndex: number;
  onDone: (message: string) => void;
}) {
  const [label, setLabel] = useState("objecao_preco");
  const [note, setNote] = useState("");
  const [error, setError] = useState<string | null>(null);

  async function save(event: FormEvent) {
    event.preventDefault();
    setError(null);
    try {
      await unwrap(
        api.POST("/api/v1/coach/library", {
          body: { conversation_id: conversationId, message_index: messageIndex, label, note },
        }),
      );
      onDone("Guardada na biblioteca de boas respostas.");
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : "Não foi possível guardar.");
    }
  }

  return (
    <Panel className="space-y-3 p-5" aria-labelledby="salvar-exemplo">
      <h2 id="salvar-exemplo" className="flex items-center gap-1.5 font-bold">
        <BookMarked aria-hidden size={17} /> Guardar como boa resposta
      </h2>
      <form onSubmit={save} className="space-y-3 text-sm">
        <label className="flex flex-col gap-1 text-[0.8rem] font-medium text-grafite">
          Situação
          <select value={label} onChange={(e) => setLabel(e.target.value)} className={`campo-select ${FIELD}`}>
            {COACH_LABELS.map((item) => (
              <option key={item.value} value={item.value}>
                {item.label}
              </option>
            ))}
          </select>
        </label>
        <label className="flex flex-col gap-1 text-[0.8rem] font-medium text-grafite">
          Por que é boa (opcional)
          <textarea value={note} onChange={(e) => setNote(e.target.value)} rows={2} className={FIELD} />
        </label>
        <div className="flex gap-2">
          <Button type="submit" variant="primary">
            Guardar
          </Button>
          <Button variant="quiet" onClick={() => onDone("")}>
            Cancelar
          </Button>
        </div>
        {error ? <p role="alert" className="text-critico">{error}</p> : null}
      </form>
    </Panel>
  );
}

/** Feedback da gestão sobre a conversa: a gestão escreve, o vendedor lê. */
export function CoachNotes({ conversationId, canWrite }: { conversationId: string; canWrite: boolean }) {
  const notes = useSWR(["coach-notes", conversationId], () =>
    unwrap(api.GET("/api/v1/coach/conversations/{conversation_id}/notes", { params: { path: { conversation_id: conversationId } } })),
  { revalidateOnFocus: false });
  const [text, setText] = useState("");
  const [error, setError] = useState<string | null>(null);

  async function send(event: FormEvent) {
    event.preventDefault();
    setError(null);
    try {
      await unwrap(
        api.POST("/api/v1/coach/conversations/{conversation_id}/notes", {
          params: { path: { conversation_id: conversationId } },
          body: { text },
        }),
      );
      setText("");
      await notes.mutate();
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : "Não foi possível enviar.");
    }
  }

  const items = notes.data ?? [];
  if (!canWrite && items.length === 0) return null;
  return (
    <Panel className="space-y-3 p-5" aria-labelledby="feedback">
      <h2 id="feedback" className="font-bold">
        Feedback da gestão
      </h2>
      {items.length ? (
        <ul className="space-y-2 text-sm">
          {items.map((note) => (
            <li key={note.id} className="rounded-lg bg-papel p-2.5">
              <p className="leading-relaxed">{note.text}</p>
              <p className="mt-1 text-xs text-grafite">
                {note.author_name} · {formatDateTime(note.created_at)}
                {note.read_at ? " · lido pelo vendedor" : ""}
              </p>
            </li>
          ))}
        </ul>
      ) : null}
      {canWrite ? (
        <form onSubmit={send} className="space-y-2">
          <label className="sr-only" htmlFor="nota-coach">
            Feedback para o vendedor
          </label>
          <textarea
            id="nota-coach"
            required
            rows={3}
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder="O que foi bom e o que fazer diferente da próxima vez…"
            className={`w-full ${FIELD}`}
          />
          <Button type="submit" variant="primary" disabled={!text.trim()}>
            Enviar feedback
          </Button>
          <p className="text-xs text-grafite">O vendedor vê na conversa e na página Coach. Dados pessoais citados são mascarados.</p>
          {error ? <p role="alert" className="text-sm text-critico">{error}</p> : null}
        </form>
      ) : null}
    </Panel>
  );
}
