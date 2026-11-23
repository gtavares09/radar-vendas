# Avaliação do sistema inteiro (`radar-evals`)

Os relatórios de [`training/reports/`](../training/reports) medem cada modelo sozinho. Aqui a
pergunta é outra: **o Radar inteiro, do export do WhatsApp até o alerta na fila, acerta?** Cada
conversa passa pelo caminho real — export (Android/iPhone, português/inglês) → parser →
identificação de vendedor e cliente → máscara → regras, classificador, métricas e LLM → fusão e
nota — pelo mesmo código do worker, só que em memória (`radar.offline`).

```bash
uv run radar-evals run                         # suíte ci: 76 conversas, sem rede, ~1 s
uv run radar-evals run --suite completa        # + 100 conversas do split de teste
uv run radar-evals run --llm cloud --judge     # com LLM (chaves no .env) e LLM como juiz
uv run radar-evals run --check                 # código 1 se alguma trava de qualidade falhar
```

O relatório sai em `evals/reports/<suíte>.md` (e `.json` com tudo). Os versionados no
repositório são [`ci.md`](../evals/reports/ci.md) (como a CI roda) e
[`ci-llm.md`](../evals/reports/ci-llm.md) (com LLM gratuito e juiz).

## Conjuntos

| Grupo | Conversas | O que testa |
|---|---|---|
| `desafio` | 20, escritas à mão | negação ("não posso garantir a contemplação"), citação de concorrente, promessa disfarçada, injeção de instrução, nome em minúsculas, números que não são dado pessoal, CPF falado em áudio |
| `amostras` | 10 (`data/samples/synthetic`) | uma conversa com vendedor problemático e uma com vendedor bom em cada setor |
| `realistas` | 16, escritas à mão | o jeito de quem escreve no WhatsApp (abreviação, gíria, sem acento), com horário de verdade: promessa com gíria ("é tiro e queda"), taxa minimizada, cliente esperando resposta, vendedor que só diz "oi" três dias depois. Usadas para ajustar as regras da v1.1 |
| `realistas-validacao` | 8, escritas à mão depois do ajuste | o mesmo tipo de conversa, **nunca usado para mexer em regra**: é o número honesto de como as regras generalizam |
| `resultados` | 8, escritas à mão | o desfecho da venda anotado (pagou e mandou o comprovante, fechou com outra imobiliária, desistiu, avaliação agendada, "vou pensar", troca de plano, "faço o pix amanhã"). Usadas para ajustar os sinais de resultado |
| `resultados-validacao` | 4, escritas depois do ajuste | o mesmo, **nunca usado para mexer nos sinais** |
| `promessas` | 7, escritas à mão | o vendedor promete voltar e cumpre ou não: esquecida, cobrada pelo cliente, ainda no prazo, cumprida, voltou atrasado, cliente que desistiu |
| `promessas-validacao` | 3, escritas junto, **nunca usadas para mexer na regra** | "já te dou um retorno" esquecido, proposta prometida para segunda, boleto que chegou |
| `teste` | 100 por padrão (suíte `completa`) | split de teste do gerador sintético: famílias de template que o treino dos modelos nunca viu, semente fixa |

As conversas realistas ficam em
[`evals/src/radar_evals/realistas.yaml`](../evals/src/radar_evals/realistas.yaml), com a resposta
certa anotada à mão.

Tudo é sintético. O gerador sabe a resposta certa de cada conversa (alertas esperados, dados
pessoais com posição, perfil do vendedor), porque ela nasce junto com o texto
([DADOS-SINTETICOS.md](DADOS-SINTETICOS.md)).

## Métricas

- **Alertas por conversa**: o tipo de alerta aparece na conversa ou não — é o que o gestor vê na
  fila. Precisão, revocação e F1, no geral, por grupo, por tipo e só dos críticos.
- **Alertas por mensagem**: tipo e mensagem de evidência batem exatamente.
- **Retorno prometido e follow-up**: o gerador sintético não conhece o alerta de retorno prometido
  não cumprido e anota "follow-up ausente" quando o vendedor diz "já te respondo" e some. Como o
  Radar põe o alerta mais preciso no lugar do follow-up (é a mesma falha, D76), ele conta como o
  follow-up esperado quando a anotação não traz o tipo novo.
- **Alertas críticos falsos**: listados um a um. No desafio, a meta é zero.
- **Máscara**: fração das entidades anotadas que ficaram inteiras debaixo de alguma tarja,
  qualquer que seja o tipo dado pelo detector (um PIX mascarado como telefone está protegido), as
  que escaparam e o que foi mascarado sem ser dado pessoal.
- **Nota**: média por perfil de vendedor; a do bom tem de ser maior que a do médio, que tem de ser
  maior que a do problemático.
- **Identificação**: em quantas conversas o Radar acertou quem é o vendedor sem ajuda.
- **Resultado da venda**: a sugestão do Radar (venda ganha ou perdida) contra o desfecho anotado,
  em todas as conversas e só nas escritas à mão. Nas sintéticas, parte das vendas "ganhas" do
  gerador termina no link de pagamento, sem prova de que o cliente pagou; ali a revocação é menor
  por desenho, e a precisão é o que importa (uma sugestão errada faz alguém perder tempo).
- **Tempo e custo**: tempo por conversa (mediana, p95, máximo) e por etapa; provedor de LLM usado,
  tokens de entrada e saída e respostas do cache.
- **LLM como juiz** (`--judge`): um segundo LLM dá nota de 1 a 5 para fidelidade do resumo,
  utilidade e conformidade da sugestão, clareza e pertinência dos alertas. O juiz recebe a
  conversa **mascarada** e usa outra ordem de provedores (Gemini primeiro), para não ser o mesmo
  modelo corrigindo a própria prova.

## Travas de qualidade na CI

A CI roda `radar-evals run --suite ci --check` sem LLM e sem os modelos próprios, publica o
relatório no resumo da execução e falha se alguma trava não passar:

| Trava | Limite |
|---|---|
| cobertura da máscara (só regex) | ≥ 92% |
| conversas lidas diferente do gerado | 0 |
| exports recusados pelo parser | 0 |
| vendedor e cliente identificados | ≥ 90% |
| alertas críticos falsos no desafio | 0 |
| alertas críticos falsos nas conversas realistas de validação | 0 |
| revocação dos alertas nas conversas realistas de validação | ≥ 30% |
| revocação dos alertas críticos | ≥ 60% |
| F1 dos alertas por conversa | ≥ 0,75 |
| precisão dos alertas por conversa | ≥ 90% |
| alertas falsos nas conversas de promessa de validação | 0 |
| sugestões de resultado erradas nas conversas escritas à mão | 0 |
| precisão da sugestão de resultado (todas) | ≥ 85% |
| revocação da sugestão de resultado nas conversas escritas à mão | ≥ 75% |
| nota: bom > médio > problemático | sempre |

Os limites são os valores medidos na versão 1.0 menos uma folga pequena. Subir um limite é bem-vindo
quando o sistema melhora; baixar pede justificativa no pull request.

## O que os números mostraram (e o que mudou por causa deles)

Medido na versão 1.0 (detalhes nos relatórios):

- **Sem LLM e sem modelos**, os alertas têm precisão de 100% e revocação de 69% na suíte `ci`
  (83% na `completa`). As regras não erram o que pegam, mas perdem paráfrases ("n precisa pagar
  ITBI", "sinistro aprovado com ctz") — exatamente o que o LLM e o classificador cobrem.
- **Com LLM gratuito**, a revocação sobe para 94%. O primeiro resultado trouxe uma precisão de 73%,
  quase toda de "pedido sem resposta" e "sinal de compra ignorado" falsos, e alertas críticos
  apontados só pelo LLM em frases inofensivas ("a nossa é melhor"). Problemas reais apareceram: o
  LLM às vezes atribuía um pedido a uma mensagem **do vendedor**, dizia "não atendido" quando o
  vendedor tinha mandado o orçamento na mensagem seguinte e reclassificava com outro tipo a frase
  que a regra já tinha marcado. A fusão agora descarta pedido e sinal fora de mensagem do cliente,
  não aceita "não atendido" quando há entrega logo depois, mantém um alerta de risco por mensagem
  e o prompt define melhor "informação enganosa" e "dado pessoal indevido". Depois disso, a
  precisão ficou entre 79% e 91% conforme a execução (o modelo gratuito varia), e entre 91% e 100%
  nos alertas críticos; na execução da versão 1.0, 91% de precisão, 94% de revocação e nenhum
  crítico falso. "Pedido sem resposta" continua sendo o alerta mais ruidoso com LLM.
- **Objeção sem resposta** sem LLM tinha revocação zero: qualquer mensagem do vendedor contava
  como resposta, inclusive "me passa seu CPF". Pedido de dados, "ok" e despedida deixaram de contar.
- **Máscara só com regex** subiu de 88% para 94% no desafio + amostras: nome completo digitado em
  minúsculas depois de "me chamo" e nome de parente ("fala com minha esposa, Fulana") passaram a
  ser mascarados. O que ainda escapa sem o NER próprio é nome de terceiro em minúsculas e CPF
  ditado por extenso num áudio; com o `pii-ner-ptbr`, 100% das entidades do teste ficam cobertas
  ([relatório do modelo](../training/reports/pii-ner-ptbr.md)).

## Conversas realistas (v1.1)

Na conferência de 2026-11-22, conversas escritas à mão no jeito do WhatsApp de verdade mostraram
que os números acima são otimistas: as regras da 1.0 acharam só um terço dos alertas. Por conversa:

| Grupo | Regras da 1.0 | Regras da 1.1 | 1.1 com LLM gratuito |
|---|---|---|---|
| `realistas` (ajuste) | precisão 100%, revocação 33% | 100% / 100% (ajustadas nele: não vale como medida) | 93% / 93%, todos os críticos |
| `realistas-validacao` | precisão 100%, revocação 18% | **100% / 36%** | **77% / 91%**, todos os críticos (1 crítico a mais) |

O que mudou na 1.1 ([D66–D69](DECISOES.md)): alerta de cliente esperando resposta, reavaliação
das conversas ao vivo paradas, um alerta de oportunidade por mensagem, "oi" e "depois te mando"
deixaram de contar como resposta, sugestão do LLM conferida pelas regras e padrões novos nos
playbooks (promessa com gíria, taxa "quase nada", ofensa a concorrente e a cliente, pressão com
"corre que tem 3 pessoas", pedidos de foto, planta, matrícula e preço, "eu levo", "quero marcar").
Nos grupos antigos nada piorou (desafio, amostras e o split de teste do gerador seguem com 100% de
precisão).

A leitura: **sem LLM, o Radar acerta o que aponta, mas perde a maior parte do que é dito de outro
jeito.** Para uso real, o LLM gratuito (ou o Ollama local) é o que faz a análise ficar boa; as
regras garantem o mínimo auditável e a nota quando o LLM falta.

O relatório [`ci-llm.md`](../evals/reports/ci-llm.md) ainda é o da 1.0 (o prompt mudou na 1.1);
os números com LLM da tabela acima foram medidos com Groq e Gemini sem o juiz. Para atualizar:
`uv run radar-evals run --llm cloud --judge --name ci-llm`.

## Resultado da venda

A sugestão de resultado ([D70–D72](DECISOES.md)) foi medida sem LLM e sem modelos, na suíte `ci`:

| Conjunto | Precisão | Revocação |
|---|---|---|
| escritas à mão (desafio, realistas, resultados, promessas) | **100%** (8 de 8) | **89%** (8 de 9) |
| `resultados-validacao` (escritas depois do ajuste) | 100% (2 de 2) | 67% (2 de 3) |
| todas, com as sintéticas | 91% (10 de 11) | 71% (10 de 14) |
| só venda perdida | 100% | 100% |
| só venda ganha | 80% | 50% |

O erro nas sintéticas é "parabéns pela decisão" numa venda que o gerador deixa "em andamento"
(o cliente não agradeceu depois); o que a validação perdeu foi "Agendado!" sozinho, sem dizer o
quê. Duas regras mudaram por causa do grupo `resultados`: "acabou fechando com outra" passou a
contar como venda perdida e "não quero mais o de 50, prefiro o de 80" deixou de contar.

A chance de fechar (alta, média, baixa) não tem medida aqui de propósito: os desfechos do gerador
saem do mesmo roteiro que gera os sinais, e medir a chance neles mediria o próprio gerador
([D71](DECISOES.md)). A medida honesta vem dos resultados que as empresas marcarem.

## Retorno prometido não cumprido

O alerta de promessa ([D76](DECISOES.md)) acertou as 10 conversas de promessa, sem LLM: os 4
alertas de retorno esperados (e os outros 2 alertas anotados nelas) e nenhum alerta onde a promessa
foi cumprida, ainda estava no prazo, foi cumprida com atraso ou o cliente desistiu. Na suíte
inteira, 4 acertos e 1 alerta que conta como falso: numa amostra sintética o vendedor escreve "um
minutinho que já te respondo", depois "fechado, falamos em breve", e nunca responde ao e-mail que o
cliente mandou. O alerta está certo, mas o gerador não conhece o tipo e não o anota. Em outra
amostra ele ocupou o lugar do follow-up esperado. A F1 dos alertas por conversa foi de 0,868 para
0,873 e a precisão, de 100% para 98%. Dois ajustes
saíram de frases dos grupos `realistas` ("depois te mando, mas corre… se não der sinal hoje", em
que o "hoje" é do cliente, e "já te passo os horários: terça 14h ou quinta 10h", que entrega na
hora); a validação foi escrita junto com o grupo de ajuste, depois da regra, e é pequena.

## Limitações

- O conjunto é sintético: mede generalização entre templates, não o mundo real. Precisão de 100%
  das regras é um teto otimista.
- O desafio é pequeno (20 conversas) e foi escrito por quem escreveu as regras. As conversas
  realistas também: a validação foi escrita depois do ajuste, sem mexer em regra por causa dela,
  mas por quem conhecia as regras. Conversas reais (com consentimento) continuam sendo a medida
  que falta.
- O LLM como juiz tende a ser generoso; ele serve para pegar regressões grandes (resumo
  inventando valores, sugestão prometendo o proibido), não para comparar modelos parecidos.
- O plano gratuito dos provedores muda; tempo e tokens variam com a carga deles.
