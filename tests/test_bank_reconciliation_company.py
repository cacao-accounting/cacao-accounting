# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2038: conciliación bancaria exige y selecciona compañía explícita."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.database import (
    Bank,
    BankAccount,
    BankTransaction,
    Book,
    PaymentEntry,
    Reconciliation,
    ReconciliationItem,
    User,
    UserCompanyAccess,
    database,
)


@pytest.fixture
def admin_con_dos_companias(app, reference_users):
    """Autoriza al admin de pruebas una segunda compañía operativa y limpia al final.

    #2303: en Cloud el administrador solo lee las compañías de su UCA y el panel
    de conciliación oferta únicamente compañías con libro contable configurado.
    """
    del reference_users
    book_code = "ALPHA-RECONCILIATION"
    with app.app_context():
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        admin_id = str(admin.id)
        existing = database.session.execute(
            database.select(UserCompanyAccess).filter_by(user_id=admin_id, company_code="alpha")
        ).scalar_one_or_none()
        added_access = existing is None
        if added_access:
            database.session.add(UserCompanyAccess(user_id=admin_id, company_code="alpha"))
        added_book = database.session.execute(database.select(Book).filter_by(code=book_code)).scalar_one_or_none() is None
        if added_book:
            database.session.add(
                Book(
                    code=book_code,
                    name="Libro Alpha",
                    entity="alpha",
                    currency="USD",
                    status="activo",
                    is_primary=True,
                )
            )
        database.session.commit()

    yield

    with app.app_context():
        if added_access:
            database.session.execute(
                database.delete(UserCompanyAccess).where(
                    UserCompanyAccess.user_id == admin_id,
                    UserCompanyAccess.company_code == "alpha",
                )
            )
        if added_book:
            database.session.execute(database.delete(Book).where(Book.code == book_code))
        database.session.commit()


def test_panel_muestra_selector_con_multiples_companias(app, reference_users, admin_con_dos_companias, authenticated_client):
    """Con más de una compañía el panel presenta el selector y oculta el POST."""
    del reference_users
    response = authenticated_client("admin").get("/cash_management/bank-reconciliation")

    assert response.status_code == 200
    cuerpo = response.get_data(as_text=True)
    assert 'id="reconciliation_company"' in cuerpo
    assert 'value="cacao"' in cuerpo
    assert 'value="alpha"' in cuerpo
    assert 'name="company" value=""' in cuerpo
    assert "Conciliar seleccionados" not in cuerpo
    assert "Seleccione una compañía para conciliar transacciones." in cuerpo


def test_seleccion_de_compania_conserva_el_hidden_y_habilita_el_post(app, reference_users, authenticated_client):
    """Al elegir una compañía autorizada el formulario queda listo para enviarse."""
    del reference_users
    response = authenticated_client("admin").get("/cash_management/bank-reconciliation?company=cacao")

    assert response.status_code == 200
    cuerpo = response.get_data(as_text=True)
    assert 'name="company" value="cacao"' in cuerpo
    assert "Conciliar seleccionados" in cuerpo


def test_flujo_completo_selecciona_compania_y_aplica_conciliacion(app, entorno_contable, authenticated_client):
    """El formulario multiempresa selecciona cacao, conserva el hidden y aplica el POST."""
    del entorno_contable
    suffix = uuid4().hex[:6]
    with app.app_context():
        banco = Bank(name=f"Banco flujo {suffix}")
        database.session.add(banco)
        database.session.flush()
        cuenta = BankAccount(
            company="cacao",
            bank_id=banco.id,
            account_name=f"Cuenta flujo {suffix}",
            account_no=f"F-{suffix}",
            currency="NIO",
            is_active=True,
        )
        database.session.add(cuenta)
        database.session.flush()
        transaccion = BankTransaction(
            identity_key=f"flow-{suffix}",
            bank_account_id=cuenta.id,
            posting_date=date(2026, 5, 15),
            deposit=Decimal("100"),
            withdrawal=Decimal("0"),
            description="Depósito de prueba",
            is_reconciled=False,
        )
        pago = PaymentEntry(
            company="cacao",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            payment_type="receive",
            bank_account_id=cuenta.id,
            currency="NIO",
            received_amount=Decimal("100"),
            base_received_amount=Decimal("100"),
        )
        database.session.add_all([transaccion, pago])
        database.session.commit()
        cuenta_id, banco_id = cuenta.id, banco.id
        transaccion_id, pago_id = transaccion.id, pago.id

    client = authenticated_client("admin")
    reconciliation_id = None
    try:
        seleccion = client.get("/cash_management/bank-reconciliation?company=cacao")
        assert seleccion.status_code == 200
        cuerpo = seleccion.get_data(as_text=True)
        assert 'name="company" value="cacao"' in cuerpo
        assert f'name="bank_transaction_id" value="{transaccion_id}"' in cuerpo
        assert f"payment_entry:{pago_id}" in cuerpo

        respuesta = client.post(
            "/cash_management/bank-reconciliation/apply",
            data={
                "company": "cacao",
                "reconciliation_date": "2026-05-15",
                "bank_transaction_id": transaccion_id,
                f"target_{transaccion_id}": f"payment_entry:{pago_id}",
                f"amount_{transaccion_id}": "100",
                f"difference_{transaccion_id}": "0",
            },
        )

        assert respuesta.status_code == 302
        assert "company=cacao" in respuesta.headers["Location"]
        with app.app_context():
            item = database.session.execute(
                database.select(ReconciliationItem).filter_by(source_id=transaccion_id)
            ).scalar_one()
            reconciliation = database.session.get(Reconciliation, item.reconciliation_id)
            assert reconciliation is not None
            assert reconciliation.company == "cacao"
            assert reconciliation.recon_date == date(2026, 5, 15)
            assert item.target_id == pago_id
            assert item.allocated_amount == Decimal("100.0000")
            assert database.session.get(BankTransaction, transaccion_id).is_reconciled is True
            reconciliation_id = item.reconciliation_id
    finally:
        with app.app_context():
            database.session.execute(database.delete(ReconciliationItem).where(ReconciliationItem.source_id == transaccion_id))
            if reconciliation_id is not None:
                database.session.execute(database.delete(Reconciliation).where(Reconciliation.id == reconciliation_id))
            database.session.execute(database.delete(BankTransaction).where(BankTransaction.id == transaccion_id))
            database.session.execute(database.delete(PaymentEntry).where(PaymentEntry.id == pago_id))
            database.session.execute(database.delete(BankAccount).where(BankAccount.id == cuenta_id))
            database.session.execute(database.delete(Bank).where(Bank.id == banco_id))
            database.session.commit()


def test_panel_de_cuenta_presenta_la_compania_de_la_cuenta(
    app, entorno_contable, admin_con_dos_companias, authenticated_client
):
    """La ruta por cuenta pasa las compañías y no rompe la plantilla compartida."""
    del entorno_contable
    sufijo = uuid4().hex[:6]
    with app.app_context():
        banco = Bank(name=f"Banco {sufijo}")
        database.session.add(banco)
        database.session.flush()
        cuenta = BankAccount(
            company="cacao",
            bank_id=banco.id,
            account_name="Cuenta conciliación",
            account_no=f"C-{sufijo}",
            currency="NIO",
            is_active=True,
        )
        database.session.add(cuenta)
        database.session.commit()
        cuenta_id, banco_id = cuenta.id, banco.id

    try:
        response = authenticated_client("admin").get(f"/cash_management/bank-reconciliation/{cuenta_id}")

        assert response.status_code == 200
        cuerpo = response.get_data(as_text=True)
        assert 'id="reconciliation_company"' in cuerpo
        assert '<option value="cacao" selected>' in cuerpo
        assert 'name="company" value="cacao"' in cuerpo
    finally:
        with app.app_context():
            database.session.execute(database.delete(BankAccount).where(BankAccount.id == cuenta_id))
            database.session.execute(database.delete(Bank).where(Bank.id == banco_id))
            database.session.commit()


def _crear_transaccion_de_compania(app, company: str, suffix: str) -> tuple[str, str, str]:
    """Crea un movimiento bancario aislado para probar el alcance de compañía."""
    with app.app_context():
        bank = Bank(name=f"Banco alcance {suffix}")
        database.session.add(bank)
        database.session.flush()
        account = BankAccount(
            company=company,
            bank_id=bank.id,
            account_name=f"Cuenta alcance {suffix}",
            account_no=f"SCOPE-{suffix}",
            currency="NIO",
            is_active=True,
        )
        database.session.add(account)
        database.session.flush()
        transaction = BankTransaction(
            identity_key=f"scope-{company}-{suffix}",
            bank_account_id=account.id,
            posting_date=date(2026, 5, 15),
            deposit=Decimal("25"),
            withdrawal=Decimal("0"),
            description=f"Movimiento {company} {suffix}",
            is_reconciled=False,
        )
        database.session.add(transaction)
        database.session.commit()
        return str(bank.id), str(account.id), str(transaction.id)


def _limpiar_transaccion_de_compania(app, ids: tuple[str, str, str], payment_id: str | None = None) -> None:
    """Elimina datos de prueba del movimiento de alcance."""
    bank_id, account_id, transaction_id = ids
    with app.app_context():
        reconciliation_ids = (
            database.session.execute(
                database.select(ReconciliationItem.reconciliation_id).where(ReconciliationItem.source_id == transaction_id)
            )
            .scalars()
            .all()
        )
        database.session.execute(database.delete(ReconciliationItem).where(ReconciliationItem.source_id == transaction_id))
        if reconciliation_ids:
            database.session.execute(database.delete(Reconciliation).where(Reconciliation.id.in_(reconciliation_ids)))
        database.session.execute(database.delete(BankTransaction).where(BankTransaction.id == transaction_id))
        if payment_id is not None:
            database.session.execute(database.delete(PaymentEntry).where(PaymentEntry.id == payment_id))
        database.session.execute(database.delete(BankAccount).where(BankAccount.id == account_id))
        database.session.execute(database.delete(Bank).where(Bank.id == bank_id))
        database.session.commit()


def test_panel_de_cacao_no_muestra_movimiento_de_alpha(app, reference_users, admin_con_dos_companias, authenticated_client):
    """Seleccionar cacao excluye movimientos cuyo banco pertenece a alpha."""
    del reference_users
    ids = _crear_transaccion_de_compania(app, "alpha", uuid4().hex[:8])
    try:
        response = authenticated_client("admin").get("/cash_management/bank-reconciliation?company=cacao")

        assert response.status_code == 200
        assert ids[2] not in response.get_data(as_text=True)
    finally:
        _limpiar_transaccion_de_compania(app, ids)


def test_post_no_concilia_transaccion_de_otra_compania(app, reference_users, admin_con_dos_companias, authenticated_client):
    """Enviar una transacción alpha declarando cacao se rechaza sin efectos."""
    del reference_users
    ids = _crear_transaccion_de_compania(app, "alpha", uuid4().hex[:8])
    transaction_id = ids[2]
    with app.app_context():
        payment = PaymentEntry(
            company="alpha",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            payment_type="receive",
            bank_account_id=ids[1],
            currency="NIO",
            received_amount=Decimal("25"),
            base_received_amount=Decimal("25"),
        )
        database.session.add(payment)
        database.session.commit()
        payment_id = str(payment.id)
    try:
        response = authenticated_client("admin").post(
            "/cash_management/bank-reconciliation/apply",
            data={
                "company": "cacao",
                "reconciliation_date": "2026-05-15",
                "bank_transaction_id": transaction_id,
                f"target_{transaction_id}": f"payment_entry:{payment_id}",
                f"amount_{transaction_id}": "25",
                f"difference_{transaction_id}": "0",
            },
        )

        assert response.status_code == 403
        with app.app_context():
            transaction = database.session.get(BankTransaction, transaction_id)
            assert transaction is not None
            assert transaction.is_reconciled is False
            assert transaction.payment_entry_id is None
            assert (
                database.session.execute(database.select(ReconciliationItem).filter_by(source_id=transaction_id))
                .scalars()
                .all()
                == []
            )
            assert database.session.execute(database.select(Reconciliation)).scalars().all() == []
    finally:
        _limpiar_transaccion_de_compania(app, ids, payment_id)


def test_compania_ajena_se_rechaza(app, reference_users, authenticated_client):
    """Un usuario de otra compañía no puede abrir el panel de cacao."""
    del reference_users
    response = authenticated_client("other_company").get("/cash_management/bank-reconciliation?company=cacao")

    assert response.status_code == 403
