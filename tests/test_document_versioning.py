# SPDX-License-Identifier: Apache-2.0
"""Regression coverage for optimistic locking shared by document edit flows."""

from __future__ import annotations

from flask import get_flashed_messages
from types import SimpleNamespace

from cacao_accounting.document_versioning import check_document_version, commit_document_edit
from cacao_accounting.database import Entity, PurchaseOrder, database


def _assert_stale_edit_flash():
    """Require the user-facing stale-edit conflict, not merely a redirect."""
    messages = get_flashed_messages(with_categories=True)

    assert len(messages) == 1
    category, message = messages[0]
    assert category == "danger"
    assert "modificado por otro usuario" in message


def _purchase_order(app) -> str:
    """Create a minimal persisted document for version conflict checks."""
    with app.app_context():
        company = "VERSION-LOCK"
        if database.session.get(Entity, company) is None:
            database.session.add(
                Entity(
                    code=company,
                    name="Version Lock",
                    company_name="Version Lock",
                    tax_id="J-VERSION-LOCK",
                    currency="NIO",
                    enabled=True,
                )
            )
            database.session.flush()
        document = PurchaseOrder(company=company, remarks="original")
        database.session.add(document)
        database.session.commit()
        return document.id


def test_version_guard_fails_closed_for_missing_invalid_and_stale_values(app):
    """A form must echo the current positive version before edits proceed."""
    with app.app_context(), app.test_request_context("/edit", method="POST"):
        document = SimpleNamespace(version=3)
        assert check_document_version(document, "3")
        assert not check_document_version(document, None)
        assert not check_document_version(document, "invalid")
        assert not check_document_version(document, "2")


def test_versioned_commit_reports_concurrent_writer_and_preserves_winner(app):
    """A writer that loses after the guard receives a conflict without overwriting."""
    from sqlalchemy.orm import Session

    document_id = _purchase_order(app)
    with app.app_context():
        stale = database.session.get(PurchaseOrder, document_id)
        winner_session = Session(bind=database.engine)
        winner = winner_session.get(PurchaseOrder, document_id)
        winner.remarks = "winner"
        winner_session.commit()
        winner_session.close()

        stale.remarks = "stale writer"
        with app.test_request_context("/edit", method="POST"):
            assert not commit_document_edit()
            _assert_stale_edit_flash()

        database.session.expire_all()
        persisted = database.session.get(PurchaseOrder, document_id)
        assert persisted.remarks == "winner"
        assert persisted.version == 2


def test_sales_request_stale_form_is_rejected_before_mutation(app):
    """The O2C edit handler checks the submitted snapshot before changing lines."""
    from cacao_accounting.ventas import services as sales_services

    with app.app_context(), app.test_request_context("/edit", method="POST"):
        document = SimpleNamespace(id="stale-sales-request", version=2)
        response = sales_services._handle_sales_request_update(
            document,
            {"version": "1"},
            "ventas.ventas_pedido_venta",
            document.id,
        )
        assert response.status_code == 302
        _assert_stale_edit_flash()


def test_stock_entry_stale_form_is_rejected_before_validation(app):
    """The I2F route rejects stale snapshots before validating or saving lines."""
    from cacao_accounting.inventario import routes as inventory_routes

    class UnexpectedFormValidation:
        """Fail if stale data reaches form validation."""

        def validate(self):
            raise AssertionError("stale form reached validation")

    with app.app_context(), app.test_request_context("/edit", method="POST", data={"version": "1"}):
        document = SimpleNamespace(id="stale-stock-entry", version=2)
        response = inventory_routes._submit_stock_entry_edit(document, UnexpectedFormValidation())
        assert response.status_code == 302
        _assert_stale_edit_flash()


def test_cash_voucher_stale_form_is_rejected_before_service_call(app):
    """The CTM edit handler rejects a stale voucher before validating amounts."""
    from cacao_accounting.bancos import routes as cash_routes

    with app.app_context(), app.test_request_context("/edit", method="POST", data={"version": "1"}):
        document = SimpleNamespace(version=2)
        response = cash_routes._update_petty_cash_voucher_from_request(document)
        assert response.status_code == 302
        _assert_stale_edit_flash()


def test_transaction_form_header_renders_version_only_for_edits(app):
    """Shared transaction forms submit a version snapshot on edit, not creation."""
    with app.app_context():
        template = app.jinja_env.from_string(
            '{% import "transaction_form_macros.html" as forms %}'
            '<form>{{ forms.transaction_form_header("Documento", document_version=version) }}</form>'
        )
        assert 'name="version" value="7"' in template.render(version=7)
        assert 'name="version"' not in template.render(version=None)
