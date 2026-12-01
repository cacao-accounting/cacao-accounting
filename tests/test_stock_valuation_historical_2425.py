# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2425: valoración histórica end-to-end, stock negativo y GL consistente."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.approval_engine import approved_execution
from cacao_accounting.contabilidad.posting_service import (
    PostingError,
    _valuation_queue,
    post_delivery_note,
    post_purchase_receipt,
)
from cacao_accounting.database import (
    Accounts,
    CompanyDefaultAccount,
    DeliveryNote,
    DeliveryNoteItem,
    Entity,
    GLEntry,
    Item,
    Party,
    PurchaseReceipt,
    PurchaseReceiptItem,
    StockBin,
    StockLedgerEntry,
    UOM,
    User,
    WarehouseCompanyAccount,
    database,
)
from cacao_accounting.internal_control_service import audit_actor

WAREHOUSE = "BOD01"
SUPPLIER = "PRV001"
UOM_CODE = "UND"


def _seed_posting_accounts() -> None:
    """Garantiza puente de compras, inventario y costo de ventas para postear."""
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
    cogs = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="5101")).scalar_one()
    defaults.bridge_account_id = bridge.id
    defaults.default_cogs = cogs.id
    mapping = database.session.execute(
        database.select(WarehouseCompanyAccount).filter_by(warehouse_code=WAREHOUSE, company="cacao")
    ).scalar_one_or_none()
    if mapping is None:
        database.session.add(
            WarehouseCompanyAccount(warehouse_code=WAREHOUSE, company="cacao", inventory_account_id=inventory.id)
        )
    else:
        mapping.inventory_account_id = inventory.id
    database.session.commit()


def _seed_item(code: str, *, allow_negative_stock: bool) -> Item:
    """Crea un artículo de inventario con la política de stock indicada."""
    if database.session.execute(database.select(UOM).filter_by(code=UOM_CODE)).scalar_one_or_none() is None:
        database.session.add(UOM(code=UOM_CODE, name="Unidad"))
        database.session.flush()
    item = Item(
        code=code,
        name=f"Artículo {code}",
        item_type="goods",
        is_stock_item=True,
        allow_negative_stock=allow_negative_stock,
        default_uom=UOM_CODE,
    )
    database.session.add(item)
    database.session.commit()
    return item


def _receipt(item: Item, *, posting_date: date, qty: str, rate: str) -> PurchaseReceipt:
    """Persiste una recepción aprobada con una línea real."""
    supplier = database.session.execute(database.select(Party).filter_by(code=SUPPLIER)).scalar_one()
    amount = Decimal(qty) * Decimal(rate)
    receipt = PurchaseReceipt(
        company="cacao",
        supplier_id=supplier.id,
        supplier_name=supplier.name,
        document_no=f"REC-2425-{uuid4().hex[:8]}",
        posting_date=posting_date,
        docstatus=1,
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
            uom=UOM_CODE,
            rate=Decimal(rate),
            amount=amount,
            base_amount=amount,
            warehouse=WAREHOUSE,
        )
    )
    database.session.commit()
    return receipt


def _delivery_note(item: Item, *, posting_date: date, qty: str, rate: str) -> DeliveryNote:
    """Persiste una nota de entrega aprobada con una línea real."""
    note = DeliveryNote(
        company="cacao",
        posting_date=posting_date,
        document_no=f"DN-2425-{uuid4().hex[:8]}",
        customer_name="Cliente 2425",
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
            item_code=item.code,
            item_name=item.name,
            qty=Decimal(qty),
            qty_in_base_uom=Decimal(qty),
            uom=UOM_CODE,
            rate=Decimal(rate),
            amount=Decimal(qty) * Decimal(rate),
            warehouse=WAREHOUSE,
        )
    )
    database.session.commit()
    return note


def _post(document, actor: User) -> None:
    """Ejecuta el posting dentro del alcance autorizado real."""
    with audit_actor(actor.id, actor.name), approved_execution(document, actor.id):
        if isinstance(document, PurchaseReceipt):
            post_purchase_receipt(document)
        else:
            post_delivery_note(document)
    database.session.commit()


def _admin() -> User:
    """Obtiene el usuario administrador sembrado por el entorno contable."""
    return database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()


def _bin(item: Item) -> StockBin:
    """Lee el bin del artículo en la bodega de prueba."""
    return database.session.execute(
        database.select(StockBin).filter_by(company="cacao", item_code=item.code, warehouse=WAREHOUSE)
    ).scalar_one()


def _assert_gl_cost(document_id: str, item: Item, amount: Decimal, cogs_id: str, inventory_id: str) -> None:
    """Comprueba que el GL registra el costo histórico y el crédito de inventario."""
    entries = (
        database.session.execute(database.select(GLEntry).filter_by(voucher_type="delivery_note", voucher_id=document_id))
        .scalars()
        .all()
    )
    for ledger_id in {entry.ledger_id for entry in entries}:
        ledger_entries = [entry for entry in entries if entry.ledger_id == ledger_id]
        assert sum((Decimal(str(entry.debit)) for entry in ledger_entries), Decimal("0")) == amount
        assert sum((Decimal(str(entry.credit)) for entry in ledger_entries), Decimal("0")) == amount
        assert any(entry.account_id == cogs_id and Decimal(str(entry.debit)) == amount for entry in ledger_entries)
        assert any(entry.account_id == inventory_id and Decimal(str(entry.credit)) == amount for entry in ledger_entries)


def test_posting_retroactivo_fifo_usa_solo_capas_historicas(entorno_contable_aislado):
    """Una salida backdated se costea con la recepción previa, no con la futura."""
    with entorno_contable_aislado.app.app_context():
        _seed_posting_accounts()
        entity = database.session.execute(database.select(Entity).filter_by(code="cacao")).scalar_one()
        entity.valuation_method = "fifo"
        item = _seed_item(f"ART-2425-{uuid4().hex[:8].upper()}", allow_negative_stock=False)
        actor = _admin()

        future = _receipt(item, posting_date=date(2026, 5, 10), qty="5", rate="10")
        _post(future, actor)
        rejected = _delivery_note(item, posting_date=date(2026, 5, 5), qty="5", rate="30")
        with pytest.raises(PostingError):
            _post(rejected, actor)
        database.session.rollback()
        assert _bin(item).actual_qty == Decimal("5")
        assert (
            database.session.execute(
                database.select(StockLedgerEntry.id).filter_by(voucher_type="delivery_note", voucher_id=rejected.id)
            )
            .scalars()
            .all()
            == []
        )

        historical = _receipt(item, posting_date=date(2026, 5, 1), qty="5", rate="7")
        _post(historical, actor)
        _post(rejected, actor)

        assert _bin(item).actual_qty == Decimal("5")
        assert _bin(item).stock_value == Decimal("50")
        queue = _valuation_queue("cacao", item.code, WAREHOUSE)
        assert [(entry[1], entry[2]) for entry in queue] == [(Decimal("5"), Decimal("10"))]
        cogs = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="5101")).scalar_one()
        inventory = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="1109")).scalar_one()
        _assert_gl_cost(rejected.id, item, Decimal("35"), cogs.id, inventory.id)


def test_posting_retroactivo_con_stock_negativo_no_se_revaloriza(entorno_contable_aislado):
    """Con stock negativo permitido la salida usa la tasa de la línea y no se reescribe."""
    with entorno_contable_aislado.app.app_context():
        _seed_posting_accounts()
        entity = database.session.execute(database.select(Entity).filter_by(code="cacao")).scalar_one()
        entity.valuation_method = "fifo"
        item = _seed_item(f"ART-2425-NEG-{uuid4().hex[:8].upper()}", allow_negative_stock=True)
        actor = _admin()

        note = _delivery_note(item, posting_date=date(2026, 5, 5), qty="3", rate="12")
        _post(note, actor)
        cogs = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="5101")).scalar_one()
        inventory = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="1109")).scalar_one()
        _assert_gl_cost(note.id, item, Decimal("36"), cogs.id, inventory.id)
        assert _bin(item).actual_qty == Decimal("-3")
        assert _bin(item).stock_value == Decimal("-36")

        receipt = _receipt(item, posting_date=date(2026, 5, 10), qty="3", rate="20")
        _post(receipt, actor)

        _assert_gl_cost(note.id, item, Decimal("36"), cogs.id, inventory.id)
        assert _bin(item).actual_qty == Decimal("0")
        # El diferencial entre el costo provisional y la recepción real queda
        # como valor residual preservado; no reexpresa el costo ya contabilizado.
        assert _bin(item).stock_value == Decimal("24")
