# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Settlement Engine implementation."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional

from cacao_accounting.accounting_engine.common.context import (
    AuditStep,
    SettlementLine,
    SettlementResult,
)
from cacao_accounting.accounting_engine.common.rounding import RoundingManager
from cacao_accounting.i18n import _


@dataclass(frozen=True)
class SettlementOptions:
    """Opciones de calculo del settlement engine."""

    is_partial: bool = False
    rounding_policy: Optional[Dict[str, Any]] = None
    transaction_direction: Optional[str] = None
    document_currency: Optional[str] = None
    company_currency: Optional[str] = None
    settlement_currency: Optional[str] = None
    document_exchange_rate: Optional[Decimal] = None
    settlement_exchange_rate: Optional[Decimal] = None
    actual_cash_amount: Optional[Decimal] = None
    eligible_discount_amount: Optional[Decimal] = None
    explicit_exchange_difference: Optional[Decimal] = None


@dataclass(frozen=True)
class PaymentReferenceBaseAmounts:
    """Importes de una aplicación en moneda funcional."""

    allocated: Decimal
    payment: Decimal
    exchange_difference: Decimal


@dataclass(frozen=True)
class PaymentReferenceAmounts:
    """Importes de una aplicación en sus monedas documentales y funcional."""

    discount: Decimal
    adjustment: Decimal
    difference: Decimal
    cross_rate: Decimal
    payment_amount: Decimal
    base: PaymentReferenceBaseAmounts


@dataclass(frozen=True)
class PaymentReferenceOptions:
    """Contexto monetario de una aplicación individual."""

    document_currency: str
    payment_currency: str
    base_currency: str
    document_rate: Decimal
    payment_rate: Decimal
    cross_rate: Decimal
    declared_cross_rate: Decimal


@dataclass(frozen=True)
class ExchangeContext:
    """Contexto cambiario de una liquidación."""

    document_currency: Optional[str]
    company_currency: Optional[str]
    foreign_settlement: bool
    document_rate: Optional[Decimal]
    settlement_rate: Optional[Decimal]


@dataclass(frozen=True)
class OpenItemBookLeg:
    """Valor contable a descargar de una partida en un libro."""

    account_id: str
    direction: str
    carrying_value: Decimal


@dataclass(frozen=True)
class OpenItemBookPosting:
    """Variación firmada por cuenta y contrapartida cambiaria de un libro.

    Las cifras positivas representan débitos y las negativas, créditos.
    """

    account_changes: tuple[tuple[str, Decimal], ...]
    exchange_change: Decimal


class SettlementEngine:
    """Deterministic financial settlement engine."""

    def plan_open_item_book_posting(self, legs: list[OpenItemBookLeg], book_currency: str) -> OpenItemBookPosting:
        """Netea descargas por cuenta y obtiene la contrapartida cambiaria.

        Las valoraciones deben calcularse previamente desde la evidencia
        histórica y revaluaciones del libro; este método no consulta tasas ni
        persiste asientos.
        """
        from cacao_accounting.currency_precision import currency_decimals
        from cacao_accounting.numbers import quantize_money

        decimals = currency_decimals(book_currency)
        changes: dict[str, Decimal] = {}
        directions: set[str] = set()
        for leg in legs:
            value = leg.carrying_value
            if not leg.account_id or leg.direction not in {"debit", "credit"} or not value.is_finite() or value < 0:
                raise ValueError(_("La valoración de una partida no es válida para el libro."))
            try:
                if quantize_money(value, decimals) != value:
                    raise ValueError(_("La valoración de una partida no es válida para el libro."))
            except InvalidOperation as exc:
                raise ValueError(_("La valoración de una partida no es válida para el libro.")) from exc
            directions.add(leg.direction)
            change = -value if leg.direction == "debit" else value
            changes[leg.account_id] = changes.get(leg.account_id, Decimal("0")) + change
        if directions != {"debit", "credit"}:
            raise ValueError(_("La conciliación requiere partidas deudoras y acreedoras."))
        account_changes = tuple(sorted((account, amount) for account, amount in changes.items() if amount))
        return OpenItemBookPosting(
            account_changes=account_changes,
            exchange_change=-sum((amount for _, amount in account_changes), Decimal("0")),
        )

    def transfer_received_amount(self, amount: Decimal, source: str, destination: str, posting_date: date) -> Decimal:
        """Valora el importe recibido en la moneda de la cuenta destino."""
        from cacao_accounting.currency_precision import quantize_currency_amount
        from cacao_accounting.document_flow.currency_resolver import convert_currency_amount

        if not source or not destination:
            raise ValueError(_("La moneda del pago es obligatoria."))
        return quantize_currency_amount(convert_currency_amount(amount, source, destination, posting_date), destination)

    def payment_reference_total(
        self, references: list[dict[str, Any]], payment_currency: str, posting_date: date
    ) -> tuple[Decimal | None, list[str]]:
        """Prepara el total de referencias usando conversiones a la fecha del pago."""
        from cacao_accounting.currency_precision import CurrencyPrecisionError, quantize_currency_amount
        from cacao_accounting.document_flow.currency_resolver import MissingConversionRateError, convert_currency_amount

        total = Decimal("0")
        warnings: list[str] = []
        for reference in references:
            origin = str(reference.get("currency") or "")
            try:
                converted = convert_currency_amount(
                    Decimal(str(reference["pending_amount"])), origin, payment_currency, posting_date
                )
            except (CurrencyPrecisionError, MissingConversionRateError):
                warnings.append(
                    _(
                        "No se pudo convertir el saldo de %(document)s de %(origin)s a %(destination)s: "
                        "registre una tasa de cambio válida o capture el importe manualmente."
                    )
                    % {
                        "document": reference.get("document_no") or reference["reference_id"],
                        "origin": origin,
                        "destination": payment_currency,
                    }
                )
                continue
            total += converted
        if warnings:
            return None, warnings
        return quantize_currency_amount(total, payment_currency), warnings

    def early_payment_discount_limit(
        self,
        allocated: Decimal,
        invoice_date: date | None,
        payment_date: date,
        discount_days: int | None,
        discount_percent: Decimal | None,
    ) -> Decimal:
        """Calcula el máximo de pronto pago elegible para una referencia."""
        if invoice_date is None or discount_days is None or discount_percent is None:
            return Decimal("0")
        if payment_date > invoice_date + timedelta(days=discount_days):
            return Decimal("0")
        return allocated * discount_percent / Decimal("100")

    def calculate_payment_reference(
        self,
        allocated: Decimal,
        discount: Decimal,
        adjustment: Decimal,
        difference: Decimal,
        options: PaymentReferenceOptions,
    ) -> PaymentReferenceAmounts:
        """Valora una aplicación usando tasas documentales y de liquidación distintas."""
        from cacao_accounting.currency_precision import quantize_currency_amount

        quantum = Decimal("0.000000001")
        if options.cross_rate <= 0:
            raise ValueError(_("La tasa de cambio de la referencia debe ser mayor que cero."))
        if options.declared_cross_rate > 0 and options.declared_cross_rate.quantize(quantum) != options.cross_rate.quantize(
            quantum
        ):
            raise ValueError(
                _(
                    "La tasa de cambio de la referencia no corresponde a la tasa vigente del documento "
                    "y del pago; actualice el formulario antes de guardar."
                )
            )
        discount = quantize_currency_amount(discount, options.document_currency)
        adjustment = quantize_currency_amount(adjustment, options.document_currency)
        difference = quantize_currency_amount(difference, options.document_currency)
        cash_document = quantize_currency_amount(allocated - discount - adjustment, options.document_currency)
        if cash_document < 0:
            raise ValueError(_("Los ajustes no pueden superar el importe aplicado."))
        cash = quantize_currency_amount(cash_document * options.cross_rate, options.payment_currency)
        base_allocated = quantize_currency_amount(allocated * options.document_rate, options.base_currency)
        base_cash = quantize_currency_amount(cash * options.payment_rate, options.base_currency)
        base_adjustments = quantize_currency_amount((discount + adjustment) * options.document_rate, options.base_currency)
        fx = quantize_currency_amount(base_allocated - base_adjustments - base_cash, options.base_currency)
        return PaymentReferenceAmounts(
            discount,
            adjustment,
            difference,
            options.cross_rate,
            cash,
            PaymentReferenceBaseAmounts(base_allocated, base_cash, fx),
        )

    def calculate(
        self,
        document_total: Decimal,
        open_balance: Decimal,
        settlement_amount: Decimal,
        withholding_rules: List[Any],
        options: SettlementOptions | None = None,
    ) -> SettlementResult:
        """Calculate payments, collections and withholdings."""
        opts = options or SettlementOptions()
        rounding_policy = opts.rounding_policy
        transaction_direction = opts.transaction_direction
        document_currency = opts.document_currency
        company_currency = opts.company_currency
        settlement_currency = opts.settlement_currency or document_currency
        document_exchange_rate = opts.document_exchange_rate
        settlement_exchange_rate = opts.settlement_exchange_rate
        foreign_settlement = bool(document_currency and settlement_currency and document_currency != settlement_currency)
        actual_cash_amount = opts.actual_cash_amount
        eligible_discount_amount = opts.eligible_discount_amount
        explicit_exchange_difference = opts.explicit_exchange_difference
        settlement_lines: list[SettlementLine] = []
        audit_trail: list[AuditStep] = []
        warnings: list[str] = []
        errors: list[str] = []

        if settlement_amount <= 0:
            return SettlementResult(errors=["Settlement amount must be greater than zero."])

        step_counter = 1
        rounding_manager = RoundingManager(rounding_policy)
        proportion = (settlement_amount / document_total) if document_total > 0 else Decimal("1")

        settlement_lines, audit_trail, withholding_total, step_counter = self._build_withholding_lines(
            withholding_rules=withholding_rules,
            document_total=document_total,
            proportion=proportion,
            rounding_manager=rounding_manager,
            settlement_lines=settlement_lines,
            audit_trail=audit_trail,
            step_counter=step_counter,
        )

        if withholding_total > settlement_amount:
            return SettlementResult(
                gross_settlement_amount=settlement_amount,
                withholding_amount=withholding_total,
                settlement_lines=settlement_lines,
                audit_trail=audit_trail,
                errors=["Las retenciones calculadas no pueden ser mayores que el monto a liquidar."],
            )

        document_rate, settlement_rate = self._effective_rates(
            document_currency=document_currency,
            company_currency=company_currency,
            settlement_currency=settlement_currency,
            document_exchange_rate=document_exchange_rate,
            settlement_exchange_rate=settlement_exchange_rate,
        )
        if foreign_settlement and (not document_rate or not settlement_rate or document_rate <= 0 or settlement_rate <= 0):
            return SettlementResult(
                gross_settlement_amount=settlement_amount,
                withholding_amount=withholding_total,
                settlement_lines=settlement_lines,
                audit_trail=audit_trail,
                errors=[_("No existe una tasa de cambio vigente para conciliar moneda documental y moneda del pago.")],
            )
        if foreign_settlement:
            requested_cash_amount, cash_gap = self._foreign_cash_values(
                settlement_amount=settlement_amount,
                withholding_total=withholding_total,
                actual_cash_amount=actual_cash_amount,
                document_rate=document_rate or Decimal("1"),
                settlement_rate=settlement_rate or Decimal("1"),
            )
        else:
            requested_cash_amount = (
                actual_cash_amount if actual_cash_amount is not None else settlement_amount - withholding_total
            )
            cash_gap = settlement_amount - requested_cash_amount - withholding_total
        explicit_exchange_difference = explicit_exchange_difference or Decimal("0")
        payment_discount_amount, step_counter = self._apply_payment_discount(
            settlement_lines=settlement_lines,
            audit_trail=audit_trail,
            step_counter=step_counter,
            settlement_amount=settlement_amount,
            withholding_total=withholding_total,
            cash_gap=cash_gap,
            eligible_discount_amount=eligible_discount_amount,
        )
        cash_amount = requested_cash_amount
        unallocated_difference = self._unallocated_difference(
            settlement_amount=settlement_amount,
            cash_amount=cash_amount,
            withholding_total=withholding_total,
            payment_discount_amount=payment_discount_amount,
            explicit_exchange_difference=explicit_exchange_difference,
            foreign_settlement=foreign_settlement,
            document_rate=document_rate,
            settlement_rate=settlement_rate,
        )
        if unallocated_difference > 0 and not foreign_settlement:
            errors.append(
                "El efectivo declarado, las retenciones y el descuento no cuadran con la liquidación. "
                "Registre la diferencia mediante un ajuste contable explícito."
            )
        exchange_values = self._exchange_components(
            open_balance=open_balance,
            settlement_amount=settlement_amount,
            cash_amount=cash_amount,
            withholding_total=withholding_total,
            payment_discount_amount=payment_discount_amount,
            document_total=document_total,
            proportion=proportion,
            transaction_direction=transaction_direction,
            rounding_manager=rounding_manager,
            exchange=ExchangeContext(
                document_currency=document_currency,
                company_currency=company_currency,
                foreign_settlement=foreign_settlement,
                document_rate=document_rate,
                settlement_rate=settlement_rate,
            ),
        )
        if exchange_values is None:
            return SettlementResult(
                gross_settlement_amount=settlement_amount,
                cash_amount=cash_amount,
                withholding_amount=withholding_total,
                settlement_lines=settlement_lines,
                audit_trail=audit_trail,
                warnings=warnings,
                errors=[_("No existe una tasa de cambio vigente para valorar la liquidación.")],
            )
        exchange_difference, unrealized_exchange_difference, remaining_balance = exchange_values
        exchange_difference += explicit_exchange_difference
        return SettlementResult(
            gross_settlement_amount=settlement_amount,
            cash_amount=cash_amount,
            withholding_amount=withholding_total,
            payment_discount_amount=payment_discount_amount,
            exchange_difference=exchange_difference,
            unrealized_exchange_difference=unrealized_exchange_difference,
            remaining_balance=remaining_balance,
            settlement_lines=settlement_lines,
            audit_trail=audit_trail,
            warnings=warnings,
            errors=errors,
        )

    def _build_withholding_lines(
        self,
        *,
        withholding_rules: List[Any],
        document_total: Decimal,
        proportion: Decimal,
        rounding_manager: RoundingManager,
        settlement_lines: list[SettlementLine],
        audit_trail: list[AuditStep],
        step_counter: int,
    ) -> tuple[list[SettlementLine], list[AuditStep], Decimal, int]:
        """Calcula retenciones y conserva los importes canonizados en snapshots."""
        withholding_total = Decimal("0")
        for rule in withholding_rules:
            if rule.calculation_method == "manual":
                rule_base = rounding_manager.round(rule.base_amount, context_key="fiscal")
                amount = rounding_manager.round(rule.amount, context_key="fiscal")
                formula = f"snapshot base {rule_base}, amount {amount}"
            else:
                rule_base = rounding_manager.round(document_total * proportion, context_key="fiscal")
                amount = rounding_manager.round(rule_base * rule.rate / Decimal("100"), context_key="fiscal")
                formula = f"({document_total} * {proportion}) * {rule.rate}%"
            settlement_lines.append(
                SettlementLine(
                    line_id=f"SETTLE-{step_counter:03}",
                    concept=rule.concept,
                    type="withholding" if rule.tax_type == "withholding" else rule.tax_type,
                    base_amount=rule_base,
                    rate=rule.rate,
                    amount=amount,
                    recognition_event=rule.recognition_event,
                    accounting_treatment=rule.accounting_treatment,
                    account_id=getattr(rule, "account_id", None),
                    affects_settlement=bool(getattr(rule, "affects_settlement", False) or rule.tax_type == "withholding"),
                )
            )
            withholding_total += amount
            audit_trail.append(
                AuditStep(
                    step=step_counter,
                    concept=rule.concept,
                    formula=formula,
                    base_amount=rule_base,
                    rate=rule.rate,
                    result=amount,
                    reason=f"Proportional withholding for {proportion * 100}% of document.",
                )
            )
            step_counter += 1
        return settlement_lines, audit_trail, withholding_total, step_counter

    def _apply_payment_discount(
        self,
        *,
        settlement_lines: list[SettlementLine],
        audit_trail: list[AuditStep],
        step_counter: int,
        settlement_amount: Decimal,
        withholding_total: Decimal,
        cash_gap: Decimal,
        eligible_discount_amount: Optional[Decimal],
    ) -> tuple[Decimal, int]:
        """Agrega el descuento por pronto pago y devuelve importe y siguiente paso."""
        discount_capacity = settlement_amount - withholding_total if cash_gap < 0 else cash_gap
        if not eligible_discount_amount or discount_capacity <= 0:
            return Decimal("0"), step_counter
        payment_discount_amount = min(discount_capacity, eligible_discount_amount)
        settlement_lines.append(
            SettlementLine(
                line_id=f"SETTLE-{step_counter:03}",
                concept="payment_discount",
                type="discount",
                base_amount=settlement_amount,
                rate=Decimal("0"),
                amount=payment_discount_amount,
                recognition_event="settlement",
                accounting_treatment="payment_discount",
            )
        )
        audit_trail.append(
            AuditStep(
                step=step_counter,
                concept="payment_discount",
                formula=f"min({discount_capacity}, {eligible_discount_amount})",
                base_amount=settlement_amount,
                rate=Decimal("0"),
                result=payment_discount_amount,
                reason="Early payment discount applied to settlement.",
            )
        )
        return payment_discount_amount, step_counter + 1

    def _effective_rates(
        self,
        *,
        document_currency: Optional[str],
        company_currency: Optional[str],
        settlement_currency: Optional[str],
        document_exchange_rate: Optional[Decimal],
        settlement_exchange_rate: Optional[Decimal],
    ) -> tuple[Optional[Decimal], Optional[Decimal]]:
        """Resuelve las tasas efectivas a moneda compañía para documento y efectivo."""
        document_rate = document_exchange_rate
        if document_rate is None and document_currency == company_currency:
            document_rate = Decimal("1")
        settlement_rate = settlement_exchange_rate
        if settlement_rate is None and settlement_currency == company_currency:
            settlement_rate = Decimal("1")
        return document_rate, settlement_rate

    def _foreign_cash_values(
        self,
        *,
        settlement_amount: Decimal,
        withholding_total: Decimal,
        actual_cash_amount: Optional[Decimal],
        document_rate: Decimal,
        settlement_rate: Decimal,
    ) -> tuple[Decimal, Decimal]:
        """Calcula efectivo solicitado y brecha comparando valores en moneda compañía."""
        settlement_in_payment_currency = settlement_amount * document_rate / settlement_rate
        requested_cash_amount = (
            actual_cash_amount
            if actual_cash_amount is not None
            else settlement_in_payment_currency - (withholding_total * document_rate / settlement_rate)
        )
        cash_gap = (
            (settlement_amount * document_rate)
            - (requested_cash_amount * settlement_rate)
            - (withholding_total * document_rate)
        )
        return requested_cash_amount, cash_gap

    def _unallocated_difference(
        self,
        *,
        settlement_amount: Decimal,
        cash_amount: Decimal,
        withholding_total: Decimal,
        payment_discount_amount: Decimal,
        explicit_exchange_difference: Decimal,
        foreign_settlement: bool,
        document_rate: Optional[Decimal],
        settlement_rate: Optional[Decimal],
    ) -> Decimal:
        """Compara la liquidación en una base monetaria común."""
        if foreign_settlement:
            difference = (
                (settlement_amount * (document_rate or Decimal("1")))
                - (cash_amount * (settlement_rate or Decimal("1")))
                - (withholding_total * (document_rate or Decimal("1")))
                - (payment_discount_amount * (document_rate or Decimal("1")))
            )
        else:
            difference = settlement_amount - cash_amount - withholding_total - payment_discount_amount
        return difference - explicit_exchange_difference

    def _exchange_components(
        self,
        *,
        open_balance: Decimal,
        settlement_amount: Decimal,
        cash_amount: Decimal,
        withholding_total: Decimal,
        payment_discount_amount: Decimal,
        document_total: Decimal,
        proportion: Decimal,
        transaction_direction: Optional[str],
        rounding_manager: RoundingManager,
        exchange: ExchangeContext,
    ) -> Optional[tuple[Decimal, Decimal, Decimal]]:
        """Calcula diferencia realizada, no realizada y saldo remanente."""
        document_is_functional = not self._uses_foreign_currency(exchange.document_currency, exchange.company_currency)
        if document_is_functional:
            carried_balance_company = rounding_manager.round(open_balance * proportion, context_key="accounting")
            if exchange.foreign_settlement:
                return Decimal("0"), Decimal("0"), open_balance - carried_balance_company
            return Decimal("0"), Decimal("0"), open_balance - settlement_amount
        settlement_for_difference = settlement_amount
        unrealized_rate = exchange.settlement_rate
        if exchange.foreign_settlement:
            document_rate = exchange.document_rate
            settlement_rate = exchange.settlement_rate
            if not document_rate or not settlement_rate or settlement_rate <= 0:
                return None
            actual_settlement_value = cash_amount * settlement_rate
            document_settlement_value = (withholding_total + payment_discount_amount) * document_rate
            settlement_for_difference = (actual_settlement_value + document_settlement_value) / settlement_rate
            unrealized_rate = document_rate
        exchange_difference, carried_balance_company = self._calculate_exchange_difference(
            open_balance=open_balance,
            settlement_amount=settlement_for_difference,
            proportion=proportion,
            transaction_direction=transaction_direction,
            rounding_manager=rounding_manager,
            document_exchange_rate=exchange.document_rate,
            settlement_exchange_rate=exchange.settlement_rate,
        )
        remaining_balance = open_balance - carried_balance_company
        unrealized_exchange_difference = self._calculate_unrealized_exchange_difference(
            open_balance=open_balance,
            settlement_amount=settlement_amount,
            document_total=document_total,
            remaining_balance=remaining_balance,
            transaction_direction=transaction_direction,
            rounding_manager=rounding_manager,
            settlement_exchange_rate=unrealized_rate,
        )
        return exchange_difference, unrealized_exchange_difference, remaining_balance

    def _uses_foreign_currency(self, document_currency: Optional[str], company_currency: Optional[str]) -> bool:
        """Indica si la liquidacion requiere calculo cambiario."""
        return bool(document_currency and company_currency and document_currency != company_currency)

    def _calculate_exchange_difference(
        self,
        *,
        open_balance: Decimal,
        settlement_amount: Decimal,
        proportion: Decimal,
        transaction_direction: Optional[str],
        rounding_manager: RoundingManager,
        document_exchange_rate: Optional[Decimal],
        settlement_exchange_rate: Optional[Decimal],
    ) -> tuple[Decimal, Decimal]:
        """Calcula diferencia cambiaria realizada en moneda compañía."""
        del document_exchange_rate
        if settlement_exchange_rate is None or settlement_exchange_rate == Decimal("0"):
            return Decimal("0"), rounding_manager.round(open_balance * proportion, context_key="accounting")
        applied_rate: Decimal = settlement_exchange_rate
        carried_balance_company = rounding_manager.round(open_balance * proportion, context_key="accounting")
        settlement_company_amount = rounding_manager.round(
            settlement_amount * applied_rate,
            context_key="accounting",
        )
        if transaction_direction == "sales":
            return settlement_company_amount - carried_balance_company, carried_balance_company
        return carried_balance_company - settlement_company_amount, carried_balance_company

    def _calculate_unrealized_exchange_difference(
        self,
        *,
        open_balance: Decimal,
        settlement_amount: Decimal,
        document_total: Decimal,
        remaining_balance: Decimal,
        transaction_direction: Optional[str],
        rounding_manager: RoundingManager,
        settlement_exchange_rate: Optional[Decimal],
    ) -> Decimal:
        """Calculate revaluation for the unpaid foreign-currency balance after a partial settlement."""
        del open_balance
        if settlement_exchange_rate in (None, Decimal("0")) or document_total <= 0:
            return Decimal("0")
        if settlement_exchange_rate is None:
            return Decimal("0")
        remaining_transaction_balance = document_total - settlement_amount
        if remaining_transaction_balance <= 0 or remaining_balance <= 0:
            return Decimal("0")
        revalued_remaining_balance = rounding_manager.round(
            remaining_transaction_balance * settlement_exchange_rate,
            context_key="accounting",
        )
        if transaction_direction == "sales":
            return revalued_remaining_balance - remaining_balance
        return remaining_balance - revalued_remaining_balance
