"use client";

import { ArrowDownRight, ArrowUpRight, FileDown, Sparkles } from "lucide-react";
import { useState } from "react";
import useSWR from "swr";

import { DownloadLink, Empty, ErrorNote, Loading, Meter, PageTitle, Panel, SectionTitle } from "@/components/ui";
import { api, unwrap } from "@/lib/api/client";
import { can, useMe } from "@/lib/api/hooks";
import { plural } from "@/lib/format";

import { SalesSection } from "./sales-section";

const PERIODS = [30, 90, 180];

function minutes(value: number | null | undefined): string {
  if (value === null || value === undefined) return "—";
  const total = Math.round(value);
  if (total < 60) return `${total} min`;
  const hours = Math.floor(total / 60);
  const rest = total % 60;
  return rest ? `${hours} h ${rest} min` : `${hours} h`;
}

export function InsightsView() {
  const { data: me } = useMe();
  const [days, setDays] = useState(30);
  const insights = useSWR(["team-insights", days], () =>
    unwrap(api.GET("/api/v1/insights/team", { params: { query: { days } } })),
  { revalidateOnFocus: false });

  return (
    <>
      <PageTitle
        title="Insights da equipe"
        lead="Padrões que só aparecem quando se olha todas as conversas juntas: quanto a equipe fecha e o que aparece nas vendas perdidas, as objeções que mais custam, quem as trata melhor e quem está demorando."
      >
        <div className="flex flex-wrap items-center gap-2">
          <div role="group" aria-label="Período" className="flex rounded-lg border border-linha bg-folha p-0.5">
            {PERIODS.map((value) => (
              <button
                key={value}
                type="button"
                aria-pressed={days === value}
                onClick={() => setDays(value)}
                className={`rounded-md px-3 py-1.5 text-sm font-semibold ${days === value ? "bg-tinta text-papel" : "text-grafite hover:text-tinta"}`}
              >
                {value} dias
              </button>
            ))}
          </div>
          {can(me, "exportar") ? (
            <>
              <DownloadLink href={`/api/v1/reports/team.pdf?days=${days}`}>
                <FileDown aria-hidden size={15} /> PDF da equipe
              </DownloadLink>
              <DownloadLink href="/api/v1/reports/alerts.csv">
                <FileDown aria-hidden size={15} /> Alertas (CSV)
              </DownloadLink>
            </>
          ) : null}
        </div>
      </PageTitle>
      {insights.error ? <ErrorNote error={insights.error} /> : null}
      {!insights.data && !insights.error ? <Loading /> : null}
      {insights.data ? (
        insights.data.conversations === 0 ? (
          <Empty title="Nenhuma conversa analisada no período">Importe conversas ou escolha um período maior.</Empty>
        ) : (
          <div className="space-y-8">
            <Panel className="p-5">
              <SectionTitle>
                <span className="inline-flex items-center gap-2">
                  <Sparkles aria-hidden size={18} className="text-sinal-forte" /> Para a reunião da equipe
                </span>
              </SectionTitle>
              <p className="mb-3 text-sm text-grafite">
                {plural(insights.data.conversations, "conversa", "conversas")} nos {days} dias até{" "}
                {new Date(`${insights.data.reference_date}T12:00:00`).toLocaleDateString("pt-BR")} (
                {insights.data.previous_conversations} no período anterior).
              </p>
              {insights.data.highlights.length ? (
                <ul className="list-disc space-y-1.5 pl-5 text-[0.95rem] leading-relaxed">
                  {insights.data.highlights.map((line) => (
                    <li key={line}>{line}</li>
                  ))}
                </ul>
              ) : (
                <p className="text-sm text-grafite">Nada fora do comum neste período.</p>
              )}
            </Panel>

            <SalesSection sales={insights.data.sales} days={days} />

            {insights.data.objections.length ? (
              <section aria-labelledby="objecoes">
                <SectionTitle id="objecoes">Objeções</SectionTitle>
                <Panel className="overflow-x-auto">
                  <table className="w-full min-w-[40rem] text-left text-sm">
                    <thead className="border-b border-linha text-xs text-grafite">
                      <tr>
                        <th className="px-4 py-2.5 font-medium">Objeção</th>
                        <th className="px-4 py-2.5 font-medium">Em quantas conversas</th>
                        <th className="w-56 px-4 py-2.5 font-medium">Respondida</th>
                        <th className="px-4 py-2.5 font-medium">Sem resposta</th>
                        <th className="px-4 py-2.5 font-medium">Quem se sai melhor</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-linha">
                      {insights.data.objections.map((row) => (
                        <tr key={row.type}>
                          <td className="px-4 py-2.5 font-semibold">{row.label}</td>
                          <td className="numeros px-4 py-2.5">
                            {row.conversations} ({row.share_of_conversations}%)
                          </td>
                          <td className="px-4 py-2.5">
                            <div className="flex items-center gap-2">
                              <span className="numeros w-10">{row.answered_pct}%</span>
                              <div className="flex-1">
                                <Meter value={row.answered_pct} maximum={100} label={`${row.label}: respondida`} />
                              </div>
                              {row.bem_pct ? <span className="numeros text-xs text-grafite">{row.bem_pct}% bem</span> : null}
                            </div>
                          </td>
                          <td className={`numeros px-4 py-2.5 ${row.sem_resposta_pct >= 20 ? "font-semibold text-critico" : ""}`}>
                            {row.sem_resposta_pct}%
                          </td>
                          <td className="px-4 py-2.5">
                            {row.best_seller ? `${row.best_seller} (${row.best_seller_pct}% adequadas)` : <span className="text-grafite">ninguém se destaca</span>}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </Panel>
              </section>
            ) : null}

            <div className="grid gap-6 lg:grid-cols-2">
              <section aria-labelledby="tendencia">
                <SectionTitle id="tendencia">Alertas em relação ao período anterior</SectionTitle>
                <Panel className="divide-y divide-linha">
                  {insights.data.alerts.slice(0, 10).map((row) => (
                    <div key={row.type} className="flex items-center justify-between gap-3 px-4 py-2.5 text-sm">
                      <span>{row.label}</span>
                      <span className="numeros flex items-center gap-2">
                        <span className="text-grafite">{row.previous} →</span>
                        <strong>{row.current}</strong>
                        {row.change > 0 ? (
                          <span className="inline-flex items-center text-critico">
                            <ArrowUpRight aria-hidden size={15} />+{row.change}
                          </span>
                        ) : row.change < 0 ? (
                          <span className="inline-flex items-center text-ok">
                            <ArrowDownRight aria-hidden size={15} />
                            {row.change}
                          </span>
                        ) : null}
                      </span>
                    </div>
                  ))}
                </Panel>
              </section>
              <section aria-labelledby="habitos">
                <SectionTitle id="habitos">Tempo de resposta e pedidos</SectionTitle>
                <Panel className="overflow-x-auto">
                  <table className="w-full text-left text-sm">
                    <thead className="border-b border-linha text-xs text-grafite">
                      <tr>
                        <th className="px-4 py-2.5 font-medium">Vendedor</th>
                        <th className="px-4 py-2.5 font-medium">Mediana para responder</th>
                        <th className="px-4 py-2.5 font-medium">Pedidos sem resposta</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-linha">
                      {insights.data.sellers.map((row) => (
                        <tr key={row.seller_id}>
                          <td className="px-4 py-2.5 font-semibold">{row.name}</td>
                          <td className="numeros px-4 py-2.5">{minutes(row.median_reply_minutes)}</td>
                          <td className="numeros px-4 py-2.5">
                            {row.requests_unanswered} de {row.requests}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                  <p className="px-4 py-2 text-xs text-grafite">
                    Mediana da equipe: {minutes(insights.data.team_median_reply_minutes)} úteis.
                  </p>
                </Panel>
              </section>
            </div>
          </div>
        )
      ) : null}
    </>
  );
}
