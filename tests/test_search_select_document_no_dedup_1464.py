# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1464: la búsqueda documental no omite documentos tras deduplicar GL.

Un comprobante repite ``document_no`` en cada línea GL. La consulta limitaba
las filas antes de deduplicar, así que un documento con muchas líneas podía
llenar la página y ocultar documentos posteriores, afirmando ``has_more=False``.
También una fila con ``document_no`` nulo pero ``voucher_id`` presente producía
una opción ``"None"``. La búsqueda ahora pagina hasta reunir valores distintos
y usa el mismo fallback que la etiqueta.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from cacao_accounting.database import Book, GLEntry, database
from cacao_accounting.search_select import search_select


def _libro(company: str) -> str:
    """Devuelve un libro activo de la compañía de pruebas."""
    libro = (
        database.session.execute(
            database.select(Book).filter_by(entity=company).order_by(Book.is_primary.desc(), Book.code.asc())
        )
        .scalars()
        .first()
    )
    return libro.id


def _gl(company: str, ledger_id: str, reference: str, *, document_no: str | None) -> None:
    """Registra una línea GL con el número documental indicado."""
    database.session.add(
        GLEntry(
            company=company,
            ledger_id=ledger_id,
            posting_date=date(2026, 5, 15),
            debit=Decimal("1"),
            credit=Decimal("0"),
            voucher_type="sales_invoice",
            voucher_id=reference,
            document_no=document_no,
        )
    )


def _sembrar_comprometido(company: str, ledger_id: str, reference: str, count: int) -> None:
    """Crea ``count`` líneas del mismo documento para agotar el factor de sobreconsulta."""
    for index in range(count):
        _gl(company, ledger_id, f"{reference}-{index}", document_no="AAA")


def test_la_busqueda_encuentra_un_documento_posterior_a_muchas_lineas(entorno_contable_aislado) -> None:
    """Un documento con 110 líneas no oculta al documento que sigue en orden."""
    with entorno_contable_aislado.app.app_context():
        company = "cacao"
        ledger_id = _libro(company)
        _sembrar_comprometido(company, ledger_id, "AAA", 110)
        _gl(company, ledger_id, "ZZZ", document_no="ZZZ")
        database.session.commit()

        resultado = search_select("document_no", "", {"company": [company]}, limit=20, company_scope={company})

    valores = [opcion["value"] for opcion in resultado["results"]]
    assert "AAA" in valores
    assert "ZZZ" in valores
    assert len(valores) == len(set(valores))


def test_la_busqueda_descarta_valores_nulos_y_usa_el_fallback(entorno_contable_aislado) -> None:
    """Una fila sin document_no se identifica por voucher_id sin colapsar en "None"."""
    with entorno_contable_aislado.app.app_context():
        company = "cacao"
        ledger_id = _libro(company)
        referencia = f"REF-{uuid4().hex[:10]}"
        _gl(company, ledger_id, referencia, document_no=None)
        database.session.commit()

        resultado = search_select("document_no", "", {"company": [company]}, limit=20, company_scope={company})

    valores = [opcion["value"] for opcion in resultado["results"]]
    assert "None" not in valores
    assert referencia in valores
    opcion = next(opcion for opcion in resultado["results"] if opcion["value"] == referencia)
    assert opcion["display_name"] == referencia


def test_la_busqueda_reporta_has_more_con_resultados_suficientes(entorno_contable_aislado) -> None:
    """Con más documentos distintos que el límite visible, has_more es verdadero."""
    with entorno_contable_aislado.app.app_context():
        company = "cacao"
        ledger_id = _libro(company)
        for sufijo in ("D1", "D2", "D3"):
            _gl(company, ledger_id, f"REF-{sufijo}", document_no=sufijo)
        database.session.commit()

        resultado = search_select("document_no", "", {"company": [company]}, limit=2, company_scope={company})

    assert len(resultado["results"]) == 2
    assert resultado["has_more"] is True
