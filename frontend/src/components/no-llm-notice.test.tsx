import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { NoLLMNotice } from "./no-llm-notice";

describe("NoLLMNotice", () => {
  it("some quando há LLM", () => {
    const { container } = render(<NoLLMNotice llm={{ mode: "cloud", tenant_mode: "herdar", available: true }} canConfigure />);
    expect(container).toBeEmptyDOMElement();
  });

  it("sem chave no servidor explica o que configurar", () => {
    render(<NoLLMNotice llm={{ mode: "cloud", tenant_mode: "herdar", available: false }} canConfigure />);
    expect(screen.getByText("A análise está rodando sem LLM")).toBeInTheDocument();
    expect(screen.getByText(/nenhuma chave configurada/)).toBeInTheDocument();
    expect(screen.getByText(/Groq, Gemini ou OpenRouter/)).toBeInTheDocument();
  });

  it("desligado pela empresa leva às configurações de quem pode mudar", () => {
    const { rerender } = render(
      <NoLLMNotice llm={{ mode: "off", tenant_mode: "off", available: false }} canConfigure />,
    );
    expect(screen.getByRole("link", { name: "Ligar o LLM nas configurações" })).toHaveAttribute(
      "href",
      "/configuracoes",
    );
    rerender(<NoLLMNotice llm={{ mode: "off", tenant_mode: "off", available: false }} canConfigure={false} />);
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
    rerender(<NoLLMNotice llm={{ mode: "off", tenant_mode: "herdar", available: false }} canConfigure />);
    expect(screen.getByText(/RADAR_LLM_MODE=off/)).toBeInTheDocument();
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
  });
});
