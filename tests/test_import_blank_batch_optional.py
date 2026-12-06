# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1675: un lote opcional en blanco se trata como ausente al construir la línea."""

from __future__ import annotations

import csv
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.database import Batch, Party, PurchaseReceipt, PurchaseReceiptItem, User, database
from cacao_accounting.imports.models import ImportBatch, ImportBatchError
from cacao_accounting.imports.services.import_service import ImportService


def _archivo_y_lote(app, tmp_path, *, sufijo: str, lote: str) -> str:
    """Crea un lote de recepciones con el campo de lote en blanco."""
    with app.app_context():
        proveedor_id = database.session.execute(database.select(Party.id).filter_by(code="PRV001")).scalar_one()
    ruta = tmp_path / f"recepcion-blanco-{sufijo}.csv"
    with ruta.open("w", encoding="utf-8", newline="") as archivo:
        escritor = csv.writer(archivo)
        escritor.writerow(
            [
                "document_ref",
                "fecha",
                "moneda",
                "tipo_cambio",
                "tercero",
                "producto",
                "descripcion",
                "uom",
                "cantidad",
                "precio_unitario",
                "bodega",
                "lote",
                "numero_serie",
                "notas",
            ]
        )
        escritor.writerow(
            [
                f"REC-{sufijo}",
                date(2026, 5, 19).isoformat(),
                "NIO",
                "1",
                str(proveedor_id),
                "ART01",
                "Artículo sin lote obligatorio",
                "UND",
                "2",
                "10",
                "BOD01",
                lote,
                "",
                f"NOTA-{sufijo}",
            ]
        )
    with app.app_context():
        usuario = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        lote_importacion = ImportBatch(
            company_id="cacao",
            record_type="purchase_receipt",
            source_format="csv",
            source_filename=ruta.name,
            source_path=str(ruta),
            import_status=1,
            created_by=usuario.id,
        )
        database.session.add(lote_importacion)
        database.session.commit()
        return lote_importacion.id


@pytest.mark.parametrize("usar_lote", [False, True], ids=["opcional-en-blanco", "lote-existente"])
def test_validacion_y_ejecucion_resuelven_lote_opcional(entorno_contable_aislado, tmp_path, usar_lote) -> None:
    """La importación acepta el lote opcional vacío o enlaza uno existente."""
    app = entorno_contable_aislado.app
    sufijo = uuid4().hex[:6]
    numero_lote = f"LOTE-{sufijo}" if usar_lote else "   "
    lote_id_esperado = None
    if usar_lote:
        with app.app_context():
            batch_record = Batch(item_code="ART01", batch_no=numero_lote, is_active=True)
            database.session.add(batch_record)
            database.session.commit()
            lote_id_esperado = batch_record.id

    import_batch_id = _archivo_y_lote(app, tmp_path, sufijo=sufijo, lote=f"  {numero_lote}  ")
    with app.app_context():
        assert ImportService().validate(import_batch_id) is True
        import_batch_record = database.session.get(ImportBatch, import_batch_id)
        mensajes_validacion = [
            error.message
            for error in database.session.execute(
                database.select(ImportBatchError).filter_by(batch_id=import_batch_id)
            ).scalars()
        ]
        assert import_batch_record.import_status == 3, mensajes_validacion

        assert ImportService().execute(import_batch_id) is True
        database.session.expire_all()
        import_batch_record = database.session.get(ImportBatch, import_batch_id)
        assert import_batch_record.import_status == 5
        assert import_batch_record.success_rows == 1

        recepcion = database.session.execute(
            database.select(PurchaseReceipt).where(PurchaseReceipt.remarks == f"NOTA-{sufijo}")
        ).scalar_one()
        assert recepcion.docstatus == 0
        assert Decimal(str(recepcion.total)) == Decimal("20.0000")
        lineas = (
            database.session.execute(database.select(PurchaseReceiptItem).filter_by(purchase_receipt_id=recepcion.id))
            .scalars()
            .all()
        )
        assert len(lineas) == 1
        assert lineas[0].qty == Decimal("2")
        assert lineas[0].rate == Decimal("10")
        assert lineas[0].amount == Decimal("20")
        assert lineas[0].batch_id == lote_id_esperado
        mensajes = [
            error.message
            for error in database.session.execute(
                database.select(ImportBatchError).filter_by(batch_id=import_batch_id)
            ).scalars()
        ]
        assert not any("lote" in mensaje.lower() for mensaje in mensajes), mensajes
