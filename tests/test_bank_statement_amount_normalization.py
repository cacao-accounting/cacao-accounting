# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1030: los importes bancarios ambiguos se rechazan, no se reinterpretan.

``1.000`` puede ser mil (convención europea) o uno con tres decimales; leerlo
mal corrompe el extracto por un factor de 1000. La regresión cubre los
formatos inequívocos, los ambiguos y la celda de solo espacios, que debe
tratarse como ausente y no como un decimal vacío.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation

import pytest

from cacao_accounting.database import Bank, BankAccount, Currency, Entity, database
from cacao_accounting.imports.adapters.bank_statement import BankStatementAdapter
from cacao_accounting.imports.readers.xlsx_reader import XLSXReader

ACCOUNT_ID = "bank-account"


def _ensure_bank_account() -> None:
    """Crea la cuenta y moneda de cuatro decimales que usa el adaptador."""
    if database.session.get(BankAccount, ACCOUNT_ID) is not None:
        return
    if database.session.execute(database.select(Currency).filter_by(code="B4")).scalar_one_or_none() is None:
        database.session.add(Currency(code="B4", name="Moneda bancaria", decimals=4, active=True, default=False))
    if database.session.execute(database.select(Entity).filter_by(code="alpha")).scalar_one_or_none() is None:
        database.session.add(
            Entity(
                code="alpha",
                name="Alpha",
                company_name="Alpha SA",
                tax_id="J-BANK",
                currency="B4",
                enabled=True,
                status="activo",
            )
        )
    bank = Bank(name="Banco importación")
    database.session.add(bank)
    database.session.flush()
    database.session.add(
        BankAccount(
            id=ACCOUNT_ID,
            company="alpha",
            bank_id=bank.id,
            account_name="Cuenta de importación",
            currency="B4",
            is_active=True,
        )
    )
    database.session.flush()


def _build_imported_deposit(value):
    """Obtiene el depósito normalizado a través del contrato público del adaptador."""
    _ensure_bank_account()
    document = BankStatementAdapter().build_document(
        [
            {
                "bank_account_id": ACCOUNT_ID,
                "posting_date": date(2026, 5, 15),
                "reference_number": "BANK-REF",
                "description": "Importe de prueba",
                "deposit": value,
                "withdrawal": None,
            }
        ],
        {"company_id": "alpha"},
    )
    return document[0]["deposit"]


@pytest.mark.parametrize(
    ("texto", "esperado"),
    [
        ("1.000,00", Decimal("1000.00")),
        ("1,234.56", Decimal("1234.56")),
        ("1,234,567.89", Decimal("1234567.89")),
        ("1.234.567,89", Decimal("1234567.89")),
        ("1234.56", Decimal("1234.56")),
    ],
)
def test_importe_inequivoco_se_interpreta(texto, esperado):
    """Los formatos con agrupación correcta conservan su valor exacto."""
    assert _build_imported_deposit(texto) == esperado


@pytest.mark.parametrize("texto", ["1.000", "1,000", "12,34.56", "1.234,56.78", "1,23.45"])
def test_importe_ambiguo_se_rechaza(texto):
    """Un separador sin agrupación válida no se elimina en silencio."""
    with pytest.raises(InvalidOperation):
        _build_imported_deposit(texto)


@pytest.mark.parametrize("texto", [None, "", "   ", "\t"])
def test_celda_vacia_se_normaliza_a_ausente(texto):
    """Una celda vacía o de solo espacios representa un lado sin importe."""
    assert _build_imported_deposit(texto) is None


def test_importe_cero_se_normaliza_a_ausente():
    """Un cero no registra movimiento bancario en ese lado."""
    assert _build_imported_deposit("0,00") is None


def test_fila_con_deposito_y_retiro_simultaneos_se_rechaza():
    """Una fila no puede representar dos direcciones económicas a la vez."""
    _ensure_bank_account()
    errores = BankStatementAdapter().validate_row(
        {
            "bank_account_id": ACCOUNT_ID,
            "posting_date": date(2026, 5, 15),
            "reference_number": "BANK-REF",
            "description": "Fila con ambos lados",
            "deposit": Decimal("10"),
            "withdrawal": Decimal("5"),
        }
    )
    assert "Una fila bancaria no puede contener depósito y retiro simultáneamente." in errores


def test_el_modelo_rechaza_deposito_y_retiro_simultaneos():
    """La restricción del modelo cubre escrituras que omiten la validación previa."""
    from cacao_accounting.database import BankTransaction

    _ensure_bank_account()
    database.session.add(
        BankTransaction(
            bank_account_id=ACCOUNT_ID,
            posting_date=date(2026, 5, 15),
            deposit=Decimal("10"),
            withdrawal=Decimal("5"),
        )
    )
    with pytest.raises(ValueError, match="exactamente un deposito o retiro"):
        database.session.flush()
    database.session.rollback()


def test_xlsx_numeric_decimal_is_distinguished_from_ambiguous_text(tmp_path):
    """Numeric XLSX cells retain numeric meaning while equivalent text stays ambiguous."""
    from openpyxl import Workbook

    workbook = Workbook()
    worksheet = workbook.active
    worksheet.append(["deposit"])
    worksheet.append([1.234])
    worksheet.append(["1.234"])
    path = tmp_path / "bank_amounts.xlsx"
    workbook.save(path)
    workbook.close()

    table = XLSXReader().read(str(path))

    assert _build_imported_deposit(table.rows[0][0]) == Decimal("1.234")
    with pytest.raises(InvalidOperation, match="ambiguo"):
        _build_imported_deposit(table.rows[1][0])
