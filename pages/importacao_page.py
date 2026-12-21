"""Página de Importação Bancária (OFX/CSV)."""

from datetime import date

import dash_bootstrap_components as dbc
from dash import dcc, html


def layout():
    """Layout da página de importação."""
    return dbc.Container(
        [
            dbc.Row(
                [
                    dbc.Col(
                        [
                            html.H2(
                                [
                                    html.I(className="bi bi-cloud-arrow-up me-2"),
                                    "Importação Bancária",
                                ],
                                className="mb-0 fw-bold",
                            ),
                            html.P(
                                "Importe extratos OFX/CSV e concilie antes de salvar",
                                className="text-muted mb-0",
                            ),
                        ],
                        width=True,
                    ),
                ],
                align="center",
                className="mb-4",
            ),
            dbc.Alert(
                id="import-feedback",
                is_open=False,
                color="danger",
                dismissable=True,
            ),
            dbc.Card(
                [
                    dbc.CardHeader(
                        [
                            html.I(className="bi bi-file-earmark-arrow-down me-2"),
                            "Upload do extrato",
                        ],
                        className="bg-white fw-bold border-0 pb-0",
                    ),
                    dbc.CardBody(
                        [
                            dbc.Row(
                                [
                                    dbc.Col(
                                        [
                                            dbc.Label(
                                                "Conta de destino",
                                                html_for="import-account",
                                                className="fw-bold",
                                            ),
                                            dbc.Select(
                                                id="import-account",
                                                placeholder="Selecione a conta",
                                            ),
                                        ],
                                        width=12,
                                        lg=6,
                                    ),
                                    dbc.Col(
                                        [
                                            dcc.Upload(
                                                id="import-upload",
                                                children=html.Div(
                                                    [
                                                        html.I(
                                                            className=(
                                                                "bi bi-cloud-arrow-up "
                                                                "fs-3 text-primary"
                                                            )
                                                        ),
                                                        html.Div(
                                                            "Arraste o arquivo aqui "
                                                            "ou clique para selecionar"
                                                        ),
                                                        html.Small(
                                                            "Formatos aceitos: .ofx e .csv",
                                                            className="text-muted",
                                                        ),
                                                    ],
                                                    className="text-center",
                                                ),
                                                style={
                                                    "width": "100%",
                                                    "height": "140px",
                                                    "lineHeight": "140px",
                                                    "borderWidth": "2px",
                                                    "borderStyle": "dashed",
                                                    "borderRadius": "12px",
                                                    "backgroundColor": "#f8f9fa",
                                                    "cursor": "pointer",
                                                },
                                                multiple=False,
                                            ),
                                        ],
                                        width=12,
                                        lg=6,
                                        className="d-flex align-items-stretch",
                                    ),
                                ],
                                className="mb-3",
                            ),
                            html.Div(
                                id="import-file-info",
                                className="text-muted small",
                            ),
                        ]
                    ),
                ],
                className="shadow-sm border-0 mb-3",
            ),
            dcc.Store(id="import-preview-store", data=[]),
            dcc.Loading(
                html.Div(id="import-preview-container"),
                type="dot",
            ),
            dbc.Row(
                [
                    dbc.Col(
                        dbc.Button(
                            [
                                html.I(className="bi bi-box-arrow-in-down me-1"),
                                "Processar Importação",
                            ],
                            id="btn-process-import",
                            color="success",
                            className="w-100",
                        ),
                        width=12,
                        lg=3,
                    ),
                ],
                className="mb-3",
            ),
            # ─── Demonstração Open Finance (pré-visualização, modo demo) ─────
            dbc.Row(
                [
                    dbc.Col(
                        dbc.Card(
                            [
                                dbc.CardHeader(
                                    [
                                        html.I(
                                            className="bi bi-cloud-arrow-up-fill me-2 "
                                            "text-info"
                                        ),
                                        "Demonstrar importação bancária",
                                    ],
                                    className="bg-white fw-bold border-0 pb-0",
                                ),
                                dbc.CardBody(
                                    [
                                        html.P(
                                            "Prévia de extrato em modo de "
                                            "demonstração (fixtures fictícias). "
                                            "Não grava lançamentos, não altera "
                                            "saldo e não exige migração.",
                                            className="text-muted small mb-3",
                                        ),
                                        dbc.Row(
                                            [
                                                dbc.Col(
                                                    [
                                                        dbc.Label(
                                                            "Conta de destino",
                                                            html_for="openfinance-demo-account",
                                                            className="fw-bold small",
                                                        ),
                                                        dbc.Select(
                                                            id="openfinance-demo-account",
                                                            placeholder="Selecione a conta",
                                                        ),
                                                    ],
                                                    width=12,
                                                    md=3,
                                                ),
                                                dbc.Col(
                                                    [
                                                        dbc.Label(
                                                            "Período",
                                                            html_for="openfinance-demo-periodo",
                                                            className="fw-bold small",
                                                        ),
                                                        dcc.DatePickerRange(
                                                            id="openfinance-demo-periodo",
                                                            display_format="DD/MM/YYYY",
                                                            start_date=date(2026, 12, 1),
                                                            end_date=date(2026, 12, 31),
                                                        ),
                                                    ],
                                                    width=12,
                                                    md=3,
                                                ),
                                                dbc.Col(
                                                    [
                                                        html.Div(
                                                            "\u00a0", className="fw-bold small"
                                                        ),
                                                        dbc.Button(
                                                            [
                                                                html.I(
                                                                    className="bi bi-search me-1"
                                                                ),
                                                                "Carregar prévia demo",
                                                            ],
                                                            id="btn-load-demo-preview",
                                                            color="info",
                                                            className="w-100",
                                                        ),
                                                    ],
                                                    width=12,
                                                    md=2,
                                                ),
                                                dbc.Col(
                                                    [
                                                        html.Div(
                                                            "\u00a0", className="fw-bold small"
                                                        ),
                                                        html.Div(
                                                            id="openfinance-demo-feedback",
                                                            className="text-muted small",
                                                        ),
                                                    ],
                                                    width=12,
                                                    md=4,
                                                ),
                                            ],
                                            className="mb-3",
                                        ),
                                        dcc.Store(id="openfinance-demo-store", data=[]),
                                        dcc.Store(
                                            id="openfinance-demo-page-current", data=1
                                        ),
                                        dcc.Loading(
                                            html.Div(
                                                id="openfinance-demo-preview-container"
                                            ),
                                            type="dot",
                                        ),
                                        html.Div(
                                            id="openfinance-demo-pagination",
                                            className="mt-2",
                                        ),
                                        html.Hr(className="my-3"),
                                        html.H6(
                                            "Confirmar importação demo",
                                            className="fw-bold mb-2",
                                        ),
                                        dbc.Row(
                                            [
                                                dbc.Col(
                                                    [
                                                        dbc.Label(
                                                            "Conta destino (real)",
                                                            html_for="openfinance-confirm-account",
                                                            className="fw-bold small",
                                                        ),
                                                        dbc.Select(
                                                            id="openfinance-confirm-account",
                                                            placeholder="Selecione a conta destino",
                                                        ),
                                                    ],
                                                    width=12,
                                                    md=3,
                                                ),
                                                dbc.Col(
                                                    [
                                                        dbc.Label(
                                                            "Itens a importar",
                                                            html_for="openfinance-confirm-items",
                                                            className="fw-bold small",
                                                        ),
                                                        dcc.Checklist(
                                                            id="openfinance-confirm-items",
                                                            options=[],
                                                            value=[],
                                                            inline=False,
                                                            className="small",
                                                        ),
                                                    ],
                                                    width=12,
                                                    md=5,
                                                ),
                                                dbc.Col(
                                                    [
                                                        html.Div(
                                                            "\u00a0", className="fw-bold small"
                                                        ),
                                                        dbc.Button(
                                                            [
                                                                html.I(
                                                                    className="bi bi-check-circle me-1"
                                                                ),
                                                                "Confirmar importação",
                                                            ],
                                                            id="btn-confirm-demo-import",
                                                            color="success",
                                                            className="w-100",
                                                        ),
                                                        html.Div(
                                                            id="openfinance-confirm-summary",
                                                            className="small mt-2",
                                                        ),
                                                    ],
                                                    width=12,
                                                    md=4,
                                                ),
                                            ],
                                            className="mb-3",
                                        ),
                                        html.Div(
                                            id="openfinance-confirm-feedback",
                                            className="mt-2",
                                        ),
                                        dcc.Store(id="openfinance-confirm-store", data=[]),
                                    ]
                                ),
                            ],
                            className="shadow-sm border-0",
                        ),
                        width=12,
                    ),
                ],
                className="mb-4",
            ),
        ],
        fluid=True,
        className="py-4 px-3",
    )
