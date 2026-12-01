# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1477/#1532: la importación exige el rol correcto del tercero."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

from cacao_accounting.database import CompanyParty, Party, database
from cacao_accounting.imports.adapters.transaction_documents import (
    TransactionDocumentAdapter,
    TransactionImportConfig,
)


def _adapter(party_type: str) -> TransactionDocumentAdapter:
    is_sales = party_type == "customer"
    return TransactionDocumentAdapter(
        TransactionImportConfig(
            entity_type="sales_order" if is_sales else "purchase_order",
            header_model=object,
            item_model=object,
            parent_field="sales_order_id" if is_sales else "purchase_order_id",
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


def test_importacion_de_venta_rechaza_proveedor_sin_rol_cliente(entorno_contable_aislado):
    """Una venta no acepta un tercero que solo está habilitado como proveedor."""
    with entorno_contable_aislado.app.app_context():
        proveedor = _activar("PRV001")
        errores = _adapter("customer").validate_document([_fila(proveedor.id)], {"company_id": "cacao"})

        assert any("rol requerido" in error for error in errores)


def test_importacion_acepta_un_tercero_con_ambos_roles(entorno_contable_aislado):
    """El mismo tercero puede usarse en compra y venta si tiene ambos roles."""
    with entorno_contable_aislado.app.app_context():
        cliente = _activar("CLI001")
        proveedor = _activar("PRV001")
        cliente.is_supplier = True
        proveedor.is_customer = True
        database.session.commit()

        compra_errors = _adapter("supplier").validate_document([_fila(cliente.id)], {"company_id": "cacao"})
        venta_errors = _adapter("customer").validate_document([_fila(proveedor.id)], {"company_id": "cacao"})

        assert not any("rol requerido" in error for error in compra_errors), compra_errors
        assert not any("rol requerido" in error for error in venta_errors), venta_errors


def test_persistencia_revalida_rol_del_tercero(entorno_contable_aislado):
    """La persistencia vuelve a validar el rol aunque se omita la prevalidación."""
    with entorno_contable_aislado.app.app_context():
        cliente = _activar("CLI001")
        encabezado = SimpleNamespace(company="cacao")

        with pytest.raises(ValueError, match="rol requerido"):
            _adapter("supplier")._apply_party(encabezado, cliente.id)
