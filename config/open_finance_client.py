"""Cliente HTTP **lazy** para agregador de Open Finance (PoC — ADR-006).

Escopo deliberadamente mínimo e seguro:

- Nenhuma chamada acontece na importação nem no construtor: `requests` só é
  importado quando uma requisição é efetivamente feita (padrão de
  `config/supabase.py`). Também não há chamada se `OPEN_FINANCE_BASE_URL`
  estiver vazio — nesse caso `_request` falha rápido com `OpenFinanceError`.
- `provider` é injetável (padrão de `services/market_data_service.py:30`) e
  `transport` aceita um callable com a mesma assinatura de
  `requests.Session.request` (`method, url, **kwargs`) para testes 100% offline.
- **Nada é persistido:** access token, consent id, CPF e números de conta vivem
  apenas nesta instância em memória. Nenhum deles é logado.
- Esta PoC não implementa o fluxo OAuth completo, não grava tokens e não cria
  models/rotas. `revoke_consent()` só é um helper HTTP; a revogação real mantém
  as transações já importadas intactas (ver ADR-006 e docs/security/LGPD.md).

Uso (somente com transporte/credenciais de sandbox)::

    client = OpenFinanceClient(provider="pluggy", access_token=token_memoria)
    contas = client.list_accounts()
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import date
from typing import Any
from urllib.parse import quote

from config.settings import settings

logger = logging.getLogger("config.open_finance_client")

Transport = Callable[..., Any]
"""Callable compatível com `requests.Session.request(method, url, **kwargs)`."""


class OpenFinanceError(RuntimeError):
    """Falha controlada de configuração/HTTP do agregador (sem dados sensíveis)."""


class OpenFinanceClient:
    """Cliente HTTP lazy, injetável e sem persistência de segredos."""

    def __init__(
        self,
        *,
        provider: str | None = None,
        base_url: str | None = None,
        access_token: str | None = None,
        consent_id: str | None = None,
        timeout: int | None = None,
        transport: Transport | None = None,
    ) -> None:
        self.provider = (
            provider if provider is not None else settings.OPEN_FINANCE_PROVIDER
        ).strip()
        self.provider = self.provider or "pluggy"
        self._base_url = (
            (base_url if base_url is not None else settings.OPEN_FINANCE_BASE_URL)
            .strip()
            .rstrip("/")
        )
        self.timeout = timeout if timeout is not None else settings.OPEN_FINANCE_TIMEOUT
        # Memória apenas: nunca logar, nunca persistir, nunca devolver em resultado.
        self._access_token = access_token
        self.consent_id = consent_id
        self._transport = transport
        self._session: Any | None = None

    @property
    def session(self) -> Any:
        """Sessão requests criada sob demanda (lazy). Testes injetam `transport`."""
        if self._transport is not None:
            return self._transport
        if self._session is None:
            try:
                import requests  # import lazy: sem rede na importação do módulo
            except ImportError as exc:  # pragma: no cover - dependência declarada
                raise OpenFinanceError("Pacote 'requests' não disponível.") from exc
            self._session = requests.Session()
        return self._session

    def _request(
        self,
        method: str,
        path: str,
        *,
        log_label: str,
        params: dict[str, str] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Executa uma requisição JSON. Falha rápido se não houver base URL."""
        if not self._base_url:
            raise OpenFinanceError(
                "OPEN_FINANCE_BASE_URL não configurado — nenhuma chamada HTTP foi feita."
            )

        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "X-Open-Finance-Provider": self.provider,
        }
        if self._access_token:
            headers["Authorization"] = f"Bearer {self._access_token}"

        kwargs: dict[str, Any] = {
            "headers": headers,
            "params": params,
            "timeout": self.timeout,
        }
        if json_body is not None:
            kwargs["json"] = json_body

        url = f"{self._base_url}{path}"
        # Rótulo ESTÁTICO fornecido pelo chamador: nunca logar path, query,
        # headers, payload ou provider (que pode ser um identificador do tenant).
        logger.info("[OpenFinance] %s", log_label)
        try:
            response = self.session.request(method, url, **kwargs)
            response.raise_for_status()
            data = response.json()
        except OpenFinanceError:
            raise
        except Exception as exc:  # noqa: BLE001 - biblioteca HTTP: erro controlado
            raise OpenFinanceError(f"Falha na chamada ao agregador ({log_label}).") from exc
        return data if isinstance(data, dict) else {"data": data}

    def list_accounts(self) -> dict[str, Any]:
        """Lista contas do consentimento atual (sandbox)."""
        return self._request("GET", "/accounts", log_label="accounts.list")

    def list_transactions(
        self, account_external_id: str, from_date: date | None = None
    ) -> dict[str, Any]:
        """Lista transações de uma conta externa, opcionalmente desde `from_date`."""
        params = {"from": from_date.isoformat()} if from_date is not None else None
        account = quote(str(account_external_id), safe="")
        return self._request(
            "GET", f"/accounts/{account}/transactions", log_label="transactions.list", params=params
        )

    def revoke_consent(self) -> dict[str, Any]:
        """Solicita revogação do consentimento (helper HTTP; fluxo completo fora da PoC).

        A revogação NÃO apaga transações já importadas — apenas interrompe sync.
        """
        if not self.consent_id:
            raise OpenFinanceError("consent_id ausente — não é possível revogar.")
        consent = quote(str(self.consent_id), safe="")
        return self._request(
            "POST", f"/consents/{consent}/revoke", log_label="consent.revoke", json_body={}
        )
