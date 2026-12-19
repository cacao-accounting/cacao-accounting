# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Regresiones transversales de hidratación documental (#2535)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import json
from html.parser import HTMLParser
import re
from types import SimpleNamespace

import pytest

from sqlalchemy import select

from cacao_accounting.database import (
    Party,
    PurchaseInvoice,
    PurchaseOrder,
    PurchaseReceipt,
    SalesInvoice,
    SalesOrder,
    SalesOrderItem,
    SalesRequest,
    SalesRequestItem,
    database,
)
from cacao_accounting.document_flow.service import DocumentFlowError, create_target_document
from cacao_accounting.document_flow.hydration import (
    prepare_derived_document,
    prepare_source_context,
)
from cacao_accounting.document_flow.payment import (
    PaymentReferenceCandidateRequest,
    PaymentReferenceValuationContext,
    payment_reference_candidates,
    prepare_payment_append_source_lines,
    prepare_payment_derived_document,
)

CONTRASENA = "AdminPass!123"


def _party(code: str) -> Party:
    """Recupera un tercero vigente en la sesión de la prueba."""
    return database.session.execute(select(Party).filter_by(code=code)).scalar_one()


def _login(client) -> None:
    """Autentica al administrador del escenario aislado."""
    response = client.post("/login", data={"usuario": "admin", "acceso": CONTRASENA}, follow_redirects=True)
    assert response.status_code == 200


def _payment_initial(html: str) -> dict:
    """Extrae el estado inicial de Alpine del formulario de pago."""
    marker = "paymentEntryForm({ initial: "
    start = html.index(marker) + len(marker)
    payload, _end = json.JSONDecoder().raw_decode(html[start:])
    return payload


def _posted_invoice(escenario, *, number: str, currency: str, total: Decimal, party) -> PurchaseInvoice:
    """Crea una factura de compra aprobada con tercero visible."""
    invoice = PurchaseInvoice(
        company="cacao",
        document_type="purchase_invoice",
        document_no=number,
        supplier_id=party.id,
        supplier_name=party.name,
        posting_date=date(2026, 5, 15),
        docstatus=1,
        transaction_currency=currency,
        base_currency="NIO",
        exchange_rate=Decimal("1") if currency == "NIO" else Decimal("36.5"),
        grand_total=total,
        outstanding_amount=total,
    )
    database.session.add(invoice)
    database.session.commit()
    return invoice


def test_payment_from_invoice_hydrates_party_name_and_currency(entorno_contable_aislado):
    """El pago derivado muestra el tercero por ID y nombre, no solo el identificador."""
    invoice = _posted_invoice(
        entorno_contable_aislado,
        number="PI-HYD-1",
        currency="NIO",
        total=Decimal("100.00"),
        party=_party("PRV001"),
    )
    client = entorno_contable_aislado.app.test_client()
    _login(client)

    response = client.get(f"/cash_management/payment/new?from_purchase_invoice={invoice.id}")

    assert response.status_code == 200
    initial = _payment_initial(response.get_data(as_text=True))
    assert initial["party_id"] == _party("PRV001").id
    assert initial["party_name"] == _party("PRV001").name
    assert initial["currency"] == "NIO"
    assert initial["paid_amount"] == "100.00"
    assert initial["lines"][0]["currency"] == "NIO"


def test_rejected_payment_from_invoice_preserves_the_submitted_draft(entorno_contable_aislado):
    """Un rechazo conserva fecha, referencia e importes introducidos en el formulario."""
    invoice = _posted_invoice(
        entorno_contable_aislado,
        number="PI-HYD-RETRY",
        currency="NIO",
        total=Decimal("100.00"),
        party=_party("PRV001"),
    )
    client = entorno_contable_aislado.app.test_client()
    _login(client)
    payload = {
        "company": "cacao",
        "party_id": invoice.supplier_id,
        "party_type": "supplier",
        "payment_type": "pay",
        "posting_date": "2026-05-20",
        "currency": "NIO",
        "paid_amount": "35.00",
        "external_reference": "RECIBO-35",
        "lines": [{"reference_type": "purchase_invoice", "reference_id": invoice.id, "allocated_amount": "35.00"}],
    }

    response = client.post(
        "/cash_management/payment/new",
        data={"from_purchase_invoice": invoice.id, "payment_payload": json.dumps(payload)},
    )

    assert response.status_code == 200
    initial = _payment_initial(response.get_data(as_text=True))
    assert initial["posting_date"] == "2026-05-20"
    assert initial["paid_amount"] == "35.00"
    assert initial["external_reference"] == "RECIBO-35"
    assert initial["lines"][0]["reference_id"] == invoice.id
    assert initial["lines"][0]["allocated_amount"] == "35.00"


def test_rejected_payment_without_payload_rehydrates_from_the_invoice(entorno_contable_aislado):
    """Un reenvío sin payload reconstruye el pago desde la factura de la URL."""
    invoice = _posted_invoice(
        entorno_contable_aislado,
        number="PI-HYD-EMPTY",
        currency="NIO",
        total=Decimal("100.00"),
        party=_party("PRV001"),
    )
    client = entorno_contable_aislado.app.test_client()
    _login(client)

    response = client.post(f"/cash_management/payment/new?from_purchase_invoice={invoice.id}", data={})

    assert response.status_code == 200
    initial = _payment_initial(response.get_data(as_text=True))
    assert initial["company"] == "cacao"
    assert initial["party_id"] == invoice.supplier_id
    assert initial["party_name"] == invoice.supplier_name
    assert initial["currency"] == "NIO"
    assert initial["paid_amount"] == "100.00"
    assert [line["reference_id"] for line in initial["lines"]] == [invoice.id]


def test_rejected_payment_without_payload_keeps_submitted_header_fields(entorno_contable_aislado):
    """La rehidratación conserva los campos que sí llegaron en el reenvío."""
    party = _party("PRV001")
    invoice = _posted_invoice(
        entorno_contable_aislado,
        number="PI-HYD-PARTIAL",
        currency="NIO",
        total=Decimal("100.00"),
        party=party,
    )
    client = entorno_contable_aislado.app.test_client()
    _login(client)

    response = client.post(
        f"/cash_management/payment/new?from_purchase_invoice={invoice.id}",
        data={
            "company": "cacao",
            "mode_of_payment": "transfer",
            "currency": "NIO",
            "party_type": "supplier",
            "party_id": party.id,
        },
    )

    assert response.status_code == 200
    initial = _payment_initial(response.get_data(as_text=True))
    assert initial["party_id"] == party.id
    assert initial["mode_of_payment"] == "transfer"
    assert initial["paid_amount"] == "100.00"
    assert [line["reference_id"] for line in initial["lines"]] == [invoice.id]


def test_payment_hydration_and_candidates_share_reference_projection(entorno_contable_aislado):
    """Los puntos de entrada devuelven el mismo saldo sin persistir un pago."""
    invoice = _posted_invoice(
        entorno_contable_aislado,
        number="PI-HYD-SHARED",
        currency="NIO",
        total=Decimal("100.00"),
        party=_party("PRV001"),
    )
    context = {
        "company": "cacao",
        "party_type": "supplier",
        "party_id": invoice.supplier_id,
        "payment_type": "pay",
        "currency": "NIO",
        "posting_date": "2026-05-20",
    }
    with pytest.raises(ValueError, match="proyector de referencias"):
        prepare_derived_document(
            "purchase_invoice",
            invoice.id,
            "payment_entry",
            company="cacao",
            posting_date=date(2026, 5, 20),
            payload=context,
        )
    derived = prepare_payment_derived_document(
        "purchase_invoice",
        invoice.id,
        company="cacao",
        posting_date=date(2026, 5, 20),
        payload=context,
    )
    appended = prepare_payment_append_source_lines(
        context,
        [{"source_type": "purchase_invoice", "source_id": invoice.id}],
        company="cacao",
    )
    candidates = payment_reference_candidates(
        PaymentReferenceCandidateRequest(
            company="cacao",
            party_type="supplier",
            party_id=invoice.supplier_id,
            source_types=["purchase_invoice"],
            valuation=PaymentReferenceValuationContext(
                payment_type="pay",
                currency="NIO",
                posting_date=date(2026, 5, 20),
            ),
        )
    )
    candidate = next(row for row in candidates if row["reference_id"] == invoice.id)

    assert derived["lines"] == appended["lines"] == [candidate]
    assert Decimal(candidate["pending_amount"]) == Decimal("100.00")
    assert not database.session.new
    assert not database.session.dirty


def test_payment_selector_serializes_quoted_party_name_safely(entorno_contable_aislado):
    """Una razón social con comillas se conserva como dato JSON en Smart Select."""
    party = _party("PRV001")
    party.fiscal_name = 'Proveedor "A" O\'Neil <Caja>'
    invoice = _posted_invoice(
        entorno_contable_aislado,
        number="PI-HYD-QUOTES",
        currency="NIO",
        total=Decimal("100.00"),
        party=party,
    )
    client = entorno_contable_aislado.app.test_client()
    _login(client)
    response = client.get(f"/cash_management/payment/new?from_purchase_invoice={invoice.id}")
    assert response.status_code == 200

    class AttributeCollector(HTMLParser):
        """Recoge el contexto Alpine del selector de tercero renderizado."""

        def __init__(self):
            super().__init__()
            self.contexts = []

        def handle_starttag(self, tag, attrs):
            context = dict(attrs).get("x-data", "")
            if tag == "div" and 'name: "party_id"' in context:
                self.contexts.append(context)

    parser = AttributeCollector()
    parser.feed(response.get_data(as_text=True))
    assert len(parser.contexts) == 1
    match = re.search(r"initialLabel:\s*(\"(?:\\.|[^\"\\])*\")", parser.contexts[0])
    assert match is not None
    assert json.loads(match.group(1)) == party.fiscal_name


def test_payment_from_mixed_currencies_converts_to_the_payment_currency(entorno_contable_aislado):
    """El total inicial no suma saldos nominales de monedas distintas."""
    first = _posted_invoice(
        entorno_contable_aislado,
        number="PI-HYD-NIO",
        currency="NIO",
        total=Decimal("100.00"),
        party=_party("PRV001"),
    )
    second = _posted_invoice(
        entorno_contable_aislado,
        number="PI-HYD-USD",
        currency="USD",
        total=Decimal("10.00"),
        party=_party("PRV001"),
    )
    client = entorno_contable_aislado.app.test_client()
    _login(client)

    response = client.get(f"/cash_management/payment/new?from_purchase_invoice={first.id}&from_purchase_invoice={second.id}")

    assert response.status_code == 200
    initial = _payment_initial(response.get_data(as_text=True))
    assert initial["currency"] == "NIO"
    assert initial["paid_amount"] == "465.00"
    assert initial["conversion_warnings"] == []


def test_payment_from_sales_return_reads_the_registry_source(entorno_contable_aislado):
    """La acción de reembolso desde devolución no abre un formulario vacío."""
    sales_return = SalesInvoice(
        company="cacao",
        document_type="sales_return",
        document_no="SR-HYD-1",
        customer_id=_party("CLI001").id,
        customer_name=_party("CLI001").name,
        posting_date=date(2026, 5, 15),
        docstatus=1,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        grand_total=Decimal("40.00"),
        outstanding_amount=Decimal("40.00"),
        is_return=True,
    )
    database.session.add(sales_return)
    database.session.commit()
    client = entorno_contable_aislado.app.test_client()
    _login(client)

    response = client.get(f"/cash_management/payment/new?from_sales_return={sales_return.id}")

    assert response.status_code == 200
    initial = _payment_initial(response.get_data(as_text=True))
    assert initial["company"] == "cacao"
    assert initial["party_id"] == _party("CLI001").id
    assert initial["party_name"] == _party("CLI001").name
    assert initial["payment_type"] == "pay"
    assert initial["lines"][0]["flow_source_type"] == "sales_return"


def test_purchase_receipt_return_loads_source_lines(entorno_contable_aislado):
    """La devolución de recepción conecta el grid con las líneas de la recepción."""
    order = PurchaseOrder(
        company="cacao",
        document_no="PO-HYD-1",
        supplier_id=_party("PRV001").id,
        supplier_name=_party("PRV001").name,
        posting_date=date(2026, 5, 10),
        docstatus=1,
        transaction_currency="NIO",
        base_currency="NIO",
    )
    database.session.add(order)
    database.session.flush()
    receipt = PurchaseReceipt(
        company="cacao",
        document_no="PR-HYD-1",
        purchase_order_id=order.id,
        supplier_id=_party("PRV001").id,
        supplier_name=_party("PRV001").name,
        posting_date=date(2026, 5, 15),
        docstatus=1,
        transaction_currency="NIO",
        base_currency="NIO",
    )
    database.session.add(receipt)
    database.session.commit()
    client = entorno_contable_aislado.app.test_client()
    _login(client)

    response = client.get(f"/buying/purchase-receipt/new?from_receipt={receipt.id}")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "source_type=purchase_receipt" in html
    assert "target_type=purchase_receipt" in html
    assert f"source_id={receipt.id}" in html
    assert f'name="from_receipt" value="{receipt.id}"' in html


def test_landed_cost_from_order_hydrates_header(entorno_contable_aislado):
    """El costo de importación refleja compañía, tercero y moneda de la orden."""
    order = PurchaseOrder(
        company="cacao",
        document_no="PO-HYD-LC",
        supplier_id=_party("PRV001").id,
        supplier_name=_party("PRV001").name,
        posting_date=date(2026, 5, 10),
        docstatus=1,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
    )
    database.session.add(order)
    database.session.commit()
    client = entorno_contable_aislado.app.test_client()
    _login(client)

    response = client.get(f"/buying/import-landed-cost/new?from_order={order.id}")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert '"transaction_currency": "NIO"' in html
    assert _party("PRV001").id in html
    assert "company=cacao" in html


def test_create_target_derives_context_and_copies_line_attributes(entorno_contable_aislado):
    """La API genérica hereda moneda/tercero y conserva bodega de la línea origen."""
    request = SalesRequest(
        company="cacao",
        document_no="SR-API-1",
        customer_id=_party("CLI001").id,
        customer_name=_party("CLI001").name,
        posting_date=date(2026, 5, 10),
        docstatus=1,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
    )
    database.session.add(request)
    database.session.flush()
    line = SalesRequestItem(
        sales_request_id=request.id,
        item_code="ART01",
        item_name="Artículo de prueba",
        description="Línea con bodega",
        qty=Decimal("2"),
        qty_in_base_uom=Decimal("2"),
        uom="UND",
        rate=Decimal("5"),
        amount=Decimal("10"),
        warehouse="BOD01",
    )
    database.session.add(line)
    database.session.commit()

    order = create_target_document(
        {
            "target_document_type": "sales_order",
            "company": "cacao",
            "posting_date": "2026-05-15",
            "lines": [
                {
                    "source_document_type": "sales_request",
                    "source_document_id": request.id,
                    "source_row_id": line.id,
                    "qty": "2",
                }
            ],
        },
        commit=False,
    )

    target = database.session.get(SalesOrder, order["target_id"])
    assert target.transaction_currency == "NIO"
    assert target.base_currency == "NIO"
    assert target.customer_id == _party("CLI001").id
    target_line = database.session.get(SalesOrderItem, order["lines"][0]["target_item_id"])
    assert target_line.warehouse == "BOD01"
    assert target_line.description == "Línea con bodega"
    assert target_line.amount == Decimal("10.00")


def test_create_target_rejects_mixed_currencies(entorno_contable_aislado):
    """No se puede construir un destino con orígenes de monedas incompatibles."""
    requests = []
    for index, currency in enumerate(("NIO", "USD"), start=1):
        source = SalesRequest(
            company="cacao",
            document_no=f"SR-API-MIX-{index}",
            customer_id=_party("CLI001").id,
            customer_name=_party("CLI001").name,
            posting_date=date(2026, 5, 10),
            docstatus=1,
            transaction_currency=currency,
            base_currency="NIO",
            exchange_rate=Decimal("1") if currency == "NIO" else Decimal("36.5"),
        )
        database.session.add(source)
        database.session.flush()
        line = SalesRequestItem(
            sales_request_id=source.id,
            item_code="ART01",
            item_name="Artículo de prueba",
            qty=Decimal("1"),
            qty_in_base_uom=Decimal("1"),
            uom="UND",
            rate=Decimal("5"),
            amount=Decimal("5"),
        )
        database.session.add(line)
        database.session.commit()
        requests.append((source, line))

    with pytest.raises(DocumentFlowError):
        create_target_document(
            {
                "target_document_type": "sales_order",
                "company": "cacao",
                "posting_date": "2026-05-15",
                "lines": [
                    {
                        "source_document_type": "sales_request",
                        "source_document_id": source.id,
                        "source_row_id": line.id,
                        "qty": "1",
                    }
                    for source, line in requests
                ],
            },
            commit=False,
        )


def test_landed_cost_proposal_uses_supplier_party(entorno_contable_aislado):
    """El contrato del destino clasifica landed cost como compra, no cliente."""
    supplier = _party("PRV001")
    invoice = _posted_invoice(
        entorno_contable_aislado,
        number="PI-HYD-LC-PARTY",
        currency="NIO",
        total=Decimal("200.00"),
        party=supplier,
    )

    proposal = prepare_derived_document(
        "purchase_invoice",
        invoice.id,
        "import_landed_cost",
        purpose="landed_cost",
        include_lines=False,
    )

    assert proposal["header"]["supplier_id"] == supplier.id
    assert proposal["header"]["supplier_name"] == supplier.name
    assert proposal["header"].get("customer_id") is None


def test_payment_rejects_mixed_pay_and_collect_profiles(entorno_contable_aislado):
    """No se mezclan orígenes que implican pagar y cobrar en el mismo pago."""
    party = Party(
        code="PRV-CLI-MIX",
        name="Tercero Mixto",
        is_customer=True,
        is_supplier=True,
    )
    database.session.add(party)
    database.session.commit()
    purchase = _posted_invoice(
        entorno_contable_aislado,
        number="PI-MIX-PROFILE",
        currency="NIO",
        total=Decimal("100.00"),
        party=party,
    )
    sale = SalesInvoice(
        company="cacao",
        document_type="sales_invoice",
        document_no="SI-MIX-PROFILE",
        customer_id=party.id,
        customer_name=party.name,
        posting_date=date(2026, 5, 15),
        docstatus=1,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        grand_total=Decimal("100.00"),
        outstanding_amount=Decimal("100.00"),
    )
    database.session.add(sale)
    database.session.commit()

    with pytest.raises(DocumentFlowError):
        prepare_source_context(
            "payment_entry",
            [
                {"source_type": "purchase_invoice", "source_id": purchase.id},
                {"source_type": "sales_invoice", "source_id": sale.id},
            ],
            company="cacao",
        )


def test_expense_prefill_from_voucher_copies_dimensions():
    """El gasto iniciado desde un vale conserva unidad de negocio y proyecto."""
    from cacao_accounting.bancos.routes import _prefill_expense_form_from_voucher

    formulario = SimpleNamespace(
        company=SimpleNamespace(data=None),
        petty_cash_id=SimpleNamespace(data=None),
        voucher_id=SimpleNamespace(data=None),
        beneficiary=SimpleNamespace(data=None),
        concept=SimpleNamespace(data=None),
        amount=SimpleNamespace(data=None),
        cost_center_code=SimpleNamespace(data=None),
        unit_code=SimpleNamespace(data=None),
        project_code=SimpleNamespace(data=None),
    )
    voucher = SimpleNamespace(
        id="voucher-1",
        company="cacao",
        petty_cash_id="fund-1",
        delivered_to="Beneficiario",
        concept="Gasto",
        amount=Decimal("15.00"),
        cost_center_code="CC-1",
        unit_code="UN-1",
        project_code="PR-1",
    )

    _prefill_expense_form_from_voucher(formulario, voucher)

    assert formulario.unit_code.data == "UN-1"
    assert formulario.project_code.data == "PR-1"


def test_every_payment_action_source_param_is_read_by_the_payment_form():
    """Contrato registry -> lector: no quedan botones de pago sin hidratación."""
    from cacao_accounting.bancos.services import PAYMENT_SOURCE_PARAMS
    from cacao_accounting.document_flow.registry import DOCUMENT_TYPES

    declared = {
        action.source_param
        for spec in DOCUMENT_TYPES.values()
        for action in getattr(spec, "create_actions", ())
        if action.enabled and action.endpoint == "bancos.bancos_pago_nuevo"
    }
    assert declared <= set(PAYMENT_SOURCE_PARAMS)


def test_unknown_payment_source_type_is_rejected():
    """Un origen no clasificado no se interpreta como cobro a cliente."""
    from cacao_accounting.document_flow.hydration import _payment_profile

    with pytest.raises(ValueError):
        _payment_profile("unknown_source")
