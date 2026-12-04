# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1629: la importación prevalida series y cantidad unitaria."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest

from cacao_accounting.database import CompanyParty, Item, ItemUOMConversion, Party, SerialNumber, UOM, database
from cacao_accounting.imports.adapters.transaction_documents import (
    DeliveryNoteAdapter,
    PurchaseReceiptAdapter,
)
from cacao_accounting.inventario.service import validate_batch_serial_draft


def _item_serializado() -> str:
    sufijo = uuid4().hex[:6]
    codigo = f"SER-{sufijo}"
    database.session.add(
        Item(
            code=codigo,
            name=f"Item serializado {sufijo}",
            item_type="goods",
            is_stock_item=True,
            is_sale_item=True,
            is_purchase_item=True,
            has_serial_no=True,
            default_uom="UND",
        )
    )
    database.session.commit()
    return codigo


def _habilitar_cliente() -> None:
    """Habilita el tercero del escenario para validar el documento completo."""
    party = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
    party.is_active = True
    party.is_customer = True
    vinculo = database.session.execute(
        database.select(CompanyParty).filter_by(company="cacao", party_id=party.id)
    ).scalar_one_or_none()
    if vinculo is None:
        database.session.add(CompanyParty(company="cacao", party_id=party.id, is_active=True))
    else:
        vinculo.is_active = True
    database.session.commit()


def _fila(item_code: str, cantidad: str, serie: str, party_code: str = "CLI001") -> dict[str, str]:
    party_id = database.session.execute(database.select(Party.id).filter_by(code=party_code)).scalar_one()
    return {
        "document_ref": f"DN-{uuid4().hex[:6]}",
        "fecha": "2026-05-15",
        "producto": item_code,
        "cantidad": cantidad,
        "precio_unitario": "10",
        "uom": "UND",
        "bodega": "BOD01",
        "numero_serie": serie,
        "tercero": party_id,
        "moneda": "NIO",
    }


def test_importacion_rechaza_cantidad_mayor_a_una_unidad_serializada(entorno_contable_aislado):
    """La prevalidación replica la regla de una unidad por serie."""
    app = entorno_contable_aislado.app
    with app.app_context():
        _habilitar_cliente()
        item_code = _item_serializado()
        errores = DeliveryNoteAdapter().validate_document(
            [_fila(item_code, "2", f"SERIE-{item_code}")], {"company_id": "cacao"}
        )

        assert errores == [f"Cada linea del item serializado '{item_code}' debe mover exactamente una unidad."]


def test_importacion_rechaza_serie_faltante(entorno_contable_aislado):
    """Un item controlado por serie no puede importarse sin número."""
    app = entorno_contable_aislado.app
    with app.app_context():
        _habilitar_cliente()
        item_code = _item_serializado()
        errores = DeliveryNoteAdapter().validate_document([_fila(item_code, "1", "")], {"company_id": "cacao"})

        assert errores == [f"El item de inventario '{item_code}' requiere numero de serie."]


def test_importacion_rechaza_serie_de_otro_articulo(entorno_contable_aislado):
    """Una serie existente no puede reutilizarse en un artículo distinto."""
    app = entorno_contable_aislado.app
    with app.app_context():
        _habilitar_cliente()
        item_code = _item_serializado()
        serie = f"SERIE-{uuid4().hex[:8]}"
        otro_item = _item_serializado()
        database.session.add(SerialNumber(item_code=otro_item, serial_no=serie, serial_status="available"))
        database.session.commit()

        errores = DeliveryNoteAdapter().validate_document([_fila(item_code, "1", serie)], {"company_id": "cacao"})

        assert errores == [f"El numero de serie '{serie}' ya esta registrado para otro articulo."]


def test_borrador_serializado_exige_una_unidad(entorno_contable_aislado):
    """La validación de borradores también rechaza cantidades distintas de uno."""
    app = entorno_contable_aislado.app
    with app.app_context():
        item_code = _item_serializado()
        linea = SimpleNamespace(
            item_code=item_code,
            serial_no="SER-001",
            qty=2,
            qty_in_base_uom=2,
        )

        with pytest.raises(ValueError, match="Cada linea de un item serializado debe mover exactamente una unidad"):
            validate_batch_serial_draft([linea])


def test_importacion_rechaza_serial_no_disponible_para_salida(entorno_contable_aislado):
    """#1629 QA: salida no puede importar serial ya entregado."""
    app = entorno_contable_aislado.app
    with app.app_context():
        _habilitar_cliente()
        item_code = _item_serializado()
        serie = f"SERIE-{uuid4().hex[:8]}"
        database.session.add(SerialNumber(item_code=item_code, serial_no=serie, serial_status="delivered", warehouse="BOD01"))
        database.session.commit()
        errores = DeliveryNoteAdapter().validate_document([_fila(item_code, "1", serie)], {"company_id": "cacao"})
        assert errores == ["El serial no esta disponible para salida."]


def test_importacion_rechaza_serial_duplicado_en_documento(entorno_contable_aislado):
    """#1629 QA: detecta duplicado intra-documento antes de persistir."""
    app = entorno_contable_aislado.app
    with app.app_context():
        _habilitar_cliente()
        item_code = _item_serializado()
        serie = f"SERIE-{uuid4().hex[:8]}"
        database.session.add(SerialNumber(item_code=item_code, serial_no=serie, serial_status="available", warehouse="BOD01"))
        database.session.commit()
        filas = [_fila(item_code, "1", serie), _fila(item_code, "1", serie)]
        filas[1]["document_ref"] = filas[0]["document_ref"]
        errores = DeliveryNoteAdapter().validate_document(filas, {"company_id": "cacao"})
        assert errores == [f"El numero de serie '{serie}' esta duplicado en el documento importado."]


def test_recepcion_rechaza_serial_entregado_sin_devolucion(entorno_contable_aislado):
    """Una recepción normal no puede reingresar un serial ya entregado."""
    app = entorno_contable_aislado.app
    with app.app_context():
        item_code = _item_serializado()
        serie = f"SERIE-{uuid4().hex[:8]}"
        database.session.add(SerialNumber(item_code=item_code, serial_no=serie, serial_status="delivered", warehouse="BOD01"))
        database.session.commit()
        fila = _fila(item_code, "1", serie, party_code="PRV001")

        errores = PurchaseReceiptAdapter().validate_document([fila], {"company_id": "cacao"})

        assert errores == ["El serial ya existe y solo puede cambiar de bodega mediante una transferencia."]


def test_recepcion_rechaza_serial_existente_sin_transferencia(entorno_contable_aislado):
    """La recepción productiva no habilita transferencias de importación."""
    app = entorno_contable_aislado.app
    with app.app_context():
        item_code = _item_serializado()
        serie = f"SERIE-{uuid4().hex[:8]}"
        database.session.add(SerialNumber(item_code=item_code, serial_no=serie, serial_status="available", warehouse="BOD01"))
        database.session.commit()
        adapter = PurchaseReceiptAdapter()
        fila = _fila(item_code, "1", serie, party_code="PRV001")

        errores = adapter.validate_document([fila], {"company_id": "cacao"})

        assert errores == ["El serial ya existe y solo puede cambiar de bodega mediante una transferencia."]


def test_importacion_convierte_uom_antes_de_validar_serial(entorno_contable_aislado):
    """Dos cajas de 0.5 unidades representan una unidad base serializada."""
    app = entorno_contable_aislado.app
    with app.app_context():
        item_code = _item_serializado()
        serie = f"SERIE-{uuid4().hex[:8]}"
        database.session.add(UOM(code="CAJA", name="Caja"))
        database.session.flush()
        database.session.add(
            ItemUOMConversion(item_code=item_code, from_uom="CAJA", to_uom="UND", conversion_factor=Decimal("0.5"))
        )
        database.session.add(SerialNumber(item_code=item_code, serial_no=serie, serial_status="available", warehouse="BOD01"))
        database.session.commit()
        fila = _fila(item_code, "2", serie)
        fila["uom"] = "CAJA"
        _habilitar_cliente()

        errores = DeliveryNoteAdapter().validate_document([fila], {"company_id": "cacao"})

        assert not errores
