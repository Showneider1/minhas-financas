"""Adaptador puro (sem I/O, sem banco) de payload do agregador → linhas de importação.

Regras do domínio (ADR-006 / fintech-domain-expert):

CHAVES
- ``external_id = ofb:{provider}:{accountExternalId}:{transactionId}`` (sem user_id).
  Se exceder 128 caracteres: ``ofbh:`` + sha256(chave_bruta)[:48].
- ``import_hash = sha256("ofb|{user_id}|{provider}|{accountExternalId}|{transactionId}")``.
- NUNCA derivar chaves de valor/data/descrição. NUNCA usar prefixos ``ofx:``/``hash:``.

DATAS
- ``date`` → purchase_date.
- ``effectiveDate`` → paid_date + due_date. Se <= hoje: PAID; se > hoje: PENDING,
  paid_date vazio e due_date = effectiveDate.
- Sem effectiveDate: paid_date = date se date <= hoje, senão PENDING.

TIPO
1) Transferência interna confirmada (contraparte mapeada a outra conta ativa do
   mesmo usuário OU transferId compartilhado entre contas) → linha TRANSFER para
   o TransferService (client_transfer_id = uuid5). Nunca par INCOME+EXPENSE.
2) TRANSFER/PIX/TED sem contraparte: com merchant → INCOME/EXPENSE pelo sinal;
   sem merchant → PULAR e reportar ``unresolved_transfer`` (nunca criar PENDING).
3) Demais: INCOME se amount > 0, EXPENSE se amount < 0.

CARTÃO
- Conta do tipo CREDIT_CARD do agregador → pular todas as linhas
  (``cc_out_of_scope``). Não chamar register_purchase.
- Pagamento de fatura em conta corrente com conta de cartão mapeada → TRANSFER;
  sem mapeamento → pular (``bill_payment_unmapped``).

SALDO
- Este módulo NÃO escreve saldo. Emite apenas candidatos de divergência
  (saldo do agregador + moeda) para o serviço comparar com BalanceService.
- Moeda diferente da conta local → conta inteira ignorada (``currency_mismatch``).

Payload aceito (formato único normalizado, ambos suportados)::

    {"account": {...}, "transactions": [...]}                  # uma conta
    {"accounts": [...], "transactions": [...]}                  # várias contas

Cada transação pode trazer ``accountExternalId``; se ausente e houver uma única
conta no payload, ela é assumida. Nenhum payload cru é devolvido/copiado.
"""

from __future__ import annotations

import hashlib
import re
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from utils.money import to_money2

TRANSFER_TYPES = {"TRANSFER", "PIX", "TED", "TRANSFERENCIA"}
_CARD_TYPES = {
    "CARD",
    "CREDIT_CARD",
    "CREDITCARD",
    "CREDIT_CARD_ACCOUNT",
    "CARTAO",
    "CARTAO_DE_CREDITO",
}
_WS_RE = re.compile(r"\s+")
_FALLBACK_DESCRIPTION = "Transação OFB"
_MAX_DESCRIPTION = 255
_MAX_EXTERNAL_ID = 128


# --------------------------------------------------------------------------- #
# Helpers puros
# --------------------------------------------------------------------------- #
def _text(value: Any) -> str:
    """Converte para string segura (None → ''), sem tocar em dados sensíveis."""
    if value is None:
        return ""
    return str(value)


def _token(value: Any) -> str:
    """Normaliza tokens de tipo do agregador (caixa/separadores)."""
    return re.sub(r"[\s-]+", "_", _text(value).strip()).upper()


def _as_date(value: Any) -> date | None:
    """Aceita date/datetime ou string ISO (com ou sem horário)."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raw = _text(value).strip()
    if not raw:
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


def _to_decimal(value: Any) -> Decimal:
    """Decimal na borda: JSON pode trazer float; converto via str (sem float em cálculo)."""
    if isinstance(value, bool):
        raise ValueError("amount booleano é inválido")
    if isinstance(value, float):
        return to_money2(Decimal(str(value)), where="ofb.amount")
    return to_money2(value, where="ofb.amount")


def _description(value: Any) -> str:
    """strip + colapsar whitespace; fallback quando < 3; truncar em 255."""
    cleaned = _WS_RE.sub(" ", _text(value)).strip()
    if len(cleaned) < 3:
        cleaned = _FALLBACK_DESCRIPTION
    return cleaned[:_MAX_DESCRIPTION]


def external_id_for(provider: str, account_external_id: str, transaction_id: str) -> str:
    """Chave de conciliação estável, sem user_id e sem derivação de valor/data."""
    raw = f"ofb:{provider}:{account_external_id}:{transaction_id}"
    if len(raw) > _MAX_EXTERNAL_ID:
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:48]
        return f"ofbh:{digest}"
    return raw


def import_hash_for(
    user_id: int, provider: str, account_external_id: str, transaction_id: str
) -> str:
    """Hash de importação atrelado ao usuário + identificadores do agregador."""
    key = f"ofb|{user_id}|{provider}|{account_external_id}|{transaction_id}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def _account_ext_id(account: dict[str, Any]) -> str | None:
    for key in ("externalId", "accountExternalId", "id"):
        value = _text(account.get(key)).strip()
        if value:
            return value
    return None


def _accounts(payload: dict[str, Any]) -> list[dict[str, Any]]:
    raw = payload.get("accounts")
    if isinstance(raw, list):
        return [a for a in raw if isinstance(a, dict)]
    single = payload.get("account")
    if isinstance(single, dict):
        return [single]
    return []


def _transactions(payload: dict[str, Any]) -> list[dict[str, Any]]:
    raw = payload.get("transactions")
    if isinstance(raw, list):
        return [t for t in raw if isinstance(t, dict)]
    return []


def _tx_account_ext(tx: dict[str, Any], default: str | None) -> str | None:
    for key in ("accountExternalId", "accountExternalID", "externalAccountId"):
        value = _text(tx.get(key)).strip()
        if value:
            return value
    nested = tx.get("account")
    if isinstance(nested, dict):
        value = _account_ext_id(nested)
        if value:
            return value
    return default


def _tx_id(tx: dict[str, Any]) -> str:
    for key in ("id", "transactionId", "externalId"):
        value = _text(tx.get(key)).strip()
        if value:
            return value
    return ""


def _merchant_name(tx: dict[str, Any]) -> str:
    merchant = tx.get("merchant")
    if isinstance(merchant, dict):
        for key in ("name", "tradeName", "legalName", "id"):
            value = _text(merchant.get(key)).strip()
            if value:
                return value
        return ""
    return _text(merchant).strip() or _text(tx.get("merchantName")).strip()


def _counterpart_ext(tx: dict[str, Any]) -> str | None:
    for key in ("counterpartExternalId", "counterpartAccountExternalId", "cardExternalId"):
        value = _text(tx.get(key)).strip()
        if value:
            return value
    nested = tx.get("counterpart") or tx.get("destinationAccount")
    if isinstance(nested, dict):
        value = _account_ext_id(nested)
        if value:
            return value
    payee = tx.get("payee")
    if isinstance(payee, dict):
        value = _account_ext_id(payee)  # cobre payee.id
        if value:
            return value
    return None


def _transfer_id(tx: dict[str, Any]) -> str | None:
    value = _text(tx.get("transferId")).strip()
    if value:
        return value
    nested = tx.get("transfer")
    if isinstance(nested, dict):
        value = _text(nested.get("id")).strip()
        if value:
            return value
    return None


def _is_credit_card_type(value: Any) -> bool:
    return _token(value) in _CARD_TYPES


def _is_bill_payment(tx: dict[str, Any]) -> bool:
    """Detecta fatura de cartão SOMENTE por campos estruturados do agregador.

    `description` é texto livre (ex.: "PAGAMENTO FATURA LUZ") e NÃO pode
    classificar um débito comum como pagamento de fatura de cartão.
    """
    raw = " ".join(
        _text(tx.get(key)) for key in ("type", "category", "paymentType", "transactionType")
    )
    token = _token(raw)
    return any(
        marker in token
        for marker in ("CREDIT_CARD_BILL", "CARD_BILL", "BILL_PAYMENT", "INVOICE_PAYMENT", "FATURA")
    )


def _resolve_dates(
    booking: date, effective: date | None, today: date
) -> tuple[date | None, date, str]:
    """Devolve (paid_date, due_date, status) conforme regra de liquidação."""
    ref = effective or booking
    due_date = ref
    if ref <= today:
        return ref, due_date, "PAID"
    return None, due_date, "PENDING"


# --------------------------------------------------------------------------- #
# API pública
# --------------------------------------------------------------------------- #
def to_import_rows(
    payload: dict[str, Any],
    *,
    provider: str,
    user_id: int,
    account_map: dict[str, int],
    account_currencies: dict[str, str] | None = None,
    today: date | None = None,
) -> dict[str, Any]:
    """Converte payload em linhas prontas para FinanceService/TransferService.

    Args:
        payload: resposta normalizada do agregador (uma ou várias contas).
        provider: nome do agregador (injetado pelo chamador).
        user_id: dono autenticado (não vem do payload).
        account_map: ``{externalId: account_id_local}``.
        account_currencies: ``{externalId: moeda_da_conta_local}`` — quando
            informado, conta com moeda divergente é ignorada inteira.
        today: "hoje" injetável para testes determinísticos.

    Returns:
        ``{"rows": [...], "unresolved": [...], "balance_divergences": [...]}``.
    """
    today = today or date.today()
    rows: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    balance_divergences: list[dict[str, Any]] = []

    accounts = _accounts(payload)
    acc_by_ext: dict[str, dict[str, Any]] = {}
    for acc in accounts:
        ext = _account_ext_id(acc)
        if ext:
            acc_by_ext[ext] = acc
    default_ext = next(iter(acc_by_ext)) if len(acc_by_ext) == 1 else None

    # --- conta: moeda, card skip e candidatos de divergência de saldo --------
    skipped_accounts: set[str] = set()
    currencies = account_currencies or {}
    for ext, acc in acc_by_ext.items():
        if ext not in account_map:
            continue
        aggregator_currency = _text(acc.get("currency")).strip().upper()
        local_currency = _text(currencies.get(ext)).strip().upper()
        if aggregator_currency and local_currency and aggregator_currency != local_currency:
            skipped_accounts.add(ext)
            unresolved.append({"transactionId": None, "motivo": "currency_mismatch"})

    for ext, acc in acc_by_ext.items():
        if ext in skipped_accounts or ext not in account_map or acc.get("balance") is None:
            continue
        try:
            aggregator_balance = str(_to_decimal(acc["balance"]))
        except (TypeError, ValueError):
            continue
        balance_divergences.append(
            {
                "accountExternalId": ext,
                "account_id": account_map[ext],
                "aggregator_balance": aggregator_balance,
                "currency": _text(acc.get("currency")).strip().upper(),
            }
        )

    transactions = _transactions(payload)

    # --- transferId compartilhado entre contas -------------------------------
    # Cada "perna" é (conta_externa, tx_id, valor_com_sinal).
    legs: dict[str, list[tuple[str, str, Decimal]]] = {}
    for tx in transactions:
        transfer_id = _transfer_id(tx)
        tx_id = _tx_id(tx)
        ext = _tx_account_ext(tx, default_ext)
        if not transfer_id or not tx_id or not ext:
            continue
        try:
            signed_amount = _to_decimal(tx.get("amount"))
        except (TypeError, ValueError):
            continue
        legs.setdefault(transfer_id, []).append((ext, tx_id, signed_amount))

    canonical: dict[str, tuple[str, str]] = {}
    for transfer_id, leg_list in legs.items():
        if len({leg[0] for leg in leg_list}) < 2:
            continue
        # Perna canônica: a de débito (preferencialmente); desempate determinístico.
        candidates = [leg for leg in leg_list if leg[2] < 0] or leg_list
        chosen = min(candidates, key=lambda leg: (leg[0], leg[1]))
        canonical[transfer_id] = (chosen[0], chosen[1])

    card_external_ids = [
        ext
        for ext, acc in acc_by_ext.items()
        if ext in account_map and _is_credit_card_type(acc.get("type"))
    ]

    # --- transações ----------------------------------------------------------
    for tx in transactions:
        tx_id = _tx_id(tx)
        if not tx_id:
            unresolved.append({"transactionId": None, "motivo": "missing_transaction_id"})
            continue

        ext = _tx_account_ext(tx, default_ext)
        if not ext or ext not in account_map:
            unresolved.append({"transactionId": tx_id, "motivo": "unmapped_account"})
            continue
        if ext in skipped_accounts:
            # currency_mismatch já reportado uma vez por conta.
            continue
        acc = acc_by_ext.get(ext, {})
        if _is_credit_card_type(acc.get("type")):
            unresolved.append({"transactionId": tx_id, "motivo": "cc_out_of_scope"})
            continue

        try:
            signed_amount = _to_decimal(tx.get("amount"))
        except (TypeError, ValueError):
            unresolved.append({"transactionId": tx_id, "motivo": "invalid_amount"})
            continue
        if signed_amount == 0:
            unresolved.append({"transactionId": tx_id, "motivo": "invalid_amount"})
            continue

        booking_date = _as_date(tx.get("date") or tx.get("purchaseDate"))
        if booking_date is None:
            unresolved.append({"transactionId": tx_id, "motivo": "invalid_date"})
            continue
        effective_date = _as_date(tx.get("effectiveDate") or tx.get("effective_date"))
        paid_date, due_date, transaction_status = _resolve_dates(
            booking_date, effective_date, today
        )

        row: dict[str, Any] = {
            "date": booking_date.isoformat(),
            "paid_date": paid_date.isoformat() if paid_date else None,
            "due_date": due_date.isoformat(),
            "effective_date": effective_date.isoformat() if effective_date else None,
            "transaction_status": transaction_status,
            "amount": str(abs(signed_amount)),
            "description": _description(tx.get("description") or tx.get("memo") or tx.get("title")),
            "external_id": external_id_for(provider, ext, tx_id),
            "import_hash": import_hash_for(user_id, provider, ext, tx_id),
            "transaction_type": "INCOME" if signed_amount > 0 else "EXPENSE",
            "suggested_category_id": None,
            "notes": f"open_finance:{provider} fonte:ofb",
            "account_id": account_map[ext],
            "transaction_id": tx_id,
        }

        # 1) Transferência interna confirmada ---------------------------------
        transfer_id = _transfer_id(tx)
        counterpart = _counterpart_ext(tx)
        destination_id: int | None = None

        # Pagamento de fatura: EXIGE contraparte explícita mapeada a um cartão.
        # Nunca inferir destino só porque existe um cartão no mapa — isso
        # transformaria débitos comuns em TRANSFER silenciosamente.
        if signed_amount < 0 and _is_bill_payment(tx):
            if counterpart in card_external_ids:
                destination_id = account_map[counterpart]
            else:
                unresolved.append({"transactionId": tx_id, "motivo": "bill_payment_unmapped"})
                continue
        elif transfer_id and canonical.get(transfer_id) == (ext, tx_id):
            for leg_ext, _leg_tx_id, _leg_amount in legs.get(transfer_id, []):
                if leg_ext and leg_ext != ext and leg_ext in account_map:
                    destination_id = account_map[leg_ext]
                    break
        elif transfer_id and transfer_id in canonical:
            # Outras pernas da mesma transferência: evitar TRANSFER duplicado.
            unresolved.append({"transactionId": tx_id, "motivo": "transfer_mirror"})
            continue
        elif (
            counterpart
            and counterpart in account_map
            and account_map[counterpart] != account_map[ext]
        ):
            destination_id = account_map[counterpart]

        if destination_id is not None and destination_id != account_map[ext]:
            from_id, to_id = (
                (account_map[ext], destination_id)
                if signed_amount < 0
                else (destination_id, account_map[ext])
            )
            row.update(
                {
                    "transaction_type": "TRANSFER",
                    "amount": str(abs(signed_amount)),
                    "is_transfer": True,
                    "from_account_id": from_id,
                    "destination_account_id": to_id,
                    "client_transfer_id": str(
                        uuid.uuid5(uuid.NAMESPACE_URL, f"ofb:{provider}:{tx_id}")
                    ),
                }
            )
        elif _token(tx.get("type")) in TRANSFER_TYPES:
            # 2) Transferência/PIX/TED sem contraparte mapeada.
            if _merchant_name(tx):
                row["transaction_type"] = "INCOME" if signed_amount > 0 else "EXPENSE"
            else:
                unresolved.append({"transactionId": tx_id, "motivo": "unresolved_transfer"})
                continue
        # 3) Demais tipos: INCOME/EXPENSE pelo sinal (já definido acima).

        rows.append(row)

    return {
        "rows": rows,
        "unresolved": unresolved,
        "balance_divergences": balance_divergences,
    }
