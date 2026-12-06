# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1728: la cancelación con aprobación es fail-closed.

Con el motor habilitado, la anulación solo puede quedar pendiente si se
persistió una ``ApprovalRequest``. Sin regla aplicable o ante un error de
solicitud, el documento no se modifica ni se cancela directamente.
"""

from __future__ import annotations

import os
from datetime import date
from decimal import Decimal

from sqlalchemy import select

import pytest

from cacao_accounting.approval_engine import ApprovalEngine
from cacao_accounting.database import (
    ApprovalRequest,
    CacaoConfig,
    Party,
    PurchaseOrder,
    StockEntry,
    User,
    database,
)

FECHA = date(2026, 5, 20)
DESKTOP = os.environ.get("CACAO_ACCOUNTING_DESKTOP", "").strip().lower() in {"1", "true", "yes", "on"}


def _empresa(entorno) -> str:
    with entorno.app.app_context():
        return database.session.merge(entorno.company).code


def _habilitar_motor(app, company: str) -> None:
    with app.app_context():
        database.session.add(CacaoConfig(key=f"approval_engine_enabled_{company}", value="1"))
        database.session.commit()


def _stock_entry(app, company: str) -> str:
    with app.app_context():
        registro = StockEntry(
            company=company,
            purpose="material_receipt",
            posting_date=FECHA,
            docstatus=1,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(registro)
        database.session.commit()
        return registro.id


def _orden_compra(app, company: str) -> str:
    with app.app_context():
        proveedor = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
        orden = PurchaseOrder(
            company=company,
            posting_date=FECHA,
            docstatus=1,
            document_no="PO-1728",
            supplier_id=proveedor.id,
            supplier_name=proveedor.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(orden)
        database.session.commit()
        return orden.id


def _cliente(app):
    with app.app_context():
        admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        assert admin.active
    cliente = app.test_client()
    respuesta = cliente.post("/login", data={"usuario": "admin", "acceso": "AdminPass!123"})
    assert respuesta.status_code == 302
    return cliente


def _solicitudes(app, document_id: str) -> int:
    with app.app_context():
        return len(
            database.session.execute(select(ApprovalRequest).where(ApprovalRequest.document_id == document_id)).scalars().all()
        )


@pytest.mark.skipif(DESKTOP, reason="El motor de aprobación no se habilita en modo escritorio.")
def test_sin_regla_no_confirma_ni_cancela_stock_entry(entorno_contable_aislado):
    """El aviso de pendiente exige una solicitud persistida."""
    app = entorno_contable_aislado.app
    company = _empresa(entorno_contable_aislado)
    _habilitar_motor(app, company)
    entry_id = _stock_entry(app, company)

    respuesta = _cliente(app).post(
        f"/inventory/stock-entry/{entry_id}/cancel",
        data={"reason": "Auditoría"},
        follow_redirects=True,
    )

    cuerpo = respuesta.get_data(as_text=True)
    assert respuesta.status_code == 200
    assert "No existe una regla de aprobación aplicable" in cuerpo
    assert "Pendiente de Cancelación" not in cuerpo
    with app.app_context():
        assert database.session.get(StockEntry, entry_id).docstatus == 1
    assert _solicitudes(app, entry_id) == 0


@pytest.mark.skipif(DESKTOP, reason="El motor de aprobación no se habilita en modo escritorio.")
def test_sin_regla_no_cae_a_la_cancelacion_directa_en_compras(entorno_contable_aislado):
    """Un error de solicitud no debe saltar la aprobación configurada."""
    app = entorno_contable_aislado.app
    company = _empresa(entorno_contable_aislado)
    _habilitar_motor(app, company)
    order_id = _orden_compra(app, company)

    respuesta = _cliente(app).post(
        f"/buying/purchase-order/{order_id}/cancel",
        data={"reason": "Auditoría"},
        follow_redirects=True,
    )

    cuerpo = respuesta.get_data(as_text=True)
    assert respuesta.status_code == 200
    assert "No existe una regla de aprobación aplicable" in cuerpo
    with app.app_context():
        assert database.session.get(PurchaseOrder, order_id).docstatus == 1
    assert _solicitudes(app, order_id) == 0


@pytest.mark.skipif(DESKTOP, reason="El motor de aprobación no se habilita en modo escritorio.")
def test_un_error_de_solicitud_no_cancela_directamente(entorno_contable_aislado, monkeypatch):
    """Una excepción del motor tampoco habilita la anulación directa."""
    app = entorno_contable_aislado.app
    company = _empresa(entorno_contable_aislado)
    _habilitar_motor(app, company)
    entry_id = _stock_entry(app, company)

    def falla(_document, **_kwargs):
        raise ValueError("política de aprobación incompleta")

    monkeypatch.setattr(ApprovalEngine, "request_cancellation", falla)

    respuesta = _cliente(app).post(
        f"/inventory/stock-entry/{entry_id}/cancel",
        data={"reason": "Auditoría"},
        follow_redirects=True,
    )

    assert respuesta.status_code == 200
    assert "política de aprobación incompleta" in respuesta.get_data(as_text=True)
    with app.app_context():
        assert database.session.get(StockEntry, entry_id).docstatus == 1
    assert _solicitudes(app, entry_id) == 0


def test_motor_deshabilitado_conserva_la_cancelacion_directa(entorno_contable_aislado):
    """Sin motor habilitado la ruta sigue anulando directamente."""
    app = entorno_contable_aislado.app
    company = _empresa(entorno_contable_aislado)
    order_id = _orden_compra(app, company)

    respuesta = _cliente(app).post(
        f"/buying/purchase-order/{order_id}/cancel",
        data={"reason": "Auditoría"},
        follow_redirects=True,
    )

    assert respuesta.status_code == 200
    with app.app_context():
        assert database.session.get(PurchaseOrder, order_id).docstatus == 2
    assert _solicitudes(app, order_id) == 0
