import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { Schemas } from "@/lib/api/client";

import { AnswerText, AskPanel } from "./ask-panel";

type Source = Schemas["AskSourceOut"];

const source = (ref: string, cited: boolean): Source => ({
  ref,
  cited,
  conversation_id: `conv-${ref}`,
  message_id: `msg-${ref}`,
  customer_label: `Cliente ${ref}`,
  seller_name: "Carla Mendes",
  sent_at: "2026-11-10T13:00:00Z",
  excerpt: [
    { sender: "cliente", text: "Achei caro, meu cpf é [CPF]" },
    { sender: "vendedor", text: "Tenho uma parcela menor" },
  ],
  summary: "nota 62; venda perdida (preço)",
});

function answer(overrides: Partial<Schemas["AskOut"]> = {}): Schemas["AskOut"] {
  return {
    question: "Por que perdemos vendas?",
    answer: "O preço pesa [C1]. Quem oferece parcela menor fecha [C2].",
    mode: "llm",
    confidence: "media",
    period_days: 90,
    facts: ["Período: 90 dias até 2026-11-12; 27 conversas analisadas; nota média 77 (0 a 100)."],
    sources: [source("C1", true), source("C2", true), source("C3", false)],
    seller_names: [],
    provider: "groq",
    llm_error: null,
    ...overrides,
  };
}

describe("AnswerText", () => {
  it("cada citação vira link para a conversa; citação desconhecida fica como texto", () => {
    render(<AnswerText text="Veja [C1] e [C9]." sources={[source("C1", true)]} />);
    expect(screen.getByRole("link", { name: "Conversa C1" })).toHaveAttribute("href", "#fonte-C1");
    expect(screen.queryByRole("link", { name: "Conversa C9" })).not.toBeInTheDocument();
  });
});

describe("AskPanel", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("pergunta, mostra a resposta, as citadas primeiro e os números", async () => {
    const fetchMock = vi.fn<(request: Request) => Promise<Response>>(async () => Response.json(answer()));
    vi.stubGlobal("fetch", fetchMock);
    render(<AskPanel />);
    await userEvent.type(screen.getByRole("textbox"), "Por que perdemos vendas?");
    await userEvent.click(screen.getByRole("button", { name: /perguntar/i }));

    const request = fetchMock.mock.calls[0][0];
    expect(new URL(request.url).pathname).toBe("/api/v1/search/ask");
    expect(await request.json()).toEqual({ question: "Por que perdemos vendas?", days: 90 });
    expect(await screen.findByText("Resposta")).toBeInTheDocument();
    expect(screen.getByText("confiança média")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Conversas citadas" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Outras conversas encontradas" })).toBeInTheDocument();
    const links = screen.getAllByRole("link", { name: "Abrir na conversa" });
    expect(links[0]).toHaveAttribute("href", "/conversas/conv-C1#m-msg-C1");
    expect(screen.getByText(/27 conversas analisadas/)).toBeInTheDocument();
  });

  it("sem LLM explica e mostra os números abertos", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        Response.json(answer({ mode: "sem_llm", answer: "", confidence: null, sources: [source("C1", false)] })),
      ),
    );
    render(<AskPanel />);
    await userEvent.click(screen.getByRole("button", { name: "Quem está demorando para responder?" }));
    expect(await screen.findByText("Sem LLM, o Radar não escreve a resposta.")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Conversas mais parecidas com a pergunta" })).toBeInTheDocument();
    expect(screen.getByText(/27 conversas analisadas/)).toBeVisible();
  });
});
