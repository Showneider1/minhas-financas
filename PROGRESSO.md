# PROGRESSO — Minhas Finanças

## Linha de base (execução atual)
- Comando: `venv\Scripts\python.exe -m pytest`
- Resultado: **358 passed** (12.39s)
- Isolamento: `sqlite:///:memory:` forçado em `tests/conftest.py`; dados fictícios; nenhum banco real tocado.
- Branch: `work/fluxo-dash-projecao` (a partir de main, mudanças locais preservadas).
- AGENTS.md, opencode.json e permissões não alterados.

---

## Nova fila

### 1. Validação de fluxo Dash (despesa → saldo → cancelamento)
- **Status:** COMPLETED
- **Comando:** `venv\Scripts\python.exe -m pytest tests/test_ui_fluxo_despesa_cancelamento.py` (focado) e `venv\Scripts\python.exe -m pytest` (suíte completa)
- **Resultado:** **1/1 focado passing**; suíte completa **359 passed**.
- **Fluxo validado:** conta R$ 1.000,00 → despesa paga R$ 123,45 → saldo R$ 876,55 + extrato com o lançamento → cancelar → saldo R$ 1.000,00 + status CANCELLED.
- **Caminho validado:** `salvar_transacao` (transactions_callbacks) → `FinanceService.create_transaction` → `BalanceService.recalculate_and_persist`; `confirmar_del` (extrato_callbacks) → `FinanceService.delete_transaction` (CANCELLED terminal) → `BalanceService.recalculate_and_persist`.
- **Limite registrado:** não há utilitários de browser full (dash.testing/selenium) no projeto → validação em nível de callback, não renderização visual de tela completa. Não foi possível marcar "validação pela tela" como concluída.
- **Nenhuma falha reproduzida; nenhuma correção de código necessária.**

### 2. Revisão tela → callback → serviço (cálculo monetário duplicado)
- **Status:** COMPLETED (revisão apenas, sem refatoração)
- **Ação:** inspecionados `callbacks/dashboard_callbacks.py`, `dashboard_forecast_callback.py`, `callbacks/extrato_callbacks.py`, `callbacks/transactions_callbacks.py`.
- **Conclusão:** NÃO há cálculo de saldo financeiro duplicado na UI. Toda a aritmética monetária (saldo, previsão, resumos de período) vive em `BalanceService` / `DashboardService`. Os callbacks apenas: (a) parseiam strings de exibição → Decimal na borda de entrada; (b) somam valores já buscados pelo serviço para totalizadores de exibição (subtração trivial, não regra de negócio); (c) formatam Decimal → BRL na borda de saída.
- **Casos borda verificados:** `saldo_prev = sum_rec - sum_desp` em `update_charts_and_table` é agregação de exibição de lançamentos já buscados via `get_upcoming_transactions` (serviço); `previsto` de `get_forecast_balance` é fluxo líquido do período — semânticas diferentes, não duplicação.
- **Decisão:** não refatorar (sem duplicação). Não houve otimização, logo não houve medição de antes/depois (conforme instrução: não prometer ganho sem medir).
- **Próximo item:** Projeção de saldo (próximos 30 dias).

### 3. Projeção de saldo (próximos 30 dias)
- **Status:** COMPLETED (serviço + integração callback + testes); VALIDAÇÃO NAVEGADOR PENDING (sem navegador no ambiente).
- **Comando:** `venv\Scripts\python.exe -m pytest tests/test_callback_projecao_30dias.py tests/test_dashboard_projecao.py` (focado) e `venv\Scripts\python.exe -m pytest` (suíte completa)
- **Resultado:** **8/8 focados passing**; suíte completa **367 passed**.

#### 3a. Serviço (services/dashboard_service.py) — COMPLETED
- `DashboardService.get_projecao_30_dias(user_id, reference_date=None)`:
  - saldo_atual = `BalanceService.get_total_balance` (regra única)
  - entradas_pendentes / saidas_pendentes = INCOME/EXPENSE PENDING, due_date em [ref, ref+30d]
  - saldo_projetado = saldo_atual + entradas − saídas (Decimal, sem float)
  - TRANSFER excluído (filtro por tipo); CANCELLED excluído (status PENDING)
  - vencidos (due < referência) separados dos próximos vencimentos
  - retorna listas `lancamentos_entradas`, `lancamentos_saidas`, `vencidos`, `proximos_vencimentos`
- Diferença de escopo documentada vs `get_forecast_balance` (base diferente: get_period_summary vs get_total_balance; pergunta diferente: "quanto fecha o mês" vs "dado o saldo atual, quanto sobra em 30 dias"). Não mesclados; `get_forecast_balance` mantido no serviço.

#### 3b. Integração callback (callbacks/dashboard_forecast_callback.py) — COMPLETED
- Card `dashboard-card-projecao` agora consome `get_projecao_30_dias` (única fonte de cálculo; nenhum recálculo no callback).
- Exibe: saldo atual, entradas previstas, saídas previstas, saldo projetado, vencidos em separado, referência.
- `get_forecast_balance` não alimenta mais este card (não há dois números com o mesmo rótulo).

#### 3c. Teste de callback (tests/test_callback_projecao_30dias.py) — COMPLETED
- 3 testes: exemplo 1000+200−350=850 exibido no card; vencidos à parte (projetado exclui vencido); sem lançamentos → zeros.
- Não há utilitários de browser full (dash.testing/selenium/playwright) e nenhum navegador (Chrome/Edge/Firefox) instalado no ambiente → validação visual de renderização NÃO realizada.

#### 3d. Validação no navegador — PENDING (passos manuais)
- Pré-requisito: navegador (Chrome/Edge/Firefox) ou Playwright disponível; não instalar dependências.
- Passo 1: iniciar o app local (`wsgi:server` / `python app.py`) com DATABASE_URL apontando para banco descartável em memória/temporário e dados fictícios (não tocar banco real, não rodar migrações).
- Passo 2: navegar ao Dashboard, abrir `/extrato` ou painel; confirmar card `dashboard-card-projecao` exibe: Saldo atual R$ 1.000,00; Entradas previstas R$ 200,00; Saídas previstas R$ 350,00; Saldo projetado R$ 850,00; Vencidos listados à parte.
- Passo 3: fluxo interface: cadastrar despesa paga R$ 123,45 → confere saldo R$ 876,55 + extrato → cancelar → confere saldo R$ 1.000,00 + status CANCELLED (mesmo caminho validado nos testes de callback `test_ui_fluxo_despesa_cancelamento.py`).
- Passo 4: evidenciar com captura de tela/console do navegador.

---

## Fase 2 — Open Finance: confirmação de importação em modo de demonstração

### Baseline e reuso
- **Status:** COMPLETED
- **Comando:** `venv\Scripts\python.exe -m pytest` → **386 passed** (8.70s)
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
- **Resultado serviço:** 13/13 focados passing; suíte completa **393 passed**, zero regressões.

### Callback de confirmação
- **Status:** COMPLETED
- **Arquivo:** `callbacks/openfinance_demo_callbacks.py` (callbacks adicionados):
  - `load_demo_confirm_accounts`: carrega contas reais (não-cartão) do usuário para destino.
  - `update_confirm_items`: popula checklist com itens da prévia; pré-seleciona new+PAID.
  - `update_confirm_summary`: mostra quantas linhas serão importadas e quantas ficarão
    de fora (com motivo).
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

## Execução concluída (resumo final)
- **Linha de base (esta execução):** 386 passed.
- **Estado final:** **393 passed** (386 + 7 testes confirmação avançada), zero regressões.
- **Branch:** `work/openfinance-confirmacao` (a partir de `work/fluxo-dash-projecao`, main preservada, sem push/merge/deploy).
- **Arquivos alterados/novos nesta fase:** `services/openfinance_demo_service.py` (confirm_demo_import + _ensure_demo_categories + commit protegido), `callbacks/openfinance_demo_callbacks.py` (callbacks de confirmação), `callbacks/__init__.py` (registro), `pages/importacao_page.py` (seção de confirmação), `tests/test_openfinance_confirmacao.py`, `tests/test_callback_openfinance_confirmacao.py`, `tests/test_openfinance_confirmacao_avancado.py`, `PROGRESSO.md`.
- **Arquivos preservados (intocados):** `AGENTS.md`, `opencode.json`, `fix_migration.py`, permissões.
- **Isolamento:** `sqlite:///:memory:` forçado nos testes; dados fictícios; banco real não tocado; sem instalação de dependências; sem migrações.
- **Validação visual de renderização:** PENDING (nenhum navegador/Playwright no ambiente). Integração coberta por testes de callback; passos manuais documentados acima.

