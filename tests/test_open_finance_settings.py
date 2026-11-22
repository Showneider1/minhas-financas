"""Config da PoC Open Finance: fail-fast de produção e log sem vazamento.

Valores são fictícios (domínio .invalid); nenhuma credencial real é usada.
"""

import logging
from datetime import date

import pytest
from pydantic import ValidationError

from config.open_finance_client import OpenFinanceClient, OpenFinanceError
from config.settings import Settings

# Configuração válida de produção — todos os valores são fictícios.
VALID_PROD = {
    "OPEN_FINANCE_ENABLED": True,
    "OPEN_FINANCE_CLIENT_ID": "cliente-teste",
    "OPEN_FINANCE_CLIENT_SECRET": "segredo-teste",
    "OPEN_FINANCE_PROVIDER": "pluggy",
    "OPEN_FINANCE_BASE_URL": "https://sandbox.example.invalid",
    "OPEN_FINANCE_WEBHOOK_SECRET": "webhook-teste",
    "OPEN_FINANCE_TIMEOUT": 10,
}


@pytest.fixture
def prod_config(monkeypatch):
    """Ambiente de produção com segredos longos o suficiente para o validator legado."""
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("SECRET_KEY", "a" * 40)
    monkeypatch.setenv("JWT_SECRET_KEY", "b" * 40)
    return dict(VALID_PROD)


def test_production_with_valid_configuration_is_accepted(prod_config):
    settings = Settings(**prod_config)
    assert settings.OPEN_FINANCE_ENABLED is True
    assert settings.OPEN_FINANCE_PROVIDER == "pluggy"
    assert settings.OPEN_FINANCE_TIMEOUT == 10


@pytest.mark.parametrize("missing", ["OPEN_FINANCE_CLIENT_ID", "OPEN_FINANCE_CLIENT_SECRET"])
def test_production_requires_credentials(prod_config, missing):
    prod_config.pop(missing)
    with pytest.raises(ValidationError, match="OPEN_FINANCE_CLIENT_ID"):
        Settings(**prod_config)


@pytest.mark.parametrize("provider", ["", "other", "Nubank"])
def test_production_rejects_unknown_provider(prod_config, provider):
    prod_config["OPEN_FINANCE_PROVIDER"] = provider
    with pytest.raises(ValidationError, match="OPEN_FINANCE_PROVIDER"):
        Settings(**prod_config)


@pytest.mark.parametrize("base_url", ["", "http://insecure.example.invalid", "sandbox.example"])
def test_production_requires_https_base_url(prod_config, base_url):
    prod_config["OPEN_FINANCE_BASE_URL"] = base_url
    with pytest.raises(ValidationError, match="OPEN_FINANCE_BASE_URL"):
        Settings(**prod_config)


def test_production_requires_webhook_secret(prod_config):
    prod_config["OPEN_FINANCE_WEBHOOK_SECRET"] = ""
    with pytest.raises(ValidationError, match="OPEN_FINANCE_WEBHOOK_SECRET"):
        Settings(**prod_config)


@pytest.mark.parametrize("timeout", [0, -1, 61, 1000])
def test_production_requires_timeout_in_range(prod_config, timeout):
    prod_config["OPEN_FINANCE_TIMEOUT"] = timeout
    with pytest.raises(ValidationError, match="OPEN_FINANCE_TIMEOUT"):
        Settings(**prod_config)


def test_non_production_does_not_fail_fast(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "development")
    settings = Settings(OPEN_FINANCE_ENABLED=True)
    assert settings.OPEN_FINANCE_ENABLED is True


class RecordingTransport:
    """Stub de transporte: captura chamadas sem abrir conexão."""

    def __init__(self):
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))

        class Response:
            @staticmethod
            def raise_for_status():
                return None

            @staticmethod
            def json():
                return {"ok": True}

        return Response()


def test_log_uses_only_static_labels(caplog):
    transport = RecordingTransport()
    client = OpenFinanceClient(
        base_url="https://sandbox.example.invalid",
        consent_id="consent-ficticio-123",
        access_token="token-ficticio-456",
        transport=transport,
    )

    with caplog.at_level(logging.INFO, logger="config.open_finance_client"):
        client.list_accounts()
        client.list_transactions("conta-ficticia-789", from_date=date(2026, 11, 1))
        client.revoke_consent()

    messages = [
        record.getMessage()
        for record in caplog.records
        if record.name == "config.open_finance_client"
    ]
    joined = " ".join(messages)
    for label in ("accounts.list", "transactions.list", "consent.revoke"):
        assert label in joined
    for leaked in (
        "consent-ficticio-123",
        "conta-ficticia-789",
        "token-ficticio-456",
        "/consents/",
        "/accounts/",
        "sandbox.example.invalid",
        "2026-11-01",
    ):
        assert leaked not in joined
    assert len(messages) == 3


def test_error_message_does_not_leak_consent_id():
    class FailingTransport:
        @staticmethod
        def request(method, url, **kwargs):
            raise RuntimeError("falha simulada")

    client = OpenFinanceClient(
        base_url="https://sandbox.example.invalid",
        consent_id="consent-ficticio-123",
        transport=FailingTransport(),
    )
    with pytest.raises(OpenFinanceError) as exc:
        client.revoke_consent()
    assert "consent.revoke" in str(exc.value)
    assert "consent-ficticio-123" not in str(exc.value)
    assert "/consents/" not in str(exc.value)
