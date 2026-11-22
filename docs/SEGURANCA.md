# Revisão de segurança (versão 1.0)

Revisão feita antes da versão 1.0, olhando cada entrada e cada saída do sistema. Para relatar uma
falha, veja [SECURITY.md](../SECURITY.md). A privacidade (LGPD) tem documento próprio:
[LGPD.md](LGPD.md).

## O que foi revisado

| Área | Como está | Onde é testado |
|---|---|---|
| Senhas e sessão | Argon2id; JWT em cookie `httpOnly` + `SameSite=Lax`; escrita com cookie vinda de outro site é recusada (`Sec-Fetch-Site`); trocar a senha derruba as sessões (`session_version`); login com e-mail inexistente gasta o mesmo tempo | `tests/api/test_auth.py` |
| Força bruta | limite de tentativas de login por IP e e-mail (`RADAR_LOGIN_RATE_LIMIT_PER_MINUTE`) e de requisições por usuário/token | `tests/api/test_infra.py` |
| Isolamento entre empresas | filtro automático em toda consulta, guarda na gravação e 404 para id de outra empresa; vale também para busca, coach, CSV, PDF, webhooks e Cloud API | `test_rbac_e_isolamento.py` e os testes de cada fase |
| Papéis | matriz de permissões; o vendedor só vê as próprias conversas (inclusive na busca e no coach), não exporta, não apaga, não troca o playbook | testes de cada rota |
| Tokens de API | só o hash SHA-256 fica no banco; escopos `ingest` e `read`; nunca recebem dado pessoal em claro | `test_usuarios_e_tokens.py` |
| Upload | tamanho máximo, zip bomb (razão e total descompactado), caminho com `..`, links simbólicos, zip com senha; do zip só o áudio vai para o disco, com nome sorteado | `tests/ingest/test_archive.py` |
| Corpo das requisições | limite de 10 MB fora das rotas de upload | `test_infra.py` |
| Webhooks de entrada | Evolution: segredo no endereço derivado de `RADAR_SECRET_KEY`; Cloud API: assinatura `X-Hub-Signature-256` obrigatória e token de verificação | `tests/integrations/` |
| Webhooks de saída (SSRF) | endereço interno recusado no cadastro e de novo na entrega; sem seguir redirecionamento; `https` em produção; assinatura HMAC com timestamp; segredo cifrado e mostrado uma vez | `test_webhooks_e_avisos.py` |
| Dado pessoal saindo da máquina | texto mascarado em LLM, webhook, aviso, CSV, PDF, busca e Space; a trava `ensure_masked` confere de novo antes de sair | `tests/privacy/`, testes de cada saída |
| Prompt injection | conversa entre marcadores e tratada como dado; mensagens suspeitas marcadas; a nota é calculada, nunca pedida ao LLM; achado só do LLM precisa de evidência que exista na conversa | `tests/analysis/test_pipeline.py`, conjunto de desafio dos evals |
| Planilha (CSV injection) | célula que começa com `=`, `+`, `-` ou `@` ganha apóstrofo | `test_relatorios_csv.py` |
| Cabeçalhos | API: `nosniff`, `DENY`, `no-referrer`, `no-store`, `Permissions-Policy` e CSP `default-src 'none'` (fora da documentação Swagger); painel: `nosniff`, `DENY`, `Permissions-Policy` e CSP com `frame-ancestors 'none'`, `base-uri`, `form-action` e `object-src 'none'` | `test_infra.py` |
| Segredos | só no `.env` (fora do git); a API se recusa a subir em produção com a chave de desenvolvimento; chaves de LLM nunca vão para log | `test_infra.py` e revisão manual |
| Logs | sem texto de conversa; o detector nunca põe o dado encontrado no `repr` | revisão manual |
| Dependências | `pip-audit` no lock do Python: nenhuma vulnerabilidade conhecida; `npm audit`: nenhuma em produção, 7 moderadas só no lint (corrigidas com `npm audit fix`) | rodar de novo a cada release |

## Corrigido nesta revisão

- **Segredo do webhook na listagem.** `GET /integrations/webhooks` devolvia o segredo de cada
  webhook, porque a resposta era montada lendo os atributos da linha do banco. Um teste pegou antes
  de ir para a `main`; a resposta agora é montada campo a campo e o segredo só sai quando é gerado.
- **Curinga do `LIKE` na busca.** O `_` digitado na busca virava curinga do SQL (não era injeção,
  mas fazia a busca casar o que não devia e varrer mais). Agora é escapado.
- **Cabeçalhos.** CSP e `Permissions-Policy` na API e no painel (antes não havia).
- **Dependências de desenvolvimento** com vulnerabilidade moderada (`minimatch` via
  `typescript-eslint`): atualizadas.

## Riscos que continuam (e o que fazer)

| Risco | Mitigação hoje | Próximo passo |
|---|---|---|
| CSP do painel sem `script-src` | as diretivas que não dependem de nonce já estão; o painel não usa `dangerouslySetInnerHTML` e o React escapa o texto | nonce por requisição no Next |
| HSTS | depende do HTTPS, que fica no proxy reverso | configurar no proxy (Caddy, Nginx, Traefik) |
| Limite de taxa em memória | exato com um processo de API (o Compose) | com mais processos, usar o limitador do Valkey (modo `rq`) |
| Isolamento só na aplicação | filtro automático + testes em toda rota | Row Level Security no PostgreSQL como segunda barreira |
| Evolution API (WhatsApp por QR) | só lê; aviso no README e no painel | WhatsApp Cloud API oficial (já disponível em modo espelho) |
| Provedores de LLM em nuvem | só recebem texto mascarado; modo `local` (Ollama) ou `off` por empresa | — |
| Space público | não grava nada, só texto mascarado sai, teto de análises com LLM por hora | — |
