# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2813 (O2C-020): consolidación de varias remisiones en una factura de venta.

El flujo previsto es abrir una factura en blanco, usar «Actualizar Elementos»
con origen Nota de Entrega, seleccionar varias remisiones aprobadas del mismo
cliente y aplicarlas en un único documento.
"""

from __future__ import annotations

import json
import re
from datetime import date
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import select

from cacao_accounting.database import (
    ARAPLedgerEntry,
    Accounts,
    CompanyDefaultAccount,
    DeliveryNote,
    DeliveryNoteItem,
    DocumentRelation,
    GLEntry,
    Party,
    SalesInvoice,
    SalesInvoiceItem,
    SalesMatchingConfig,
    StockBin,
    StockLedgerEntry,
    database,
)
from cacao_accounting.document_identifiers import ensure_default_naming_series_for_company
from test_document_flow_o2c_chain_2669 import (
    _authenticated_client,
    _line_fields,
    _pending_lines,
    _post_redirect,
    _prepare_configuration,
)


def _receive_stock(client, series_id: str, suffix: str) -> None:
    """Carga 5 unidades a costo 60 por la ruta HTTP real de entrada de stock."""
    receipt_id = _post_redirect(
        client,
        "/inventory/stock-entry/material-receipt/new",
        {
            "purpose": "material_receipt",
            "company": "cacao",
            "naming_series": series_id,
            "posting_date": "2026-05-15",
            "transaction_currency": "NIO",
            "to_warehouse": "BOD01",
            "remarks": f"O2C-2813-SEED-{suffix}",
            "item_code_0": "ART01",
            "qty_0": "5",
            "rate_0": "60",
            "uom_0": "UND",
            "target_warehouse_0": "BOD01",
        },
        "stock receipt",
    )
    assert client.post(f"/inventory/stock-entry/{receipt_id}/submit").status_code == 302


def _create_sales_order(client, series_id: str, customer_id: str, qty: str, suffix: str) -> str:
    """Crea y aprueba una orden de venta de ``qty`` unidades a 100."""
    order_id = _post_redirect(
        client,
        "/sales/sales-order/new",
        {
            "company": "cacao",
            "customer_id": customer_id,
            "posting_date": "2026-05-15",
            "naming_series": series_id,
            "transaction_currency": "NIO",
            "remarks": f"O2C-2813-SO-{suffix}",
            "item_code_0": "ART01",
            "item_name_0": "Artículo Comercial",
            "qty_0": qty,
            "rate_0": "100",
            "uom_0": "UND",
            "warehouse": "BOD01",
        },
        "sales order",
    )
    assert client.post(f"/sales/sales-order/{order_id}/submit").status_code == 302
    return order_id


def _create_delivery_note(client, order_id: str, customer_id: str, suffix: str) -> str:
    """Crea y aprueba la remisión volcando las líneas pendientes de la orden."""
    items = _pending_lines(client, "sales_order", "delivery_note", order_id)
    assert items, "la orden debe ofrecer líneas pendientes de entrega"
    payload: dict[str, object] = {
        "company": "cacao",
        "customer_id": customer_id,
        "posting_date": "2026-05-16",
        "from_order": order_id,
        "transaction_currency": "NIO",
        "remarks": f"O2C-2813-DN-{suffix}",
        "from_warehouse": "BOD01",
        "warehouse": "BOD01",
    }
    for index, item in enumerate(items):
        _line_fields(payload, index, item)
    delivery_id = _post_redirect(client, "/sales/delivery-note/new", payload, "delivery note")
    assert client.post(f"/sales/delivery-note/{delivery_id}/submit").status_code == 302
    return delivery_id


def _prepare_consolidation_scenario(environment) -> dict[str, object]:
    """Prepara 5 unidades compradas y dos pedidos/remisiones del mismo cliente."""
    app = environment.app
    app.config.update(MODO_ESCRITORIO=True, INTERNAL_CONTROLS_ENFORCE=True)
    with app.app_context():
        ensure_default_naming_series_for_company("cacao", ["stock_entry", "sales_order", "delivery_note", "sales_invoice"])
    suffix = uuid4().hex[:8].upper()
    series = _prepare_configuration(app)
    with app.app_context():
        cogs = database.session.execute(select(Accounts).filter_by(entity="cacao", code="5101")).scalar_one()
        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        defaults.default_cogs = cogs.id
        database.session.commit()
    client = _authenticated_client(app)
    _receive_stock(client, series["stock_entry"], suffix)
    with app.app_context():
        customer_id = str(database.session.execute(select(Party.id).filter_by(code="CLI001")).scalar_one())

    order_a = _create_sales_order(client, series["sales_order"], customer_id, "3", f"A{suffix}")
    order_b = _create_sales_order(client, series["sales_order"], customer_id, "2", f"B{suffix}")
    delivery_a = _create_delivery_note(client, order_a, customer_id, f"A{suffix}")
    delivery_b = _create_delivery_note(client, order_b, customer_id, f"B{suffix}")
    return {
        "app": app,
        "client": client,
        "series": series,
        "suffix": suffix,
        "customer_id": customer_id,
        "orders": (order_a, order_b),
        "deliveries": (delivery_a, delivery_b),
    }


def _source_documents(client, customer_id: str, *, source_type: str | None = "delivery_note"):
    """Consulta el selector de documentos origen con los filtros del formulario."""
    query = {
        "target_type": "sales_invoice",
        "company": "cacao",
        "party_type": "customer",
        "party_id": customer_id,
    }
    if source_type is not None:
        query["source_type"] = source_type
    return client.get("/api/document-flow/source-documents", query_string=query)


def _pending_lines_for_deliveries(client, delivery_ids: tuple[str, ...]):
    """Pide las líneas pendientes de facturar de varias remisiones en una sola llamada."""
    return client.get(
        "/api/document-flow/pending-lines",
        query_string=[
            ("source_type", "delivery_note"),
            ("target_type", "sales_invoice"),
            ("company", "cacao"),
            *[("source_id", delivery_id) for delivery_id in delivery_ids],
        ],
    )


def _create_invoice_from_pending(
    client,
    series: dict[str, str],
    customer_id: str,
    pending_items: list[dict],
    remarks: str,
    *,
    quantities_by_source: dict[str, str] | None = None,
):
    """Envía el formulario consolidado con las líneas de las remisiones seleccionadas."""
    payload: dict[str, object] = {
        "company": "cacao",
        "customer_id": customer_id,
        "posting_date": "2026-05-17",
        "naming_series": series["sales_invoice"],
        "transaction_currency": "NIO",
        "remarks": remarks,
        "document_type": "sales_invoice",
        "warehouse": "BOD01",
    }
    for index, item in enumerate(pending_items):
        _line_fields(payload, index, item)
        if quantities_by_source and item["source_id"] in quantities_by_source:
            payload[f"qty_{index}"] = quantities_by_source[item["source_id"]]
    return client.post("/sales/sales-invoice/new", data=payload, follow_redirects=True)


def _initial_header(html: str) -> dict[str, object]:
    """Extrae el encabezado inicial de transactionForm."""
    match = re.search(r'"initialHeader":\s*(\{[^}]*\})', html)
    assert match is not None
    return json.loads(match.group(1))


def _invoice_by_remarks(remarks: str) -> SalesInvoice:
    """Recupera la factura creada con la marca de la prueba."""
    invoice = database.session.execute(select(SalesInvoice).filter_by(remarks=remarks)).scalar_one_or_none()
    assert invoice is not None
    return invoice


def _seed_extra_delivery(
    customer_id: str,
    suffix: str,
    *,
    docstatus: int,
    number: str,
    qty: Decimal = Decimal("1"),
) -> str:
    """Crea una remisión adicional con una línea para probar filtros y rechazos."""
    delivery_id = f"DN2813{uuid4().hex[:14]}"
    delivery = DeliveryNote(
        id=delivery_id,
        company="cacao",
        customer_id=customer_id,
        customer_name="Cliente de prueba",
        document_no=number,
        posting_date=date(2026, 5, 16),
        docstatus=docstatus,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        remarks=f"O2C-2813-EXTRA-{suffix}",
    )
    item = DeliveryNoteItem(
        id=f"DNI2813{uuid4().hex[:13]}",
        delivery_note_id=delivery_id,
        item_code="ART01",
        item_name="Artículo Comercial",
        qty=qty,
        qty_in_base_uom=qty,
        uom="UND",
        rate=Decimal("100"),
        amount=qty * Decimal("100"),
        warehouse="BOD01",
    )
    database.session.add_all([delivery, item])
    database.session.flush()
    return delivery_id


def test_consolida_dos_remisiones_en_una_factura_y_contabiliza_una_vez(
    entorno_contable_sqlite_persistente,
):
    """Una factura en blanco toma dos remisiones y registra AR/ingreso/COGS una vez."""
    environment = entorno_contable_sqlite_persistente
    scenario = _prepare_consolidation_scenario(environment)
    app = scenario["app"]
    client = scenario["client"]
    series = scenario["series"]
    customer_id = scenario["customer_id"]
    order_a, order_b = scenario["orders"]
    delivery_a, delivery_b = scenario["deliveries"]

    # El selector filtra por compañía, cliente, tipo de documento y estado aprobado.
    response = _source_documents(client, customer_id)
    assert response.status_code == 200
    rows = response.get_json()["source_documents"]
    assert {row["source_id"] for row in rows} == {delivery_a, delivery_b}
    assert {row["source_type"] for row in rows} == {"delivery_note"}
    assert all(row["pending_lines"] == 1 for row in rows)

    # La hidratación trae la bodega de las líneas de la remisión.
    pending = _pending_lines_for_deliveries(client, (delivery_a, delivery_b))
    assert pending.status_code == 200
    pending_data = pending.get_json()
    assert pending_data["header"]["warehouse"] == "BOD01"
    assert len(pending_data["items"]) == 2
    items_by_source = {item["source_id"]: item for item in pending_data["items"]}
    assert set(items_by_source) == {delivery_a, delivery_b}
    assert Decimal(str(items_by_source[delivery_a]["qty"])) == Decimal("3")
    assert Decimal(str(items_by_source[delivery_b]["qty"])) == Decimal("2")
    assert all(item["item_code"] == "ART01" for item in pending_data["items"])

    derived = client.get(f"/sales/sales-invoice/new?from_note={delivery_a}")
    assert derived.status_code == 200
    assert _initial_header(derived.get_data(as_text=True))["warehouse"] == "BOD01"

    remarks = f"CONSOL-2813-{scenario['suffix']}"
    created = _create_invoice_from_pending(
        client,
        series,
        customer_id,
        pending_data["items"],
        remarks,
        quantities_by_source={delivery_a: "3", delivery_b: "2"},
    )
    body = created.get_data(as_text=True)
    assert "Factura de venta creada correctamente." in body

    with app.app_context():
        invoice = _invoice_by_remarks(remarks)
        invoice_id = str(invoice.id)
        assert invoice.docstatus == 0
        assert Decimal(str(invoice.total)) == Decimal("500")
        assert Decimal(str(invoice.grand_total)) == Decimal("500")
        invoice_items = (
            database.session.execute(select(SalesInvoiceItem).filter_by(sales_invoice_id=invoice_id)).scalars().all()
        )
        assert len(invoice_items) == 2
        assert {item.item_code for item in invoice_items} == {"ART01"}
        assert sum((Decimal(str(item.qty)) for item in invoice_items), Decimal("0")) == Decimal("5")
        assert all(item.warehouse == "BOD01" for item in invoice_items)

        relations = (
            database.session.execute(
                select(DocumentRelation).where(
                    DocumentRelation.target_type == "sales_invoice",
                    DocumentRelation.target_id == invoice_id,
                    DocumentRelation.status == "active",
                )
            )
            .scalars()
            .all()
        )
        assert len(relations) == 2
        assert {relation.source_type for relation in relations} == {"delivery_note"}
        assert {relation.source_id for relation in relations} == {delivery_a, delivery_b}
        relation_qty = {relation.source_id: Decimal(str(relation.qty)) for relation in relations}
        assert relation_qty == {delivery_a: Decimal("3"), delivery_b: Decimal("2")}
        assert {relation.target_item_id for relation in relations} == {item.id for item in invoice_items}

        order_relations = (
            database.session.execute(
                select(DocumentRelation).where(
                    DocumentRelation.source_type == "sales_order",
                    DocumentRelation.target_type == "delivery_note",
                    DocumentRelation.target_id.in_([delivery_a, delivery_b]),
                    DocumentRelation.status == "active",
                )
            )
            .scalars()
            .all()
        )
        assert {relation.source_id for relation in order_relations} == {order_a, order_b}

    submitted = client.post(f"/sales/sales-invoice/{invoice_id}/submit", follow_redirects=True)
    assert "Factura de venta aprobada y contabilizada." in submitted.get_data(as_text=True)

    with app.app_context():
        invoice = database.session.get(SalesInvoice, invoice_id)
        assert invoice is not None and invoice.docstatus == 1
        assert Decimal(str(invoice.total)) == Decimal("500")
        assert Decimal(str(invoice.grand_total)) == Decimal("500")
        assert Decimal(str(invoice.outstanding_amount)) == Decimal("500")
        assert ARAPLedgerEntry.document_balance("sales_invoice", invoice_id) == Decimal("500")
        opening_entries = (
            database.session.execute(
                select(ARAPLedgerEntry).where(
                    ARAPLedgerEntry.document_type == "sales_invoice",
                    ARAPLedgerEntry.document_id == invoice_id,
                    ARAPLedgerEntry.event_type == "opening",
                )
            )
            .scalars()
            .all()
        )
        assert len(opening_entries) == 1

        gl_entries = database.session.execute(select(GLEntry).where(GLEntry.voucher_id == invoice_id)).scalars().all()
        assert gl_entries
        for ledger_id in {entry.ledger_id for entry in gl_entries}:
            ledger_entries = [entry for entry in gl_entries if entry.ledger_id == ledger_id]
            assert sum((entry.debit for entry in ledger_entries if entry.account_code == "1105"), Decimal("0")) == Decimal(
                "500"
            )
            assert sum((entry.credit for entry in ledger_entries if entry.account_code == "4101"), Decimal("0")) == Decimal(
                "500"
            )
            assert sum((entry.debit for entry in ledger_entries if entry.account_code == "4101"), Decimal("0")) == Decimal("0")
            assert all(entry.account_code != "5101" for entry in ledger_entries)

        cogs_entries = (
            database.session.execute(
                select(GLEntry).where(
                    GLEntry.voucher_id.in_([delivery_a, delivery_b]),
                    GLEntry.account_code == "5101",
                )
            )
            .scalars()
            .all()
        )
        assert cogs_entries
        for ledger_id in {entry.ledger_id for entry in cogs_entries}:
            ledger_cogs = [entry for entry in cogs_entries if entry.ledger_id == ledger_id]
            assert sum((entry.debit for entry in ledger_cogs), Decimal("0")) == Decimal("300")
            assert sum((entry.credit for entry in ledger_cogs), Decimal("0")) == Decimal("0")

        stock_bin = database.session.execute(
            select(StockBin).filter_by(company="cacao", item_code="ART01", warehouse="BOD01")
        ).scalar_one()
        assert stock_bin.actual_qty == Decimal("0")
        delivery_sle = (
            database.session.execute(select(StockLedgerEntry).where(StockLedgerEntry.voucher_id.in_([delivery_a, delivery_b])))
            .scalars()
            .all()
        )
        assert {entry.voucher_id for entry in delivery_sle} == {delivery_a, delivery_b}
        assert sum((entry.qty_change for entry in delivery_sle), Decimal("0")) == Decimal("-5")
        assert (
            database.session.execute(select(StockLedgerEntry.id).where(StockLedgerEntry.voucher_id == invoice_id))
            .scalars()
            .all()
            == []
        )

    # Las remisiones ya facturadas no vuelven a ofrecerse ni a facturarse.
    remaining_rows = _source_documents(client, customer_id).get_json()["source_documents"]
    assert remaining_rows == []
    remaining_lines = _pending_lines_for_deliveries(client, (delivery_a, delivery_b)).get_json()["items"]
    assert remaining_lines == []


def test_facturacion_parcial_y_exclusion_de_documentos_no_elegibles(
    entorno_contable_sqlite_persistente,
):
    """El saldo parcial permanece; borradores, anuladas y otros clientes se excluyen."""
    environment = entorno_contable_sqlite_persistente
    scenario = _prepare_consolidation_scenario(environment)
    app = scenario["app"]
    client = scenario["client"]
    series = scenario["series"]
    suffix = scenario["suffix"]
    customer_id = scenario["customer_id"]
    delivery_a, delivery_b = scenario["deliveries"]

    with app.app_context():
        other_customer = Party(code=f"CLI-2813-{suffix}", name="Cliente Ajeno 2813", is_customer=True)
        database.session.add(other_customer)
        database.session.flush()
        _seed_extra_delivery(customer_id, suffix, docstatus=0, number=f"DN-BORRADOR-{suffix}")
        _seed_extra_delivery(customer_id, suffix, docstatus=2, number=f"DN-ANULADA-{suffix}")
        _seed_extra_delivery(str(other_customer.id), suffix, docstatus=1, number=f"DN-AJENA-{suffix}")
        database.session.commit()

    rows = _source_documents(client, customer_id).get_json()["source_documents"]
    assert {row["source_id"] for row in rows} == {delivery_a, delivery_b}
    rows_without_party_type = client.get(
        "/api/document-flow/source-documents",
        query_string={
            "target_type": "sales_invoice",
            "company": "cacao",
            "party_id": customer_id,
            "source_type": "delivery_note",
        },
    ).get_json()["source_documents"]
    assert {row["source_id"] for row in rows_without_party_type} == {delivery_a, delivery_b}

    pending = _pending_lines_for_deliveries(client, (delivery_a, delivery_b))
    assert pending.status_code == 200
    items = pending.get_json()["items"]
    assert len(items) == 2

    # Se factura parcialmente la primera remisión (2 de 3) y completa la segunda (2).
    first_remarks = f"PARCIAL-2813-A-{suffix}"
    first_created = _create_invoice_from_pending(
        client,
        series,
        customer_id,
        items,
        first_remarks,
        quantities_by_source={delivery_a: "2", delivery_b: "2"},
    )
    assert "Factura de venta creada correctamente." in first_created.get_data(as_text=True)
    with app.app_context():
        first_invoice = _invoice_by_remarks(first_remarks)
        assert Decimal(str(first_invoice.total)) == Decimal("400")

    first_submit = client.post(f"/sales/sales-invoice/{first_invoice.id}/submit", follow_redirects=True)
    assert "Factura de venta aprobada y contabilizada." in first_submit.get_data(as_text=True)

    # La remisión completa ya no aparece; la parcial conserva una unidad pendiente.
    remaining_rows = _source_documents(client, customer_id).get_json()["source_documents"]
    assert [row["source_id"] for row in remaining_rows] == [delivery_a]
    assert remaining_rows[0]["pending_lines"] == 1
    remaining_items = _pending_lines_for_deliveries(client, (delivery_a, delivery_b)).get_json()["items"]
    assert len(remaining_items) == 1
    assert remaining_items[0]["source_id"] == delivery_a
    assert Decimal(str(remaining_items[0]["qty"])) == Decimal("1")

    second_remarks = f"PARCIAL-2813-B-{suffix}"
    second_created = _create_invoice_from_pending(client, series, customer_id, remaining_items, second_remarks)
    assert "Factura de venta creada correctamente." in second_created.get_data(as_text=True)
    with app.app_context():
        second_invoice = _invoice_by_remarks(second_remarks)
        assert Decimal(str(second_invoice.total)) == Decimal("100")
        second_invoice_id = second_invoice.id

    second_submit = client.post(f"/sales/sales-invoice/{second_invoice_id}/submit", follow_redirects=True)
    assert "Factura de venta aprobada y contabilizada." in second_submit.get_data(as_text=True)
    with app.app_context():
        relations = (
            database.session.execute(
                select(DocumentRelation).where(
                    DocumentRelation.source_type == "delivery_note",
                    DocumentRelation.target_type == "sales_invoice",
                    DocumentRelation.target_id.in_([first_invoice.id, second_invoice_id]),
                    DocumentRelation.status == "active",
                )
            )
            .scalars()
            .all()
        )
        assert len(relations) == 3
        assert sum((Decimal(str(relation.qty)) for relation in relations), Decimal("0")) == Decimal("5")
        balance = sum(
            (
                ARAPLedgerEntry.document_balance("sales_invoice", invoice_id)
                for invoice_id in (first_invoice.id, second_invoice_id)
            ),
            Decimal("0"),
        )
        assert balance == Decimal("500")

    assert _source_documents(client, customer_id).get_json()["source_documents"] == []
    assert _pending_lines_for_deliveries(client, (delivery_a, delivery_b)).get_json()["items"] == []


def test_inicio_desde_remision_ofrece_selector_y_consolida_en_3way(
    entorno_contable_sqlite_persistente,
):
    """Desde una remisión se puede abrir el selector y facturar dos remisiones."""
    environment = entorno_contable_sqlite_persistente
    scenario = _prepare_consolidation_scenario(environment)
    app = scenario["app"]
    client = scenario["client"]
    series = scenario["series"]
    suffix = scenario["suffix"]
    customer_id = scenario["customer_id"]
    delivery_a, delivery_b = scenario["deliveries"]
    with app.app_context():
        database.session.add(SalesMatchingConfig(company="cacao", matching_type="3-way", require_sales_order=True))
        database.session.commit()

    derived = client.get(f"/sales/sales-invoice/new?from_note={delivery_a}")
    assert derived.status_code == 200
    html = derived.get_data(as_text=True)
    assert 'fetchSource("")' in html
    assert "loadSourceFromUrl(" in html

    pending = _pending_lines_for_deliveries(client, (delivery_a, delivery_b))
    assert pending.status_code == 200
    items = pending.get_json()["items"]
    assert len(items) == 2

    remarks = f"FROM-DN-2813-{suffix}"
    payload: dict[str, object] = {
        "company": "cacao",
        "customer_id": customer_id,
        "posting_date": "2026-05-17",
        "naming_series": series["sales_invoice"],
        "transaction_currency": "NIO",
        "remarks": remarks,
        "document_type": "sales_invoice",
        "warehouse": "BOD01",
        "from_note": delivery_a,
    }
    for index, item in enumerate(items):
        _line_fields(payload, index, item)
    created = client.post("/sales/sales-invoice/new", data=payload, follow_redirects=True)
    assert "Factura de venta creada correctamente." in created.get_data(as_text=True)

    with app.app_context():
        invoice = _invoice_by_remarks(remarks)
        invoice_id = str(invoice.id)
        assert invoice.delivery_note_id is None
        relations = (
            database.session.execute(
                select(DocumentRelation).where(
                    DocumentRelation.target_type == "sales_invoice",
                    DocumentRelation.target_id == invoice_id,
                    DocumentRelation.status == "active",
                )
            )
            .scalars()
            .all()
        )
        assert {relation.source_id for relation in relations} == {delivery_a, delivery_b}

    submitted = client.post(f"/sales/sales-invoice/{invoice_id}/submit", follow_redirects=True)
    assert "Factura de venta aprobada y contabilizada." in submitted.get_data(as_text=True)
    with app.app_context():
        invoice = database.session.get(SalesInvoice, invoice_id)
        assert invoice is not None and invoice.docstatus == 1
        assert Decimal(str(invoice.grand_total)) == Decimal("500")


def test_rechazos_de_consolidacion_son_atomicos(entorno_contable_sqlite_persistente):
    """Una sobrefacturación o mezcla de clientes no deja factura ni consume saldo."""
    environment = entorno_contable_sqlite_persistente
    scenario = _prepare_consolidation_scenario(environment)
    app = scenario["app"]
    client = scenario["client"]
    series = scenario["series"]
    suffix = scenario["suffix"]
    customer_id = scenario["customer_id"]
    delivery_a, delivery_b = scenario["deliveries"]

    pending = _pending_lines_for_deliveries(client, (delivery_a, delivery_b)).get_json()["items"]
    assert len(pending) == 2

    over_remarks = f"ATOMIC-OVER-{suffix}"
    over_response = _create_invoice_from_pending(
        client,
        series,
        customer_id,
        pending,
        over_remarks,
        quantities_by_source={delivery_a: "4", delivery_b: "2"},
    )
    assert "excede el pendiente disponible" in over_response.get_data(as_text=True)
    with app.app_context():
        assert database.session.execute(select(SalesInvoice).filter_by(remarks=over_remarks)).scalar_one_or_none() is None
        assert (
            database.session.execute(
                select(DocumentRelation.id).where(
                    DocumentRelation.target_type == "sales_invoice",
                    DocumentRelation.source_id.in_([delivery_a, delivery_b]),
                )
            )
            .scalars()
            .all()
            == []
        )
    assert len(_pending_lines_for_deliveries(client, (delivery_a, delivery_b)).get_json()["items"]) == 2

    # Un documento de otro cliente no puede consolidarse en la misma factura.
    with app.app_context():
        other_customer = Party(code=f"CLI-OTRO-{suffix}", name="Cliente Distinto 2813", is_customer=True)
        database.session.add(other_customer)
        database.session.flush()
        other_customer_id = str(other_customer.id)
        other_delivery = _seed_extra_delivery(other_customer_id, suffix, docstatus=1, number=f"DN-OTRO-{suffix}")
        database.session.commit()
    mixed_pending = _pending_lines_for_deliveries(client, (delivery_a, other_delivery))
    assert mixed_pending.status_code == 409
    assert mixed_pending.get_json() is None

    item_a = _pending_lines_for_deliveries(client, (delivery_a,)).get_json()["items"]
    item_other = _pending_lines_for_deliveries(client, (other_delivery,)).get_json()["items"]
    mixed_remarks = f"ATOMIC-MIXED-{suffix}"
    mixed_response = _create_invoice_from_pending(client, series, customer_id, item_a + item_other, mixed_remarks)
    assert "otro cliente" in mixed_response.get_data(as_text=True)
    with app.app_context():
        assert database.session.execute(select(SalesInvoice).filter_by(remarks=mixed_remarks)).scalar_one_or_none() is None
        assert (
            database.session.execute(
                select(DocumentRelation.id).where(
                    DocumentRelation.target_type == "sales_invoice",
                    DocumentRelation.source_id.in_([delivery_a, other_delivery]),
                )
            )
            .scalars()
            .all()
            == []
        )
    still_pending = _pending_lines_for_deliveries(client, (delivery_a, delivery_b)).get_json()["items"]
    assert len(still_pending) == 2
