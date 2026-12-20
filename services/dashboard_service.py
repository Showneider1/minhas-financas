"""
Serviço de agregações do dashboard — P0 (ADR-002, Fase 6).

REGRA ÚNICA: todos os saldos/resumos vêm do BalanceService.
Este serviço mantém a API legada (mesmos nomes/retornos estruturais) como
thin layer, com valores Decimal. TRANSFER excluído de receita/despesa.
"""

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from dateutil.relativedelta import relativedelta
from sqlalchemy import asc, desc, func
from sqlalchemy.orm import Session, joinedload

from database.models.category import Category, TransactionType
from database.models.transaction import Transaction, TransactionStatus
from services.balance_service import BalanceService
from services.bill_recurrence_service import BillRecurrenceService
from services.budget_service import BudgetService
from services.credit_card_service import CreditCardService
from services.investment_service import InvestmentService
from services.vault_service import VaultService
from utils.date_helpers import get_month_range
from utils.money import Q2, money_sum, to_money2

ZERO = Decimal("0.00")


class DashboardService:
    def __init__(self, db: Session):
        self.db = db
        self.balances = BalanceService(db)

    def _get_sum(
        self,
        user_id: int,
        type_: TransactionType,
        start_date: date,
        end_date: date,
        paid: bool = True,
    ) -> Decimal:
        query = self.db.query(func.sum(Transaction.base_amount)).filter(
            Transaction.user_id == user_id, Transaction.transaction_type == type_
        )
        if paid:
            query = query.filter(
                Transaction.status == TransactionStatus.PAID,
                Transaction.paid_date.isnot(None),
                Transaction.paid_date >= start_date,
                Transaction.paid_date <= end_date,
            )
        else:
            query = query.filter(
                Transaction.status == TransactionStatus.PENDING,
                Transaction.paid_date.is_(None),
                Transaction.due_date >= start_date,
                Transaction.due_date <= end_date,
            )
        return to_money2(query.scalar() or 0, where="dashboard.sum")

    def get_saldo_calculado(self, user_id: int) -> Decimal:
        """Patrimônio em contas — delega ao BalanceService (regra única).

        P0: antes somava só transações (sem initial_balance, sem TRANSFER).
        """
        return self.balances.get_total_balance(user_id)

    def get_wealth_summary(
        self,
        user_id: int,
        market_data_service=None,
    ) -> dict[str, Decimal]:
        """Consolida caixa e investimentos para o dashboard principal.

        Regra matemática:
            Patrimônio Líquido = Saldo de Caixa + Valor de Mercado da Carteira.
        """
        cash_balance = self.get_saldo_calculado(user_id)
        portfolio = InvestmentService(self.db).get_position_summary(
            user_id,
            market_data_service=market_data_service,
        )
        investments_market_value = to_money2(
            portfolio["total_current_value"], where="dashboard.wealth.investments"
        )
        invested_cost = to_money2(portfolio["total_cost"], where="dashboard.wealth.cost")
        net_worth = to_money2(cash_balance + investments_market_value, where="dashboard.wealth.net")
        return {
            "cash_balance": cash_balance,
            "investments_total": investments_market_value,
            "invested_cost": invested_cost,
            "net_worth": net_worth,
        }

    def get_executive_summary(
        self,
        user_id: int,
        month: int,
        year: int,
        market_data_service=None,
    ) -> dict[str, Any]:
        """Visão 360: caixa, investimentos, cartões, fluxo e orçamentos."""
        if not (1 <= int(month) <= 12):
            raise ValueError("Mês deve estar entre 1 e 12.")
        if int(year) < 2000:
            raise ValueError("Ano inválido.")

        start_date, end_date = get_month_range(int(year), int(month))

        cash_balance = self.balances.get_total_balance(user_id)
        # Caixinhas
        total_vaults = to_money2(
            VaultService(self.db).get_total_vaults_balance(user_id), where="dashboard.free.vaults"
        )
        free_balance = (cash_balance - total_vaults).quantize(Q2)
        portfolio = InvestmentService(self.db).get_position_summary(
            user_id,
            market_data_service=market_data_service,
        )
        investments_market_value = to_money2(
            portfolio["total_current_value"], where="dashboard.executive.investments"
        )
        invested_cost = to_money2(
            portfolio["total_cost"], where="dashboard.executive.invested_cost"
        )
        open_invoices = CreditCardService(self.db).get_open_invoices_total(user_id)
        net_worth = to_money2(
            cash_balance + investments_market_value - open_invoices,
            where="dashboard.executive.net_worth",
        )

        period = self.balances.get_period_summary(user_id, start_date, end_date)
        cash_flow = {
            "income_paid": period["income_paid"],
            "expense_paid": period["expense_paid"],
            "income_pending": period["income_pending"],
            "expense_pending": period["expense_pending"],
            "balance_paid": period["balance_paid"],
            "balance_forecast": period["balance_forecast"],
        }

        budget_progress = BudgetService(self.db).get_budget_progress(user_id, int(month), int(year))
        budget_alerts = [
            {
                "category_id": item.category_id,
                "category_name": item.category_name,
                "category_icon": item.category_icon,
                "amount_limit": item.amount_limit,
                "spent": item.spent,
                "percentage": item.percentage,
                "status": item.status,
            }
            for item in budget_progress
            if item.percentage >= 80
        ]

        return {
            "month": int(month),
            "year": int(year),
            "cash_balance": cash_balance,
            "total_invested": invested_cost,
            "investments_market_value": investments_market_value,
            "market_gain": investments_market_value - invested_cost,
            "open_invoices": open_invoices,
            "free_balance": free_balance,
            "total_vaults_balance": total_vaults,
            "net_worth": net_worth,
            "cash_flow": cash_flow,
            "budget_alerts": budget_alerts,
        }

    def get_upcoming_recurring_bills(
        self, user_id: int, days_ahead: int = 30, limit: int = 10
    ) -> list[dict[str, Any]]:
        """Lista próximas ocorrências de contas recorrentes para o dashboard."""
        today = date.today()
        horizon = today + timedelta(days=days_ahead)
        results: list[dict[str, Any]] = []
        svc = BillRecurrenceService(self.db)

        cursor = today.replace(day=1)
        while cursor <= horizon:
            for item in svc.project_period(user_id, cursor.year, cursor.month):
                due = date.fromisoformat(item["due_date"])
                if today <= due <= horizon:
                    results.append(item)
            cursor = cursor + relativedelta(months=1)

        results.sort(key=lambda item: item["due_date"])
        return results[:limit]

    def get_overview(self, user_id: int, start_date: date, end_date: date) -> dict[str, Any]:
        summary = self.balances.get_period_summary(user_id, start_date, end_date)
        receitas_pagas = summary["income_paid"]
        receitas_pendentes = summary["income_pending"]
        despesas_pagas = summary["expense_paid"]
        despesas_pendentes = summary["expense_pending"]
        saldo_contas = self.balances.get_total_balance(user_id)
        return {
            "receitas": {
                "pagas": receitas_pagas,
                "pendentes": receitas_pendentes,
                "total": receitas_pagas + receitas_pendentes,
            },
            "despesas": {
                "pagas": despesas_pagas,
                "pendentes": despesas_pendentes,
                "total": despesas_pagas + despesas_pendentes,
            },
            "saldo": {"contas": saldo_contas, "periodo": receitas_pagas - despesas_pagas},
        }

    def get_forecast_balance(
        self, user_id: int, start_date: date, end_date: date
    ) -> dict[str, Decimal]:
        summary = self.balances.get_period_summary(user_id, start_date, end_date)
        rec_pago = summary["income_paid"]
        rec_pend = summary["income_pending"]
        desp_pago = summary["expense_paid"]
        desp_pend = summary["expense_pending"]
        efetivado = rec_pago - desp_pago
        previsto = (rec_pago + rec_pend) - (desp_pago + desp_pend)
        return {
            "efetivado": efetivado,
            "previsto": previsto,
            "delta": previsto - efetivado,
            "rec_pago": rec_pago,
            "rec_pendente": rec_pend,
            "desp_pago": desp_pago,
            "desp_pendente": desp_pend,
        }

    def get_monthly_evolution(
        self, user_id: int, months: int = 6
    ) -> dict[str, list[dict[str, Any]]]:
        """
        Evolução mensal — inclui pagas E pendentes para refletir
        o mês atual mesmo sem efetivações.
        """
        evolution = {"receitas": [], "despesas": []}
        today = date.today()
        for i in range(months - 1, -1, -1):
            date_cursor = today - relativedelta(months=i)
            start_date = date_cursor.replace(day=1)
            end_date = start_date + relativedelta(months=1) - timedelta(days=1)

            # Meses passados: apenas pagas. Mês atual: pagas + pendentes
            is_current = date_cursor.year == today.year and date_cursor.month == today.month
            rec_pago = self._get_sum(
                user_id, TransactionType.INCOME, start_date, end_date, paid=True
            )
            desp_pago = self._get_sum(
                user_id, TransactionType.EXPENSE, start_date, end_date, paid=True
            )

            if is_current:
                rec_pend = self._get_sum(
                    user_id, TransactionType.INCOME, start_date, end_date, paid=False
                )
                desp_pend = self._get_sum(
                    user_id, TransactionType.EXPENSE, start_date, end_date, paid=False
                )
                rec = rec_pago + rec_pend
                desp = desp_pago + desp_pend
            else:
                rec = rec_pago
                desp = desp_pago

            label = start_date.strftime("%b/%Y")
            evolution["receitas"].append({"month": label, "value": rec})
            evolution["despesas"].append({"month": label, "value": desp})
        return evolution

    def get_category_breakdown(self, user_id, transaction_type, start_date, end_date):
        """Categorias com transações PAGAS no período."""
        results = (
            self.db.query(
                Category.name,
                Category.icon,
                Category.color,
                func.sum(Transaction.base_amount).label("total"),
            )
            .join(Transaction, Transaction.category_id == Category.id)
            .filter(
                Transaction.user_id == user_id,
                Transaction.transaction_type == transaction_type,
                Transaction.status == TransactionStatus.PAID,
                Transaction.paid_date.isnot(None),
                Transaction.paid_date >= start_date,
                Transaction.paid_date <= end_date,
            )
            .group_by(Category.name, Category.icon, Category.color)
            .order_by(desc("total"))
            .limit(10)
            .all()
        )
        return [
            {
                "name": r.name,
                "icon": r.icon or "📁",
                "color": r.color or "#95a5a6",
                "total": r.total,
            }
            for r in results
        ]

    def get_category_breakdown_pending(self, user_id, transaction_type, start_date, end_date):
        """Categorias com transações PENDENTES no período (fallback quando não há pagas)."""
        results = (
            self.db.query(
                Category.name,
                Category.icon,
                Category.color,
                func.sum(Transaction.base_amount).label("total"),
            )
            .join(Transaction, Transaction.category_id == Category.id)
            .filter(
                Transaction.user_id == user_id,
                Transaction.transaction_type == transaction_type,
                Transaction.status == TransactionStatus.PENDING,
                Transaction.paid_date.is_(None),
                Transaction.due_date >= start_date,
                Transaction.due_date <= end_date,
            )
            .group_by(Category.name, Category.icon, Category.color)
            .order_by(desc("total"))
            .limit(10)
            .all()
        )
        return [
            {
                "name": r.name,
                "icon": r.icon or "📁",
                "color": r.color or "#95a5a6",
                "total": r.total,
            }
            for r in results
        ]

    def get_category_breakdown_all(self, user_id, transaction_type, start_date, end_date):
        """Categorias com transações PAGAS + PENDENTES no período."""
        results = (
            self.db.query(
                Category.name,
                Category.icon,
                Category.color,
                func.sum(Transaction.base_amount).label("total"),
            )
            .join(Transaction, Transaction.category_id == Category.id)
            .filter(
                Transaction.user_id == user_id,
                Transaction.transaction_type == transaction_type,
                Transaction.status != TransactionStatus.CANCELLED,
                # due_date OU paid_date dentro do período
                func.coalesce(Transaction.paid_date, Transaction.due_date) >= start_date,
                func.coalesce(Transaction.paid_date, Transaction.due_date) <= end_date,
            )
            .group_by(Category.name, Category.icon, Category.color)
            .order_by(desc("total"))
            .limit(10)
            .all()
        )
        return [
            {
                "name": r.name,
                "icon": r.icon or "📁",
                "color": r.color or "#95a5a6",
                "total": r.total,
            }
            for r in results
        ]

    def get_upcoming_expenses(self, user_id: int, limit: int = 5) -> list[Transaction]:
        today = date.today()
        horizon = today + timedelta(days=30)
        return (
            self.db.query(Transaction)
            .options(joinedload(Transaction.category))
            .filter(
                Transaction.user_id == user_id,
                Transaction.transaction_type == TransactionType.EXPENSE,
                Transaction.status == TransactionStatus.PENDING,
                Transaction.paid_date.is_(None),
                Transaction.due_date <= horizon,
            )
            .order_by(asc(Transaction.due_date))
            .limit(limit)
            .all()
        )

    def get_pending_sum(
        self, user_id: int, transaction_type: TransactionType, start_date: date, end_date: date
    ) -> Decimal:
        """Soma das transações pendentes (sem paid_date) no período."""
        return self._get_sum(user_id, transaction_type, start_date, end_date, paid=False)

    def get_upcoming_transactions(
        self, user_id: int, days_ahead: int = 30, limit: int = 10
    ) -> list[Transaction]:
        """Vencimentos a pagar/receber (INCOME/EXPENSE pendentes).

        TRANSFER fora (não é vencimento de resultado — tem fluxo próprio).
        """
        today = date.today()
        horizon = today + timedelta(days=days_ahead)
        return (
            self.db.query(Transaction)
            .options(joinedload(Transaction.category))
            .filter(
                Transaction.user_id == user_id,
                Transaction.transaction_type.in_([TransactionType.INCOME, TransactionType.EXPENSE]),
                Transaction.status == TransactionStatus.PENDING,
                Transaction.paid_date.is_(None),
                Transaction.due_date >= today - timedelta(days=30),
                Transaction.due_date <= horizon,
            )
            .order_by(asc(Transaction.due_date))
            .limit(limit)
            .all()
        )

    def get_projecao_30_dias(
        self, user_id: int, reference_date: date | None = None
    ) -> dict[str, Any]:
        """Saldo atual + entradas e saídas pendentes nos próximos 30 dias → saldo projetado.

        Regra:
        - saldo_atual = saldo calculado das contas (BalanceService, regra única).
        - Entradas/saídas pendentes = INCOME/EXPENSE com status PENDING, sem paid_date,
          due_date dentro da janela [referência, referência + 30 dias].
        - TRANSFER nunca entra (não é vencimento de resultado).
        - CANCELLED nunca entra (status PENDING exclui cancelados por construção).
        - Vencidos (due_date < referência) são listados à parte dos próximos vencimentos.
        - Todos os valores são Decimal; não há conversão para float no cálculo.

        Retorna dicionário com totais e as listas de lançamentos que compõem cada total,
        permitindo conferir a composição na tela.
        """
        today = reference_date or date.today()
        horizon = today + timedelta(days=30)

        saldo_atual = self.balances.get_total_balance(user_id)

        base = (
            self.db.query(Transaction)
            .options(joinedload(Transaction.category))
            .filter(
                Transaction.user_id == user_id,
                Transaction.transaction_type.in_([TransactionType.INCOME, TransactionType.EXPENSE]),
                Transaction.status == TransactionStatus.PENDING,
                Transaction.paid_date.is_(None),
            )
        )

        vencidos = (
            base.filter(Transaction.due_date < today)
            .order_by(asc(Transaction.due_date))
            .all()
        )
        proximos = (
            base.filter(
                Transaction.due_date >= today, Transaction.due_date <= horizon
            )
            .order_by(asc(Transaction.due_date))
            .all()
        )

        entradas = [t for t in proximos if t.transaction_type == TransactionType.INCOME]
        saidas = [t for t in proximos if t.transaction_type == TransactionType.EXPENSE]

        total_entradas = money_sum(t.base_amount for t in entradas)
        total_saidas = money_sum(t.base_amount for t in saidas)
        saldo_projetado = (saldo_atual + total_entradas - total_saidas).quantize(
            Decimal("0.01")
        )

        return {
            "reference_date": today,
            "horizon": horizon,
            "saldo_atual": saldo_atual,
            "entradas_pendentes": total_entradas,
            "saidas_pendentes": total_saidas,
            "saldo_projetado": saldo_projetado,
            "lancamentos_entradas": entradas,
            "lancamentos_saidas": saidas,
            "vencidos": vencidos,
            "proximos_vencimentos": proximos,
        }

    def get_financial_health_score(self, user_id: int) -> dict[str, Any]:
        import math

        # Borda analítica (não-ledger): converte Decimal→float UMA vez aqui.
        # Heurística de score — precisão de centavos irrelevante.
        def _f(v) -> float:
            return float(v or 0)

        today = date.today()
        start_this_month = today.replace(day=1)
        end_this_month = today

        receita_mes = _f(
            self._get_sum(
                user_id, TransactionType.INCOME, start_this_month, end_this_month, paid=True
            )
        )
        despesa_mes = _f(
            self._get_sum(
                user_id, TransactionType.EXPENSE, start_this_month, end_this_month, paid=True
            )
        )

        poupanca = max(receita_mes - despesa_mes, 0)
        taxa_poupanca_pct = (poupanca / receita_mes * 100) if receita_mes > 0 else 0
        score_poupanca = min(taxa_poupanca_pct / 20.0 * 30, 30)

        if receita_mes > 0:
            ratio_desp = despesa_mes / receita_mes
            score_despesa = max(0.0, (1 - ratio_desp) / 0.2 * 25)
            score_despesa = min(score_despesa, 25)
        else:
            ratio_desp = 1.0
            score_despesa = 0.0

        monthly_incomes = []
        for i in range(3):
            m_start = (today.replace(day=1) - relativedelta(months=i + 1)).replace(day=1)
            m_end = m_start + relativedelta(months=1) - timedelta(days=1)
            val = _f(self._get_sum(user_id, TransactionType.INCOME, m_start, m_end, paid=True))
            monthly_incomes.append(val)

        if len(monthly_incomes) >= 2 and sum(monthly_incomes) > 0:
            mean_inc = sum(monthly_incomes) / len(monthly_incomes)
            variance = sum((x - mean_inc) ** 2 for x in monthly_incomes) / len(monthly_incomes)
            std_dev = math.sqrt(variance)
            cv = std_dev / mean_inc if mean_inc > 0 else 1.0
            score_regularidade = max(0.0, (0.5 - cv) / 0.4 * 20)
            score_regularidade = min(score_regularidade, 20)
        else:
            score_regularidade = 10.0

        saldo_contas = _f(self.get_saldo_calculado(user_id))

        media_despesa_mensal = (
            sum(
                _f(
                    self._get_sum(
                        user_id,
                        TransactionType.EXPENSE,
                        (today.replace(day=1) - relativedelta(months=i + 1)).replace(day=1),
                        (
                            (today.replace(day=1) - relativedelta(months=i + 1)).replace(day=1)
                            + relativedelta(months=1)
                            - timedelta(days=1)
                        ),
                        paid=True,
                    )
                )
                for i in range(3)
            )
            / 3
        )

        if media_despesa_mensal > 0:
            meses_reserva = saldo_contas / media_despesa_mensal
            score_liquidez = min(meses_reserva / 3.0 * 15, 15)
        else:
            score_liquidez = 0.0

        start_3m = today.replace(day=1) - relativedelta(months=3)
        num_categorias = (
            self.db.query(Transaction.category_id)
            .filter(
                Transaction.user_id == user_id,
                Transaction.transaction_type == TransactionType.EXPENSE,
                Transaction.paid_date >= start_3m,
            )
            .distinct()
            .count()
        )
        score_diversificacao = min(num_categorias / 5.0 * 10, 10)

        score_total = round(
            score_poupanca
            + score_despesa
            + score_regularidade
            + score_liquidez
            + score_diversificacao,
            1,
        )

        if score_total >= 80:
            classificacao = "Excelente"
        elif score_total >= 60:
            classificacao = "Bom"
        elif score_total >= 40:
            classificacao = "Regular"
        elif score_total >= 20:
            classificacao = "Atencao"
        else:
            classificacao = "Critico"

        recomendacoes = []
        if taxa_poupanca_pct < 10:
            recomendacoes.append(
                "Sua taxa de poupanca esta abaixo de 10%. Tente reduzir despesas "
                "nao essenciais ou aumentar suas receitas."
            )
        elif taxa_poupanca_pct < 20:
            recomendacoes.append(
                f"Voce esta poupando {taxa_poupanca_pct:.1f}% da sua renda. "
                "A meta recomendada e de 20% ou mais."
            )
        if ratio_desp > 0.9:
            recomendacoes.append(
                "Seus gastos representam mais de 90% da sua renda. "
                "Revise suas despesas fixas urgentemente."
            )
        if saldo_contas < media_despesa_mensal:
            recomendacoes.append(
                "Seu saldo atual e menor do que um mes de despesas. "
                "Priorize a construcao de uma reserva de emergencia."
            )
        if not recomendacoes:
            recomendacoes.append(
                "Parabens! Sua saude financeira esta em boa forma. "
                "Continue monitorando seus gastos e investimentos."
            )

        return {
            "score_total": score_total,
            "classificacao": classificacao,
            "dimensoes": {
                "poupanca": {
                    "score": round(score_poupanca, 1),
                    "max": 30,
                    "valor_pct": round(taxa_poupanca_pct, 1),
                },
                "despesas": {
                    "score": round(score_despesa, 1),
                    "max": 25,
                    "ratio_pct": round(ratio_desp * 100, 1),
                },
                "regularidade": {"score": round(score_regularidade, 1), "max": 20},
                "liquidez": {
                    "score": round(score_liquidez, 1),
                    "max": 15,
                    "meses_reserva": round(
                        saldo_contas / media_despesa_mensal if media_despesa_mensal > 0 else 0, 1
                    ),
                },
                "diversificacao": {
                    "score": round(score_diversificacao, 1),
                    "max": 10,
                    "num_categorias": num_categorias,
                },
            },
            "recomendacoes": recomendacoes,
            "receita_mes": round(receita_mes, 2),
            "despesa_mes": round(despesa_mes, 2),
            "saldo_contas": round(saldo_contas, 2),
        }
