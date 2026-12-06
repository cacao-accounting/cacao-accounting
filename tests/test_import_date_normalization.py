# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1055/#1529: fechas normalizadas y fechas inválidas rechazadas al validar.

XLSX entrega `datetime` y XLS seriales numéricos; los adaptadores deben
convertirlos a `date` sin rechazarlos ni dejarlos llegar a la ejecución.
"""

from __future__ import annotations

from datetime import date, datetime
from uuid import uuid4

import pytest

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.database import Bank, BankAccount, Currency, Entity, database
from cacao_accounting.imports.adapters.bank_statement import BankStatementAdapter
from cacao_accounting.imports.adapters.journal_entry import JournalEntryAdapter
from cacao_accounting.imports.adapters.transaction_documents import (
    PurchaseOrderAdapter,
    TransactionDocumentAdapter,
    TransactionImportConfig,
)
from cacao_accounting.imports.utils.dates import parse_import_date

EXCEL_SERIAL = 46152  # 2026-05-10 con el sistema de fechas de Excel


@pytest.fixture(autouse=True)
def _base_bancaria(app):
    """Crea la cuenta que exige el adaptador bancario."""
    with app.app_context():
        if database.session.execute(database.select(Currency).filter_by(code="NIO")).scalar_one_or_none() is None:
            database.session.add(Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True))
        if database.session.get(BankAccount, "BA-1") is None:
            bank = Bank(name="Banco fechas")
            database.session.add(bank)
            database.session.flush()
            database.session.add(
                BankAccount(
                    id="BA-1",
                    company="alpha",
                    bank_id=bank.id,
                    account_name="Cuenta fechas",
                    currency="NIO",
                    is_active=True,
                )
            )
        database.session.commit()


@pytest.fixture(name="date_import_scenario")
def date_import_scenario_fixture():
    """Create a company for period and currency checks."""
    app = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
        }
    )
    with app.app_context():
        database.create_all()
        database.session.add_all(
            [
                Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
                Entity(
                    code="alpha",
                    name="Alfa",
                    company_name=f"Compañía Alfa {uuid4().hex[:6]}",
                    tax_id=f"TAX-{uuid4().hex[:6]}",
                    currency="NIO",
                    enabled=True,
                    status="default",
                ),
            ]
        )
        database.session.flush()
        bank = Bank(name="Banco fechas")
        database.session.add(bank)
        database.session.flush()
        database.session.add(
            BankAccount(
                id="BA-1",
                company="alpha",
                bank_id=bank.id,
                account_name="Cuenta fechas",
                currency="NIO",
                is_active=True,
            )
        )
        database.session.commit()

    yield app

    with app.app_context():
        database.session.remove()
        database.engine.dispose()


@pytest.mark.parametrize(
    "value",
    [
        date(2026, 5, 10),
        datetime(2026, 5, 10, 0, 0),
        "2026-05-10",
        "2026-05-10 00:00:00",
        EXCEL_SERIAL,
        float(EXCEL_SERIAL),
    ],
)
def test_parse_import_date_normalizes_supported_representations(value):
    """All reader representations resolve to the same date."""
    assert parse_import_date(value) == date(2026, 5, 10)


@pytest.mark.parametrize("value", [None, "", "no-es-fecha", 0, -1, "NaN"])
def test_parse_import_date_rejects_invalid_values(value):
    """Invalid or non-positive serials fail with a controlled error."""
    with pytest.raises(ValueError):
        parse_import_date(value)


def test_transaction_validation_rejects_different_dates(date_import_scenario):
    """Dos filas del mismo documento no pueden tener fechas de cabecera distintas."""
    app = date_import_scenario
    adapter = TransactionDocumentAdapter(
        TransactionImportConfig(
            entity_type="purchase_request",
            header_model=object,
            item_model=object,
            parent_field="purchase_request_id",
        )
    )
    base = {
        "document_ref": "PR-DATE-1",
        "producto": "ITEM-1",
        "cantidad": "1",
        "precio_unitario": "5",
    }

    with app.app_context():
        errors = adapter.validate_document(
            [
                {**base, "fecha": date(2026, 5, 10)},
                {**base, "fecha": date(2026, 5, 11)},
            ],
            {"company_id": "alpha"},
        )

    assert "El campo 'fecha' no coincide en la fila 2 del documento 'PR-DATE-1'." in errors


def test_transaction_validation_accepts_equivalent_date_formats(date_import_scenario):
    """La misma fecha en formatos equivalentes no se reporta como conflicto."""
    app = date_import_scenario
    adapter = TransactionDocumentAdapter(
        TransactionImportConfig(
            entity_type="purchase_request",
            header_model=object,
            item_model=object,
            parent_field="purchase_request_id",
        )
    )
    base = {
        "document_ref": "PR-DATE-2",
        "producto": "ITEM-1",
        "cantidad": "1",
        "precio_unitario": "5",
    }

    with app.app_context():
        errors = adapter.validate_document(
            [
                {**base, "fecha": date(2026, 5, 10)},
                {**base, "fecha": "2026-05-10"},
            ],
            {"company_id": "alpha"},
        )

    assert not any("fecha" in error and "no coincide" in error for error in errors)


def test_transaction_validation_accepts_an_excel_datetime(date_import_scenario):
    """An XLSX datetime is not reported as a malformed ISO date."""
    app = date_import_scenario
    adapter = TransactionDocumentAdapter(
        TransactionImportConfig(
            entity_type="purchase_request",
            header_model=object,
            item_model=object,
            parent_field="purchase_request_id",
        )
    )

    with app.app_context():
        errors = adapter.validate_document(
            [
                {
                    "document_ref": "PR-1",
                    "fecha": datetime(2026, 5, 10, 0, 0),
                    "producto": "ITEM-1",
                    "cantidad": "1",
                    "precio_unitario": "5",
                }
            ],
            {"company_id": "alpha"},
        )

    assert "La fecha debe ser una fecha válida." not in errors


def test_journal_period_validation_accepts_an_excel_datetime(date_import_scenario):
    """The journal validator parses the datetime before checking its period."""
    app = date_import_scenario
    adapter = JournalEntryAdapter()
    document = [
        {
            "document_ref": "JE-1",
            "fecha": datetime(2026, 5, 10, 0, 0),
            "cuenta": "1101",
            "debito": "10",
            "credito": "0",
        },
        {
            "document_ref": "JE-1",
            "fecha": datetime(2026, 5, 10, 0, 0),
            "cuenta": "4101",
            "debito": "0",
            "credito": "10",
        },
    ]

    with app.app_context():
        errors = adapter.validate_document(document, {"company_id": "alpha"})

    assert errors == ["El periodo contable para la fecha 2026-05-10 está cerrado o no existe."]


def test_journal_validation_rejects_malformed_date_before_execution(date_import_scenario):
    """A balanced journal with an invalid date is not reported as ready to import."""
    app = date_import_scenario
    adapter = JournalEntryAdapter()
    document = [
        {"document_ref": "JV-INVALID-DATE", "fecha": "not-a-date", "cuenta": "1101", "debito": "10", "credito": "0"},
        {"document_ref": "JV-INVALID-DATE", "fecha": "not-a-date", "cuenta": "4101", "debito": "0", "credito": "10"},
    ]

    with app.app_context():
        errors = adapter.validate_document(document, {"company_id": "alpha"})

    assert errors == ["La fecha debe usar un formato válido."]


def test_purchase_order_validation_rejects_malformed_date_before_execution(date_import_scenario):
    """#1374: una orden de compra con fecha inválida no debe pasar la validación."""
    app = date_import_scenario
    adapter = PurchaseOrderAdapter()
    document = [
        {
            "document_ref": "PO-INVALID-DATE",
            "fecha": "not-a-date",
            "tercero": "SUP-1",
            "producto": "ITEM-1",
            "cantidad": "1",
            "precio_unitario": "10",
        }
    ]

    with app.app_context():
        errors = adapter.validate_document(document, {"company_id": "alpha"})

    assert "La fecha debe ser una fecha válida." in errors


def test_bank_statement_build_accepts_datetime_and_serial():
    """The bank adapter returns the same date for datetime and serial cells."""
    adapter = BankStatementAdapter()
    base_row = {
        "bank_account_id": "BA-1",
        "reference_number": "REF",
        "description": "",
        "deposit": "10",
        "withdrawal": None,
    }

    datetime_document = adapter.build_document(
        [{**base_row, "posting_date": datetime(2026, 5, 10, 0, 0)}],
        {"company_id": "alpha"},
    )
    serial_document = adapter.build_document(
        [{**base_row, "posting_date": EXCEL_SERIAL}],
        {"company_id": "alpha"},
    )

    assert datetime_document[0]["posting_date"] == date(2026, 5, 10)
    assert serial_document[0]["posting_date"] == date(2026, 5, 10)


def test_out_of_range_excel_serial_is_a_validation_error():
    """A huge numeric cell becomes ValueError, not OverflowError (#1055)."""
    with pytest.raises(ValueError):
        parse_import_date(20261030)


def test_transaction_document_reports_a_huge_numeric_date(date_import_scenario):
    """A large YYYYMMDD-like number is a row error, not an uncaught exception."""
    app = date_import_scenario
    adapter = TransactionDocumentAdapter(
        TransactionImportConfig(
            entity_type="purchase_request",
            header_model=object,
            item_model=object,
            parent_field="purchase_request_id",
        )
    )
    with app.app_context():
        errors = adapter.validate_document(
            [
                {
                    "document_ref": "PR-1",
                    "fecha": 20261030,
                    "producto": "ITEM-1",
                    "cantidad": "1",
                    "precio_unitario": "5",
                }
            ],
            {"company_id": "alpha"},
        )

    assert "La fecha debe ser una fecha válida." in errors
