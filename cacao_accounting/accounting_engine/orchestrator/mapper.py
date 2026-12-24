# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Accounting Mapper implementation."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from typing import Optional

from cacao_accounting.accounting_engine.common.context import (
    CalculationContext,
    FiscalResult,
    JournalEntryLineProforma,
    JournalEntryProforma,
    LandedCostResult,
    SettlementResult,
)
from cacao_accounting.currency_precision import CurrencyPrecisionError, currency_decimals
from cacao_accounting.i18n import _
from cacao_accounting.numbers import money_quantum, quantize_money


class AccountingMapper:
    """Maps economic results from engines to pro-forma journal entries."""

    def map_to_proforma(
        self,
        context: CalculationContext,
        fiscal: Optional[FiscalResult] = None,
        landed: Optional[LandedCostResult] = None,
        settlement: Optional[SettlementResult] = None,
    ) -> JournalEntryProforma:
        """Create a pro-forma journal entry from engine results."""
        if landed and context.document_type == "import_landed_cost":
            lines = self._map_landed_cost_lines(context, landed, fiscal)
        elif context.event_type in {
            "internal_transfer_confirmed",
            "bank_debit_note_confirmed",
            "bank_credit_note_confirmed",
        }:
            lines = self._map_treasury_transfer(context)
        elif settlement and context.event_type in {"payment_confirmed", "collection_confirmed", "refund_confirmed"}:
            lines = self._map_settlement_event(context, settlement)
        else:
            lines = self._map_document_event(context, fiscal, settlement, landed)
        return self._finalize_proforma(context, lines)

    def _map_treasury_transfer(self, context: CalculationContext) -> list[JournalEntryLineProforma]:
        """Map both bank legs and the realized difference for one ledger currency."""
        if len(context.treasury_lines) != 2:
            raise ValueError(_("La transferencia interna requiere dos movimientos bancarios."))
        try:
            book_decimals = currency_decimals(context.company_currency)
        except CurrencyPrecisionError as exc:
            raise ValueError(_("La moneda del libro requiere precisión decimal configurada.")) from exc

        lines: list[JournalEntryLineProforma] = []
        for item in context.treasury_lines:
            try:
                transaction_amount = quantize_money(item.amount, currency_decimals(item.currency))
            except CurrencyPrecisionError as exc:
                raise ValueError(_("La moneda de la cuenta bancaria requiere precisión decimal configurada.")) from exc
            company_amount = quantize_money(transaction_amount * item.exchange_rate, book_decimals)
            lines.append(
                JournalEntryLineProforma(
                    account_id=item.account_id,
                    debit=company_amount if item.side == "debit" else Decimal("0"),
                    credit=company_amount if item.side == "credit" else Decimal("0"),
                    transaction_currency=item.currency,
                    company_currency=context.company_currency,
                    amount_transaction_currency=transaction_amount,
                    amount_company_currency=company_amount,
                    exchange_rate_used=item.exchange_rate,
                    description=item.description,
                    bank_account_id=item.bank_account_id,
                )
            )

        difference = sum((line.credit - line.debit for line in lines), Decimal("0"))
        if difference and context.event_type == "internal_transfer_confirmed":
            account_key = "exchange_loss_account_id" if difference > 0 else "exchange_gain_account_id"
            account_id = context.references.get(account_key)
            if not account_id:
                raise ValueError(
                    _("La transferencia multimoneda requiere cuentas de ganancia/pérdida cambiaria configuradas.")
                )
            amount = abs(difference)
            lines.append(
                JournalEntryLineProforma(
                    account_id=str(account_id),
                    debit=amount if difference > 0 else Decimal("0"),
                    credit=amount if difference < 0 else Decimal("0"),
                    transaction_currency=context.company_currency,
                    company_currency=context.company_currency,
                    amount_transaction_currency=amount,
                    amount_company_currency=amount,
                    exchange_rate_used=Decimal("1"),
                    description=_("Diferencia cambiaria de transferencia interna"),
                    is_internal_fx_difference=True,
                )
            )
        return lines

    def _map_landed_cost_lines(
        self,
        context: CalculationContext,
        landed: LandedCostResult,
        fiscal: Optional[FiscalResult],
    ) -> list[JournalEntryLineProforma]:
        """Map the landed-cost proration to inventory debits against the bridge."""
        lines = self._map_explicit_account_lines(context)
        lines.extend(self._map_landed_inventory_lines(context, landed))
        lines.extend(self._map_fiscal_lines(context, fiscal, skip_capitalizable=True))
        return lines

    def _map_landed_inventory_lines(
        self,
        context: CalculationContext,
        landed: LandedCostResult,
    ) -> list[JournalEntryLineProforma]:
        """Debita a inventario el prorrateo capitalizable del expediente."""
        from cacao_accounting.contabilidad.default_accounts import CAPITALIZED_INVENTORY_REFERENCE

        inventory_accounts = context.references.get("landed_inventory_accounts", {}) or {}
        lines: list[JournalEntryLineProforma] = []
        for allocation in landed.allocations:
            account_id = inventory_accounts.get(str(allocation.item_line_id))
            amount = allocation.allocated_total
            if not account_id or amount <= 0:
                continue
            lines.append(
                self._build_line(
                    context,
                    str(account_id),
                    amount,
                    side="debit",
                    description=f"{allocation.item_line_id} - Costo Importacion",
                    exchange_rate=self._document_exchange_rate(context),
                    # La capitalización desde una factura es un ajuste de
                    # valoración del inventario, no un movimiento de stock;
                    # el marcador permite a la guarda de cuentas distinguirla.
                    reference_type=CAPITALIZED_INVENTORY_REFERENCE,
                )
            )
        return lines

    def _map_document_event(
        self,
        context: CalculationContext,
        fiscal: Optional[FiscalResult],
        settlement: Optional[SettlementResult],
        landed: Optional[LandedCostResult] = None,
    ) -> list[JournalEntryLineProforma]:
        """Map invoice-like events such as purchase or sales confirmations."""
        explicit_lines = self._map_explicit_account_lines(
            context,
            included_tax_total=self._mapped_included_tax_total(fiscal),
        )
        lines = list(explicit_lines)
        has_landed_allocation = bool(landed and landed.allocations)
        lines.extend(self._map_fiscal_lines(context, fiscal, skip_capitalizable=has_landed_allocation))
        if landed and has_landed_allocation:
            lines.extend(self._map_landed_inventory_lines(context, landed))
        if not explicit_lines:
            total_goods = (
                fiscal.net_goods_total
                if fiscal and fiscal.tax_lines and any(line.included_in_price for line in fiscal.tax_lines)
                else sum((item.net_amount for item in context.items), Decimal("0"))
            )
            goods_account = self._resolve_goods_account(context)
            if total_goods > 0 and goods_account:
                side = "debit" if context.transaction_direction == "purchase" else "credit"
                lines.append(
                    self._build_line(
                        context,
                        goods_account,
                        total_goods,
                        side=side,
                        description=f"Base Goods - {context.document_type}",
                        exchange_rate=self._document_exchange_rate(context),
                    )
                )
        if self._requires_party_balance(context):
            lines.extend(self._balance_against_party(context, lines))
        elif settlement and settlement.gross_settlement_amount > 0:
            lines.append(
                self._build_party_line(
                    context,
                    amount=settlement.gross_settlement_amount,
                    side="credit" if context.transaction_direction == "purchase" else "debit",
                    description=f"Party Balance - {context.document_type}",
                    exchange_rate=self._document_exchange_rate(context),
                )
            )
        return lines

    def _map_settlement_event(
        self,
        context: CalculationContext,
        settlement: SettlementResult,
    ) -> list[JournalEntryLineProforma]:
        """Map payment and collection events."""
        lines = [self._build_settlement_balance_line(context, settlement)]
        lines.extend(self._map_cash_line(context, settlement))
        lines.extend(self._map_settlement_tax_lines(context, settlement))
        lines.extend(self._map_settlement_adjustment_lines(context, settlement))
        return lines

    def _build_settlement_balance_line(
        self,
        context: CalculationContext,
        settlement: SettlementResult,
    ) -> JournalEntryLineProforma:
        """Build the AR/AP or advance line settled by the payment."""
        advance_account = context.references.custom_references.get("advance_account_id")
        use_advance_as_party_balance = bool(
            context.references.custom_references.get("use_advance_as_party_balance") and advance_account
        )
        account_id = (
            str(advance_account or "") if use_advance_as_party_balance else context.references.get("party_account", "")
        )
        document_currency = context.references.get("settlement_document_currency")
        line_context = replace(context, currency=document_currency) if document_currency else context
        return self._build_line(
            line_context,
            account_id,
            settlement.gross_settlement_amount,
            side=self._settlement_balance_side(line_context),
            description=f"Settlement - {context.document_type}",
            exchange_rate=self._document_exchange_rate(line_context),
            # El tercero se conserva siempre, también en un anticipo sin
            # referencias: la cuenta de anticipo es una cuenta de control AR/AP
            # y su saldo debe reconciliar contra el subledger y abrir partida
            # para el tercero (#2605).
            party_id=context.party_id,
        )

    def _map_cash_line(
        self,
        context: CalculationContext,
        settlement: SettlementResult,
    ) -> list[JournalEntryLineProforma]:
        """Map the cash or bank leg of a settlement."""
        cash_account = self._resolve_cash_account(context)
        if not cash_account or settlement.cash_amount <= 0:
            return []
        return [
            self._build_line(
                context,
                cash_account,
                settlement.cash_amount,
                side=self._settlement_cash_side(context),
                description=f"Cash/Bank - {context.document_type}",
                exchange_rate=self._settlement_exchange_rate(context),
                exchange_rate_source="settlement",
            )
        ]

    def _map_settlement_tax_lines(
        self,
        context: CalculationContext,
        settlement: SettlementResult,
    ) -> list[JournalEntryLineProforma]:
        """Map withholding and settlement tax lines."""
        lines: list[JournalEntryLineProforma] = []
        for withholding_line in settlement.settlement_lines:
            if withholding_line.type != "withholding" and not withholding_line.affects_settlement:
                continue
            account_id = self._resolve_tax_account(context, withholding_line.account_id)
            if not account_id or withholding_line.amount <= 0:
                continue
            lines.append(
                self._build_line(
                    context,
                    account_id,
                    withholding_line.amount,
                    side=self._settlement_tax_side(context),
                    description=f"{withholding_line.concept} - {context.document_type}",
                    exchange_rate=self._settlement_exchange_rate(context),
                    exchange_rate_source="settlement",
                    party_id=context.party_id,
                )
            )
        return lines

    def _map_settlement_adjustment_lines(
        self,
        context: CalculationContext,
        settlement: SettlementResult,
    ) -> list[JournalEntryLineProforma]:
        """Map exchange, discount and unrealized revaluation settlement lines."""
        lines: list[JournalEntryLineProforma] = []
        if settlement.exchange_difference != 0:
            lines.append(self._build_exchange_difference_line(context, settlement.exchange_difference))
        if settlement.payment_discount_amount > 0:
            lines.append(self._build_payment_discount_line(context, settlement.payment_discount_amount))
        if settlement.unrealized_exchange_difference != 0:
            lines.append(self._build_unrealized_exchange_difference_line(context, settlement.unrealized_exchange_difference))
            lines.append(self._build_unrealized_party_offset_line(context, settlement.unrealized_exchange_difference))
        return lines

    def _settlement_balance_side(self, context: CalculationContext) -> str:
        """Return the side used to clear the party or advance balance."""
        is_refund = context.event_type == "refund_confirmed"
        match context.transaction_direction:
            case "purchase":
                return "credit" if is_refund else "debit"
            case _:
                return "debit" if is_refund else "credit"

    def _settlement_cash_side(self, context: CalculationContext) -> str:
        """Return the side used by the cash or bank movement."""
        is_refund = context.event_type == "refund_confirmed"
        match context.transaction_direction:
            case "purchase":
                return "debit" if is_refund else "credit"
            case _:
                return "credit" if is_refund else "debit"

    def _settlement_tax_side(self, context: CalculationContext) -> str:
        """Return the side used by settlement tax or withholding lines."""
        is_refund = context.event_type == "refund_confirmed"
        match context.transaction_direction:
            case "purchase":
                return "debit" if is_refund else "credit"
            case _:
                return "credit" if is_refund else "debit"

    def _map_fiscal_lines(
        self,
        context: CalculationContext,
        fiscal: Optional[FiscalResult],
        *,
        skip_capitalizable: bool = False,
    ) -> list[JournalEntryLineProforma]:
        """Map fiscal lines for invoice-like events."""
        if not fiscal:
            return []
        lines: list[JournalEntryLineProforma] = []
        for fiscal_line in fiscal.tax_lines:
            if not fiscal_line.affects_document_total:
                continue
            if skip_capitalizable and fiscal_line.accounting_treatment == "capitalizable_inventory_cost":
                continue
            account_id = self._resolve_tax_account(context, fiscal_line.account_id, concept=fiscal_line.concept)
            if not account_id:
                # Una regla exenta o al 0 % no mueve importe y puede omitir
                # cuenta; bloquearla impediría contabilizar el documento (#2410).
                if fiscal_line.amount == 0:
                    continue
                raise ValueError(
                    _("La línea fiscal '%(concept)s' requiere una cuenta contable.") % {"concept": fiscal_line.concept}
                )
            is_debit = (context.transaction_direction == "purchase" and fiscal_line.type != "withholding") or (
                context.transaction_direction == "sales" and fiscal_line.type == "withholding"
            )
            if context.event_type in {
                "sales_credit_note_confirmed",
                "purchase_credit_note_confirmed",
                "sales_return_confirmed",
            }:
                is_debit = not is_debit
            side = "debit" if is_debit else "credit"
            lines.append(
                self._build_line(
                    context,
                    account_id,
                    fiscal_line.amount,
                    side=side,
                    description=f"{fiscal_line.concept} - {context.document_type}",
                    exchange_rate=self._document_exchange_rate(context),
                )
            )
        return lines

    def _build_party_line(
        self,
        context: CalculationContext,
        *,
        amount: Decimal,
        side: str,
        description: str,
        exchange_rate: Decimal,
    ) -> JournalEntryLineProforma:
        """Build a pro-forma line against the counterparty account."""
        party_account = context.references.get("party_account")
        if not party_account:
            return self._build_line(
                context,
                "",
                Decimal("0"),
                side=side,
                description=description,
                exchange_rate=exchange_rate,
                party_id=context.party_id,
            )
        return self._build_line(
            context,
            party_account,
            amount,
            side=side,
            description=description,
            exchange_rate=exchange_rate,
            party_id=context.party_id,
        )

    def _build_exchange_difference_line(
        self,
        context: CalculationContext,
        exchange_difference: Decimal,
    ) -> JournalEntryLineProforma:
        """Build the realized exchange gain/loss line in company currency."""
        if context.event_type == "refund_confirmed":
            exchange_difference = -exchange_difference
        side = "credit" if exchange_difference > 0 else "debit"
        account_id = (
            context.references.get("exchange_gain_account_id")
            if exchange_difference > 0
            else context.references.get("exchange_loss_account_id")
        )
        return self._build_line(
            context,
            account_id or "",
            abs(exchange_difference),
            side=side,
            description=f"Exchange Difference - {context.document_type}",
            exchange_rate=self._settlement_exchange_rate(context),
            exchange_rate_source="settlement",
            transaction_amount=Decimal("0"),
            amount_is_company_currency=True,
            is_internal_fx_difference=True,
        )

    def _build_unrealized_exchange_difference_line(
        self,
        context: CalculationContext,
        exchange_difference: Decimal,
    ) -> JournalEntryLineProforma:
        """Build the unrealized exchange revaluation line in company currency."""
        if context.event_type == "refund_confirmed":
            exchange_difference = -exchange_difference
        side = "credit" if exchange_difference > 0 else "debit"
        account_id = (
            context.references.get("unrealized_exchange_gain_account_id")
            if exchange_difference > 0
            else context.references.get("unrealized_exchange_loss_account_id")
        )
        return self._build_line(
            context,
            account_id or "",
            abs(exchange_difference),
            side=side,
            description=f"Unrealized Exchange Difference - {context.document_type}",
            exchange_rate=self._settlement_exchange_rate(context),
            exchange_rate_source="settlement",
            transaction_amount=Decimal("0"),
            amount_is_company_currency=True,
            is_internal_fx_difference=True,
        )

    def _build_unrealized_party_offset_line(
        self,
        context: CalculationContext,
        exchange_difference: Decimal,
    ) -> JournalEntryLineProforma:
        """Build the control-account offset required for unrealized revaluation."""
        if context.event_type == "refund_confirmed":
            exchange_difference = -exchange_difference
        side = "debit" if exchange_difference > 0 else "credit"
        return self._build_line(
            context,
            context.references.get("party_account") or "",
            abs(exchange_difference),
            side=side,
            description=f"Unrealized Exchange Offset - {context.document_type}",
            exchange_rate=self._settlement_exchange_rate(context),
            exchange_rate_source="settlement",
            party_id=context.party_id,
            transaction_amount=Decimal("0"),
            amount_is_company_currency=True,
        )

    def _build_payment_discount_line(
        self,
        context: CalculationContext,
        payment_discount_amount: Decimal,
    ) -> JournalEntryLineProforma:
        """Build the payment discount line in company currency."""
        is_refund = context.event_type == "refund_confirmed"
        if is_refund:
            side = "debit" if context.transaction_direction == "purchase" else "credit"
        else:
            side = "credit" if context.transaction_direction == "purchase" else "debit"
        account_id = (
            context.references.get("purchase_discount_account_id")
            if context.transaction_direction == "purchase"
            else context.references.get("sales_discount_account_id")
        )
        return self._build_line(
            context,
            account_id or "",
            payment_discount_amount,
            side=side,
            description=f"Payment Discount - {context.document_type}",
            exchange_rate=self._settlement_exchange_rate(context),
            exchange_rate_source="settlement",
        )

    def _build_line(
        self,
        context: CalculationContext,
        account_id: str,
        amount: Decimal,
        *,
        side: str,
        description: str,
        exchange_rate: Decimal,
        exchange_rate_source: str = "document",
        party_id: str | None = None,
        transaction_amount: Decimal | None = None,
        amount_is_company_currency: bool = False,
        is_internal_fx_difference: bool = False,
        is_rounding_difference: bool = False,
        company_amount_override: Decimal | None = None,
        reference_type: str | None = None,
    ) -> JournalEntryLineProforma:
        """Create a multi-currency pro-forma line."""
        transaction_value = amount if transaction_amount is None else transaction_amount
        company_amount = amount if amount_is_company_currency else transaction_value * exchange_rate
        if company_amount_override is not None:
            company_amount = company_amount_override
        debit = company_amount if side == "debit" else Decimal("0")
        credit = company_amount if side == "credit" else Decimal("0")
        return JournalEntryLineProforma(
            account_id=account_id,
            debit=debit,
            credit=credit,
            transaction_currency=context.company_currency if amount_is_company_currency else context.currency,
            company_currency=context.company_currency,
            amount_transaction_currency=transaction_value,
            amount_company_currency=company_amount,
            exchange_rate_used=exchange_rate,
            exchange_rate_source=exchange_rate_source,
            description=description,
            # Sin tercero el contexto trae "" y la FK del GL exige NULL.
            party_id=party_id or None,
            is_internal_fx_difference=is_internal_fx_difference,
            is_rounding_difference=is_rounding_difference,
            reference_type=reference_type,
        )

    def _finalize_proforma(
        self,
        context: CalculationContext,
        lines: list[JournalEntryLineProforma],
    ) -> JournalEntryProforma:
        """Ensure the pro-forma entry is balanced."""
        proforma = JournalEntryProforma(lines=lines, memo=f"Pro-forma for {context.document_type}")
        if proforma.is_balanced or not lines:
            return proforma
        total_debit_amount = sum((line.debit for line in lines), Decimal("0"))
        total_credit_amount = sum((line.credit for line in lines), Decimal("0"))
        diff = total_debit_amount - total_credit_amount
        advance_account = context.references.custom_references.get("advance_account_id")
        open_payment_amount = Decimal(str(context.references.custom_references.get("open_payment_amount", "0")))
        if advance_account and open_payment_amount > 0 and diff != 0:
            advance_rate = self._settlement_exchange_rate(context)
            residual_bound = self._rounding_difference_bound(context, lines) or Decimal("0")
            if abs(diff) <= open_payment_amount * advance_rate + residual_bound:
                lines.append(
                    self._build_line(
                        context,
                        str(advance_account),
                        abs(diff),
                        side="credit" if diff > 0 else "debit",
                        description=f"Open Payment Balance - {context.document_type}",
                        exchange_rate=advance_rate,
                        transaction_amount=self._company_to_transaction(abs(diff), advance_rate),
                        amount_is_company_currency=True,
                        party_id=context.party_id,
                    )
                )
                return JournalEntryProforma(lines=lines, memo=f"Pro-forma for {context.document_type}")
        rounding_account = context.references.get("default_rounding_account_id")
        pre_quantization_bound = Decimal(str(context.references.custom_references.get("treasury_pre_quantization_bound", "0")))
        rounding_bound = (self._rounding_difference_bound(context, lines) or Decimal("0")) + pre_quantization_bound
        if rounding_account and self._rounding_residual_is_explainable(context, lines, diff, rounding_bound):
            is_treasury_event = context.event_type in {
                "internal_transfer_confirmed",
                "bank_debit_note_confirmed",
                "bank_credit_note_confirmed",
            }
            rounding_rate = Decimal("1") if is_treasury_event else self._document_exchange_rate(context)
            lines.append(
                self._build_line(
                    context,
                    rounding_account,
                    abs(diff),
                    side="credit" if diff > 0 else "debit",
                    description=f"Rounding Difference - {context.document_type}",
                    exchange_rate=rounding_rate,
                    transaction_amount=self._company_to_transaction(abs(diff), rounding_rate),
                    amount_is_company_currency=is_treasury_event,
                    is_rounding_difference=True,
                    company_amount_override=abs(diff),
                )
            )
            return JournalEntryProforma(lines=lines, memo=f"Pro-forma for {context.document_type}")
        return JournalEntryProforma(lines=lines, memo=f"Pro-forma for {context.document_type}")

    @staticmethod
    def _rounding_difference_bound(
        context: CalculationContext,
        lines: list[JournalEntryLineProforma],
    ) -> Decimal | None:
        """Return the maximum imbalance explainable by per-line final quantization."""
        try:
            quantum = money_quantum(currency_decimals(context.company_currency))
        except CurrencyPrecisionError:
            return None
        line_count = sum(1 for line in lines if line.debit or line.credit)
        return quantum * Decimal(max(line_count, 1)) / Decimal("2")

    @classmethod
    def _rounding_residual_is_explainable(
        cls,
        context: CalculationContext,
        lines: list[JournalEntryLineProforma],
        difference: Decimal,
        bound: Decimal | None = None,
    ) -> bool:
        """Return whether the imbalance fits final per-line quantization error."""
        bound = cls._rounding_difference_bound(context, lines) if bound is None else bound
        return bound is not None and abs(difference) <= bound

    @staticmethod
    def _company_to_transaction(amount: Decimal, exchange_rate: Decimal) -> Decimal:
        """Convierte un importe de compañía a la moneda transaccional."""
        return amount / exchange_rate if exchange_rate else amount

    def _map_explicit_account_lines(
        self,
        context: CalculationContext,
        *,
        included_tax_total: Decimal = Decimal("0"),
    ) -> list[JournalEntryLineProforma]:
        """Map pre-resolved account lines provided by the transactional builders."""
        raw_lines = context.references.custom_references.get("account_lines", [])
        raw_lines = self._net_included_taxes(context, raw_lines, included_tax_total)
        mapped: list[JournalEntryLineProforma] = []
        for raw_line in raw_lines:
            amount = Decimal(str(raw_line.get("amount", "0")))
            if amount <= 0:
                continue
            mapped.append(
                self._build_line(
                    context,
                    str(raw_line.get("account_id", "")),
                    amount,
                    side=str(raw_line.get("side", "debit")),
                    description=str(raw_line.get("description", context.document_type)),
                    exchange_rate=self._document_exchange_rate(context),
                    party_id=raw_line.get("party_id"),
                )
            )
        return mapped

    @staticmethod
    def _mapped_included_tax_total(fiscal: Optional[FiscalResult]) -> Decimal:
        """Sum the included taxes that are actually posted as separate lines."""
        if fiscal is None:
            return Decimal("0")
        return sum(
            (line.amount for line in fiscal.tax_lines if line.included_in_price and line.affects_document_total),
            Decimal("0"),
        )

    def _net_included_taxes(
        self,
        context: CalculationContext,
        raw_lines: list[dict[str, object]],
        included_tax_total: Decimal,
    ) -> list[dict[str, object]]:
        """Reduce non-tax account lines by taxes already embedded in the price."""
        if included_tax_total <= 0 or not raw_lines:
            return raw_lines
        amounts = [Decimal(str(line.get("amount", "0"))) for line in raw_lines]
        eligible = [index for index, amount in enumerate(amounts) if amount > 0]
        gross_total = sum((amounts[index] for index in eligible), Decimal("0"))
        if gross_total <= 0:
            return raw_lines
        target_total = gross_total - included_tax_total
        if target_total < 0:
            raise ValueError(_("Los impuestos incluidos en el precio superan el importe de las líneas del documento."))
        try:
            quantum = money_quantum(currency_decimals(context.company_currency))
        except CurrencyPrecisionError as exc:
            raise ValueError(_("La moneda del libro requiere precisión decimal configurada.")) from exc
        adjusted = list(raw_lines)
        remaining = target_total
        for position, index in enumerate(eligible):
            if position == len(eligible) - 1:
                net_amount = remaining
            else:
                share = amounts[index] * target_total / gross_total
                net_amount = min(share.quantize(quantum), remaining)
            remaining -= net_amount
            adjusted[index] = {**raw_lines[index], "amount": str(net_amount)}
        return adjusted

    def _requires_party_balance(self, context: CalculationContext) -> bool:
        """Return whether the document event should be balanced against AR/AP."""
        return context.event_type in {
            "purchase_invoice_confirmed",
            "sales_invoice_confirmed",
            "purchase_credit_note_confirmed",
            "sales_credit_note_confirmed",
        }

    def _balance_against_party(
        self,
        context: CalculationContext,
        lines: list[JournalEntryLineProforma],
    ) -> list[JournalEntryLineProforma]:
        """Balance invoice-like events against the party control account."""
        total_debit_amount = sum((line.debit for line in lines), Decimal("0"))
        total_credit_amount = sum((line.credit for line in lines), Decimal("0"))
        if total_debit_amount == total_credit_amount:
            return []
        side = "credit" if total_debit_amount > total_credit_amount else "debit"
        amount = abs(total_debit_amount - total_credit_amount)
        return [
            self._build_party_line(
                context,
                amount=(
                    amount / self._document_exchange_rate(context)
                    if context.currency != context.company_currency and self._document_exchange_rate(context) != 0
                    else amount
                ),
                side=side,
                description=f"Party Balance - {context.document_type}",
                exchange_rate=self._document_exchange_rate(context),
            )
        ]

    def _resolve_goods_account(self, context: CalculationContext) -> Optional[str]:
        """Resolve the goods account with sensible fallbacks."""
        if context.references.goods_account:
            return context.references.goods_account
        if context.transaction_direction == "sales":
            return context.references.get("default_income_account_id")
        return None

    def _resolve_cash_account(self, context: CalculationContext) -> Optional[str]:
        """Resolve the cash/bank account."""
        return (
            context.references.cash_account
            or context.references.get("default_bank_account_id")
            or context.references.get("default_cash_account_id")
        )

    def _resolve_tax_account(
        self,
        context: CalculationContext,
        explicit_account_id: Optional[str],
        *,
        concept: str | None = None,
    ) -> Optional[str]:
        """Resolve a tax/withholding account using explicit or default mappings."""
        if explicit_account_id:
            return explicit_account_id
        if concept:
            mapped = context.references.get(f"default_{concept}_account")
            if mapped:
                return mapped
        default_key = (
            "default_purchase_tax_account_id"
            if context.transaction_direction == "purchase"
            else "default_sales_tax_account_id"
        )
        return context.references.get(default_key)

    def _document_exchange_rate(self, context: CalculationContext) -> Decimal:
        """Resolve the accounting exchange rate for document mapping."""
        if context.currency == context.company_currency:
            return Decimal("1")
        return context.exchange_rate or Decimal("1")

    def _settlement_exchange_rate(self, context: CalculationContext) -> Decimal:
        """Resolve the settlement exchange rate for cash events."""
        if context.currency == context.company_currency:
            return Decimal("1")
        return context.references.get("settlement_exchange_rate", context.exchange_rate) or Decimal("1")
