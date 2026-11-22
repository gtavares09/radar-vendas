import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { Schemas } from "@/lib/api/client";
import { formatMoney, parseMoney } from "@/lib/format";

import { SaleOutcomePanel } from "./sale-outcome";

type Conversation = Schemas["ConversationOut"];
type Analysis = Schemas["AnalysisOut"];

const conversation: Conversation = {
  id: "c1",
  seller: { id: "s1", display_name: "Carla" },
  customer_label: "Cliente 7F3A",
  source: "whatsapp_export",
  external_id: null,
  playbook: "consorcio",
  status: "analisada",
  status_detail: "",
  role_confidence: "alta",
  warnings: [],
  started_at: "2026-11-10T12:00:00Z",
  last_message_at: "2026-11-10T13:00:00Z",
  message_count: 4,
  seller_message_count: 2,
  customer_message_count: 2,
  audio_count: 0,
  created_at: "2026-11-10T13:00:00Z",
  score: 80,
  max_severity: null,
  open_alerts: 0,
  analyzed_at: "2026-11-10T13:01:00Z",
  outcome: null,
  outcome_at: null,
  outcome_value: null,
  outcome_reason: null,
  outcome_note: "",
  outcome_source: null,
  outcome_by_label: "",
  outcome_suggestion: null,
  chance: "alta",
};

const analysis = {
  chance: {
    level: "alta",
    points: 80,
    reasons: [
      { text: "o cliente quis fechar e teve o próximo passo", effect: 30 },
      { text: "o cliente não responde há 3 dias", effect: -10 },
    ],
  },
  outcome_suggestion: {
    result: "ganha",
    message_id: "m3",
    message_index: 2,
    evidence: "paguei a adesão",
    source: "regra",
  },
} as unknown as Analysis;

function panel(overrides: Partial<Parameters<typeof SaleOutcomePanel>[0]> = {}) {
  return (
    <SaleOutcomePanel
      conversation={conversation}
      analysis={analysis}
      canMark
      onChanged={vi.fn()}
      onShowMessage={vi.fn()}
      {...overrides}
    />
  );
}

function mockFetch(body: unknown = conversation) {
  const fetchMock = vi.fn<(request: Request) => Promise<Response>>(async () => Response.json(body));
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

describe("SaleOutcomePanel", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("venda em aberto mostra a chance com os motivos a favor e contra", () => {
    render(panel());
    expect(screen.getByText("Em aberto")).toBeInTheDocument();
    expect(screen.getByText("Chance de fechar")).toBeInTheDocument();
    expect(screen.getByText("Alta")).toBeInTheDocument();
    expect(screen.getByLabelText("a favor")).toBeInTheDocument();
    expect(screen.getByLabelText("contra")).toBeInTheDocument();
    // Sem sugestão pendente na conversa, a análise não mostra a caixa de confirmação.
    expect(screen.queryByText(/indica que a venda fechou/)).not.toBeInTheDocument();
  });

  it("marcar como perdida manda o motivo e o valor", async () => {
    const fetchMock = mockFetch();
    const onChanged = vi.fn();
    render(panel({ onChanged }));
    await userEvent.click(screen.getByRole("button", { name: /perdeu/i }));
    await userEvent.type(screen.getByLabelText(/valor perdido/i), "1.150,50");
    await userEvent.selectOptions(screen.getByLabelText(/motivo/i), "concorrente");
    await userEvent.click(screen.getByRole("button", { name: "Salvar" }));

    const request = fetchMock.mock.calls[0][0];
    expect(request.method).toBe("PUT");
    expect(new URL(request.url).pathname).toBe("/api/v1/conversations/c1/outcome");
    const body = await request.json();
    expect(body).toMatchObject({ result: "perdida", value: 1150.5, reason: "concorrente", closed_at: null });
    expect(onChanged).toHaveBeenCalled();
  });

  it("valor inválido não é enviado", async () => {
    const fetchMock = mockFetch();
    render(panel());
    await userEvent.click(screen.getByRole("button", { name: /ganhou/i }));
    await userEvent.type(screen.getByLabelText(/valor/i), "mil reais");
    await userEvent.click(screen.getByRole("button", { name: "Salvar" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Valor inválido");
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("sugestão do Radar: confirmar usa a sugestão e recusar some com ela", async () => {
    const fetchMock = mockFetch();
    const onShowMessage = vi.fn();
    render(panel({ conversation: { ...conversation, outcome_suggestion: "ganha" }, onShowMessage }));
    expect(screen.getByText("A conversa indica que a venda fechou")).toBeInTheDocument();
    // Com resultado sugerido, a chance de fechar não aparece (não acrescenta nada).
    expect(screen.queryByText("Chance de fechar")).not.toBeInTheDocument();
    expect(screen.getByText(/paguei a adesão/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Ver no texto" }));
    expect(onShowMessage).toHaveBeenCalledWith("m3");

    await userEvent.click(screen.getByRole("button", { name: "Confirmar venda ganha" }));
    const confirm = fetchMock.mock.calls[0][0];
    expect(await confirm.json()).toMatchObject({ result: "ganha", from_suggestion: true });

    await userEvent.click(screen.getByRole("button", { name: "Não foi isso" }));
    const reject = fetchMock.mock.calls[1][0];
    expect(reject.method).toBe("DELETE");
    expect(new URL(reject.url).pathname).toBe("/api/v1/conversations/c1/outcome-suggestion");
  });

  it("venda ganha mostra quem marcou e permite reabrir; quem só lê não mexe", async () => {
    const won: Conversation = {
      ...conversation,
      outcome: "ganha",
      outcome_at: "2026-11-12T15:00:00Z",
      outcome_value: 980,
      outcome_source: "sugestao",
      outcome_by_label: "Gustavo Gestor",
    };
    const fetchMock = mockFetch(won);
    const { rerender } = render(panel({ conversation: won }));
    expect(screen.getByText("Venda ganha")).toBeInTheDocument();
    expect(screen.getByText(/R\$\s?980,00/)).toBeInTheDocument();
    expect(screen.getByText(/Gustavo Gestor, confirmando a sugestão do Radar/)).toBeInTheDocument();
    expect(screen.queryByText(/Chance/)).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Reabrir a venda" }));
    expect(fetchMock.mock.calls[0][0].method).toBe("DELETE");

    rerender(panel({ conversation: won, canMark: false }));
    expect(screen.queryByRole("button", { name: "Reabrir a venda" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /ganhou/i })).not.toBeInTheDocument();
  });
});

describe("valores em reais", () => {
  it("lê o jeito brasileiro de escrever", () => {
    expect(parseMoney("")).toBeNull();
    expect(parseMoney("R$ 980")).toBe(980);
    expect(parseMoney("1.150,50")).toBe(1150.5);
    expect(parseMoney("1.150")).toBe(1150);
    expect(parseMoney("1150.5")).toBe(1150.5);
    expect(parseMoney("12,345")).toBeUndefined();
    expect(parseMoney("mil")).toBeUndefined();
    expect(formatMoney(1150.5)).toMatch(/R\$\s?1\.150,50/);
    expect(formatMoney(null)).toBe("—");
  });
});
