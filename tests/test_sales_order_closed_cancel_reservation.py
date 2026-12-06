# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes
"""#1820: cancelación/cierre tardío no debe consumir reservas ajenas."""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from threading import Event, current_thread

import pytest

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.database import (
    DeliveryNote,
    DeliveryNoteItem,
    DocumentRelation,
    SalesOrder,
    SalesOrderItem,
    StockBin,
    User,
    database,
)
from cacao_accounting.ventas import routes as sales_routes
from cacao_accounting.ventas import services as sales_services
from cacao_accounting.ventas.services import (
    _release_reservation_for_closed_sales_order,
    _release_reservation_for_sales_order,
)
from conftest import _sembrar_entorno, _seed_worker_base_data

DESKTOP = os.environ.get("CACAO_ACCOUNTING_DESKTOP", "").strip().lower() in {"1", "true", "yes", "on"}


def _seed_two_orders(app):
    with app.app_context():
        db = database
        # reuse existing company/item/warehouse seeded by entorno fixtures where possible
        company = "cacao"
        # minimal stock bin
        bin_row = db.session.execute(
            db.select(StockBin).filter_by(company=company, item_code="ITM1820", warehouse="WH1820")
        ).scalar_one_or_none()
        if bin_row is None:
            from cacao_accounting.database import Item, UOM, Warehouse

            if db.session.execute(db.select(UOM).filter_by(code="U1820")).scalar_one_or_none() is None:
                db.session.add(UOM(code="U1820", name="U1820"))
            if db.session.get(Item, "ITM1820") is None:
                db.session.add(
                    Item(code="ITM1820", name="Item 1820", item_type="goods", is_stock_item=True, default_uom="U1820")
                )
            if db.session.execute(db.select(Warehouse).filter_by(code="WH1820")).scalar_one_or_none() is None:
                db.session.add(Warehouse(code="WH1820", name="WH1820", company=company))
            db.session.flush()
            bin_row = StockBin(
                company=company, item_code="ITM1820", warehouse="WH1820", actual_qty=Decimal("20"), reserved_qty=Decimal("15")
            )
            db.session.add(bin_row)
        bin_row.reserved_qty = Decimal("15")
        so_a = SalesOrder(
            company=company,
            customer_id=None,
            status="open",
            docstatus=1,
            stock_reservation_status="reserved",
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=1,
        )
        so_b = SalesOrder(
            company=company,
            customer_id=None,
            status="open",
            docstatus=1,
            stock_reservation_status="reserved",
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=1,
        )
        db.session.add_all([so_a, so_b])
        db.session.flush()
        db.session.add_all(
            [
                SalesOrderItem(
                    sales_order_id=so_a.id,
                    item_code="ITM1820",
                    warehouse="WH1820",
                    qty=Decimal("10"),
                    qty_in_base_uom=Decimal("10"),
                ),
                SalesOrderItem(
                    sales_order_id=so_b.id,
                    item_code="ITM1820",
                    warehouse="WH1820",
                    qty=Decimal("5"),
                    qty_in_base_uom=Decimal("5"),
                ),
            ]
        )
        db.session.commit()
        return so_a.id, so_b.id


def _race_database_uri(tmp_path: Path) -> str:
    """Usa el motor de la matriz cuando está habilitado; SQLite aislado en local."""
    configured = str(configuracion.get("SQLALCHEMY_DATABASE_URI", ""))
    if os.environ.get("CHECK_DATABASE", "").strip().lower() in {"1", "true", "yes", "on"} and not configured.startswith(
        "sqlite:"
    ):
        return configured
    return f"sqlite:///{tmp_path / 'reservation-race.sqlite'}"


@pytest.fixture
def reservation_race_app(tmp_path: Path, request):
    """App Desktop con el motor de prueba para competir con sesiones reales."""
    app = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": _race_database_uri(tmp_path),
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "SECRET_KEY": "test-reservation-race-secret",
            "MODO_ESCRITORIO": True,
        }
    )
    with app.app_context():
        database.create_all()
        _seed_worker_base_data(app)
        _sembrar_entorno(app, request, restaurar_libro_secundario=False)
    yield app
    with app.app_context():
        database.session.remove()
        database.engine.dispose()


def _race_client(app):
    """Cliente autenticado para una petición concurrente de ventas."""
    with app.app_context():
        admin_id = database.session.execute(database.select(User.id).filter_by(user="admin")).scalar_one()
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = str(admin_id)
        session["_fresh"] = True
    return client


def test_release_is_idempotent_for_closed_order(app, entorno_contable):
    del entorno_contable
    so_a, _so_b = _seed_two_orders(app)
    with app.app_context():
        so = database.session.get(SalesOrder, so_a)
        bin_row = database.session.execute(
            database.select(StockBin).filter_by(company="cacao", item_code="ITM1820", warehouse="WH1820")
        ).scalar_one()
        _release_reservation_for_closed_sales_order(so)
        so.status = "closed"
        database.session.commit()
        before = Decimal(str(bin_row.reserved_qty))
        _release_reservation_for_sales_order(database.session.get(SalesOrder, so_a))
        database.session.commit()
        bin_row = database.session.execute(
            database.select(StockBin).filter_by(company="cacao", item_code="ITM1820", warehouse="WH1820")
        ).scalar_one()
        assert Decimal(str(bin_row.reserved_qty)) == before


def test_posted_order_cancellation_releases_reservation_under_internal_controls(reservation_race_app):
    """The authorized cancellation path can update operational reservation state after posting."""
    so_id, _other_order_id = _seed_two_orders(reservation_race_app)
    with reservation_race_app.app_context():
        reservation_race_app.config["INTERNAL_CONTROLS_ENFORCE"] = True
        order = database.session.get(SalesOrder, so_id)
        assert order is not None and order.docstatus == 1

        _release_reservation_for_sales_order(order)
        database.session.commit()

        saved_order = database.session.get(SalesOrder, so_id)
        bin_row = database.session.execute(
            database.select(StockBin).filter_by(company="cacao", item_code="ITM1820", warehouse="WH1820")
        ).scalar_one()
        assert saved_order is not None and saved_order.stock_reservation_status == "released"
        assert Decimal(str(bin_row.reserved_qty)) == Decimal("5")


@pytest.mark.skipif(DESKTOP, reason="El flujo de aprobación es una función de Cloud.")
def test_late_cancellation_approval_after_close_does_not_consume_other_reservations(entorno_contable_aislado):
    """Solicitud+cierre+aprobación tardía no debe consumir reservas de otras órdenes (#1820)."""
    app = entorno_contable_aislado.app
    with app.app_context():
        from flask_login import login_user

        from cacao_accounting.approval_engine import ApprovalEngine
        from cacao_accounting.database import ApprovalMatrix, CacaoConfig, User

        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        database.session.add(CacaoConfig(key="approval_engine_enabled_cacao", value="true"))
        database.session.add(
            ApprovalMatrix(
                company_id="cacao",
                document_type="sales_order",
                user_id=admin.id,
                min_amount=0,
                max_amount=None,
                approval_level=1,
                enabled=True,
            )
        )
        database.session.commit()

    so_a, _so_b = _seed_two_orders(app)

    with app.app_context():
        from cacao_accounting.database import User

        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        so_a_obj = database.session.get(SalesOrder, so_a)
        with app.test_request_context("/"):
            login_user(admin, force=True)
            req = ApprovalEngine.request_cancellation(so_a_obj, actor=admin)
        assert req is not None
        database.session.commit()
        req_id = req.id

    with app.app_context():
        so_a_obj = database.session.get(SalesOrder, so_a)
        _release_reservation_for_closed_sales_order(so_a_obj)
        so_a_obj.status = "closed"
        database.session.commit()
        bin_row = database.session.execute(
            database.select(StockBin).filter_by(company="cacao", item_code="ITM1820", warehouse="WH1820")
        ).scalar_one()
        before = Decimal(str(bin_row.reserved_qty))

    with app.app_context():
        from flask_login import login_user

        from cacao_accounting.approval_engine import ApprovalEngine
        from cacao_accounting.database import ApprovalRequest, User

        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        so_a_obj = database.session.get(SalesOrder, so_a)
        req = database.session.get(ApprovalRequest, req_id)
        snapshot_error = None
        with app.test_request_context("/"):
            login_user(admin, force=True)
            try:
                ApprovalEngine.approve(so_a_obj, admin, request=req)
                database.session.commit()
            except ValueError as exc:
                database.session.rollback()
                snapshot_error = exc

        bin_row = database.session.execute(
            database.select(StockBin).filter_by(company="cacao", item_code="ITM1820", warehouse="WH1820")
        ).scalar_one()
        # Safety invariant: late approval must never consume other orders' reservations.
        # If snapshot guard rejects stale approval, reservations remain intact.
        assert Decimal(str(bin_row.reserved_qty)) == before
        if snapshot_error is None:
            so_a_obj = database.session.get(SalesOrder, so_a)
            assert int(getattr(so_a_obj, "docstatus", 0) or 0) == 2
        else:
            assert "cambi" in str(snapshot_error).lower() or "snapshot" in str(snapshot_error).lower()


@pytest.mark.database
@pytest.mark.parametrize("winner", ["close", "cancel"])
def test_close_and_cancel_order_serialize_state(reservation_race_app, monkeypatch, winner):
    """Cierre y cancelación releen la orden bajo el mismo lock antes de reservar."""
    app = reservation_race_app
    order_id, _other_order = _seed_two_orders(app)
    first_locked = Event()
    release_first = Event()
    second_attempted = Event()
    second_acquired = Event()
    original_lock = sales_routes._lock_sales_order_for_reservation

    def observe_lock(identifier):
        second = current_thread().name.endswith("_1")
        if second:
            second_attempted.set()
        result = original_lock(identifier)
        if second:
            second_acquired.set()
        else:
            first_locked.set()
            assert release_first.wait(timeout=20)
        return result

    monkeypatch.setattr(sales_routes, "_lock_sales_order_for_reservation", observe_lock)
    monkeypatch.setattr(sales_routes, "sales_order_is_ready_to_close", lambda _order: True)

    def close_order():
        return _race_client(app).post(f"/sales/sales-order/{order_id}/close").status_code

    def cancel_order():
        return _race_client(app).post(f"/sales/sales-order/{order_id}/cancel").status_code

    try:
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="order-reservation") as workers:
            if winner == "close":
                first = workers.submit(close_order)
                assert first_locked.wait(timeout=10)
                second = workers.submit(cancel_order)
            else:
                first = workers.submit(cancel_order)
                assert first_locked.wait(timeout=10)
                second = workers.submit(close_order)
            assert second_attempted.wait(timeout=10)
            assert not second_acquired.wait(timeout=0.2)
            release_first.set()
            first_result = first.result(timeout=30)
            second_result = second.result(timeout=30)
    finally:
        release_first.set()

    assert first_result == 302
    assert second_result == 400
    with app.app_context():
        order = database.session.get(SalesOrder, order_id)
        bin_row = database.session.execute(
            database.select(StockBin).filter_by(company="cacao", item_code="ITM1820", warehouse="WH1820")
        ).scalar_one()
        assert Decimal(str(bin_row.reserved_qty)) == Decimal("5")
        if winner == "close":
            assert order.status == "closed" and order.docstatus == 1
        else:
            assert order.docstatus == 2


def test_delivery_cancel_waits_for_close_and_does_not_restore_closed_order(reservation_race_app, monkeypatch):
    """Una DN cargada como abierta no restaura reserva si el cierre gana el lock."""
    app = reservation_race_app
    order_id, _other_order = _seed_two_orders(app)
    with app.app_context():
        order_item = database.session.execute(database.select(SalesOrderItem).filter_by(sales_order_id=order_id)).scalar_one()
        note = DeliveryNote(
            company="cacao",
            docstatus=1,
            sales_order_id=order_id,
            document_no=f"DN-RACE-{order_id[-6:]}",
            customer_name="Cliente 1820",
            reservation_released=True,
        )
        database.session.add(note)
        database.session.flush()
        note_item = DeliveryNoteItem(
            delivery_note_id=note.id,
            item_code="ITM1820",
            item_name="Item 1820",
            qty=Decimal("4"),
            uom="U1820",
            warehouse="WH1820",
        )
        database.session.add(note_item)
        database.session.flush()
        database.session.add(
            DocumentRelation(
                source_type="sales_order",
                source_id=order_id,
                source_item_id=order_item.id,
                target_type="delivery_note",
                target_id=note.id,
                target_item_id=note_item.id,
                company="cacao",
                qty=Decimal("4"),
                qty_in_base_uom=Decimal("4"),
                uom="U1820",
                relation_type="delivery",
                status="active",
            )
        )
        bin_row = database.session.execute(
            database.select(StockBin).filter_by(company="cacao", item_code="ITM1820", warehouse="WH1820")
        ).scalar_one()
        bin_row.reserved_qty = Decimal("11")
        database.session.commit()
        note_id = note.id

    first_locked = Event()
    release_first = Event()
    second_attempted = Event()
    second_acquired = Event()
    original_route_lock = sales_routes._lock_sales_order_for_reservation
    original_service_lock = sales_services._lock_sales_order_for_reservation

    def hold_route_lock(identifier):
        result = original_route_lock(identifier)
        if current_thread().name.endswith("_0"):
            first_locked.set()
            assert release_first.wait(timeout=20)
        return result

    def observe_service_lock(identifier):
        if current_thread().name.endswith("_1"):
            second_attempted.set()
        result = original_service_lock(identifier)
        if current_thread().name.endswith("_1"):
            second_acquired.set()
        return result

    monkeypatch.setattr(sales_routes, "_lock_sales_order_for_reservation", hold_route_lock)
    monkeypatch.setattr(sales_services, "_lock_sales_order_for_reservation", observe_service_lock)
    monkeypatch.setattr(sales_routes, "sales_order_is_ready_to_close", lambda _order: True)

    def close_order():
        return _race_client(app).post(f"/sales/sales-order/{order_id}/close").status_code

    def cancel_note_reservation():
        with app.app_context():
            note = database.session.get(DeliveryNote, note_id)
            sales_services._restore_reservation_for_delivery_note(note)
            database.session.commit()

    try:
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="note-reservation") as workers:
            close_future = workers.submit(close_order)
            assert first_locked.wait(timeout=10)
            note_future = workers.submit(cancel_note_reservation)
            assert second_attempted.wait(timeout=10)
            assert not second_acquired.wait(timeout=0.2)
            release_first.set()
            assert close_future.result(timeout=30) == 302
            note_future.result(timeout=30)
    finally:
        release_first.set()

    with app.app_context():
        order = database.session.get(SalesOrder, order_id)
        bin_row = database.session.execute(
            database.select(StockBin).filter_by(company="cacao", item_code="ITM1820", warehouse="WH1820")
        ).scalar_one()
        assert order.status == "closed"
        assert Decimal(str(bin_row.reserved_qty)) == Decimal("5")
