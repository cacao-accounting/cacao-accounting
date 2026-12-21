# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1791: el alta de landed cost rechaza payloads inválidos sin dejar evidencia."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import inspect, select

from cacao_accounting.database import (
    Accounts,
    AuditTrail,
    Entity,
    ImportLandedCost,
    ImportLandedCostCharge,
    ImportLandedCostItem,
    Item,
    Party,
    PurchaseOrder,
    PurchaseOrderItem,
    UOM,
    User,
    database,
)


def _escenario(env, *, items: list[Item] | None = None):
    """Crea una orden aprobada y un cliente autenticado sobre SQLite aislada."""
    suffix = uuid4().hex[:6]
    with env.app.app_context():
        database.session.add_all(items or [])
        database.session.flush()
        supplier = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
        source_item_code = items[0].code if items else database.session.execute(select(Item.code)).scalars().first()
        order = PurchaseOrder(
            company="cacao",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            document_no=f"PO-1791-{suffix}",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(order)
        database.session.flush()
        order_item = PurchaseOrderItem(
            purchase_order_id=order.id,
            item_code=source_item_code,
            item_name="Artículo",
            qty=Decimal("1"),
            qty_in_base_uom=Decimal("1"),
            uom="UND",
            rate=Decimal("100"),
            amount=Decimal("100"),
        )
        database.session.add(order_item)
        database.session.commit()
        source = {
            "order_id": str(inspect(order).identity[0]),
            "order_item_id": str(inspect(order_item).identity[0]),
            "supplier_id": str(supplier.id),
        }
        admin_id = database.session.execute(select(User).filter_by(user="admin")).scalar_one().id
    client = env.app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = str(admin_id)
        session["_fresh"] = True
    return client, source, suffix


def _datos(source: dict[str, str], **overrides) -> dict[str, str]:
    """Payload mínimo válido con una línea y un cargo capitalizable."""
    data = {
        "company": "cacao",
        "currency": "NIO",
        "posting_date": "2026-05-15",
        "from_order": source["order_id"],
        "allocation_method": "by_value",
        "item_item_code_0": "ART-1791",
        "item_item_name_0": "Artículo",
        "item_qty_0": "1",
        "item_uom_0": "UND",
        "item_rate_0": "100",
        "item_source_type_0": "purchase_order",
        "item_source_id_0": source["order_id"],
        "item_source_item_id_0": source["order_item_id"],
        "charge_concept_0": "Flete",
        "charge_type_0": "charge",
        "charge_amount_0": "10",
        "charge_accounting_treatment_0": "capitalizable_inventory_cost",
        "charge_supplier_id_0": source["supplier_id"],
        "charge_support_reference_0": "SOPORTE-1791",
    }
    data.update(overrides)
    return data


def _articulo(code: str, **overrides) -> Item:
    """Construye un artículo de inventario comprable por defecto."""
    values = {
        "code": code,
        "name": code,
        "item_type": "goods",
        "is_stock_item": True,
        "is_purchase_item": True,
        "default_uom": "UND",
    }
    values.update(overrides)
    return Item(**values)


def _assert_sin_evidencia(env, order_id: str):
    """El rechazo no deja cabecera, líneas ni cargos confirmados."""
    with env.app.app_context():
        assert database.session.execute(select(ImportLandedCost).filter_by(purchase_order_id=order_id)).scalars().all() == []
        assert database.session.execute(select(ImportLandedCostItem)).scalars().all() == []
        assert database.session.execute(select(ImportLandedCostCharge)).scalars().all() == []
        assert database.session.execute(select(AuditTrail).filter_by(document_type="import_landed_cost")).scalars().all() == []


def test_cantidad_cero_devuelve_error_controlado(entorno_contable_aislado):
    """La CHECK de cantidad positiva se valida antes del flush."""
    env = entorno_contable_aislado
    client, source, _suffix = _escenario(env, items=[_articulo("ART-1791")])

    response = client.post("/buying/import-landed-cost/new", data=_datos(source, item_qty_0="0"))

    assert response.status_code == 200
    assert "La cantidad debe ser mayor que cero." in response.get_data(as_text=True)
    _assert_sin_evidencia(env, source["order_id"])


def test_articulo_inexistente_devuelve_error_controlado(entorno_contable_aislado):
    """Un código manipulado no llega a la restricción FK del modelo."""
    env = entorno_contable_aislado
    client, source, suffix = _escenario(env)
    missing = f"NO-EXISTE-{suffix}"

    response = client.post(
        "/buying/import-landed-cost/new",
        data=_datos(source, item_item_code_0=missing),
    )

    assert response.status_code == 200
    assert f"El item {missing} no existe." in response.get_data(as_text=True)
    _assert_sin_evidencia(env, source["order_id"])


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"is_purchase_item": False}, "NO-COMPRA-1791"),
        ({"is_stock_item": False}, "NO-STOCK-1791"),
        ({"is_active": False}, "INACTIVO-1791"),
    ],
)
def test_articulo_no_habilitado_devuelve_error_controlado(entorno_contable_aislado, overrides, code):
    """Solo artículos activos, comprables y de inventario capitalizan costos."""
    env = entorno_contable_aislado
    client, source, _suffix = _escenario(env, items=[_articulo(code, **overrides)])

    response = client.post(
        "/buying/import-landed-cost/new",
        data=_datos(source, item_item_code_0=code),
    )

    assert response.status_code == 200
    assert f"El item {code} no está habilitado para compra." in response.get_data(as_text=True)
    _assert_sin_evidencia(env, source["order_id"])


def test_cargo_cero_devuelve_error_controlado(entorno_contable_aislado):
    """Un cargo sin importe no crea un documento aparentemente válido."""
    env = entorno_contable_aislado
    client, source, _suffix = _escenario(env, items=[_articulo("ART-1791")])

    response = client.post(
        "/buying/import-landed-cost/new",
        data=_datos(source, charge_amount_0="0"),
    )

    assert response.status_code == 200
    assert "El monto debe ser mayor que cero." in response.get_data(as_text=True)
    _assert_sin_evidencia(env, source["order_id"])


def test_cuenta_de_cargo_inexistente_devuelve_error_controlado(entorno_contable_aislado):
    """La cuenta del cargo se valida antes de persistir la relación FK."""
    env = entorno_contable_aislado
    client, source, _suffix = _escenario(env, items=[_articulo("ART-1791")])

    response = client.post(
        "/buying/import-landed-cost/new",
        data=_datos(source, charge_account_id_0="CUENTA-INEXISTENTE"),
    )

    assert response.status_code == 200
    assert "La cuenta contable indicada no existe para la compañía." in response.get_data(as_text=True)
    _assert_sin_evidencia(env, source["order_id"])


def test_uom_desconocida_devuelve_error_controlado(entorno_contable_aislado):
    """Un código de UOM inexistente se rechaza antes de tocar la FK."""
    env = entorno_contable_aislado
    client, source, _suffix = _escenario(env, items=[_articulo("ART-1791")])

    response = client.post(
        "/buying/import-landed-cost/new",
        data=_datos(source, item_uom_0="UOM-NO-EXISTE"),
    )

    assert response.status_code == 200
    assert "La unidad de medida seleccionada no existe." in response.get_data(as_text=True)
    _assert_sin_evidencia(env, source["order_id"])


def test_uom_inactiva_devuelve_error_controlado(entorno_contable_aislado):
    """Una UOM existente pero inactiva no se persiste en la línea."""
    env = entorno_contable_aislado
    with env.app.app_context():
        database.session.add(UOM(code="UOM-INACTIVA", name="Inactiva", is_active=False))
        database.session.commit()
    client, source, _suffix = _escenario(env, items=[_articulo("ART-1791")])

    response = client.post(
        "/buying/import-landed-cost/new",
        data=_datos(source, item_uom_0="UOM-INACTIVA"),
    )

    assert response.status_code == 200
    assert "La unidad de medida seleccionada no está activa." in response.get_data(as_text=True)
    _assert_sin_evidencia(env, source["order_id"])


def test_uom_vacia_se_normaliza_a_none(entorno_contable_aislado):
    """La columna nullable acepta ausencia de UOM sin violar la FK."""
    env = entorno_contable_aislado
    client, source, _suffix = _escenario(env, items=[_articulo("ART-1791")])

    response = client.post(
        "/buying/import-landed-cost/new",
        data=_datos(source, item_uom_0=""),
    )

    assert response.status_code == 302
    with env.app.app_context():
        landed = database.session.execute(
            select(ImportLandedCost).filter_by(purchase_order_id=source["order_id"])
        ).scalar_one()
        item = database.session.execute(select(ImportLandedCostItem).filter_by(import_landed_cost_id=landed.id)).scalar_one()
        assert item.uom is None


def test_edicion_con_uom_invalida_conserva_el_borrador(entorno_contable_aislado):
    """El error de edición revierte líneas y cargos recreados sin perder el original."""
    env = entorno_contable_aislado
    client, source, _suffix = _escenario(env, items=[_articulo("ART-1791")])
    creado = client.post("/buying/import-landed-cost/new", data=_datos(source))
    assert creado.status_code == 302

    with env.app.app_context():
        landed = database.session.execute(
            select(ImportLandedCost).filter_by(purchase_order_id=source["order_id"])
        ).scalar_one()
        landed_id = landed.id
        version = landed.version

    response = client.post(
        f"/buying/import-landed-cost/{landed_id}/edit",
        data=_datos(
            source,
            version=str(version),
            item_uom_0="UOM-NO-EXISTE",
            charge_amount_0="15",
        ),
    )

    assert response.status_code == 200
    assert "La unidad de medida seleccionada no existe." in response.get_data(as_text=True)
    with env.app.app_context():
        documento = database.session.get(ImportLandedCost, landed_id)
        assert documento is not None
        lineas = (
            database.session.execute(select(ImportLandedCostItem).filter_by(import_landed_cost_id=landed_id)).scalars().all()
        )
        cargos = (
            database.session.execute(select(ImportLandedCostCharge).filter_by(import_landed_cost_id=landed_id)).scalars().all()
        )
        assert [(linea.uom, linea.amount) for linea in lineas] == [("UND", Decimal("100"))]
        assert [(cargo.concept, cargo.amount) for cargo in cargos] == [("Flete", Decimal("10"))]


def test_cuenta_de_cargo_de_otra_compania_devuelve_error_controlado(entorno_contable_aislado):
    """Una cuenta existente fuera de la compañía también se rechaza."""
    env = entorno_contable_aislado
    suffix = uuid4().hex[:6]
    other_company = Entity(
        code=f"O{suffix}",
        name=f"Otra {suffix}",
        company_name=f"Otra {suffix} SA",
        tax_id=f"T-{suffix}",
        currency="NIO",
        enabled=True,
    )
    other_account = Accounts(
        entity=other_company.code,
        code=f"A{suffix}",
        name="Cuenta ajena",
        classification="expense",
        account_type="expense",
    )
    with env.app.app_context():
        database.session.add(other_company)
        database.session.flush()
        database.session.add(other_account)
        database.session.commit()
        other_account_id = other_account.id
    client, source, _suffix = _escenario(env, items=[_articulo("ART-1791")])

    response = client.post(
        "/buying/import-landed-cost/new",
        data=_datos(source, charge_account_id_0=other_account_id),
    )

    assert response.status_code == 200
    assert "La cuenta contable indicada no existe para la compañía." in response.get_data(as_text=True)
    _assert_sin_evidencia(env, source["order_id"])


def test_cargo_rechazado_conserva_los_valores_digitados(entorno_contable_aislado):
    """#2733: el rechazo por falta de tratamiento no borra la línea de cargo."""
    env = entorno_contable_aislado
    client, source, _suffix = _escenario(env, items=[_articulo("ART-1791")])

    response = client.post(
        "/buying/import-landed-cost/new",
        data=_datos(source, charge_accounting_treatment_0=""),
    )

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "Seleccione el tratamiento contable del cargo de importación." in html
    assert 'name="charge_concept_0" value="Flete"' in html
    assert 'name="charge_amount_0" value="10"' in html
    assert 'name="charge_support_reference_0" value="SOPORTE-1791"' in html
    assert f'initialValue: "{source["supplier_id"]}"' in html
    _assert_sin_evidencia(env, source["order_id"])
