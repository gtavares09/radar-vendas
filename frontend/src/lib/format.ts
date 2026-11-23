/** Formatação em português para o painel. */

const SEVERITY: Record<string, string> = { critico: "Crítico", atencao: "Atenção", info: "Info" };
const STATUS: Record<string, string> = {
  aberto: "Aberto",
  em_revisao: "Em revisão",
  confirmado: "Confirmado",
  resolvido: "Resolvido",
  falso_positivo: "Falso positivo",
};
const ROLE: Record<string, string> = {
  admin: "Administração",
  gestor: "Gestão",
  vendedor: "Vendas",
  auditor: "Auditoria",
};
const STAGE: Record<string, string> = {
  primeiro_contato: "Primeiro contato",
  qualificacao: "Qualificação",
  apresentacao: "Apresentação",
  proposta: "Proposta",
  negociacao: "Negociação",
  fechamento: "Fechamento",
  pos_venda: "Pós-venda",
};
const SENTIMENT: Record<string, string> = {
  positivo: "Positivo",
  neutro: "Neutro",
  negativo: "Negativo",
};

/** Nomes dos tipos de alerta e rótulos, na ordem em que aparecem nos filtros. */
export const TYPE_LABELS: Record<string, string> = {
  promessa_indevida: "Promessa indevida",
  informacao_enganosa: "Informação enganosa ou omissão",
  pressao_abusiva: "Pressão abusiva",
  pagamento_fora_canal: "Pagamento fora do canal",
  linguagem_inadequada: "Linguagem inadequada",
  dados_pessoais_indevidos: "Dados pessoais indevidos",
  pedido_pendente: "Pedido sem resposta",
  objecao_sem_resposta: "Objeção sem resposta",
  sinal_compra_ignorado: "Sinal de compra ignorado",
  cliente_sem_resposta: "Cliente sem resposta",
  retorno_nao_cumprido: "Retorno prometido não cumprido",
  lead_esfriando: "Lead esfriando",
  follow_up_ausente: "Follow-up ausente",
  demora_resposta: "Demora na resposta",
  tentativa_manipulacao: "Tentativa de manipular a análise",
  objecao_preco: "Objeção de preço",
  objecao_confianca: "Objeção de confiança",
  objecao_prazo: "Objeção de prazo",
  objecao_vou_pensar: "Objeção \"vou pensar\"",
  objecao_concorrente: "Objeção de concorrente",
  objecao_cancelamento: "Objeção de cancelamento",
  sinal_compra: "Sinal de compra",
  pedido_cliente: "Pedido do cliente",
};

/** Tipos que viram alerta (os demais são rótulos de mensagem). */
export const ALERT_TYPES = [
  "promessa_indevida",
  "informacao_enganosa",
  "pressao_abusiva",
  "pagamento_fora_canal",
  "linguagem_inadequada",
  "dados_pessoais_indevidos",
  "pedido_pendente",
  "objecao_sem_resposta",
  "sinal_compra_ignorado",
  "cliente_sem_resposta",
  "retorno_nao_cumprido",
  "lead_esfriando",
  "follow_up_ausente",
  "demora_resposta",
  "tentativa_manipulacao",
] as const;

export const typeLabel = (value: string) => TYPE_LABELS[value] ?? value.replaceAll("_", " ");

export const severityLabel = (value: string) => SEVERITY[value] ?? value;
export const statusLabel = (value: string) => STATUS[value] ?? value;
export const roleLabel = (value: string) => ROLE[value] ?? value;
export const stageLabel = (value: string | null | undefined) => (value ? (STAGE[value] ?? value) : "—");
export const sentimentLabel = (value: string | null | undefined) =>
  value ? (SENTIMENT[value] ?? value) : "—";

const OUTCOME: Record<string, string> = { ganha: "Venda ganha", perdida: "Venda perdida" };
const CHANCE: Record<string, string> = { alta: "Alta", media: "Média", baixa: "Baixa" };

/** Motivos de perda, na ordem do formulário (iguais aos da API). */
export const LOSS_REASONS: { value: string; label: string }[] = [
  { value: "preco", label: "Preço" },
  { value: "concorrente", label: "Fechou com concorrente" },
  { value: "sumiu", label: "Cliente sumiu" },
  { value: "desistiu", label: "Desistiu da compra" },
  { value: "sem_perfil", label: "Sem perfil ou crédito" },
  { value: "outro", label: "Outro motivo" },
];

export const outcomeLabel = (value: string | null | undefined) => (value ? (OUTCOME[value] ?? value) : "Em aberto");
export const chanceLabel = (value: string | null | undefined) => (value ? (CHANCE[value] ?? value) : "—");
export const lossReasonLabel = (value: string | null | undefined) =>
  value ? (LOSS_REASONS.find((r) => r.value === value)?.label ?? value) : "";

/** "R$ 1.150,50". */
export function formatMoney(value: number | null | undefined): string {
  if (value === null || value === undefined) return "—";
  return new Intl.NumberFormat("pt-BR", { style: "currency", currency: "BRL" }).format(value);
}

/**
 * Valor digitado em reais ("1.150,50", "R$ 980", "1150.5"). Vazio é ``null``; inválido é
 * ``undefined``.
 */
export function parseMoney(text: string): number | null | undefined {
  let clean = text.replace(/r\$/i, "").replace(/\s/g, "");
  if (!clean) return null;
  if (clean.includes(",")) clean = clean.replace(/\./g, "").replace(",", ".");
  else if (/^\d{1,3}(\.\d{3})+$/.test(clean)) clean = clean.replace(/\./g, "");
  if (!/^\d+(\.\d{1,2})?$/.test(clean)) return undefined;
  return Number(clean);
}

/** "1 conversa", "3 conversas". */
export function plural(count: number, one: string, many: string): string {
  return `${count} ${count === 1 ? one : many}`;
}

export function formatScore(value: number | null | undefined): string {
  return value === null || value === undefined ? "—" : String(Math.round(value));
}

export function formatDateTime(iso: string, timeZone?: string): string {
  const text = new Intl.DateTimeFormat("pt-BR", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    timeZone,
  }).format(new Date(iso));
  return text.replace(", ", " ");
}

export function formatTime(iso: string): string {
  return new Intl.DateTimeFormat("pt-BR", { hour: "2-digit", minute: "2-digit" }).format(new Date(iso));
}

export function formatDay(iso: string, timeZone?: string): string {
  // Data sem hora ("2026-11-05") é um dia do calendário, não a meia-noite UTC: lida como UTC,
  // apareceria como o dia anterior em qualquer fuso a oeste de Greenwich (o Brasil inteiro).
  const dateOnly = /^\d{4}-\d{2}-\d{2}$/.test(iso);
  return new Intl.DateTimeFormat("pt-BR", {
    day: "2-digit",
    month: "short",
    year: "numeric",
    timeZone: dateOnly ? "UTC" : timeZone,
  }).format(new Date(iso));
}

export function relativeTime(iso: string, now: Date = new Date()): string {
  const minutes = Math.round((now.getTime() - new Date(iso).getTime()) / 60000);
  if (minutes < 1) return "agora";
  if (minutes < 60) return `há ${minutes} min`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `há ${hours} h`;
  const days = Math.round(hours / 24);
  return days === 1 ? "há 1 dia" : `há ${days} dias`;
}
