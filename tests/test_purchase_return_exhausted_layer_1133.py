# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1133: una devolución no consume capas de otra recepción si la origen se agotó."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest

from cacao_accounting.approval_engine import approved_execution
from cacao_accounting.contabilidad.posting_service import (
    PostingError,
    _purchase_return_cost,
    post_delivery_note,
    post_purchase_receipt,
)
from cacao_accounting.database import (
    Accounts,
    CompanyDefaultAccount,
    DeliveryNote,
    DeliveryNoteItem,
    GLEntry,
    Item,
    Party,
    PurchaseReceipt,
    PurchaseReceiptItem,
    StockBin,
    StockLedgerEntry,
    StockValuationLayer,
    UOM,
    User,
    Warehouse,
    WarehouseCompanyAccount,
    database,
)
from cacao_accounting.internal_control_service import audit_actor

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


def _seed_bridge_and_warehouse_account() -> None:
    """Asegura cuentas puente e inventario para postear documentos reales."""
    defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
    bridge = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="2103")).scalar_one_or_none()
    if bridge is None:
        bridge = Accounts(
            entity="cacao",
            code="2103",
            name="Puente de compras",
            classification="liability",
            account_type="bridge",
        )
        database.session.add(bridge)
        database.session.flush()
    inventory = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="1109")).scalar_one()
    defaults.bridge_account_id = bridge.id
    mapping = database.session.execute(
        database.select(WarehouseCompanyAccount).filter_by(warehouse_code="BOD01", company="cacao")
    ).scalar_one_or_none()
    if mapping is None:
        database.session.add(
            WarehouseCompanyAccount(warehouse_code="BOD01", company="cacao", inventory_account_id=inventory.id)
        )
    else:
        mapping.inventory_account_id = inventory.id
    database.session.commit()


def _receipt(*, is_return: bool, reversal_of: str | None, qty: str, rate: str) -> PurchaseReceipt:
    """Crea una recepción/devolución aprobada con una línea real."""
    suffix = uuid4().hex[:8]
    supplier = database.session.execute(database.select(Party).filter_by(code="PRV001")).scalar_one()
    item = database.session.execute(database.select(Item).filter_by(code="ART01")).scalar_one()
    uom = database.session.execute(database.select(UOM).filter_by(code="UND")).scalar_one()
    warehouse = database.session.execute(database.select(Warehouse).filter_by(code="BOD01")).scalar_one()
    amount = Decimal(qty) * Decimal(rate)
    receipt = PurchaseReceipt(
        company="cacao",
        supplier_id=supplier.id,
        supplier_name=supplier.name,
        document_no=f"{'RET' if is_return else 'REC'}-2430-{suffix}",
        posting_date=date(2026, 5, 25) if is_return else date(2026, 5, 10),
        docstatus=1,
        is_return=is_return,
        reversal_of=reversal_of,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        total=amount,
        base_total=amount,
        grand_total=amount,
    )
    database.session.add(receipt)
    database.session.flush()
    database.session.add(
        PurchaseReceiptItem(
            purchase_receipt_id=receipt.id,
            item_code=item.code,
            item_name=item.name,
            qty=Decimal(qty),
            qty_in_base_uom=Decimal(qty),
            uom=uom.code,
            rate=Decimal(rate),
            amount=amount,
            base_amount=amount,
            warehouse=warehouse.code,
        )
    )
    database.session.commit()
    return receipt


def _post_receipt(receipt: PurchaseReceipt, actor: User) -> None:
    """Postea una recepción mediante el flujo autorizado real."""
    with audit_actor(actor.id, actor.name), approved_execution(receipt, actor.id):
        post_purchase_receipt(receipt)
    database.session.commit()


def test_devolucion_e2e_rechaza_capa_agotada_por_salida_real(entorno_contable_aislado):
    """Recepción A → salida real → recepción B → devolución A rechazada sin residuos."""
    app = entorno_contable_aislado.app
    with app.app_context():
        _seed_bridge_and_warehouse_account()
        actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        source = _receipt(is_return=False, reversal_of=None, qty="10", rate="10")
        _post_receipt(source, actor)

        note = DeliveryNote(
            company="cacao",
            posting_date=date(2026, 5, 15),
            document_no=f"DN-2430-{uuid4().hex[:8]}",
            customer_name="Cliente 2430",
            docstatus=1,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(note)
        database.session.flush()
        database.session.add(
            DeliveryNoteItem(
                delivery_note_id=note.id,
                item_code="ART01",
                item_name="Artículo 2430",
                qty=Decimal("10"),
                qty_in_base_uom=Decimal("10"),
                uom="UND",
                rate=Decimal("10"),
                amount=Decimal("100"),
                warehouse="BOD01",
            )
        )
        database.session.commit()
        with audit_actor(actor.id, actor.name), approved_execution(note, actor.id):
            post_delivery_note(note)
        database.session.commit()

        replacement = _receipt(is_return=False, reversal_of=None, qty="10", rate="20")
        _post_receipt(replacement, actor)
        returned = _receipt(is_return=True, reversal_of=source.id, qty="10", rate="10")
        bin_before = database.session.execute(
            database.select(StockBin).filter_by(company="cacao", item_code="ART01", warehouse="BOD01")
        ).scalar_one()
        before = (Decimal(bin_before.actual_qty), Decimal(bin_before.stock_value))

        with pytest.raises(PostingError, match="excede la cantidad disponible"):
            with audit_actor(actor.id, actor.name), approved_execution(returned, actor.id):
                post_purchase_receipt(returned)
        database.session.rollback()

        assert database.session.get(PurchaseReceipt, returned.id).docstatus == 1
        assert (
            database.session.execute(database.select(StockLedgerEntry.id).filter_by(voucher_id=returned.id)).scalars().all()
            == []
        )
        assert database.session.execute(database.select(GLEntry.id).filter_by(voucher_id=returned.id)).scalars().all() == []
        bin_after = database.session.execute(
            database.select(StockBin).filter_by(company="cacao", item_code="ART01", warehouse="BOD01")
        ).scalar_one()
        assert (Decimal(bin_after.actual_qty), Decimal(bin_after.stock_value)) == before
