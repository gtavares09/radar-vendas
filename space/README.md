---
title: Radar de Vendas
emoji: 📡
colorFrom: green
colorTo: gray
sdk: gradio
sdk_version: 6.32.0
app_file: app.py
pinned: false
license: apache-2.0
short_description: Supervisor de vendas com IA para WhatsApp (PT-BR, LGPD)
tags:
  - whatsapp
  - vendas
  - lgpd
  - pt-br
  - compliance
---

# Radar de Vendas — demonstração

Cole uma conversa exportada do WhatsApp (ou envie o `.zip`/`.txt`) e veja o que o
[Radar de Vendas](https://github.com/gtavares09/radar-vendas) faz com ela:

- **dados pessoais mascarados** antes de qualquer análise (CPF, telefone, e-mail, nomes, PIX…);
- **alertas** de risco e oportunidade perdida, com o trecho exato marcado na conversa;
- **nota de 0 a 100** explicada critério por critério, pelas regras do playbook do setor;
- **resumo e próxima mensagem sugerida** (quando há uma chave de LLM gratuita configurada).

As conversas de exemplo são 100% sintéticas. Nada do que você cola é gravado: a análise roda em
memória, com o mesmo código do Radar (`radar.offline`).

## Configuração do Space

| Onde | Nome | Para quê |
|---|---|---|
| Secrets | `GROQ_API_KEY`, `GEMINI_API_KEY` | LLM gratuito para resumo e sugestão (opcional) |
| Variables | `RADAR_NER_HUB_ID`, `RADAR_CLASSIFIER_HUB_ID` | modelos próprios no Hub (opcional) |
| Variables | `RADAR_SPACE_LLM_PER_HOUR` | teto de análises com LLM por hora (padrão 30) |

Sem nenhuma chave, a demonstração funciona com regras, métricas e a máscara por regex.

Publicado por `uv run python scripts/publish_hf.py space --namespace SEU_USUARIO --yes`, que
monta esta pasta com o pacote `radar`, os playbooks e as amostras sintéticas.
