# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1758: prorrateo por peso y volumen del costo de importación."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from unittest.mock import Mock
from uuid import uuid4

import pytest

from cacao_accounting.accounting_engine.common.context import ItemContext
from cacao_accounting.accounting_engine.document_builders import build_calculation_context
from cacao_accounting.accounting_engine.landed_cost.engine import LandedCostEngine
from cacao_accounting.compras.services import (
    _landed_cost_dimension,
    _save_import_landed_cost_charges,
    _save_import_landed_cost_items,
)
from cacao_accounting.contabilidad.posting_service import PostingError, _post_with_calculation_engine_payload
from cacao_accounting.database import (
    Accounts,
    ImportLandedCost,
    ImportLandedCostItem,
    Item,
    PurchaseOrder,
    PurchaseOrderItem,
    UOM,
    Warehouse,
    WarehouseCompanyAccount,
    database,
)


def _item(line_id: str, weight: str, volume: str = "0") -> ItemContext:
    """Construye una línea de inventario con dimensiones explícitas."""
    return ItemContext(
        line_id=line_id,
        item_id=line_id,
        description=line_id,
        quantity=Decimal("1"),
        unit_price=Decimal("10"),
        gross_amount=Decimal("10"),
        net_amount=Decimal("10"),
        weight=Decimal(weight),
        volume=Decimal(volume),
    )


def _allocated_costs_by_item(context, method: str) -> dict[str, Decimal]:
    """Calcula el total por ítem usando las dimensiones del contexto persistido."""
    result = LandedCostEngine().calculate(
        context.items,
        [],
        [{"amount": Decimal("100"), "concept": "Flete", "allocation_method": method}],
        allocation_method=method,
    )
    line_to_item = {item.line_id: item.item_id for item in context.items}
    return {line_to_item[allocation.item_line_id]: allocation.final_inventory_cost for allocation in result.allocations}


@pytest.mark.parametrize(
    ("method", "weights", "volumes", "expected_costs"),
    [
        ("by_weight", ("2", "3"), ("4", "1"), (Decimal("50"), Decimal("70"))),
        ("by_volume", ("2", "3"), ("1", "4"), (Decimal("30"), Decimal("90"))),
    ],
)
def test_el_motor_prorratea_por_peso_y_volumen(method, weights, volumes, expected_costs):
    """La distribución usa la dimensión correspondiente y conserva el total."""
    items = [_item("A", weights[0], volumes[0]), _item("B", weights[1], volumes[1])]
    result = LandedCostEngine().calculate(
        items,
        [],
        [{"amount": Decimal("100"), "concept": "Flete", "allocation_method": method}],
        allocation_method=method,
    )

    costos = {allocation.item_line_id: allocation.final_inventory_cost for allocation in result.allocations}
    assert (costos["A"], costos["B"]) == expected_costs
    assert sum(costos.values(), Decimal("0")) == Decimal("120")


def test_el_motor_rechaza_una_base_vacia():
    """Sin dimensión positiva no se elige una línea arbitraria."""
    with pytest.raises(ValueError, match="base positiva"):
        LandedCostEngine().calculate(
            [_item("A", "0"), _item("B", "0")],
            [],
            [{"amount": Decimal("100"), "concept": "Flete", "allocation_method": "by_weight"}],
            allocation_method="by_weight",
        )


@pytest.mark.parametrize("raw_value", ["NaN", "no-numérico"])
def test_dimension_invalida_se_rechaza_como_error_de_validacion(app, raw_value):
    """Entradas manipuladas no dejan escapar InvalidOperation ni valores no finitos."""
    with app.app_context():
        with pytest.raises(ValueError):
            _landed_cost_dimension({"weight": raw_value}, None, "weight")


@pytest.mark.usefixtures("entorno_contable")
@pytest.mark.parametrize("raw_amount", ["NaN", "Infinity", "no-numérico"])
def test_importe_invalido_de_cargo_se_rechaza(app, raw_amount):
    """Cargos manipulados no aceptan valores no finitos ni escapan como 500."""
    with app.app_context():
        document = _seed_landed_cost()
        with app.test_request_context(
            method="POST",
            data={"charge_concept_0": "Flete", "charge_amount_0": raw_amount},
        ):
            with pytest.raises(ValueError):
                _save_import_landed_cost_charges(document)


def _seed_landed_cost(item_codes: tuple[str, ...] = ()) -> ImportLandedCost:
    """Crea un documento borrador para probar la persistencia de dimensiones."""
    order = PurchaseOrder(
        company="cacao",
        document_no=f"PO-{uuid4().hex[:8]}",
        posting_date=date(2026, 5, 20),
        docstatus=1,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
    )
    database.session.add(order)
    database.session.flush()
    order_items = []
    for code in item_codes:
        order_item = PurchaseOrderItem(
            purchase_order_id=order.id,
            item_code=code,
            item_name=code,
            qty=Decimal("1"),
            qty_in_base_uom=Decimal("1"),
            uom="UND",
            rate=Decimal("10"),
            amount=Decimal("10"),
        )
        database.session.add(order_item)
        order_items.append(order_item)
    database.session.flush()
    documento = ImportLandedCost(
        purchase_order_id=order.id,
        company="cacao",
        posting_date=date(2026, 5, 20),
        document_type="import_landed_cost",
        allocation_method="by_weight",
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
    )
    database.session.add(documento)
    database.session.commit()
    documento._test_order_item_ids = tuple(str(order_item.id) for order_item in order_items)
    return documento


@pytest.mark.usefixtures("entorno_contable")
def test_rechaza_unidades_mixtas(app):
    """Peso o volumen con unidades distintas no producen una base ambigua."""
    with app.app_context():
        for code in ("U-KG", "U-LB"):
            exists = database.session.execute(database.select(UOM).filter_by(code=code)).scalar_one_or_none()
            if exists is None:
                database.session.add(UOM(code=code, name=code))
        for code in ("MIX-A", "MIX-B"):
            exists = database.session.execute(database.select(Item).filter_by(code=code)).scalar_one_or_none()
            if exists is None:
                database.session.add(Item(code=code, name=code, item_type="goods", is_stock_item=True, default_uom="UND"))
        database.session.commit()
        documento = _seed_landed_cost(("MIX-A", "MIX-B"))

        with app.test_request_context(
            method="POST",
            data={
                "item_source_type_0": "purchase_order",
                "item_source_id_0": documento.purchase_order_id,
                "item_source_item_id_0": documento._test_order_item_ids[0],
                "item_source_type_1": "purchase_order",
                "item_source_id_1": documento.purchase_order_id,
                "item_source_item_id_1": documento._test_order_item_ids[1],
                "item_item_code_0": "MIX-A",
                "item_qty_0": "1",
                "item_uom_0": "UND",
                "item_rate_0": "10",
                "item_weight_0": "1",
                "item_weight_uom_0": "U-KG",
                "item_weight_uom_1": "U-LB",
                "item_item_code_1": "MIX-B",
                "item_qty_1": "1",
                "item_uom_1": "UND",
                "item_rate_1": "10",
                "item_weight_1": "2",
            },
        ):
            with pytest.raises(ValueError, match="misma unidad de peso"):
                _save_import_landed_cost_items(documento)
            database.session.rollback()
        assert (
            not database.session.execute(database.select(ImportLandedCostItem).filter_by(import_landed_cost_id=documento.id))
            .scalars()
            .all()
        )


def test_error_del_motor_se_traduce_a_posting_error(monkeypatch):
    """Un fallo de base del motor no escapa como ValueError/500."""
    from cacao_accounting.accounting_engine import document_builders
    from cacao_accounting.accounting_engine.orchestrator import event_orchestrator

    monkeypatch.setattr(document_builders, "build_calculation_context", lambda _document: object())
    orchestrator = Mock()
    orchestrator.handle_event.side_effect = ValueError("No existe una base positiva")

    def create_orchestrator():
        """Provee el motor simulado que representa la falla de cálculo."""
        return orchestrator

    monkeypatch.setattr(event_orchestrator, "BusinessEventOrchestrator", create_orchestrator)

    with pytest.raises(PostingError, match="base positiva"):
        _post_with_calculation_engine_payload(object())


@pytest.mark.usefixtures("entorno_contable")
def test_el_builder_real_alimenta_dimensiones_y_prorratea_por_peso(app):
    """El contexto del documento real lleva el peso persistido y prorratea 40/60.

    La captura por línea usa el peso del formulario y, cuando falta, el default
    del catálogo. Revertir el builder a dimensiones cero debe romper esta prueba.
    """
    with app.app_context():
        suffix = uuid4().hex[:6].upper()
        explicit_code = f"WGT-A-{suffix}"
        catalog_code = f"WGT-B-{suffix}"
        warehouse_code = f"WGT-W-{suffix}"
        inventory = Accounts(
            entity="cacao",
            code=f"WGT-INV-{suffix}",
            name="Inventario",
            classification="asset",
            account_type="stock",
        )
        warehouse = Warehouse(code=warehouse_code, name="Bodega", company="cacao", is_active=True)
        database.session.add_all(
            [
                inventory,
                warehouse,
                Item(
                    code=explicit_code,
                    name="Artículo con peso de línea",
                    item_type="goods",
                    is_stock_item=True,
                    default_uom="UND",
                ),
                Item(
                    code=catalog_code,
                    name="Artículo con peso de catálogo",
                    item_type="goods",
                    is_stock_item=True,
                    default_uom="UND",
                    weight=Decimal("3"),
                    weight_uom="UND",
                    volume=Decimal("4"),
                    volume_uom="UND",
                ),
            ]
        )
        database.session.commit()
        database.session.add(
            WarehouseCompanyAccount(
                warehouse_code=warehouse_code,
                company="cacao",
                inventory_account_id=inventory.id,
                is_active=True,
            )
        )
        database.session.commit()
        documento = _seed_landed_cost((explicit_code, catalog_code))

        with app.test_request_context(
            method="POST",
            data={
                "item_source_type_0": "purchase_order",
                "item_source_id_0": documento.purchase_order_id,
                "item_source_item_id_0": documento._test_order_item_ids[0],
                "item_source_type_1": "purchase_order",
                "item_source_id_1": documento.purchase_order_id,
                "item_source_item_id_1": documento._test_order_item_ids[1],
                "item_item_code_0": explicit_code,
                "item_warehouse_0": warehouse_code,
                "item_qty_0": "1",
                "item_uom_0": "UND",
                "item_rate_0": "10",
                "item_weight_0": "2",
                "item_weight_uom_0": "UND",
                "item_volume_0": "1",
                "item_volume_uom_0": "UND",
                "item_item_code_1": catalog_code,
                "item_warehouse_1": warehouse_code,
                "item_qty_1": "1",
                "item_uom_1": "UND",
                "item_rate_1": "10",
                "item_weight_1": "",
                "item_weight_uom_1": "",
                "item_volume_1": "",
                "item_volume_uom_1": "",
            },
        ):
            _save_import_landed_cost_items(documento)
            database.session.commit()

        context = build_calculation_context(documento)
        assert context is not None
        weights = {item.item_id: item.weight for item in context.items}
        assert weights == {explicit_code: Decimal("2"), catalog_code: Decimal("3")}
        volumes = {item.item_id: item.volume for item in context.items}
        assert volumes == {explicit_code: Decimal("1"), catalog_code: Decimal("4")}

        persisted_lines = database.session.execute(
            database.select(ImportLandedCostItem).filter_by(import_landed_cost_id=documento.id)
        ).scalars()
        dimensions = {line.item_code: (line.weight, line.weight_uom, line.volume, line.volume_uom) for line in persisted_lines}
        assert dimensions == {
            explicit_code: (Decimal("2"), "UND", Decimal("1"), "UND"),
            catalog_code: (Decimal("3"), "UND", Decimal("4"), "UND"),
        }

        assert _allocated_costs_by_item(context, "by_weight") == {
            explicit_code: Decimal("50"),
            catalog_code: Decimal("70"),
        }
        assert _allocated_costs_by_item(context, "by_volume") == {
            explicit_code: Decimal("30"),
            catalog_code: Decimal("90"),
        }
