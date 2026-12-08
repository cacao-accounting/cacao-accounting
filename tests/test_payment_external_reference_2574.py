# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Versioned external references for approved payment entries (#2574)."""

from __future__ import annotations

import json

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from flask import Flask
from flask.testing import FlaskClient

from cacao_accounting.database import (
    ARAPLedgerEntry,
    Entity,
    GLEntry,
    Modules,
    PaymentEntry,
    PaymentExternalReference,
    PaymentReference,
    ReconciliationItem,
    Roles,
    RolesAccess,
    RolesUser,
    User,
    UserCompanyAccess,
    database,
)
from cacao_accounting.bancos.services import (
    add_approved_payment_external_reference,
    latest_payment_external_reference,
    list_payment_external_reference_versions,
    set_initial_payment_external_reference,
)
from cacao_accounting.bancos.external_reference_service import record_initial_payment_external_reference
from cacao_accounting.database import (
    Accounts,
    Bank,
    BankAccount,
    BankTransaction,
    ExternalCounter,
    NamingSeries,
    Party,
    Sequence,
    SeriesSequenceMap,
)


def _create_payment(company: str, *, approved: bool) -> PaymentEntry:
    """Create a minimal synthetic payment without posting accounting entries."""
    payment = PaymentEntry(
        company=company,
        document_no=f"PAY-2574-{uuid4().hex[:8]}",
        payment_type="pay",
        posting_date=date(2026, 12, 1),
        paid_amount=Decimal("125"),
        received_amount=Decimal("125"),
        currency="NIO",
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        docstatus=1 if approved else 0,
    )
    database.session.add(payment)
    database.session.flush()
    return payment


def test_service_preserves_initial_value_and_appends_approved_correction(app: Flask, entorno_contable) -> None:
    """Missing values do nothing; later corrections preserve prior authorship."""
    del entorno_contable
    with app.app_context():
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        payment = _create_payment("cacao", approved=False)
        assert set_initial_payment_external_reference(payment, None, None) is None
        assert latest_payment_external_reference(payment.id) is None

        initial = set_initial_payment_external_reference(payment, "BANK-001", str(admin.id))
        assert initial is not None
        assert initial.version == 1
        assert initial.external_reference == "BANK-001"
        assert initial.created_by == str(admin.id)
        assert initial.created is not None

        repeated_initial = set_initial_payment_external_reference(payment, "IGNORED", str(admin.id))
        assert repeated_initial is initial
        with pytest.raises(ValueError, match="pago aprobado"):
            add_approved_payment_external_reference(payment, "BANK-002", str(admin.id))

        payment.docstatus = 1
        database.session.flush()
        assert add_approved_payment_external_reference(payment, "BANK-001", str(admin.id)) is initial
        corrected = add_approved_payment_external_reference(payment, "BANK-002", str(admin.id))
        assert corrected is not None
        database.session.commit()

        versions = list_payment_external_reference_versions(payment.id)
        assert [(version.version, version.external_reference) for version in versions] == [
            (1, "BANK-001"),
            (2, "BANK-002"),
        ]
        assert versions[0].created_by == str(admin.id)
        assert versions[1].created_by == str(admin.id)
        assert latest_payment_external_reference(payment.id).external_reference == "BANK-002"

        versions[0].external_reference = "REWRITTEN"
        with pytest.raises(ValueError, match="inmutables"):
            database.session.flush()
        database.session.rollback()
        assert latest_payment_external_reference(payment.id).external_reference == "BANK-002"
        database.session.delete(versions[0])
        with pytest.raises(ValueError, match="no se pueden eliminar"):
            database.session.flush()
        database.session.rollback()
        assert len(list_payment_external_reference_versions(payment.id)) == 2


def test_shared_initial_reference_requires_identifiable_actor(app: Flask, entorno_contable) -> None:
    """An anonymous reference must not become permanent audit evidence."""
    del entorno_contable
    with app.app_context():
        payment = _create_payment("cacao", approved=False)
        with pytest.raises(ValueError, match="usuario activo identificado"):
            record_initial_payment_external_reference(
                payment=payment,
                external_reference="SYSTEM-2574",
                actor_id=None,
            )
        assert not list_payment_external_reference_versions(payment.id)


def test_external_reference_rejects_invalid_status_missing_payment_and_overlong_value(app: Flask, entorno_contable) -> None:
    """Reference writes enforce draft/approved states and a bounded normalized value."""
    del entorno_contable
    with app.app_context():
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        approved = _create_payment("cacao", approved=True)
        with pytest.raises(ValueError, match="borrador"):
            set_initial_payment_external_reference(approved, "INITIAL-ON-APPROVED", str(admin.id))
        assert add_approved_payment_external_reference(approved, None, str(admin.id)) is None
        with pytest.raises(ValueError, match="250 caracteres"):
            add_approved_payment_external_reference(approved, "R" * 251, str(admin.id))
        missing = PaymentEntry(id=f"MISSING-{uuid4().hex}")
        with pytest.raises(ValueError, match="No se encontr\u00f3 el pago"):
            add_approved_payment_external_reference(missing, "NO-PAYMENT", str(admin.id))


def _login_as(client: FlaskClient, app: Flask, user_id: str) -> None:
    """Authenticate a synthetic user directly for HTTP permission tests."""
    with app.app_context():
        user = database.session.get(User, user_id)
        assert user is not None
        auth_version = user.auth_version
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_auth_version"] = auth_version
        session["_fresh"] = True


def _create_restricted_user(*, allow_edit: bool) -> str:
    """Create a non-admin cash user with access only to the Cacao company."""
    suffix = uuid4().hex[:8]
    user_id = f"reference-user-{suffix}"
    module = database.session.execute(database.select(Modules).filter_by(module="cash")).scalar_one()
    user = User(
        id=user_id,
        user=user_id,
        name="External reference user",
        password=b"unused",
        active=True,
        classification="user",
        company="cacao",
    )
    role = Roles(name=f"reference-role-{suffix}", note="External reference test")
    database.session.add_all([user, role])
    database.session.flush()
    database.session.add_all(
        [
            UserCompanyAccess(user_id=user_id, company_code="cacao"),
            RolesAccess(
                rol_id=role.id,
                module_id=module.id,
                access=True,
                view=True,
                edit=allow_edit,
            ),
            RolesUser(user_id=user_id, role_id=role.id, active=True),
        ]
    )
    database.session.flush()
    return user_id


def test_http_detail_adds_and_corrects_reference_without_changing_payment(
    app: Flask, entorno_contable, authenticated_client, monkeypatch: pytest.MonkeyPatch
):
    """The approved detail exposes the modal and only appends reference history."""
    del entorno_contable
    with app.app_context():
        payment = _create_payment("cacao", approved=True)
        payment_id = payment.id
        payment_amount = payment.paid_amount
        payment_reference_no = payment.reference_no
        payment_docstatus = payment.docstatus
        financial_rows_before = _financial_evidence_counts()
        database.session.commit()

    monkeypatch.setitem(app.config, "INTERNAL_CONTROLS_ENFORCE", True)
    client = authenticated_client("admin")
    initial_detail = client.get(f"/cash_management/payment/{payment_id}")
    assert initial_detail.status_code == 200
    assert "Agregar referencia externa" in initial_detail.get_data(as_text=True)

    response = client.post(
        f"/cash_management/payment/{payment_id}/external-reference",
        data={"external_reference": "TRANSFER-2574"},
    )
    assert response.status_code == 302
    response = client.post(
        f"/cash_management/payment/{payment_id}/external-reference",
        data={"external_reference": "TRANSFER-2574-CORRECTED"},
    )
    assert response.status_code == 302

    detail = client.get(f"/cash_management/payment/{payment_id}")
    body = detail.get_data(as_text=True)
    assert "TRANSFER-2574-CORRECTED" in body
    assert "TRANSFER-2574" in body
    assert "Corregir referencia externa" in body
    with app.app_context():
        persisted_payment = database.session.get(PaymentEntry, payment_id)
        versions = list_payment_external_reference_versions(payment_id)
        assert persisted_payment is not None
        assert persisted_payment.paid_amount == payment_amount
        assert persisted_payment.reference_no == payment_reference_no
        assert persisted_payment.docstatus == payment_docstatus
        assert _financial_evidence_counts() == financial_rows_before
        assert [(row.version, row.external_reference) for row in versions] == [
            (1, "TRANSFER-2574"),
            (2, "TRANSFER-2574-CORRECTED"),
        ]
        assert all(row.created_by for row in versions)
        assert all(row.created is not None for row in versions)


def test_http_detail_shows_series_and_checkbook_names(app: Flask, entorno_contable, authenticated_client):
    """Payment detail renders readable numbering names instead of their IDs."""
    del entorno_contable
    suffix = uuid4().hex[:8]
    with app.app_context():
        series = NamingSeries(
            name=f"Pago legible {suffix}",
            entity_type="bank_payment",
            company="cacao",
            prefix_template=f"PAY-{suffix}-",
            is_active=True,
        )
        counter = ExternalCounter(
            company="cacao",
            name=f"Chequera legible {suffix}",
            counter_type="checkbook",
            prefix=f"CHK-{suffix}-",
            is_active=True,
        )
        database.session.add_all([series, counter])
        database.session.flush()
        payment = _create_payment("cacao", approved=False)
        payment.mode_of_payment = "check"
        payment.naming_series_id = series.id
        payment.external_counter_id = counter.id
        payment.external_number = "00001"
        database.session.commit()
        payment_id = str(payment.id)
        series_id = str(series.id)
        counter_id = str(counter.id)

    response = authenticated_client("admin").get(f"/cash_management/payment/{payment_id}")

    assert response.status_code == 200
    page = response.get_data(as_text=True)
    assert f"Pago legible {suffix}" in page
    assert f"Chequera legible {suffix}" in page
    assert series_id not in page
    assert counter_id not in page


def test_posted_payment_rejects_unscoped_external_reference(app: Flask, entorno_contable, monkeypatch: pytest.MonkeyPatch):
    """Direct ORM insertion cannot bypass the service for posted payments."""
    del entorno_contable
    with app.app_context():
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        payment = _create_payment("cacao", approved=True)
        payment_id = payment.id
        author_id = admin.id
        database.session.commit()
        monkeypatch.setitem(app.config, "INTERNAL_CONTROLS_ENFORCE", True)
        database.session.add(
            PaymentExternalReference(
                payment_id=payment_id,
                version=1,
                external_reference="UNAUTHORIZED",
                created_by=author_id,
            )
        )
        with pytest.raises(ValueError, match="inmutables"):
            database.session.flush()
        database.session.rollback()
        assert not list_payment_external_reference_versions(payment_id)


def _financial_evidence_counts() -> dict[str, int]:
    """Count financial evidence tables to prove reference edits do not post."""
    models = (GLEntry, ARAPLedgerEntry, PaymentReference, ReconciliationItem)
    return {
        model.__name__: int(database.session.execute(database.select(database.func.count()).select_from(model)).scalar_one())
        for model in models
    }


@pytest.mark.parametrize(
    ("allow_edit", "payment_company"),
    [(False, "cacao"), (True, "alpha")],
)
def test_http_reference_write_requires_edit_permission_and_company_access(
    app: Flask,
    entorno_contable,
    allow_edit: bool,
    payment_company: str,
) -> None:
    """A user without edit permission or payment-company access cannot write."""
    del entorno_contable
    with app.app_context():
        if payment_company == "alpha":
            if database.session.execute(database.select(Entity).filter_by(code="alpha")).scalar_one_or_none() is None:
                database.session.add(
                    Entity(
                        code="alpha",
                        name="Alpha",
                        company_name=f"Alpha {uuid4().hex[:8]}",
                        tax_id=f"ALPHA-{uuid4().hex[:8]}",
                        currency="NIO",
                        enabled=True,
                    )
                )
                database.session.flush()
        user_id = _create_restricted_user(allow_edit=allow_edit)
        payment = _create_payment(payment_company, approved=True)
        payment_id = payment.id
        database.session.commit()

    client = app.test_client()
    _login_as(client, app, user_id)
    detail = client.get(f"/cash_management/payment/{payment_id}")
    if payment_company == "alpha":
        assert detail.status_code == 403
    else:
        assert detail.status_code == 200
        assert "Agregar referencia externa" not in detail.get_data(as_text=True)
    response = client.post(
        f"/cash_management/payment/{payment_id}/external-reference",
        data={"external_reference": "NOT-AUTHORIZED"},
    )
    assert response.status_code == 403
    with app.app_context():
        assert not list_payment_external_reference_versions(payment_id)


@pytest.mark.parametrize("environment_fixture", ["entorno_contable", "entorno_contable_aislado"])
def test_http_bank_and_cash_creation_preserve_initial_external_reference(
    request: pytest.FixtureRequest, environment_fixture: str
) -> None:
    """Bank and cash payments store the initial reference through the real HTTP flow."""
    env = request.getfixturevalue(environment_fixture)
    app = env.app
    with app.app_context():
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        admin_id = str(admin.id)
    client = app.test_client()
    _login_as(client, app, admin_id)

    with app.app_context():
        supplier = database.session.execute(database.select(Party).filter_by(code="PRV001")).scalar_one()
        supplier_id = supplier.id
        bank_gl = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="1102")).scalar_one()
        cash_gl = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="1101")).scalar_one()
        suffix = uuid4().hex[:8].upper()

        bank = Bank(name=f"Referencia Banco {suffix}", is_active=True)
        database.session.add(bank)
        database.session.flush()

        bank_series = NamingSeries(
            name=f"Pago banco referencia {suffix}",
            entity_type="bank_payment",
            company="cacao",
            prefix_template=f"PAG-{suffix}-",
            is_active=True,
        )
        cash_series = NamingSeries(
            name=f"Pago caja referencia {suffix}",
            entity_type="bank_payment",
            company="cacao",
            prefix_template=f"CAJ-{suffix}-",
            is_active=True,
        )
        database.session.add_all([bank_series, cash_series])
        database.session.flush()
        bank_sequence = Sequence(name=f"Secuencia banco referencia {suffix}")
        cash_sequence = Sequence(name=f"Secuencia caja referencia {suffix}")
        database.session.add_all([bank_sequence, cash_sequence])
        database.session.flush()
        database.session.add_all(
            [
                SeriesSequenceMap(naming_series_id=bank_series.id, sequence_id=bank_sequence.id, priority=0),
                SeriesSequenceMap(naming_series_id=cash_series.id, sequence_id=cash_sequence.id, priority=0),
            ]
        )

        bank_account = BankAccount(
            bank_id=bank.id,
            company="cacao",
            account_kind="bank",
            account_name=f"Cuenta banco referencia {suffix}",
            account_no=f"BNK-REF-{suffix}",
            currency="NIO",
            gl_account_id=bank_gl.id,
            default_naming_series_id=bank_series.id,
            is_active=True,
        )
        cash_account = BankAccount(
            bank_id=None,
            company="cacao",
            account_kind="cash",
            account_name=f"Caja referencia {suffix}",
            account_no=f"CAJ-REF-{suffix}",
            currency="NIO",
            gl_account_id=cash_gl.id,
            default_naming_series_id=cash_series.id,
            is_active=True,
        )
        database.session.add_all([bank_account, cash_account])
        database.session.commit()
        bank_account_id = bank_account.id
        cash_account_id = cash_account.id

    bank_payload = {
        "payment_type": "pay",
        "company": "cacao",
        "bank_account_id": bank_account_id,
        "mode_of_payment": "transfer",
        "currency": "NIO",
        "posting_date": "2026-05-20",
        "paid_amount": "500",
        "party_type": "supplier",
        "party_id": supplier_id,
        "external_reference": "TRANSFER-BANK-2574",
        "lines": [],
    }
    bank_create = client.post(
        "/cash_management/payment/new",
        data={"payment_payload": json.dumps(bank_payload)},
    )
    assert bank_create.status_code == 302
    bank_payment_id = bank_create.headers["Location"].rstrip("/").rsplit("/", 1)[-1]

    bank_submit = client.post(f"/cash_management/payment/{bank_payment_id}/submit")
    assert bank_submit.status_code == 302

    cash_payload = {
        "payment_type": "pay",
        "company": "cacao",
        "bank_account_id": cash_account_id,
        "mode_of_payment": "cash",
        "currency": "NIO",
        "posting_date": "2026-05-20",
        "paid_amount": "120",
        "party_type": "supplier",
        "party_id": supplier_id,
        "external_reference": "RECIBO-CASH-2574",
        "lines": [],
    }
    cash_create = client.post(
        "/cash_management/payment/new",
        data={"payment_payload": json.dumps(cash_payload)},
    )
    assert cash_create.status_code == 302
    cash_payment_id = cash_create.headers["Location"].rstrip("/").rsplit("/", 1)[-1]

    cash_submit = client.post(f"/cash_management/payment/{cash_payment_id}/submit")
    assert cash_submit.status_code == 302

    bank_detail = client.get(f"/cash_management/payment/{bank_payment_id}")
    cash_detail = client.get(f"/cash_management/payment/{cash_payment_id}")
    assert bank_detail.status_code == 200
    assert cash_detail.status_code == 200
    assert "TRANSFER-BANK-2574" in bank_detail.get_data(as_text=True)
    assert "RECIBO-CASH-2574" in cash_detail.get_data(as_text=True)

    with app.app_context():
        bank_versions = list_payment_external_reference_versions(bank_payment_id)
        cash_versions = list_payment_external_reference_versions(cash_payment_id)
        assert [(row.version, row.external_reference) for row in bank_versions] == [(1, "TRANSFER-BANK-2574")]
        assert [(row.version, row.external_reference) for row in cash_versions] == [(1, "RECIBO-CASH-2574")]
        assert (
            database.session.execute(
                database.select(BankTransaction.id).filter_by(bank_account_id=cash_account_id)
            ).scalar_one_or_none()
            is None
        )


@pytest.mark.parametrize("environment_fixture", ["entorno_contable", "entorno_contable_aislado"])
def test_http_cacao_first_add_and_correct_external_reference(request: pytest.FixtureRequest, environment_fixture: str) -> None:
    """A payment approved without a reference can receive and correct it later."""
    env = request.getfixturevalue(environment_fixture)
    app = env.app

    with app.app_context():
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        admin_id = str(admin.id)
        supplier = database.session.execute(database.select(Party).filter_by(code="PRV001")).scalar_one()
        supplier_id = supplier.id
        cash_gl = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="1101")).scalar_one()
        suffix = uuid4().hex[:8].upper()
        series = NamingSeries(
            name=f"Cacao primero caja {suffix}",
            entity_type="bank_payment",
            company="cacao",
            prefix_template=f"CP-{suffix}-",
            is_active=True,
        )
        sequence = Sequence(name=f"Cacao primero secuencia {suffix}")
        database.session.add_all([series, sequence])
        database.session.flush()
        database.session.add(SeriesSequenceMap(naming_series_id=series.id, sequence_id=sequence.id, priority=0))
        cash_account = BankAccount(
            bank_id=None,
            company="cacao",
            account_kind="cash",
            account_name=f"Caja Cacao primero {suffix}",
            account_no=f"CP-CAJA-{suffix}",
            currency="NIO",
            gl_account_id=cash_gl.id,
            default_naming_series_id=series.id,
            is_active=True,
        )
        database.session.add(cash_account)
        database.session.commit()
        cash_account_id = cash_account.id

    client = app.test_client()
    _login_as(client, app, admin_id)
    payload = {
        "payment_type": "pay",
        "company": "cacao",
        "bank_account_id": cash_account_id,
        "mode_of_payment": "cash",
        "currency": "NIO",
        "posting_date": "2026-05-20",
        "paid_amount": "75",
        "party_type": "supplier",
        "party_id": supplier_id,
        "lines": [],
    }
    create_response = client.post(
        "/cash_management/payment/new",
        data={"payment_payload": json.dumps(payload)},
    )
    assert create_response.status_code == 302
    payment_id = create_response.headers["Location"].rstrip("/").rsplit("/", 1)[-1]

    submit_response = client.post(f"/cash_management/payment/{payment_id}/submit")
    assert submit_response.status_code == 302
    with app.app_context():
        assert latest_payment_external_reference(payment_id) is None

    add_response = client.post(
        f"/cash_management/payment/{payment_id}/external-reference",
        data={"external_reference": f"RECIBO-{suffix}"},
    )
    assert add_response.status_code == 302
    correction_response = client.post(
        f"/cash_management/payment/{payment_id}/external-reference",
        data={"external_reference": f"RECIBO-{suffix}-CORREGIDO"},
    )
    assert correction_response.status_code == 302

    detail = client.get(f"/cash_management/payment/{payment_id}")
    assert detail.status_code == 200
    body = detail.get_data(as_text=True)
    assert f"RECIBO-{suffix}" in body
    assert f"RECIBO-{suffix}-CORREGIDO" in body
    with app.app_context():
        versions = list_payment_external_reference_versions(payment_id)
        assert [(row.version, row.external_reference) for row in versions] == [
            (1, f"RECIBO-{suffix}"),
            (2, f"RECIBO-{suffix}-CORREGIDO"),
        ]


@pytest.mark.database
@pytest.mark.parametrize("environment_fixture", ["entorno_contable_postgresql"])
def test_postgresql_external_reference_http_lifecycle(request: pytest.FixtureRequest, environment_fixture: str) -> None:
    """PostgreSQL variant for initial and approved external references."""
    env = request.getfixturevalue(environment_fixture)
    app = env.app

    with app.app_context():
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        admin_id = str(admin.id)
        supplier = database.session.execute(database.select(Party).filter_by(code="PRV001")).scalar_one()
        supplier_id = supplier.id
        customer = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        customer_id = customer.id
        bank_gl = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="1102")).scalar_one()
        cash_gl = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="1101")).scalar_one()
        suffix = uuid4().hex[:8].upper()

        bank = Bank(name=f"PG Banco Ref {suffix}", is_active=True)
        database.session.add(bank)
        database.session.flush()
        series = NamingSeries(
            name=f"PG Pago Ref {suffix}",
            entity_type="bank_payment",
            company="cacao",
            prefix_template=f"PG-{suffix}-",
            is_active=True,
        )
        database.session.add(series)
        database.session.flush()
        sequence = Sequence(name=f"PG Secuencia Ref {suffix}")
        database.session.add(sequence)
        database.session.flush()
        database.session.add(SeriesSequenceMap(naming_series_id=series.id, sequence_id=sequence.id, priority=0))
        account = BankAccount(
            bank_id=bank.id,
            company="cacao",
            account_kind="bank",
            account_name=f"PG Cuenta Ref {suffix}",
            account_no=f"PG-REF-{suffix}",
            currency="NIO",
            gl_account_id=bank_gl.id,
            default_naming_series_id=series.id,
            is_active=True,
        )
        cash_series = NamingSeries(
            name=f"PG Cobro Caja Ref {suffix}",
            entity_type="bank_receipt",
            company="cacao",
            prefix_template=f"PGC-{suffix}-",
            is_active=True,
        )
        database.session.add_all([account, cash_series])
        database.session.flush()
        cash_sequence = Sequence(name=f"PG Secuencia Caja Ref {suffix}")
        database.session.add(cash_sequence)
        database.session.flush()
        database.session.add(SeriesSequenceMap(naming_series_id=cash_series.id, sequence_id=cash_sequence.id, priority=0))
        cash_account = BankAccount(
            bank_id=None,
            company="cacao",
            account_kind="cash",
            account_name=f"PG Caja Ref {suffix}",
            account_no=f"PG-CAJA-{suffix}",
            currency="NIO",
            gl_account_id=cash_gl.id,
            default_naming_series_id=cash_series.id,
            is_active=True,
        )
        database.session.add(cash_account)
        database.session.commit()
        account_id = account.id
        cash_account_id = cash_account.id

    client = app.test_client()
    _login_as(client, app, admin_id)
    payload = {
        "payment_type": "pay",
        "company": "cacao",
        "bank_account_id": account_id,
        "mode_of_payment": "transfer",
        "currency": "NIO",
        "posting_date": "2026-05-20",
        "paid_amount": "50",
        "party_type": "supplier",
        "party_id": supplier_id,
        "external_reference": f"PG-TRANSFER-{suffix}",
        "lines": [],
    }
    create_response = client.post(
        "/cash_management/payment/new",
        data={"payment_payload": json.dumps(payload)},
    )
    assert create_response.status_code == 302
    payment_id = create_response.headers["Location"].rstrip("/").rsplit("/", 1)[-1]

    submit_response = client.post(f"/cash_management/payment/{payment_id}/submit")
    assert submit_response.status_code == 302

    detail = client.get(f"/cash_management/payment/{payment_id}")
    assert detail.status_code == 200
    assert f"PG-TRANSFER-{suffix}" in detail.get_data(as_text=True)

    correction = client.post(
        f"/cash_management/payment/{payment_id}/external-reference",
        data={"external_reference": f"PG-TRANSFER-{suffix}-CORREGIDO"},
    )
    assert correction.status_code == 302

    with app.app_context():
        versions = list_payment_external_reference_versions(payment_id)
        assert [(row.version, row.external_reference) for row in versions] == [
            (1, f"PG-TRANSFER-{suffix}"),
            (2, f"PG-TRANSFER-{suffix}-CORREGIDO"),
        ]

    cash_payload = {
        "payment_type": "receive",
        "company": "cacao",
        "bank_account_id": cash_account_id,
        "mode_of_payment": "cash",
        "currency": "NIO",
        "posting_date": "2026-05-20",
        "paid_amount": "35",
        "party_type": "customer",
        "party_id": customer_id,
        "external_reference": f"PG-CASH-{suffix}",
        "lines": [],
    }
    cash_create = client.post(
        "/cash_management/payment/new",
        data={"payment_payload": json.dumps(cash_payload)},
    )
    assert cash_create.status_code == 302
    cash_payment_id = cash_create.headers["Location"].rstrip("/").rsplit("/", 1)[-1]
    cash_submit = client.post(f"/cash_management/payment/{cash_payment_id}/submit")
    assert cash_submit.status_code == 302
    cash_detail = client.get(f"/cash_management/payment/{cash_payment_id}")
    assert cash_detail.status_code == 200
    assert f"PG-CASH-{suffix}" in cash_detail.get_data(as_text=True)
    with app.app_context():
        cash_versions = list_payment_external_reference_versions(cash_payment_id)
        assert [(row.version, row.external_reference) for row in cash_versions] == [(1, f"PG-CASH-{suffix}")]
