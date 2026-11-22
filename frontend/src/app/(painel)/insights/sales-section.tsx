import { ArrowUpRight } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";

import { Meter, Panel, SectionTitle } from "@/components/ui";
import type { Schemas } from "@/lib/api/client";
import { formatMoney, plural } from "@/lib/format";

type Sales = Schemas["SalesInsightsOut"];

function Figure({ label, children, note }: { label: string; children: ReactNode; note?: ReactNode }) {
  return (
    <div className="min-w-0 px-4 py-3">
      <p className="text-xs font-medium text-grafite">{label}</p>
      <p className="numeros mt-0.5 font-display text-2xl font-bold">{children}</p>
      {note ? <p className="mt-0.5 text-xs text-grafite">{note}</p> : null}
    </div>
  );
}

const CHANCES: ["alta" | "media" | "baixa", string, "ok" | "atencao" | "critico"][] = [
  ["alta", "Alta", "ok"],
  ["media", "Média", "atencao"],
  ["baixa", "Baixa", "critico"],
];

function rate(value: number | null | undefined): string {
  return value === null || value === undefined ? "—" : `${value}%`;
}

/**
 * Resultado das vendas no período: quanto a equipe fecha, quem fecha mais, por que perde, o que
 * aparece mais nas perdidas e o funil das vendas em aberto (pela etapa e pela chance).
 */
export function SalesSection({ sales, days }: { sales: Sales; days: number }) {
  const decided = sales.won + sales.lost;
  // Sem LLM a etapa não é estimada: aí só a chance organiza as vendas em aberto.
  const staged = sales.funnel.filter((row) => row.stage !== "sem_etapa");
  const largestStage = Math.max(1, ...staged.map((row) => row.open));
  return (
    <section aria-labelledby="vendas" className="space-y-4">
      <SectionTitle
        id="vendas"
        aside={
          sales.pending_suggestions ? (
            <Link
              href="/conversas?venda=confirmar"
              className="inline-flex items-center gap-1 text-sm font-medium text-tinta-suave underline underline-offset-2 hover:text-tinta"
            >
              {plural(sales.pending_suggestions, "resultado para confirmar", "resultados para confirmar")}
              <ArrowUpRight aria-hidden size={14} />
            </Link>
          ) : null
        }
      >
        Vendas
      </SectionTitle>

      <Panel className="grid grid-cols-2 divide-linha sm:grid-cols-4 sm:divide-x">
        <Figure
          label="Taxa de fechamento"
          note={
            sales.previous_win_rate !== null && sales.previous_win_rate !== undefined
              ? `${sales.previous_win_rate}% nos ${days} dias anteriores`
              : decided
                ? "sem resultado no período anterior"
                : undefined
          }
        >
          {rate(sales.win_rate)}
        </Figure>
        <Figure label="Ganhas e perdidas" note={decided ? `de ${plural(decided, "venda", "vendas")} com resultado` : undefined}>
          {sales.won} <span className="text-base font-semibold text-grafite">/ {sales.lost}</span>
        </Figure>
        {sales.won_value != null ? (
          <Figure label="Valor das vendas ganhas">{formatMoney(sales.won_value)}</Figure>
        ) : (
          <Figure
            label="Resultados para confirmar"
            note={
              sales.pending_suggestions ? (
                <Link href="/conversas?venda=confirmar" className="underline underline-offset-2">
                  ver as conversas
                </Link>
              ) : (
                "o Radar sugere quando a conversa mostra o resultado"
              )
            }
          >
            {sales.pending_suggestions}
          </Figure>
        )}
        <Figure
          label="Em aberto"
          note={
            sales.open_high ? (
              <Link href="/conversas?venda=alta" className="underline underline-offset-2">
                {sales.open_high} com chance alta
              </Link>
            ) : (
              "nenhuma com chance alta"
            )
          }
        >
          {sales.open}
        </Figure>
      </Panel>

      {decided === 0 ? (
        <p className="text-sm text-grafite">
          Nenhuma venda com resultado marcado nestes {days} dias. Marque “Ganhou” ou “Perdeu” na conversa, ou
          confirme os resultados que o Radar sugere, para ver aqui quanto a equipe fecha e o que aparece nas
          vendas perdidas.
        </p>
      ) : null}

      <div className="grid items-start gap-6 lg:grid-cols-2">
        {sales.sellers.length ? (
          <Panel aria-labelledby="vendas-por-vendedor" className="overflow-x-auto">
            <h3 id="vendas-por-vendedor" className="px-4 pt-3.5 font-bold">
              Por vendedor
            </h3>
            <table className="mt-1 w-full text-left text-sm">
              <thead className="border-b border-linha text-xs text-grafite">
                <tr>
                  <th className="px-4 py-2 font-medium">Vendedor</th>
                  <th className="px-3 py-2 text-right font-medium">Ganhas</th>
                  <th className="px-3 py-2 text-right font-medium">Perdidas</th>
                  <th className="px-4 py-2 font-medium">Fechamento</th>
                  <th className="px-4 py-2 text-right font-medium whitespace-nowrap">Chance alta</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-linha">
                {sales.sellers.map((row) => (
                  <tr key={row.seller_id}>
                    <td className="px-4 py-2.5 font-semibold">
                      <Link href={`/vendedores/${row.seller_id}`} className="hover:underline">
                        {row.name}
                      </Link>
                    </td>
                    <td className="numeros px-3 py-2.5 text-right">
                      {row.won}
                      {row.won_value != null ? (
                        <span className="block text-xs text-grafite">{formatMoney(row.won_value)}</span>
                      ) : null}
                    </td>
                    <td className="numeros px-3 py-2.5 text-right">{row.lost}</td>
                    <td className="min-w-28 px-4 py-2.5">
                      {row.win_rate !== null && row.win_rate !== undefined ? (
                        <div className="flex items-center gap-2">
                          <span className="numeros w-10">{row.win_rate}%</span>
                          <div className="min-w-10 flex-1">
                            <Meter value={row.win_rate} maximum={100} label={`${row.name}: fechamento`} />
                          </div>
                        </div>
                      ) : (
                        <span className="text-grafite">—</span>
                      )}
                    </td>
                    <td className="numeros px-4 py-2.5 text-right">{row.open_high}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </Panel>
        ) : null}

        {sales.lost_vs_won.length ? (
          <Panel aria-labelledby="nas-perdidas" className="p-4">
            <h3 id="nas-perdidas" className="font-bold">
              O que aparece mais nas vendas perdidas
            </h3>
            <ul className="mt-3 space-y-3 text-sm">
              {sales.lost_vs_won.map((row) => (
                <li key={row.type}>
                  <p className="font-semibold">{row.label}</p>
                  <div className="mt-1 grid grid-cols-[5.5rem_minmax(0,1fr)_2.5rem] items-center gap-x-2 gap-y-1 text-xs text-grafite">
                    <span>nas perdidas</span>
                    <Meter value={row.lost_pct} maximum={100} tone="critico" label={`${row.label}: nas perdidas`} />
                    <span className="numeros text-right">{row.lost_pct}%</span>
                    <span>nas ganhas</span>
                    <Meter value={row.won_pct} maximum={100} tone="ok" label={`${row.label}: nas ganhas`} />
                    <span className="numeros text-right">{row.won_pct}%</span>
                  </div>
                </li>
              ))}
            </ul>
            <p className="mt-3 text-xs text-grafite">
              Aparecer junto não prova que causou a perda; vale abrir as conversas e ver o que aconteceu.
            </p>
          </Panel>
        ) : decided ? (
          <Panel className="p-4 text-sm text-grafite">
            Com pelo menos 3 vendas ganhas e 3 perdidas no período, aqui aparece o que é mais comum nas
            perdidas (objeções, pedidos sem resposta, demora).
          </Panel>
        ) : null}

        {sales.loss_reasons.length ? (
          <Panel aria-labelledby="motivos" className="p-4">
            <h3 id="motivos" className="font-bold">
              Por que perdeu
            </h3>
            <ul className="mt-2 divide-y divide-linha text-sm">
              {sales.loss_reasons.map((row) => (
                <li key={row.reason} className="flex items-center justify-between gap-3 py-2">
                  <span>{row.label}</span>
                  <span className="numeros font-semibold">{row.count}</span>
                </li>
              ))}
            </ul>
          </Panel>
        ) : null}

        {sales.funnel.length ? (
          <Panel aria-labelledby="funil" className="p-4">
            <h3 id="funil" className="font-bold">
              Vendas em aberto
            </h3>
            <p className="mt-2 text-xs font-medium text-grafite">Pela chance de fechar</p>
            <ul className="mt-1.5 space-y-2 text-sm">
              {CHANCES.map(([level, label, tone]) => {
                const count = sales.funnel.reduce((sum, row) => sum + row[level], 0);
                return (
                  <li key={level} className="grid grid-cols-[3.5rem_minmax(0,1fr)_2rem] items-center gap-2">
                    <span>{label}</span>
                    <Meter value={count} maximum={Math.max(1, sales.open)} tone={tone} label={`Chance ${label}`} />
                    <span className="numeros text-right font-semibold">{count}</span>
                  </li>
                );
              })}
            </ul>
            {staged.length ? <p className="mt-4 text-xs font-medium text-grafite">Pela etapa da conversa</p> : null}
            <ul className="mt-1.5 space-y-2.5 text-sm">
              {staged.map((row) => (
                <li key={row.stage}>
                  <div className="flex items-baseline justify-between gap-3">
                    <span>{row.label}</span>
                    <span className="numeros text-xs text-grafite">
                      <strong className="text-sm text-tinta">{row.open}</strong>
                      {row.alta ? ` · ${row.alta} com chance alta` : ""}
                    </span>
                  </div>
                  <div className="mt-1">
                    <Meter value={row.open} maximum={largestStage} tone="tinta" label={`${row.label}: em aberto`} />
                  </div>
                </li>
              ))}
            </ul>
          </Panel>
        ) : null}
      </div>
    </section>
  );
}
