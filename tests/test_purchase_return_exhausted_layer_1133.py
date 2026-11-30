# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1133: una devolución no consume capas de otra recepción si la origen se agotó."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest

from cacao_accounting.contabilidad.posting_service import PostingError, _purchase_return_cost
from cacao_accounting.database import (
    Party,
    PurchaseReceipt,
    PurchaseReceiptItem,
    StockValuationLayer,
    database,
)

FECHA = date(2026, 5, 15)


def test_devolucion_rechaza_recepcion_sin_capa_disponible(entorno_contable):
    """La capa origen agotada no se sustituye por stock de otro recibo."""
    with entorno_contable.app.app_context():
        suffix = uuid4().hex[:6]
        supplier = database.session.execute(database.select(Party).filter_by(code="PRV001")).scalar_one()
        receipt = PurchaseReceipt(
            company="cacao",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            document_no=f"REC-1133-{suffix}",
            posting_date=FECHA,
            docstatus=1,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(receipt)
        database.session.flush()
        database.session.add(
            PurchaseReceiptItem(
                purchase_receipt_id=receipt.id,
                item_code="ART01",
                item_name="Artículo 1133",
                qty=Decimal("10"),
                qty_in_base_uom=Decimal("10"),
                uom="UND",
                rate=Decimal("10"),
                amount=Decimal("100"),
                warehouse="BOD01",
            )
        )
        database.session.add(
            StockValuationLayer(
                company="cacao",
                item_code="ART01",
                warehouse="BOD01",
                posting_date=FECHA,
                qty=Decimal("10"),
                remaining_qty=Decimal("0"),
                rate=Decimal("10"),
                stock_value_difference=Decimal("100"),
                remaining_stock_value=Decimal("0"),
                voucher_type="purchase_receipt",
                voucher_id=receipt.id,
            )
        )
        returned = PurchaseReceipt(
            company="cacao",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            document_no=f"RET-1133-{suffix}",
            posting_date=FECHA,
            docstatus=1,
            is_return=True,
            reversal_of=receipt.id,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(returned)
        database.session.commit()

        line = SimpleNamespace(item_code="ART01", qty=Decimal("2"), uom="UND")
        with pytest.raises(PostingError, match="excede la cantidad disponible"):
            _purchase_return_cost(returned, line, "BOD01", Decimal("2"))


def test_devolucion_rechaza_capa_consumida_por_una_salida(entorno_contable):
    """La capa origen conserva remaining_qty snapshot pero fue consumida por FIFO."""
    with entorno_contable.app.app_context():
        suffix = uuid4().hex[:6]
        supplier = database.session.execute(database.select(Party).filter_by(code="PRV001")).scalar_one()
        receipt = PurchaseReceipt(
            company="cacao",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            document_no=f"REC-1133-C-{suffix}",
            posting_date=FECHA,
            docstatus=1,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(receipt)
        database.session.flush()
        database.session.add(
            PurchaseReceiptItem(
                purchase_receipt_id=receipt.id,
                item_code="ART01",
                item_name="Artículo 1133 consumido",
                qty=Decimal("10"),
                qty_in_base_uom=Decimal("10"),
                uom="UND",
                rate=Decimal("10"),
                amount=Decimal("100"),
                warehouse="BOD01",
            )
        )
        source_layer = StockValuationLayer(
            company="cacao",
            item_code="ART01",
            warehouse="BOD01",
            posting_date=FECHA,
            qty=Decimal("10"),
            remaining_qty=Decimal("10"),
            rate=Decimal("10"),
            stock_value_difference=Decimal("100"),
            remaining_stock_value=Decimal("100"),
            voucher_type="purchase_receipt",
            voucher_id=receipt.id,
        )
        database.session.add(source_layer)
        database.session.flush()
        database.session.add(
            StockValuationLayer(
                company="cacao",
                item_code="ART01",
                warehouse="BOD01",
                posting_date=FECHA,
                qty=Decimal("-10"),
                remaining_qty=Decimal("0"),
                rate=Decimal("10"),
                stock_value_difference=Decimal("-100"),
                remaining_stock_value=Decimal("0"),
                voucher_type="delivery_note",
                voucher_id=f"DN-1133-{suffix}",
                consumed_layers=json.dumps([{"layer_id": str(source_layer.id), "qty": "10", "rate": "10"}]),
            )
        )
        returned = PurchaseReceipt(
            company="cacao",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            document_no=f"RET-1133-C-{suffix}",
            posting_date=FECHA,
            docstatus=1,
            is_return=True,
            reversal_of=receipt.id,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(returned)
        database.session.commit()

        line = SimpleNamespace(item_code="ART01", qty=Decimal("2"), uom="UND")
        with pytest.raises(PostingError, match="excede la cantidad disponible"):
            _purchase_return_cost(returned, line, "BOD01", Decimal("2"))
