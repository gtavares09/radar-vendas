import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { ReplyResult } from "./coach";

const base = {
  label: "objecao_preco",
  label_name: "Objeção: preço",
  customer_text: "Achei caro, meu cpf é [CPF]",
  tips: ["Reconheça a objeção antes de oferecer alternativa."],
  avoid: ["Pressionar com prazo falso"],
  examples: [
    {
      id: "e1",
      label: "objecao_preco",
      label_name: "Objeção: preço",
      title: "Preço",
      situation: "Tá puxado pra mim",
      answer: "Entendo! Tenho um plano com parcela menor.",
      note: "Reconheceu e ofereceu alternativa",
      conversation_id: null,
      seller_id: null,
      is_active: true,
      created_at: "2026-11-19T10:00:00Z",
    },
  ],
  llm_error: null,
};

describe("ReplyResult", () => {
  it("mostra a resposta do LLM, as dicas, o que evitar e os exemplos aprovados", () => {
    render(<ReplyResult reply={{ ...base, suggestion: "Entendo! Posso simular uma parcela menor?", source: "llm" }} />);
    expect(screen.getByText("Uma resposta possível")).toBeInTheDocument();
    expect(screen.getByText("Entendo! Posso simular uma parcela menor?")).toBeInTheDocument();
    expect(screen.getByText("Por que funciona")).toBeInTheDocument();
    expect(screen.getByText("Pressionar com prazo falso")).toBeInTheDocument();
    expect(screen.getByText("Respostas que a gestão aprovou")).toBeInTheDocument();
    expect(screen.getByText(/Objeção: preço/)).toBeInTheDocument();
  });

  it("sem LLM explica de onde vêm as dicas", () => {
    render(<ReplyResult reply={{ ...base, suggestion: "", source: "playbook" }} />);
    expect(screen.queryByText("Uma resposta possível")).not.toBeInTheDocument();
    expect(screen.getByText("O que funciona neste setor")).toBeInTheDocument();
    expect(screen.getByText(/Sem LLM nesta empresa/)).toBeInTheDocument();
  });
});
