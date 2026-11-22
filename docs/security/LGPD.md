# LGPD — plano de conformidade (planejado, não implementado)

Revisado em 22/11/2026. Nenhum dado financeiro foi excluído ou anonimizado
automaticamente. A execução de exclusão de registros financeiros exige
**aprovação humana explícita** e trilha de auditoria.

## Situação atual

- `database/repositories/user_repo.py::soft_delete_user()` existe, mas **não é chamado**
  por nenhum fluxo da aplicação.
- `database/models/user.py::is_deleted` é preenchido, mas os dados financeiros
  relacionados (transações, contas, investimentos) permanecem.
- Exportações atuais (`services/export_service.py`, `callbacks/relatorios_callbacks.py`)
  são relatórios parciais, não portabilidade completa.
- E-mails completos aparecem em logs de autenticação e auditoria — reduzir conforme
  princípio da necessidade (art. 6º).

## Direitos do titular (art. 18) — plano

| Direito | Implementação prevista | Status |
|---|---|---|
| Acesso / portabilidade | Rota "Meus dados" gerando JSON com todas as entidades do `user_id` (usuário, contas, categorias, transações, cartões, metas, orçamentos, investimentos, recorrências, caixinhas) | Planejado |
| Retificação | Já disponível nos CRUDs por `user_id` | Parcial |
| Eliminação | Fluxo em duas etapas: (1) anonimizar PII do usuário; (2) mediante confirmação explícita, remover/anonimizar lançamentos financeiros preservando a trilha de auditoria em formato agregado | Planejado — **requer aprovação** |
| Revogação de consentimento | Revogar refresh tokens + marcar `@revoked` na exclusão | Planejado |
| Informação | Política de privacidade e prazos de retenção a publicar | Planejado |

## Prazos de retenção (proposta — validar com juridídico)

| Categoria | Retenção proposta | Justificativa |
|---|---|---|
| Dados cadastrais | enquanto a conta existir + 30 dias | execução do contrato |
| Transações e comprovantes | 5 anos | obrigação fiscal/contábil (IRPF) |
| Logs de autenticação/auditoria | 180 dias, com rotação | segurança, art. 46 |
| Tokens de reset/refresh | até expiração ou revogação | menor prazo necessário |
| Rate limit / tentativas de login | 24 h (limpeza pendente — ver ADR-005) | prevenção a abuso |

## Próximos passos concretos

1. Implementar "Meus dados" (somente leitura, reversível).
2. Documentar base legal e política de privacidade.
3. Conectar `soft_delete_user()` a um fluxo de anonimização com revogação de sessões.
4. Definir, com aprovação, o destino dos registros financeiros na eliminação.
5. Limpar PII dos logs e implementar rotação do `audit_log`.

## Open Finance (PoC — ADR-006)

- **Tokens só em memória:** `access_token`/`refresh_token` e `client_secret` não são
  gravados em banco, arquivo, cache ou log. O cliente (`config/open_finance_client.py`)
  guarda o token apenas na instância; ao descartá-lo, o valor desaparece. Nenhuma
  credencial real é usada nesta PoC.
- **Revogação mantém transações:** revogar o consentimento apenas interrompe o sync.
  Lançamentos já importados permanecem intactos (sem exclusão e sem estorno
  compensatório — o estorno canônico é `CANCELLED`, ADR-002). Não há token persistido
  a invalidar em banco nesta fase.
- **SENSITIVE_FIELDS:** se algum modelo/exportação passar a incluir colunas de
  integração, `services/data_export_service.py::SENSITIVE_FIELDS` deve passar a incluir
  `access_token`, `refresh_token` e `client_secret` (além de `password_hash`,
  `token_hash`, `secret_key`, `jti_hash`) para que a portabilidade não exponha segredos.
- **Consentimento granular:** o sync deve ser autorizado por conta/escopo e pelo
  titular, com `consent_expires_at` verificado antes de cada execução. Consentimento
  expirado aborta o sync sem chamada ao agregador.
- **Minimização:** não persistir CPF, números de conta, payload cru nem segredo de
  webhook. O relatório de sync contém apenas contadores, ids internos de transação e
  motivos de ignorância — nunca dados pessoais do titular.
- **Base legal e custo:** uso em produção depende de consentimento válido (art. 7º,
  I/IV), contrato com o agregador e aprovação de custo — ver ADR-006.
