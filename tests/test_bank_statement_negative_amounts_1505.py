# SPDX-License-Identifier: Apache-2.0
"""#1505: el importador activo rechaza importes negativos sin importacion parcial."""

from __future__ import annotations

import csv
from datetime import date
from uuid import uuid4

import pytest
from flask_babel import force_locale
from sqlalchemy.pool import StaticPool

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.database import (
    AccountingPeriod,
    Bank,
    BankAccount,
    BankTransaction,
    Currency,
    Entity,
    database,
)
from cacao_accounting.imports.adapters.bank_statement import BankStatementAdapter
from cacao_accounting.imports.models import ImportBatch, ImportBatchError
from cacao_accounting.imports.services.import_service import ImportService


@pytest.fixture
def importacion_bancaria_negativa():
    """Crea un lote cloud SQLite con cuenta y período válidos para importar."""
    app = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "SQLALCHEMY_ENGINE_OPTIONS": {"poolclass": StaticPool},
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
        }
    )
    suffix = uuid4().hex[:8].upper()
    company_code = f"B{suffix}"
    with app.app_context():
        database.create_all()
        database.session.add_all(
            [
                Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
                Entity(
                    code=company_code,
                    name=f"Empresa {suffix}",
                    company_name=f"Empresa {suffix} SA",
                    tax_id=f"T{suffix}",
                    currency="NIO",
                    enabled=True,
                    status="activo",
                ),
            ]
        )
        database.session.flush()
        database.session.add(
            AccountingPeriod(
                entity=company_code,
                name="Noviembre 2026",
                start=date(2026, 11, 1),
                end=date(2026, 11, 30),
                enabled=True,
                is_closed=False,
            )
        )
        bank = Bank(name=f"Banco {suffix}")
        database.session.add(bank)
        database.session.flush()
        account = BankAccount(
            company=company_code,
            bank_id=bank.id,
            account_name=f"Cuenta {suffix}",
            account_no=f"ACC-{suffix}",
            currency="NIO",
            is_active=True,
        )
        database.session.add(account)
        database.session.commit()
        account_id = account.id

    yield app, company_code, account_id

    with app.app_context():
        database.session.remove()
        database.engine.dispose()


def test_validate_row_rejects_negative_deposit_and_withdrawal(importacion_bancaria_negativa):
    app, _company_code, account_id = importacion_bancaria_negativa
    with app.app_context():
        adapter = BankStatementAdapter()
        errs = adapter.validate_row(
            {
                "bank_account_id": account_id,
                "posting_date": "2026-11-01",
                "deposit": "-100.00",
                "withdrawal": "50.00",
            }
        )
        assert any("deposit" in str(error).lower() and "negativo" in str(error).lower() for error in errs)
        errs = adapter.validate_row(
            {
                "bank_account_id": account_id,
                "posting_date": "2026-11-01",
                "deposit": "100.00",
                "withdrawal": "-50.00",
            }
        )
        assert any("withdrawal" in str(error).lower() and "negativo" in str(error).lower() for error in errs)


def test_import_rechaza_lote_con_un_monto_negativo_sin_persistencia(importacion_bancaria_negativa, tmp_path):
    """Un negativo invalida el lote completo y no persiste filas válidas parciales."""
    app, company_code, account_id = importacion_bancaria_negativa
    path = tmp_path / "negative-bank-statement.csv"
    with path.open("w", encoding="utf-8", newline="") as source:
        writer = csv.writer(source)
        writer.writerow(["bank_account_id", "posting_date", "reference_number", "description", "deposit", "withdrawal"])
        writer.writerow([account_id, "2026-11-01", "VALID-1", "Depósito válido", "100.00", ""])
        writer.writerow([account_id, "2026-11-01", "NEGATIVE-1", "Retiro inválido", "", "-50.00"])

    with app.app_context():
        batch = ImportBatch(
            company_id=company_code,
            record_type="bank_statement",
            source_format="csv",
            source_filename=path.name,
            source_path=str(path),
            import_status=1,
        )
        database.session.add(batch)
        database.session.commit()
        batch_id = batch.id
        service = ImportService()

        assert service.validate(batch_id)
        database.session.expire_all()
        batch = database.session.get(ImportBatch, batch_id)
        errors = database.session.execute(database.select(ImportBatchError).filter_by(batch_id=batch_id)).scalars().all()

        assert batch.import_status == 2
        assert any(
            error.error_type == "ROW_VALIDATION"
            and "withdrawal" in error.message.lower()
            and "negativo" in error.message.lower()
            for error in errors
        )
        assert service.execute(batch_id) is False
        transactions = (
            database.session.execute(database.select(BankTransaction).where(BankTransaction.bank_account_id == account_id))
            .scalars()
            .all()
        )
        assert transactions == []


@pytest.mark.parametrize("field", ["deposit", "withdrawal"])
def test_build_document_translates_negative_amount_error(importacion_bancaria_negativa, field: str):
    """El error de negocio del adaptador identifica en inglés el lado negativo."""
    app, _company_code, account_id = importacion_bancaria_negativa
    row = {
        "bank_account_id": account_id,
        "posting_date": "2026-11-01",
        "deposit": "100.00",
        "withdrawal": "50.00",
    }
    row[field] = "-1.00"
    with app.app_context(), force_locale("en"):
        with pytest.raises(ValueError) as error:
            BankStatementAdapter().build_document([row], {"company_id": "E1"})
    assert str(error.value) == f"The bank amount in column '{field}' cannot be negative."
