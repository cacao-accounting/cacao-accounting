# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1804: solicitudes y cotizaciones pendientes no pueden editarse."""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from threading import Event, current_thread
from uuid import uuid4

import pytest
from conftest import _sembrar_entorno, _seed_worker_base_data
from sqlalchemy import inspect, select

from cacao_accounting import create_app
from cacao_accounting.approval_engine import ApprovalEngine
from cacao_accounting.config import configuracion
from cacao_accounting.database import (
    ApprovalMatrix,
    ApprovalRequest,
    CacaoConfig,
    PurchaseQuotation,
    PurchaseRequest,
    SupplierQuotation,
    User,
    database,
)

FECHA = date(2026, 5, 15)
CASOS = (
    (PurchaseRequest, "purchase_request", "/buying/purchase-request/{}/edit"),
    (PurchaseQuotation, "purchase_quotation", "/buying/request-for-quotation/{}/edit"),
    (SupplierQuotation, "supplier_quotation", "/buying/supplier-quotation/{}/edit"),
)


def _cliente(app):
    """Autentica al administrador de la aplicación aislada."""
    with app.app_context():
        admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        admin_id = str(inspect(admin).identity[0])
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = admin_id
        session["_fresh"] = True
    return client


def _race_database_uri(tmp_path: Path) -> str:
    """Usa el motor de la matriz cuando está habilitado; SQLite aislado en local."""
    configured = str(configuracion.get("SQLALCHEMY_DATABASE_URI", ""))
    if os.environ.get("CHECK_DATABASE", "").strip().lower() in {"1", "true", "yes", "on"} and not configured.startswith(
        "sqlite:"
    ):
        return configured
    return f"sqlite:///{tmp_path / 'approval-edit.sqlite'}"


@pytest.fixture
def approval_edit_app(tmp_path: Path, request):
    """App Cloud con el motor de prueba para competir con sesiones reales."""
    app = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": _race_database_uri(tmp_path),
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "SECRET_KEY": "test-approval-edit-secret",
            "MODO_ESCRITORIO": False,
        }
    )
    with app.app_context():
        database.create_all()
        _seed_worker_base_data(app)
        _sembrar_entorno(app, request, restaurar_libro_secundario=False)
    yield app
    with app.app_context():
        database.session.remove()
        database.engine.dispose()


def _seed_approval_document(app, model, doctype: str) -> tuple[str, str, int]:
    """Crea un borrador y la regla de aprobación real para su doctype."""
    with app.app_context():
        admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        config = database.session.execute(
            select(CacaoConfig).filter_by(key="approval_engine_enabled_cacao")
        ).scalar_one_or_none()
        if config is None:
            database.session.add(CacaoConfig(key="approval_engine_enabled_cacao", value="true"))
        else:
            config.value = "true"
        database.session.add(
            ApprovalMatrix(
                company_id="cacao",
                document_type=doctype,
                user_id=admin.id,
                min_amount=0,
                max_amount=None,
                approval_level=1,
                enabled=True,
            )
        )
        valores = {
            "company": "cacao",
            "posting_date": FECHA,
            "docstatus": 0,
            "document_no": f"RACE-1804-{uuid4().hex[:8]}",
            "remarks": "Original",
        }
        if model in {PurchaseRequest, PurchaseQuotation, SupplierQuotation}:
            valores.update(transaction_currency="NIO", base_currency="NIO")
        if model in {PurchaseQuotation, SupplierQuotation}:
            valores["exchange_rate"] = 1
        document = model(**valores)
        database.session.add(document)
        database.session.commit()
        return document.id, admin.id, int(getattr(document, "version", 1) or 1)


@pytest.mark.parametrize("model,doctype,path", CASOS)
@pytest.mark.parametrize("method", ["get", "post"])
def test_edicion_pendiente_devuelve_409_sin_mutar(entorno_contable_aislado, model, doctype, path, method):
    """GET y POST bloquean la edición antes de cambiar el documento pendiente."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:8]
    with app.app_context():
        admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        document = model(
            company="cacao",
            posting_date=FECHA,
            docstatus=0,
            document_no=f"PEND-1804-{suffix}",
            remarks="Original",
        )
        database.session.add(document)
        database.session.flush()
        database.session.add(
            ApprovalRequest(
                document_type=doctype,
                document_id=document.id,
                company_id="cacao",
                requested_by=admin.id,
                current_level=1,
                required_level=1,
                status="Pending Approval",
            )
        )
        database.session.commit()
        document_id = document.id

    client = _cliente(app)
    if method == "get":
        response = client.get(path.format(document_id))
    else:
        response = client.post(
            path.format(document_id),
            data={"company": "cacao", "posting_date": FECHA.isoformat(), "remarks": "No debe persistir"},
        )

    assert response.status_code == 409
    with app.app_context():
        persisted = database.session.get(model, document_id)
        assert persisted is not None
        assert persisted.remarks == "Original"
        assert persisted.docstatus == 0
