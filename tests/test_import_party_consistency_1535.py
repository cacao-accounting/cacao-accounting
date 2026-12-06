# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1535: todas las filas de un documento deben usar el mismo tercero."""

from __future__ import annotations

from datetime import date

from cacao_accounting.imports.adapters.transaction_documents import (
    TransactionDocumentAdapter,
    TransactionImportConfig,
)


def _adapter() -> TransactionDocumentAdapter:
    return TransactionDocumentAdapter(
        TransactionImportConfig(
            entity_type="purchase_request",
            header_model=object,
            item_model=object,
            parent_field="purchase_request_id",
            party_field="tercero",
        )
    )


def test_rechaza_terceros_distintos_en_el_mismo_documento(entorno_contable_aislado):
    """Un document_ref no puede mezclar dos terceros en sus líneas."""
    with entorno_contable_aislado.app.app_context():
        base = {
            "document_ref": "PR-PARTY-1535",
            "fecha": date(2026, 5, 15),
            "producto": "ART01",
            "cantidad": "1",
            "precio_unitario": "10",
            "moneda": "NIO",
        }

        errores = _adapter().validate_document(
            [{**base, "tercero": "PRV001"}, {**base, "tercero": "CLI001"}],
            {"company_id": "cacao"},
        )

        conflicts = [error for error in errores if "no coincide" in error]
        assert conflicts == ["El campo 'tercero' no coincide en la fila 2 del documento 'PR-PARTY-1535'."]


def test_acepta_mismo_tercero_en_todas_las_filas(entorno_contable_aislado):
    """El mismo tercero repetido no genera un falso conflicto."""
    with entorno_contable_aislado.app.app_context():
        base = {
            "document_ref": "PR-PARTY-1535-OK",
            "fecha": date(2026, 5, 15),
            "producto": "ART01",
            "cantidad": "1",
            "precio_unitario": "10",
            "moneda": "NIO",
            "tercero": "PRV001",
        }

        errores = _adapter().validate_document(
            [base, {**base, "cantidad": "2"}],
            {"company_id": "cacao"},
        )

        conflicts = [error for error in errores if "no coincide" in error]
        assert conflicts == []
