# Desempenho e teste de carga

[`scripts/load_test.py`](../scripts/load_test.py) simula uma equipe usando o painel ao mesmo tempo
que um CRM manda conversas pela API: visão geral (20%), fila de alertas (25%), lista de conversas
(20%), busca em linguagem natural (15%), insights da equipe (5%) e envio de conversa em JSON (15%).
Cada usuário virtual faz uma requisição atrás da outra, sem pausa: é carga bem maior do que a de
uma equipe de verdade do mesmo tamanho.

```bash
# o limite de requisições por usuário (240/min) precisa subir para o teste
RADAR_RATE_LIMIT_PER_MINUTE=100000 docker compose up -d
uv run python scripts/load_test.py --email admin@demo.radar --password "$RADAR_DEMO_PASSWORD" \
  --users 20 --duration 45            # misto (envia conversas: a base cresce)
uv run python scripts/load_test.py ... --read-only   # só leitura (para comparar versões)
```

## Ambiente medido (versão 1.0)

`docker compose up` num Apple M5 (Docker Desktop com 6 CPUs e 8 GB), com PostgreSQL 17 +
pgvector, um processo de API (uvicorn), um worker e o agendador, LLM desligado e o modelo de
embeddings ligado. Requisições pela própria origem do painel (`localhost:3000`, que repassa para a
API), como o navegador faz.

## Resultados

**Misto, 20 usuários por 45 s**, base com ~870 conversas, enquanto 502 conversas novas entravam
pela API e o worker as analisava:

| Rota | req/s | p50 (ms) | p95 (ms) | p99 (ms) | erros |
|---|---|---|---|---|---|
| visão geral | 15,3 | 262 | 445 | 521 | 0 |
| alertas | 18,6 | 171 | 310 | 372 | 0 |
| conversas | 15,7 | 168 | 308 | 382 | 0 |
| busca | 11,2 | 415 | 622 | 685 | 0 |
| insights | 3,8 | 323 | 458 | 523 | 0 |
| envio por API | 11,2 | 287 | 473 | 561 | 0 |
| **total** | **75,8** | **246** | **498** | | **0** |

Trinta segundos depois do fim do teste a fila estava vazia: todas as 1.369 conversas analisadas
(regras, métricas, nota, alertas e o vetor de cada mensagem para a busca), nenhuma etapa com erro.

**O que a otimização da versão 1.0 mudou** (só leitura, 20 usuários por 30 s, mesma base de 867
conversas):

| Rota | p50 antes | p50 depois | p95 antes | p95 depois |
|---|---|---|---|---|
| visão geral | 1.045 ms | 203 ms | 1.341 ms | 259 ms |
| insights | 1.141 ms | 250 ms | 1.473 ms | 335 ms |
| busca | 482 ms | 341 ms | 679 ms | 445 ms |
| **vazão total** | **39,6 req/s** | **97,9 req/s** | | |

O que foi feito: visão geral e insights passaram a buscar só as cinco colunas da conversa e os três
pedaços do JSON da análise que usam, em vez de carregar a conversa inteira (com o vendedor) e a
análise inteira (com um rótulo por mensagem); a busca pega as mensagens vizinhas de todos os
resultados numa consulta só (eram vinte) e guarda o vetor das últimas 256 perguntas; a visão geral
busca os vendedores numa consulta só. O primeiro teste, numa base de 45 conversas e antes dessas
mudanças, deu 68 req/s; com a base vinte vezes maior, a visão geral passou de 300 ms para mais de
1 s, e foi isso que apontou o gargalo.

## Leitura dos números

- O gargalo é CPU do processo único da API (Python, um núcleo por vez nas partes que agregam em
  memória). Para mais carga, o caminho é mais de um processo de API atrás de um balanceador; o
  limite de requisições por usuário passa a precisar de um armazenamento compartilhado
  (o modo `rq` do Valkey já tem um).
- A análise com LLM não aparece aqui: ela roda no worker, em segundo plano, e o tempo dela é o dos
  provedores gratuitos (de 1 a 40 s por conversa, com as esperas do limite de taxa; ver
  [EVALS.md](EVALS.md)).
- O p99 da busca sobe nas primeiras perguntas (o vetor da pergunta é calculado na hora, ~10 ms, e o
  índice HNSW esquenta); depois disso fica abaixo de 700 ms com 20 usuários simultâneos.
