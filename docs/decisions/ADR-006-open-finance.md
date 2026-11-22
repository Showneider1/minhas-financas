# ADR-006 — Integração PoC com agregador de Open Finance (Pluggy/Belvo)

**Status:** Aceito como **prova de conceito** (22/11/2026). **Bloqueado para produção**:
exige credenciais reais, contrato com agregador, aprovação de custo e consentimento
do titular. Nenhuma chamada HTTP real foi feita nesta implementação.
**Contexto:** necessidade de importar lançamentos bancários sem OFX/CSV manual.
**Relacionadas:** ADR-002 (núcleo financeiro), ADR-001 (SQLAlchemy dono do schema),
`docs/security/LGPD.md`.

## 1. Decisão

Adotar um **cliente HTTP lazy e injetável** (`config/open_finance_client.py`) mais um
**adaptador puro** (`services/open_finance_adapter.py`) e um **serviço de sync**
(`services/open_finance_service.py`), sem models, migrations, rotas ou UI novos.

- Provider é injetável (`provider`, padrão `OPEN_FINANCE_PROVIDER`). O cliente só cria
  `requests.Session` na primeira requisição; base URL vazia → falha rápido.
- Testes usam `transport=` (callable com a assinatura de `requests.Session.request`):
  **zero redes, zero credenciais, zero custo**.
- Nenhum token, CPF, número de conta ou payload cru é persistido. Tokens vivem só
  na instância do cliente, em memória. `consent_id` não é logado nem salvo.
- Fail-fast em `ENVIRONMENT=production` quando `OPEN_FINANCE_ENABLED=True` e faltam
  `OPEN_FINANCE_CLIENT_ID`/`OPEN_FINANCE_CLIENT_SECRET` (análogo ao `SECRET_KEY`).

## 2. Regras de domínio (autoridade: fintech-domain-expert)

### Chaves
- `external_id = ofb:{provider}:{accountExternalId}:{transactionId}` — **sem user_id**.
  Se > 128 caracteres: `ofbh:` + `sha256(chave_bruta)[:48]`.
- `import_hash = sha256("ofb|{user_id}|{provider}|{accountExternalId}|{transactionId}")`
  (64 hex).
- **Nunca** derivar chaves de valor/data/descrição; **nunca** reutilizar prefixos
  `ofx:` / `hash:` do importador legado.

### Datas
- `date` → `purchase_date`.
- `effectiveDate` → `paid_date` **e** `due_date`: se `<= hoje`, `paid_date = effectiveDate`
  e status `PAID`; se `> hoje`, `paid_date = None`, status `PENDING`, `due_date = effectiveDate`.
- Sem `effectiveDate`: `paid_date = date` se `date <= hoje`, senão `PENDING`.

### Tipo
1. **Transferência interna confirmada** (contraparte mapeada a outra conta ativa do
   mesmo usuário, ou `transferId` compartilhado entre contas) → **uma** linha
   `TRANSFER` via `TransferService.transfer`, com
   `client_transfer_id = str(uuid.uuid5(NAMESPACE_URL, f"ofb:{provider}:{transactionId}"))`,
   categoria `TRANSFER` do usuário; depois gravamos `external_id`, `import_hash`,
   `categorization_source="ofb"` e `notes` na linha criada.
   Pernas espelhadas da mesma transferência são ignoradas (`transfer_mirror`).
2. `type ∈ {TRANSFER, PIX, TED}` sem contraparte mapeada: com `merchant` →
   `INCOME`/`EXPENSE` pelo sinal; **sem merchant → pular e reportar**
   `unresolved_transfer`. **Nunca criar PENDING nesse caso.**
3. Demais tipos: `INCOME` se `amount > 0`, `EXPENSE` se `amount < 0`.

**Nunca** criar par `INCOME`+`EXPENSE` para transferência interna (ADR-002 §3).

### Cartão
- `account.type == CREDIT_CARD` → pular **todas** as linhas da conta
  (`cc_out_of_scope`); não chamar `register_purchase`.
- Pagamento de fatura (débito em corrente com conta de cartão mapeada) → `TRANSFER`
  via `TransferService`; sem mapeamento → pular (`bill_payment_unmapped`).

### Saldo
- **Nunca** escrever `Account.balance`/`initial_balance` com saldo do agregador.
  Sempre `BalanceService.recalculate_and_persist`.
- Comparar saldo do agregador com `get_account_balance`; se `|delta| > 0.01`, registrar
  em `balance_divergences` **sem criar transação de ajuste**.
- Comparar apenas se `currency == Account.currency`; caso contrário ignorar a conta
  inteira (`currency_mismatch`).

### Promoção de pendente
Antes de descartar duplicata: se existe transação com o mesmo `external_id`,
`paid_date IS NULL` e agora `effectiveDate <= hoje` →
`FinanceService.mark_as_paid(tx.id, user_id, paid_date=effectiveDate)`. Idempotente.

## 3. O que NÃO fazer

- Não persistir access/refresh token, CPF, número de conta, payload cru nem segredo de
  webhook; não logá-los.
- Não usar `ImportService.process_import` (ele achata `purchase_date`/`paid_date`).
  Usamos helpers do ImportService apenas para dedup/colisão/categoria.
- Não criar models, migrations, rotas, UI, nem esqueleto NestJS/Next.js (ADR-001).
- Não chamar `register_purchase` para conta de cartão.
- Não criar transação de ajuste de saldo; não transformar transferência em receita+despesa.
- Não inventar credenciais nem rodar sync real sem consentimento e aprovação de custo.

## 4. Revogação (documentada, fluxo completo fora da PoC)

Revogar o consentimento (`client.revoke_consent()`) **apenas interrompe o sync**.
As transações já importadas permanecem intactas — sem estorno, sem exclusão e sem
lançamento compensatório (o estorno canônico é `CANCELLED`, ADR-002). Tokens em
memória desaparecem quando o processo/cliente é descartado; não há token
persistido para invalidar em banco.

## 5. Riscos residuais / próximos passos para produção

| Risco | Mitigação / pendência |
|---|---|
| Detecção de pagamento de fatura usa apenas marcadores de `type`/`category`/`paymentType` **e exige contraparte explicitamente mapeada à conta de cartão**; descrições como "FATURA INTERNET" nunca disparam TRANSFER | Manter; antes de produção, substituir os marcadores por mapeamento declarativo do agregador (a contraparte já é obrigatória) |
| `transferId` compartilhado exige ver todas as contas no mesmo sync | Serviço já agrega payloads antes de chamar o adaptador |
| Moeda estrangeira | Conta ignorada (`currency_mismatch`); conversão cambial permanece fora de escopo |
| Pagamento pendente promovido sem idempotência de rede | `mark_as_paid` é idempotente; dedup por `external_id`/`import_hash` |
| Consentimento expirado/revogado | Checagem antes do sync; monitorar webhook (segredo em vault, nunca no `.env`) |
| Custo e limites de rate do agregador | **Bloqueante**: contrato, orçamento aprovado e limites configurados antes de produção |
| LGPD | Consentimento granular por conta/escopo; ver seção "Open Finance (PoC)" em `docs/security/LGPD.md` |

## 6. Validação desta PoC

- `ruff format` + `ruff check --line-length 100 .` limpos.
- `pytest tests/test_open_finance_adapter.py tests/test_open_finance_service.py -ra` verde.
- Suíte completa (314 testes anteriores) verde; `data/finance.db` inalterado.
- Nenhuma chamada HTTP real: testes usam `transport` mockado e cliente com base URL vazia.
