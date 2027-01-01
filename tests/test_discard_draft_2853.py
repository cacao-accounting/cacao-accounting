"""Descarte de borradores sin posteo en los tres módulos."""

from datetime import date

import pytest
from flask_login import login_user

from cacao_accounting.database import GLEntry, StockLedgerEntry, User, database
from cacao_accounting.document_flow.discard import KINDS, discard_draft
from cacao_accounting.document_flow.registry import get_document_type


def test_discard_all_kinds(entorno_contable_aislado):
    """Conservar cada documento, rechazar repeticiones y no crear asientos."""
    app = entorno_contable_aislado.app
    with app.test_request_context("/"):
        actor = database.session.query(User).filter_by(user="admin").one()
        login_user(actor)
        gl = database.session.query(GLEntry).count()
        stock = database.session.query(StockLedgerEntry).count()
        macro = app.jinja_env.get_template("macros.html").module.discard_button
        for kind in sorted(KINDS):
            model = get_document_type(kind).header_model
            doc = model(company="cacao", posting_date=date(2026, 5, 1), docstatus=0)
            if hasattr(model, "document_type"):
                doc.document_type = kind
            if kind == "stock_entry":
                doc.purpose = "material_receipt"
            database.session.add(doc)
            database.session.flush()
            version = doc.version
            form = str(macro(kind, doc))
            assert doc.id in form and 'name="version"' in form and 'name="csrf_token"' in form
            with pytest.raises(PermissionError):
                discard_draft(kind, "empresa-ajena", doc.id, version, "ajeno")
            with pytest.raises(ValueError):
                discard_draft(kind, "cacao", doc.id, version + 1, "incorrecto")
            result = discard_draft(kind, "cacao", doc.id, version, "duplicado")
            assert result["docstatus"] == doc.docstatus == 2
            assert not str(macro(kind, doc)).strip()
            assert doc.cancel_reason == "duplicado" and doc.cancelled_by == actor.id
            with pytest.raises(ValueError):
                discard_draft(kind, "cacao", doc.id, version, "repetición")
        assert database.session.query(GLEntry).count() == gl
        assert database.session.query(StockLedgerEntry).count() == stock
        database.session.rollback()


def test_discard_http(entorno_contable_aislado):
    """Comprobar la ruta POST autenticada y la vigencia de la versión."""
    from flask import url_for

    app = entorno_contable_aislado.app
    with app.test_request_context("/"):
        actor = database.session.query(User).filter_by(user="admin").one()
        model = get_document_type("purchase_order").header_model
        doc = model(company="cacao", posting_date=date(2026, 5, 1), docstatus=0)
        database.session.add(doc)
        database.session.commit()
        url = url_for("cacao_app.discard_document", kind="purchase_order", identifier=doc.id)
        data = dict(company="cacao", confirm=doc.id, reason="duplicado", version=str(doc.version))
        actor_id = str(actor.id)
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = actor_id
        session["_fresh"] = True
    assert client.post(url, data=dict(data, confirm="otro")).status_code == 400
    assert client.post(url, data=data).status_code == 303
    assert client.post(url, data=data).status_code == 409


@pytest.mark.parametrize("kind,side", [("sales_invoice", "customer"), ("purchase_invoice", "supplier")])
def test_no_discarded_invoice_at_prior_cutoff(entorno_contable_aislado, kind, side):
    """A discarded draft never existed in a ledger, unlike a later cancellation."""
    from datetime import datetime, timezone
    from cacao_accounting.reportes.services import SubledgerFilters, get_ar_ap_subledger

    with entorno_contable_aislado.app.test_request_context("/"):
        login_user(database.session.query(User).filter_by(user="admin").one())
        model = get_document_type(kind).header_model
        common = dict(company="cacao", posting_date=date(2026, 5, 1), transaction_currency="NIO", grand_total=100)
        draft = model(**common, docstatus=0)
        cancelled = model(**common, docstatus=2, cancelled_at=datetime(2026, 6, 1, tzinfo=timezone.utc))
        database.session.add_all([draft, cancelled])
        database.session.flush()
        discard_draft(kind, "cacao", draft.id, draft.version, "QA")
        report = get_ar_ap_subledger(SubledgerFilters(company="cacao", party_type=side, as_of_date=date(2026, 5, 31)))
        assert {row.source_id for row in report.rows} == {cancelled.id}
