# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2431: pagos y cobros resuelven impuestos por el mismo contrato canónico."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from cacao_accounting.accounting_engine.document_builders import build_calculation_context
from cacao_accounting.approval_engine import approved_execution
from cacao_accounting.contabilidad.arap_ledger_service import post_payment_ar_ap
from cacao_accounting.contabilidad.posting_service import post_payment_entry
from cacao_accounting.database import (
    ARAPLedgerEntry,
    Accounts,
    Bank,
    BankAccount,
    CompanyDefaultAccount,
    CompanyParty,
    DocumentRelation,
    Entity,
    Party,
    PaymentEntry,
    PaymentReference,
    DocumentTaxSummary,
    PurchaseInvoice,
    Tax,
    TaxRule,
    TaxTemplate,
    TaxTemplateItem,
    User,
    database,
)
from cacao_accounting.fiscal_persistence_service import load_document_fiscal_lines, persist_document_fiscal_snapshot
from cacao_accounting.fiscal_preview_service import fiscal_preview
from cacao_accounting.fiscal_resolution_service import configured_party_withholding_rule
from cacao_accounting.internal_control_service import audit_actor

FECHA = date(2026, 5, 15)


def _account(code: str, name: str, account_type: str, classification: str) -> Accounts:
    """Crea o reutiliza una cuenta del escenario."""
    account = database.session.execute(select(Accounts).filter_by(entity="cacao", code=code)).scalar_one_or_none()
    if account is None:
        account = Accounts(
            entity="cacao",
            code=code,
            name=name,
            account_type=account_type,
            classification=classification,
            group=False,
            active=True,
            enabled=True,
        )
        database.session.add(account)
        database.session.flush()
    return account


def _rule(
    *,
    suffix: str,
    applies_to: str,
    event: str,
    tax_type: str = "tax",
    rate: str = "10",
    company: str = "cacao",
    country: str | None = None,
    currency: str | None = "NIO",
    active: bool = True,
    valid_to: date | None = None,
    account_id: str | None = None,
    affects_settlement: bool = False,
) -> TaxRule:
    """Crea una regla fiscal persistida para el escenario."""
    rule = TaxRule(
        company=company,
        name=f"Regla {suffix}",
        concept=f"concepto_{suffix}",
        applies_to=applies_to,
        recognition_event=event,
        tax_type=tax_type,
        calculation_method="percentage",
        rate=Decimal(rate),
        country=country,
        currency=currency,
        valid_to=valid_to,
        is_active=active,
        affects_settlement=affects_settlement,
        account_id=account_id,
    )
    database.session.add(rule)
    database.session.flush()
    return rule


def _template_with_tax(suffix: str, *, template_type: str = "buying", rate: str = "50") -> TaxTemplate:
    """Plantilla de factura que no debe heredarse a un documento de liquidación."""
    tax = Tax(
        id=f"TPL-TAX-{suffix}",
        name=f"Impuesto plantilla {suffix}",
        rate=Decimal(rate),
        tax_type="percentage",
        applies_to="both",
        is_active=True,
    )
    template = TaxTemplate(
        name=f"Plantilla {suffix}",
        company="cacao",
        template_type=template_type,
        currency="NIO",
        is_active=True,
    )
    database.session.add_all([tax, template])
    database.session.flush()
    database.session.add(
        TaxTemplateItem(
            tax_template_id=template.id,
            tax_id=tax.id,
            sequence=10,
            calculation_base="net_document",
            behavior="additive",
            is_inclusive=False,
        )
    )
    database.session.flush()
    return template


def _payment(
    *,
    payment_type: str,
    party_type: str,
    party_id: str,
    amount: str = "100",
    bank_account_id: str | None = None,
) -> PaymentEntry:
    """Crea un pago/cobro en borrador con la dirección solicitada."""
    payment = PaymentEntry(
        company="cacao",
        payment_type=payment_type,
        party_type=party_type,
        party_id=party_id,
        bank_account_id=bank_account_id,
        posting_date=FECHA,
        paid_amount=Decimal(amount),
        received_amount=Decimal(amount),
        base_paid_amount=Decimal(amount),
        base_received_amount=Decimal(amount),
        currency="NIO",
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        docstatus=0,
        document_no=f"PAY-{uuid4().hex[:8]}",
    )
    database.session.add(payment)
    database.session.flush()
    return payment


def _preview_payload(
    *,
    payment_type: str,
    party_type: str,
    party_id: str,
    amount: str = "100",
    currency: str | None = "NIO",
) -> dict:
    """Payload mínimo del preview de liquidación."""
    payload = {
        "document_type": "payment_entry",
        "payment_type": payment_type,
        "party_type": party_type,
        "party_id": party_id,
        "company": "cacao",
        "posting_date": FECHA.isoformat(),
        "lines": [{"qty": "1", "rate": amount, "amount": amount}],
    }
    if currency:
        payload["currency"] = currency
    return payload


def test_preview_pago_no_hereda_plantilla_de_factura_del_proveedor(entorno_contable_aislado):
    """La plantilla del tercero no introduce impuestos en el pago."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:6]
    with app.app_context():
        supplier = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
        link = database.session.execute(select(CompanyParty).filter_by(company="cacao", party_id=supplier.id)).scalar_one()
        link.tax_template_id = _template_with_tax(suffix).id
        generic = _rule(suffix=f"gen-{suffix}", applies_to="purchase", event="payment_confirmed", rate="5")
        withholding = _rule(
            suffix=f"wht-{suffix}",
            applies_to="purchase",
            event="payment_confirmed",
            tax_type="withholding",
            rate="10",
        )
        link.default_tax_rule_id = withholding.id
        database.session.commit()

        preview = fiscal_preview(_preview_payload(payment_type="pay", party_type="supplier", party_id=supplier.id))
        preview_ids = {line["source_rule_id"] for line in preview["tax_lines"]}
        assert preview_ids == {generic.id, withholding.id}
        assert Decimal(preview["summary"]["withholding_total"]) == Decimal("10")
        assert Decimal(preview["summary"]["grand_total"]) == Decimal("95.00")

        payment = _payment(payment_type="pay", party_type="supplier", party_id=supplier.id)
        context = build_calculation_context(payment, include_snapshot=False)
        assert context is not None
        assert {rule.rule_id for rule in context.tax_rules} == preview_ids


def test_preview_cobro_no_hereda_plantilla_de_factura_del_cliente(entorno_contable_aislado):
    """El cobro conserva reglas propias del evento y no la plantilla de venta."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:6]
    with app.app_context():
        customer = database.session.execute(select(Party).filter_by(code="CLI001")).scalar_one()
        link = database.session.execute(select(CompanyParty).filter_by(company="cacao", party_id=customer.id)).scalar_one()
        link.tax_template_id = _template_with_tax(suffix, template_type="selling").id
        collection_rule = _rule(
            suffix=f"col-{suffix}",
            applies_to="sales",
            event="collection_confirmed",
            rate="4",
        )
        database.session.commit()

        preview = fiscal_preview(_preview_payload(payment_type="receive", party_type="customer", party_id=customer.id))
        assert {line["source_rule_id"] for line in preview["tax_lines"]} == {collection_rule.id}
        assert Decimal(preview["summary"]["document_tax_total"]) == Decimal("4.00")
        assert Decimal(preview["summary"]["grand_total"]) == Decimal("104.00")

        payment = _payment(payment_type="receive", party_type="customer", party_id=customer.id)
        context = build_calculation_context(payment, include_snapshot=False)
        assert context is not None
        assert {rule.rule_id for rule in context.tax_rules} == {collection_rule.id}


def test_preview_usa_moneda_de_compania_cuando_omite_moneda(entorno_contable_aislado):
    """Sin moneda explícita se usa la de la compañía, no NIO hardcodeado."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:6]
    with app.app_context():
        entity = database.session.execute(select(Entity).filter_by(code="cacao")).scalar_one()
        entity.currency = "USD"
        supplier_id = database.session.execute(select(Party.id).filter_by(code="PRV001")).scalar_one()
        rule = _rule(
            suffix=f"usd-{suffix}",
            applies_to="purchase",
            event="payment_confirmed",
            rate="7",
            currency="USD",
        )
        rule_id = rule.id
        database.session.commit()
        try:
            preview = fiscal_preview(
                _preview_payload(
                    payment_type="pay",
                    party_type="supplier",
                    party_id=supplier_id,
                    currency=None,
                )
            )
        finally:
            entity.currency = "NIO"
            database.session.commit()
    assert preview["errors"] == []
    assert {line["source_rule_id"] for line in preview["tax_lines"]} == {rule_id}
    assert Decimal(preview["tax_lines"][0]["amount"]) == Decimal("7.00")
    assert Decimal(preview["summary"]["grand_total"]) == Decimal("107.00")


@pytest.mark.parametrize(
    "overrides",
    [
        {"active": False},
        {"company": "otra"},
        {"event": "collection_confirmed"},
        {"tax_type": "tax"},
        {"currency": "USD"},
        {"country": "HN"},
        {"valid_to": date(2026, 4, 30)},
    ],
)
def test_override_de_retencion_invalido_se_ignora(entorno_contable_aislado, overrides):
    """Solo una retención válida para el pago reemplaza las genéricas."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:6]
    with app.app_context():
        supplier = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
        generic = _rule(
            suffix=f"generic-{suffix}",
            applies_to="purchase",
            event="payment_confirmed",
            tax_type="withholding",
            rate="3",
        )
        if overrides.get("company") == "otra":
            database.session.add(
                Entity(
                    code="otra",
                    name="Otra",
                    company_name="Otra SA",
                    tax_id=f"J-{suffix}",
                    currency="NIO",
                    enabled=True,
                    status="activo",
                )
            )
            database.session.flush()
        values = {
            "suffix": suffix,
            "applies_to": "purchase",
            "event": "payment_confirmed",
            "tax_type": "withholding",
            "rate": "10",
        }
        values.update(overrides)
        rule = _rule(**values)
        link = database.session.execute(select(CompanyParty).filter_by(company="cacao", party_id=supplier.id)).scalar_one()
        link.default_tax_rule_id = rule.id
        database.session.commit()

        resolved = configured_party_withholding_rule(
            company="cacao",
            party_type="supplier",
            party_id=supplier.id,
            direction="purchase",
            event_type="payment_confirmed",
            currency="NIO",
            at_date=FECHA,
            country="NI",
        )
        assert resolved is None

        payment = _payment(payment_type="pay", party_type="supplier", party_id=supplier.id)
        context = build_calculation_context(payment, include_snapshot=False)
        assert context is not None
        assert {rule.rule_id for rule in context.tax_rules if rule.tax_type == "withholding"} == {generic.id}


def _advance_accounts() -> None:
    """Asegura las cuentas de anticipo usadas al postear pagos."""
    for code, name, account_type in (
        ("1201", "Anticipos de clientes", "customer_advance"),
        ("2201", "Anticipos a proveedores", "supplier_advance"),
    ):
        account = _account(code, name, account_type, "asset" if account_type == "customer_advance" else "liability")
        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        if account_type == "customer_advance":
            defaults.customer_advance_account_id = account.id
        else:
            defaults.supplier_advance_account_id = account.id


def _bank_account() -> str:
    """Crea una cuenta bancaria con cuenta GL del escenario."""
    bank = Bank(name=f"Banco {uuid4().hex[:6]}", is_active=True)
    database.session.add(bank)
    database.session.flush()
    gl_account = _account("1102", "Bancos", "bank", "asset")
    account = BankAccount(
        bank_id=bank.id,
        company="cacao",
        account_name="Cuenta de pago",
        account_no=f"PAY-{uuid4().hex[:6]}",
        currency="NIO",
        gl_account_id=gl_account.id,
    )
    database.session.add(account)
    database.session.flush()
    return str(account.id)


def _invoice(party_id: str, total: Decimal) -> PurchaseInvoice:
    """Factura de compra con apertura canónica AP."""
    invoice = PurchaseInvoice(
        company="cacao",
        supplier_id=party_id,
        document_no=f"PI-{uuid4().hex[:8]}",
        document_type="purchase_invoice",
        posting_date=FECHA,
        docstatus=1,
        status="open",
        total=total,
        grand_total=total,
        base_total=total,
        base_grand_total=total,
        outstanding_amount=total,
        base_outstanding_amount=total,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
    )
    database.session.add(invoice)
    database.session.flush()
    database.session.add(
        ARAPLedgerEntry(
            company="cacao",
            ledger_type="AP",
            party_type="supplier",
            party_id=party_id,
            document_type=invoice.document_type,
            document_id=str(invoice.id),
            document_no=invoice.document_no,
            posting_date=FECHA,
            event_type="opening",
            currency="NIO",
            document_amount=total,
        )
    )
    database.session.flush()
    return invoice


def _payment_reference(payment: PaymentEntry, invoice: PurchaseInvoice, amount: Decimal) -> None:
    """Vincula el pago con la factura mediante relación y referencia canónicas."""
    reference = PaymentReference(
        payment_id=payment.id,
        reference_type="purchase_invoice",
        reference_id=str(invoice.id),
        reference_document_no=invoice.document_no,
        reference_date=FECHA,
        allocated_amount=amount,
        payment_amount=amount,
        total_amount=invoice.grand_total,
        outstanding_amount=invoice.grand_total,
        outstanding_amount_after=Decimal("0"),
        party_type="supplier",
        party_id=invoice.supplier_id,
        company="cacao",
        currency="NIO",
        payment_currency="NIO",
    )
    database.session.add(reference)
    database.session.flush()
    database.session.add(
        DocumentRelation(
            source_type="purchase_invoice",
            source_id=str(invoice.id),
            target_type="payment_entry",
            target_id=str(payment.id),
            target_item_id=str(reference.id),
            company="cacao",
            qty=Decimal("1"),
            amount=amount,
            relation_type="payment_allocation",
            status="active",
        )
    )
    database.session.flush()


def test_pago_preview_snapshot_y_gl_concuerdan_con_retencion(entorno_contable_aislado):
    """Preview, snapshot y posting comparten reglas, importes y GL."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:6]
    with app.app_context():
        _advance_accounts()
        withholding_account = _account("2202", "Retenciones por pagar", "liability", "liability")
        supplier_id = str(database.session.execute(select(Party.id).filter_by(code="PRV001")).scalar_one())
        rule = _rule(
            suffix=f"wht-e2e-{suffix}",
            applies_to="purchase",
            event="payment_confirmed",
            tax_type="withholding",
            rate="10",
            account_id=withholding_account.id,
            affects_settlement=True,
        )
        link = database.session.execute(select(CompanyParty).filter_by(company="cacao", party_id=supplier_id)).scalar_one()
        link.default_tax_rule_id = rule.id
        database.session.commit()

        invoice = _invoice(supplier_id, Decimal("100"))
        payment = _payment(
            payment_type="pay",
            party_type="supplier",
            party_id=supplier_id,
            amount="90",
            bank_account_id=_bank_account(),
        )
        _payment_reference(payment, invoice, Decimal("100"))

        preview = fiscal_preview(_preview_payload(payment_type="pay", party_type="supplier", party_id=supplier_id))
        assert preview["errors"] == []
        assert Decimal(preview["summary"]["grand_total"]) == Decimal("90.00")
        persist_document_fiscal_snapshot(
            company="cacao",
            document_type="payment_entry",
            document_id=payment.id,
            currency="NIO",
            tax_lines=preview["tax_lines"],
            tax_summary=preview["summary"],
            server_subtotal=Decimal("100"),
            document=payment,
        )
        database.session.commit()
        rows = load_document_fiscal_lines("payment_entry", payment.id)
        assert [(row.rule_id, row.amount) for row in rows] == [(rule.id, Decimal("10.0000"))]
        assert rows[0].affects_settlement is True
        summary_row = database.session.execute(
            database.select(DocumentTaxSummary).filter_by(document_type="payment_entry", document_id=payment.id)
        ).scalar_one()
        assert summary_row.grand_total == Decimal("90.0000")

        # El snapshot confirmado manda: cambiar la configuración no reescribe el pago.
        rule.rate = Decimal("50")
        link.default_tax_rule_id = None
        database.session.commit()

        payment.docstatus = 1
        actor_id = str(database.session.execute(select(User.id).filter_by(user="admin")).scalar_one())
        with audit_actor(actor_id, "Admin"), approved_execution(payment, actor_id):
            entries = post_payment_entry(payment)
            post_payment_ar_ap(payment, entries)
        database.session.commit()

        by_ledger_account: dict[tuple[str, str], Decimal] = {}
        by_ledger: dict[str, Decimal] = {}
        for entry in entries:
            amount = Decimal(str(entry.debit or 0)) - Decimal(str(entry.credit or 0))
            key = (str(entry.ledger_id), str(entry.account_id))
            by_ledger_account[key] = by_ledger_account.get(key, Decimal("0")) + amount
            by_ledger[str(entry.ledger_id)] = by_ledger.get(str(entry.ledger_id), Decimal("0")) + amount
        bank_gl = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1102")).scalar_one()
        payable = database.session.execute(select(Accounts).filter_by(entity="cacao", code="2101")).scalar_one()
        assert all(value == Decimal("0") for value in by_ledger.values())
        assert {value for (ledger, account), value in by_ledger_account.items() if account == withholding_account.id} == {
            Decimal("-10")
        }
        assert {value for (ledger, account), value in by_ledger_account.items() if account == bank_gl.id} == {Decimal("-90")}
        assert {value for (ledger, account), value in by_ledger_account.items() if account == payable.id} == {Decimal("100")}
        assert ARAPLedgerEntry.document_balance("purchase_invoice", str(invoice.id)) == Decimal("0")
