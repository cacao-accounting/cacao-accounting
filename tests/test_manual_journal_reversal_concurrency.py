# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Concurrent manual reversal requests create one draft and one transition."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
import os
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import select

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.contabilidad.journal_service import (
    JournalValidationError,
    create_journal_draft,
    duplicate_journal_as_reversal_draft,
    reject_journal_draft,
    submit_journal,
)
from cacao_accounting.database import (
    AccountingPeriod,
    Accounts,
    Book,
    ComprobanteContable,
    Currency,
    DocumentTransition,
    Entity,
    FiscalYear,
    GLEntry,
    Modules,
    User,
    UserCompanyAccess,
    database,
)

pytestmark = pytest.mark.database


def _database_uri_for_scenario(tmp_path) -> str:
    """Use a per-test SQLite file or require opt-in for a dedicated external DB."""
    database_uri = str(configuracion["SQLALCHEMY_DATABASE_URI"])
    if database_uri.startswith("sqlite"):
        return f"sqlite:///{tmp_path / 'journal-reversal-concurrency.sqlite'}"
    if os.environ.get("CHECK_DATABASE", "").strip().lower() not in {"1", "true", "yes", "on"}:
        pytest.skip("Los motores externos requieren CHECK_DATABASE=true y una base dedicada.")
    return database_uri


def _ensure_shared_accounting_records() -> None:
    """Ensure the shared NIO currency and accounting module exist."""
    nio_currency = database.session.execute(select(Currency.code).where(Currency.code == "NIO")).scalar_one_or_none()
    if nio_currency is None:
        database.session.add(Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True))
    accounting_module = database.session.execute(select(Modules).where(Modules.module == "accounting")).scalar_one_or_none()
    if accounting_module is None:
        database.session.add(Modules(module="accounting", default=True, enabled=True))
    else:
        accounting_module.enabled = True
    database.session.flush()


def _create_reversal_company(suffix: str) -> dict[str, str]:
    """Seed a unique company, book, fiscal year, open periods, accounts, and actor."""
    suffix = uuid4().hex[:6].upper()
    company_code = f"J{suffix}"
    book_code = f"B{suffix}"
    user_id = f"U{suffix}"
    debit_account = f"CASH{suffix}"
    credit_account = f"BANK{suffix}"

    company = Entity(
        code=company_code,
        name=f"Reversal {suffix}",
        company_name=f"Reversal {suffix} SA",
        tax_id=f"REV-{suffix}",
        currency="NIO",
        enabled=True,
        status="activo",
    )
    database.session.add(company)
    database.session.flush()
    book = Book(entity=company_code, code=book_code, name=f"Book {suffix}", status="activo", is_primary=True, currency="NIO")
    fiscal_year = FiscalYear(
        entity=company_code,
        name=f"FY {suffix}",
        year_start_date=date(2027, 1, 1),
        year_end_date=date(2027, 12, 31),
        is_closed=False,
        financial_closed=False,
    )
    user = User(
        id=user_id,
        user=user_id,
        name="Accounting administrator",
        password=b"unused",
        classification="admin",
        active=True,
        company=company_code,
    )
    database.session.add_all([book, fiscal_year, user])
    database.session.flush()
    # #1828: en Cloud la clasificación admin no concede compañías por sí sola.
    database.session.add(UserCompanyAccess(user_id=user_id, company_code=company_code))
    database.session.add_all(
        [
            AccountingPeriod(
                entity=company_code,
                fiscal_year_id=fiscal_year.id,
                name=f"January {suffix}",
                status="open",
                enabled=True,
                is_closed=False,
                start=date(2027, 1, 1),
                end=date(2027, 1, 31),
            ),
            AccountingPeriod(
                entity=company_code,
                fiscal_year_id=fiscal_year.id,
                name=f"February {suffix}",
                status="open",
                enabled=True,
                is_closed=False,
                start=date(2027, 2, 1),
                end=date(2027, 2, 28),
            ),
            Accounts(
                entity=company_code,
                code=debit_account,
                name="Cash",
                group=False,
                active=True,
                enabled=True,
                classification="asset",
                account_type="cash",
            ),
            Accounts(
                entity=company_code,
                code=credit_account,
                name="Counterpart",
                group=False,
                active=True,
                enabled=True,
                classification="revenue",
                account_type="income",
            ),
        ]
    )
    database.session.commit()
    return {
        "company_code": company_code,
        "book_code": book_code,
        "user_id": user_id,
        "debit_account": debit_account,
        "credit_account": credit_account,
    }


def _post_source_journal(seed: dict[str, str]) -> str:
    """Post the balanced source journal used by concurrent reversal attempts."""
    journal = create_journal_draft(
        {
            "company": seed["company_code"],
            "posting_date": "2027-01-15",
            "books": [seed["book_code"]],
            "transaction_currency": "NIO",
            "base_currency": "NIO",
            "exchange_rate": "1",
            "lines": [
                {"order": 1, "account": seed["debit_account"], "debit": "25", "credit": ""},
                {"order": 2, "account": seed["credit_account"], "debit": "", "credit": "25"},
            ],
        },
        user_id=seed["user_id"],
        assign_identifier=False,
    )
    submit_journal(journal.id, user_id=seed["user_id"])
    return str(journal.id)


@pytest.fixture
def concurrent_reversal_scenario(tmp_path):
    """Create an isolated company and posted journal for concurrent callers."""
    app = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": _database_uri_for_scenario(tmp_path),
            "SQLALCHEMY_ENGINE_OPTIONS": {"pool_size": 4, "max_overflow": 0},
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "TESTING": True,
            "WTF_CSRF_ENABLED": False,
            "MODO_ESCRITORIO": False,
        }
    )
    with app.app_context():
        database.create_all()
        _ensure_shared_accounting_records()
        seed = _create_reversal_company(uuid4().hex[:6].upper())
        seed["source_id"] = _post_source_journal(seed)

    yield app, seed

    with app.app_context():
        database.session.remove()
        database.engine.dispose()


def _run_concurrent_attempts(app, seed: dict[str, str], reason: str) -> list[tuple[str, str]]:
    """Synchronize two real service calls and normalize their outcomes."""
    barrier = Barrier(2, timeout=30)

    def create_attempt():
        with app.app_context():
            database.session.remove()
            barrier.wait(timeout=10)
            try:
                draft = duplicate_journal_as_reversal_draft(
                    seed["source_id"],
                    user_id=seed["user_id"],
                    reversal_date_raw=date(2027, 2, 15),
                    reason=reason,
                )
                return "created", str(draft.id)
            except JournalValidationError:
                return "rejected", "reversal already reserved"
            finally:
                database.session.remove()

    with ThreadPoolExecutor(max_workers=2) as workers:
        return list(workers.map(lambda _index: create_attempt(), range(2)))


def _assert_one_active_draft(app, seed: dict[str, str], outcomes: list[tuple[str, str]], transition_type: str) -> str:
    """Check exactly one active reversal attempt and no premature GL entries."""
    assert [status for status, _detail in outcomes].count("created") == 1
    assert [status for status, _detail in outcomes].count("rejected") == 1
    draft_id = next(detail for status, detail in outcomes if status == "created")
    with app.app_context():
        transition = database.session.execute(
            select(DocumentTransition).where(
                DocumentTransition.source_type == "journal_entry",
                DocumentTransition.source_id == seed["source_id"],
                DocumentTransition.transition_type == transition_type,
            )
        ).scalar_one()
        draft = database.session.get(ComprobanteContable, draft_id)
        source = database.session.get(ComprobanteContable, seed["source_id"])
        active_drafts = (
            database.session.execute(
                select(ComprobanteContable).where(
                    ComprobanteContable.reversal_of == seed["source_id"],
                    ComprobanteContable.status.in_(("draft", "submitted")),
                )
            )
            .scalars()
            .all()
        )
        source_gl = database.session.execute(select(GLEntry).where(GLEntry.voucher_id == seed["source_id"])).scalars().all()
        reversal_gl = database.session.execute(select(GLEntry.id).where(GLEntry.voucher_id == draft_id)).first()

    assert transition.target_id == draft_id
    assert draft is not None and draft.status == "draft"
    assert source is not None and source.status == "submitted"
    assert len(active_drafts) == 1 and active_drafts[0].id == draft_id
    assert {(entry.account_code, entry.debit, entry.credit) for entry in source_gl} == {
        (seed["debit_account"], Decimal("25.00"), Decimal("0.00")),
        (seed["credit_account"], Decimal("0.00"), Decimal("25.00")),
    }
    assert reversal_gl is None
    return draft_id


def _assert_reversal_history(app, seed: dict[str, str], first_draft_id: str, retry_draft_id: str) -> None:
    """Ensure the rejected event remains and the concurrent retry owns the next slot."""
    with app.app_context():
        transitions = (
            database.session.execute(
                select(DocumentTransition).where(
                    DocumentTransition.source_type == "journal_entry",
                    DocumentTransition.source_id == seed["source_id"],
                )
            )
            .scalars()
            .all()
        )
        drafts = (
            database.session.execute(select(ComprobanteContable).where(ComprobanteContable.reversal_of == seed["source_id"]))
            .scalars()
            .all()
        )
        reversal_gl = database.session.execute(
            select(GLEntry.id).where(GLEntry.voucher_id.in_((first_draft_id, retry_draft_id)))
        ).first()

    assert len(drafts) == 2
    assert {transition.target_id: transition.transition_type for transition in transitions} == {
        first_draft_id: "reversal",
        retry_draft_id: "reversal_retry_00001",
    }
    assert {draft.id: draft.status for draft in drafts} == {first_draft_id: "rejected", retry_draft_id: "draft"}
    assert reversal_gl is None


def test_concurrent_reversal_requests_create_one_draft_and_transition(concurrent_reversal_scenario):
    """Source locking and the unique transition prevent duplicate posted intent."""
    app, seed = concurrent_reversal_scenario
    first_outcomes = _run_concurrent_attempts(app, seed, "Concurrent reversal request")
    first_draft_id = _assert_one_active_draft(app, seed, first_outcomes, "reversal")
    with app.app_context():
        reject_journal_draft(first_draft_id, user_id=seed["user_id"])

    retry_outcomes = _run_concurrent_attempts(app, seed, "Concurrent retry after rejection")
    retry_draft_id = _assert_one_active_draft(app, seed, retry_outcomes, "reversal_retry_00001")
    _assert_reversal_history(app, seed, first_draft_id, retry_draft_id)
