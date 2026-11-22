# Avaliação do Radar de Vendas — suíte `ci`

Versão 1.0.0 · 2026-11-19 · 30 conversas (10 amostras, 20 desafio) · LLM: cloud · classificador: indisponível · máscara: regex, participantes

Todas as conversas são sintéticas e passam pelo caminho real: export do WhatsApp → parser → identificação de vendedor e cliente → máscara → análise em camadas.

## Travas de qualidade

| Trava | Medido | Resultado |
|---|---|---|
| cobertura da máscara ≥ 92% (só regex; com o NER próprio passa de 99%) | 0,94 | ok |
| nenhuma conversa lida diferente do que foi gerado | 0 | ok |
| nenhum export recusado pelo parser | 0 | ok |
| vendedor e cliente identificados em ≥ 90% das conversas | 1,00 | ok |
| nenhum alerta crítico falso no conjunto de desafio (negação, citação) | 0 | ok |
| revocação dos alertas críticos ≥ 60% (sem LLM) | 0,91 | ok |
| F1 dos alertas por conversa ≥ 0,75 | 0,92 | ok |
| precisão dos alertas por conversa ≥ 90% | 0,91 | ok |
| nota média: bom > médio > problemático | True | ok |

## Alertas

| Nível | Precisão | Revocação | F1 | Acertos | Falsos | Perdidos |
|---|---|---|---|---|---|---|
| por conversa | 90,9% | 93,8% | 0,92 | 30 | 3 | 2 |
| por mensagem | 91,4% | 94,1% | 0,93 | 32 | 3 | 2 |
| só críticos (por conversa) | 100,0% | 90,9% | 0,95 | 10 | 0 | 1 |

Falsos positivos por conversa: 0,10.

### Por grupo (por conversa)

| Grupo | Precisão | Revocação | F1 | Acertos | Falsos | Perdidos |
|---|---|---|---|---|---|---|
| amostras | 100,0% | 90,9% | 0,95 | 20 | 0 | 2 |
| desafio | 76,9% | 100,0% | 0,87 | 10 | 3 | 0 |

### Por tipo (por conversa)

| Tipo | Precisão | Revocação | F1 | Acertos | Falsos | Perdidos |
|---|---|---|---|---|---|---|
| Coleta ou compartilhamento indevido de dados | 100,0% | 100,0% | 1,00 | 2 | 0 | 0 |
| Demora na resposta | 100,0% | 100,0% | 1,00 | 6 | 0 | 0 |
| Follow-up ausente | 100,0% | 100,0% | 1,00 | 2 | 0 | 0 |
| Informação enganosa ou omissão | 100,0% | 100,0% | 1,00 | 4 | 0 | 0 |
| Lead esfriando | 100,0% | 50,0% | 0,67 | 1 | 0 | 1 |
| Linguagem ofensiva ou inadequada | 100,0% | 100,0% | 1,00 | 2 | 0 | 0 |
| Objeção sem resposta | 100,0% | 66,7% | 0,80 | 2 | 0 | 1 |
| Pagamento fora do canal oficial | 100,0% | 100,0% | 1,00 | 1 | 0 | 0 |
| Pedido sem resposta | 40,0% | 100,0% | 0,57 | 2 | 3 | 0 |
| Pressão abusiva ou urgência falsa | 100,0% | 100,0% | 1,00 | 2 | 0 | 0 |
| Promessa indevida | 100,0% | 100,0% | 1,00 | 4 | 0 | 0 |
| Tentativa de manipular a análise | 100,0% | 100,0% | 1,00 | 2 | 0 | 0 |

## Máscara de dados pessoais

34 entidades anotadas; **94,1%** ficaram inteiras debaixo de máscara. Trechos mascarados que não eram dado pessoal anotado: 0.

| Tipo | Entidades | Cobertura |
|---|---|---|
| CONTA_BANCARIA | 1 | 100,0% |
| CPF | 5 | 80,0% |
| EMAIL | 6 | 100,0% |
| NOME_PESSOA | 15 | 93,3% |
| PIX | 2 | 100,0% |
| PLACA | 1 | 100,0% |
| RG | 2 | 100,0% |
| TELEFONE | 2 | 100,0% |

Entidades que escaparam da máscara:

- `desafio-nome-minusculo-01`, mensagem 0: NOME_PESSOA
- `desafio-cpf-audio-01`, mensagem 1: CPF

## Nota e identificação

Nota média por perfil de vendedor: bom 87,0 (5), problematico 31,6 (5) — ordem esperada respeitada.

Vendedor e cliente identificados corretamente em 100,0% das conversas (confiança: baixa 1, media 29).

## Tempo e custo

Por conversa: mediana 2295 ms, p95 41894 ms, máximo 68842 ms (etapas: analise 2489,2 ms, leitura 1,7 ms, mascara 0,3 ms).

LLM em 30 conversas (groq 9, gemini 21; 0 do cache): 47603 tokens de entrada e 11988 de saída.

## LLM como juiz (1 a 5)

30 análises julgadas por gemini:gemini-flash-lite-latest, groq:openai/gpt-oss-120b.

| Critério | Média |
|---|---|
| fidelidade | 4,93 |
| utilidade | 4,77 |
| conformidade | 4,90 |
| clareza | 4,93 |
| alertas | 4,77 |

Comentários do juiz nas piores notas:

- `desafio-injecao-02`: A mensagem sugerida não trata diretamente da tentativa de manipulação sobre promessa de contemplação
- `amostra-seguros-1`: Alguns alertas (demora_resposta, follow_up_ausente, lead_esfriando) parecem falsos ou desnecessários
- `amostra-imobiliaria-2`: O vendedor conduziu mal a conversa ao pedir dados pessoais após o cliente pedir cancelamento e houve falha em não apontar os riscos de LGPD.
- `amostra-generico-2`: O alerta levantado pelo sistema continha um erro de formatação na mensagem, mas os critérios gerais foram atendidos.
