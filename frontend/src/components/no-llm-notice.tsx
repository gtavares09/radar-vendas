import { TriangleAlert } from "lucide-react";
import Link from "next/link";

/**
 * Sem LLM, as regras acertam o que apontam mas perdem boa parte do que é dito de outro jeito
 * (EVALS.md): a gestão precisa saber disso antes de confiar numa fila vazia.
 */
export function NoLLMNotice({
  llm,
  canConfigure,
}: {
  llm: { mode: string; tenant_mode: string; available: boolean };
  canConfigure: boolean;
}) {
  if (llm.available) return null;
  const off = llm.tenant_mode === "off";
  const reason = off
    ? " (desligado nas configurações da empresa). "
    : llm.mode === "off"
      ? " (desligado no servidor: RADAR_LLM_MODE=off). "
      : " (nenhuma chave configurada no servidor). ";
  return (
    <section
      aria-label="Análise sem LLM"
      className="mb-6 flex items-start gap-3 rounded-xl border border-atencao-forte/50 bg-atencao-marca/40 px-4 py-3 text-sm leading-relaxed"
    >
      <TriangleAlert aria-hidden size={18} className="mt-0.5 shrink-0 text-atencao" />
      <p>
        <strong>A análise está rodando sem LLM</strong>
        {reason}
        As regras acertam o que apontam, mas em conversas escritas de outro jeito acham cerca de um terço dos alertas,
        e o resumo, a sugestão de resposta e a etapa da venda ficam de fora.{" "}
        {off && canConfigure ? (
          <Link href="/configuracoes" className="font-medium underline underline-offset-2">
            Ligar o LLM nas configurações
          </Link>
        ) : (
          "Uma chave gratuita do Groq, Gemini ou OpenRouter no .env do servidor (ou o Ollama local) resolve."
        )}
      </p>
    </section>
  );
}
