# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2835: notas monetarias de crédito/débito aplicables a facturas."""

from __future__ import annotations

from decimal import Decimal
import json
from uuid import uuid4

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
                relation_type="invoice_reversal",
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
    notes = response.get_json()["notes"]
    assert any(row["note_id"] == note_id for row in notes)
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


def test_nota_debito_venta_aumenta_saldo_de_factura(entorno_contable_aislado):
    """La nota de débito de venta incrementa el saldo de la factura aplicada."""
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
            "allocation_" + invoice_id: "10",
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
        assert compute_outstanding_amount(note) == Decimal("0")
        assert compute_outstanding_amount(invoice) == Decimal("110")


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
            "allocation_" + invoice_id: "10",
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
        assert compute_outstanding_amount(debit_note) == Decimal("0")
        assert compute_outstanding_amount(invoice) == Decimal("85")
