# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1673: el comprobante importado se balancea con la tasa de cada línea."""

from __future__ import annotations

from cacao_accounting.database import Currency, database
from cacao_accounting.imports.adapters.journal_entry import JournalEntryAdapter


def _filas(credito_nio: str) -> list[dict[str, str]]:
    return [
        {
            "document_ref": "AS-1673",
            "fecha": "2026-05-15",
            "cuenta": "1101",
            "descripcion": "Caja en dólares",
            "debito": "100",
            "credito": "0",
            "moneda": "USD",
            "tipo_cambio": "36",
        },
        {
            "document_ref": "AS-1673",
            "fecha": "2026-05-15",
            "cuenta": "4101",
            "descripcion": "Ingreso en córdobas",
            "debito": "0",
            "credito": credito_nio,
            "moneda": "NIO",
            "tipo_cambio": "1",
        },
    ]


def test_error_interno_no_aprueba_el_comprobante(entorno_contable_aislado, monkeypatch):
    """Un fallo del validador contable se comunica como error del lote."""
    from cacao_accounting.contabilidad import journal_service

    app = entorno_contable_aislado.app

    def fallo(*args, **kwargs):
        raise RuntimeError("fallo simulado")

    monkeypatch.setattr(journal_service, "_validate_balanced_lines", fallo)
    with app.app_context():
        errores = JournalEntryAdapter().validate_document(_filas("3600"), {"company_id": "cacao"})
    assert errores == ["No se pudo validar el comprobante contable. Revise el registro de errores."]


def _filas_sin_tasa(credito_nio: str, moneda_extranjera: str = "USD") -> list[dict[str, str]]:
    """Comprobante multimoneda que depende de la tasa de cabecera."""
    return [
        {
            "document_ref": "AS-1673-CABECERA",
            "fecha": "2026-05-15",
            "cuenta": "1101",
            "descripcion": "Caja en dólares",
            "debito": "100",
            "credito": "0",
            "moneda": moneda_extranjera,
        },
        {
            "document_ref": "AS-1673-CABECERA",
            "fecha": "2026-05-15",
            "cuenta": "4101",
            "descripcion": "Ingreso en córdobas",
            "debito": "0",
            "credito": credito_nio,
            "moneda": "NIO",
        },
    ]


def test_tasa_de_cabecera_balancea_lineas_sin_tasa_propia(entorno_contable_aislado):
    """La tasa del encabezado convierte la línea extranjera sin tasa explícita."""
    app = entorno_contable_aislado.app
    with app.app_context():
        errores = JournalEntryAdapter().validate_document(
            _filas_sin_tasa("3600"),
            {"company_id": "cacao", "transaction_currency": "USD", "exchange_rate": "36"},
        )
    assert not errores


def test_ausencia_de_tasa_no_aprueba_comprobante_multimoneda(entorno_contable_aislado):
    """Sin tasa de línea ni de cabecera, el comprobante no se aprueba."""
    app = entorno_contable_aislado.app
    with app.app_context():
        database.session.add(Currency(code="EUR", name="Euro", decimals=2, active=True))
        database.session.flush()
        errores = JournalEntryAdapter().validate_document(
            _filas_sin_tasa("100", moneda_extranjera="EUR"),
            {"company_id": "cacao"},
        )
    assert errores == ["No existe tipo de cambio registrado para EUR -> NIO en la fecha 2026-05-15."]
