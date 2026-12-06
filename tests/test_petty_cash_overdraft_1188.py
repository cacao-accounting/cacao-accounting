# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1188: los sobregiros de caja chica requieren límite, motivo y autorización."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.bancos.services import PettyCashExpenseDetails, create_petty_cash_expense
from cacao_accounting.database import (
    Accounts,
    CostCenter,
    PettyCashAccount,
    PettyCashExpense,
    User,
    database,
)

FECHA = date(2026, 5, 15)


def _fondo(overdraft_limit: str = "50") -> str:
    cuenta = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="1101")).scalar_one()
    fondo = PettyCashAccount(
        company="cacao",
        account_id=cuenta.id,
        name=f"Caja sobregiro {uuid4().hex[:6]}",
        currency="NIO",
        float_amount=Decimal("100"),
        overdraft_limit=Decimal(overdraft_limit),
        is_default=False,
        is_active=True,
    )
    database.session.add(fondo)
    database.session.flush()
    return str(fondo.id)


def _crear(company: str, fondo_id: str, amount: str, *, reason: str | None, actor_id: str):
    return create_petty_cash_expense(
        company=company,
        petty_cash_id=fondo_id,
        expense_account_code="5201",
        concept="Gasto con sobregiro",
        amount=Decimal(amount),
        cost_center_code="CC-1188",
        details=PettyCashExpenseDetails(
            posted_date=FECHA,
            actor_id=actor_id,
            overdraft_reason=reason,
        ),
    )


@pytest.fixture
def entorno_sobregiro(entorno_contable_aislado):
    """Prepara el centro de costo y el administrador aprobador del escenario."""
    app = entorno_contable_aislado.app
    with app.app_context():
        database.session.add(CostCenter(entity="cacao", code="CC-1188", name="Centro sobregiro", active=True, enabled=True))
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        database.session.commit()
        yield app, str(admin.id)


def test_sobregiro_dentro_del_limite_persiste_motivo_y_autorizador(entorno_sobregiro):
    """40 sobre un límite de 50 se registra con la justificación y el aprobador."""
    app, admin_id = entorno_sobregiro
    with app.app_context():
        fondo_id = _fondo("50")
        gasto = _crear("cacao", fondo_id, "40", reason="Faltante de caja autorizado", actor_id=admin_id)
        assert gasto.overdraft_reason == "Faltante de caja autorizado"
        assert gasto.overdraft_authorized_by == admin_id


def test_sobregiro_en_el_limite_exacto_se_autoriza(entorno_sobregiro):
    """Un faltante igual al límite se acepta: el límite es inclusivo."""
    app, admin_id = entorno_sobregiro
    with app.app_context():
        fondo_id = _fondo("50")
        gasto = _crear("cacao", fondo_id, "50", reason="Faltante en el límite", actor_id=admin_id)
        assert gasto.overdraft_authorized_by == admin_id
        assert gasto.overdraft_reason == "Faltante en el límite"


def test_sobregiro_sin_limite_configurado_se_rechaza(entorno_sobregiro):
    """Un fondo sin límite de sobregiro no admite faltantes."""
    app, admin_id = entorno_sobregiro
    with app.app_context():
        fondo_id = _fondo("0")
        with pytest.raises(ValueError, match="límite de sobregiro"):
            _crear("cacao", fondo_id, "10", reason="Faltante", actor_id=admin_id)
        assert database.session.execute(database.select(PettyCashExpense)).scalars().all() == []


def test_sobregiro_sobre_el_limite_se_rechaza_sin_evidencia(entorno_sobregiro):
    """60 sobre un límite de 50 no crea el gasto."""
    app, admin_id = entorno_sobregiro
    with app.app_context():
        fondo_id = _fondo("50")
        with pytest.raises(ValueError, match="límite de sobregiro"):
            _crear("cacao", fondo_id, "60", reason="Faltante", actor_id=admin_id)
        assert database.session.execute(database.select(PettyCashExpense)).scalars().all() == []


def test_sobregiro_sin_justificacion_se_rechaza(entorno_sobregiro):
    """El motivo vacío no autoriza el sobregiro."""
    app, admin_id = entorno_sobregiro
    with app.app_context():
        fondo_id = _fondo("50")
        with pytest.raises(ValueError, match="justificación"):
            _crear("cacao", fondo_id, "10", reason="   ", actor_id=admin_id)


def test_sobregiro_sin_permiso_de_aprobacion_se_rechaza(entorno_sobregiro):
    """Un usuario sin permiso de aprobación de caja no puede autorizar."""
    app, _admin_id = entorno_sobregiro
    with app.app_context():
        fondo_id = _fondo("50")
        usuario = User(
            id=f"sin-permiso-{uuid4().hex[:6]}",
            user=f"sin-permiso-{uuid4().hex[:6]}",
            name="Sin permiso",
            password=b"unused",
            active=True,
        )
        database.session.add(usuario)
        database.session.commit()
        with pytest.raises(ValueError, match="autorización"):
            _crear("cacao", fondo_id, "10", reason="Faltante", actor_id=str(usuario.id))
