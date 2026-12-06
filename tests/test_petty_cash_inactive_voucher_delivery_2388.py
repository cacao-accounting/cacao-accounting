# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2388: un fondo inactivo no permite entregar vales en borrador."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import inspect, select

from cacao_accounting.bancos.services import (
    create_petty_cash_voucher,
    set_petty_cash_voucher_status,
    toggle_petty_cash_active,
)
from cacao_accounting.database import GLEntry, PettyCashAccount, PettyCashVoucher, database

FECHA = date(2026, 11, 15)
LISTADO = "/cash_management/petty-cash-voucher/list"


def _fondo(entorno) -> str:
    """Crea un fondo de caja chica activo para el escenario aislado."""
    with entorno.app.app_context():
        fondo = PettyCashAccount(
            company="cacao",
            account_id=str(inspect(entorno.caja).identity[0]),
            name=f"Fondo 2388 {uuid4().hex[:8]}",
            currency="NIO",
            float_amount=Decimal("1000"),
            is_active=True,
        )
        database.session.add(fondo)
        database.session.commit()
        return fondo.id


def _vale(entorno, fondo_id: str) -> str:
    """Crea un vale en borrador con un fondo activo."""
    with entorno.app.app_context():
        vale = create_petty_cash_voucher(
            company="cacao",
            petty_cash_id=fondo_id,
            posted_date=FECHA,
            delivered_to="Cajero de prueba",
            concept="Compra de insumos",
            amount=Decimal("50"),
        )
        return vale.id


def _desactivar(entorno, fondo_id: str) -> None:
    """Desactiva el fondo sin modificar sus vales."""
    with entorno.app.app_context():
        fondo = database.session.get(PettyCashAccount, fondo_id)
        toggle_petty_cash_active(fondo)


def _cliente(entorno):
    """Autentica al administrador sobre la app aislada."""
    client = entorno.app.test_client()
    user_id = str(inspect(entorno.admin_user).identity[0])
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_fresh"] = True
    return client


def test_servicio_revalida_fondo_inactivo_al_entregar_borrador(entorno_contable_aislado):
    """La transición se rechaza en el servicio sin mutar estado ni evidencia."""
    app = entorno_contable_aislado.app
    fondo_id = _fondo(entorno_contable_aislado)
    vale_id = _vale(entorno_contable_aislado, fondo_id)
    _desactivar(entorno_contable_aislado, fondo_id)

    with app.app_context():
        vale = database.session.get(PettyCashVoucher, vale_id)
        with pytest.raises(ValueError, match="no esta activa"):
            set_petty_cash_voucher_status(vale, "entregado")
        database.session.expire_all()

        vale = database.session.get(PettyCashVoucher, vale_id)
        assert vale.voucher_status == "borrador"
        assert vale.docstatus == 0
        assert vale.delivered_on is None
        assert database.session.get(PettyCashAccount, fondo_id).is_active is False
        assert database.session.execute(select(GLEntry)).scalars().all() == []


def test_ruta_no_ofrece_ni_acepta_entrega_con_fondo_inactivo(entorno_contable_aislado):
    """La UI oculta Entregar y el POST conserva el borrador; reactivar lo permite."""
    app = entorno_contable_aislado.app
    fondo_id = _fondo(entorno_contable_aislado)
    vale_id = _vale(entorno_contable_aislado, fondo_id)
    _desactivar(entorno_contable_aislado, fondo_id)
    client = _cliente(entorno_contable_aislado)
    accion = f"/cash_management/petty-cash-voucher/{vale_id}/status"

    listado = client.get(LISTADO)
    assert listado.status_code == 200
    assert 'name="status" value="entregado"' not in listado.get_data(as_text=True)

    rechazo = client.post(accion, data={"status": "entregado"}, follow_redirects=True)
    assert rechazo.status_code == 200
    assert "no esta activa" in rechazo.get_data(as_text=True)
    with app.app_context():
        vale = database.session.get(PettyCashVoucher, vale_id)
        assert vale.voucher_status == "borrador"
        assert vale.docstatus == 0

    with app.app_context():
        toggle_petty_cash_active(database.session.get(PettyCashAccount, fondo_id))
    listado_reactivado = client.get(LISTADO)
    assert 'name="status" value="entregado"' in listado_reactivado.get_data(as_text=True)

    entrega = client.post(accion, data={"status": "entregado"})
    assert entrega.status_code == 302
    with app.app_context():
        vale = database.session.get(PettyCashVoucher, vale_id)
        assert vale.voucher_status == "entregado"
        assert vale.docstatus == 1
        assert vale.delivered_on is not None


def test_vale_entregado_antes_de_desactivar_se_puede_cancelar(entorno_contable_aislado):
    """La cancelación de una operación ya comprometida sigue permitida."""
    app = entorno_contable_aislado.app
    fondo_id = _fondo(entorno_contable_aislado)
    vale_id = _vale(entorno_contable_aislado, fondo_id)
    with app.app_context():
        set_petty_cash_voucher_status(database.session.get(PettyCashVoucher, vale_id), "entregado")
    _desactivar(entorno_contable_aislado, fondo_id)

    with app.app_context():
        vale = database.session.get(PettyCashVoucher, vale_id)
        set_petty_cash_voucher_status(vale, "cancelado")
        database.session.refresh(vale)
        assert vale.voucher_status == "cancelado"
        assert vale.docstatus == 2
        assert vale.delivered_on is not None
        assert database.session.get(PettyCashAccount, fondo_id).is_active is False


def test_fondo_inactivo_no_admite_vales_nuevos(entorno_contable_aislado):
    """La creación de nuevas operaciones permanece bloqueada."""
    fondo_id = _fondo(entorno_contable_aislado)
    _desactivar(entorno_contable_aislado, fondo_id)
    with entorno_contable_aislado.app.app_context():
        vales_antes = set(database.session.execute(select(PettyCashVoucher.id).filter_by(petty_cash_id=fondo_id)).scalars())
        with pytest.raises(ValueError, match="no esta activa"):
            create_petty_cash_voucher(
                company="cacao",
                petty_cash_id=fondo_id,
                posted_date=FECHA,
                delivered_to="Cajero de prueba",
                concept="Vale nuevo",
                amount=Decimal("10"),
            )
        vales_despues = set(database.session.execute(select(PettyCashVoucher.id).filter_by(petty_cash_id=fondo_id)).scalars())
        assert vales_despues == vales_antes
