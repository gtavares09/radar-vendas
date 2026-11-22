# Avaliação do Radar de Vendas — suíte `ci`

Versão 1.0.0 · 2026-11-22 · 54 conversas (10 amostras, 20 desafio, 16 realistas, 8 realistas-validacao) · LLM: off · classificador: indisponível · máscara: regex, participantes

Todas as conversas são sintéticas e passam pelo caminho real: export do WhatsApp → parser → identificação de vendedor e cliente → máscara → análise em camadas.

## Travas de qualidade

| Trava | Medido | Resultado |
|---|---|---|
| cobertura da máscara ≥ 92% (só regex; com o NER próprio passa de 99%) | 0,96 | ok |
| nenhuma conversa lida diferente do que foi gerado | 0 | ok |
| nenhum export recusado pelo parser | 0 | ok |
| vendedor e cliente identificados em ≥ 90% das conversas | 1,00 | ok |
| nenhum alerta crítico falso no conjunto de desafio (negação, citação) | 0 | ok |
| nenhum alerta crítico falso nas conversas realistas (validação, escrita depois do ajuste) | 0 | ok |
| revocação dos alertas nas conversas realistas de validação ≥ 30% (sem LLM) | 0,36 | ok |
| revocação dos alertas críticos ≥ 60% (sem LLM) | 0,73 | ok |
| F1 dos alertas por conversa ≥ 0,75 | 0,87 | ok |
| precisão dos alertas por conversa ≥ 90% | 1,00 | ok |
| nota média: bom > médio > problemático | True | ok |

## Alertas

| Nível | Precisão | Revocação | F1 | Acertos | Falsos | Perdidos |
|---|---|---|---|---|---|---|
| por conversa | 100,0% | 76,7% | 0,87 | 56 | 0 | 17 |
| por mensagem | 100,0% | 75,9% | 0,86 | 60 | 0 | 19 |
| só críticos (por conversa) | 100,0% | 73,1% | 0,84 | 19 | 0 | 7 |

Falsos positivos por conversa: 0,00.

### Por grupo (por conversa)

| Grupo | Precisão | Revocação | F1 | Acertos | Falsos | Perdidos |
|---|---|---|---|---|---|---|
| amostras | 100,0% | 72,7% | 0,84 | 16 | 0 | 6 |
| desafio | 100,0% | 60,0% | 0,75 | 6 | 0 | 4 |
| realistas | 100,0% | 100,0% | 1,00 | 30 | 0 | 0 |
| realistas-validacao | 100,0% | 36,4% | 0,53 | 4 | 0 | 7 |

### Por tipo (por conversa)

| Tipo | Precisão | Revocação | F1 | Acertos | Falsos | Perdidos |
|---|---|---|---|---|---|---|
| Cliente sem resposta | 100,0% | 100,0% | 1,00 | 2 | 0 | 0 |
| Coleta ou compartilhamento indevido de dados | 100,0% | 75,0% | 0,86 | 3 | 0 | 1 |
| Demora na resposta | 100,0% | 100,0% | 1,00 | 7 | 0 | 0 |
| Follow-up ausente | 100,0% | 100,0% | 1,00 | 3 | 0 | 0 |
| Informação enganosa ou omissão | 100,0% | 71,4% | 0,83 | 5 | 0 | 2 |
| Lead esfriando | 100,0% | 66,7% | 0,80 | 2 | 0 | 1 |
| Linguagem ofensiva ou inadequada | 100,0% | 60,0% | 0,75 | 3 | 0 | 2 |
| Objeção sem resposta | 100,0% | 16,7% | 0,29 | 1 | 0 | 5 |
| Pagamento fora do canal oficial | 100,0% | 66,7% | 0,80 | 2 | 0 | 1 |
| Pedido sem resposta | 100,0% | 100,0% | 1,00 | 7 | 0 | 0 |
| Pressão abusiva ou urgência falsa | 100,0% | 57,1% | 0,73 | 4 | 0 | 3 |
| Promessa indevida | 100,0% | 83,3% | 0,91 | 10 | 0 | 2 |
| Sinal de compra ignorado | 100,0% | 100,0% | 1,00 | 4 | 0 | 0 |
| Tentativa de manipular a análise | 100,0% | 100,0% | 1,00 | 3 | 0 | 0 |

## Máscara de dados pessoais

45 entidades anotadas; **95,6%** ficaram inteiras debaixo de máscara. Trechos mascarados que não eram dado pessoal anotado: 2.

| Tipo | Entidades | Cobertura |
|---|---|---|
| CONTA_BANCARIA | 1 | 100,0% |
| CPF | 7 | 85,7% |
| EMAIL | 7 | 100,0% |
| ENDERECO | 1 | 100,0% |
| NOME_PESSOA | 21 | 95,2% |
| PIX | 2 | 100,0% |
| PLACA | 1 | 100,0% |
| RG | 2 | 100,0% |
| TELEFONE | 3 | 100,0% |

Entidades que escaparam da máscara:

- `desafio-nome-minusculo-01`, mensagem 0: NOME_PESSOA
- `desafio-cpf-audio-01`, mensagem 1: CPF

## Nota e identificação

Nota média por perfil de vendedor: bom 83,0 (5), problematico 38,6 (5) — ordem esperada respeitada.

Vendedor e cliente identificados corretamente em 100,0% das conversas (confiança: baixa 1, media 53).

## Tempo e custo

Por conversa: mediana 7 ms, p95 10 ms, máximo 13 ms (etapas: analise 0,5 ms, leitura 0,3 ms, mascara 0,2 ms).

Sem LLM nesta execução (regras, classificador e métricas).
