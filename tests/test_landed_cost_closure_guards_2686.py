# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes
"""#2686: guardas del servicio de cierre de facturación de cargos.

Cubren los rechazos exigidos por el plan aprobado que el recorrido feliz no alcanza:
expediente no aprobado, moneda funcional ausente o distinta, cargo sin base en moneda
funcional o convertible por tasa, tasa inválida, líneas de factura sin importe o tasa,
falta de cuenta de costo al ajustar unidades consumidas, closures con destino inconsistente
y precondiciones de anulación. Cada rechazo debe dejar el cierre en borrador y sin GL.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from test_import_landed_cost_invoice_flow_2686 import _flujo_cierre_contabilizado

from cacao_accounting.compras.landed_cost_closure import (
    _charge_invoice_closure_ids,
    _closure_invoice_ids,
    cancel_charge_closure,
    post_charge_closure,
    prepare_charge_closure,
)
from cacao_accounting.database import (
    CompanyDefaultAccount,
    GLEntry,
    ImportLandedCost,
    ImportLandedCostCharge,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    database,
)

CIERRE = date(2026, 5, 25)


def test_preparar_cierre_exige_expediente_aprobado(entorno_contable_aislado):
    """Un cargo cuyo expediente no está aprobado no admite preparar cierre."""
    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(env)
    with env.app.app_context():
        landed = database.session.get(ImportLandedCost, ids["landed_cost_id"])
        landed.docstatus = 0
        database.session.commit()
        with pytest.raises(ValueError, match="expediente de importación aprobado"):
            prepare_charge_closure(ids["charge_id"], CIERRE)
        with pytest.raises(ValueError, match="expediente de importación aprobado"):
            prepare_charge_closure("cargoinexistente", CIERRE)
        database.session.rollback()


def test_preparar_cierre_exige_moneda_funcional_del_expediente(entorno_contable_aislado):
    """El cierre solo opera contra la moneda funcional configurada de la compañía."""
    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(env)
    with env.app.app_context():
        landed = database.session.get(ImportLandedCost, ids["landed_cost_id"])
        landed.base_currency = "USD"
        database.session.commit()
        with pytest.raises(ValueError, match="moneda funcional"):
            prepare_charge_closure(ids["charge_id"], CIERRE)
        database.session.rollback()


def test_cierre_reconoce_estimado_crudo_en_moneda_funcional(entorno_contable_aislado):
    """Un cargo legado sin base_amount se reconoce con su importe de moneda funcional."""
    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(env)
    with env.app.app_context():
        charge = database.session.get(ImportLandedCostCharge, ids["charge_id"])
        charge.base_amount = None
        database.session.commit()
        closure = prepare_charge_closure(ids["charge_id"], CIERRE)
        assert closure.recognized_base_amount == Decimal("100")
        assert closure.invoiced_base_amount == Decimal("150")
        assert closure.adjustment_base_amount == Decimal("50")
        database.session.rollback()


def test_cierre_reconoce_importe_capitalizado_en_la_recepcion(entorno_contable_aislado):
    """El cierre parte del valor funcional conservado en las asignaciones de recepción."""
    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(env)
    with env.app.app_context():
        charge = database.session.get(ImportLandedCostCharge, ids["charge_id"])
        landed = database.session.get(ImportLandedCost, ids["landed_cost_id"])
        charge.base_amount = None
        landed.transaction_currency = "USD"
        landed.exchange_rate = Decimal("3")
        database.session.commit()
        closure = prepare_charge_closure(ids["charge_id"], CIERRE)
        assert closure.recognized_base_amount == Decimal("100")
        assert closure.adjustment_base_amount == Decimal("50")
        database.session.rollback()


def test_cierre_usa_tasa_historica_de_la_recepcion(entorno_contable_aislado):
    """La tasa inválida del estimado no altera el valor funcional ya capitalizado."""
    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(env)
    with env.app.app_context():
        charge = database.session.get(ImportLandedCostCharge, ids["charge_id"])
        landed = database.session.get(ImportLandedCost, ids["landed_cost_id"])
        charge.base_amount = None
        landed.transaction_currency = "USD"
        landed.exchange_rate = None
        database.session.commit()
        closure = prepare_charge_closure(ids["charge_id"], CIERRE)
        assert closure.recognized_base_amount == Decimal("100")
        assert closure.adjustment_base_amount == Decimal("50")
        database.session.rollback()


def test_cierre_rechaza_linea_de_factura_sin_importe_base(entorno_contable_aislado):
    """Una línea contabilizada sin importe base corrompe el snapshot y se rechaza."""
    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(env)
    with env.app.app_context():
        item = database.session.get(PurchaseInvoiceItem, ids["invoice_item_id"])
        item.base_amount = None
        database.session.commit()
        with pytest.raises(ValueError, match="moneda o tasa válida"):
            prepare_charge_closure(ids["charge_id"], CIERRE)
        database.session.rollback()


def test_cierre_rechaza_consumido_sin_cuenta_de_costo(entorno_contable_aislado):
    """Ajustar unidades ya consumidas sin cuenta de costo se rechaza sin efectos parciales."""
    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(env, sold_qty=Decimal("4"))
    with env.app.app_context():
        closure = prepare_charge_closure(ids["charge_id"], CIERRE)
        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        defaults.default_cogs = None
        defaults.default_expense = None
        database.session.commit()
        with pytest.raises(ValueError, match="cuenta de costo"):
            post_charge_closure(closure)
        assert closure.docstatus == 0
        assert database.session.execute(select(GLEntry).filter_by(voucher_id=closure.id)).scalars().all() == []
        database.session.rollback()


def test_snapshot_corrupto_no_produra_vinculos(entorno_contable_aislado):
    """Un snapshot ilegible o no-listo devuelve identidad vacía en lugar de propagar el error."""
    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(env)
    with env.app.app_context():
        closure = prepare_charge_closure(ids["charge_id"], CIERRE)
        assert _closure_invoice_ids(closure) == {ids["invoice_id"]}
        closure.invoice_lines_snapshot = "{no-es-json"
        assert _closure_invoice_ids(closure) == set()
        closure.invoice_lines_snapshot = '{"objeto": true}'
        assert _closure_invoice_ids(closure) == set()
        database.session.rollback()


def test_factura_sin_lineas_de_cargo_no_devuelve_cierres(entorno_contable_aislado):
    """Una factura que no referencia cargos no participa en la liquidación de cierres."""
    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(env)
    with env.app.app_context():
        plain = PurchaseInvoice(
            company="cacao",
            supplier_id=database.session.get(ImportLandedCost, ids["landed_cost_id"]).supplier_id,
            supplier_name="Otros",
            supplier_invoice_no="SIN-CARGO-2686",
            document_type="purchase_invoice",
            posting_date=date(2026, 5, 21),
            docstatus=1,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(plain)
        database.session.flush()
        database.session.add(
            PurchaseInvoiceItem(
                purchase_invoice_id=plain.id,
                item_code=ids["item_code"],
                qty=Decimal("1"),
                uom="UND",
                rate=Decimal("10"),
                amount=Decimal("10"),
                base_rate=Decimal("10"),
                base_amount=Decimal("10"),
            )
        )
        database.session.flush()
        assert _charge_invoice_closure_ids(plain.id) == []
        database.session.rollback()


def test_contabilizar_cierre_de_expediente_no_aprobado_se_rechaza(entorno_contable_aislado):
    """La contabilización solo procede mientras el expediente sigue aprobado."""
    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(env)
    with env.app.app_context():
        closure = prepare_charge_closure(ids["charge_id"], CIERRE)
        landed = database.session.get(ImportLandedCost, ids["landed_cost_id"])
        landed.docstatus = 0
        database.session.commit()
        with pytest.raises(ValueError, match="expediente aprobado de la misma compañía"):
            post_charge_closure(closure)
        database.session.rollback()


def test_contabilizar_cierre_con_moneda_incoherente_se_rechaza(entorno_contable_aislado):
    """Un cierre preparado con moneda distinta a la funcional no se contabiliza."""
    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(env)
    with env.app.app_context():
        closure = prepare_charge_closure(ids["charge_id"], CIERRE)
        closure.base_currency = "USD"
        database.session.flush()
        with pytest.raises(ValueError, match="moneda funcional de la compañía"):
            post_charge_closure(closure)
        database.session.rollback()


def test_anular_cierre_en_borrador_se_rechaza(entorno_contable_aislado):
    """Solo un cierre contabilizado admite anulación; el borrador permanece intacto."""
    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(env)
    with env.app.app_context():
        closure = prepare_charge_closure(ids["charge_id"], CIERRE)
        with pytest.raises(ValueError, match="Solo se puede anular un cierre contabilizado"):
            cancel_charge_closure(closure, reason="prueba", cancellation_date=CIERRE)
        database.session.rollback()
