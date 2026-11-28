# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1532: la importación exige el rol correcto del tercero."""

from __future__ import annotations

from datetime import date

from cacao_accounting.database import CompanyParty, Party, database
from cacao_accounting.imports.adapters.transaction_documents import (
    TransactionDocumentAdapter,
    TransactionImportConfig,
)


def _adapter(party_type: str) -> TransactionDocumentAdapter:
    return TransactionDocumentAdapter(
        TransactionImportConfig(
            entity_type="purchase_order",
            header_model=object,
            item_model=object,
            parent_field="purchase_order_id",
            party_field="tercero",
            party_type=party_type,
        )
    )


def _fila(tercero: str) -> dict:
    return {
        "document_ref": "PO-ROLE-1532",
        "fecha": date(2026, 5, 15),
        "producto": "ART01",
        "cantidad": "1",
        "precio_unitario": "10",
        "moneda": "NIO",
        "tercero": tercero,
    }


def _activar(codigo: str) -> Party:
    party = database.session.execute(database.select(Party).filter_by(code=codigo)).scalar_one()
    party.is_active = True
    if (
        database.session.execute(
            database.select(CompanyParty).filter_by(company="cacao", party_id=party.id)
        ).scalar_one_or_none()
        is None
    ):
        database.session.add(CompanyParty(company="cacao", party_id=party.id, is_active=True))
    database.session.commit()
    return party


def test_importacion_rechaza_cliente_como_proveedor(entorno_contable_aislado):
    """Un cliente sin rol proveedor no pasa la validación de compra."""
    with entorno_contable_aislado.app.app_context():
        cliente = _activar("CLI001")
        errores = _adapter("supplier").validate_document([_fila(cliente.id)], {"company_id": "cacao"})

        assert any("rol requerido" in error for error in errores)


def test_importacion_acepta_proveedor_valido(entorno_contable_aislado):
    """El proveedor con membresía activa no genera error de rol."""
    with entorno_contable_aislado.app.app_context():
        proveedor = _activar("PRV001")
        errores = _adapter("supplier").validate_document([_fila(proveedor.id)], {"company_id": "cacao"})

        assert not any("rol requerido" in error for error in errores), errores
