# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Método de prorrateo por cargo en el costo de importación."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from cacao_accounting.compras.services import _save_import_landed_cost_charge
from cacao_accounting.database import ImportLandedCost, ImportLandedCostCharge, database

FECHA = date(2026, 5, 15)


def _shipment() -> ImportLandedCost:
    """Expediente manual mínimo para registrar cargos."""
    shipment = ImportLandedCost(
        company="cacao",
        posting_date=FECHA,
        docstatus=0,
        allocation_method="by_value",
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
    )
    database.session.add(shipment)
    database.session.flush()
    return shipment


def _charge_data(**extra: str) -> dict[str, str]:
    """Cargo capitalizable mínimo con los campos del formulario."""
    return {
        "concept": "Flete",
        "amount": "10",
        "exchange_rate": "1",
        "charge_type": "charge",
        "accounting_treatment": "capitalizable_inventory_cost",
        **extra,
    }


def test_cargo_persiste_metodo_propio(entorno_contable_aislado):
    """Un cargo puede prorratearse por valor corriente aunque el embarque use otro método."""
    del entorno_contable_aislado
    shipment = _shipment()

    _save_import_landed_cost_charge(shipment, _charge_data(allocation_method="by_current_value"))

    charge = database.session.execute(select(ImportLandedCostCharge)).scalar_one()
    assert charge.allocation_method == "by_current_value"


def test_cargo_sin_metodo_hereda_el_del_embarque(entorno_contable_aislado):
    """Sin método propio el cargo queda a la decisión del método del embarque."""
    del entorno_contable_aislado
    shipment = _shipment()

    _save_import_landed_cost_charge(shipment, _charge_data())

    charge = database.session.execute(select(ImportLandedCostCharge)).scalar_one()
    assert charge.allocation_method is None


def test_cargo_rechaza_metodo_desconocido(entorno_contable_aislado):
    """Un método no soportado por el motor se rechaza antes de persistir."""
    del entorno_contable_aislado
    shipment = _shipment()

    with pytest.raises(ValueError):
        _save_import_landed_cost_charge(shipment, _charge_data(allocation_method="por_magia"))

    assert database.session.execute(select(ImportLandedCostCharge)).scalar_one_or_none() is None
