# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1802: la devolución de una entrega se valida contra la entrega origen."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import inspect

from cacao_accounting.approval_engine import approved_execution
from cacao_accounting.contabilidad.posting_service import post_delivery_note
from cacao_accounting.database import (
    Accounts,
    CompanyDefaultAccount,
    DeliveryNote,
    DeliveryNoteItem,
    DocumentRelation,
    Entity,
    GLEntry,
    Party,
    SalesOrder,
    SalesOrderItem,
    StockBin,
    StockLedgerBookEntry,
    StockLedgerEntry,
    StockValuationLayer,
    User,
    WarehouseCompanyAccount,
    database,
)
from cacao_accounting.internal_control_service import audit_actor

FECHA = date(2026, 5, 15)


def _escenario(entorno) -> tuple[str, str]:
    with entorno.app.app_context():
        cliente = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        orden = SalesOrder(
            company="cacao",
            posting_date=FECHA,
            docstatus=1,
            customer_id=cliente.id,
            customer_name=cliente.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(orden)
        database.session.flush()
        orden_linea = SalesOrderItem(
            sales_order_id=orden.id,
            item_code="ART01",
            item_name="Artículo",
            qty=Decimal("5"),
            uom="UND",
            qty_in_base_uom=Decimal("5"),
            rate=Decimal("10"),
            amount=Decimal("50"),
        )
        database.session.add(orden_linea)
        database.session.flush()
        entrega = DeliveryNote(
            company="cacao",
            posting_date=FECHA,
            docstatus=1,
            sales_order_id=orden.id,
            customer_id=cliente.id,
            customer_name=cliente.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            total=Decimal("20"),
            base_total=Decimal("20"),
            grand_total=Decimal("20"),
            base_grand_total=Decimal("20"),
        )
        database.session.add(entrega)
        database.session.flush()
        entrega_linea = DeliveryNoteItem(
            delivery_note_id=entrega.id,
            item_code="ART01",
            item_name="Artículo",
            qty=Decimal("2"),
            uom="UND",
            qty_in_base_uom=Decimal("2"),
            rate=Decimal("10"),
            amount=Decimal("20"),
            warehouse="BOD01",
        )
        database.session.add(entrega_linea)
        database.session.flush()
        devolucion = DeliveryNote(
            company="cacao",
            posting_date=FECHA,
            docstatus=0,
            is_return=True,
            reversal_of=entrega.id,
            sales_order_id=orden.id,
            customer_id=cliente.id,
            customer_name=cliente.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            total=Decimal("20"),
            base_total=Decimal("20"),
            grand_total=Decimal("20"),
            base_grand_total=Decimal("20"),
        )
        database.session.add(devolucion)
        database.session.flush()
        devolucion_linea = DeliveryNoteItem(
            delivery_note_id=devolucion.id,
            item_code="ART01",
            item_name="Artículo",
            qty=Decimal("2"),
            uom="UND",
            qty_in_base_uom=Decimal("2"),
            rate=Decimal("10"),
            amount=Decimal("20"),
            warehouse="BOD01",
        )
        database.session.add(devolucion_linea)
        database.session.flush()
        database.session.add(
            DocumentRelation(
                company="cacao",
                source_type="sales_order",
                source_id=orden.id,
                source_item_id=orden_linea.id,
                target_type="delivery_note",
                target_id=entrega.id,
                target_item_id=entrega_linea.id,
                qty=Decimal("2"),
                qty_in_base_uom=Decimal("2"),
                uom="UND",
                rate=Decimal("10"),
                amount=Decimal("20"),
                relation_type="delivery",
                status="active",
            )
        )
        database.session.add(
            DocumentRelation(
                company="cacao",
                source_type="delivery_note",
                source_id=entrega.id,
                source_item_id=entrega_linea.id,
                target_type="delivery_note",
                target_id=devolucion.id,
                target_item_id=devolucion_linea.id,
                qty=Decimal("2"),
                qty_in_base_uom=Decimal("2"),
                uom="UND",
                rate=Decimal("10"),
                amount=Decimal("20"),
                relation_type="delivery_return",
                status="active",
            )
        )
        database.session.commit()
        return devolucion.id, orden.id


def _cliente(entorno):
    """Autentica al administrador sobre la app SQLite aislada."""
    user_id = str(inspect(entorno.admin_user).identity[0])
    client = entorno.app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_fresh"] = True
    return client


def _post_source(entorno) -> tuple[str, str, str, str]:
    """Crea una entrega real con stock, capa, SLE y GL antes de la devolución."""
    with entorno.app.app_context():
        devolucion_id, _ = _escenario(entorno)
        devolucion = database.session.get(DeliveryNote, devolucion_id)
        source = database.session.get(DeliveryNote, devolucion.reversal_of)
        source_item = database.session.execute(
            database.select(DeliveryNoteItem).filter_by(delivery_note_id=source.id)
        ).scalar_one()
        return_item = database.session.execute(
            database.select(DeliveryNoteItem).filter_by(delivery_note_id=devolucion.id)
        ).scalar_one()
        entity = database.session.execute(database.select(Entity).filter_by(code="cacao")).scalar_one()
        entity.valuation_method = "fifo"
        defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        inventory = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="1109")).scalar_one()
        cogs = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="5101")).scalar_one()
        defaults.default_cogs = cogs.id
        mapping = database.session.execute(
            database.select(WarehouseCompanyAccount).filter_by(warehouse_code="BOD01", company="cacao")
        ).scalar_one_or_none()
        if mapping is None:
            database.session.add(
                WarehouseCompanyAccount(warehouse_code="BOD01", company="cacao", inventory_account_id=inventory.id)
            )
        else:
            mapping.inventory_account_id = inventory.id
        database.session.add(
            StockBin(
                company="cacao",
                item_code="ART01",
                warehouse="BOD01",
                actual_qty=Decimal("5"),
                stock_value=Decimal("50"),
                valuation_rate=Decimal("10"),
            )
        )
        database.session.add(
            StockValuationLayer(
                company="cacao",
                item_code="ART01",
                warehouse="BOD01",
                qty=Decimal("5"),
                rate=Decimal("10"),
                stock_value_difference=Decimal("50"),
                remaining_qty=Decimal("5"),
                remaining_stock_value=Decimal("50"),
                posting_date=date(2026, 5, 1),
                voucher_type="stock_entry",
                voucher_id="SEED-1802",
            )
        )
        database.session.commit()
        actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        with audit_actor(actor.id, actor.name), approved_execution(source, actor.id):
            post_delivery_note(source)
        database.session.commit()
        return source.id, source_item.id, devolucion.id, return_item.id


def _assert_gl_posting(entries: list[GLEntry], debit_account: str, credit_account: str, amount: Decimal) -> None:
    """Cada libro refleja las cuentas y el importe de la salida o devolución."""
    assert entries
    ledger_ids = {entry.ledger_id for entry in entries}
    assert len(ledger_ids) == 2
    for ledger_id in ledger_ids:
        ledger_entries = [entry for entry in entries if entry.ledger_id == ledger_id]
        assert {entry.account_id for entry in ledger_entries} == {debit_account, credit_account}
        assert sum((entry.debit for entry in ledger_entries if entry.account_id == debit_account), Decimal("0")) == amount
        assert sum((entry.credit for entry in ledger_entries if entry.account_id == credit_account), Decimal("0")) == amount
        assert sum((entry.credit for entry in ledger_entries if entry.account_id == debit_account), Decimal("0")) == Decimal(
            "0"
        )
        assert sum((entry.debit for entry in ledger_entries if entry.account_id == credit_account), Decimal("0")) == Decimal(
            "0"
        )


@pytest.mark.parametrize(
    "environment_fixture",
    ["entorno_contable_aislado", "entorno_contable_postgresql"],
    ids=["sqlite", "postgresql"],
)
def test_submit_http_devolucion_aprueba_y_contabiliza_stock_y_gl(request, environment_fixture):
    """El flujo HTTP restituye dos unidades y conserva la relación con la entrega."""
    entorno = request.getfixturevalue(environment_fixture)
    app = entorno.app
    app.config["MODO_ESCRITORIO"] = False
    source_id, source_item_id, return_id, return_item_id = _post_source(entorno)
    client = _cliente(entorno)

    response = client.post(f"/sales/delivery-note/{return_id}/submit", follow_redirects=True)

    assert response.status_code == 200
    assert "Nota de entrega aprobada." in response.get_data(as_text=True)
    with app.app_context():
        devolucion = database.session.get(DeliveryNote, return_id)
        source_line = database.session.get(DeliveryNoteItem, source_item_id)
        assert devolucion.docstatus == 1
        assert devolucion.is_return is True
        assert devolucion.reversal_of == source_id
        assert Decimal(str(source_line.qty)) == Decimal("2")

        relation = database.session.execute(
            database.select(DocumentRelation).filter_by(
                source_type="delivery_note",
                source_id=source_id,
                source_item_id=source_item_id,
                target_type="delivery_note",
                target_id=return_id,
                target_item_id=return_item_id,
            )
        ).scalar_one()
        assert relation.status == "active"
        assert Decimal(str(relation.qty)) == Decimal("2")

        source_movements = (
            database.session.execute(
                database.select(StockLedgerEntry).filter_by(voucher_type="delivery_note", voucher_id=source_id)
            )
            .scalars()
            .all()
        )
        return_movements = (
            database.session.execute(
                database.select(StockLedgerEntry).filter_by(voucher_type="delivery_note", voucher_id=return_id)
            )
            .scalars()
            .all()
        )
        assert sum((row.qty_change for row in source_movements), Decimal("0")) == Decimal("-2")
        assert sum((row.qty_change for row in return_movements), Decimal("0")) == Decimal("2")
        assert sum((row.stock_value_difference for row in return_movements), Decimal("0")) == Decimal("20")

        stock_bin = database.session.execute(
            database.select(StockBin).filter_by(company="cacao", item_code="ART01", warehouse="BOD01")
        ).scalar_one()
        assert Decimal(str(stock_bin.actual_qty)) == Decimal("5")
        assert Decimal(str(stock_bin.stock_value)) == Decimal("50")
        return_layers = (
            database.session.execute(
                database.select(StockValuationLayer).filter_by(voucher_type="delivery_note", voucher_id=return_id)
            )
            .scalars()
            .all()
        )
        assert sum((row.qty for row in return_layers), Decimal("0")) == Decimal("2")
        assert sum((row.stock_value_difference for row in return_layers), Decimal("0")) == Decimal("20")

        return_books = (
            database.session.execute(
                database.select(StockLedgerBookEntry).where(
                    StockLedgerBookEntry.stock_ledger_entry_id.in_([row.id for row in return_movements])
                )
            )
            .scalars()
            .all()
        )
        assert len(return_books) == 2
        assert all(Decimal(str(row.book_amount)) == Decimal("20") for row in return_books)

        source_gl = database.session.execute(database.select(GLEntry).filter_by(voucher_id=source_id)).scalars().all()
        return_gl = database.session.execute(database.select(GLEntry).filter_by(voucher_id=return_id)).scalars().all()
        inventory_account_id = database.session.execute(
            database.select(Accounts.id).filter_by(entity="cacao", code="1109")
        ).scalar_one()
        cogs_account_id = database.session.execute(
            database.select(Accounts.id).filter_by(entity="cacao", code="5101")
        ).scalar_one()
        _assert_gl_posting(source_gl, debit_account=cogs_account_id, credit_account=inventory_account_id, amount=Decimal("20"))
        _assert_gl_posting(return_gl, debit_account=inventory_account_id, credit_account=cogs_account_id, amount=Decimal("20"))


@pytest.mark.parametrize(
    "environment_fixture",
    ["entorno_contable_aislado", "entorno_contable_postgresql"],
    ids=["sqlite", "postgresql"],
)
def test_cancelar_http_devolucion_reversa_stock_y_gl_sin_borrar_evidencia(request, environment_fixture):
    """Cancelling a customer return restores the delivered stock append-only."""
    entorno = request.getfixturevalue(environment_fixture)
    app = entorno.app
    app.config["MODO_ESCRITORIO"] = False
    source_id, _source_item_id, return_id, _return_item_id = _post_source(entorno)
    client = _cliente(entorno)
    submitted = client.post(f"/sales/delivery-note/{return_id}/submit", follow_redirects=True)
    assert submitted.status_code == 200

    with app.app_context():
        original_stock_ids = set(
            database.session.scalars(
                database.select(StockLedgerEntry.id).filter_by(voucher_type="delivery_note", voucher_id=return_id)
            ).all()
        )
        original_gl_ids = set(database.session.scalars(database.select(GLEntry.id).filter_by(voucher_id=return_id)).all())
        assert original_stock_ids
        assert original_gl_ids

    cancelled = client.post(
        f"/sales/delivery-note/{return_id}/cancel",
        data={"reason": "Devolución registrada por error", "cancellation_date": FECHA.isoformat()},
        follow_redirects=True,
    )
    assert cancelled.status_code == 200

    with app.app_context():
        returned = database.session.get(DeliveryNote, return_id)
        stock_bin = database.session.execute(
            database.select(StockBin).filter_by(company="cacao", item_code="ART01", warehouse="BOD01")
        ).scalar_one()
        stock_rows = database.session.scalars(
            database.select(StockLedgerEntry).filter_by(voucher_type="delivery_note", voucher_id=return_id)
        ).all()
        gl_rows = database.session.scalars(database.select(GLEntry).filter_by(voucher_id=return_id)).all()
        relation = database.session.execute(
            database.select(DocumentRelation).filter_by(
                source_type="delivery_note",
                source_id=source_id,
                target_type="delivery_note",
                target_id=return_id,
                relation_type="delivery_return",
            )
        ).scalar_one()
        assert returned is not None and returned.docstatus == 2
        assert Decimal(str(stock_bin.actual_qty)) == Decimal("3")
        assert Decimal(str(stock_bin.stock_value)) == Decimal("30")
        assert original_stock_ids <= {row.id for row in stock_rows}
        assert original_gl_ids <= {row.id for row in gl_rows}
        assert len(stock_rows) > len(original_stock_ids)
        assert len(gl_rows) > len(original_gl_ids)
        assert relation.status == "reverted"


@pytest.mark.parametrize("fallo", ["relacion", "cantidad"])
@pytest.mark.parametrize(
    "environment_fixture",
    ["entorno_contable_aislado", "entorno_contable_postgresql"],
    ids=["sqlite", "postgresql"],
)
def test_submit_http_rechaza_devolucion_invalida_sin_evidencia(request, environment_fixture, fallo):
    """Un vínculo inválido o exceder lo entregado deja el borrador sin SLE/GL."""
    entorno = request.getfixturevalue(environment_fixture)
    app = entorno.app
    app.config["MODO_ESCRITORIO"] = False
    source_id, _, return_id, return_item_id = _post_source(entorno)
    with app.app_context():
        relation = database.session.execute(
            database.select(DocumentRelation).filter_by(target_type="delivery_note", target_id=return_id)
        ).scalar_one()
        if fallo == "relacion":
            relation.status = "reverted"
            mensaje = "relación activa con el documento origen"
        else:
            item = database.session.get(DeliveryNoteItem, return_item_id)
            item.qty = Decimal("3")
            item.qty_in_base_uom = Decimal("3")
            item.amount = Decimal("30")
            relation.qty = Decimal("3")
            relation.qty_in_base_uom = Decimal("3")
            relation.amount = Decimal("30")
            mensaje = "excede la capacidad disponible del origen"
        database.session.commit()

    response = _cliente(entorno).post(f"/sales/delivery-note/{return_id}/submit", follow_redirects=True)

    assert response.status_code == 200
    assert mensaje in response.get_data(as_text=True)
    with app.app_context():
        assert database.session.get(DeliveryNote, return_id).docstatus == 0
        assert (
            database.session.execute(
                database.select(StockLedgerEntry).filter_by(voucher_type="delivery_note", voucher_id=return_id)
            )
            .scalars()
            .all()
            == []
        )
        assert (
            database.session.execute(
                database.select(StockValuationLayer).filter_by(voucher_type="delivery_note", voucher_id=return_id)
            )
            .scalars()
            .all()
            == []
        )
        return_movement_ids = database.select(StockLedgerEntry.id).filter_by(
            voucher_type="delivery_note", voucher_id=return_id
        )
        assert (
            database.session.execute(
                database.select(StockLedgerBookEntry.id).where(
                    StockLedgerBookEntry.stock_ledger_entry_id.in_(return_movement_ids)
                )
            ).first()
            is None
        )
        assert database.session.execute(database.select(GLEntry).filter_by(voucher_id=return_id)).scalars().all() == []
        stock_bin = database.session.execute(
            database.select(StockBin).filter_by(company="cacao", item_code="ART01", warehouse="BOD01")
        ).scalar_one()
        assert Decimal(str(stock_bin.actual_qty)) == Decimal("3")
        assert Decimal(str(stock_bin.stock_value)) == Decimal("30")
        assert (
            database.session.execute(
                database.select(StockLedgerEntry).filter_by(voucher_type="delivery_note", voucher_id=source_id)
            )
            .scalars()
            .all()
        )
