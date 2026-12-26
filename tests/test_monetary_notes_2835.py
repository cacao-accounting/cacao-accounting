# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2835: notas monetarias de crédito/débito aplicables a facturas."""

from __future__ import annotations

from decimal import Decimal
import json
from uuid import uuid4

import pytest

from sqlalchemy import func, select

from cacao_accounting.database import (
    Accounts,
    CompanyDefaultAccount,
    CompanyParty,
    DocumentRelation,
    DocumentTaxLine,
    DocumentTaxSummary,
    GLEntry,
    Item,
    PurchaseInvoice,
    PurchaseMatchingConfig,
    SalesInvoice,
    SalesInvoiceItem,
    PurchaseInvoiceItem,
    StockLedgerEntry,
    database,
)
from cacao_accounting.document_flow.payment import compute_outstanding_amount
from cacao_accounting.document_identifiers import ensure_default_naming_series_for_company


def test_tax_aggregation_preserves_distinct_original_treatments():
    """Same-named taxes from different invoices retain inclusion and rule snapshots."""
    from cacao_accounting.monetary_notes import _aggregate_tax_components

    common = {
        "concept": "IVA",
        "tax_type": "tax",
        "calculation_method": "percentage",
        "account_id": "original-tax-account",
        "rate": Decimal("15"),
        "accounting_treatment": "separate_tax_account",
        "base_amount": Decimal("100"),
        "amount": Decimal("15"),
    }
    components = [
        dict(common, included_in_price=False, rule_snapshot_json='{"rule": "original"}'),
        dict(common, included_in_price=True, rule_snapshot_json='{"rule": "original"}'),
        dict(common, included_in_price=False, rule_snapshot_json='{"rule": "other"}'),
    ]
    result = _aggregate_tax_components(components)
    assert len(result) == 3
    assert result == components


def _prepare(entorno, suffix: str) -> dict[str, str]:
    """Prepara cuentas de descuento, series y artículos de servicio."""
    from cacao_accounting.database import Party

    app = entorno.app
    with app.app_context():
        gastos = database.session.execute(select(Accounts).filter_by(entity="cacao", code="5201")).scalar_one()
        iva = database.session.execute(select(Accounts).filter_by(entity="cacao", code="2105")).scalar_one()
        customer = database.session.execute(select(Party).filter_by(code="CLI001")).scalar_one()
        supplier = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        defaults.sales_discount_account_id = gastos.id
        defaults.purchase_discount_account_id = gastos.id
        company_party = database.session.execute(
            select(CompanyParty).filter_by(company="cacao", party_id=supplier.id)
        ).scalar_one()
        company_party.allow_purchase_invoice_without_order = True
        company_party.allow_purchase_invoice_without_receipt = True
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
        matching.require_purchase_order = False
        matching.auto_reconcile = False
        for code, name in (("MON-SALE", "Servicio venta monetaria"), ("MON-PURCHASE", "Servicio compra monetaria")):
            if database.session.execute(select(Item).filter_by(code=code)).scalar_one_or_none() is None:
                database.session.add(
                    Item(
                        code=code,
                        name=name,
                        item_type="service",
                        is_stock_item=False,
                        is_sale_item=code == "MON-SALE",
                        is_purchase_item=code == "MON-PURCHASE",
                        default_uom="UND",
                    )
                )
        ensure_default_naming_series_for_company("cacao", ["sales_invoice", "purchase_invoice"])
        seed = {
            "customer_id": str(customer.id),
            "supplier_id": str(supplier.id),
            "sale_item": "MON-SALE",
            "purchase_item": "MON-PURCHASE",
            "discount_account_id": str(gastos.id),
            "tax_account_id": str(iva.id),
            "suffix": suffix,
        }
        database.session.commit()
        return seed


def _client(app, entorno):
    """Crea un cliente autenticado como administrador."""
    from cacao_accounting.database import User

    client = app.test_client()
    with app.app_context():
        user = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        user_id = str(user.id)
        auth_version = int(user.auth_version)
    with client.session_transaction() as session:
        session.update({"_user_id": user_id, "_auth_version": auth_version, "_fresh": True})
    return client


def _create_sales_invoice(client, seed: dict[str, str], amount: Decimal = Decimal("100")) -> str:
    """Crea y aprueba una factura de venta de servicio."""
    marker = f"SALE-INV-{uuid4().hex[:8]}"
    response = client.post(
        "/sales/sales-invoice/new",
        data={
            "company": "cacao",
            "currency": "NIO",
            "posting_date": "2026-05-15",
            "customer_id": seed["customer_id"],
            "remarks": marker,
            "item_code_0": seed["sale_item"],
            "item_name_0": "Servicio venta monetaria",
            "qty_0": "1",
            "rate_0": str(amount),
            "uom_0": "UND",
        },
    )
    assert response.status_code == 302
    with client.application.app_context():
        invoice = database.session.execute(select(SalesInvoice).filter_by(remarks=marker)).scalar_one()
        invoice_id = str(invoice.id)
    response = client.post(f"/sales/sales-invoice/{invoice_id}/submit", follow_redirects=True)
    assert response.status_code == 200
    with client.application.app_context():
        invoice = database.session.get(SalesInvoice, invoice_id)
        assert invoice is not None and invoice.docstatus == 1
    return invoice_id


def _create_purchase_invoice(client, seed: dict[str, str], amount: Decimal = Decimal("100")) -> str:
    """Crea y aprueba una factura de compra de servicio."""
    marker = f"PUR-INV-{uuid4().hex[:8]}"
    response = client.post(
        "/buying/purchase-invoice/new",
        data={
            "company": "cacao",
            "transaction_currency": "NIO",
            "posting_date": "2026-05-15",
            "supplier_id": seed["supplier_id"],
            "supplier_invoice_no": marker,
            "document_type": "purchase_invoice",
            "item_code_0": seed["purchase_item"],
            "item_name_0": "Servicio compra monetaria",
            "qty_0": "1",
            "rate_0": str(amount),
            "uom_0": "UND",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    with client.application.app_context():
        invoice = database.session.execute(select(PurchaseInvoice).filter_by(supplier_invoice_no=marker)).scalar_one()
        invoice_id = str(invoice.id)
    response = client.post(f"/buying/purchase-invoice/{invoice_id}/submit", follow_redirects=True)
    assert response.status_code == 200
    with client.application.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        assert invoice is not None and invoice.docstatus == 1
    return invoice_id


def test_nota_credito_venta_aplica_monto_sin_inventario_y_rebaja_tributo(entorno_contable_aislado):
    """Una nota de crédito de venta por monto rebaja CxC y el impuesto proporcional."""
    entorno = entorno_contable_aislado
    seed = _prepare(entorno, uuid4().hex[:6])
    client = _client(entorno.app, entorno)
    invoice_id = _create_sales_invoice(client, seed, Decimal("115"))
    with entorno.app.app_context():
        invoice = database.session.get(SalesInvoice, invoice_id)
        invoice.total = Decimal("100")
        invoice.tax_total = Decimal("15")
        database.session.add(
            DocumentTaxSummary(
                company="cacao",
                document_type="sales_invoice",
                document_id=invoice_id,
                currency="NIO",
                subtotal=Decimal("100"),
                document_tax_total=Decimal("15"),
                separate_tax_total=Decimal("15"),
                grand_total=Decimal("115"),
            )
        )
        database.session.flush()
        summary = database.session.execute(
            select(DocumentTaxSummary).filter_by(document_type="sales_invoice", document_id=invoice_id)
        ).scalar_one()
        database.session.add(
            DocumentTaxLine(
                document_tax_summary_id=summary.id,
                line_index=0,
                concept="IVA",
                tax_type="percentage",
                calculation_method="percentage",
                base_amount=Decimal("100"),
                rate=Decimal("15"),
                amount=Decimal("15"),
                accounting_treatment="separate_tax_account",
                account_id=seed["tax_account_id"],
                affects_document_total=True,
            )
        )
        database.session.commit()

    marker = f"NC-MON-{uuid4().hex[:8]}"
    response = client.post(
        "/sales/sales-invoice/monetary-credit-note/new",
        data={
            "company": "cacao",
            "customer_id": seed["customer_id"],
            "currency": "NIO",
            "posting_date": "2026-05-20",
            "amount": "23",
            "adjustment_account_id": seed["discount_account_id"],
            "remarks": marker,
            "allocation_" + invoice_id: "23",
        },
    )
    assert response.status_code == 302
    with entorno.app.app_context():
        note = database.session.execute(select(SalesInvoice).filter_by(remarks=marker)).scalar_one()
        note_id = str(note.id)
        assert note.is_monetary_adjustment is True
        assert note.grand_total == Decimal("23")
        assert note.tax_total == Decimal("3")
        assert database.session.execute(select(SalesInvoiceItem).filter_by(sales_invoice_id=note.id)).scalars().all() == []
        relation = database.session.execute(
            select(DocumentRelation).filter_by(
                source_type="sales_invoice",
                source_id=invoice_id,
                target_type="sales_credit_note",
                target_id=note_id,
                relation_type="monetary_credit_allocation",
            )
        ).scalar_one()
        assert relation.amount == Decimal("23.00000000")
    response = client.post(f"/sales/sales-invoice/{note_id}/submit", follow_redirects=True)
    assert response.status_code == 200
    with entorno.app.app_context():
        note = database.session.get(SalesInvoice, note_id)
        invoice = database.session.get(SalesInvoice, invoice_id)
        assert note is not None and note.docstatus == 1, response.get_data(as_text=True)[-1500:]
        assert compute_outstanding_amount(note) == Decimal("0")
        assert compute_outstanding_amount(invoice) == Decimal("92")
        entries = (
            database.session.execute(select(GLEntry).where(GLEntry.voucher_id == note_id, GLEntry.company == "cacao"))
            .scalars()
            .all()
        )
        by_ledger: dict[str, list[GLEntry]] = {}
        for entry in entries:
            by_ledger.setdefault(str(entry.ledger_id), []).append(entry)
        assert by_ledger
        for ledger_entries in by_ledger.values():
            discount_debit = sum(
                (entry.debit for entry in ledger_entries if entry.account_id == seed["discount_account_id"]),
                Decimal("0"),
            )
            tax_debit = sum(
                (entry.debit for entry in ledger_entries if entry.account_id == seed["tax_account_id"]),
                Decimal("0"),
            )
            assert discount_debit == Decimal("20")
            assert tax_debit == Decimal("3")
            assert discount_debit + tax_debit == Decimal("23")
        assert (
            database.session.execute(
                select(func.count(StockLedgerEntry.id)).where(StockLedgerEntry.voucher_id == note_id)
            ).scalar_one()
            == 0
        )

        from cacao_accounting.monetary_notes import create_monetary_note

        defaults = database.session.scalar(select(CompanyDefaultAccount).filter_by(company="cacao"))
        defaults.default_sales_tax_account_id = seed["discount_account_id"]
        sourced_note = create_monetary_note(
            "sales_credit_note",
            {
                "company": "cacao",
                "customer_id": seed["customer_id"],
                "currency": "NIO",
                "posting_date": "2026-05-20",
                "amount": "46",
                "from_invoice": invoice_id,
                "allocation_" + invoice_id: "23",
            },
            None,
        )
        sourced_id = str(sourced_note.id)
        assert (sourced_note.total, sourced_note.tax_total) == (Decimal("40"), Decimal("6"))
        tax_summary = database.session.scalar(select(DocumentTaxSummary).filter_by(document_id=sourced_id))
        tax = database.session.scalar(select(DocumentTaxLine).filter_by(document_tax_summary_id=tax_summary.id))
        assert tax.account_id == seed["tax_account_id"]
        assert tax.rate == Decimal("15")
        assert tax.base_amount == Decimal("40")
        origin = database.session.scalar(
            select(DocumentRelation).filter_by(
                target_id=sourced_id,
                source_id=invoice_id,
                relation_type="monetary_note_origin",
            )
        )
        assert origin is not None and origin.amount == 0
        database.session.commit()
    response = client.post(f"/sales/sales-invoice/{sourced_id}/submit", follow_redirects=True)
    assert response.status_code == 200
    with entorno.app.app_context():
        assert compute_outstanding_amount(database.session.get(SalesInvoice, sourced_id)) == Decimal("23")
        assert compute_outstanding_amount(database.session.get(SalesInvoice, invoice_id)) == Decimal("69")
        from cacao_accounting.database import ARAPLedgerEntry
        from cacao_accounting.monetary_notes import post_initial_monetary_allocations

        before = database.session.scalar(select(func.count()).select_from(ARAPLedgerEntry))
        post_initial_monetary_allocations(database.session.get(SalesInvoice, sourced_id))
        assert database.session.scalar(select(func.count()).select_from(ARAPLedgerEntry)) == before


def test_nota_credito_venta_abierta_y_conciliacion_posterior(entorno_contable_aislado):
    """Una nota sin factura seleccionada queda abierta y se aplica al conciliar."""
    entorno = entorno_contable_aislado
    seed = _prepare(entorno, uuid4().hex[:6])
    client = _client(entorno.app, entorno)
    invoice_id = _create_sales_invoice(client, seed, Decimal("100"))
    marker = f"NC-OPEN-{uuid4().hex[:8]}"
    response = client.post(
        "/sales/sales-invoice/monetary-credit-note/new",
        data={
            "company": "cacao",
            "customer_id": seed["customer_id"],
            "currency": "NIO",
            "posting_date": "2026-05-20",
            "amount": "25",
            "adjustment_account_id": seed["discount_account_id"],
            "remarks": marker,
        },
    )
    assert response.status_code == 302
    with entorno.app.app_context():
        note = database.session.execute(select(SalesInvoice).filter_by(remarks=marker)).scalar_one()
        note_id = str(note.id)
    response = client.post(f"/sales/sales-invoice/{note_id}/submit", follow_redirects=True)
    assert response.status_code == 200
    with entorno.app.app_context():
        note = database.session.get(SalesInvoice, note_id)
        assert note is not None and note.docstatus == 1
        assert compute_outstanding_amount(note) == Decimal("25")
    response = client.get(
        "/api/document-flow/payment-reconciliation-candidates",
        query_string={
            "company": "cacao",
            "party_type": "customer",
            "party_id": seed["customer_id"],
            "currency": "NIO",
            "include_notes": "1",
        },
    )
    assert response.status_code == 200
    candidates = response.get_json()
    notes = candidates["notes"]
    assert any(row["note_id"] == note_id for row in notes)
    assert any(
        row["reference_id"] == invoice_id and row["flow_source_type"] == "sales_invoice" for row in candidates["documents"]
    )
    payload = {
        "company": "cacao",
        "party_type": "customer",
        "party_id": seed["customer_id"],
        "allocation_date": "2026-05-20",
        "lines": [
            {
                "source_kind": "monetary_note",
                "note_id": note_id,
                "reference_type": "sales_invoice",
                "flow_source_type": "sales_invoice",
                "reference_id": invoice_id,
                "allocated_amount": 25,
            }
        ],
    }
    invalid_date_payload = {**payload, "allocation_date": "2026-05-19"}
    response = client.post(
        "/cash_management/payment-reconciliation",
        data={"payment_reconciliation_payload": json.dumps(invalid_date_payload)},
    )
    assert response.status_code == 409
    assert "La fecha de aplicación no puede ser anterior a los documentos." in response.get_data(as_text=True)
    with entorno.app.app_context():
        assert compute_outstanding_amount(database.session.get(SalesInvoice, note_id)) == Decimal("25")
        assert compute_outstanding_amount(database.session.get(SalesInvoice, invoice_id)) == Decimal("100")

    response = client.post(
        "/cash_management/payment-reconciliation",
        data={"payment_reconciliation_payload": json.dumps(payload)},
        follow_redirects=True,
    )
    assert response.status_code == 200
    with entorno.app.app_context():
        note = database.session.get(SalesInvoice, note_id)
        invoice = database.session.get(SalesInvoice, invoice_id)
        assert compute_outstanding_amount(note) == Decimal("0")
        assert compute_outstanding_amount(invoice) == Decimal("75")
    response = client.post(
        f"/sales/sales-invoice/{note_id}/cancel",
        data={"reason": "Anulación de prueba"},
        follow_redirects=True,
    )
    assert response.status_code == 200
    with entorno.app.app_context():
        note = database.session.get(SalesInvoice, note_id)
        invoice = database.session.get(SalesInvoice, invoice_id)
        assert note is not None and note.docstatus == 2
        assert compute_outstanding_amount(invoice) == Decimal("100")


def test_aplicaciones_de_nota_monetaria_bajo_controles_internos_2835(entorno_contable_aislado):
    """Las notas se registran con la cuenta descuento y controles internos activos (#2835).

    Las relaciones se insertan con sus metadatos completos para no reescribir
    evidencia después del flush. La cuenta payment_discount solo se autoriza
    en la línea contable de ajuste de una nota monetaria.
    """
    entorno = entorno_contable_aislado
    seed = _prepare(entorno, uuid4().hex[:6])
    client = _client(entorno.app, entorno)
    invoice_id = _create_sales_invoice(client, seed, Decimal("100"))
    with entorno.app.app_context():
        discount_account = database.session.get(Accounts, seed["discount_account_id"])
        assert discount_account is not None
        discount_account.account_type = "payment_discount"
        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        defaults.sales_discount_account_id = discount_account.id
        database.session.commit()
        seed["discount_account_id"] = str(discount_account.id)
    entorno.app.config["INTERNAL_CONTROLS_ENFORCE"] = True

    allocated_marker = f"NC-ICFR-A-{uuid4().hex[:6]}"
    response = client.post(
        "/sales/sales-invoice/monetary-credit-note/new",
        data={
            "company": "cacao",
            "customer_id": seed["customer_id"],
            "currency": "NIO",
            "posting_date": "2026-05-20",
            "amount": "25",
            "adjustment_account_id": seed["discount_account_id"],
            "remarks": allocated_marker,
            "allocation_" + invoice_id: "25",
        },
    )
    assert response.status_code == 302, response.get_data(as_text=True)
    with entorno.app.app_context():
        allocated_note = database.session.execute(select(SalesInvoice).filter_by(remarks=allocated_marker)).scalar_one()
        allocated_note_id = str(allocated_note.id)

    response = client.post(f"/sales/sales-invoice/{allocated_note_id}/submit", follow_redirects=True)
    assert response.status_code == 200, response.get_data(as_text=True)
    with entorno.app.app_context():
        allocated_note = database.session.get(SalesInvoice, allocated_note_id)
        invoice = database.session.get(SalesInvoice, invoice_id)
        assert allocated_note is not None and allocated_note.docstatus == 1
        assert compute_outstanding_amount(allocated_note) == Decimal("0")
        assert compute_outstanding_amount(invoice) == Decimal("75")
        discount_entries = (
            database.session.execute(
                select(GLEntry).filter_by(voucher_id=allocated_note_id, account_id=seed["discount_account_id"])
            )
            .scalars()
            .all()
        )
        assert discount_entries
        assert all(entry.reference_type == "monetary_note_adjustment" for entry in discount_entries)

    open_marker = f"NC-ICFR-O-{uuid4().hex[:6]}"
    response = client.post(
        "/sales/sales-invoice/monetary-credit-note/new",
        data={
            "company": "cacao",
            "customer_id": seed["customer_id"],
            "currency": "NIO",
            "posting_date": "2026-05-20",
            "amount": "20",
            "adjustment_account_id": seed["discount_account_id"],
            "remarks": open_marker,
        },
    )
    assert response.status_code == 302, response.get_data(as_text=True)
    with entorno.app.app_context():
        note = database.session.execute(select(SalesInvoice).filter_by(remarks=open_marker)).scalar_one()
        note_id = str(note.id)
        assert note.docstatus == 0

    response = client.post(f"/sales/sales-invoice/{note_id}/submit", follow_redirects=True)
    assert response.status_code == 200
    response = client.get(
        "/api/document-flow/payment-reconciliation-candidates",
        query_string={"company": "cacao", "party_type": "customer", "party_id": seed["customer_id"], "include_notes": "1"},
    )
    assert response.status_code == 200
    assert any(row["note_id"] == note_id for row in response.get_json()["notes"])

    payload = {
        "company": "cacao",
        "party_type": "customer",
        "party_id": seed["customer_id"],
        "allocation_date": "2026-05-21",
        "lines": [
            {
                "source_kind": "monetary_note",
                "note_id": note_id,
                "reference_type": "sales_invoice",
                "flow_source_type": "sales_invoice",
                "reference_id": invoice_id,
                "allocated_amount": 20,
            }
        ],
    }
    response = client.post(
        "/cash_management/payment-reconciliation",
        data={"payment_reconciliation_payload": json.dumps(payload)},
        follow_redirects=True,
    )
    assert response.status_code == 200
    with entorno.app.app_context():
        note = database.session.get(SalesInvoice, note_id)
        invoice = database.session.get(SalesInvoice, invoice_id)
        assert compute_outstanding_amount(note) == Decimal("0")
        assert compute_outstanding_amount(invoice) == Decimal("55")
        relation = database.session.execute(
            select(DocumentRelation).filter_by(target_type="sales_credit_note", target_id=note_id)
        ).scalar_one()
        metadata = json.loads(relation.metadata_json)
        assert metadata["monetary_note_allocation"] is True
        assert metadata["reconciliation_id"]


@pytest.mark.parametrize("side", ["sales", "purchase"])
def test_cuenta_payment_discount_se_permite_solo_en_posting_de_nota_monetaria(
    entorno_contable_aislado,
    side,
):
    """Las notas monetarias permiten sus cuentas predeterminadas tipadas como descuento de pago."""
    from cacao_accounting.contabilidad.default_accounts import DefaultAccountError, validate_gl_account_usage

    entorno = entorno_contable_aislado
    seed = _prepare(entorno, uuid4().hex[:6])
    client = _client(entorno.app, entorno)
    is_sales = side == "sales"
    model = SalesInvoice if is_sales else PurchaseInvoice
    party_field = "customer_id" if is_sales else "supplier_id"
    route_prefix = "sales/sales-invoice" if is_sales else "buying/purchase-invoice"
    invoice_id = (
        _create_sales_invoice(client, seed, Decimal("100"))
        if is_sales
        else _create_purchase_invoice(client, seed, Decimal("100"))
    )
    marker = f"{side.upper()}-PAYMENT-DISCOUNT-{uuid4().hex[:8]}"

    with entorno.app.app_context():
        discount_account = database.session.get(Accounts, seed["discount_account_id"])
        assert discount_account is not None
        discount_account.account_type = "payment_discount"
        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        setattr(defaults, "sales_discount_account_id" if is_sales else "purchase_discount_account_id", discount_account.id)
        discount_account_id = str(discount_account.id)
        database.session.commit()
        with pytest.raises(DefaultAccountError):
            validate_gl_account_usage(discount_account_id, "sales_invoice" if is_sales else "purchase_invoice")

    response = client.post(
        f"/{route_prefix}/monetary-credit-note/new",
        data={
            "company": "cacao",
            party_field: seed[party_field],
            "currency": "NIO",
            "posting_date": "2026-05-20",
            "amount": "25",
            "adjustment_account_id": discount_account_id,
            "remarks": marker,
        },
    )
    assert response.status_code == 302, response.get_data(as_text=True)
    with entorno.app.app_context():
        note = database.session.execute(select(model).filter_by(remarks=marker)).scalar_one()
        note_id = str(note.id)
    response = client.post(f"/{route_prefix}/{note_id}/submit", follow_redirects=True)
    assert response.status_code == 200, response.get_data(as_text=True)

    with entorno.app.app_context():
        note_entries = (
            database.session.execute(select(GLEntry).filter_by(voucher_id=note_id, account_id=discount_account_id))
            .scalars()
            .all()
        )
        assert note_entries
        assert all(entry.reference_type == "monetary_note_adjustment" for entry in note_entries)
        invoice = database.session.get(model, invoice_id)
        assert invoice is not None and compute_outstanding_amount(invoice) == Decimal("100")

    response = client.post(
        f"/{route_prefix}/{note_id}/cancel",
        data={"reason": "Prueba de reversión de nota monetaria"},
        follow_redirects=True,
    )
    assert response.status_code == 200, response.get_data(as_text=True)


def test_formulario_nota_monetaria_carga_facturas_abiertas(entorno_contable_aislado):
    """El formulario de nota monetaria muestra facturas abiertas del tercero."""
    entorno = entorno_contable_aislado
    seed = _prepare(entorno, uuid4().hex[:6])
    client = _client(entorno.app, entorno)
    invoice_id = _create_sales_invoice(client, seed, Decimal("100"))
    response = client.get(
        "/sales/sales-invoice/monetary-credit-note/new",
        query_string={
            "company": "cacao",
            "party_id": seed["customer_id"],
            "currency": "NIO",
            "from_invoice": invoice_id,
        },
    )
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "Nota de Crédito de Venta" in html
    assert f"allocation_{invoice_id}" in html
    assert "Cargar facturas" in html


def test_cuenta_descuento_solo_editable_con_permiso_contable(entorno_contable_aislado):
    """Un operador sin Contabilidad no puede cambiar la cuenta de descuento."""
    from cacao_accounting.database import User
    from cacao_accounting.monetary_notes import can_edit_note_account, resolve_discount_account

    entorno = entorno_contable_aislado
    _prepare(entorno, uuid4().hex[:6])
    with entorno.app.app_context():
        operator = User(
            id=f"operator-{uuid4().hex[:6]}",
            user=f"operator-{uuid4().hex[:6]}",
            name="Operador Ventas",
            password=b"unused",
            active=True,
            classification="user",
        )
        database.session.add(operator)
        database.session.commit()
        gastos = database.session.execute(select(Accounts).filter_by(entity="cacao", code="5201")).scalar_one()
        ventas = database.session.execute(select(Accounts).filter_by(entity="cacao", code="4101")).scalar_one()
        assert can_edit_note_account(str(operator.id)) is False
        default_account = resolve_discount_account("cacao", "sales_credit_note", None, str(operator.id))
        assert default_account.id == gastos.id
        try:
            resolve_discount_account("cacao", "sales_credit_note", str(ventas.id), str(operator.id))
        except ValueError as exc:
            assert "Contabilidad" in str(exc)
        else:
            raise AssertionError("El operador no debería poder cambiar la cuenta de descuento.")
        admin_user = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        assert can_edit_note_account(str(admin_user.id)) is True
        selected = resolve_discount_account("cacao", "sales_credit_note", str(ventas.id), str(admin_user.id))
        assert selected.id == ventas.id


def test_nota_credito_venta_rechaza_aplicacion_excesiva(entorno_contable_aislado):
    """La nota no puede aplicar a una factura más que su saldo pendiente."""
    entorno = entorno_contable_aislado
    seed = _prepare(entorno, uuid4().hex[:6])
    client = _client(entorno.app, entorno)
    invoice_id = _create_sales_invoice(client, seed, Decimal("100"))
    response = client.post(
        "/sales/sales-invoice/monetary-credit-note/new",
        data={
            "company": "cacao",
            "customer_id": seed["customer_id"],
            "currency": "NIO",
            "posting_date": "2026-05-20",
            "amount": "50",
            "adjustment_account_id": seed["discount_account_id"],
            "allocation_" + invoice_id: "150",
        },
    )
    assert response.status_code == 200
    with entorno.app.app_context():
        assert database.session.execute(select(SalesInvoice).filter_by(is_monetary_adjustment=True)).scalars().all() == []


def test_nota_debito_venta_conserva_saldo_propio(entorno_contable_aislado):
    """La nota de débito mantiene su saldo sin modificar la factura origen."""
    entorno = entorno_contable_aislado
    seed = _prepare(entorno, uuid4().hex[:6])
    client = _client(entorno.app, entorno)
    invoice_id = _create_sales_invoice(client, seed, Decimal("100"))
    marker = f"ND-MON-{uuid4().hex[:8]}"
    response = client.post(
        "/sales/sales-invoice/monetary-debit-note/new",
        data={
            "company": "cacao",
            "customer_id": seed["customer_id"],
            "currency": "NIO",
            "posting_date": "2026-05-20",
            "amount": "10",
            "adjustment_account_id": seed["discount_account_id"],
            "remarks": marker,
            "from_invoice": invoice_id,
        },
    )
    assert response.status_code == 302
    with entorno.app.app_context():
        note = database.session.execute(select(SalesInvoice).filter_by(remarks=marker)).scalar_one()
        note_id = str(note.id)
    response = client.post(f"/sales/sales-invoice/{note_id}/submit", follow_redirects=True)
    assert response.status_code == 200
    with entorno.app.app_context():
        note = database.session.get(SalesInvoice, note_id)
        invoice = database.session.get(SalesInvoice, invoice_id)
        assert note is not None and note.docstatus == 1, response.get_data(as_text=True)[-1500:]
        assert compute_outstanding_amount(note) == Decimal("10")
        assert compute_outstanding_amount(invoice) == Decimal("100")


def test_nota_credito_compra_espejo_y_nota_debito_aumenta_saldo(entorno_contable_aislado):
    """Compras replica la nota monetaria y las notas de débito aumentan el saldo."""
    entorno = entorno_contable_aislado
    seed = _prepare(entorno, uuid4().hex[:6])
    client = _client(entorno.app, entorno)
    invoice_id = _create_purchase_invoice(client, seed, Decimal("100"))
    marker = f"NC-AP-{uuid4().hex[:8]}"
    response = client.post(
        "/buying/purchase-invoice/monetary-credit-note/new",
        data={
            "company": "cacao",
            "supplier_id": seed["supplier_id"],
            "currency": "NIO",
            "posting_date": "2026-05-20",
            "amount": "25",
            "adjustment_account_id": seed["discount_account_id"],
            "remarks": marker,
            "allocation_" + invoice_id: "25",
        },
    )
    assert response.status_code == 302
    with entorno.app.app_context():
        note = database.session.execute(select(PurchaseInvoice).filter_by(remarks=marker)).scalar_one()
        note_id = str(note.id)
        assert note.is_monetary_adjustment is True
        assert (
            database.session.execute(select(PurchaseInvoiceItem).filter_by(purchase_invoice_id=note.id)).scalars().all() == []
        )
    response = client.post(f"/buying/purchase-invoice/{note_id}/submit", follow_redirects=True)
    assert response.status_code == 200
    with entorno.app.app_context():
        note = database.session.get(PurchaseInvoice, note_id)
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        assert note is not None and note.docstatus == 1, response.get_data(as_text=True)[-1500:]
        assert compute_outstanding_amount(note) == Decimal("0")
        assert compute_outstanding_amount(invoice) == Decimal("75")

    marker_debit = f"ND-AP-{uuid4().hex[:8]}"
    response = client.post(
        "/buying/purchase-invoice/monetary-debit-note/new",
        data={
            "company": "cacao",
            "supplier_id": seed["supplier_id"],
            "currency": "NIO",
            "posting_date": "2026-05-20",
            "amount": "10",
            "adjustment_account_id": seed["discount_account_id"],
            "remarks": marker_debit,
            "from_invoice": invoice_id,
        },
    )
    assert response.status_code == 302
    with entorno.app.app_context():
        debit_note = database.session.execute(select(PurchaseInvoice).filter_by(remarks=marker_debit)).scalar_one()
        debit_note_id = str(debit_note.id)
    response = client.post(f"/buying/purchase-invoice/{debit_note_id}/submit", follow_redirects=True)
    assert response.status_code == 200
    with entorno.app.app_context():
        debit_note = database.session.get(PurchaseInvoice, debit_note_id)
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        assert debit_note is not None and debit_note.docstatus == 1, response.get_data(as_text=True)[-1500:]
        assert compute_outstanding_amount(debit_note) == Decimal("10")
        assert compute_outstanding_amount(invoice) == Decimal("75")


@pytest.mark.parametrize("side", ["sales", "purchase"])
def test_independent_notes_keep_taxes_and_offset_only_opposite_balances(entorno_contable_aislado, side):
    """Credit applications consume both balances without changing tax evidence or stock."""
    from cacao_accounting.monetary_notes import apply_monetary_note_to_invoice, create_monetary_note

    entorno = entorno_contable_aislado
    seed = _prepare(entorno, uuid4().hex[:6])
    client = _client(entorno.app, entorno)
    prefix = "sales/sales-invoice" if side == "sales" else "buying/purchase-invoice"
    model = SalesInvoice if side == "sales" else PurchaseInvoice
    party_field = "customer_id" if side == "sales" else "supplier_id"
    ids = {}
    for kind in ("debit", "credit"):
        marker = f"INDEPENDENT-{kind}-{uuid4().hex[:8]}"
        values = {
            "company": "cacao",
            party_field: seed[party_field],
            "currency": "NIO",
            "posting_date": "2026-05-20",
            "amount": "115",
            "adjustment_account_id": seed["discount_account_id"],
            "remarks": marker,
            "independent_taxes": json.dumps(
                [{"concept": "IVA", "base_amount": "100", "rate": "15", "account_id": seed["tax_account_id"]}]
            ),
        }
        response = client.post(f"/{prefix}/monetary-{kind}-note/new", data=values)
        assert response.status_code == 302
        with entorno.app.app_context():
            note = database.session.execute(select(model).filter_by(remarks=marker)).scalar_one()
            ids[kind] = str(note.id)
            assert note.total == Decimal("100")
            assert note.tax_total == Decimal("15")
        response = client.post(f"/{prefix}/{ids[kind]}/submit", follow_redirects=True)
        assert response.status_code == 200
    with entorno.app.app_context():
        credit = database.session.get(model, ids["credit"])
        debit = database.session.get(model, ids["debit"])
        assert credit.docstatus == debit.docstatus == 1
        stock_before = database.session.scalar(select(func.count()).select_from(StockLedgerEntry))
        gl_before = database.session.scalar(select(func.count()).select_from(GLEntry))
        taxes_before = [
            (row.id, row.amount, row.base_amount, row.account_id)
            for row in database.session.scalars(select(DocumentTaxLine)).all()
        ]
        with pytest.raises(ValueError):
            apply_monetary_note_to_invoice(debit, credit, Decimal("10"), allocation_date=debit.posting_date)
        from cacao_accounting.database import AccountingPeriod

        period = database.session.scalar(
            select(AccountingPeriod).where(
                AccountingPeriod.entity == "cacao",
                AccountingPeriod.start <= debit.posting_date,
                AccountingPeriod.end >= debit.posting_date,
            )
        )
        period.is_closed = True
        database.session.flush()
        with pytest.raises(ValueError):
            apply_monetary_note_to_invoice(credit, debit, Decimal("40"), allocation_date=debit.posting_date)
        period.is_closed = False
        database.session.flush()
        first_relation = apply_monetary_note_to_invoice(
            credit,
            debit,
            Decimal("40"),
            allocation_date=debit.posting_date,
            application_key="first-partial",
        )
        database.session.commit()
        assert compute_outstanding_amount(credit) == Decimal("75")
        assert compute_outstanding_amount(debit) == Decimal("75")
        metadata = first_relation.metadata_json
        for corrupted in ("{", "[]", json.dumps({"monetary_note_allocation": True})):
            first_relation.metadata_json = corrupted
            database.session.flush()
            with pytest.raises(ValueError):
                compute_outstanding_amount(credit)
        first_relation.metadata_json = metadata
        database.session.flush()
        assert compute_outstanding_amount(credit) == Decimal("75")
        with pytest.raises(ValueError):
            apply_monetary_note_to_invoice(
                credit,
                debit,
                Decimal("40"),
                allocation_date=debit.posting_date,
                application_key="first-partial",
            )
        apply_monetary_note_to_invoice(credit, debit, Decimal("75"), allocation_date=debit.posting_date)
        database.session.commit()
        assert compute_outstanding_amount(credit) == compute_outstanding_amount(debit) == 0
        assert [
            (row.id, row.amount, row.base_amount, row.account_id)
            for row in database.session.scalars(select(DocumentTaxLine)).all()
        ] == taxes_before
        assert database.session.scalar(select(func.count()).select_from(StockLedgerEntry)) == stock_before
        assert database.session.scalar(select(func.count()).select_from(GLEntry)) == gl_before
        with pytest.raises(ValueError):
            apply_monetary_note_to_invoice(credit, debit, Decimal("1"), allocation_date=debit.posting_date)
        invalid_values = dict(values, independent_taxes='{"invalid": true}')
        with pytest.raises(ValueError):
            create_monetary_note(f"{side}_credit_note", invalid_values, None)
        database.session.rollback()
    response = client.post(f"/{prefix}/{ids['credit']}/cancel", data={"reason": "Test reversal"}, follow_redirects=True)
    assert response.status_code == 200
    with entorno.app.app_context():
        credit = database.session.get(model, ids["credit"])
        debit = database.session.get(model, ids["debit"])
        assert credit.docstatus == 2
        assert compute_outstanding_amount(debit) == Decimal("115")


@pytest.mark.parametrize("side", ["sales", "purchase"])
def test_note_application_multicurrency_multibook_and_atomic_missing_rate(entorno_contable_aislado, side):
    """Different currencies retain book values and realize only the rounding FX delta."""
    from cacao_accounting.database import Book, Currency
    from cacao_accounting.contabilidad.arap_gl_reconciliation import reconcile_arap_to_gl

    entorno = entorno_contable_aislado
    seed = _prepare(entorno, uuid4().hex[:6])
    client = _client(entorno.app, entorno)
    prefix = "sales/sales-invoice" if side == "sales" else "buying/purchase-invoice"
    party_field = "customer_id" if side == "sales" else "supplier_id"
    party_type = "customer" if side == "sales" else "supplier"
    model = SalesInvoice if side == "sales" else PurchaseInvoice
    with entorno.app.app_context():
        accounts = []
        for code, classification in (("FXGAIN2835", "income"), ("FXLOSS2835", "expense")):
            account = Accounts(
                entity="cacao",
                code=code,
                name=code,
                classification=classification,
                account_type=classification,
                group=False,
                active=True,
                enabled=True,
            )
            database.session.add(account)
            accounts.append(account)
        database.session.flush()
        defaults = database.session.scalar(select(CompanyDefaultAccount).filter_by(company="cacao"))
        defaults.exchange_gain_account_id, defaults.exchange_loss_account_id = [row.id for row in accounts]
        database.session.add(Book(entity="cacao", code="USD2835", name="USD book", status="activo", currency="USD"))
        database.session.commit()
    invoice_id = (_create_sales_invoice if side == "sales" else _create_purchase_invoice)(client, seed, Decimal("100"))
    marker = f"FX-NOTE-{uuid4().hex[:8]}"
    response = client.post(
        f"/{prefix}/monetary-credit-note/new",
        data={
            "company": "cacao",
            party_field: seed[party_field],
            "currency": "USD",
            "posting_date": "2026-05-20",
            "amount": "10",
            "adjustment_account_id": seed["discount_account_id"],
            "remarks": marker,
        },
    )
    assert response.status_code == 302
    with entorno.app.app_context():
        note = database.session.scalar(select(model).filter_by(remarks=marker))
        note_id = str(note.id)
    response = client.post(f"/{prefix}/{note_id}/submit", follow_redirects=True)
    assert response.status_code == 200
    with entorno.app.app_context():
        note = database.session.get(model, note_id)
        assert note.docstatus == 1
        active_books = set(database.session.scalars(select(Book.id).filter_by(entity="cacao", status="activo")))
        note_books = set(database.session.scalars(select(GLEntry.ledger_id).filter_by(voucher_id=note_id)))
        assert note_books == active_books
        database.session.add(Currency(code="EUR", name="Euro", decimals=2, active=True))
        database.session.flush()
        database.session.add(Book(entity="cacao", code="EUR2835", name="EUR book", status="activo", currency="EUR"))
        database.session.commit()
        before_relations = database.session.scalar(select(func.count()).select_from(DocumentRelation))
        before_gl = database.session.scalar(select(func.count()).select_from(GLEntry))
    payload = {
        "company": "cacao",
        "party_type": party_type,
        "party_id": seed[party_field],
        "allocation_date": "2026-05-20",
        "lines": [
            {
                "uid": "FX-APPLICATION",
                "discount_amount": "1",
                "source_kind": "monetary_note",
                "note_id": note_id,
                "flow_source_type": f"{side}_invoice",
                "reference_id": invoice_id,
                "allocated_amount": "100",
            }
        ],
    }
    response = client.post(
        "/cash_management/payment-reconciliation", data={"payment_reconciliation_payload": json.dumps(payload)}
    )
    assert response.status_code == 409
    payload["lines"][0].pop("discount_amount")
    response = client.post(
        "/cash_management/payment-reconciliation", data={"payment_reconciliation_payload": json.dumps(payload)}
    )
    assert response.status_code == 409
    with entorno.app.app_context():
        assert database.session.scalar(select(func.count()).select_from(DocumentRelation)) == before_relations
        assert database.session.scalar(select(func.count()).select_from(GLEntry)) == before_gl
        note = database.session.get(model, note_id)
        invoice = database.session.get(model, invoice_id)
        assert compute_outstanding_amount(note) == Decimal("10")
        assert compute_outstanding_amount(invoice) == Decimal("100")
        euro_book = database.session.scalar(select(Book).filter_by(code="EUR2835"))
        euro_book.status = "inactivo"
        database.session.commit()
    response = client.post(
        "/cash_management/payment-reconciliation", data={"payment_reconciliation_payload": json.dumps(payload)}
    )
    assert response.status_code == 302
    with entorno.app.app_context():
        note = database.session.get(model, note_id)
        invoice = database.session.get(model, invoice_id)
        assert compute_outstanding_amount(note) == Decimal("7.26")
        assert compute_outstanding_amount(invoice) == Decimal("0")
        fx = list(database.session.scalars(select(GLEntry).filter_by(voucher_id=note_id, reference_type="realized_exchange")))
        nio_books = set(database.session.scalars(select(Book.id).filter_by(entity="cacao", status="activo", currency="NIO")))
        assert len(fx) == 2 * len(nio_books)
        assert {row.ledger_id for row in fx} == nio_books
        for ledger_id in nio_books:
            ledger_fx = [row for row in fx if row.ledger_id == ledger_id]
            assert sum(row.debit for row in ledger_fx) == sum(row.credit for row in ledger_fx) == Decimal("0.01")
        reconcile_arap_to_gl(company="cacao", party_type=party_type, party_id=seed[party_field], as_of_date=note.posting_date)
    response = client.post(
        "/cash_management/payment-reconciliation", data={"payment_reconciliation_payload": json.dumps(payload)}
    )
    assert response.status_code == 409

    response = client.post(f"/{prefix}/{note_id}/cancel", data={"reason": "Reverse FX allocation"}, follow_redirects=True)
    assert response.status_code == 200
    with entorno.app.app_context():
        from cacao_accounting.database import ReconciliationItem

        note = database.session.get(model, note_id)
        invoice = database.session.get(model, invoice_id)
        assert note.docstatus == 2
        assert compute_outstanding_amount(invoice) == Decimal("100")
        items = list(database.session.scalars(select(ReconciliationItem).filter_by(source_id=note_id)))
        assert items and all(row.status == "cancelled" for row in items)
        reconcile_arap_to_gl(company="cacao", party_type=party_type, party_id=seed[party_field], as_of_date=note.posting_date)


@pytest.mark.parametrize("side", ["sales", "purchase"])
@pytest.mark.parametrize("kind", ["credit", "debit"])
def test_independent_note_explicit_taxes_withholding_and_exemption(entorno_contable_aislado, side, kind):
    """The four note types preserve explicit taxes, withholding and zero-rate evidence."""
    from cacao_accounting.monetary_notes import create_monetary_note

    entorno = entorno_contable_aislado
    seed = _prepare(entorno, uuid4().hex[:6])
    client = _client(entorno.app, entorno)
    prefix = "sales/sales-invoice" if side == "sales" else "buying/purchase-invoice"
    party_field = "customer_id" if side == "sales" else "supplier_id"
    model = SalesInvoice if side == "sales" else PurchaseInvoice
    taxes = [
        {"concept": "IVA", "rate": "15", "tax_type": "tax"},
        {"concept": "Retention", "rate": "2", "tax_type": "withholding"},
        {"concept": "Exempt", "rate": "0", "tax_type": "tax"},
    ]
    for tax in taxes:
        tax.update(base_amount="100", account_id=seed["tax_account_id"])
    marker = f"TAXES-{side}-{kind}-{uuid4().hex[:8]}"
    values = {
        "company": "cacao",
        party_field: seed[party_field],
        "currency": "NIO",
        "posting_date": "2026-05-20",
        "amount": "113",
        "adjustment_account_id": seed["discount_account_id"],
        "remarks": marker,
        "independent_taxes": json.dumps(taxes),
    }
    response = client.post(f"/{prefix}/monetary-{kind}-note/new", data=values)
    assert response.status_code == 302
    with entorno.app.app_context():
        note = database.session.scalar(select(model).filter_by(remarks=marker))
        assert note is not None
        note_id = str(note.id)
        assert (note.total, note.tax_total, note.grand_total) == (Decimal("100"), Decimal("13"), Decimal("113"))
        summary = database.session.scalar(select(DocumentTaxSummary).filter_by(document_id=note_id))
        assert summary.document_tax_total == Decimal("15")
        assert summary.withholding_total == Decimal("2")
        lines = list(database.session.scalars(select(DocumentTaxLine).filter_by(document_tax_summary_id=summary.id)))
        assert sorted(row.amount for row in lines) == [Decimal("0"), Decimal("2"), Decimal("15")]
        assert all(not row.affects_inventory for row in lines)
        invalid = [dict(taxes[0], rate="NaN")]
        with pytest.raises(ValueError):
            create_monetary_note(f"{side}_{kind}_note", dict(values, independent_taxes=json.dumps(invalid)), None)
        invalid = [dict(taxes[0], account_id="missing-account")]
        with pytest.raises(ValueError):
            create_monetary_note(f"{side}_{kind}_note", dict(values, independent_taxes=json.dumps(invalid)), None)
        invalid = [dict(taxes[0], rate="-1")]
        with pytest.raises(ValueError):
            create_monetary_note(f"{side}_{kind}_note", dict(values, independent_taxes=json.dumps(invalid)), None)
        database.session.rollback()
    response = client.post(f"/{prefix}/{note_id}/submit", follow_redirects=True)
    assert response.status_code == 200
    with entorno.app.app_context():
        note = database.session.get(model, note_id)
        assert note.docstatus == 1
        assert compute_outstanding_amount(note) == Decimal("113")
        entries = list(database.session.scalars(select(GLEntry).filter_by(voucher_id=note_id)))
        for ledger_id in {row.ledger_id for row in entries}:
            book_entries = [row for row in entries if row.ledger_id == ledger_id]
            assert sum(row.debit for row in book_entries) == sum(row.credit for row in book_entries) == Decimal("115")
        assert (
            database.session.scalar(
                select(func.count()).select_from(StockLedgerEntry).where(StockLedgerEntry.voucher_id == note_id)
            )
            == 0
        )


@pytest.mark.parametrize("side", ["sales", "purchase"])
def test_note_creation_rejects_invalid_headers_without_partial_documents(entorno_contable_aislado, side):
    """Invalid monetary headers and accounts cannot create draft evidence."""
    from cacao_accounting.monetary_notes import create_monetary_note
    from cacao_accounting.database import Entity, Currency

    entorno = entorno_contable_aislado
    seed = _prepare(entorno, uuid4().hex[:6])
    party_field = "customer_id" if side == "sales" else "supplier_id"
    model = SalesInvoice if side == "sales" else PurchaseInvoice
    values = {
        "company": "cacao",
        party_field: seed[party_field],
        "currency": "NIO",
        "posting_date": "2026-05-20",
        "amount": "115",
        "adjustment_account_id": seed["discount_account_id"],
    }
    invalid_headers = [
        {"company": ""},
        {"company": "MISSING"},
        {party_field: ""},
        {party_field: "missing-party"},
        {"currency": "MISSING"},
        {"posting_date": ""},
        {"posting_date": "invalid-date"},
        {"amount": ""},
        {"amount": "NaN"},
        {"amount": "Infinity"},
        {"amount": "invalid"},
        {"amount": "-1"},
        {"amount": "0.0000000001"},
        {"independent_taxes": "invalid-json"},
        {"independent_taxes": "[1]"},
        {"from_invoice": "missing-invoice"},
        {"allocation_missing-invoice": "1"},
        {"allocation_invalid": "NaN"},
        {"allocation_invalid": "-1"},
    ]
    with entorno.app.app_context():
        before = database.session.scalar(select(func.count()).select_from(model))
        with pytest.raises(ValueError):
            create_monetary_note(f"{side}_invoice", values, None)
        for kind in ("credit", "debit"):
            for invalid in invalid_headers:
                with pytest.raises(ValueError):
                    create_monetary_note(f"{side}_{kind}_note", dict(values, **invalid), None)
        account = database.session.get(Accounts, seed["discount_account_id"])
        for field in ("active", "enabled"):
            setattr(account, field, False)
            database.session.flush()
            with pytest.raises(ValueError):
                create_monetary_note(f"{side}_credit_note", values, None)
            setattr(account, field, True)
        account.group = True
        database.session.flush()
        with pytest.raises(ValueError):
            create_monetary_note(f"{side}_credit_note", values, None)
        account.group = False
        entity = database.session.scalar(select(Entity).filter_by(code="cacao"))
        entity.enabled = False
        with pytest.raises(ValueError):
            create_monetary_note(f"{side}_credit_note", values, None)
        entity.enabled = True
        currency = database.session.scalar(select(Currency).filter_by(code="NIO"))
        currency.active = False
        with pytest.raises(ValueError):
            create_monetary_note(f"{side}_credit_note", values, None)
        currency.active = True
        defaults = database.session.scalar(select(CompanyDefaultAccount).filter_by(company="cacao"))
        field = f"{side}_discount_account_id"
        original = getattr(defaults, field)
        setattr(defaults, field, None)
        with pytest.raises(ValueError):
            create_monetary_note(f"{side}_credit_note", dict(values, adjustment_account_id=""), None)
        setattr(defaults, field, original)
        excessive_tax = json.dumps([{"base_amount": "100", "rate": "1000", "account_id": account.id}])
        with pytest.raises(ValueError):
            create_monetary_note(f"{side}_credit_note", dict(values, independent_taxes=excessive_tax), None)
        assert database.session.scalar(select(func.count()).select_from(model)) == before
        database.session.rollback()


def test_notas_monetarias_se_separan_de_devoluciones_y_listados_legacy(entorno_contable_aislado):
    """Los listados de devoluciones y legacy no mezclan notas monetarias."""
    entorno = entorno_contable_aislado
    seed = _prepare(entorno, uuid4().hex[:6])
    client = _client(entorno.app, entorno)
    _create_sales_invoice(client, seed, Decimal("100"))
    credit_marker = f"NC-SEP-{uuid4().hex[:8]}"
    debit_marker = f"ND-SEP-{uuid4().hex[:8]}"
    credit_response = client.post(
        "/sales/sales-invoice/monetary-credit-note/new",
        data={
            "company": "cacao",
            "customer_id": seed["customer_id"],
            "currency": "NIO",
            "posting_date": "2026-05-20",
            "amount": "10",
            "adjustment_account_id": seed["discount_account_id"],
            "remarks": credit_marker,
        },
    )
    assert credit_response.status_code == 302
    debit_response = client.post(
        "/sales/sales-invoice/monetary-debit-note/new",
        data={
            "company": "cacao",
            "customer_id": seed["customer_id"],
            "currency": "NIO",
            "posting_date": "2026-05-20",
            "amount": "10",
            "adjustment_account_id": seed["discount_account_id"],
            "remarks": debit_marker,
        },
    )
    assert debit_response.status_code == 302
    with entorno.app.app_context():
        credit_note = database.session.execute(select(SalesInvoice).filter_by(remarks=credit_marker)).scalar_one()
        debit_note = database.session.execute(select(SalesInvoice).filter_by(remarks=debit_marker)).scalar_one()
        credit_note_id = str(credit_note.id)
        debit_note_id = str(debit_note.id)

    credit_monetary = client.get(f"/sales/sales-invoice/monetary-credit-note/list?search={credit_marker}")
    assert credit_monetary.status_code == 200
    assert f"/sales/sales-invoice/{credit_note_id}" in credit_monetary.get_data(as_text=True)
    legacy_credit = client.get(f"/sales/sales-invoice/credit-note/list?search={credit_marker}")
    returns = client.get(f"/sales/sales-invoice/return/list?search={credit_marker}")
    assert legacy_credit.status_code == returns.status_code == 200
    assert f"/sales/sales-invoice/{credit_note_id}" not in legacy_credit.get_data(as_text=True)
    assert f"/sales/sales-invoice/{credit_note_id}" not in returns.get_data(as_text=True)

    debit_monetary = client.get(f"/sales/sales-invoice/monetary-debit-note/list?search={debit_marker}")
    legacy_debit = client.get(f"/sales/sales-invoice/debit-note/list?search={debit_marker}")
    assert debit_monetary.status_code == legacy_debit.status_code == 200
    assert f"/sales/sales-invoice/{debit_note_id}" in debit_monetary.get_data(as_text=True)
    assert f"/sales/sales-invoice/{debit_note_id}" not in legacy_debit.get_data(as_text=True)

    invoices_page = client.get("/sales/sales-invoice/list")
    assert invoices_page.status_code == 200
    invoice_html = invoices_page.get_data(as_text=True)
    assert "/sales/sales-invoice/monetary-credit-note/list" in invoice_html
    assert "/sales/sales-invoice/monetary-debit-note/list" in invoice_html


@pytest.mark.parametrize("side", ["sales", "purchase"])
def test_notas_monetarias_no_se_editan_ni_duplican_con_formulario_estandar(entorno_contable_aislado, side):
    """Las acciones genéricas de factura no corrompen ni duplican notas monetarias."""
    from cacao_accounting.monetary_notes import create_monetary_note

    entorno = entorno_contable_aislado
    seed = _prepare(entorno, uuid4().hex[:6])
    client = _client(entorno.app, entorno)
    party_field = "customer_id" if side == "sales" else "supplier_id"
    model = SalesInvoice if side == "sales" else PurchaseInvoice
    prefix = "sales/sales-invoice" if side == "sales" else "buying/purchase-invoice"
    document_type = f"{side}_credit_note"
    marker = f"GUARD-{uuid4().hex[:8]}"
    with entorno.app.app_context():
        note = create_monetary_note(
            document_type,
            {
                "company": "cacao",
                party_field: seed[party_field],
                "currency": "NIO",
                "posting_date": "2026-05-20",
                "amount": "25",
                "adjustment_account_id": seed["discount_account_id"],
                "remarks": marker,
            },
            None,
        )
        note_id = str(note.id)
        database.session.commit()

    assert client.post(f"/{prefix}/{note_id}/duplicate").status_code == 400
    assert client.get(f"/{prefix}/{note_id}/edit").status_code == 400
    assert client.post(f"/{prefix}/{note_id}/edit", data={}).status_code == 400
    detail_html = client.get(f"/{prefix}/{note_id}").get_data(as_text=True)
    assert f"/{note_id}/duplicate" not in detail_html
    assert f"/{note_id}/edit" not in detail_html
    with entorno.app.app_context():
        assert database.session.scalar(select(func.count()).select_from(model).where(model.remarks == marker)) == 1
        persisted = database.session.get(model, note_id)
        assert persisted is not None
        assert persisted.grand_total == Decimal("25")


def test_formulario_nota_monetaria_no_expone_datos_de_otra_compania(entorno_contable_aislado):
    """El GET del formulario limita compañía, terceros y facturas a las autorizadas."""
    from datetime import date

    from cacao_accounting.database import CompanyParty, Entity, Party
    from cacao_accounting.monetary_notes import prepare_form_context

    entorno = entorno_contable_aislado
    _prepare(entorno, uuid4().hex[:6])
    with entorno.app.app_context():
        beta_code = f"B{uuid4().hex[:5]}"
        beta = Entity(
            code=beta_code,
            name="Beta Aislada",
            company_name="Beta Aislada SA",
            tax_id=f"TAX-{beta_code}",
            currency="NIO",
            enabled=True,
            status="default",
        )
        other_party = Party(
            code=f"CLI-BETA-{uuid4().hex[:6]}",
            name="Cliente de Otra Compañía",
            is_customer=True,
            is_active=True,
        )
        database.session.add_all([beta, other_party])
        database.session.flush()
        database.session.add(CompanyParty(company=beta_code, party_id=other_party.id, is_active=True))
        other_invoice = SalesInvoice(
            company=beta_code,
            posting_date=date(2026, 5, 15),
            docstatus=1,
            document_no=f"SI-BETA-{uuid4().hex[:6]}",
            document_type="sales_invoice",
            customer_id=other_party.id,
            customer_name=other_party.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            grand_total=Decimal("99"),
            total=Decimal("99"),
            outstanding_amount=Decimal("99"),
            base_outstanding_amount=Decimal("99"),
        )
        database.session.add(other_invoice)
        database.session.commit()
        other_party_id = str(other_party.id)
        other_invoice_id = str(other_invoice.id)

    context = prepare_form_context(
        document_type="sales_credit_note",
        company_codes={"cacao"},
        party_type="customer",
        values={"company": beta_code, "party_id": other_party_id},
        user_id=None,
    )
    assert context["selected_company"] == "cacao"
    assert other_party_id not in {party_id for party_id, _label in context["parties"]}
    assert other_invoice_id not in {invoice["id"] for invoice in context["invoices"]}


def test_cancelacion_aprobada_de_nota_monetaria_refresca_factura(entorno_contable_aislado, monkeypatch):
    """La cancelación por aprobaciones actualiza el saldo de las facturas afectadas."""
    from datetime import date

    from flask_login import login_user

    from cacao_accounting.approval_engine import ApprovalEngine
    from cacao_accounting.database import ApprovalMatrix, CacaoConfig, User
    from cacao_accounting.document_flow.payment import compute_outstanding_amount
    from cacao_accounting.monetary_notes import create_monetary_note

    entorno = entorno_contable_aislado
    monkeypatch.setitem(entorno.app.config, "MODO_ESCRITORIO", False)
    seed = _prepare(entorno, uuid4().hex[:6])
    client = _client(entorno.app, entorno)
    invoice_id = _create_sales_invoice(client, seed, Decimal("100"))
    with entorno.app.app_context():
        admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        note = create_monetary_note(
            "sales_credit_note",
            {
                "company": "cacao",
                "customer_id": seed["customer_id"],
                "currency": "NIO",
                "posting_date": "2026-05-20",
                "amount": "25",
                "adjustment_account_id": seed["discount_account_id"],
                "allocation_" + invoice_id: "25",
            },
            str(admin.id),
        )
        database.session.add_all(
            [
                CacaoConfig(key="approval_engine_enabled_cacao", value="true"),
                ApprovalMatrix(
                    company_id="cacao",
                    document_type="sales_credit_note",
                    user_id=admin.id,
                    min_amount=Decimal("0"),
                    approval_level=1,
                    enabled=True,
                ),
            ]
        )
        database.session.flush()
        with entorno.app.test_request_context("/"):
            login_user(admin, force=True)
            assert ApprovalEngine.handle_submission(note, admin, "Nota monetaria") is True
        database.session.commit()
        note_id = str(note.id)
        invoice = database.session.get(SalesInvoice, invoice_id)
        assert note.docstatus == 1
        assert invoice is not None and invoice.outstanding_amount == Decimal("75")

        request = ApprovalEngine.request_cancellation(
            note,
            reason="Anulación aprobada",
            cancellation_date=date(2026, 5, 20),
            actor=admin,
        )
        assert request is not None and request.status == "Pending Cancellation"
        database.session.commit()
        assert ApprovalEngine.approve(note, admin) is True
        database.session.commit()

        cancelled_note = database.session.get(SalesInvoice, note_id)
        refreshed_invoice = database.session.get(SalesInvoice, invoice_id)
        assert cancelled_note is not None and cancelled_note.docstatus == 2
        assert refreshed_invoice is not None
        assert refreshed_invoice.outstanding_amount == Decimal("100")
        assert compute_outstanding_amount(refreshed_invoice) == Decimal("100")


def test_nota_desde_factura_no_escala_impuesto_sobre_total(entorno_contable_aislado):
    """La nota con factura origen no revierte más impuesto que el de la factura."""
    from cacao_accounting.monetary_notes import create_monetary_note

    entorno = entorno_contable_aislado
    seed = _prepare(entorno, uuid4().hex[:6])
    client = _client(entorno.app, entorno)
    invoice_id = _create_sales_invoice(client, seed, Decimal("115"))
    with entorno.app.app_context():
        invoice = database.session.get(SalesInvoice, invoice_id)
        invoice.total = Decimal("100")
        invoice.tax_total = Decimal("15")
        database.session.add(
            DocumentTaxSummary(
                company="cacao",
                document_type="sales_invoice",
                document_id=invoice_id,
                currency="NIO",
                subtotal=Decimal("100"),
                document_tax_total=Decimal("15"),
                separate_tax_total=Decimal("15"),
                grand_total=Decimal("115"),
            )
        )
        database.session.flush()
        summary = database.session.execute(
            select(DocumentTaxSummary).filter_by(document_type="sales_invoice", document_id=invoice_id)
        ).scalar_one()
        database.session.add(
            DocumentTaxLine(
                document_tax_summary_id=summary.id,
                line_index=0,
                concept="IVA",
                tax_type="percentage",
                calculation_method="percentage",
                base_amount=Decimal("100"),
                rate=Decimal("15"),
                amount=Decimal("15"),
                accounting_treatment="separate_tax_account",
                account_id=seed["tax_account_id"],
                affects_document_total=True,
            )
        )
        database.session.commit()

        with pytest.raises(ValueError, match="no puede exceder el total de la factura origen"):
            create_monetary_note(
                "sales_credit_note",
                {
                    "company": "cacao",
                    "customer_id": seed["customer_id"],
                    "currency": "NIO",
                    "posting_date": "2026-05-20",
                    "amount": "230",
                    "adjustment_account_id": seed["discount_account_id"],
                    "from_invoice": invoice_id,
                },
                None,
            )
        database.session.rollback()
        assert (
            database.session.scalar(
                select(func.count()).select_from(SalesInvoice).where(SalesInvoice.is_monetary_adjustment.is_(True))
            )
            == 0
        )
