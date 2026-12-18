# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1914: el formulario de cuenta conserva tipos incluidos en el catálogo."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.database import Accounts, GLEntry, database


@pytest.fixture
def cuenta_variacion(app):
    """Crea una cuenta editable con el tipo de variación ya almacenado."""
    code = f"SV{uuid4().hex[:8].upper()}"
    with app.app_context():
        cuenta = Accounts(
            entity="cacao",
            code=code,
            name="Variación de liquidación",
            group=False,
            classification="expense",
            account_type="purchase_settlement_variance",
            active=True,
            enabled=True,
        )
        database.session.add(cuenta)
        database.session.commit()
        account_id = cuenta.id

    yield code, account_id

    with app.app_context():
        cuenta = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code=code)).scalar_one_or_none()
        if cuenta is not None:
            database.session.delete(cuenta)
            database.session.commit()


def test_variance_de_liquidacion_de_compra_se_conserva_al_editar(app, authenticated_client, cuenta_variacion):
    """La edición acepta y persiste el tipo de cuenta usado por el catálogo."""
    code, account_id = cuenta_variacion
    response = authenticated_client().post(
        f"/accounting/account/{account_id}/edit",
        data={
            "code": code,
            "name": "Variación revisada",
            "entidad": "cacao",
            "clasificacion": "expense",
            "account_type": "purchase_settlement_variance",
            "activo": "y",
        },
    )

    assert response.status_code == 302
    with app.app_context():
        cuenta = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code=code)).scalar_one()
        assert cuenta.name == "Variación revisada"
        assert cuenta.account_type == "purchase_settlement_variance"


@pytest.mark.parametrize("has_account_id", [True, False], ids=["linked-account", "legacy-account-code-only"])
def test_edicion_bloquea_cambio_de_tipo_con_movimientos_gl(app, authenticated_client, has_account_id):
    """A posted account cannot be reclassified into another reporting role."""
    code = f"HIST{uuid4().hex[:6].upper()}"
    voucher_id = uuid4().hex[:26].upper()
    with app.app_context():
        account = Accounts(
            entity="cacao",
            code=code,
            name="Gasto histórico",
            group=False,
            classification="expense",
            account_type="expense",
            active=True,
            enabled=True,
        )
        database.session.add(account)
        database.session.flush()
        account_id = str(account.id)
        database.session.add(
            GLEntry(
                posting_date=date(2026, 12, 1),
                company="cacao",
                account_id=account_id if has_account_id else None,
                account_code=code,
                debit=Decimal("10"),
                credit=Decimal("0"),
                voucher_type="test",
                voucher_id=voucher_id,
            )
        )
        database.session.commit()

    response = authenticated_client("admin").post(
        f"/accounting/account/{account_id}/edit",
        data={
            "code": code,
            "name": "Cambio no permitido",
            "entidad": "cacao",
            "clasificacion": "expense",
            "account_type": "asset",
            "activo": "y",
            "grupo": "",
            "padre": "",
        },
    )

    assert response.status_code == 200
    assert "No se puede cambiar el tipo de una cuenta con movimientos contables asociados." in response.get_data(as_text=True)
    with app.app_context():
        account = database.session.get(Accounts, account_id)
        assert account is not None
        assert account.name == "Gasto histórico"
        assert account.account_type == "expense"
        entry_filter = {"account_id": account_id} if has_account_id else {"account_code": code}
        assert database.session.query(GLEntry).filter_by(**entry_filter).count() == 1
