# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William Jos�� Moreno Reyes

"""Paridad de maestros: servicios reutilizables sin HTTP (#2841)."""

from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy import select

from cacao_accounting.compras.services import create_supplier, update_supplier
from cacao_accounting.database import Party, User, database
from cacao_accounting.internal_control_service import audit_actor
from cacao_accounting.ventas.services import create_customer, update_customer


@pytest.fixture(autouse=True)
def authenticated_actor(app):
    """Ejecuta cada operación con una identidad real autorizada."""
    with app.app_context():
        user = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        with audit_actor(str(user.id), user.name):
            yield


def test_create_supplier_service_without_http(app):
    """Alta de proveedor como servicio, sin request ni CSRF."""
    name = f"Proveedor servicio {uuid4().hex[:8]}"
    with app.app_context():
        supplier = create_supplier(
            {"name": name, "company": "cacao", "is_active": "on"},
            selected_company="cacao",
        )
        database.session.commit()

        stored = database.session.execute(select(Party).filter_by(id=supplier.id)).scalar_one()
        assert stored.name == name
        assert stored.is_supplier is True
        assert stored.is_active is True
        assert stored.code


def test_update_supplier_service_without_http(app):
    """Edición de proveedor como servicio preserva identidad y actualiza datos."""
    name = f"Proveedor editar {uuid4().hex[:8]}"
    with app.app_context():
        supplier = create_supplier({"name": name, "company": "cacao", "is_active": "on"}, selected_company="cacao")
        database.session.commit()
        original_code = supplier.code

        update_supplier(supplier, {"name": f"{name} actualizado", "company": "cacao"})
        database.session.commit()

        stored = database.session.execute(select(Party).filter_by(id=supplier.id)).scalar_one()
        assert stored.name == f"{name} actualizado"
        assert stored.code == original_code
        assert stored.is_active is False


def test_create_customer_service_without_http(app):
    """Alta de cliente como servicio, sin request ni CSRF."""
    name = f"Cliente servicio {uuid4().hex[:8]}"
    with app.app_context():
        customer = create_customer(
            {"name": name, "company": "cacao", "is_active": "on", "fiscal_name": "Fiscal SA"},
            selected_company="cacao",
        )
        database.session.commit()

        stored = database.session.execute(select(Party).filter_by(id=customer.id)).scalar_one()
        assert stored.name == name
        assert stored.is_customer is True
        assert stored.fiscal_name == "Fiscal SA"
        assert stored.is_active is True


def test_update_customer_service_without_http(app):
    """Edición de cliente como servicio actualiza datos sin tocar código."""
    name = f"Cliente editar {uuid4().hex[:8]}"
    with app.app_context():
        customer = create_customer({"name": name, "company": "cacao", "is_active": "on"}, selected_company="cacao")
        database.session.commit()
        original_code = customer.code

        update_customer(customer, {"name": f"{name} actualizado", "company": "cacao", "fiscal_name": "Nuevo"})
        database.session.commit()

        stored = database.session.execute(select(Party).filter_by(id=customer.id)).scalar_one()
        assert stored.name == f"{name} actualizado"
        assert stored.fiscal_name == "Nuevo"
        assert stored.code == original_code
        assert stored.is_active is False
