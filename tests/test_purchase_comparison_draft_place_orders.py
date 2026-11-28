# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1605: colocar órdenes desde un comparativo inválido no responde 500."""

from __future__ import annotations

from datetime import date

import pytest

from cacao_accounting.database import PurchaseOrder, PurchaseRequest, PurchaseRequestComparison, database

ESTADOS_INVALIDOS = ("draft", "pending_authorization", "used")


def _crear_comparativo(app, *, estado: str) -> tuple[str, str]:
    """Crea solicitud y comparativo con el estado indicado."""
    with app.app_context():
        solicitud = PurchaseRequest(company="cacao", posting_date=date(2026, 5, 15), docstatus=1, status="open")
        database.session.add(solicitud)
        database.session.flush()
        comparativo = PurchaseRequestComparison(
            company="cacao",
            purchase_request_id=solicitud.id,
            posting_date=date(2026, 5, 15),
            status=estado,
        )
        database.session.add(comparativo)
        database.session.commit()
        return comparativo.id, solicitud.id


def _limpiar(app, comparativo_id: str, solicitud_id: str) -> None:
    """Elimina el comparativo, sus órdenes y la solicitud de prueba."""
    with app.app_context():
        database.session.execute(
            database.delete(PurchaseOrder).where(PurchaseOrder.purchase_request_comparison_id == comparativo_id)
        )
        database.session.execute(
            database.delete(PurchaseRequestComparison).where(PurchaseRequestComparison.id == comparativo_id)
        )
        database.session.execute(database.delete(PurchaseRequest).where(PurchaseRequest.id == solicitud_id))
        database.session.commit()


@pytest.mark.parametrize("estado", ESTADOS_INVALIDOS)
def test_colocar_ordenes_desde_comparativo_invalido_no_falla(app, authenticated_client, entorno_contable, estado):
    """draft, pending_authorization y used responden 302 sin crear órdenes."""
    del entorno_contable
    comparativo_id, solicitud_id = _crear_comparativo(app, estado=estado)

    try:
        response = authenticated_client("admin").post(
            f"/buying/request-for-quotation/comparison/{comparativo_id}/place-purchase-orders"
        )

        assert response.status_code == 302
        with app.app_context():
            assert (
                database.session.execute(
                    database.select(PurchaseOrder).filter_by(purchase_request_comparison_id=comparativo_id)
                )
                .scalars()
                .all()
                == []
            )
            comparativo = database.session.get(PurchaseRequestComparison, comparativo_id)
            assert comparativo is not None
            assert comparativo.status == estado
    finally:
        _limpiar(app, comparativo_id, solicitud_id)


def test_colocar_ordenes_rechaza_reintento_sin_duplicar(app, authenticated_client, entorno_contable):
    """Una repetición cuando ya existen órdenes responde 302 y no duplica."""
    del entorno_contable
    comparativo_id, solicitud_id = _crear_comparativo(app, estado="finalized")

    try:
        with app.app_context():
            database.session.add(
                PurchaseOrder(
                    company="cacao",
                    posting_date=date(2026, 5, 15),
                    purchase_request_comparison_id=comparativo_id,
                )
            )
            database.session.commit()

        response = authenticated_client("admin").post(
            f"/buying/request-for-quotation/comparison/{comparativo_id}/place-purchase-orders"
        )

        assert response.status_code == 302
        with app.app_context():
            ordenes = (
                database.session.execute(
                    database.select(PurchaseOrder).filter_by(purchase_request_comparison_id=comparativo_id)
                )
                .scalars()
                .all()
            )
            assert len(ordenes) == 1
            comparativo = database.session.get(PurchaseRequestComparison, comparativo_id)
            assert comparativo is not None
            assert comparativo.status == "finalized"
    finally:
        _limpiar(app, comparativo_id, solicitud_id)
