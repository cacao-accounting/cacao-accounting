# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Resolución de líneas GL de un solo lado en la moneda del libro.

Una línea del proforma con débito y crédito a la vez se registra por su neto.
Si el importe en moneda funcional se cuantiza a cero, la línea no tiene
representación contable y se descarta en lugar de bloquear el posting.
"""

from decimal import Decimal
from types import SimpleNamespace

from cacao_accounting.accounting_engine.gl_posting_builder import _single_sided_book_amounts


def _line(*, debit: str = "0", credit: str = "0", book_amount: str = "0", rate: str = "1") -> SimpleNamespace:
    """Línea mínima con los atributos que consume el resolutor."""
    return SimpleNamespace(
        debit=Decimal(debit),
        credit=Decimal(credit),
        amount_company_currency=Decimal(book_amount),
        exchange_rate_used=Decimal(rate),
    )


def test_linea_de_dos_lados_prevalece_el_debito_por_el_neto() -> None:
    """0,04 débito y 0,03 crédito dejan 0,01 débito."""
    debit, credit = _single_sided_book_amounts(_line(debit="0.04", credit="0.03"), 2)

    assert debit == Decimal("0.01")
    assert credit == Decimal("0")


def test_linea_de_dos_lados_prevalece_el_credito_por_el_neto() -> None:
    """0,03 débito y 0,04 crédito dejan 0,01 crédito."""
    debit, credit = _single_sided_book_amounts(_line(debit="0.03", credit="0.04"), 2)

    assert debit == Decimal("0")
    assert credit == Decimal("0.01")


def test_linea_de_dos_lados_iguales_no_tiene_efecto() -> None:
    """Un débito y crédito idénticos se anulan y la línea se descarta."""
    assert _single_sided_book_amounts(_line(debit="0.04", credit="0.04"), 2) == (Decimal("0"), Decimal("0"))


def test_linea_subcentavo_se_descarta_en_moneda_de_dos_decimales() -> None:
    """Un importe menor al centavo desaparece al cuantizar y no se persiste."""
    assert _single_sided_book_amounts(_line(debit="0.000003", book_amount="0.000003"), 2) == (
        Decimal("0"),
        Decimal("0"),
    )


def test_linea_de_un_solo_lado_conserva_su_importe() -> None:
    """La resolución normal no altera las líneas de un solo lado."""
    assert _single_sided_book_amounts(_line(credit="317.28", book_amount="317.28"), 2) == (
        Decimal("0"),
        Decimal("317.28"),
    )
