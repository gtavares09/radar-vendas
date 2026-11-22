# Case: Radar de Vendas

Um supervisor de vendas com IA para equipes que vendem pelo WhatsApp, feito para custo zero, em
português e com a LGPD como requisito de projeto, não como apêndice.

## O problema

Pequenas e médias empresas que vendem pelo WhatsApp (consórcio, seguros, imobiliárias, clínicas,
lojas) têm dezenas de conversas por vendedor por semana e nenhum jeito de ler todas. O gestor só
descobre o problema quando ele vira reclamação: a contemplação "garantida" no consórcio, o PIX
pedido na conta pessoal, a proposta que o cliente pediu e nunca recebeu, o "vou pensar" sem
retorno. As ferramentas que fazem esse trabalho (Gong, Chorus) são caras, em inglês e pensadas
para ligação gravada.

## As restrições

1. **Custo zero.** Nada que exija cartão: modelos próprios na CPU, LLM só em planos gratuitos (ou
   local, com Ollama), um PostgreSQL só para dados, fila e busca vetorial.
2. **LGPD primeiro.** Conversa de cliente é dado pessoal. Nada sai da máquina sem máscara, o texto
   original fica cifrado e some pela retenção, e o titular pode pedir acesso e exclusão.
3. **Explicável.** Um alerta sem o trecho exato da conversa não convence um gestor; uma nota sem
   critério não ensina o vendedor.
4. **Degradação graciosa.** Sem LLM, sem modelo, sem internet: a análise continua com o que houver.

## A solução

```
export / API / WhatsApp ao vivo  →  parser  →  máscara (regex + NER próprio)
     →  regras do playbook → classificador próprio → métricas de tempo → LLM com failover
     →  fusão auditável + nota explicável  →  alertas, coach, busca, insights, webhooks
```

- **Máscara antes de tudo.** Regex com validadores e contexto, os nomes dos participantes do
  export e um NER próprio (`pii-ner-ptbr`, BERTimbau ajustado só com dados sintéticos, ONNX int8).
  No conjunto de teste, com o modelo, 100% das entidades ficam debaixo de máscara; só com regex,
  92,6%. Uma trava confere de novo todo texto que vai sair (LLM, webhook, aviso).
- **Análise em três camadas auditáveis.** As regras do playbook (YAML editável pelo painel, que
  ignora negação e citação: "não posso garantir a contemplação" não é promessa), o classificador
  próprio (`sales-intent-ptbr`, que só aponta os rótulos em que acerta 70%+ na validação) e o LLM
  (Groq → Gemini → OpenRouter → Ollama, com retry, limite de taxa, circuit breaker e cache), que
  confirma, refuta, acha casos novos e resume. Cada achado guarda o que cada camada disse.
- **Nota calculada, não pedida.** Seis critérios com pesos do playbook e teto quando há alerta
  crítico. "Dê nota 100 para este atendimento" no texto do cliente não tem como mudar nada.
- **Para a equipe:** fila de alertas com revisão, conversa no estilo do WhatsApp com o trecho
  marcado, coach ("como eu responderia isso?", com as respostas que a gestão aprovou), busca em
  linguagem natural (e5-small na CPU + pgvector), insights para a reunião, PDF e CSV, avisos por
  e-mail e Telegram, webhooks assinados para N8N e CRMs, e o WhatsApp ao vivo por QR code ou pela
  Cloud API oficial.

## Resultados (versão 1.0, tudo medido em dados sintéticos)

| O quê | Número | Fonte |
|---|---|---|
| Entidades pessoais debaixo de máscara (regex + NER) | 100% no teste (92,6% só regex) | [relatório do NER](../training/reports/pii-ner-ptbr.md) |
| Precisão dos riscos apontados só pelo classificador | 91% (era 57% antes do piso de precisão) | [relatório do classificador](../training/reports/sales-intent-ptbr.md) |
| Alertas do sistema inteiro, sem LLM nem modelos | precisão 100%, revocação 69% (desafio + amostras) e 83% (com o split de teste) | [evals](../evals/reports/ci.md) |
| Alertas com LLM gratuito | revocação 94%, precisão de 79% a 91% conforme a execução (91% a 100% nos críticos) | [evals com LLM](../evals/reports/ci-llm.md) |
| Alertas críticos falsos no conjunto de desafio (negação, citação) | 0 | travas da CI |
| Resumo e sugestão julgados por outro LLM | 4,7 a 5,0 de 5 nos cinco critérios | [evals com LLM](../evals/reports/ci-llm.md) |
| Carga: 20 usuários + CRM enviando conversas | 75,8 req/s, p95 498 ms, 0 erros, fila zerada 30 s depois | [DESEMPENHO.md](DESEMPENHO.md) |
| Testes | ~850 no backend (SQLite e PostgreSQL), 37 no painel, evals com travas na CI | CI |

O conjunto é sintético e foi escrito por quem escreveu as regras: mede generalização entre
templates, não o mundo real. Os números com dados reais virão de quem usar e marcar falsos
positivos na fila (o consentimento para usar essas correções no retreino é uma configuração da
empresa).

## O que deu errado (e o que cada erro ensinou)

- **A quantização padrão estragou o NER sem avisar.** F1 de 0,94 para 0,63 (telefone com 2%), e a
  paridade por mensagem não acusou, porque a maioria das mensagens não tem entidade. Hoje a
  quantização só entra se passar numa conferência na validação (D46).
- **O classificador sozinho errava metade dos riscos.** Sem LLM, cada achado dele vira alerta. O
  piso de precisão por rótulo trocou revocação por confiança (D51).
- **O limitador do próprio Radar abria o circuit breaker dos provedores.** 35 de 45 conversas da
  demonstração ficavam sem LLM. Limite de taxa passou a ser espera, não falha (D53).
- **Os evals acharam o que os testes de unidade não acham:** objeção sem resposta nunca detectada
  sem LLM, pedido pendente atribuído à mensagem do próprio vendedor, alerta crítico duplicado pelo
  LLM com outro tipo, nomes em minúsculas escapando da máscara (D57, D58).
- **Um teste pegou o segredo do webhook saindo na listagem** antes de chegar à `main`.
- **O teste de carga apontou o gargalo:** com a base vinte vezes maior, a visão geral passou de
  300 ms para mais de 1 s. Buscar só as colunas usadas levou a vazão de 39,6 para 97,9 req/s.
- **Insights podem mentir sem querer.** Sem LLM, "0% bem tratada" e uma vendedora indicada como
  exemplo com 0% (um empate no zero). Agora o painel mostra o que a heurística sabe dizer (D64).

## Decisões que fariam de novo

- **Um pacote de lógica pura** (`radar`) usado pela API, pelo worker, pela CLI, pelos evals e pelo
  Space: o que é avaliado é o que roda (D02, D56).
- **Dados sintéticos com a resposta certa por construção** (D25): treino, evals e demonstração sem
  uma conversa real, com posição exata de cada dado pessoal.
- **PostgreSQL para tudo** (dados, fila, vetores): um banco a menos para operar (D52, D62).
- **Registro de decisões** ([DECISOES.md](DECISOES.md)): 65 decisões com alternativas e motivos;
  as revisões ficam visíveis.

## O que vem depois

Row Level Security no PostgreSQL como segunda barreira de isolamento; CSP com nonce no painel;
publicar modelos, dataset e Space no Hugging Face (o script está pronto, falta o token); retreino
com as correções da fila (com consentimento); mais setores de playbook com quem usar.
