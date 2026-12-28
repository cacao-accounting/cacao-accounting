# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2833: los reportes operativos usan el framework y evitan ULIDs internos."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from cacao_accounting.database import (
    Bank,
    BankAccount,
    BankTransaction,
    Entity,
    Item,
    Party,
    PaymentEntry,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    Reconciliation,
    ReconciliationItem,
    SalesInvoice,
    SalesInvoiceItem,
    UOM,
    database,
)
from cacao_accounting.reportes.services import OperationalReportFilters, get_inventory_transfers


def _crear_factura_compra(app) -> tuple[str, str, str, str]:
    """Crea una factura con proveedor legible e importe con separador de miles."""
    sufijo = uuid4().hex[:6]
    proveedor = database.session.execute(database.select(Party).filter_by(code="PRV001")).scalar_one()
    item_code = f"ART-2833-{sufijo}"
    item = Item(
        code=item_code,
        name="Artículo legible 2833",
        item_type="goods",
        is_stock_item=False,
        default_uom="UND",
    )
    factura = PurchaseInvoice(
        company="cacao",
        posting_date=date(2026, 5, 15),
        docstatus=1,
        document_no=f"PI-2833-{sufijo}",
        document_type="purchase_invoice",
        supplier_id=proveedor.id,
        supplier_name=proveedor.name,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        grand_total=Decimal("1234.50"),
        base_grand_total=Decimal("1234.50"),
        total=Decimal("1234.50"),
        outstanding_amount=Decimal("1234.50"),
    )
    database.session.add_all([item, factura])
    database.session.flush()
    database.session.add(
        PurchaseInvoiceItem(
            purchase_invoice_id=factura.id,
            item_code=item.code,
            item_name=item.name,
            qty=Decimal("2.5"),
            qty_in_base_uom=Decimal("2.5"),
            uom="UND",
            rate=Decimal("493.80"),
            amount=Decimal("1234.50"),
            base_amount=Decimal("1234.50"),
        )
    )
    database.session.commit()
    return str(proveedor.id), str(factura.id), item_code, f"{proveedor.code} - {proveedor.name}"


def test_compras_por_proveedor_migrado_usa_formato_y_tercero_legible(app, entorno_contable, authenticated_client):
    """El reporte migrado muestra caja estándar, tercero legible y moneda formateada."""
    del entorno_contable
    with app.app_context():
        proveedor_id, factura_id, item_code, proveedor_label = _crear_factura_compra(app)
    client = authenticated_client("admin")
    try:
        response = client.get(
            "/reports/purchases-by-supplier?company=cacao&accounting_period_from=P2026-05&accounting_period_to=P2026-05"
        )
        assert response.status_code == 200
        body = response.get_data(as_text=True)
        assert "ca-report-layout" in body
        assert proveedor_label in body
        assert proveedor_id not in body
        assert "NIO 1,234.50" in body

        item_response = client.get(
            "/reports/purchases-by-item?company=cacao&accounting_period_from=P2026-05&accounting_period_to=P2026-05"
        )
        item_body = item_response.get_data(as_text=True)
        assert item_code in item_body
        assert "Artículo legible 2833" in item_body
        assert "2.5000" in item_body
        assert "2.500000000" not in item_body

        csv_response = client.get(
            "/reports/purchases-by-supplier?company=cacao&accounting_period_from=P2026-05&"
            "accounting_period_to=P2026-05&export=csv"
        )
        assert csv_response.status_code == 200
        csv_body = csv_response.get_data(as_text=True)
        assert "Proveedor" in csv_body
        assert proveedor_label in csv_body
        assert proveedor_id not in csv_body
        assert "1,234.50" in csv_body
    finally:
        with app.app_context():
            factura = database.session.get(PurchaseInvoice, factura_id)
            if factura is not None:
                database.session.execute(
                    database.delete(PurchaseInvoiceItem).where(PurchaseInvoiceItem.purchase_invoice_id == factura.id)
                )
                database.session.delete(factura)
            item = database.session.execute(database.select(Item).filter_by(code=item_code)).scalar_one_or_none()
            if item is not None:
                database.session.delete(item)
            database.session.commit()


def test_ventas_por_cliente_muestra_cliente_legible_y_sin_ulid(app, entorno_contable, authenticated_client):
    """Ventas por cliente conserva su etiqueta traducible y no expone el ULID del cliente."""
    del entorno_contable
    sufijo = uuid4().hex[:6]
    with app.app_context():
        cliente = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        factura = SalesInvoice(
            company="cacao",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            document_no=f"SI-2833-{sufijo}",
            customer_id=cliente.id,
            customer_name=cliente.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            grand_total=Decimal("50"),
            base_grand_total=Decimal("50"),
            total=Decimal("50"),
        )
        database.session.add(factura)
        database.session.commit()
        factura_id = factura.id
        cliente_id = str(cliente.id)
        cliente_label = f"{cliente.code} - {cliente.name}"
    try:
        response = authenticated_client("admin").get(
            "/reports/sales-by-customer?company=cacao&accounting_period_from=P2026-05&accounting_period_to=P2026-05"
        )
        body = response.get_data(as_text=True)
        assert response.status_code == 200
        assert ">Cliente<" in body
        assert cliente_label in body
        assert cliente_id not in body
        assert "50.00" in body
    finally:
        with app.app_context():
            factura = database.session.get(SalesInvoice, factura_id)
            if factura is not None:
                database.session.delete(factura)
                database.session.commit()


def test_ventas_por_item_muestra_importe_en_moneda_primaria_2843(app, entorno_contable, authenticated_client):
    """The sales item page displays converted line values in current company currency."""
    del entorno_contable
    suffix = uuid4().hex[:6].upper()
    item_code = f"ART-2843-{suffix}"
    invoice_id = None
    old_currency = None
    with app.app_context():
        company = database.session.execute(database.select(Entity).filter_by(code="cacao")).scalar_one()
        old_currency = company.currency
        company.currency = "USD"
        item = Item(code=item_code, name="Artículo convertido 2843", item_type="goods", default_uom="UND")
        invoice = SalesInvoice(
            company="cacao",
            document_no=f"SI-2843-{suffix}",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            transaction_currency="USD",
            base_currency="NIO",
            exchange_rate=Decimal("35"),
            total=Decimal("20"),
            base_total=Decimal("700"),
            grand_total=Decimal("20"),
            base_grand_total=Decimal("700"),
        )
        database.session.add_all([item, invoice])
        database.session.flush()
        invoice_id = invoice.id
        database.session.add(
            SalesInvoiceItem(
                sales_invoice_id=invoice.id,
                item_code=item.code,
                item_name=item.name,
                qty=Decimal("1"),
                qty_in_base_uom=Decimal("1"),
                uom="UND",
                rate=Decimal("20"),
                amount=Decimal("20"),
                base_amount=Decimal("700"),
            )
        )
        database.session.commit()

    try:
        response = authenticated_client("admin").get(
            "/reports/sales-by-item?company=cacao&accounting_period_from=P2026-05&"
            f"accounting_period_to=P2026-05&item_code={item_code}"
        )
        body = response.get_data(as_text=True)
        assert response.status_code == 200
        assert item_code in body
        assert "USD 20.00" in body
        assert "NIO 700.00" not in body
    finally:
        with app.app_context():
            invoice = database.session.get(SalesInvoice, invoice_id) if invoice_id is not None else None
            if invoice is not None:
                database.session.execute(
                    database.delete(SalesInvoiceItem).where(SalesInvoiceItem.sales_invoice_id == invoice.id)
                )
                database.session.delete(invoice)
            item = database.session.execute(database.select(Item).filter_by(code=item_code)).scalar_one_or_none()
            if item is not None:
                database.session.delete(item)
            company = database.session.execute(database.select(Entity).filter_by(code="cacao")).scalar_one()
            company.currency = old_currency
            database.session.commit()


def test_traslados_no_exponen_transfer_id_como_columna_visible(app, entorno_contable):
    """El reporte de traslados conserva transfer_id en metadata pero no como columna."""
    del entorno_contable
    from cacao_accounting.database import StockEntry, StockEntryItem, Warehouse

    sufijo = uuid4().hex[:6]
    with app.app_context():
        uom = UOM(code=f"U2833-{sufijo}", name="Unidad 2833")
        database.session.add(uom)
        database.session.flush()
        item = Item(
            code=f"I2833-{sufijo}",
            name="Item traslado 2833",
            item_type="goods",
            is_stock_item=True,
            default_uom=uom.code,
        )
        warehouse = Warehouse(code=f"W2833A-{sufijo}", name="Bodega A", company="cacao")
        target = Warehouse(code=f"W2833B-{sufijo}", name="Bodega B", company="cacao")
        entry = StockEntry(
            company="cacao",
            purpose="material_transfer",
            docstatus=1,
            document_no=f"TR-2833-{sufijo}",
            from_warehouse=warehouse.code,
            to_warehouse=target.code,
        )
        database.session.add_all([item, warehouse, target])
        database.session.flush()
        database.session.add(entry)
        database.session.flush()
        database.session.add(
            StockEntryItem(
                stock_entry_id=entry.id,
                item_code=item.code,
                qty=Decimal("1"),
                qty_in_base_uom=Decimal("1"),
                uom=uom.code,
                source_warehouse=warehouse.code,
                target_warehouse=target.code,
            )
        )
        database.session.commit()
        report = get_inventory_transfers(OperationalReportFilters(company="cacao", item_code=item.code))
        assert report.rows
        assert "transfer_id" not in report.columns
        assert report.rows[0].values["document_no"] == f"TR-2833-{sufijo}"
        assert report.rows[0].values["transfer_id"] == entry.id


def test_matriz_reconciliacion_resuelve_cuentas_sin_ulids_internos(app, entorno_contable):
    """La matriz muestra códigos/nombres de cuenta y oculta los IDs internos."""
    del entorno_contable
    from cacao_accounting.database import Accounts, Book, database
    from cacao_accounting.reportes.services import ReconciliationFilters, get_reconciliation_matrix

    with app.app_context():
        book = database.session.execute(database.select(Book).filter_by(entity="cacao", status="activo")).scalars().first()
        assert book is not None
        report = get_reconciliation_matrix(
            ReconciliationFilters(company="cacao", ledger=book.id, as_of_date=date(2026, 5, 15))
        )
        assert report.rows
        assert "__account_ids" not in report.columns
        raw_ids = {
            account_id for row in report.rows for account_id in row.values.get("__account_ids", "").split(",") if account_id
        }
        accounts = {
            str(account.id): account
            for account in database.session.execute(database.select(Accounts).where(Accounts.id.in_(raw_ids))).scalars()
        }
        assert raw_ids
        for row in report.rows:
            visible = row.values["account_ids"]
            row_ids = [account_id for account_id in row.values.get("__account_ids", "").split(",") if account_id]
            assert all(account_id not in visible for account_id in row_ids)
            for account_id in row_ids:
                account = accounts.get(account_id)
                if account is not None:
                    assert account.code in visible


def test_conciliaciones_muestran_referencias_legibles_sin_ids_internos(app, entorno_contable, authenticated_client):
    """La vista y exportación de conciliaciones muestran números documentales, no ULIDs."""
    del entorno_contable
    suffix = uuid4().hex[:6]
    with app.app_context():
        bank = Bank(name=f"Banco 2833 {suffix}")
        database.session.add(bank)
        database.session.flush()
        account = BankAccount(company="cacao", bank_id=bank.id, account_name=f"Cuenta 2833 {suffix}", currency="NIO")
        payment = PaymentEntry(
            company="cacao",
            payment_type="receive",
            docstatus=1,
            posting_date=date(2026, 5, 15),
            document_no=f"PAY-2833-{suffix}",
            currency="NIO",
            received_amount=Decimal("50"),
        )
        database.session.add_all([account, payment])
        database.session.flush()
        # El pago bancario sin partida vinculada alimenta el diagnóstico de
        # la matriz de conciliaciones (#2833).
        payment.bank_account_id = account.id
        transaction = BankTransaction(
            bank_account_id=account.id,
            posting_date=date(2026, 5, 15),
            deposit=Decimal("50"),
            withdrawal=Decimal("0"),
            reference_number=f"BANK-2833-{suffix}",
        )
        reconciliation = Reconciliation(company="cacao", recon_date=date(2026, 5, 15), recon_type="bank")
        database.session.add_all([transaction, reconciliation])
        database.session.flush()
        item = ReconciliationItem(
            reconciliation_id=reconciliation.id,
            reference_type="bank_transaction",
            reference_id=transaction.id,
            source_type="bank_transaction",
            source_id=transaction.id,
            target_type="payment_entry",
            target_id=payment.id,
            reconciliation_date=date(2026, 5, 15),
            amount=Decimal("50"),
            allocated_amount=Decimal("50"),
            status="reconciled",
            currency="NIO",
        )
        database.session.add(item)
        database.session.commit()
        internal_ids = {str(transaction.id), str(payment.id), str(reconciliation.id), str(item.id)}
        bank_label = transaction.reference_number
        payment_label = payment.document_no
        cleanup_ids = {
            "item": item.id,
            "reconciliation": reconciliation.id,
            "transaction": transaction.id,
            "payment": payment.id,
            "account": account.id,
            "bank": bank.id,
        }

    client = authenticated_client("admin")
    query = "company=cacao&accounting_period_from=P2026-05&accounting_period_to=P2026-05"
    try:
        response = client.get(f"/reports/reconciliations?{query}")
        assert response.status_code == 200
        html = response.get_data(as_text=True)
        assert bank_label in html
        assert payment_label in html
        assert all(internal_id not in html for internal_id in internal_ids)
        # El pago bancario sin partida vinculada genera un diagnóstico cuyo
        # estado se presenta traducido, no como código técnico (#2833).
        assert "Pago sin partida bancaria" in html
        assert "posting_without_bank_transaction" not in html

        csv_response = client.get(f"/reports/reconciliations?{query}&export=csv")
        assert csv_response.status_code == 200
        csv_body = csv_response.get_data(as_text=True)
        assert bank_label in csv_body
        assert payment_label in csv_body
        assert all(internal_id not in csv_body for internal_id in internal_ids)
        assert "Pago sin partida bancaria" in csv_body
    finally:
        with app.app_context():
            database.session.execute(database.delete(ReconciliationItem).where(ReconciliationItem.id == cleanup_ids["item"]))
            database.session.execute(database.delete(Reconciliation).where(Reconciliation.id == cleanup_ids["reconciliation"]))
            database.session.execute(database.delete(BankTransaction).where(BankTransaction.id == cleanup_ids["transaction"]))
            database.session.execute(database.delete(PaymentEntry).where(PaymentEntry.id == cleanup_ids["payment"]))
            database.session.execute(database.delete(BankAccount).where(BankAccount.id == cleanup_ids["account"]))
            database.session.execute(database.delete(Bank).where(Bank.id == cleanup_ids["bank"]))
            database.session.commit()


def test_aging_exporta_csv_sin_romperse_y_muestra_bucket_legible(app, entorno_contable, authenticated_client):
    """La migración de aging al framework debe permitir exportar sin romper (#2833).

    AgingReport no declara moneda de libro; el export accedía el atributo de
    forma directa y reventaba CSV/XLSX. Además, la columna bucket mostraba
    códigos técnicos crudos en lugar de etiquetas legibles.
    """
    del entorno_contable
    with app.app_context():
        _crear_factura_compra(app)

    client = authenticated_client("admin")
    response = client.get("/reports/aging?company=cacao&party_type=supplier&export=csv")
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "1,234.50" in body
    assert all(token not in body for token in ("0_30", "31_60", "61_90", "over_90"))
    assert any(label in body for label in ("0-30 días", "31-60 días", "61-90 días", "Más de 90 días", "Vencido"))

    xlsx_response = client.get("/reports/aging?company=cacao&party_type=supplier&export=xlsx")
    assert xlsx_response.status_code == 200
    assert xlsx_response.headers["Content-Type"].startswith("application/vnd.openxmlformats")


def test_format_cell_lee_tokens_tecnicos_y_tasas_de_reporte(app):
    """_format_cell traduce payment_type/bucket y formatea valuation_rate (#2833)."""
    from cacao_accounting.reportes.helpers import _format_cell

    with app.app_context():
        assert _format_cell("payment_type", "receive", "NIO") == "Cobro"
        assert _format_cell("payment_type", "pay", "NIO") == "Pago"
        assert _format_cell("payment_type", "statement", "NIO") == "Movimiento bancario"
        assert _format_cell("payment_type", "desconocido", "NIO") == "desconocido"
        assert _format_cell("document_type", "sales_debit_note", None) == "Nota de débito de venta"
        assert _format_cell("voucher_type", "purchase_debit_note", None) == "Nota de débito de compra"
        assert _format_cell("source_type", "journal_entry", None) == "Asiento contable"
        assert _format_cell("target_type", "purchase_return", None) == "Devolución de compra"
        assert _format_cell("document_type", "sales_return", None) == "Devolución de venta"
        assert _format_cell("bucket", "over_90", None) == "Más de 90 días"
        assert _format_cell("bucket", "overdue", None) == "Vencido"
        assert _format_cell("bucket", "0_7", None) == "0-7 días"
        assert _format_cell("bucket", "custom", None) == "custom"
        assert _format_cell("valuation_rate", Decimal("493.800000000"), "NIO") == "493.80"
