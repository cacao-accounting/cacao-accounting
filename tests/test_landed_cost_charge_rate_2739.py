# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2739: cada cargo del ILC conserva la tasa con la que se valoró."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from cacao_accounting.accounting_engine.document_builders import _charge_amount_at_rate
from cacao_accounting.compras.services import _save_import_landed_cost_charges
from cacao_accounting.database import ExchangeRate, ImportLandedCost, ImportLandedCostCharge, database

FECHA = date(2026, 5, 15)


def _ilc() -> ImportLandedCost:
    """Expediente en USD con moneda funcional NIO y tasa vigente 36 (#2782)."""
    database.session.add(ExchangeRate(origin="USD", destination="NIO", rate=Decimal("36"), date=FECHA))
    landed = ImportLandedCost(
        company="cacao",
        posting_date=FECHA,
        document_date=FECHA,
        docstatus=1,
        allocation_method="by_value",
        transaction_currency="USD",
        base_currency="NIO",
        exchange_rate=Decimal("36"),
    )
    database.session.add(landed)
    database.session.commit()
    return landed


def test_cargo_conserva_su_tasa_y_hereda_la_del_ilc(entorno_contable_aislado):
    """El flete a 37 usa 740 y el cargo sin tasa hereda 36 y usa 720."""
    app = entorno_contable_aislado.app
    landed = _ilc()
    with app.test_request_context(
        "/",
        method="POST",
        data={
            "charge_concept_0": "Flete",
            "charge_amount_0": "20",
            "charge_exchange_rate_0": "37",
            "charge_accounting_treatment_0": "capitalizable_inventory_cost",
            "charge_concept_1": "Seguro",
            "charge_amount_1": "20",
            "charge_accounting_treatment_1": "capitalizable_inventory_cost",
        },
    ):
        total = _save_import_landed_cost_charges(landed)

    charges = {
        charge.concept: charge
        for charge in database.session.execute(select(ImportLandedCostCharge).filter_by(import_landed_cost_id=landed.id))
        .scalars()
        .all()
    }
    assert total == Decimal("40.00")
    assert charges["Flete"].exchange_rate == Decimal("37.000000000")
    assert charges["Flete"].base_amount == Decimal("740.00")
    assert charges["Seguro"].exchange_rate == Decimal("36.000000000")
    assert charges["Seguro"].base_amount == Decimal("720.00")


def test_recepcion_expresa_el_cargo_con_su_tasa_propia():
    """Un cargo base 740 a tasa 37 se envía como 20,55555556 con tasa de recepción 36."""
    charge = ImportLandedCostCharge(amount=Decimal("20"), base_amount=Decimal("740"), exchange_rate=Decimal("37"))

    amount = _charge_amount_at_rate(charge, Decimal("36"))

    assert amount == Decimal("20.55555556")
    assert (amount * Decimal("36")).quantize(Decimal("0.01")) == Decimal("740.00")
