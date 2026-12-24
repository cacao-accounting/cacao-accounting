# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2811 (TAX-013): las líneas fiscales manuales se conservan y se suman por línea.

Una factura puede contener varias líneas manuales con el mismo concepto fiscal.
Cada una conserva su base y su importe cuantizado a la precisión de la moneda;
el total fiscal es la suma de los importes individuales y debe concordar entre
preview, snapshot, factura, GL y CxC/CxP.
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy import select

from cacao_accounting.accounting_engine.common.context import CalculationContext, ItemContext, TaxRuleContext
from cacao_accounting.accounting_engine.fiscal.engine import FiscalEngine
from cacao_accounting.database import (
    ARAPLedgerEntry,
    Accounts,
    Bank,
    BankAccount,
    Book,
    CompanyParty,
    DocumentTaxSummary,
    GLEntry,
    Item,
    Party,
    PaymentEntry,
    PurchaseInvoice,
    PurchaseMatchingConfig,
    SalesInvoice,
    Tax,
    TaxTemplate,
    TaxTemplateItem,
    User,
    database,
)
from cacao_accounting.document_identifiers import ensure_default_naming_series_for_company
from cacao_accounting.fiscal_persistence_service import (
    build_tax_rule_contexts_from_snapshot,
    calculate_document_total_with_taxes,
    load_document_fiscal_lines,
    persist_document_fiscal_snapshot,
)
from cacao_accounting.fiscal_preview_service import fiscal_preview


def _manual_iva_line(index: int, *, base: str = "0.05", rate: str = "15", account_id: str = "") -> dict:
    """Construye una línea fiscal manual como la serializa el formulario."""
    return {
        "source_rule_id": f"MANUAL-IVA-{index}",
        "manual": True,
        "concept": "IVA QA 15",
        "type": "tax",
        "calculation_method": "percentage",
        "base_mode": "goods",
        "base_amount": base,
        "rate": rate,
        "amount": "0",
        "accounting_treatment": "separate_tax_account",
        "allocation_method": "by_value",
        "affects_inventory": False,
        "affects_document_total": True,
        "included_in_price": False,
        "account_id": account_id,
        "notes": "",
    }


def _sales_preview_payload(
    lines: list[dict],
    tax_lines: list[dict],
    *,
    template_id: str | None = None,
) -> dict:
    """Payload de preview de factura de venta con líneas y ajustes indicados."""
    payload = {
        "document_type": "sales_invoice",
        "company": "cacao",
        "posting_date": "2026-05-15",
        "currency": "NIO",
        "party_type": "customer",
        "lines": lines,
        "tax_lines": tax_lines,
    }
    if template_id:
        payload["tax_template_id"] = template_id
    return payload


def _document():
    """Documento transitorio para calcular total y snapshot sin persistir cabecera."""
    return SalesInvoice(
        company="cacao",
        document_type="sales_invoice",
        posting_date=date(2026, 5, 15),
        transaction_currency="NIO",
        base_currency="NIO",
        tax_template_id=None,
    )


def _transient_items(amounts: list[str]) -> list[SimpleNamespace]:
    """Líneas mínimas que consume el constructor de contexto fiscal."""
    return [
        SimpleNamespace(
            id=f"LINE-{index:03}",
            item_code=f"ITEM-{index:03}",
            item_name=f"Producto {index}",
            qty=Decimal("1"),
            rate=Decimal(amount),
            amount=Decimal(amount),
            uom="UND",
        )
        for index, amount in enumerate(amounts, start=1)
    ]


def _authenticated_client(app):
    """Cliente HTTP autenticado como administrador del escenario aislado."""
    with app.app_context():
        admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        user_id, auth_version = str(admin.id), int(admin.auth_version)
    client = app.test_client()
    with client.session_transaction() as session:
        session.update({"_user_id": user_id, "_auth_version": auth_version, "_fresh": True})
    return client


def _create_three_line_sales_invoice(client, marker: str, account_id: str) -> str:
    """Crea por HTTP una factura de tres líneas de 0.05 con tres impuestos manuales."""
    with client.application.app_context():
        customer = database.session.execute(select(Party).filter_by(code="CLI001")).scalar_one()
        customer_id = str(customer.id)
        suffix = uuid4().hex[:6].upper()
        items = [
            Item(
                code=f"SRV-{suffix}-{index}",
                name=f"Servicio {index}",
                item_type="service",
                is_stock_item=False,
                is_sale_item=True,
                is_purchase_item=False,
                default_uom="UND",
            )
            for index in range(1, 4)
        ]
        database.session.add_all(items)
        ensure_default_naming_series_for_company("cacao", ["sales_invoice"])
        series_id = database.session.execute(
            select(database.Model.metadata.tables["naming_series"].c.id).where(
                database.Model.metadata.tables["naming_series"].c.company == "cacao",
                database.Model.metadata.tables["naming_series"].c.entity_type == "sales_invoice",
            )
        ).scalar_one()
        database.session.commit()
        item_data = [(item.code, item.name) for item in items]
        series_value = str(series_id)

    tax_lines = [_manual_iva_line(index, account_id=account_id) for index in range(1, 4)]
    payload = {
        "company": "cacao",
        "customer_id": customer_id,
        "posting_date": "2026-05-15",
        "naming_series": series_value,
        "transaction_currency": "NIO",
        "remarks": marker,
        "document_type": "sales_invoice",
        "tax_lines_payload": json.dumps(tax_lines),
        "tax_summary_payload": json.dumps(
            {
                "subtotal": "0.15",
                "document_tax_total": "0.03",
                "separate_tax_total": "0.03",
                "grand_total": "0.18",
            }
        ),
    }
    for index, (item_code, item_name) in enumerate(item_data):
        payload.update(
            {
                f"item_code_{index}": item_code,
                f"item_name_{index}": item_name,
                f"qty_{index}": "1",
                f"rate_{index}": "0.05",
                f"uom_{index}": "UND",
            }
        )
    response = client.post("/sales/sales-invoice/new", data=payload)
    assert response.status_code == 302, response.get_data(as_text=True)
    with client.application.app_context():
        invoice = database.session.execute(select(SalesInvoice).filter_by(remarks=marker)).scalar_one()
        return str(invoice.id)


def _active_book_ids(app) -> list[str]:
    """Libros activos de la compañía aislada."""
    with app.app_context():
        return [
            str(value) for value in database.session.execute(select(Book.id).where(Book.status == "activo")).scalars().all()
        ]


def _assert_invoice_gl_and_ar(app, invoice_id: str, *, expected_total: Decimal) -> None:
    """Verifica que GL y CxC concuerdan con el total cuantizado por línea."""
    with app.app_context():
        invoice = database.session.get(SalesInvoice, invoice_id)
        assert invoice is not None
        assert invoice.total == Decimal("0.15")
        assert invoice.grand_total == expected_total
        entries = (
            database.session.execute(select(GLEntry).filter_by(voucher_type="sales_invoice", voucher_id=invoice_id))
            .scalars()
            .all()
        )
        present_books = {str(entry.ledger_id) for entry in entries}
        assert present_books == set(_active_book_ids(app))
        for book_id in _active_book_ids(app):
            rows = [entry for entry in entries if str(entry.ledger_id) == book_id]
            assert sum((entry.debit or Decimal("0") for entry in rows), Decimal("0")) == sum(
                (entry.credit or Decimal("0") for entry in rows), Decimal("0")
            )
            receivable = [entry for entry in rows if entry.account_code == "1105"]
            assert sum((entry.debit or Decimal("0") for entry in receivable), Decimal("0")) == expected_total
            tax_rows = [entry for entry in rows if entry.account_code == "2105"]
            assert sum((entry.credit or Decimal("0") for entry in tax_rows), Decimal("0")) == Decimal("0.03")
            income_rows = [entry for entry in rows if entry.account_code == "4101"]
            assert sum((entry.credit or Decimal("0") for entry in income_rows), Decimal("0")) == Decimal("0.15")
            assert not any(entry.reference_type == "rounding_adjustment" for entry in rows)
        assert ARAPLedgerEntry.document_balance("sales_invoice", invoice_id) == expected_total


def test_motor_conserva_lineas_manuales_y_rechaza_ids_duplicados():
    """Las líneas manuales no se mezclan con reglas configuradas y validan su ID."""
    items = [
        ItemContext(
            line_id="L1",
            item_id="ART01",
            description="Artículo",
            quantity=Decimal("1"),
            unit_price=Decimal("0.15"),
            gross_amount=Decimal("0.15"),
            net_amount=Decimal("0.15"),
        )
    ]
    common = {
        "company_id": "cacao",
        "document_type": "sales_invoice",
        "event_type": "sales_invoice_confirmed",
        "transaction_direction": "sales",
        "transaction_date": date(2026, 5, 15),
        "posting_date": date(2026, 5, 15),
        "party_type": "customer",
        "party_id": "CLI001",
        "currency": "NIO",
        "company_currency": "NIO",
        "items": items,
        "rounding_policy": {"precision": 2},
    }
    configured = TaxRuleContext(
        rule_id="IVA-CONFIG",
        name="IVA configurado",
        concept="IVA QA 15",
        tax_type="tax",
        calculation_method="percentage",
        rate=Decimal("15"),
        merge_strategy="override",
        order=1,
    )
    manual = [
        TaxRuleContext(
            rule_id=f"MANUAL-{index}",
            name="IVA manual",
            concept="IVA QA 15",
            tax_type="tax",
            calculation_method="percentage",
            rate=Decimal("15"),
            base_amount=Decimal("0.05"),
            base_mode="manual",
            order=index + 1,
            is_manual=True,
        )
        for index in range(1, 4)
    ]
    result = FiscalEngine().calculate(CalculationContext(tax_rules=[configured, *manual], **common))
    assert [line.source_rule_id for line in result.tax_lines] == [
        "IVA-CONFIG",
        "MANUAL-1",
        "MANUAL-2",
        "MANUAL-3",
    ]
    assert [line.amount for line in result.tax_lines] == [
        Decimal("0.02"),
        Decimal("0.01"),
        Decimal("0.01"),
        Decimal("0.01"),
    ]
    assert result.document_tax_total == Decimal("0.05")

    duplicated = [
        TaxRuleContext(
            rule_id="MANUAL-DUP",
            name="IVA manual",
            concept="IVA QA 15",
            tax_type="tax",
            calculation_method="percentage",
            rate=Decimal("15"),
            base_amount=Decimal("0.05"),
            base_mode="manual",
            is_manual=True,
        ),
        TaxRuleContext(
            rule_id="MANUAL-DUP",
            name="IVA manual",
            concept="IVA QA 15",
            tax_type="tax",
            calculation_method="percentage",
            rate=Decimal("15"),
            base_amount=Decimal("0.05"),
            base_mode="manual",
            is_manual=True,
        ),
    ]
    duplicate_result = FiscalEngine().calculate(CalculationContext(tax_rules=duplicated, **common))
    assert duplicate_result.tax_lines == []
    assert any("repetir el identificador" in error for error in duplicate_result.errors)


def test_preview_conserva_tres_lineas_manuales_y_total_es_la_suma(entorno_contable_aislado):
    """Tres líneas manuales del mismo concepto sobreviven y suman 0.03."""
    with entorno_contable_aislado.app.app_context():
        result = fiscal_preview(
            _sales_preview_payload(
                [
                    {"qty": "1", "rate": "0.05", "amount": "0.05"},
                    {"qty": "1", "rate": "0.05", "amount": "0.05"},
                    {"qty": "1", "rate": "0.05", "amount": "0.05"},
                ],
                [_manual_iva_line(index) for index in range(1, 4)],
            )
        )

    assert result["errors"] == []
    assert [line["source_rule_id"] for line in result["tax_lines"]] == [
        "MANUAL-IVA-1",
        "MANUAL-IVA-2",
        "MANUAL-IVA-3",
    ]
    amounts = [Decimal(line["amount"]) for line in result["tax_lines"]]
    assert amounts == [Decimal("0.01"), Decimal("0.01"), Decimal("0.01")]
    assert sum(amounts, Decimal("0")) == Decimal("0.03")
    assert Decimal(result["summary"]["subtotal"]) == Decimal("0.15")
    assert Decimal(result["summary"]["document_tax_total"]) == Decimal("0.03")
    assert Decimal(result["summary"]["separate_tax_total"]) == Decimal("0.03")
    assert Decimal(result["summary"]["grand_total"]) == Decimal("0.18")


def test_preview_importes_ordinarios_redondean_por_linea_half_up(entorno_contable_aislado):
    """Cada línea redondea 18.075 a 18.08 y el total suma 36.16, no 36.15."""
    base = "120.50"
    with entorno_contable_aislado.app.app_context():
        result = fiscal_preview(
            _sales_preview_payload(
                [
                    {"qty": "1", "rate": base, "amount": base},
                    {"qty": "1", "rate": base, "amount": base},
                ],
                [_manual_iva_line(index, base=base) for index in range(1, 3)],
            )
        )

    amounts = [Decimal(line["amount"]) for line in result["tax_lines"]]
    assert amounts == [Decimal("18.08"), Decimal("18.08")]
    assert Decimal(result["summary"]["document_tax_total"]) == Decimal("36.16")
    assert Decimal(result["summary"]["grand_total"]) == Decimal("277.16")


def test_total_persistible_y_snapshot_coinciden_con_preview(entorno_contable_aislado):
    """Preview, total de factura y snapshot guardan las mismas tres líneas."""
    app = entorno_contable_aislado.app
    lines = [_manual_iva_line(index) for index in range(1, 4)]
    items = _transient_items(["0.05", "0.05", "0.05"])
    with app.app_context():
        preview = fiscal_preview(
            _sales_preview_payload(
                [
                    {"qty": "1", "rate": "0.05", "amount": "0.05"},
                    {"qty": "1", "rate": "0.05", "amount": "0.05"},
                    {"qty": "1", "rate": "0.05", "amount": "0.05"},
                ],
                lines,
            )
        )
        total = calculate_document_total_with_taxes(_document(), Decimal("0.15"), items, None, lines)
        persist_document_fiscal_snapshot(
            company="cacao",
            document_type="sales_invoice",
            document_id="SV-2811-SNAPSHOT",
            currency="NIO",
            tax_lines=preview["tax_lines"],
            tax_summary=preview["summary"],
            server_subtotal=Decimal("0.15"),
            server_total=total,
            document=_document(),
        )
        database.session.commit()
        rows = load_document_fiscal_lines("sales_invoice", "SV-2811-SNAPSHOT")
        summary = database.session.execute(
            select(DocumentTaxSummary).filter_by(document_type="sales_invoice", document_id="SV-2811-SNAPSHOT")
        ).scalar_one()
        restored = build_tax_rule_contexts_from_snapshot(
            document_type="sales_invoice",
            document_id="SV-2811-SNAPSHOT",
            recognition_event="sales_invoice_confirmed",
        )

    assert total == Decimal("0.18")
    assert [row.amount for row in rows] == [
        Decimal("0.01"),
        Decimal("0.01"),
        Decimal("0.01"),
    ]
    assert sum((row.amount for row in rows), Decimal("0")) == Decimal("0.03")
    assert summary.document_tax_total == Decimal("0.03")
    assert summary.grand_total == Decimal("0.18")
    assert len(restored) == 3
    assert sum((rule.amount for rule in restored), Decimal("0")) == Decimal("0.03")


def test_preview_y_total_con_impuesto_incluido_son_coherentes(entorno_contable_aislado):
    """El impuesto incluido se cuantiza por línea sin alterar el total bruto."""
    app = entorno_contable_aislado.app
    with app.app_context():
        tax = Tax(
            id=f"INC-2811-{uuid4().hex[:6]}",
            name="IVA incluido 2811",
            rate=Decimal("15"),
            tax_type="percentage",
            applies_to="both",
            is_active=True,
        )
        template = TaxTemplate(
            name=f"Plantilla incluida 2811 {uuid4().hex[:6]}",
            company="cacao",
            template_type="selling",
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
                is_inclusive=True,
            )
        )
        database.session.commit()
        preview = fiscal_preview(
            _sales_preview_payload(
                [
                    {"qty": "1", "rate": "0.05", "amount": "0.05"},
                    {"qty": "1", "rate": "0.05", "amount": "0.05"},
                    {"qty": "1", "rate": "0.05", "amount": "0.05"},
                ],
                [],
                template_id=template.id,
            )
        )
        document = _document()
        document.tax_template_id = template.id
        total = calculate_document_total_with_taxes(
            document,
            Decimal("0.15"),
            _transient_items(["0.05", "0.05", "0.05"]),
        )

    assert preview["errors"] == []
    assert [Decimal(line["amount"]) for line in preview["tax_lines"]] == [Decimal("0.02")]
    assert Decimal(preview["summary"]["document_tax_total"]) == Decimal("0.02")
    assert Decimal(preview["summary"]["subtotal"]) == Decimal("0.13")
    assert Decimal(preview["summary"]["grand_total"]) == Decimal("0.15")
    assert total == Decimal("0.15")


def test_factura_venta_tres_lineas_manuales_concilia_gl_cxc_y_pago(entorno_contable_sqlite_persistente):
    """Flujo HTTP: factura 0.18, GL 0.03 de IVA, CxC y cobro completo."""
    env = entorno_contable_sqlite_persistente
    app = env.app
    marker = f"TAX2811-{uuid4().hex[:8]}"
    with app.app_context():
        account_id = str(
            database.session.execute(
                select(Accounts.id).where(Accounts.entity == "cacao", Accounts.code == "2105")
            ).scalar_one()
        )
    client = _authenticated_client(app)
    invoice_id = _create_three_line_sales_invoice(client, marker, account_id)

    with app.app_context():
        rows = load_document_fiscal_lines("sales_invoice", invoice_id)
        summary = database.session.execute(
            select(DocumentTaxSummary).filter_by(document_type="sales_invoice", document_id=invoice_id)
        ).scalar_one()
        assert [row.amount for row in rows] == [Decimal("0.01"), Decimal("0.01"), Decimal("0.01")]
        assert summary.document_tax_total == Decimal("0.03")
        assert summary.grand_total == Decimal("0.18")

    submitted = client.post(f"/sales/sales-invoice/{invoice_id}/submit", follow_redirects=True)
    assert submitted.status_code == 200
    _assert_invoice_gl_and_ar(app, invoice_id, expected_total=Decimal("0.18"))

    with app.app_context():
        customer = database.session.execute(select(Party).filter_by(code="CLI001")).scalar_one()
        customer_id = str(customer.id)
        bank_gl = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1102")).scalar_one()
        suffix = uuid4().hex[:6]
        bank = Bank(name=f"Banco 2811 {suffix}", is_active=True)
        database.session.add(bank)
        database.session.flush()
        bank_account = BankAccount(
            company="cacao",
            bank_id=bank.id,
            account_name=f"Cuenta 2811 {suffix}",
            account_no=f"2811-{suffix}",
            currency="NIO",
            gl_account_id=bank_gl.id,
            is_active=True,
        )
        database.session.add(bank_account)
        database.session.commit()
        bank_account_id = str(bank_account.id)

    collection = client.post(
        "/cash_management/payment/new",
        data={
            "payment_payload": json.dumps(
                {
                    "payment_type": "receive",
                    "company": "cacao",
                    "bank_account_id": bank_account_id,
                    "posting_date": "2026-05-16",
                    "paid_amount": "0.18",
                    "currency": "NIO",
                    "party_type": "customer",
                    "party_id": customer_id,
                    "lines": [
                        {
                            "reference_type": "sales_invoice",
                            "flow_source_type": "sales_invoice",
                            "reference_id": invoice_id,
                            "allocated_amount": "0.18",
                        }
                    ],
                    "remarks": f"COBRO-{marker}",
                }
            )
        },
    )
    assert collection.status_code == 302
    payment_id = collection.headers["Location"].rstrip("/").rsplit("/", 1)[-1]
    assert client.post(f"/cash_management/payment/{payment_id}/submit").status_code == 302
    with app.app_context():
        payment = database.session.get(PaymentEntry, payment_id)
        invoice = database.session.get(SalesInvoice, invoice_id)
        assert payment is not None and payment.docstatus == 1
        assert invoice is not None and invoice.outstanding_amount == Decimal("0")
        assert ARAPLedgerEntry.document_balance("sales_invoice", invoice_id) == Decimal("0")


def test_factura_compra_tres_lineas_manuales_concilia_cxp_y_gl(entorno_contable_sqlite_persistente):
    """Flujo HTTP de compra: AP y GL usan las tres líneas manuales cuantizadas."""
    env = entorno_contable_sqlite_persistente
    app = env.app
    marker = f"TAX2811-PUR-{uuid4().hex[:8]}"
    with app.app_context():
        tax_account_id = str(
            database.session.execute(
                select(Accounts.id).where(Accounts.entity == "cacao", Accounts.code == "2105")
            ).scalar_one()
        )
        supplier = Party(
            code=f"PRV-2811-{uuid4().hex[:6]}",
            name="Proveedor 2811",
            is_supplier=True,
        )
        database.session.add(supplier)
        database.session.flush()
        database.session.add(
            CompanyParty(
                company="cacao",
                party_id=supplier.id,
                is_active=True,
                allow_purchase_invoice_without_order=True,
                allow_purchase_invoice_without_receipt=True,
            )
        )
        matching = database.session.execute(select(PurchaseMatchingConfig).filter_by(company="cacao")).scalar_one_or_none()
        if matching is None:
            matching = PurchaseMatchingConfig(
                company="cacao",
                matching_type="2-way",
                require_purchase_order=False,
                bridge_account_required=False,
                auto_reconcile=False,
            )
            database.session.add(matching)
        else:
            matching.require_purchase_order = False
        ensure_default_naming_series_for_company("cacao", ["purchase_invoice"])
        series_id = str(
            database.session.execute(
                select(database.Model.metadata.tables["naming_series"].c.id).where(
                    database.Model.metadata.tables["naming_series"].c.company == "cacao",
                    database.Model.metadata.tables["naming_series"].c.entity_type == "purchase_invoice",
                )
            ).scalar_one()
        )
        database.session.commit()
        supplier_id = str(supplier.id)

    client = _authenticated_client(app)
    tax_lines = [_manual_iva_line(index, account_id=tax_account_id) for index in range(1, 4)]
    payload = {
        "company": "cacao",
        "supplier_id": supplier_id,
        "supplier_invoice_no": marker,
        "posting_date": "2026-05-15",
        "transaction_currency": "NIO",
        "document_type": "purchase_invoice",
        "naming_series": series_id,
        "remarks": marker,
        "tax_lines_payload": json.dumps(tax_lines),
        "tax_summary_payload": json.dumps(
            {
                "subtotal": "0.15",
                "document_tax_total": "0.03",
                "separate_tax_total": "0.03",
                "grand_total": "0.18",
            }
        ),
    }
    for index in range(3):
        payload.update(
            {
                f"item_code_{index}": "ART01",
                f"item_name_{index}": "Articulo Comercial",
                f"qty_{index}": "1",
                f"uom_{index}": "UND",
                f"rate_{index}": "0.05",
            }
        )
    created = client.post("/buying/purchase-invoice/new", data=payload)
    assert created.status_code == 302, created.get_data(as_text=True)
    with app.app_context():
        invoice = database.session.execute(select(PurchaseInvoice).filter_by(supplier_invoice_no=marker)).scalar_one()
        invoice_id = str(invoice.id)
        assert invoice.total == Decimal("0.15")
        assert invoice.grand_total == Decimal("0.18")
        assert invoice.outstanding_amount == Decimal("0.18")
        rows = load_document_fiscal_lines("purchase_invoice", invoice_id)
        assert [row.amount for row in rows] == [Decimal("0.01"), Decimal("0.01"), Decimal("0.01")]

    submitted = client.post(f"/buying/purchase-invoice/{invoice_id}/submit", follow_redirects=True)
    assert submitted.status_code == 200
    with app.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        assert invoice is not None and invoice.docstatus == 1
        entries = (
            database.session.execute(select(GLEntry).filter_by(voucher_type="purchase_invoice", voucher_id=invoice_id))
            .scalars()
            .all()
        )
        for book_id in _active_book_ids(app):
            rows = [entry for entry in entries if str(entry.ledger_id) == book_id]
            assert sum(((entry.debit or Decimal("0")) - (entry.credit or Decimal("0")) for entry in rows), Decimal("0")) == 0
            payable = [entry for entry in rows if entry.account_code == "2101"]
            assert sum((entry.credit or Decimal("0") for entry in payable), Decimal("0")) == Decimal("0.18")
            tax_rows = [entry for entry in rows if entry.account_code == "2105"]
            assert sum((entry.debit or Decimal("0") for entry in tax_rows), Decimal("0")) == Decimal("0.03")
            expense = [entry for entry in rows if entry.account_code == "5201"]
            assert sum((entry.debit or Decimal("0") for entry in expense), Decimal("0")) == Decimal("0.15")
        assert ARAPLedgerEntry.document_balance("purchase_invoice", invoice_id) == Decimal("0.18")


def test_factura_venta_tres_lineas_manuales_anulacion_revierte_gl_y_cxc(entorno_contable_sqlite_persistente):
    """La anulación conserva evidencia append-only y deja GL y CxC en cero."""
    env = entorno_contable_sqlite_persistente
    app = env.app
    marker = f"TAX2811-CANCEL-{uuid4().hex[:8]}"
    with app.app_context():
        account_id = str(
            database.session.execute(
                select(Accounts.id).where(Accounts.entity == "cacao", Accounts.code == "2105")
            ).scalar_one()
        )
    client = _authenticated_client(app)
    invoice_id = _create_three_line_sales_invoice(client, marker, account_id)
    assert client.post(f"/sales/sales-invoice/{invoice_id}/submit", follow_redirects=True).status_code == 200

    cancelled = client.post(
        f"/sales/sales-invoice/{invoice_id}/cancel",
        data={"reason": "Anulación de prueba #2811", "cancellation_date": "2026-05-15"},
        follow_redirects=True,
    )
    assert cancelled.status_code == 200
    with app.app_context():
        invoice = database.session.get(SalesInvoice, invoice_id)
        assert invoice is not None and invoice.docstatus == 2
        entries = (
            database.session.execute(select(GLEntry).filter_by(voucher_type="sales_invoice", voucher_id=invoice_id))
            .scalars()
            .all()
        )
        for book_id in _active_book_ids(app):
            rows = [entry for entry in entries if str(entry.ledger_id) == book_id]
            assert sum(((entry.debit or Decimal("0")) - (entry.credit or Decimal("0")) for entry in rows), Decimal("0")) == 0
        assert ARAPLedgerEntry.document_balance("sales_invoice", invoice_id) == Decimal("0")
