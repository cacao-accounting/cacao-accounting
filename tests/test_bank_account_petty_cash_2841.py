# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Cuentas bancarias y cajas chicas operables sin HTTP (#2841)."""

from __future__ import annotations

import json
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError

from cacao_accounting.bancos import master_data_service as treasury
from cacao_accounting.bancos.services import create_petty_cash_account
from cacao_accounting.database import (
    Accounts,
    AuditTrail,
    Bank,
    BankAccount,
    BankAccountNumberingConfig,
    PettyCashAccount,
    User,
    database,
)
from cacao_accounting.internal_control_service import audit_actor


def _actor_context():
    """Devuelve el contexto del administrador con acceso explícito a la compañía."""
    from cacao_accounting.database import UserCompanyAccess, database as db

    admin = db.session.execute(db.select(User).filter_by(user="admin")).scalar_one()
    if db.session.execute(db.select(UserCompanyAccess).filter_by(user_id=admin.id, company_code="cacao")).first() is None:
        db.session.add(UserCompanyAccess(user_id=admin.id, company_code="cacao"))
        db.session.commit()
    return audit_actor(str(admin.id), admin.name)


def _bank_and_gl_account(*, code_prefix: str) -> tuple[Bank, Accounts]:
    """Crea un banco activo y una cuenta GL de banco válida."""
    suffix = uuid4().hex[:8]
    bank = Bank(name=f"Banco {suffix}", swift_code="TEST2841", is_active=True)
    account = Accounts(
        entity="cacao",
        code=f"{code_prefix}-{suffix}",
        name=f"Cuenta banco {suffix}",
        classification="asset",
        account_type="bank",
        currency="NIO",
        active=True,
        enabled=True,
        group=False,
    )
    database.session.add_all([bank, account])
    database.session.commit()
    return bank, account


def _payable_account() -> Accounts:
    """Crea una cuenta contable de caja chica activa."""
    suffix = uuid4().hex[:8]
    account = Accounts(
        entity="cacao",
        code=f"PC-{suffix}",
        name=f"Caja chica {suffix}",
        classification="asset",
        account_type="petty_cash",
        currency="NIO",
        active=True,
        enabled=True,
        group=False,
    )
    database.session.add(account)
    database.session.commit()
    return account


def test_bank_account_web_and_service_create_match_and_audit(app, authenticated_client):
    """Web y servicio crean la misma cuenta con numeración y auditoría."""
    web_suffix, service_suffix = uuid4().hex[:8], uuid4().hex[:8]
    with app.app_context():
        bank, gl_account = _bank_and_gl_account(code_prefix="1102")
        bank_id, gl_id = str(bank.id), str(gl_account.id)

    response = authenticated_client("admin").post(
        "/cash_management/bank-account/new",
        data={
            "bank_id": bank_id,
            "company": "cacao",
            "account_kind": "bank",
            "account_name": f"Cuenta web {web_suffix}",
            "account_no": f"W-{web_suffix}",
            "iban": "",
            "currency": "NIO",
            "gl_account_id": gl_id,
        },
    )
    assert response.status_code == 302
    with app.app_context():
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        with audit_actor(str(admin.id), admin.name):
            created = treasury.create_bank_account(
                {
                    "bank_id": bank_id,
                    "company": "cacao",
                    "account_kind": "bank",
                    "account_name": f"Cuenta servicio {service_suffix}",
                    "account_no": f"S-{service_suffix}",
                    "iban": "",
                    "currency": "NIO",
                    "gl_account_id": gl_id,
                }
            )
            database.session.commit()
            service_id = created.id
        web = database.session.execute(
            database.select(BankAccount).filter_by(account_name=f"Cuenta web {web_suffix}")
        ).scalar_one()
        service = database.session.get(BankAccount, service_id)
        assert service is not None
        for account in (web, service):
            assert (account.company, account.account_kind, account.currency) == ("cacao", "bank", "NIO")
            configs = (
                database.session.execute(database.select(BankAccountNumberingConfig).filter_by(bank_account_id=account.id))
                .scalars()
                .all()
            )
            assert len(configs) == 5
            event = database.session.execute(
                database.select(AuditTrail).filter_by(document_type="bank_account", document_id=account.id, action="created")
            ).scalar_one()
            assert event.actor_user_id == admin.id
            assert len(json.loads(event.after_json)["numbering_configs"]) == 5


def test_bank_account_service_requires_actor_and_validates_references(app, monkeypatch):
    """Sin actor o con referencias inválidas no se persiste la cuenta."""
    monkeypatch.setitem(app.config, "MODO_ESCRITORIO", False)
    with app.app_context():
        bank, gl_account = _bank_and_gl_account(code_prefix="1103")
        values = {
            "bank_id": str(bank.id),
            "company": "cacao",
            "account_kind": "bank",
            "account_name": "Cuenta inválida",
            "account_no": f"X-{uuid4().hex[:8]}",
            "currency": "NIO",
            "gl_account_id": str(gl_account.id),
        }
        with audit_actor(None, "sin identidad"), pytest.raises(PermissionError):
            treasury.create_bank_account(values)
        denied = database.session.execute(database.select(User).filter_by(user="no_access")).scalar_one()
        with audit_actor(str(denied.id), denied.name), pytest.raises(PermissionError):
            treasury.create_bank_account(values)
        with _actor_context(), pytest.raises(ValueError):
            treasury.create_bank_account({**values, "account_name": " "})
        with _actor_context(), pytest.raises(PermissionError):
            treasury.create_bank_account({**values, "company": "alpha"})
        assert database.session.execute(database.select(BankAccount).filter_by(account_name="Cuenta inválida")).first() is None


def test_bank_account_duplicate_rolls_back_without_partial_audit(app):
    """Un número repetido revierte cuenta, numeración y auditoría."""
    with app.app_context():
        bank, gl_account = _bank_and_gl_account(code_prefix="1104")
        number = f"DUP-{uuid4().hex[:8]}"
        values = {
            "bank_id": str(bank.id),
            "company": "cacao",
            "account_kind": "bank",
            "account_name": "Cuenta duplicada",
            "account_no": number,
            "currency": "NIO",
            "gl_account_id": str(gl_account.id),
        }
        with _actor_context():
            treasury.create_bank_account(values)
            database.session.commit()
            with pytest.raises(IntegrityError):
                treasury.create_bank_account({**values, "account_name": "Otra cuenta"})
            database.session.rollback()
        saved = database.session.execute(database.select(BankAccount).filter_by(account_no=number)).scalars().all()
        assert len(saved) == 1


def test_bank_account_numbering_service_validates_auth_and_audits(app):
    """La configuración de numeración se guarda por servicio con auditoría."""
    with app.app_context():
        bank, gl_account = _bank_and_gl_account(code_prefix="1105")
        with _actor_context():
            account = treasury.create_bank_account(
                {
                    "bank_id": str(bank.id),
                    "company": "cacao",
                    "account_kind": "bank",
                    "account_name": f"Cuenta numeración {uuid4().hex[:8]}",
                    "account_no": f"N-{uuid4().hex[:8]}",
                    "currency": "NIO",
                    "gl_account_id": str(gl_account.id),
                }
            )
            database.session.commit()
            result = treasury.save_bank_account_numbering_configs(
                account, [{"payment_type": "pay", "use_external_counter": False}]
            )
            database.session.commit()
            assert result == {"status": "ok"}
            config = database.session.execute(
                database.select(BankAccountNumberingConfig).filter_by(bank_account_id=account.id, payment_type="pay")
            ).scalar_one()
            assert config.use_external_counter is False
            event = database.session.execute(
                database.select(AuditTrail).filter_by(document_type="bank_account", document_id=account.id, action="updated")
            ).scalar_one()
            assert event.actor_user_id is not None
        denied = database.session.execute(database.select(User).filter_by(user="no_access")).scalar_one()
        with audit_actor(str(denied.id), denied.name), pytest.raises(PermissionError):
            treasury.save_bank_account_numbering_configs(account, [{"payment_type": "pay"}])


def test_petty_cash_web_and_service_create_and_partial_update(app, authenticated_client):
    """Alta y edición parcial de caja chica comparten reglas y auditoría."""
    suffix = uuid4().hex[:8]
    with app.app_context():
        account = _payable_account()
        account_id = str(account.id)
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()

    response = authenticated_client("admin").post(
        "/cash_management/petty-cash/new",
        data={
            "company": "cacao",
            "name": f"Caja web {suffix}",
            "account_id": account_id,
            "currency": "NIO",
            "float_amount": "100",
            "overdraft_limit": "0",
            "is_active": "on",
        },
    )
    assert response.status_code == 302
    with app.app_context():
        with audit_actor(str(admin.id), admin.name):
            fund = treasury.create_petty_cash_fund(
                {
                    "company": "cacao",
                    "name": f"Caja servicio {suffix}",
                    "account_id": account_id,
                    "currency": "NIO",
                    "float_amount": Decimal("50"),
                    "overdraft_limit": Decimal("0"),
                    "is_active": True,
                    "notes": "Original",
                }
            )
            database.session.commit()
            fund_id = fund.id
            treasury.update_petty_cash_fund(fund, {"float_amount": Decimal("75")})
            database.session.commit()
        web = database.session.execute(database.select(PettyCashAccount).filter_by(name=f"Caja web {suffix}")).scalar_one()
        service = database.session.get(PettyCashAccount, fund_id)
        assert service is not None
        assert (web.float_amount, web.currency, web.is_active) == (Decimal("100"), "NIO", True)
        assert (service.float_amount, service.currency, service.is_active) == (Decimal("75"), "NIO", True)
        assert service.notes == "Original"
        assert service.account_id == account_id
        for record in (web, service):
            events = (
                database.session.execute(
                    database.select(AuditTrail)
                    .filter_by(document_type="petty_cash_account", document_id=record.id)
                    .order_by(AuditTrail.timestamp)
                )
                .scalars()
                .all()
            )
            assert events[0].action == "created"
            assert events[0].actor_user_id == admin.id


def test_petty_cash_service_rejects_anonymous_and_duplicate_without_partial_writes(app):
    """El servicio exige actor y no deja fondos ni auditoría ante un duplicado."""
    with app.app_context():
        account = _payable_account()
        values = {
            "company": "cacao",
            "name": f"Caja {uuid4().hex[:8]}",
            "account_id": str(account.id),
            "currency": "NIO",
            "float_amount": "100",
            "is_active": True,
        }
        with audit_actor(None, "sin identidad"), pytest.raises(PermissionError):
            treasury.create_petty_cash_fund(values)
        with _actor_context():
            original = treasury.create_petty_cash_fund(values)
            original_id = original.id
            database.session.commit()
            before_audit = len(
                database.session.execute(
                    database.select(AuditTrail).filter_by(document_type="petty_cash_account", document_id=original_id)
                )
                .scalars()
                .all()
            )
            with pytest.raises(ValueError, match="Ya existe una caja chica"):
                treasury.create_petty_cash_fund({**values, "float_amount": "999"})
            database.session.rollback()
        assert database.session.get(PettyCashAccount, original_id) is not None
        saved_funds = (
            database.session.execute(database.select(PettyCashAccount).filter_by(name=values["name"])).scalars().all()
        )
        assert len(saved_funds) == 1
        assert (
            len(
                database.session.execute(
                    database.select(AuditTrail).filter_by(document_type="petty_cash_account", document_id=original_id)
                )
                .scalars()
                .all()
            )
            == before_audit
        )


def test_petty_cash_default_and_toggle_require_actor_and_audit(app):
    """Marcar predeterminada y alternar estado quedan auditados con actor real."""
    with app.app_context():
        account = _payable_account()
        fund = create_petty_cash_account(
            company="cacao",
            account_id=str(account.id),
            name=f"Caja acciones {uuid4().hex[:8]}",
            currency="NIO",
            custodian_id=None,
            _commit=False,
        )
        database.session.commit()
        fund_id = fund.id
        denied = database.session.execute(database.select(User).filter_by(user="no_access")).scalar_one()
        with audit_actor(str(denied.id), denied.name), pytest.raises(PermissionError):
            treasury.set_petty_cash_fund_default(fund)
        with _actor_context():
            treasury.set_petty_cash_fund_default(fund)
            database.session.commit()
            treasury.toggle_petty_cash_fund(fund)
            database.session.commit()
        saved = database.session.get(PettyCashAccount, fund_id)
        assert saved is not None
        assert saved.is_default is True
        assert saved.is_active is False
        actions = (
            database.session.execute(
                database.select(AuditTrail.action)
                .filter_by(document_type="petty_cash_account", document_id=fund_id)
                .order_by(AuditTrail.timestamp)
            )
            .scalars()
            .all()
        )
        assert actions == ["updated", "updated"]
