# radar-evals

Avaliação do sistema inteiro: um conjunto fixo de conversas sintéticas com resultado esperado e um
executor que mede acerto dos alertas, falsos positivos, mascaramento, identificação do vendedor,
nota por perfil, tempo e tokens por conversa — e, com `--judge`, a qualidade do resumo e da
sugestão julgada por outro LLM.

```bash
uv run radar-evals run                       # suíte ci (sem rede)
uv run radar-evals run --suite completa      # + split de teste do gerador
uv run radar-evals run --llm cloud --judge   # com LLM gratuito e juiz
```

Relatórios em [`reports/`](reports). Documentação completa em [docs/EVALS.md](../docs/EVALS.md).
