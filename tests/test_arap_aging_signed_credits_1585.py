# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Aging retains signed credit balances and keeps AP/AR outputs aligned (#1585)."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from cacao_accounting.database import (
    ARAPLedgerEntry,
    CompanyParty,
    DocumentRelation,
    Entity,
    Party,
    PurchaseInvoice,
    SalesInvoice,
    PaymentTerms,
    User,
    database,
)
from cacao_accounting.query_tools.handlers.aging import AgingQuery, get_aging_result
from cacao_accounting.reportes.services import AgingFilters, SubledgerFilters, get_aging_report, get_ar_ap_subledger

AS_OF = date(2026, 6, 30)


def _party_id(party_type: str) -> str:
    """Return the seeded customer or supplier used by the isolated fixture."""
    code = "CLI001" if party_type == "customer" else "PRV001"
    return str(database.session.execute(select(Party.id).filter_by(code=code)).scalar_one())


def _document(
    party_type: str,
    amount: str,
    posting_date: date,
    *,
    credit: bool = False,
    company: str = "cacao",
    transaction_currency: str = "NIO",
    base_amount: str | None = None,
    reversal_of: str | None = None,
):
    """Persist one posted invoice or credit note with company-currency amounts."""
    party_id = _party_id(party_type)
    document_type = ("sales" if party_type == "customer" else "purchase") + ("_credit_note" if credit else "_invoice")
    fields = {
        "company": company,
        "document_type": document_type,
        "is_return": False,
        "posting_date": posting_date,
        "docstatus": 1,
        "total": Decimal(amount),
        "grand_total": Decimal(amount),
        "base_total": Decimal(base_amount or amount),
        "base_grand_total": Decimal(base_amount or amount),
        "transaction_currency": transaction_currency,
        "base_currency": "NIO",
        "exchange_rate": Decimal(base_amount or amount) / Decimal(amount),
        "reversal_of": reversal_of,
    }
    if party_type == "customer":
        fields["customer_id"] = party_id
        fields["customer_name"] = "Cliente de prueba"
        document = SalesInvoice(**fields)
        ledger_type = "ar"
    else:
        fields["supplier_id"] = party_id
        fields["supplier_name"] = "Proveedor de prueba"
        document = PurchaseInvoice(**fields)
        ledger_type = "ap"
    database.session.add(document)
    database.session.flush()
    database.session.add(
        ARAPLedgerEntry(
            company=company,
            ledger_type=ledger_type,
            party_type=party_type,
            party_id=party_id,
            document_type=document_type,
            document_id=str(document.id),
            document_no=document.document_no or str(document.id),
            posting_date=posting_date,
            event_type="opening",
            currency="NIO",
            document_amount=-Decimal(amount) if credit else Decimal(amount),
        )
    )
    database.session.flush()
    return document


def _aging(party_type: str, party_id: str):
    """Read the canonical aging output for one party and cutoff."""
    return get_aging_report(AgingFilters(company="cacao", party_type=party_type, party_id=party_id, as_of_date=AS_OF))


def _set_party_terms(party_id: str, due_days: int) -> None:
    """Set the active company terms used to derive invoice due dates."""
    terms = PaymentTerms(name=f"Aging test {uuid4().hex[:10]}", due_days=due_days)
    database.session.add(terms)
    database.session.flush()
    link = database.session.execute(select(CompanyParty).filter_by(company="cacao", party_id=party_id)).scalar_one_or_none()
    if link is None:
        link = CompanyParty(company="cacao", party_id=party_id, is_active=True)
        database.session.add(link)
    link.payment_terms_id = terms.id


@pytest.mark.parametrize("party_type", ["supplier", "customer"])
def test_credit_note_uses_its_own_date_and_signed_bucket_totals(entorno_contable_aislado, party_type):
    """An unapplied credit note remains visible in its own bucket in AP and AR."""
    with entorno_contable_aislado.app.app_context():
        party_id = _party_id(party_type)
        _set_party_terms(party_id, 30)
        invoice = _document(party_type, "100", date(2026, 3, 17))
        credit = _document(party_type, "20", date(2026, 6, 20), credit=True)
        database.session.commit()

        report = _aging(party_type, party_id)
        rows = {row.source_id: row.values for row in report.rows}

        assert set(rows) == {str(invoice.id), str(credit.id)}
        assert rows[str(invoice.id)]["outstanding_amount"] == Decimal("100")
        assert rows[str(invoice.id)]["bucket"] == "61_90"
        assert rows[str(invoice.id)]["due_date"] == date(2026, 4, 16)
        assert rows[str(invoice.id)]["days"] == 75
        assert rows[str(credit.id)]["outstanding_amount"] == Decimal("-20")
        assert rows[str(credit.id)]["due_date"] == date(2026, 6, 20)
        assert rows[str(credit.id)]["bucket"] == "0_30"
        assert report.totals["61_90"] == Decimal("100")
        assert report.totals["0_30"] == Decimal("-20")
        assert report.totals["total"] == Decimal("80")

        subledger = get_ar_ap_subledger(
            SubledgerFilters(company="cacao", party_type=party_type, party_id=party_id, as_of_date=AS_OF)
        )
        assert sum((row.values["outstanding_amount"] for row in subledger.rows), Decimal("0")) == report.totals["total"]

        query_result = get_aging_result(
            AgingQuery(
                company_id="cacao",
                party_type=party_type,
                party_id=party_id,
                as_of_date=AS_OF,
                page=1,
                page_size=100,
            )
        )
        query_items = {item["document_no"]: item for item in query_result["items"]}
        assert {Decimal(item["outstanding"]) for item in query_items.values()} == {Decimal("100"), Decimal("-20")}
        assert Decimal(query_result["summary"]["total"]) == Decimal("80")


@pytest.mark.parametrize("party_type", ["supplier", "customer"])
def test_negative_net_credit_is_not_truncated(entorno_contable_aislado, party_type):
    """A net creditor balance remains negative in the final bucket sum."""
    with entorno_contable_aislado.app.app_context():
        party_id = _party_id(party_type)
        _document(party_type, "100", date(2026, 6, 20))
        _document(party_type, "150", date(2026, 6, 20), credit=True)
        database.session.commit()

        report = _aging(party_type, party_id)

        assert report.totals["0_30"] == Decimal("-50")
        assert report.totals["total"] == Decimal("-50")
        assert len(report.rows) == 2


@pytest.mark.parametrize("party_type", ["supplier", "customer"])
def test_applied_credit_reduces_invoice_once_and_zero_credit_is_hidden(entorno_contable_aislado, party_type):
    """An active source-to-credit relation reduces invoice balance; the settled credit is zero."""
    with entorno_contable_aislado.app.app_context():
        party_id = _party_id(party_type)
        invoice = _document(party_type, "100", date(2026, 4, 16))
        credit = _document(
            party_type,
            "20",
            date(2026, 6, 20),
            credit=True,
            reversal_of=str(invoice.id),
        )
        database.session.add(
            DocumentRelation(
                source_type=invoice.document_type,
                source_id=str(invoice.id),
                target_type=credit.document_type,
                target_id=str(credit.id),
                company="cacao",
                qty=Decimal("1"),
                amount=Decimal("20"),
                relation_type="invoice_reversal",
                status="active",
                created=datetime(2026, 6, 20, tzinfo=timezone.utc),
            )
        )
        database.session.commit()

        report = _aging(party_type, party_id)

        assert len(report.rows) == 1
        assert report.rows[0].source_id == str(invoice.id)
        assert report.rows[0].values["outstanding_amount"] == Decimal("80")
        assert report.totals["61_90"] == Decimal("80")
        assert report.totals["total"] == Decimal("80")


@pytest.mark.parametrize("party_type", ["supplier", "customer"])
def test_posted_linked_credit_closes_once_through_document_service(entorno_contable_aislado, party_type):
    """Posting a linked return through its document service applies it once in AP and AR."""
    with entorno_contable_aislado.app.app_context():
        party_id = _party_id(party_type)
        as_of_date = datetime.now(timezone.utc).date()
        invoice_date = as_of_date.replace(day=1)
        invoice = _document(party_type, "100", invoice_date)
        credit = _document(party_type, "20", as_of_date, credit=True, reversal_of=str(invoice.id))
        database.session.commit()

        if party_type == "supplier":
            from cacao_accounting.compras.services import _persist_purchase_reversal_relation

            _persist_purchase_reversal_relation(credit)
        else:
            from cacao_accounting.ventas.services import _persist_sales_reversal_relation

            _persist_sales_reversal_relation(credit)
        database.session.commit()

        report = get_aging_report(
            AgingFilters(company="cacao", party_type=party_type, party_id=party_id, as_of_date=as_of_date)
        )

        assert len(report.rows) == 1
        assert report.rows[0].source_id == str(invoice.id)
        assert report.rows[0].values["outstanding_amount"] == Decimal("80.0000")
        assert report.totals["total"] == Decimal("80.0000")


@pytest.mark.parametrize("party_type", ["supplier", "customer"])
def test_linked_partial_credit_keeps_only_its_open_remainder(entorno_contable_aislado, party_type):
    """A linked credit note keeps its unapplied signed remainder visible."""
    with entorno_contable_aislado.app.app_context():
        party_id = _party_id(party_type)
        invoice = _document(party_type, "100", date(2026, 4, 16))
        credit = _document(
            party_type,
            "20",
            date(2026, 6, 20),
            credit=True,
            reversal_of=str(invoice.id),
        )
        database.session.add(
            DocumentRelation(
                source_type=invoice.document_type,
                source_id=str(invoice.id),
                target_type=credit.document_type,
                target_id=str(credit.id),
                company="cacao",
                qty=Decimal("1"),
                amount=Decimal("10"),
                relation_type="invoice_reversal",
                status="active",
                created=datetime(2026, 6, 20, tzinfo=timezone.utc),
            )
        )
        database.session.commit()

        report = _aging(party_type, party_id)
        open_amounts = {row.source_id: row.values["outstanding_amount"] for row in report.rows}

        assert open_amounts == {str(invoice.id): Decimal("90.0000"), str(credit.id): Decimal("-10.0000")}
        assert report.totals["total"] == Decimal("80.0000")


@pytest.mark.parametrize("party_type", ["supplier", "customer"])
def test_credit_posted_after_cutoff_does_not_rewrite_historical_aging(entorno_contable_aislado, party_type):
    """A credit note posted later changes the source invoice only from its posting date."""
    with entorno_contable_aislado.app.app_context():
        party_id = _party_id(party_type)
        invoice = _document(party_type, "100", date(2026, 1, 10))
        database.session.commit()
        january = get_aging_report(
            AgingFilters(
                company="cacao",
                party_type=party_type,
                party_id=party_id,
                as_of_date=date(2026, 1, 31),
            )
        )
        credit = _document(
            party_type,
            "20",
            date(2026, 2, 5),
            credit=True,
            reversal_of=str(invoice.id),
        )
        database.session.add(
            DocumentRelation(
                source_type=invoice.document_type,
                source_id=str(invoice.id),
                target_type=credit.document_type,
                target_id=str(credit.id),
                company="cacao",
                qty=Decimal("1"),
                amount=Decimal("20"),
                relation_type="invoice_reversal",
                status="active",
                created=datetime(2026, 2, 5, tzinfo=timezone.utc),
            )
        )
        database.session.commit()
        february = get_aging_report(
            AgingFilters(
                company="cacao",
                party_type=party_type,
                party_id=party_id,
                as_of_date=date(2026, 2, 5),
            )
        )

        assert january.totals["total"] == Decimal("100")
        assert february.totals["total"] == Decimal("80")
        assert [row.source_id for row in february.rows] == [str(invoice.id)]


@pytest.mark.parametrize("party_type", ["supplier", "customer"])
def test_credit_application_after_cutoff_keeps_prior_document_buckets(entorno_contable_aislado, party_type):
    """A later application must not reduce the invoice or credit in an earlier cutoff."""
    with entorno_contable_aislado.app.app_context():
        party_id = _party_id(party_type)
        invoice = _document(party_type, "100", date(2026, 1, 10))
        credit = _document(party_type, "20", date(2026, 1, 15), credit=True)
        database.session.commit()
        january_before_application = get_aging_report(
            AgingFilters(
                company="cacao",
                party_type=party_type,
                party_id=party_id,
                as_of_date=date(2026, 1, 31),
            )
        )

        database.session.add(
            DocumentRelation(
                source_type=invoice.document_type,
                source_id=str(invoice.id),
                target_type=credit.document_type,
                target_id=str(credit.id),
                company="cacao",
                qty=Decimal("1"),
                amount=Decimal("20"),
                relation_type="invoice_reversal",
                status="active",
                created=datetime(2026, 2, 5, tzinfo=timezone.utc),
            )
        )
        database.session.add(
            ARAPLedgerEntry(
                company="cacao",
                ledger_type="ap" if party_type == "supplier" else "ar",
                party_type=party_type,
                party_id=party_id,
                document_type=credit.document_type,
                document_id=str(credit.id),
                document_no=credit.document_no or str(credit.id),
                posting_date=date(2026, 2, 5),
                event_type="allocation",
                currency="NIO",
                document_amount=Decimal("20"),
            )
        )
        database.session.commit()
        january_after_application = get_aging_report(
            AgingFilters(
                company="cacao",
                party_type=party_type,
                party_id=party_id,
                as_of_date=date(2026, 1, 31),
            )
        )
        february_after_application = get_aging_report(
            AgingFilters(
                company="cacao",
                party_type=party_type,
                party_id=party_id,
                as_of_date=date(2026, 2, 5),
            )
        )

        assert january_after_application.totals == january_before_application.totals
        assert january_after_application.totals["total"] == Decimal("80")
        assert february_after_application.totals["total"] == Decimal("80")


@pytest.mark.parametrize(("party_type", "path"), [("supplier", "/reports/ap-aging"), ("customer", "/reports/ar-aging")])
def test_aging_http_reports_include_credit_rows(entorno_contable_aislado, monkeypatch, party_type, path):
    """Official AP and AR report routes render the shared signed aging result."""
    from cacao_accounting.reportes import routes

    scenario = entorno_contable_aislado
    with scenario.app.app_context():
        party_id = _party_id(party_type)
        _document(party_type, "100", date(2026, 4, 16))
        credit = _document(party_type, "20", date(2026, 6, 20), credit=True)
        credit_id = str(credit.id)
        database.session.commit()
        admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        admin_id = str(admin.id)
        auth_version = admin.auth_version

    monkeypatch.setattr(routes, "_resolve_as_of_date", lambda _company: AS_OF)
    client = scenario.app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = admin_id
        session["_auth_version"] = auth_version

    response = client.get(f"{path}?company=cacao&party_id={party_id}")

    assert response.status_code == 200
    assert credit_id.encode() in response.data
    assert b"(20.00)" in response.data


@pytest.mark.parametrize("party_type", ["supplier", "customer"])
def test_query_aging_converts_foreign_currency_and_filters_company(entorno_contable_aislado, party_type):
    """Base totals use the document conversion and never include another company."""
    with entorno_contable_aislado.app.app_context():
        party_id = _party_id(party_type)
        invoice = _document(party_type, "100", date(2026, 6, 20))
        credit = _document(
            party_type,
            "10",
            date(2026, 6, 20),
            credit=True,
            transaction_currency="USD",
            base_amount="360",
        )
        if database.session.execute(select(Entity).filter_by(code="alpha")).scalar_one_or_none() is None:
            database.session.add(
                Entity(
                    code="alpha",
                    name="Alpha",
                    company_name="Alpha SA",
                    tax_id=f"A-{uuid4().hex[:8]}",
                    currency="USD",
                    enabled=True,
                    status="default",
                )
            )
            database.session.flush()
        foreign = _document(party_type, "999", date(2026, 6, 20), company="alpha")
        database.session.commit()

        result = get_aging_result(
            AgingQuery(
                company_id="cacao",
                party_type=party_type,
                party_id=party_id,
                as_of_date=AS_OF,
                page=1,
                page_size=100,
            )
        )
        items = {item["document_no"]: item for item in result["items"]}

        assert set(items) == {invoice.document_no or str(invoice.id), credit.document_no or str(credit.id)}
        assert Decimal(result["summary"]["total"]) == Decimal("-260")
        assert Decimal(items[credit.document_no or str(credit.id)]["outstanding"]) == Decimal("-10")
        assert Decimal(items[credit.document_no or str(credit.id)]["base_outstanding"]) == Decimal("-360")
        assert foreign.company == "alpha"
        assert result["summary_currency"] == "NIO"
