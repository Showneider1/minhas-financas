# PROGRESSO — Minhas Finanças

## Linha de base (execução atual)
- Comando: `venv\Scripts\python.exe -m pytest`
- Resultado: **398 passed** (10.20s)
- Isolamento: `sqlite:///:memory:` forçado em `tests/conftest.py`; dados fictícios; nenhum banco real tocado.
- Branch: `work/openfinance-confirmacao` (a partir de `work/fluxo-dash-projecao`, main preservada).
- AGENTS.md, opencode.json e permissões não alterados.

---

## Fase 2 — Open Finance: confirmação de importação em modo de demonstração

### Baseline e reuso
- **Status:** COMPLETED
- **Comando:** `venv\Scripts\python.exe -m pytest` → **398 passed** (10.20s)
- **Inspetado:** `services/openfinance_demo_service.py`, `database/models/transaction.py`, `services/finance_service.py`, `services/import_service.py`, `services/balance_service.py`, `services/account_service.py`, `callbacks/openfinance_demo_callbacks.py`, `pages/importacao_page.py`.
- **Modelo (sem mudança de schema):** `Transaction` já tem `external_id`, `import_hash` e `UniqueConstraint("user_id", "external_id")` → identidade externa durável por usuário já garantida no banco. Não há necessidade de alterar schema. Documentado como decisão.
- **Commit:** cada serviço existente (`FinanceService.create_transaction`, `delete_transaction`, `TransferService.transfer`) faz seu próprio `commit()`. Para o lote de confirmação, não usar `create_transaction` diretamente (commit por item → risco de consistência parcial). Criar método atômico com commit único + rollback total.

### Fonte de dados (fixtures fictícias, modo demo)
- **Status:** COMPLETED (fase 1 mantido)

### Prévia no Dash (fase 1)
- **Status:** COMPLETED (mantido)

### Confirmação de importação (nova fase)
- **Status:** COMPLETED (serviço + testes + callback + página).
- **Serviço:** `OpenFinanceDemoService.confirm_demo_import(...)` em `services/openfinance_demo_service.py`:
  - Valida conta de destino pertence ao usuário (AccountService, anti-IDOR).
  - Garante categorias demo ANTES do loop (`_ensure_demo_categories`), com tratamento de
    `IntegrityError` em corrida na criação da categoria entre sessões concorrentes.
  - Recarrega fonte demo (não confia no dcc.Store; IDs são apenas referência).
  - Apenas itens "new" + status PAID entram na confirmação; pendentes, cancelados,
    IDs repetidos e coincidências ficam de fora (com motivo).
  - Duplicidade verificada por (user_id, external_id) — unique constraint já existente
    no banco (não há mudança de schema).
  - Cria transações sem commit intermediário; `BalanceService.recalculate_and_persist(...,
    commit=False)`; commit atômico único no final.
  - Commit protegido por `try/except (IntegrityError, OperationalError)`: duas sessões
    concorrentes → uma grava, a outra rola de volta e informa "já importada / conflito",
    sem erro 500 nem saldo extra.
- **Testes serviço (tests/test_openfinance_confirmacao.py, 6 testes):** todos ✓.
- **Testes serviço avançado (tests/test_openfinance_confirmacao_avancado.py, 7 testes):**
  - Tarefa 1: confirma item, nova sessão sobre mesmo banco ("reinício"), confirma
    novamente → um só lançamento, saldo alterado uma única vez. ✓
  - Tarefa 2: duas confirmações simultâneas (threads, sessões separadas) do mesmo item
    → uma grava, outra informa conflito/já importada sem 500 nem saldo extra. ✓;
    dois itens diferentes na mesma conta → saldo reflete ambos. ✓
  - Tarefa 3: lote mantém Decimal, categoria por usuário/tipo, status/paid_date
    sincronizados, BalanceService único escritor, idempotência, rejeita
    pendentes/cancelados/repetidos, rollback total em falha, equivalente a
    create_transaction. ✓
- **Resultado serviço:** 13/13 focados passing; suíte completa **398 passed**, zero regressões.

### Callback de confirmação
- **Status:** COMPLETED
- **Arquivo:** `callbacks/openfinance_demo_callbacks.py` (callbacks adicionados):
  - `load_demo_confirm_accounts`: carrega contas reais (não-cartão) do usuário para destino.
    - Corrigido: importado `AccountType` de `database.enums`.
  - `update_confirm_items`: popula checklist com itens da prévia; pré-seleciona new+PAID.
    - Corrigido: importado `TransactionStatus` de `database.enums`.
    - Corrigido: trata `date` como string (do dcc.Store) antes de `strftime`.
  - `update_confirm_summary`: mostra quantas linhas serão importadas e quantas ficarão
    de fora (com motivo).
    - Corrigido: importado `TransactionStatus` de `database.enums`.
  - `confirm_demo_import`: resolve usuário, valida conta destino, recarrega fonte demo,
    chama serviço. Não confia no dcc.Store (IDs são apenas referência).
- **Registro:** adicionado a `callbacks/__init__.py`.

### Teste de callback de confirmação
- **Status:** COMPLETED
- **Arquivo:** `tests/test_callback_openfinance_confirmacao.py` (4 testes):
  - confirmação válida → importa e atualiza saldo. ✓
  - duplo clique → zero lançamentos, zero saldo. ✓
  - sem conta destino → rejeitado. ✓
  - conta de outro usuário → rejeitada (anti-IDOR), saldo inalterado, nada gravado. ✓

### Teste do seletor de conta destino e fluxo de checklist
- **Status:** COMPLETED
- **Arquivo:** `tests/test_openfinance_confirm_selector.py` (5 testes):
  - seletor mostra apenas conta corrente do usuário (cartão e conta de outro usuário não aparecem). ✓
  - seletor rejeita sem auth_data. ✓
  - checklist pré-seleciona apenas new+PAID e trata data como string. ✓
  - resumo mostra quantas linhas importar e quantas ficarão de fora (com motivo). ✓
  - resumo sem seleção mostra mensagem de seleção. ✓

### Página de confirmação
- **Status:** COMPLETED
- **Arquivo:** `pages/importacao_page.py` (seção "Confirmar importação demo" adicionada ao card):
  - Seletor de conta destino (contas reais do usuário).
  - Checklist de itens a importar (populado da prévia).
  - Resumo (quantas importar / quantas ficarão de fora com motivo).
  - Botão "Confirmar importação" + feedback.

### Validação no navegador (confirmação) — PENDING
- Não há navegador (Chrome/Edge/Firefox) nem Playwright/dash.testing no ambiente. A instrução proíbe instalar dependências.
- Integração coberta por testes de callback (camada de serviço + lógica de confirmação).
- Passos manuais (quando houver navegador):
  1. Iniciar app local com banco descartável (`DATABASE_URL=sqlite:///:memory:`), sem tocar banco real, sem migrações.
  2. Navegar para `/importacao`.
  3. Carregar prévia demo (conta corrente BRL, período 01/12/2026 a 31/01/2027).
  4. Na seção "Confirmar importação demo": selecionar conta destino real e os itens a importar.
  5. Confirmar que o resumo mostra quantas linhas serão importadas e quantas ficarão de fora (com motivo).
  6. Clicar "Confirmar importação" → feedback de sucesso e saldo da conta destino atualizado.
  7. Clicar novamente (duplo clique) → zero lançamentos novos, saldo inalterado.
  8. Reiniciar app com o mesmo banco e confirmar novamente → um só lançamento, saldo alterado uma única vez.
  9. Abrir `/extrato` → confirmar que o saldo não muda por causa da prévia e que os lançamentos importados aparecem na conta destino.

---

## Aceite local — work/openfinance-confirmacao (esta execução)

### Etapas de aceite

| Etapa | Descrição | Status | Evidência |
|-------|-----------|--------|-----------|
| 1 | Repositório/branch/git status + suíte pytest | **PASS** | Repositório `Showneider1/minhas-financas`, branch `work/openfinance-confirmacao`, `git status` limpo (apenas `fix_migration.py` não-rastreado, pré-existente), **398 passed** (10.20s) |
| 2 | Banco SQLite temporário em pasta temp, `DATABASE_URL` efetiva apontando para ele, não `:memory:` nem `data/finance.db`, `init_db()` (sem migrações), dados fictícios (usuário, conta, lançamentos), Dash subido em `127.0.0.1:8050` | **PASS** | Banco em `C:\Users\rapha\AppData\Local\Temp\opencode\aceite_finance.db`; config efetiva `sqlite:///C:/.../aceite_finance.db`; porta 8050 escutando em 127.0.0.1 (PID 27812); `/importacao` responde HTTP 200 |
| 3 | Edge: `/importacao` → prévia demo → confirmação → `/extrato`; saldo antes; prévia não muda nada; débito fictício elegível aparece uma vez; saldo cai valor exato | **PENDENTE** | Sem navegador Edge disponível no ambiente. App rodando em `http://127.0.0.1:8050` aguardando execução manual. |
| 4 | Encerrar Dash, reiniciar com mesmo arquivo SQLite, recarregar prévia, tentar repetir importação | **PENDENTE** | Depende da etapa 3 (navegador). |
| 5 | Dashboard: R$ 1.000 saldo, R$ 200 a receber, R$ 350 a pagar (30d) → projeção R$ 850, vencidos separados | **PENDENTE** | Depende da etapa 3 (navegador). Cenário de projeção separado já populado no banco temporário (usuário 2). |
| 6 | Falhas registradas com esperado/observado/reprodução | **N/A** | Nenhuma falha encontrada até agora. |
| 7 | PROGRESSO.md atualizado, diff completo revisado, título/descrição/link de comparação do PR | **PENDENTE** | Aguardando conclusão das etapas 3-5. |

### Correções aplicadas nesta sessão (antes do aceite visual)

| Correção | Arquivo | Status |
|----------|---------|--------|
| Importar `AccountType` e `TransactionStatus` de `database.enums` | `callbacks/openfinance_demo_callbacks.py` | **PASS** |
| Tratar `date` como string antes de `strftime` no checklist | `callbacks/openfinance_demo_callbacks.py` | **PASS** |
| Teste do seletor: conta corrente aparece, cartão/conta outro usuário não | `tests/test_openfinance_confirm_selector.py` | **PASS** |
| Teste do checklist: pré-seleciona apenas new+PAID, data string formatada | `tests/test_openfinance_confirm_selector.py` | **PASS** |
| Teste do resumo: contagem importar/ficar de fora com motivo | `tests/test_openfinance_confirm_selector.py` | **PASS** |

### Estado do servidor de teste
- Processo Dash rodando em `http://127.0.0.1:8050` (PID 61700, reiniciado após correção)
- Porta 8050 escutando apenas em 127.0.0.1 (confirmado via `Get-NetTCPConnection`)
- `/importacao` responde HTTP 200 (confirmado via `Invoke-WebRequest`)
- Banco temporário: `C:\Users\rapha\AppData\Local\Temp\opencode\aceite_finance.db` (arquivo existe, dados fictícios preservados)
- **Não encerrar até o usuário concluir a validação manual (etapas 3-5).**

### Resumo final (pré-aceite)
- Linha de base: **398 passed**, zero regressões
- Nenhum push, PR, merge ou deploy realizado
- AGENTS.md, opencode.json, fix_migration.py preservados

### Link local para reteste
- **URL:** http://127.0.0.1:8050/importacao
- O servidor está rodando e aguardando validação no Edge.

### Correção aplicada (problema do seletor vazio)
- **Causa raiz:** O callback `load_demo_confirm_accounts` usava `Input("url", "pathname")` como único gatilho com `prevent_initial_call=True`. Após o login, o usuário é redirecionado para `/dashboard`, então o callback nunca era re-executado com `pathname="/importacao"` e `auth-store` populado.
- **Correção:** Alterado `State("auth-store", "data")` para `Input("auth-store", "data")` no callback `load_demo_confirm_accounts`. Agora, quando o usuário faz login e o `auth-store` é populado com o JWT, o callback é re-executado automaticamente e carrega as contas do usuário logado.
- **Arquivo alterado:** `callbacks/openfinance_demo_callbacks.py`

---

---

## Nota sobre recorrência (pendente do usuário)
Usuário relatou: "cadastrei um lançamento de recorrência, mas não aparece". Este item está fora do escopo da Fase 2 (confirmação de importação demo) e será avaliado separadamente.
### Correcao DetachedInstanceError (20/12/2026)
- Causa raiz: callbacks acessavam atributos ORM APOS o fechamento da sessao (expire_on_commit) -> DetachedInstanceError -> seletor de contas vazio e tabela de recorrencias nao carregava.
- openfinance_demo_callbacks.load_demo_confirm_accounts: serializa opcoes DENTRO da sessao. Corrigido.
- recorrencia_callbacks.load_recurrences: materializa atributos em SimpleNamespace DENTRO da sessao. Corrigido.
- Tambem: prevent_initial_call removido do callback de contas (nao disparava na primeira visita).
- Verificado: '99 Pay' no seletor e tabela de recorrencias renderizando contra o banco temporario; suite completa 398 passed.


### Aceite com navegador real (Playwright MCP) - 21/12/2026
- Etapa 3 (fluxo /importacao -> previa -> confirmacao -> /extrato): PASS.
  - Previa carregada sem alterar saldo (0,00 -> 0,00; 0 lancamentos).
  - Importacao de 1 debito elegivel (Supermercado -123.45): 1 lancamento, extrato mostra 1x.
  - Defeito encontrado e corrigido: cache Account.balance nao atualizava (autoflush=False; soma antes do flush). Fix: flush explicito + rollback em qualquer falha no bloco de commit. Teste de regressao adicionado.
  - Defeito encontrado e corrigido: callbacks.dashboard_forecast_callback nao registrado em callbacks/__init__.py (card nunca populava).
  - Defeito encontrado e corrigido: card usava start_date do date picker como referencia (contava vencido como futuro). Fix: referencia = hoje.
  - Defeito encontrado e corrigido: DetachedInstanceError na lista de vencidos exibida pelo card. Fix: materializar dentro da sessao.
  - Defeito encontrado e corrigido: seletor demo de conta vazio (State + prevent_initial_call). Fix: auth como Input e sem prevent_initial_call.
- Etapa 4 (reinicio real do processo com o mesmo SQLite + repetir importacao): PASS.
  - 0 lancados, 1 de fora (nao e nova: manual_match); saldo -923.45 e 2 lancamentos inalterados.
- Etapa 5 (cenario separado de projecao, usuario 2): PASS.
  - Card: Saldo atual R$ 1.000,00; Entradas R$ 200,00; Saidas R$ 350,00; Projetado R$ 850,00; Vencidos (16/12, R$ 50,00) separados; referencia 21/12/2026.
- Suite completa: 399 passed.
- Navegador: Playwright MCP disponivel nesta sessao (sem instalacao de dependencias).
- Validacao visual marcada como CONCLUIDA via Playwright (nao houve inspecao humana da tela).

