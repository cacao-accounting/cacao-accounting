"""Cross-company dimensions are rejected at journal and payment boundaries."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.api.line_import import (
    _validate_import_row,
)
from cacao_accounting.api.line_import_registry import LineImportSchemaRegistry
from cacao_accounting.contabilidad.journal_service import (
    JournalValidationError,
    create_journal_draft,
)
from cacao_accounting.contabilidad.posting_service import (
    PostingError,
    post_comprobante_contable,
    post_payment_entry,
)
from cacao_accounting.database import (
    Bank,
    BankAccount,
    Accounts,
    ComprobanteContable,
    ComprobanteContableDetalle,
    Entity,
    GLEntry,
    PaymentEntry,
    Project,
    Unit,
    User,
    database,
)
from cacao_accounting.document_flow.service import DocumentFlowError, create_target_document
from cacao_accounting.approval_engine import approved_execution
from cacao_accounting.internal_control_service import audit_actor


def _foreign_company() -> None:
    """Ensure a second company exists for ownership isolation scenarios."""
    if database.session.query(Entity).filter_by(code="alpha").one_or_none() is not None:
        return
    database.session.add(
        Entity(
            code="alpha",
            name="Alpha",
            company_name="Alpha SA",
            tax_id=f"J-{uuid4().hex[:8]}",
            currency="NIO",
            enabled=True,
            status="default",
        )
    )
    database.session.flush()


def _foreign_reference(dimension: str) -> str:
    """Create a valid bank or analytical reference owned by a second company."""
    _foreign_company()
    suffix = uuid4().hex[:8]
    if dimension == "bank_account":
        bank = Bank(name=f"Banco {suffix}")
        database.session.add(bank)
        database.session.flush()
        reference = BankAccount(company="alpha", bank_id=bank.id, account_name=f"Cuenta {suffix}")
    elif dimension == "unit":
        reference = Unit(code=f"U{suffix}", name="Sucursal Alpha", entity="alpha")
    else:
        reference = Project(code=f"P{suffix}", name="Proyecto Alpha", entity="alpha")
    database.session.add(reference)
    database.session.flush()
    return str(reference.id) if dimension == "bank_account" else reference.code


@pytest.mark.parametrize(("company", "error_text"), [("cacao", "cuenta bancaria"), (None, "compañía")])
def test_pago_destino_rechaza_cuenta_ajena_o_contexto_ausente(entorno_contable, company, error_text):
    """The payment service rejects a foreign bank account or missing company."""
    with entorno_contable.app.app_context():
        account_id = _foreign_reference("bank_account")
        payment_count = database.session.query(PaymentEntry).count()

        with pytest.raises(DocumentFlowError, match=error_text):
            create_target_document(
                {
                    "target_document_type": "payment_entry",
                    "company": company,
                    "posting_date": "2026-05-15",
                    "payment_type": "receive",
                    "bank_account_id": account_id,
                    "lines": [{}],
                }
            )

        assert database.session.query(PaymentEntry).count() == payment_count


@pytest.mark.parametrize("dimension", ["bank_account", "unit", "project"])
def test_diario_rechaza_dimensiones_ajenas_al_validar_linea(entorno_contable, dimension):
    """Journal creation rejects a foreign dimension before persisting a draft."""
    with entorno_contable.app.app_context():
        value = _foreign_reference(dimension)
        actor_id = str(database.session.query(User.id).filter_by(user="admin").scalar())
        journal_count = database.session.query(ComprobanteContable).count()

        with pytest.raises(JournalValidationError, match="compañía del comprobante"):
            create_journal_draft(
                {
                    "company": "cacao",
                    "posting_date": "2026-05-15",
                    "transaction_currency": "NIO",
                    "lines": [
                        {"account": "1101", "debit": "10", "credit": "0", dimension: value},
                        {"account": "4101", "debit": "0", "credit": "10"},
                    ],
                },
                user_id=actor_id,
                assign_identifier=False,
            )

        assert database.session.query(ComprobanteContable).count() == journal_count


@pytest.mark.parametrize("dimension", ["bank_account", "unit", "project"])
def test_importacion_de_diario_rechaza_dimension_ajena(entorno_contable, dimension):
    """The row-import contract reports a foreign reference on its source field."""
    with entorno_contable.app.app_context():
        value = _foreign_reference(dimension)
        account_code = (
            database.session.query(Accounts.code).filter_by(entity="cacao", active=True, enabled=True, group=False).first()[0]
        )
        row = {"account": account_code, "debit": "10", dimension: value}
        schema = LineImportSchemaRegistry.get_schema("journal_entry")
        assert schema is not None
        errors, _validated = _validate_import_row(
            row=row,
            row_no=2,
            schema=schema,
            doctype="journal_entry",
            company_id="cacao",
        )

        assert len(errors) == 1
        assert errors[0]["row"] == 2
        assert errors[0]["field"] == dimension
        assert "no existe" in errors[0]["message"].casefold()


@pytest.mark.parametrize("dimension", ["bank_account", "unit", "project"])
def test_posting_defense_de_diario_rechaza_dimension_ajena(entorno_contable, dimension):
    """Posting rejects a persisted journal with a foreign dimension and creates no GL."""
    with entorno_contable.app.app_context():
        value = _foreign_reference(dimension)
        field = {"bank_account": "bank_account_id", "unit": "unit", "project": "project"}[dimension]
        journal = ComprobanteContable(
            entity="cacao",
            date=date(2026, 5, 15),
            status="submitted",
            document_no=f"MANUAL-{uuid4().hex[:8]}",
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(journal)
        database.session.flush()
        database.session.add_all(
            [
                ComprobanteContableDetalle(
                    entity="cacao",
                    transaction="journal_entry",
                    transaction_id=journal.id,
                    date=journal.date,
                    account="1101",
                    value=Decimal("10"),
                    **{field: value},
                ),
                ComprobanteContableDetalle(
                    entity="cacao",
                    transaction="journal_entry",
                    transaction_id=journal.id,
                    date=journal.date,
                    account="4101",
                    value=Decimal("-10"),
                ),
            ]
        )
        database.session.flush()
        actor_id = str(database.session.query(User.id).filter_by(user="admin").scalar())

        with audit_actor(actor_id, "Administrador"), approved_execution(journal, actor_id):
            with pytest.raises(PostingError, match="compañía del comprobante"):
                post_comprobante_contable(journal)

        assert database.session.query(GLEntry).filter_by(voucher_id=journal.id).count() == 0


@pytest.mark.parametrize("field", ["bank_account_id", "target_bank_account_id"])
def test_post_payment_entry_rechaza_cuenta_ajena_antes_de_generar_gl(entorno_contable, field):
    """Posted payments and transfers cannot publish a foreign bank dimension."""
    with entorno_contable.app.app_context():
        account_id = _foreign_reference("bank_account")
        payment_data = {
            "company": "cacao",
            "payment_type": "pay" if field == "bank_account_id" else "internal_transfer",
            "posting_date": date(2026, 5, 15),
            "docstatus": 1,
            "paid_amount": Decimal("10"),
            "received_amount": Decimal("10"),
            "bank_account_id": None,
            "target_bank_account_id": None,
        }
        payment_data[field] = account_id
        payment = PaymentEntry(**payment_data)
        database.session.add(payment)
        database.session.flush()
        actor_id = str(database.session.query(User.id).filter_by(user="admin").scalar())

        with audit_actor(actor_id, "Administrador"), approved_execution(payment, actor_id):
            with pytest.raises(PostingError, match="compañía del pago"):
                post_payment_entry(payment)

        assert database.session.query(GLEntry).filter_by(voucher_id=payment.id, voucher_type="payment_entry").count() == 0
