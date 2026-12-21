"""
Addon de callback: card de Saldo Projetado a 30 dias no Dashboard.

Usa `DashboardService.get_projecao_30_dias` como única fonte de cálculo.
O card responde: "dado o saldo atual, quanto sobra em 30 dias considerando
os lançamentos pendentes?".

Diferença de escopo em relação ao antigo `get_forecast_balance`:
- `get_forecast_balance(start_date, end_date)`: base = get_period_summary
  (fluxo pagas+pendentes dentro do intervalo do date picker).
  Pergunta: "quanto este mês fecha?" Não conhece o saldo atual da conta.
- `get_projecao_30_dias(reference_date)`: base = get_total_balance
  (saldo atual da conta).
  Pergunta: "dado o saldo atual, quanto sobra em 30 dias?" Separa vencidos
  dos próximos vencimentos e lista os lançamentos que compõem cada total.

As bases são diferentes e as perguntas também — os dois métodos coexistem,
mas este card agora exibe a projeção de 30 dias. Não há dois números com o
mesmo rótulo.
"""

from datetime import date, datetime

import dash_bootstrap_components as dbc
from dash import Input, Output, State, html

from app import app
from config.logging_config import app_logger
from database.connection import get_db_session
from middleware.auth_context import resolve_user
from services.dashboard_service import DashboardService
from utils.exceptions import AuthenticationError


def _fmt_brl(v) -> str:
    """Formata Decimal para BRL na borda de exibição (sem aritmética)."""
    from decimal import Decimal as _D

    amount = v if isinstance(v, _D) else _D(str(v or 0))
    txt = f"R$ {abs(amount):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    sinal = "+" if amount >= 0 else "-"
    return f"{sinal} {txt}"


def _valor_classe(t) -> str:
    """Classe de cor pelo tipo da transação (entrada = verde, saída = vermelho)."""
    return "text-success" if t.transaction_type.value == "INCOME" else "text-danger"


@app.callback(
    Output("dashboard-card-projecao", "children"),
    Input("dashboard-periodo", "start_date"),
    Input("dashboard-periodo", "end_date"),
    Input("store-reload-dashboard", "data"),
    State("auth-store", "data"),
)
def update_forecast(start_date, end_date, _reload, auth_data):
    try:
        user_id = resolve_user(auth_data)
    except AuthenticationError:
        return html.Div()

    try:
        # A projeção de 30 dias é sempre relativa a HOJE (o date picker não
        # redefine a data de referência: vencidos são aferidos contra hoje).
        with get_db_session() as db:
            data = DashboardService(db).get_projecao_30_dias(
                user_id, reference_date=date.today()
            )
            # Materializa os vencidos DENTRO da sessão: após o fechamento,
            # atributos ORM expiram (DetachedInstanceError).
            vencidos = [
                {
                    "due_date": t.due_date,
                    "description": t.description,
                    "base_amount": t.base_amount,
                    "type": t.transaction_type.value,
                }
                for t in data["vencidos"]
            ]
    except Exception as e:
        app_logger.error(f"Projeção: {e}")
        return html.Div("Erro ao carregar projeção", className="text-danger")

    saldo_atual = data["saldo_atual"]
    entradas = data["entradas_pendentes"]
    saidas = data["saidas_pendentes"]
    projetado = data["saldo_projetado"]

    projetado_cls = "text-success" if projetado >= 0 else "text-danger"
    proj_label = "🟢 Saldo positivo" if projetado >= 0 else "🔴 Saldo negativo"

    vencidos_list = []
    for t in vencidos[:5]:
        vencidos_list.append(
            html.Div(
                [
                    html.Span(
                        t["due_date"].strftime("%d/%m"), className="small text-muted me-2"
                    ),
                    html.Span(
                        t["description"],
                        className="small fw-semibold text-truncate d-inline-block",
                        style={"maxWidth": "150px"},
                    ),
                    html.Span(
                        _fmt_brl(t["base_amount"]),
                        className=(
                            "small fw-bold float-end "
                            + ("text-success" if t["type"] == "INCOME" else "text-danger")
                        ),
                    ),
                ],
                className="d-flex align-items-center mb-1",
            )
        )
    if not vencidos_list:
        vencidos_list = [html.Div("Nenhum vencido.", className="text-muted small")]
    if len(vencidos) > 5:
        vencidos_list.append(
            html.Div(
                f"... e mais {len(vencidos) - 5}", className="text-muted small"
            )
        )

    card = dbc.Card(
        [
            dbc.CardHeader(
                html.H6("📊 Saldo Projetado (30 dias)", className="mb-0 fw-bold")
            ),
            dbc.CardBody(
                [
                    dbc.Row(
                        [
                            dbc.Col(
                                [
                                    html.Small(
                                        "Saldo atual", className="text-muted d-block"
                                    ),
                                    html.Span(
                                        _fmt_brl(saldo_atual),
                                        className="fs-5 fw-bold text-primary",
                                    ),
                                ],
                                width=6,
                            ),
                            dbc.Col(
                                [
                                    html.Small(
                                        "Saldo projetado", className="text-muted d-block"
                                    ),
                                    html.Span(
                                        _fmt_brl(projetado),
                                        className=f"fs-5 fw-bold {projetado_cls}",
                                    ),
                                ],
                                width=6,
                            ),
                        ],
                        className="mb-3",
                    ),
                    dbc.Row(
                        [
                            dbc.Col(
                                [
                                    html.Small(
                                        "Entradas previstas", className="text-muted d-block"
                                    ),
                                    html.Div(
                                        _fmt_brl(entradas),
                                        className="text-success small fw-semibold",
                                    ),
                                ],
                                width=6,
                            ),
                            dbc.Col(
                                [
                                    html.Small(
                                        "Saídas previstas", className="text-muted d-block"
                                    ),
                                    html.Div(
                                        _fmt_brl(saidas),
                                        className="text-danger small fw-semibold",
                                    ),
                                ],
                                width=6,
                            ),
                        ],
                        className="mb-3",
                    ),
                    html.Hr(className="my-2"),
                    html.Small(
                        "Vencidos (não entram no projetado)",
                        className="text-muted d-block mb-1",
                    ),
                    html.Div(vencidos_list, className="mb-3"),
                    html.Div(
                        [
                            dbc.Badge(
                                proj_label,
                                color="success" if projetado >= 0 else "danger",
                                className="me-2 rounded-pill",
                            ),
                            html.Small(
                                [
                                    "Referência: ",
                                    html.Span(
                                        data["reference_date"].strftime("%d/%m/%Y"),
                                        className="fw-bold",
                                    ),
                                ],
                                className="text-muted",
                            ),
                        ]
                    ),
                ]
            ),
        ],
        className="shadow-sm border-0 mb-3",
    )

    return card
