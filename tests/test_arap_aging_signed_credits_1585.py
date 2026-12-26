# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Aging retains signed credit balances and keeps AP/AR outputs aligned (#1585)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from html.parser import HTMLParser
from uuid import uuid4

import pytest
from flask_login import login_user
from sqlalchemy import select

from cacao_accounting.database import (
    ARAPLedgerEntry,
    Accounts,
    ApprovalMatrix,
    ApprovalRequest,
    CacaoConfig,
    CompanyParty,
    DocumentRelation,
    Entity,
    Item,
    Party,
    PurchaseInvoiceItem,
    PurchaseInvoice,
    SalesInvoice,
    SalesInvoiceItem,
    PaymentTerms,
    User,
    Warehouse,
    database,
)
from cacao_accounting.document_flow.payment import compute_outstanding_amount
from cacao_accounting.query_tools.handlers.aging import AgingQuery, get_aging_result
from cacao_accounting.reportes.services import AgingFilters, SubledgerFilters, get_aging_report, get_ar_ap_subledger

AS_OF = date(2026, 6, 30)
DESKTOP = os.environ.get("CACAO_ACCOUNTING_DESKTOP", "").strip().lower() in {"1", "true", "yes", "on"}


class _ReportRows(HTMLParser):
    """Capture visible table-row text without depending on markup whitespace."""

    def __init__(self) -> None:
        super().__init__()
        self.rows: list[str] = []
        self._current_row: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Start collecting one rendered report row."""
        del attrs
        if tag == "tr":
            self._current_row = []

    def handle_data(self, data: str) -> None:
        """Collect nonempty text inside the current row."""
        if self._current_row is not None and data.strip():
            self._current_row.append(data.strip())

    def handle_endtag(self, tag: str) -> None:
        """Save a row when its visible cells are complete."""
        if tag == "tr" and self._current_row is not None:
            self.rows.append(" ".join(self._current_row))
            self._current_row = None


def _party_id(party_type: str) -> str:
    """Return the seeded customer or supplier used by the isolated fixture."""
    code = "CLI001" if party_type == "customer" else "PRV001"
    return str(database.session.execute(select(Party.id).filter_by(code=code)).scalar_one())


@dataclass(frozen=True)
class _DocumentOptions:
    """Optional credit, company and currency facts for an aging fixture row."""

    credit: bool = False
    company: str = "cacao"
    transaction_currency: str = "NIO"
    base_amount: str | None = None
    reversal_of: str | None = None
    document_type: str | None = None


def _document(
    party_type: str,
    amount: str,
    posting_date: date,
    *,
    options: _DocumentOptions = _DocumentOptions(),
):
    """Persist one posted AR/AP document with company-currency amounts."""
    credit = options.credit
    company = options.company
    transaction_currency = options.transaction_currency
    base_amount = options.base_amount or amount
    party_id = _party_id(party_type)
    document_type = options.document_type or (
        ("sales" if party_type == "customer" else "purchase") + ("_credit_note" if credit else "_invoice")
    )
    fields = {
        "company": company,
        "document_type": document_type,
        "is_return": False,
        "posting_date": posting_date,
        "docstatus": 1,
        "total": Decimal(amount),
        "grand_total": Decimal(amount),
        "base_total": Decimal(base_amount),
        "base_grand_total": Decimal(base_amount),
        "transaction_currency": transaction_currency,
        "base_currency": "NIO",
        "exchange_rate": Decimal(base_amount) / Decimal(amount),
        "reversal_of": options.reversal_of,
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


def _credit_note_line(party_type: str, note: SalesInvoice | PurchaseInvoice):
    """Build a 20-unit credit line against the fixture's 100-unit source."""
    item = database.session.execute(select(Item).filter_by(code="ART01")).scalar_one()
    warehouse = database.session.execute(select(Warehouse).filter_by(company="cacao")).scalar_one()
    account_code = "4101" if party_type == "customer" else "5201"
    account = database.session.execute(select(Accounts).filter_by(entity="cacao", code=account_code)).scalar_one()
    item_fields = {
        "item_code": item.code,
        "item_name": item.name,
        "qty": Decimal("0.2"),
        "qty_in_base_uom": Decimal("0.2"),
        "uom": "UND",
        "rate": Decimal("100"),
        "amount": Decimal("20"),
        "base_amount": Decimal("20"),
        "warehouse": warehouse.code,
    }
    if party_type == "customer":
        return SalesInvoiceItem(sales_invoice_id=note.id, income_account_id=account.id, **item_fields)
    return PurchaseInvoiceItem(purchase_invoice_id=note.id, expense_account_id=account.id, **item_fields)


def _draft_linked_credit_note(party_type: str, party_id: str, source: SalesInvoice | PurchaseInvoice):
    """Create a draft credit note whose one line is linked to its source."""
    document_type = "sales_credit_note" if party_type == "customer" else "purchase_credit_note"
    common_fields = {
        "company": "cacao",
        "posting_date": date(2026, 5, 20),
        "document_date": date(2026, 5, 20),
        "docstatus": 0,
        "document_no": f"NOTE-{uuid4().hex[:8]}",
        "document_type": document_type,
        "is_return": True,
        "reversal_of": str(source.id),
        "transaction_currency": "NIO",
        "base_currency": "NIO",
        "exchange_rate": Decimal("1"),
        "total": Decimal("20"),
        "base_total": Decimal("20"),
        "grand_total": Decimal("20"),
        "base_grand_total": Decimal("20"),
        "outstanding_amount": Decimal("20"),
        "base_outstanding_amount": Decimal("20"),
    }
    if party_type == "customer":
        note = SalesInvoice(
            customer_id=party_id,
            customer_name="Cliente de prueba",
            **common_fields,
        )
    else:
        note = PurchaseInvoice(
            supplier_id=party_id,
            supplier_name="Proveedor de prueba",
            credit_note_type="commercial_adjustment",
            **common_fields,
        )
        supplier_settings = database.session.execute(
            select(CompanyParty).filter_by(company="cacao", party_id=party_id)
        ).scalar_one()
        supplier_settings.allow_purchase_invoice_without_order = True
        supplier_settings.allow_purchase_invoice_without_receipt = True
    database.session.add(note)
    database.session.flush()
    database.session.add(_credit_note_line(party_type, note))
    return note, document_type


def _approve_linked_credit_note(party_type: str, party_id: str, source: SalesInvoice | PurchaseInvoice) -> str:
    """Post a sourced credit note through the public approval workflow."""
    from cacao_accounting.approval_engine import ApprovalEngine
    from flask import current_app

    actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
    note, document_type = _draft_linked_credit_note(party_type, party_id, source)
    database.session.merge(CacaoConfig(key="approval_engine_enabled_cacao", value="true"))
    database.session.add(
        ApprovalMatrix(
            company_id="cacao",
            document_type=document_type,
            user_id=actor.id,
            min_amount=Decimal("0"),
            max_amount=Decimal("1000"),
            approval_level=1,
            enabled=True,
        )
    )
    database.session.flush()
    with current_app.test_request_context("/"):
        login_user(actor, force=True)
        assert ApprovalEngine.handle_submission(note, actor, "Nota vinculada") is True
    request = database.session.execute(
        select(ApprovalRequest).where(
            ApprovalRequest.document_type == document_type,
            ApprovalRequest.document_id == note.id,
        )
    ).scalar_one()
    relation = database.session.execute(
        select(DocumentRelation).where(
            DocumentRelation.source_id == str(source.id),
            DocumentRelation.target_id == str(note.id),
            DocumentRelation.status == "active",
            DocumentRelation.relation_type == "invoice_reversal",
        )
    ).scalar_one()
    assert request.status == "Approved"
    assert note.docstatus == 1
    assert relation.amount == Decimal("20.0000")
    return str(note.id)


def _assert_credit_report_row(response, credit_reference: str) -> None:
    """Require the readable credit reference and amount on the same rendered row."""
    rows = _ReportRows()
    rows.feed(response.get_data(as_text=True))
    credit_rows = [row for row in rows.rows if credit_reference in row]
    assert len(credit_rows) == 1
    assert "(20.00)" in credit_rows[0]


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
        credit = _document(party_type, "20", date(2026, 6, 20), options=_DocumentOptions(credit=True))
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


def test_linked_sales_debit_note_is_in_ar_subledger_and_aging(entorno_contable_aislado):
    """An open sales debit note stays visible beside the invoice it references."""
    with entorno_contable_aislado.app.app_context():
        party_id = _party_id("customer")
        invoice = _document("customer", "100", date(2026, 6, 1))
        debit_note = _document(
            "customer",
            "300",
            date(2026, 6, 20),
            options=_DocumentOptions(document_type="sales_debit_note", reversal_of=str(invoice.id)),
        )
        database.session.commit()

        filters = SubledgerFilters(company="cacao", party_type="customer", party_id=party_id, as_of_date=AS_OF)
        subledger = get_ar_ap_subledger(filters)
        aging = get_aging_report(AgingFilters(company="cacao", party_type="customer", party_id=party_id, as_of_date=AS_OF))
        subledger_by_id = {row.source_id: row.values["outstanding_amount"] for row in subledger.rows}
        aging_by_id = {row.source_id: row.values["outstanding_amount"] for row in aging.rows}

        expected = {str(invoice.id): Decimal("100"), str(debit_note.id): Decimal("300")}
        assert {key: subledger_by_id[key] for key in expected} == expected
        assert {key: aging_by_id[key] for key in expected} == expected
        assert subledger.totals["outstanding_amount"] == Decimal("400")
        assert aging.totals["total"] == Decimal("400")


@pytest.mark.parametrize("party_type", ["supplier", "customer"])
def test_negative_net_credit_is_not_truncated(entorno_contable_aislado, party_type):
    """A net creditor balance remains negative in the final bucket sum."""
    with entorno_contable_aislado.app.app_context():
        party_id = _party_id(party_type)
        _document(party_type, "100", date(2026, 6, 20))
        _document(party_type, "150", date(2026, 6, 20), options=_DocumentOptions(credit=True))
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
            options=_DocumentOptions(credit=True, reversal_of=str(invoice.id)),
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
@pytest.mark.skipif(DESKTOP, reason="El flujo de aprobación solo está habilitado en modo Cloud.")
def test_approved_linked_credit_reduces_aging_once(entorno_contable_aislado, party_type):
    """Approved linked credit notes reduce the source invoice once in AP and AR."""
    with entorno_contable_aislado.app.app_context():
        party_id = _party_id(party_type)
        invoice_date = date(2026, 5, 1)
        invoice = _document(party_type, "100", invoice_date)
        item = database.session.execute(select(Item).filter_by(code="ART01")).scalar_one()
        account_code = "4101" if party_type == "customer" else "5201"
        account = database.session.execute(select(Accounts).filter_by(entity="cacao", code=account_code)).scalar_one()
        item_fields = {
            "item_code": item.code,
            "item_name": item.name,
            "qty": Decimal("1"),
            "qty_in_base_uom": Decimal("1"),
            "uom": "UND",
            "rate": Decimal("100"),
            "amount": Decimal("100"),
            "base_amount": Decimal("100"),
        }
        if party_type == "customer":
            database.session.add(SalesInvoiceItem(sales_invoice_id=invoice.id, income_account_id=account.id, **item_fields))
        else:
            supplier_settings = database.session.execute(
                select(CompanyParty).filter_by(company="cacao", party_id=party_id)
            ).scalar_one()
            supplier_settings.allow_purchase_invoice_without_order = True
            supplier_settings.allow_purchase_invoice_without_receipt = True
            database.session.add(
                PurchaseInvoiceItem(purchase_invoice_id=invoice.id, expense_account_id=account.id, **item_fields)
            )
        database.session.commit()
        _approve_linked_credit_note(party_type, party_id, invoice)
        database.session.commit()

        report = get_aging_report(
            # Relation timestamps come from the database clock; use a stable
            # cutoff after the persisted posting event in every environment.
            AgingFilters(company="cacao", party_type=party_type, party_id=party_id, as_of_date=date(2099, 12, 31))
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
            options=_DocumentOptions(credit=True, reversal_of=str(invoice.id)),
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
        assert ARAPLedgerEntry.document_balance(credit.document_type, str(credit.id)) == Decimal("-20.0000")
        assert compute_outstanding_amount(credit, as_of_date=AS_OF, signed=True) == Decimal("-10.0000")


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
            options=_DocumentOptions(credit=True, reversal_of=str(invoice.id)),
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
        credit = _document(party_type, "20", date(2026, 1, 15), options=_DocumentOptions(credit=True))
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
                amount=Decimal("10"),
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
                document_amount=Decimal("5"),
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
        february_open_amounts = {row.source_id: row.values["outstanding_amount"] for row in february_after_application.rows}

        assert january_after_application.totals == january_before_application.totals
        assert january_after_application.totals["total"] == Decimal("80")
        assert february_after_application.totals["total"] == Decimal("80")
        assert february_open_amounts == {
            str(invoice.id): Decimal("90.0000"),
            str(credit.id): Decimal("-10.0000"),
        }


@pytest.mark.parametrize(("party_type", "path"), [("supplier", "/reports/ap-aging"), ("customer", "/reports/ar-aging")])
def test_aging_http_reports_include_credit_rows(entorno_contable_aislado, monkeypatch, party_type, path):
    """Official AP and AR report routes render the shared signed aging result."""
    from cacao_accounting.reportes import routes

    scenario = entorno_contable_aislado
    with scenario.app.app_context():
        party_id = _party_id(party_type)
        party = database.session.get(Party, party_id)
        assert party is not None
        party_label = f"{party.code} - {party.name}"
        _document(party_type, "100", date(2026, 4, 16))
        credit = _document(party_type, "20", date(2026, 6, 20), options=_DocumentOptions(credit=True))
        credit.document_no = f"QA01-CN-{uuid4().hex[:8]}"
        credit_reference = credit.document_no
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
    _assert_credit_report_row(response, credit_reference)
    body = response.get_data(as_text=True)
    assert party_label in body
    assert "NIO 100.00" in body
    assert "NIO 80.00" in body
    assert "100.00000000" not in body


def test_accounts_payable_http_shows_distinct_readable_party_reference(entorno_contable_aislado, monkeypatch):
    """The AP report shows a short party code and a readable reference separately."""
    from cacao_accounting.reportes import routes

    scenario = entorno_contable_aislado
    with scenario.app.app_context():
        party_id = _party_id("supplier")
        party = database.session.get(Party, party_id)
        assert party is not None
        party_label = f"{party.code} - {party.name}"
        invoice = _document("supplier", "100", date(2026, 4, 16))
        invoice.document_no = f"QA01-PI-{uuid4().hex[:8]}"
        database.session.commit()
        admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        admin_id = str(admin.id)
        auth_version = admin.auth_version

    monkeypatch.setattr(routes, "_resolve_as_of_date", lambda _company: AS_OF)
    client = scenario.app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = admin_id
        session["_auth_version"] = auth_version

    response = client.get(f"/reports/accounts-payable?company=cacao&party_id={party_id}")

    assert response.status_code == 200
    rows = _ReportRows()
    rows.feed(response.get_data(as_text=True))
    headers = rows.rows[0]
    assert "Tercero" in headers
    assert "Referencia del tercero" in headers
    assert "NIO 100.00" in rows.rows[1]
    assert "PRV001" in rows.rows[1]
    assert party_label in rows.rows[1]
    assert rows.rows[1].count(party_label) == 1


def test_accounts_receivable_http_excludes_settled_documents_at_cutoff(entorno_contable_aislado, monkeypatch):
    """El reporte HTTP excluye solo las partidas cerradas a la fecha consultada."""
    scenario = entorno_contable_aislado
    from cacao_accounting.reportes import routes

    with scenario.app.app_context():
        party_id = _party_id("customer")
        settled = _document("customer", "100", date(2026, 4, 16))
        settled.document_no = "CERRADA-2840"
        opened = _document("customer", "40", date(2026, 4, 16))
        opened.document_no = "ABIERTA-2840"
        database.session.add(
            ARAPLedgerEntry(
                company="cacao",
                ledger_type="ar",
                party_type="customer",
                party_id=party_id,
                document_type="sales_invoice",
                document_id=str(settled.id),
                document_no=settled.document_no,
                posting_date=date(2026, 5, 20),
                event_type="allocation",
                currency="NIO",
                document_amount=Decimal("-100"),
            )
        )
        database.session.commit()
        admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        admin_id, auth_version = str(admin.id), admin.auth_version
    client = scenario.app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = admin_id
        session["_auth_version"] = auth_version

    monkeypatch.setattr(routes, "_resolve_as_of_date", lambda _company: date(2026, 5, 19))
    previous = client.get(f"/reports/accounts-receivable?company=cacao&party_id={party_id}")
    monkeypatch.setattr(routes, "_resolve_as_of_date", lambda _company: date(2026, 5, 20))
    current = client.get(f"/reports/accounts-receivable?company=cacao&party_id={party_id}")
    assert previous.status_code == current.status_code == 200
    assert "CERRADA-2840" in previous.get_data(as_text=True)
    assert "CERRADA-2840" not in current.get_data(as_text=True)
    assert "ABIERTA-2840" in current.get_data(as_text=True)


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
            options=_DocumentOptions(credit=True, transaction_currency="USD", base_amount="360"),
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
        foreign = _document(party_type, "999", date(2026, 6, 20), options=_DocumentOptions(company="alpha"))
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
