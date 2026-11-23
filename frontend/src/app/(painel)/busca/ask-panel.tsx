"use client";

import { MessageCircleQuestion, Sparkles } from "lucide-react";
import Link from "next/link";
import { type FormEvent, Fragment, useState } from "react";

import { HighlightedText } from "@/components/highlighted-text";
import { Button, FIELD, Loading, Panel, SelectField } from "@/components/ui";
import { api, type Schemas, unwrap } from "@/lib/api/client";
import { formatDateTime } from "@/lib/format";
import { placeholderSpans } from "@/lib/highlight";

type Answer = Schemas["AskOut"];
type Source = Schemas["AskSourceOut"];

const EXAMPLES = [
  "Por que estamos perdendo vendas?",
  "Quais objeções mais custam e quem responde melhor?",
  "Quem está demorando para responder?",
  "O que os clientes mais pedem e não recebem?",
];
const PERIODS = [30, 90, 180];
const CONFIDENCE: Record<string, string> = { alta: "alta", media: "média", baixa: "baixa" };

/** O texto da resposta com cada [C1] virando um link para a conversa citada, logo abaixo. */
export function AnswerText({ text, sources }: { text: string; sources: Source[] }) {
  const refs = new Set(sources.map((s) => s.ref));
  const parts = text.split(/(\[C\d+\])/g);
  return (
    <p className="text-[1.02rem] leading-relaxed whitespace-pre-line">
      {parts.map((part, index) => {
        const ref = part.match(/^\[(C\d+)\]$/)?.[1];
        if (ref && refs.has(ref)) {
          return (
            <a
              key={index}
              href={`#fonte-${ref}`}
              className="mx-0.5 inline-flex items-center rounded bg-linha px-1 py-px align-[0.1em] text-[0.72rem] font-bold text-tinta-suave no-underline hover:bg-tinta hover:text-papel"
              aria-label={`Conversa ${ref}`}
            >
              {ref}
            </a>
          );
        }
        return <Fragment key={index}>{part}</Fragment>;
      })}
    </p>
  );
}

function SourceCard({ source }: { source: Source }) {
  return (
    <li id={`fonte-${source.ref}`} className="scroll-mt-6">
      <Panel className="p-4">
        <div className="mb-1.5 flex flex-wrap items-baseline justify-between gap-2">
          <p className="flex flex-wrap items-baseline gap-2">
            <span className="rounded bg-linha px-1.5 py-px text-xs font-bold text-tinta-suave">{source.ref}</span>
            <span className="font-semibold">
              {source.customer_label}
              {source.seller_name ? <span className="font-normal text-grafite"> · {source.seller_name}</span> : null}
            </span>
          </p>
          <span className="numeros text-xs text-grafite">{formatDateTime(source.sent_at)}</span>
        </div>
        {source.summary ? <p className="mb-2 text-xs leading-relaxed text-grafite">{source.summary}</p> : null}
        <div className="space-y-1 border-l-2 border-linha pl-3">
          {source.excerpt.map((line, index) => (
            <p key={index} className="text-sm leading-relaxed">
              <span className="mr-1.5 text-xs font-semibold tracking-wide uppercase text-grafite">
                {line.sender === "vendedor" ? "Vendedor" : "Cliente"}
              </span>
              <HighlightedText text={line.text} pii={placeholderSpans(line.text)} evidence={[]} />
            </p>
          ))}
        </div>
        <Link
          href={`/conversas/${source.conversation_id}#m-${source.message_id}`}
          className="mt-2 inline-block text-sm font-medium underline underline-offset-2"
        >
          Abrir na conversa
        </Link>
      </Panel>
    </li>
  );
}

/**
 * Pergunte ao Radar: a resposta usa os números do período e as conversas mais parecidas com a
 * pergunta, citadas como [C1]. Sem LLM, mostra os números e as conversas encontradas.
 */
export function AskPanel() {
  const [draft, setDraft] = useState("");
  const [days, setDays] = useState(90);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [answer, setAnswer] = useState<Answer | null>(null);

  async function ask(question: string) {
    if (question.trim().length < 3) return;
    setPending(true);
    setError(null);
    try {
      setAnswer(await unwrap(api.POST("/api/v1/search/ask", { body: { question: question.trim(), days } })));
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : "Não foi possível responder agora.");
    } finally {
      setPending(false);
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    void ask(draft);
  }

  const cited = answer?.sources.filter((s) => s.cited) ?? [];
  const others = answer?.sources.filter((s) => !s.cited) ?? [];
  return (
    <section aria-label="Pergunte ao Radar">
      <form onSubmit={submit} className="mb-3 flex flex-wrap items-end gap-3">
        <label className="flex min-w-0 flex-1 flex-col gap-1 text-[0.8rem] font-medium text-grafite">
          Sua pergunta sobre a equipe
          <span className="relative">
            <MessageCircleQuestion
              aria-hidden
              size={16}
              className="absolute top-1/2 left-3 -translate-y-1/2 text-grafite"
            />
            <input
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              maxLength={500}
              placeholder="ex.: por que estamos perdendo vendas?"
              className={`w-full pl-9 ${FIELD}`}
            />
          </span>
        </label>
        <SelectField label="Período" value={days} onChange={(e) => setDays(Number(e.target.value))}>
          {PERIODS.map((value) => (
            <option key={value} value={value}>
              {value} dias
            </option>
          ))}
        </SelectField>
        <Button type="submit" variant="primary" disabled={pending || draft.trim().length < 3}>
          <Sparkles aria-hidden size={16} /> {pending ? "Pensando…" : "Perguntar"}
        </Button>
      </form>
      <p className="mb-6 flex flex-wrap gap-2 text-xs text-grafite">
        Experimente:
        {EXAMPLES.map((example) => (
          <button
            key={example}
            type="button"
            className="rounded-full border border-linha px-2 py-0.5 hover:border-tinta hover:text-tinta"
            onClick={() => {
              setDraft(example);
              void ask(example);
            }}
          >
            {example}
          </button>
        ))}
      </p>

      {error ? (
        <p role="alert" className="text-sm font-medium text-critico">
          {error}
        </p>
      ) : null}
      {pending ? <Loading label="Lendo os números e as conversas…" /> : null}
      {answer && !pending ? (
        <div className="space-y-6" aria-live="polite">
          {answer.mode === "llm" ? (
            <Panel className="p-5">
              <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                <h2 className="flex items-center gap-2 font-bold">
                  <Sparkles aria-hidden size={17} className="text-sinal-forte" /> Resposta
                </h2>
                {answer.confidence ? (
                  <span className="rounded-full bg-linha/70 px-2 py-0.5 text-xs font-medium text-tinta-suave">
                    confiança {CONFIDENCE[answer.confidence] ?? answer.confidence}
                  </span>
                ) : null}
              </div>
              <AnswerText text={answer.answer} sources={answer.sources} />
              <p className="mt-3 text-xs text-grafite">
                Feita a partir dos números dos últimos {answer.period_days} dias e das conversas abaixo
                {answer.seller_names.length ? `, com os dados de ${answer.seller_names.join(" e ")}` : ""}. A
                pergunta foi mascarada antes de ir ao LLM{answer.provider ? ` (${answer.provider})` : ""}.
              </p>
            </Panel>
          ) : (
            <Panel className="border-l-4 border-l-atencao-forte p-5 text-sm leading-relaxed">
              <p className="font-semibold">Sem LLM, o Radar não escreve a resposta.</p>
              <p className="mt-1 text-tinta-suave">
                Abaixo estão os números do período e as conversas mais parecidas com a pergunta. Com uma chave gratuita
                de LLM no servidor, a resposta vem pronta, citando estas conversas.
                {answer.llm_error ? ` (${answer.llm_error})` : ""}
              </p>
            </Panel>
          )}

          {cited.length ? (
            <section aria-labelledby="citadas">
              <h3 id="citadas" className="mb-2 font-bold">
                Conversas citadas
              </h3>
              <ol className="space-y-3">
                {cited.map((source) => (
                  <SourceCard key={source.ref} source={source} />
                ))}
              </ol>
            </section>
          ) : null}

          <details className="rounded-xl border border-linha bg-folha px-5 py-3 text-sm" open={answer.mode !== "llm"}>
            <summary className="cursor-pointer font-semibold">Números do período ({answer.facts.length})</summary>
            <ul className="mt-2 list-disc space-y-1 pl-5 leading-relaxed text-tinta-suave">
              {answer.facts.map((fact) => (
                <li key={fact}>{fact}</li>
              ))}
            </ul>
          </details>

          {others.length ? (
            <section aria-labelledby="outras">
              <h3 id="outras" className="mb-2 font-bold">
                {cited.length ? "Outras conversas encontradas" : "Conversas mais parecidas com a pergunta"}
              </h3>
              <ol className="space-y-3">
                {others.map((source) => (
                  <SourceCard key={source.ref} source={source} />
                ))}
              </ol>
            </section>
          ) : null}
          {!answer.sources.length ? (
            <p className="text-sm text-grafite">Nenhuma conversa do período parece com a pergunta.</p>
          ) : null}
        </div>
      ) : null}
    </section>
  );
}
