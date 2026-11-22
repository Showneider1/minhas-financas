"""Adaptador Open Finance (PoC — ADR-006): chaves, datas, tipos e carteira.

Todos os payloads são mockados. Nenhuma chamada HTTP, nenhuma credencial real.
"""

from datetime import date
from decimal import Decimal
from uuid import NAMESPACE_URL, uuid5

from services.open_finance_adapter import (
    external_id_for,
    import_hash_for,
    to_import_rows,
)

TODAY = date(2026, 11, 22)
PROVIDER = "pluggy"
USER_ID = 42
ACCOUNT_MAP = {"acc-ext-1": 1, "acc-ext-2": 2}


def _account(
    ext: str = "acc-ext-1", *, type_: str = "checking", currency: str = "BRL", balance=None
):
    acc = {"externalId": ext, "type": type_, "currency": currency}
    if balance is not None:
        acc["balance"] = balance
    return acc


def _tx(tx_id: str, *, amount: str = "-10.00", type_: str = "DEBIT", **extra):
    tx = {
        "id": tx_id,
        "date": "2026-11-10",
        "amount": amount,
        "type": type_,
        "description": "Padaria Central",
    }
    tx.update(extra)
    return tx


def _payload(transactions, *, accounts=None, account=None):
    payload = {"transactions": list(transactions)}
    if accounts is not None:
        payload["accounts"] = accounts
    else:
        payload["account"] = account or _account()
    return payload


def _convert(payload, **overrides):
    kwargs = {
        "provider": PROVIDER,
        "user_id": USER_ID,
        "account_map": ACCOUNT_MAP,
        "today": TODAY,
    }
    kwargs.update(overrides)
    return to_import_rows(payload, **kwargs)


# --------------------------------------------------------------------------- #
# Chaves
# --------------------------------------------------------------------------- #
def test_keys_are_stable_and_ignore_amount_date_description():
    base = _tx("tx-001", amount="-10.00", date="2026-11-10", description="Padaria Central")
    changed = _tx("tx-001", amount="9999.99", date="2020-01-01", description="Outra coisa")
    first = _convert(_payload([base]))["rows"][0]
    second = _convert(_payload([changed]))["rows"][0]

    assert first["external_id"] == second["external_id"] == "ofb:pluggy:acc-ext-1:tx-001"
    assert first["import_hash"] == second["import_hash"]
    assert "42" not in first["external_id"]  # user_id NÃO entra no external_id
    assert len(first["import_hash"]) == 64
    assert not first["external_id"].startswith(("ofx:", "hash:"))


def test_import_hash_changes_with_user_but_external_id_does_not():
    payload = _payload([_tx("tx-001")])
    a = _convert(payload)["rows"][0]
    b = _convert(payload, user_id=43)["rows"][0]
    assert a["external_id"] == b["external_id"]
    assert a["import_hash"] != b["import_hash"]
    assert a["import_hash"] == import_hash_for(USER_ID, PROVIDER, "acc-ext-1", "tx-001")


def test_long_key_falls_back_to_hashed_external_id():
    ext = "a" * 100
    tx_id = "t" * 100
    result = _convert(
        _payload([_tx(tx_id)], account=_account(ext)),
        account_map={ext: 1},
    )
    row = result["rows"][0]
    assert row["external_id"].startswith("ofbh:")
    assert len(row["external_id"]) <= 128
    assert row["external_id"] == external_id_for(PROVIDER, ext, tx_id)


# --------------------------------------------------------------------------- #
# Datas
# --------------------------------------------------------------------------- #
def test_effective_date_past_is_paid_and_future_is_pending():
    rows = _convert(
        _payload(
            [
                _tx("past", effectiveDate="2026-11-15"),
                _tx("future", effectiveDate="2026-12-01"),
            ]
        )
    )["rows"]
    past, future = rows

    assert past["date"] == "2026-11-10"  # purchase_date
    assert past["paid_date"] == "2026-11-15"
    assert past["due_date"] == "2026-11-15"
    assert past["transaction_status"] == "PAID"

    assert future["date"] == "2026-11-10"
    assert future["paid_date"] is None
    assert future["due_date"] == "2026-12-01"
    assert future["transaction_status"] == "PENDING"


def test_without_effective_date_uses_booking_date():
    rows = _convert(
        _payload(
            [
                _tx("old", date="2026-10-01"),
                _tx("new", date="2026-12-25"),
            ]
        )
    )["rows"]
    old, new = rows
    assert old["paid_date"] == "2026-10-01"
    assert old["due_date"] == "2026-10-01"
    assert old["transaction_status"] == "PAID"
    assert new["paid_date"] is None
    assert new["due_date"] == "2026-12-25"
    assert new["transaction_status"] == "PENDING"


# --------------------------------------------------------------------------- #
# Tipos
# --------------------------------------------------------------------------- #
def test_internal_transfer_with_mapped_counterpart_uses_transfer_shape():
    payload = _payload(
        [
            _tx(
                "tx-transfer",
                amount="-250.00",
                type_="PIX",
                counterpartExternalId="acc-ext-2",
            )
        ]
    )
    result = _convert(payload)
    assert result["unresolved"] == []
    assert len(result["rows"]) == 1
    row = result["rows"][0]

    assert row["transaction_type"] == "TRANSFER"
    assert row["is_transfer"] is True
    assert row["amount"] == "250.00"
    assert row["from_account_id"] == 1
    assert row["destination_account_id"] == 2
    assert row["client_transfer_id"] == str(uuid5(NAMESPACE_URL, "ofb:pluggy:tx-transfer"))
    assert row["suggested_category_id"] is None
    # Nunca par INCOME+EXPENSE.
    assert [r["transaction_type"] for r in result["rows"]] == ["TRANSFER"]


def test_shared_transfer_id_creates_single_transfer_and_skips_mirror():
    payload = _payload(
        [
            _tx("leg-out", amount="-100.00", transferId="trf-1", accountExternalId="acc-ext-1"),
            _tx("leg-in", amount="100.00", transferId="trf-1", accountExternalId="acc-ext-2"),
        ],
        accounts=[_account("acc-ext-1"), _account("acc-ext-2")],
    )
    result = _convert(payload)
    transfers = [r for r in result["rows"] if r["transaction_type"] == "TRANSFER"]
    assert len(transfers) == 1
    assert transfers[0]["from_account_id"] == 1
    assert transfers[0]["destination_account_id"] == 2
    assert transfers[0]["client_transfer_id"] == str(uuid5(NAMESPACE_URL, "ofb:pluggy:leg-out"))
    assert {"transactionId": "leg-in", "motivo": "transfer_mirror"} in result["unresolved"]


def test_ambiguous_pix_with_merchant_becomes_income_expense():
    rows = _convert(
        _payload(
            [
                _tx("pix-out", amount="-50.00", type_="PIX", merchant={"name": "Mercado"}),
                _tx("pix-in", amount="80.00", type_="TED", merchant="Cliente"),
            ]
        )
    )["rows"]
    assert [row["transaction_type"] for row in rows] == ["EXPENSE", "INCOME"]
    assert [row["amount"] for row in rows] == ["50.00", "80.00"]


def test_ambiguous_pix_without_merchant_is_skipped_not_pending():
    result = _convert(_payload([_tx("pix-amb", amount="-50.00", type_="PIX")]))
    assert result["rows"] == []
    assert result["unresolved"] == [{"transactionId": "pix-amb", "motivo": "unresolved_transfer"}]


def test_other_types_use_amount_sign():
    rows = _convert(
        _payload(
            [
                _tx("salary", amount="5000.00", type_="CREDIT"),
                _tx("fee", amount="-12.34", type_="DEBIT"),
            ]
        )
    )["rows"]
    assert [row["transaction_type"] for row in rows] == ["INCOME", "EXPENSE"]
    assert rows[1]["amount"] == "12.34"  # Decimal como string, nunca float


# --------------------------------------------------------------------------- #
# Cartão e fatura
# --------------------------------------------------------------------------- #
def test_credit_card_account_rows_are_all_skipped():
    result = _convert(
        _payload(
            [_tx("card-1"), _tx("card-2", amount="100.00")],
            account=_account(type_="CREDIT_CARD"),
        )
    )
    assert result["rows"] == []
    assert [u["motivo"] for u in result["unresolved"]] == ["cc_out_of_scope", "cc_out_of_scope"]


def test_bill_payment_with_explicitly_mapped_card_becomes_transfer():
    result = _convert(
        _payload(
            [
                _tx(
                    "bill",
                    amount="-300.00",
                    type_="CREDIT_CARD_BILL_PAYMENT",
                    accountExternalId="acc-ext-1",
                    counterpartExternalId="acc-ext-2",
                )
            ],
            accounts=[_account("acc-ext-1"), _account("acc-ext-2", type_="CREDIT_CARD")],
        )
    )
    assert result["rows"][0]["transaction_type"] == "TRANSFER"
    assert result["rows"][0]["destination_account_id"] == 2
    assert result["unresolved"] == []


def test_bill_payment_via_payee_id_also_becomes_transfer():
    result = _convert(
        _payload(
            [
                _tx(
                    "bill-payee",
                    amount="-300.00",
                    type_="BILL_PAYMENT",
                    accountExternalId="acc-ext-1",
                    payee={"id": "acc-ext-2", "name": "Cartão"},
                )
            ],
            accounts=[_account("acc-ext-1"), _account("acc-ext-2", type_="CREDIT_CARD")],
        )
    )
    assert result["rows"][0]["transaction_type"] == "TRANSFER"
    assert result["rows"][0]["destination_account_id"] == 2


def test_bill_payment_type_with_card_present_but_no_explicit_counterpart_is_skipped():
    """Nunca inferir cartão só porque existe um cartão no mapa (sem contraparte)."""
    result = _convert(
        _payload(
            [
                _tx(
                    "bill-no-counterpart",
                    amount="-300.00",
                    type_="CREDIT_CARD_BILL_PAYMENT",
                    accountExternalId="acc-ext-1",
                )
            ],
            accounts=[_account("acc-ext-1"), _account("acc-ext-2", type_="CREDIT_CARD")],
        )
    )
    assert result["rows"] == []
    assert result["unresolved"] == [
        {"transactionId": "bill-no-counterpart", "motivo": "bill_payment_unmapped"}
    ]


def test_bill_payment_without_card_mapping_is_skipped():
    result = _convert(_payload([_tx("bill", amount="-300.00", type_="CREDIT_CARD_BILL_PAYMENT")]))
    assert result["rows"] == []
    assert result["unresolved"] == [{"transactionId": "bill", "motivo": "bill_payment_unmapped"}]


def test_description_mentioning_fatura_does_not_create_transfer():
    """Descrição é texto livre: não pode virar pagamento de fatura de cartão."""
    result = _convert(
        _payload(
            [
                _tx(
                    "luz",
                    amount="-180.00",
                    type_="DEBIT",
                    description="PAGAMENTO FATURA LUZ",
                )
            ]
        )
    )
    assert len(result["rows"]) == 1
    assert result["rows"][0]["transaction_type"] == "EXPENSE"
    assert not result["rows"][0].get("is_transfer")
    assert result["unresolved"] == []


# --------------------------------------------------------------------------- #
# Moeda e saldo
# --------------------------------------------------------------------------- #
def test_currency_mismatch_skips_whole_account():
    result = _convert(
        _payload([_tx("tx-usd")], account=_account(currency="USD", balance="100.00")),
        account_currencies={"acc-ext-1": "BRL"},
    )
    assert result["rows"] == []
    assert result["balance_divergences"] == []
    assert result["unresolved"] == [{"transactionId": None, "motivo": "currency_mismatch"}]


def test_balance_candidate_is_emitted_without_mutating_balance():
    result = _convert(_payload([], account=_account(balance="1234.56")))
    assert result["balance_divergences"] == [
        {
            "accountExternalId": "acc-ext-1",
            "account_id": 1,
            "aggregator_balance": "1234.56",
            "currency": "BRL",
        }
    ]
    assert all(isinstance(row["amount"], str) for row in result["rows"])


def test_description_is_sanitized():
    rows = _convert(
        _payload(
            [
                _tx("desc-1", description="  Mercado   Central \n  LTDA  "),
                _tx("desc-2", description="  x "),
                _tx("desc-3", description="a" * 400),
            ]
        )
    )["rows"]
    assert rows[0]["description"] == "Mercado Central LTDA"
    assert rows[1]["description"] == "Transação OFB"
    assert len(rows[2]["description"]) == 255


def test_amount_from_float_json_is_decimal_string():
    payload = _payload([_tx("float-amount", amount=-99.455)])  # JSON decode → float
    row = _convert(payload)["rows"][0]
    assert row["amount"] == "99.46"  # ROUND_HALF_UP na borda
    assert isinstance(Decimal(row["amount"]), Decimal)
