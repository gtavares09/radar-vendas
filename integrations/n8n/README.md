# Workflows de exemplo para o N8N

| Arquivo | O que faz |
|---|---|
| [`radar-alerta-critico.json`](radar-alerta-critico.json) | Recebe os eventos do Radar (webhook de saída), confere a assinatura HMAC e manda os alertas críticos para o canal da equipe (qualquer webhook de entrada: Slack, Discord, Google Chat). |
| [`crm-para-radar.json`](crm-para-radar.json) | Recebe uma conversa do seu CRM, converte para o formato do Radar e manda para análise (`POST /api/v1/conversations`). |

Para usar: `docker compose --profile n8n up -d`, abra <http://localhost:5678> e importe o arquivo
em *Workflows → Import from File*. As variáveis (`RADAR_URL`, `RADAR_WEBHOOK_SECRET`,
`RADAR_TOKEN`, `CANAL_DA_EQUIPE_URL`) vêm do `.env`; o passo a passo completo está em
[docs/API.md](../../docs/API.md#n8n).
