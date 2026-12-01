# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1517: el árbol documental acota profundidad, nodos y marcadores.

El recorrido es recursivo: la API no puede aceptar profundidades arbitrarias ni
emitir un marcador de truncamiento por cada referencia restante.
"""

from datetime import date
from decimal import Decimal

from cacao_accounting.database import (
    DocumentRelation,
    PaymentEntry,
    PaymentReference,
    SalesInvoice,
    SalesRequest,
    database,
)
from cacao_accounting.document_flow.tree import (
    MAX_DEPTH_LIMIT,
    build_document_flow_tree,
)


def _sales_request() -> SalesRequest:
    """Crea una solicitud de venta aprobada."""
    document = SalesRequest(company="cacao", posting_date=date(2026, 5, 10), docstatus=1, customer_name="Cliente")
    database.session.add(document)
    database.session.flush()
    return document


def _chain(length: int) -> str:
    """Crea una cadena de solicitudes enlazadas y devuelve la primera."""
    documents = [_sales_request() for _ in range(length)]
    for parent, child in zip(documents, documents[1:]):
        database.session.add(
            DocumentRelation(
                company="cacao",
                source_type="sales_request",
                source_id=parent.id,
                target_type="sales_request",
                target_id=child.id,
                qty=Decimal("1"),
                relation_type="reuse",
                status="active",
            )
        )
    database.session.commit()
    return documents[0].id


def _marker_count(nodes: list[dict[str, object]], marker: str) -> int:
    """Cuenta marcadores de truncamiento en todo el árbol."""
    total = 0
    for node in nodes:
        if node.get(marker):
            total += 1
        total += _marker_count(node.get("children") or [], marker)
    return total


def test_profundidad_excesiva_se_acota_sin_recursion_error(entorno_contable_aislado):
    """Una cadena mayor al límite recursivo devuelve el árbol truncado seguro."""
    app = entorno_contable_aislado.app
    with app.app_context():
        first = _chain(MAX_DEPTH_LIMIT + 15)

        tree = build_document_flow_tree("sales_request", first, direction="downstream", max_depth=5000, max_nodes=5000)

    assert tree["meta"]["max_depth"] == MAX_DEPTH_LIMIT
    assert tree["meta"]["node_count"] == MAX_DEPTH_LIMIT
    assert _marker_count(tree["downstream"], "max_depth_reached") == 1


def test_cantidad_de_nodos_se_acota_y_emite_un_solo_marcador(entorno_contable_aislado):
    """El límite de nodos corta el recorrido con un único marcador."""
    app = entorno_contable_aislado.app
    with app.app_context():
        first = _chain(40)

        tree = build_document_flow_tree("sales_request", first, direction="downstream", max_depth=5000, max_nodes=8)

    assert tree["meta"]["node_count"] == 8
    assert _marker_count(tree["downstream"], "max_nodes_reached") == 1
    assert tree["meta"]["max_nodes_reached"] is True


def test_referencias_de_pago_emiten_un_solo_marcador_al_limite(entorno_contable_aislado):
    """Un pago con muchas referencias no repite el marcador por cada una."""
    app = entorno_contable_aislado.app
    with app.app_context():
        payment = PaymentEntry(
            company="cacao",
            posting_date=date(2026, 5, 10),
            docstatus=1,
            document_no="PAY-1517",
            payment_type="receive",
            party_type="customer",
            party_name="Cliente",
            paid_amount=Decimal("500"),
        )
        database.session.add(payment)
        database.session.flush()
        for index in range(8):
            invoice = SalesInvoice(
                company="cacao",
                posting_date=date(2026, 5, 10),
                docstatus=1,
                document_type="sales_invoice",
                document_no=f"INV-1517-{index}",
                grand_total=Decimal("50"),
                customer_name="Cliente",
            )
            database.session.add(invoice)
            database.session.flush()
            database.session.add(
                PaymentReference(
                    payment_id=payment.id,
                    reference_type="sales_invoice",
                    reference_id=invoice.id,
                    reference_document_no=invoice.document_no,
                    company="cacao",
                    allocated_amount=Decimal("50"),
                )
            )
        database.session.commit()

        tree = build_document_flow_tree("payment_entry", payment.id, direction="downstream", max_nodes=1)

    assert tree["meta"]["node_count"] == 1
    assert tree["meta"]["max_nodes_reached"] is True
    assert _marker_count(tree["downstream"], "max_nodes_reached") == 1
    assert len(tree["downstream"]) == 2


def test_profundidad_cero_no_reporta_truncamiento_sin_relaciones(entorno_contable_aislado):
    """Sin documentos relacionados, el límite cero no inventa marcadores."""
    app = entorno_contable_aislado.app
    with app.app_context():
        standalone = _sales_request()
        parent = _sales_request()
        child = _sales_request()
        database.session.add(
            DocumentRelation(
                company="cacao",
                source_type="sales_request",
                source_id=parent.id,
                target_type="sales_request",
                target_id=child.id,
                qty=Decimal("1"),
                relation_type="reuse",
                status="active",
            )
        )
        database.session.commit()

        isolated = build_document_flow_tree("sales_request", standalone.id, direction="all", max_depth=0)
        with_related = build_document_flow_tree("sales_request", parent.id, direction="downstream", max_depth=0)

    assert isolated["upstream"] == []
    assert isolated["downstream"] == []
    assert isolated["meta"]["node_count"] == 0
    assert with_related["downstream"] == [{"max_depth_reached": True}]
