# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2414: el asistente enlaza el comprobante de una aplicación recurrente pendiente."""

from __future__ import annotations

from datetime import date
from html.parser import HTMLParser
from uuid import uuid4

from sqlalchemy import select

from cacao_accounting.database import (
    AccountingPeriod,
    Book,
    ComprobanteContable,
    PeriodCloseRun,
    RecurringJournalApplication,
    RecurringJournalTemplate,
    User,
    database,
)


class _AnchorTextParser(HTMLParser):
    """Collect rendered anchor destinations and labels."""

    def __init__(self) -> None:
        super().__init__()
        self.links: list[tuple[str, str]] = []
        self._href: str | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            self._href = dict(attrs).get("href")
            self._text = []

    def handle_data(self, data: str) -> None:
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._href is not None:
            self.links.append((self._href, "".join(self._text).strip()))
            self._href = None
            self._text = []


def _contains_pending_journal_link(body: str, journal_id: str) -> bool:
    """Return whether the rendered pending label links to its journal."""
    parser = _AnchorTextParser()
    parser.feed(body)
    return (f"/accounting/journal/{journal_id}", "Pendiente") in parser.links


def test_asistente_enlaza_comprobante_pendiente(entorno_contable_aislado):
    """La aplicación pending conserva acceso directo a su comprobante."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:6]
    with app.app_context():
        period = database.session.execute(select(AccountingPeriod).filter_by(entity="cacao", name="Mayo 2026")).scalar_one()
        book = database.session.execute(select(Book).filter_by(code="DEFAULT_BOOK")).scalar_one()
        template = RecurringJournalTemplate(
            company="cacao",
            ledger_id=book.id,
            code=f"PEND-2414-{suffix}",
            name="Plantilla pendiente 2414",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 12, 31),
            frequency="monthly",
            currency="NIO",
            status="approved",
            docstatus=1,
        )
        journal = ComprobanteContable(
            entity="cacao",
            book="DEFAULT_BOOK",
            date=period.end,
            document_no=f"JRN-2414-{suffix}",
            memo="Comprobante pendiente",
        )
        database.session.add_all([template, journal])
        database.session.flush()
        run = PeriodCloseRun(company="cacao", period_id=period.id, run_status="open")
        database.session.add(run)
        database.session.flush()
        database.session.add(
            RecurringJournalApplication(
                company="cacao",
                ledger_id=book.id,
                template_id=template.id,
                fiscal_year=str(period.fiscal_year_id),
                accounting_period_id=period.id,
                accounting_period=period.name,
                application_date=period.end,
                status="pending",
                journal_id=journal.id,
            )
        )
        admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        database.session.commit()
        run_id, journal_id = str(run.id), str(journal.id)
        admin_id = str(admin.id)

    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = admin_id
        session["_fresh"] = True

    response = client.get(f"/accounting/period-close/monthly/{run_id}")

    assert response.status_code == 200
    assert _contains_pending_journal_link(response.get_data(as_text=True), journal_id)
