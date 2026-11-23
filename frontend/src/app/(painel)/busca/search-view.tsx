"use client";

import { Search } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { type FormEvent, useState } from "react";
import useSWR from "swr";

import { HighlightedText } from "@/components/highlighted-text";
import { can, useMe } from "@/lib/api/hooks";
import { Empty, ErrorNote, FIELD, Loading, PageTitle, Panel, SelectField } from "@/components/ui";
import { api, type Schemas, unwrap } from "@/lib/api/client";
import { formatDateTime } from "@/lib/format";
import { placeholderSpans } from "@/lib/highlight";

import { AskPanel } from "./ask-panel";

const EXAMPLES = ["cliente achou caro", "pediu desconto", "pagamento por fora", "vou pensar", "quando sou contemplado"];

function Line({ message, strong = false }: { message: Schemas["SearchMessageOut"]; strong?: boolean }) {
  return (
    <p className={`text-sm leading-relaxed ${strong ? "" : "text-grafite"}`}>
      <span className="mr-1.5 text-xs font-semibold uppercase tracking-wide">{message.sender === "vendedor" ? "Vendedor" : "Cliente"}</span>
      {/* O texto vem mascarado: cada marcador ([CPF]…) vira tarja. */}
      <HighlightedText text={message.text} pii={placeholderSpans(message.text)} evidence={[]} />
    </p>
  );
}

export function SearchView() {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const { data: me } = useMe();
  // Quem vê os indicadores começa perguntando; com uma busca na URL, abre a busca.
  const canAsk = can(me, "analisar");
  const mode = canAsk && (params.get("modo") ?? (params.get("q") ? "buscar" : "perguntar")) === "perguntar" ? "perguntar" : "buscar";
  const q = params.get("q") ?? "";
  const sender = params.get("de") ?? "";
  const [draft, setDraft] = useState(q);
  const result = useSWR(q.trim().length >= 2 ? ["search", q, sender] : null, () =>
    unwrap(
      api.GET("/api/v1/search", {
        params: { query: { q, sender: (sender || undefined) as "vendedor" | "cliente" | undefined, limit: 30 } },
      }),
    ),
  { revalidateOnFocus: false });

  function go(next: Record<string, string>) {
    const query = new URLSearchParams(params.toString());
    for (const [key, value] of Object.entries(next)) {
      if (value) query.set(key, value);
      else query.delete(key);
    }
    router.replace(`${pathname}?${query.toString()}`, { scroll: false });
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    go({ q: draft.trim() });
  }

  const tabs = canAsk ? (
    <div role="tablist" aria-label="Modo" className="mb-5 inline-flex rounded-lg border border-linha bg-folha p-0.5">
      {[
        ["perguntar", "Pergunte ao Radar"],
        ["buscar", "Buscar mensagens"],
      ].map(([value, label]) => (
        <button
          key={value}
          type="button"
          role="tab"
          aria-selected={mode === value}
          onClick={() => go({ modo: value })}
          className={`rounded-md px-3 py-1.5 text-sm font-semibold ${mode === value ? "bg-tinta text-papel" : "text-grafite hover:text-tinta"}`}
        >
          {label}
        </button>
      ))}
    </div>
  ) : null;

  if (mode === "perguntar") {
    return (
      <>
        <PageTitle
          title="Pergunte ao Radar"
          lead="Pergunte sobre a equipe do jeito que você falaria numa reunião. A resposta usa os números do período e as conversas da sua empresa, e mostra de onde tirou cada coisa."
        />
        {tabs}
        <AskPanel />
      </>
    );
  }

  return (
    <>
      <PageTitle
        title="Busca"
        lead="Pergunte do jeito que você fala. O Radar acha as mensagens pelo sentido, mesmo sem as mesmas palavras, e mostra o trecho com o que veio antes e depois."
      />
      {tabs}
      <form onSubmit={submit} className="mb-3 flex flex-wrap items-end gap-3" role="search">
        <label className="flex min-w-0 flex-1 flex-col gap-1 text-[0.8rem] font-medium text-grafite">
          O que você procura
          <span className="relative">
            <Search aria-hidden size={16} className="absolute top-1/2 left-3 -translate-y-1/2 text-grafite" />
            <input
              type="search"
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              placeholder="ex.: cliente reclamou do preço"
              className={`w-full pl-9 ${FIELD}`}
            />
          </span>
        </label>
        <SelectField label="Quem disse" value={sender} onChange={(e) => go({ de: e.target.value })}>
          <option value="">Qualquer um</option>
          <option value="cliente">Cliente</option>
          <option value="vendedor">Vendedor</option>
        </SelectField>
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
              go({ q: example });
            }}
          >
            {example}
          </button>
        ))}
      </p>
      {result.error ? <ErrorNote error={result.error} /> : null}
      {q && !result.data && !result.error ? <Loading label="Procurando…" /> : null}
      {result.data ? (
        result.data.hits.length === 0 ? (
          <Empty title="Nada encontrado">Tente outras palavras ou uma frase mais curta.</Empty>
        ) : (
          <>
            <p className="mb-3 text-xs text-grafite">
              {result.data.mode === "semantica"
                ? "Busca pelo sentido (modelo de embeddings) e pelas palavras."
                : "Busca só pelas palavras: o modelo de embeddings não está disponível nesta instalação."}
            </p>
            <ol className="space-y-3">
              {result.data.hits.map((hit) => (
                <li key={`${hit.conversation_id}-${hit.message.index_position}`}>
                  <Panel className="p-4">
                    <div className="mb-2 flex flex-wrap items-baseline justify-between gap-2">
                      <Link href={`/conversas/${hit.conversation_id}`} className="font-semibold underline-offset-2 hover:underline">
                        {hit.customer_label}
                        {hit.seller_name ? <span className="font-normal text-grafite"> · {hit.seller_name}</span> : null}
                      </Link>
                      <span className="numeros text-xs text-grafite">{formatDateTime(hit.message.sent_at)}</span>
                    </div>
                    <div className="space-y-1 border-l-2 border-linha pl-3">
                      {hit.before.map((m) => (
                        <Line key={m.index_position} message={m} />
                      ))}
                      <div className="-ml-3 border-l-2 border-sinal pl-2.5">
                        <Line message={hit.message} strong />
                      </div>
                      {hit.after.map((m) => (
                        <Line key={m.index_position} message={m} />
                      ))}
                    </div>
                  </Panel>
                </li>
              ))}
            </ol>
          </>
        )
      ) : null}
    </>
  );
}
