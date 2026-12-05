# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes
"""#1300: AR/AP accounts must remain postable after configuration."""

# Pytest fixture arguments intentionally activate setup and are injected by name.
# pylint: disable=redefined-outer-name, unused-argument

from __future__ import annotations

from datetime import date
from uuid import uuid4

import pytest

from cacao_accounting.accounting_engine.document_builders import (
    CalculationContextBuilderError,
    build_calculation_context,
)
from cacao_accounting.approval_engine import approved_execution
from cacao_accounting.contabilidad.posting_service import (
    PostingError,
    post_purchase_invoice,
    post_sales_invoice,
)
from cacao_accounting.database import (
    Accounts,
    Entity,
    GLEntry,
    Party,
    PartyAccount,
    PurchaseInvoiceItem,
    PurchaseInvoice,
    SalesInvoiceItem,
    SalesInvoice,
    User,
    database,
)
from cacao_accounting.internal_control_service import audit_actor
from cacao_accounting.party_control_accounts import validate_party_control_account
from cacao_accounting.party_settings import PartyCompanySettingsParams, upsert_party_company_settings

INVALID_ACCOUNT_STATES = ("inactive", "disabled", "group", "missing_type", "wrong_type")
COMPANY = "cacao"


@pytest.fixture
def party_control_context(entorno_contable):
    """Reopen the seeded application's context after the fixture returns."""
    with entorno_contable.app.app_context():
        yield


def _party(role: str) -> Party:
    """Resolve a seeded customer or supplier in the active test session."""
    code = "CLI001" if role == "customer" else "PRV001"
    return database.session.execute(database.select(Party).filter_by(code=code)).scalar_one()


def _new_control_account(company: str, expected_type: str, defect: str) -> Accounts:
    """Create a representative account that violates one control-account rule."""
    values = {
        "active": True,
        "enabled": True,
        "group": False,
        "account_type": expected_type,
    }
    if defect == "inactive":
        values["active"] = False
    elif defect == "disabled":
        values["enabled"] = False
    elif defect == "group":
        values["group"] = True
    elif defect == "missing_type":
        values["account_type"] = None
    elif defect == "wrong_type":
        values["account_type"] = "payable" if expected_type == "receivable" else "receivable"

    suffix = uuid4().hex[:8]
    account = Accounts(entity=company, code=f"T{suffix}", name=f"Test control {suffix}", **values)
    database.session.add(account)
    database.session.flush()
    return account


def _settings_params(role: str, account_id: str) -> PartyCompanySettingsParams:
    """Build party settings containing only the account for the selected role."""
    return PartyCompanySettingsParams(
        is_active=True,
        receivable_account_id=account_id if role == "customer" else None,
        payable_account_id=account_id if role == "supplier" else None,
        tax_template_id=None,
        default_tax_rule_id=None,
        default_price_list_id=None,
        allow_purchase_invoice_without_order=False,
        allow_purchase_invoice_without_receipt=False,
    )


def _posting_document(kind: str, company: str, party_id: str, party_name: str, posting_date: date):
    """Create the minimum approved invoice header needed to reach account resolution."""
    values = {
        "company": company,
        "posting_date": posting_date,
        "docstatus": 1,
        "document_no": f"TEST-{kind}-{uuid4().hex[:8]}",
        "transaction_currency": "NIO",
        "base_currency": "NIO",
        "exchange_rate": 1,
    }
    if kind == "sales":
        return SalesInvoice(document_type="sales_invoice", customer_id=party_id, customer_name=party_name, **values)
    return PurchaseInvoice(
        document_type="purchase_invoice",
        supplier_id=party_id,
        supplier_name=party_name,
        supplier_invoice_no=uuid4().hex[:12],
        **values,
    )


def _assert_posting_rejected_without_gl(document, post, expected_message: str) -> None:
    """Reject an invalid control account without persisting general-ledger evidence."""
    before = database.session.execute(
        database.select(database.func.count()).select_from(GLEntry).where(GLEntry.voucher_id == document.id)
    ).scalar_one()
    actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
    with audit_actor(actor.id, actor.name):
        with approved_execution(document, actor.id):
            with pytest.raises(PostingError, match=expected_message):
                post(document)

    after = database.session.execute(
        database.select(database.func.count()).select_from(GLEntry).where(GLEntry.voucher_id == document.id)
    ).scalar_one()
    assert after == before == 0
    database.session.rollback()


@pytest.mark.parametrize("defect", INVALID_ACCOUNT_STATES)
def test_account_validator_rejects_invalid_control_accounts(party_control_context, defect):
    """The shared validator rejects unusable leaves, missing types, and wrong types."""
    account_type = "receivable"
    account = _new_control_account(COMPANY, account_type, defect)
    expected_message = (
        "activa, habilitada y ser una cuenta hoja" if defect in {"inactive", "disabled", "group"} else "debe ser de tipo"
    )

    with pytest.raises(ValueError, match=expected_message):
        validate_party_control_account(COMPANY, account.id, account_type)


def test_account_validator_accepts_only_valid_account_and_empty_fallback(party_control_context):
    """A valid leaf is returned intact and an absent mapping can use company defaults."""
    account = database.session.execute(database.select(Accounts).filter_by(entity=COMPANY, code="1105")).scalar_one()
    validated = validate_party_control_account(COMPANY, account.id, "receivable")

    assert validated.id == account.id
    assert validate_party_control_account(COMPANY, None, "receivable") is None


def test_account_validator_rejects_missing_or_foreign_account(party_control_context):
    """Unknown identifiers and accounts owned by another company fail closed."""
    with pytest.raises(ValueError, match="no pertenece"):
        validate_party_control_account(COMPANY, "01M00000000000000000000000", "receivable")

    suffix = uuid4().hex[:8]
    foreign_company = Entity(
        code=f"B{suffix}",
        name="Otra compañía",
        company_name="Otra compañía SA",
        tax_id=f"J{suffix}",
        currency="NIO",
        enabled=True,
        status="default",
    )
    database.session.add(foreign_company)
    database.session.flush()
    foreign_account = Accounts(
        entity=foreign_company.code,
        code=f"F{suffix}",
        name="Cuenta ajena",
        account_type="receivable",
        active=True,
        enabled=True,
        group=False,
    )
    database.session.add(foreign_account)
    database.session.flush()

    with pytest.raises(ValueError, match="no pertenece"):
        validate_party_control_account(COMPANY, foreign_account.id, "receivable")


@pytest.mark.parametrize("defect", INVALID_ACCOUNT_STATES)
@pytest.mark.parametrize(
    ("role", "expected_type"),
    [("customer", "receivable"), ("supplier", "payable")],
)
def test_party_settings_rejects_invalid_control_account(party_control_context, defect, role, expected_type):
    """Party settings cannot persist a group, inactive, disabled, or mistyped AR/AP account."""
    account = _new_control_account(COMPANY, expected_type, defect)
    party = _party(role)
    mapping = database.session.execute(
        database.select(PartyAccount).filter_by(party_id=party.id, company=COMPANY)
    ).scalar_one()
    previous_account_id = mapping.receivable_account_id if role == "customer" else mapping.payable_account_id
    expected_message = (
        "activa, habilitada y ser una cuenta hoja" if defect in {"inactive", "disabled", "group"} else "debe ser de tipo"
    )

    with pytest.raises(ValueError, match=expected_message):
        upsert_party_company_settings(
            party.id,
            role,
            COMPANY,
            _settings_params(role, account.id),
        )
    database.session.rollback()
    database.session.refresh(mapping)
    persisted_account_id = mapping.receivable_account_id if role == "customer" else mapping.payable_account_id
    assert persisted_account_id == previous_account_id


@pytest.mark.parametrize("defect", INVALID_ACCOUNT_STATES)
@pytest.mark.parametrize("kind", ["sales", "purchase"])
def test_posting_revalidates_party_account_before_writing_gl(party_control_context, defect, kind):
    """A stale or corrupted party mapping blocks invoice posting before GL evidence exists."""
    company = COMPANY
    receivable = kind == "sales"
    expected_type = "receivable" if receivable else "payable"
    party = _party("customer" if receivable else "supplier")
    mapping = database.session.execute(
        database.select(PartyAccount).filter_by(party_id=party.id, company=company)
    ).scalar_one()
    account = _new_control_account(company, expected_type, defect)
    if receivable:
        mapping.receivable_account_id = account.id
    else:
        mapping.payable_account_id = account.id
    document = _posting_document(kind, company, party.id, party.name, date(2026, 5, 1))
    database.session.add(document)
    database.session.commit()
    post = post_sales_invoice if receivable else post_purchase_invoice
    expected_message = (
        "activa, habilitada y ser una cuenta hoja" if defect in {"inactive", "disabled", "group"} else "debe ser de tipo"
    )

    _assert_posting_rejected_without_gl(document, post, expected_message)


@pytest.mark.parametrize("receivable", [True, False])
def test_accounting_engine_resolver_revalidates_party_mapping(party_control_context, receivable):
    """Building a document's accounting context enforces usable party accounts."""
    company = COMPANY
    party = _party("customer" if receivable else "supplier")
    expected_type = "receivable" if receivable else "payable"
    account = _new_control_account(company, expected_type, "disabled")
    mapping = database.session.execute(
        database.select(PartyAccount).filter_by(party_id=party.id, company=company)
    ).scalar_one()
    if receivable:
        mapping.receivable_account_id = account.id
        document = _posting_document("sales", company, party.id, party.name, date(2026, 5, 1))
        database.session.add(document)
        database.session.flush()
        income = database.session.execute(database.select(Accounts).filter_by(entity=company, code="4101")).scalar_one()
        database.session.add(
            SalesInvoiceItem(
                sales_invoice_id=document.id,
                item_code="ART01",
                qty=1,
                rate=10,
                amount=10,
                uom="UND",
                income_account_id=income.id,
            )
        )
    else:
        mapping.payable_account_id = account.id
        document = _posting_document("purchase", company, party.id, party.name, date(2026, 5, 1))
        database.session.add(document)
        database.session.flush()
        expense = database.session.execute(database.select(Accounts).filter_by(entity=company, code="5201")).scalar_one()
        database.session.add(
            PurchaseInvoiceItem(
                purchase_invoice_id=document.id,
                item_code="ART01",
                qty=1,
                rate=10,
                amount=10,
                uom="UND",
                expense_account_id=expense.id,
            )
        )

    with pytest.raises(CalculationContextBuilderError, match="activa, habilitada y ser una cuenta hoja"):
        build_calculation_context(document)
