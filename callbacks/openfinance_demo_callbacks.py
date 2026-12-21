"""
Callbacks da prévia de extrato Open Finance (modo de demonstração).

A prévia NÃO grava lançamentos, NÃO altera saldo e NÃO exige migração.
Usa `OpenFinanceDemoService` como única fonte de cálculo; o callback não
recalcula valores monetários.
"""

from datetime import date

import dash_bootstrap_components as dbc
from dash import Input, Output, State, html, no_update

from app import app
from config.logging_config import app_logger
from database.connection import get_db_session
from database.enums import AccountType, TransactionStatus
from middleware.auth_context import resolve_user
from services.account_service import AccountService
from services.openfinance_demo_service import OpenFinanceDemoService
from utils.exceptions import AuthenticationError


def _fmt_brl(value) -> str:
    from decimal import Decimal as _D

    amount = value if isinstance(value, _D) else _D(str(value or 0))
    return f"R$ {amount:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _alert(message: str, color: str = "danger") -> dbc.Alert:
    return dbc.Alert(message, color=color, dismissable=True, className="mb-0")


def _status_badge(preview_status: str) -> dbc.Badge:
    colors = {
        "new": "success",
        "repeated": "warning",
        "manual_match": "secondary",
        "csv_match": "info",
    }
    labels = {
        "new": "Nova",
        "repeated": "ID repetido",
        "manual_match": "Coincidência manual",
        "csv_match": "Coincidência CSV",
    }
    return dbc.Badge(
        labels[preview_status],
        color=colors[preview_status],
        pill=True,
        className="small",
    )


@app.callback(
    Output("openfinance-demo-account", "options"),
    Input("url", "pathname"),
    Input("auth-store", "data"),
)
def load_demo_accounts(pathname, auth_data):
    """Carrega contas de demonstração (fixtures locais, conta corrente BRL)."""
    if pathname != "/importacao":
        return no_update
    if not auth_data:
        return [{"label": "Faça login para ver as contas", "value": ""}]

    try:
        user_id = resolve_user(auth_data)
    except AuthenticationError:
        return [{"label": "Sessão expirada — faça login novamente", "value": ""}]

    try:
        with get_db_session() as db:
            accounts = OpenFinanceDemoService(db).get_demo_accounts(user_id)
        return [
            {
                "label": f"{acc['name']} ({acc['currency']})",
                "value": acc["account_id"],
            }
            for acc in accounts
        ]
    except Exception as exc:
        app_logger.error(f"Erro ao carregar contas demo: {exc}")
        return []


@app.callback(
    Output("openfinance-demo-store", "data"),
    Output("openfinance-demo-preview-container", "children"),
    Output("openfinance-demo-feedback", "children"),
    Output("openfinance-demo-feedback", "color"),
    Output("openfinance-demo-page-current", "data"),
    Input("btn-load-demo-preview", "n_clicks"),
    State("openfinance-demo-account", "value"),
    State("openfinance-demo-periodo", "start_date"),
    State("openfinance-demo-periodo", "end_date"),
    State("auth-store", "data"),
    prevent_initial_call=True,
)
def load_demo_preview(n_clicks, account_id, start_date, end_date, auth_data):
    """Carrega a prévia de demonstração para a conta e período selecionados."""
    if not n_clicks:
        return no_update, no_update, no_update, no_update, no_update
    if not account_id:
        return (
            no_update,
            no_update,
            "Selecione a conta de demonstração.",
            "warning",
            no_update,
        )

    try:
        user_id = resolve_user(auth_data)
    except AuthenticationError as exc:
        return (
            no_update,
            no_update,
            str(exc),
            "warning",
            no_update,
        )

    try:
        ds = (
            date.fromisoformat(start_date) if start_date else date.today()
        )
        de = date.fromisoformat(end_date) if end_date else date.today()
    except (TypeError, ValueError):
        ds, de = date.today(), date.today()

    try:
        with get_db_session() as db:
            data = OpenFinanceDemoService(db).preview_demo_import(
                user_id, account_id, ds, de
            )
    except Exception as exc:
        app_logger.error(f"Erro ao carregar prévia demo: {exc}")
        return (
            no_update,
            no_update,
            f"Não foi possível carregar a prévia: {exc}",
            "danger",
            no_update,
        )

    items = data["items"]
    summary = data["summary"]
    account = data["account"]

    feedback = (
        f"Conta {account['name']} — {summary['total']} item(ns): "
        f"{summary['new']} nova(s), {summary['repeated']} ID repetido(s), "
        f"{summary['manual_match']} coincidência(s) manual, "
        f"{summary['csv_match']} coincidência(s) CSV."
    )

    page_items, pagination = OpenFinanceDemoService.paginate(items, 1)
    table = _build_preview_table(page_items, account["currency"])

    return (
        items,  # armazena todos os itens para paginação
        table,
        feedback,
        "info",
        pagination["page"],
    )


@app.callback(
    Output("openfinance-demo-preview-container", "children", allow_duplicate=True),
    Output("openfinance-demo-page-current", "data", allow_duplicate=True),
    Input("openfinance-demo-page-current", "data"),
    State("openfinance-demo-store", "data"),
    prevent_initial_call=True,
)
def paginate_demo_preview(page, items):
    """Pagina a prévia demo sem omissões."""
    if not items:
        return no_update, no_update
    try:
        page = int(page or 1)
    except (TypeError, ValueError):
        page = 1
    page_items, pagination = OpenFinanceDemoService.paginate(items, page)
    table = _build_preview_table(page_items, "BRL")
    return table, pagination["page"]


def _build_preview_table(items: list[dict], currency: str) -> html.Div:
    if not items:
        return html.Div("Nenhuma transação no período.", className="text-muted")

    header = html.Tr(
        [
            html.Th("Data"),
            html.Th("Descrição"),
            html.Th("Valor"),
            html.Th("Tipo"),
            html.Th("Status"),
            html.Th("Prévia"),
        ]
    )

    body_rows = []
    for item in items:
        amount = item["amount"]
        value_class = (
            "text-success fw-bold"
            if item["transaction_type"] == "INCOME"
            else "text-danger fw-bold"
        )
        sign = "+" if item["transaction_type"] == "INCOME" else "-"

        body_rows.append(
            html.Tr(
                [
                    html.Td(item["date"].strftime("%d/%m/%Y")),
                    html.Td(item["description"]),
                    html.Td(
                        f"{sign} {_fmt_brl(amount)}",
                        className=f"text-end {value_class}",
                    ),
                    html.Td("Receita" if item["transaction_type"] == "INCOME" else "Despesa"),
                    html.Td(item["status"].title()),
                    html.Td(_status_badge(item["preview_status"])),
                ],
                className=(
                    "table-warning"
                    if item["preview_status"] == "repeated"
                    else ""
                ),
            )
        )

    table = dbc.Table(
        [html.Thead(header), html.Tbody(body_rows)],
        bordered=True,
        hover=True,
        responsive=True,
        striped=True,
        className="align-middle",
    )

    return html.Div(
        [
            html.Div(
                [
                    html.Small(
                        "Cores: verde = nova, amarelo = ID repetido, cinza = "
                        "coincidência manual, azul = coincidência CSV.",
                        className="text-muted d-block mb-2",
                    )
                ]
            ),
            table,
        ]
    )


@app.callback(
    Output("openfinance-demo-pagination", "children"),
    Input("openfinance-demo-store", "data"),
    State("openfinance-demo-page-current", "data"),
)
def build_demo_pagination(items, page):
    """Constrói controles de paginação da prévia demo."""
    if not items:
        return html.Div()
    try:
        page = int(page or 1)
    except (TypeError, ValueError):
        page = 1
    _, pagination = OpenFinanceDemoService.paginate(items, page)

    controls = []
    if pagination["has_prev"]:
        controls.append(
            dbc.Button(
                "Anterior",
                id="openfinance-demo-btn-prev",
                color="outline-secondary",
                size="sm",
            )
        )
    controls.append(
        html.Span(
            f"Página {pagination['page']} de {pagination['total_pages']} "
            f"({pagination['total']} itens)",
            className="small text-muted mx-2",
        )
    )
    if pagination["has_next"]:
        controls.append(
            dbc.Button(
                "Próximo",
                id="openfinance-demo-btn-next",
                color="outline-secondary",
                size="sm",
            )
        )

    return html.Div(controls, className="d-flex justify-content-center align-items-center")


@app.callback(
    Output("openfinance-demo-page-current", "data", allow_duplicate=True),
    Input("openfinance-demo-btn-prev", "n_clicks"),
    State("openfinance-demo-page-current", "data"),
    prevent_initial_call=True,
)
def demo_prev_page(n_clicks, page):
    if not n_clicks:
        return no_update
    return max(1, int(page or 1) - 1)


@app.callback(
    Output("openfinance-demo-page-current", "data", allow_duplicate=True),
    Input("openfinance-demo-btn-next", "n_clicks"),
    State("openfinance-demo-store", "data"),
    State("openfinance-demo-page-current", "data"),
    prevent_initial_call=True,
)
def demo_next_page(n_clicks, items, page):
    if not n_clicks or not items:
        return no_update
    _, pagination = OpenFinanceDemoService.paginate(items, int(page or 1))
    return min(pagination["total_pages"], int(page or 1) + 1)


# ─── Confirmação de importação demo ──────────────────────────────────────


@app.callback(
    Output("openfinance-confirm-account", "options"),
    Input("url", "pathname"),
    Input("auth-store", "data"),
)
def load_demo_confirm_accounts(pathname, auth_data):
    """Carrega contas reais (não-cartão) do usuário para destino da confirmação."""
    app_logger.debug(f"load_demo_confirm_accounts: pathname={pathname}, auth_data_keys={list(auth_data.keys()) if auth_data else None}")
    if pathname != "/importacao":
        app_logger.debug(f"load_demo_confirm_accounts: not on /importacao, returning no_update")
        return no_update
    if not auth_data:
        app_logger.debug(f"load_demo_confirm_accounts: no auth_data, returning []")
        return [{"label": "Faça login para ver as contas", "value": ""}]

    try:
        user_id = resolve_user(auth_data)
        app_logger.debug(f"load_demo_confirm_accounts: resolved user_id={user_id}")
    except AuthenticationError as exc:
        app_logger.debug(f"load_demo_confirm_accounts: auth error: {exc}")
        return [{"label": "Sessão expirada — faça login novamente", "value": ""}]

    try:
        with get_db_session() as db:
            accounts = [
                a
                for a in AccountService(db).get_user_accounts(user_id)
                if a.account_type != AccountType.CREDIT_CARD
            ]
            # Serializa DENTRO da sessão: acessar atributos ORM após o fechamento
            # dispara DetachedInstanceError (expire_on_commit) e o seletor fica vazio.
            options = [{"label": a.name, "value": a.id} for a in accounts]
        app_logger.debug(f"load_demo_confirm_accounts: found {len(options)} accounts for user_id={user_id}: {[o['label'] for o in options]}")
        return options
    except Exception as exc:
        app_logger.error(f"Erro ao carregar contas destino demo: {exc}")
        return []


@app.callback(
    Output("openfinance-confirm-items", "options"),
    Output("openfinance-confirm-items", "value"),
    Input("openfinance-demo-store", "data"),
    prevent_initial_call=True,
)
def update_confirm_items(items):
    """Atualiza o checklist de itens selecionáveis com base na prévia."""
    if not items:
        return [], []
    options = []
    for i in items:
        item_date = i["date"]
        if isinstance(item_date, str):
            item_date = date.fromisoformat(item_date)
        label = (
            f"{item_date.strftime('%d/%m/%Y')} — {i['description']} "
            f"({_fmt_brl(i['amount'])})"
        )
        options.append(
            {"label": label, "value": i["external_id"]}
        )
    # Pré-seleciona apenas itens elegíveis (new + PAID).
    default = [
        i["external_id"]
        for i in items
        if i["preview_status"] == "new"
        and i["status"] == TransactionStatus.PAID.value
    ]
    return options, default


@app.callback(
    Output("openfinance-confirm-summary", "children"),
    Input("openfinance-confirm-items", "value"),
    State("openfinance-demo-store", "data"),
)
def update_confirm_summary(selected, items):
    """Mostra quantas linhas serão importadas e quantas ficarão de fora (com motivo)."""
    if not items or not selected:
        return html.Div("Selecione os itens a importar.", className="text-muted")
    selected_set = set(selected or [])
    will_import = 0
    will_skip = 0
    reasons = []
    for i in items:
        if i["external_id"] not in selected_set:
            continue
        if i["preview_status"] != "new":
            will_skip += 1
            reasons.append(f"{i['description']}: não é nova ({i['preview_status']})")
        elif i["status"] != TransactionStatus.PAID.value:
            will_skip += 1
            reasons.append(f"{i['description']}: não está efetivada ({i['status']})")
        else:
            will_import += 1
    if will_skip == 0:
        return html.Div(
            [
                html.Strong(f"{will_import} lançamento(s) será(ão) importado(s)."),
                html.Small(
                    " Todos os selecionados são elegíveis (novos e efetivados).",
                    className="text-success",
                ),
            ]
        )
    return html.Div(
        [
            html.Strong(
                f"{will_import} será(ão) importado(s), {will_skip} ficarão(ão) de fora."
            ),
            html.Ul(
                [html.Li(r) for r in reasons[:5]],
                className="small mt-1 mb-0",
            ),
        ]
    )


@app.callback(
    Output("openfinance-confirm-feedback", "children"),
    Output("openfinance-confirm-feedback", "color"),
    Output("openfinance-confirm-store", "data"),
    Input("btn-confirm-demo-import", "n_clicks"),
    State("openfinance-confirm-account", "value"),
    State("openfinance-confirm-items", "value"),
    State("auth-store", "data"),
    prevent_initial_call=True,
)
def confirm_demo_import(n_clicks, destination_account_id, selected_ids, auth_data):
    """Confirma a importação demo no servidor (IDs são apenas referência)."""
    if not n_clicks:
        return no_update, no_update, no_update
    if not destination_account_id:
        return (
            "Selecione a conta destino.",
            "warning",
            no_update,
        )
    if not selected_ids:
        return (
            "Selecione pelo menos um item para importar.",
            "warning",
            no_update,
        )

    try:
        user_id = resolve_user(auth_data)
    except AuthenticationError as exc:
        return (str(exc), "warning", no_update)

    # Recupera o período da prévia (padrão: todo o período demo).
    dt_start = date(2026, 12, 1)
    dt_end = date(2027, 1, 31)

    try:
        with get_db_session() as db:
            resultado = OpenFinanceDemoService(db).confirm_demo_import(
                user_id,
                "demo-conta-corrente-01",
                dt_start,
                dt_end,
                selected_ids,
                destination_account_id,
            )
    except Exception as exc:
        app_logger.error(f"Erro ao confirmar importação demo: {exc}")
        return (
            f"Não foi possível confirmar a importação: {exc}",
            "danger",
            no_update,
        )

    msg = (
        f"Importação concluída: {resultado['imported']} lançados, "
        f"{resultado['skipped']} de fora."
    )
    if resultado["skipped_details"]:
        detalhes = "; ".join(
            f"{d['external_id']}: {d['reason']}" for d in resultado["skipped_details"]
        )
        msg += f" — {detalhes}"

    color = "success" if resultado["imported"] > 0 else "warning"
    return (
        msg,
        color,
        {"imported": resultado["imported"], "skipped": resultado["skipped"]},
    )

