"use client";

import { BookMarked, MessageSquareQuote, Trash2 } from "lucide-react";
import Link from "next/link";
import { type FormEvent, useState } from "react";
import useSWR from "swr";

import { COACH_LABELS, ReplyResult } from "@/components/coach";
import { WeeklyTrend } from "@/components/trend";
import { Button, Empty, ErrorNote, FIELD, Loading, Meter, PageTitle, Panel, ScoreBadge, SectionTitle, SelectField } from "@/components/ui";
import { api, type Schemas, unwrap, unwrapEmpty } from "@/lib/api/client";
import { can, useMe, usePlaybooks } from "@/lib/api/hooks";
import { formatDateTime, plural } from "@/lib/format";

const options = { revalidateOnFocus: false };

export function CoachView() {
  const { data: me } = useMe();
  const mine = useSWR(me ? "coach-me" : null, () => unwrap(api.GET("/api/v1/coach/me")), options);
  if (mine.error) return <ErrorNote error={mine.error} />;
  if (!mine.data || !me) return <Loading />;
  const data = mine.data;
  return (
    <>
      <PageTitle
        title="Coach"
        lead="Sua evolução, o feedback da gestão, um lugar para treinar respostas difíceis e as respostas que a equipe já acertou."
      />
      <div className="space-y-10">
        {data.performance ? <MyProgress performance={data.performance} /> : null}
        {data.notes.length ? <MyNotes notes={data.notes} unread={data.unread_notes} /> : null}
        <Practice />
        <Library canCurate={can(me, "revisar")} />
      </div>
    </>
  );
}

function MyProgress({ performance }: { performance: Schemas["SellerPerformanceOut"] }) {
  return (
    <section aria-labelledby="evolucao">
      <SectionTitle id="evolucao" aside={<ScoreBadge score={performance.average_score} size="lg" />}>
        Minha evolução
      </SectionTitle>
      <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_20rem]">
        <Panel className="p-5">
          <WeeklyTrend weeks={performance.weekly} />
          <p className="mt-2 text-xs text-grafite">
            {plural(performance.conversations, "conversa analisada", "conversas analisadas")}.
          </p>
        </Panel>
        <Panel className="space-y-3 p-5">
          <h3 className="font-bold">Critérios da nota</h3>
          {performance.criteria.map((criterion) => (
            <div key={criterion.id} className="text-sm">
              <div className="mb-1 flex justify-between gap-2">
                <span>{criterion.label}</span>
                <span className="numeros text-grafite">
                  {criterion.average_points.toLocaleString("pt-BR")}/{criterion.maximum}
                </span>
              </div>
              <Meter value={criterion.average_points} maximum={criterion.maximum} label={criterion.label} />
            </div>
          ))}
        </Panel>
      </div>
      {performance.improvements.length ? (
        <Panel className="mt-4 p-5">
          <h3 className="font-bold">O que mais aparece para melhorar</h3>
          <ul className="mt-2 list-disc space-y-1 pl-5 text-sm">
            {performance.improvements.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </Panel>
      ) : null}
    </section>
  );
}

function MyNotes({ notes, unread }: { notes: Schemas["MyNoteOut"][]; unread: number }) {
  return (
    <section aria-labelledby="notas">
      <SectionTitle id="notas" aside={unread ? <span className="text-sm font-semibold text-sinal-forte">{plural(unread, "novo", "novos")}</span> : null}>
        Feedback da gestão
      </SectionTitle>
      <Panel className="divide-y divide-linha">
        {notes.map((note) => (
          <article key={note.id} className="p-4 text-sm">
            <p className="leading-relaxed">{note.text}</p>
            <p className="mt-1 text-xs text-grafite">
              {note.author_name} · {formatDateTime(note.created_at)} ·{" "}
              <Link href={`/conversas/${note.conversation_id}`} className="font-semibold underline underline-offset-2">
                conversa com {note.customer_label}
              </Link>
              {note.read_at ? "" : " · novo"}
            </p>
          </article>
        ))}
      </Panel>
    </section>
  );
}

function Practice() {
  const playbooks = usePlaybooks();
  const [text, setText] = useState("");
  const [playbook, setPlaybook] = useState("");
  const [reply, setReply] = useState<Schemas["ReplyOut"] | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function ask(event: FormEvent) {
    event.preventDefault();
    setPending(true);
    setError(null);
    try {
      setReply(await unwrap(api.POST("/api/v1/coach/reply", { body: { text, playbook: playbook || undefined } })));
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : "Não foi possível pensar numa resposta.");
    } finally {
      setPending(false);
    }
  }

  return (
    <section aria-labelledby="treinar">
      <SectionTitle id="treinar">Como eu responderia isso?</SectionTitle>
      <Panel className="grid gap-5 p-5 lg:grid-cols-2">
        <form onSubmit={ask} className="space-y-3">
          <label className="flex flex-col gap-1 text-[0.8rem] font-medium text-grafite">
            O que o cliente disse
            <textarea
              required
              rows={4}
              value={text}
              onChange={(e) => setText(e.target.value)}
              placeholder="ex.: Achei caro, vi mais barato na concorrência"
              className={FIELD}
            />
          </label>
          <SelectField label="Setor" value={playbook} onChange={(e) => setPlaybook(e.target.value)}>
            <option value="">O da empresa</option>
            {playbooks.data?.map((p) => (
              <option key={p.slug} value={p.slug}>
                {p.name}
              </option>
            ))}
          </SelectField>
          <Button type="submit" variant="primary" disabled={pending || !text.trim()}>
            <MessageSquareQuote aria-hidden size={16} /> {pending ? "Pensando…" : "Sugerir resposta"}
          </Button>
          <p className="text-xs text-grafite">Dados pessoais que você colar são mascarados antes de qualquer análise.</p>
          {error ? <p role="alert" className="text-sm text-critico">{error}</p> : null}
        </form>
        <div aria-live="polite">{reply ? <ReplyResult reply={reply} /> : <p className="text-sm text-grafite">A sugestão aparece aqui, com as dicas do setor e as respostas que a gestão já aprovou.</p>}</div>
      </Panel>
    </section>
  );
}

function Library({ canCurate }: { canCurate: boolean }) {
  const [label, setLabel] = useState("");
  const library = useSWR(["library", label], () =>
    unwrap(api.GET("/api/v1/coach/library", { params: { query: { label: label || undefined } } })),
  options);
  const candidates = useSWR(canCurate ? "library-candidates" : null, () => unwrap(api.GET("/api/v1/coach/library/candidates")), options);

  async function approve(candidate: Schemas["CandidateOut"]) {
    await unwrap(
      api.POST("/api/v1/coach/library", {
        body: { conversation_id: candidate.conversation_id, message_index: candidate.message_index, label: candidate.label },
      }),
    );
    await Promise.all([library.mutate(), candidates.mutate()]);
  }

  async function remove(id: string) {
    if (!window.confirm("Tirar esta resposta da biblioteca?")) return;
    await unwrapEmpty(api.DELETE("/api/v1/coach/library/{example_id}", { params: { path: { example_id: id } } }));
    await library.mutate();
  }

  return (
    <section aria-labelledby="biblioteca">
      <SectionTitle
        id="biblioteca"
        aside={
          <SelectField label="Situação" value={label} onChange={(e) => setLabel(e.target.value)}>
            <option value="">Todas</option>
            {COACH_LABELS.map((item) => (
              <option key={item.value} value={item.value}>
                {item.label}
              </option>
            ))}
          </SelectField>
        }
      >
        <span className="inline-flex items-center gap-2">
          <BookMarked aria-hidden size={18} /> Biblioteca de boas respostas
        </span>
      </SectionTitle>
      {library.data?.length ? (
        <ul className="grid gap-3 md:grid-cols-2">
          {library.data.map((example) => (
            <li key={example.id}>
              <Panel className="h-full space-y-2 p-4 text-sm">
                <p className="text-xs font-semibold tracking-wide text-grafite uppercase">{example.label_name}</p>
                <p className="text-grafite">Cliente: “{example.situation}”</p>
                <p className="rounded-[var(--radius-bolha)] rounded-tr-sm bg-bolha-vendedor px-3 py-2 leading-relaxed">{example.answer}</p>
                {example.note ? <p className="text-xs text-grafite">{example.note}</p> : null}
                {canCurate ? (
                  <Button variant="quiet" onClick={() => remove(example.id)} aria-label="Tirar da biblioteca">
                    <Trash2 aria-hidden size={15} /> Tirar
                  </Button>
                ) : null}
              </Panel>
            </li>
          ))}
        </ul>
      ) : library.data ? (
        <Empty title="A biblioteca ainda está vazia">
          {canCurate
            ? "Na conversa, use “Guardar como boa resposta” numa mensagem do vendedor, ou aprove as sugestões abaixo."
            : "Quando a gestão marcar boas respostas da equipe, elas aparecem aqui."}
        </Empty>
      ) : (
        <Loading />
      )}
      {canCurate && candidates.data?.length ? (
        <div className="mt-6">
          <h3 className="mb-2 font-bold">Sugestões da análise</h3>
          <p className="mb-3 text-sm text-grafite">Respostas que a análise avaliou como boas e ainda não estão na biblioteca.</p>
          <ul className="space-y-2">
            {candidates.data.slice(0, 8).map((candidate) => (
              <li key={`${candidate.conversation_id}-${candidate.message_index}`}>
                <Panel className="flex flex-wrap items-start gap-3 p-4 text-sm">
                  <div className="min-w-0 flex-1">
                    <p className="text-xs text-grafite">
                      {candidate.label_name} · {candidate.seller_name} · cliente: “{candidate.situation}”
                    </p>
                    <p className="mt-1">“{candidate.answer}”</p>
                  </div>
                  <Button onClick={() => approve(candidate)}>Guardar</Button>
                </Panel>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </section>
  );
}
