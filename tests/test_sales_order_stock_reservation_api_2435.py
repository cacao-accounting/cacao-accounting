# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Atomic inventory reservations for integrations and O2C approval (#2435)."""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

import pytest

from cacao_accounting import create_app
from cacao_accounting.approval_engine import ApprovalEngine
from cacao_accounting.config import configuracion
from sqlalchemy import func

from cacao_accounting.database import (
    ApprovalRequest,
    CompanyParty,
    Item,
    ItemPrice,
    Party,
    PriceList,
    SalesOrder,
    SalesOrderItem,
    StockBin,
    User,
    database,
)
from cacao_accounting.inventario.service import InsufficientStockError
from cacao_accounting.ventas.services import create_sales_order_from_lines, reserve_sales_order_stock


def _prepare_catalog(app) -> tuple[str, PriceList]:
    """Create deterministic prices for the stock items used by this scenario."""
    with app.app_context():
        customer = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        price_list = PriceList(
            name=f"Lista reserva {uuid4().hex[:8]}",
            company="cacao",
            currency="NIO",
            is_selling=True,
            is_buying=False,
            is_default=True,
            is_active=True,
        )
        database.session.add(price_list)
        database.session.flush()
        database.session.add_all(
            [ItemPrice(item_code=code, price_list_id=price_list.id, uom="UND", price=Decimal("100")) for code in ("ART01",)]
        )
        if database.session.get(Item, "ART02") is None:
            database.session.add(
                Item(code="ART02", name="Artículo alternativo", item_type="goods", is_stock_item=True, default_uom="UND")
            )
            database.session.flush()
        database.session.add(ItemPrice(item_code="ART02", price_list_id=price_list.id, uom="UND", price=Decimal("100")))
        membership = database.session.execute(
            database.select(CompanyParty).filter_by(company="cacao", party_id=customer.id)
        ).scalar_one()
        membership.default_price_list_id = price_list.id
        database.session.commit()
        return customer.id, price_list


def _set_stock(item_code: str, *, actual: str, reserved: str = "0") -> None:
    """Set one bin inside the current test transaction."""
    bin_row = database.session.execute(
        database.select(StockBin).filter_by(company="cacao", item_code=item_code, warehouse="BOD01")
    ).scalar_one_or_none()
    if bin_row is None:
        bin_row = StockBin(
            company="cacao",
            item_code=item_code,
            warehouse="BOD01",
            actual_qty=Decimal(actual),
            reserved_qty=Decimal(reserved),
            stock_value=Decimal("0"),
        )
        database.session.add(bin_row)
    else:
        bin_row.actual_qty = Decimal(actual)
        bin_row.reserved_qty = Decimal(reserved)


def _create_reserved_order(customer_id: str, qty: str = "1") -> SalesOrder:
    """Create one structured order with a reservation held before approval."""
    return create_sales_order_from_lines(
        company="cacao",
        customer_id=customer_id,
        posting_date=date(2026, 5, 15),
        transaction_currency="NIO",
        remarks="Pedido de integración",
        reserve_stock=True,
        lines=[{"item_code": "ART01", "qty": Decimal(qty), "uom": "UND", "warehouse": "BOD01"}],
    )


def test_create_reserves_stock_atomically_and_retry_is_idempotent(entorno_contable_aislado) -> None:
    """The draft holds StockBin availability and a repeated call does not add twice."""
    app = entorno_contable_aislado.app
    customer_id, _price_list = _prepare_catalog(app)
    with app.app_context():
        _set_stock("ART01", actual="1")
        order = _create_reserved_order(customer_id)
        order_id = order.id
        assert order.docstatus == 0
        assert order.stock_reservation_status == "reserved"
        reserve_sales_order_stock(order_id)
        reserve_sales_order_stock(order_id)
        database.session.commit()

        bin_row = database.session.execute(
            database.select(StockBin).filter_by(company="cacao", item_code="ART01", warehouse="BOD01")
        ).scalar_one()
        assert bin_row.actual_qty == Decimal("1")
        assert bin_row.reserved_qty == Decimal("1")


def test_insufficient_multi_line_reservation_rolls_back_order_and_all_bins(entorno_contable_aislado) -> None:
    """A short line raises a stable domain error without partial reservation."""
    app = entorno_contable_aislado.app
    customer_id, _price_list = _prepare_catalog(app)
    with app.app_context():
        _set_stock("ART01", actual="5")
        _set_stock("ART02", actual="0")
        orders_before = database.session.execute(database.select(func.count(SalesOrder.id))).scalar_one()
        with pytest.raises(InsufficientStockError) as error:
            create_sales_order_from_lines(
                company="cacao",
                customer_id=customer_id,
                posting_date=date(2026, 5, 15),
                transaction_currency="NIO",
                reserve_stock=True,
                lines=[
                    {"item_code": code, "qty": Decimal("1"), "uom": "UND", "warehouse": "BOD01"} for code in ("ART01", "ART02")
                ],
            )
        assert error.value.code == "insufficient_stock"
        assert error.value.item_code == "ART02"
        assert error.value.available == Decimal("0")
        assert error.value.required == Decimal("1")
        assert database.session.execute(database.select(func.count(SalesOrder.id))).scalar_one() == orders_before
        bins = database.session.execute(database.select(StockBin).where(StockBin.item_code.in_(("ART01", "ART02")))).scalars()
        assert {row.item_code: row.reserved_qty for row in bins} == {
            "ART01": Decimal("0"),
            "ART02": Decimal("0"),
        }


def test_rejecting_pending_order_releases_reservation_but_rejecting_cancel_does_not(
    entorno_contable_aislado, monkeypatch
) -> None:
    """Only rejection of an order submission releases the order's reservation."""
    app = entorno_contable_aislado.app
    customer_id, _price_list = _prepare_catalog(app)
    rule = SimpleNamespace(role_id=None, id=None, max_amount=None, approval_level=1)
    monkeypatch.setattr(ApprovalEngine, "is_enabled", classmethod(lambda cls, _company: True))
    monkeypatch.setattr(ApprovalEngine, "can_approve", classmethod(lambda cls, *_args, **_kwargs: True))
    monkeypatch.setattr(ApprovalEngine, "_get_user_rules", classmethod(lambda cls, *_args, **_kwargs: [rule]))
    monkeypatch.setattr(ApprovalEngine, "_find_applicable_rule", classmethod(lambda cls, *_args, **_kwargs: rule))

    with app.app_context():
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        _set_stock("ART01", actual="2")
        order = _create_reserved_order(customer_id)
        order_id = order.id
        submission = ApprovalRequest(
            document_type="sales_order",
            document_id=order_id,
            company_id="cacao",
            requested_by=admin.id,
            current_level=1,
            required_level=1,
            status="Pending Approval",
        )
        database.session.add(submission)
        database.session.commit()
        ApprovalEngine.reject(database.session.get(SalesOrder, order_id), admin, "Sin disponibilidad", request=submission)
        database.session.commit()
        rejected = database.session.get(SalesOrder, order_id)
        bin_row = database.session.execute(
            database.select(StockBin).filter_by(company="cacao", item_code="ART01", warehouse="BOD01")
        ).scalar_one()
        assert rejected.stock_reservation_status == "released"
        assert bin_row.reserved_qty == Decimal("0")

        second_order = _create_reserved_order(customer_id)
        cancellation = ApprovalRequest(
            document_type="cancel_sales_order",
            document_id=second_order.id,
            company_id="cacao",
            requested_by=admin.id,
            current_level=1,
            required_level=1,
            status="Pending Cancellation",
        )
        database.session.add(cancellation)
        database.session.commit()
        ApprovalEngine.reject(
            database.session.get(SalesOrder, second_order.id), admin, "Mantener pedido", request=cancellation
        )
        database.session.commit()
        second_bin = database.session.execute(
            database.select(StockBin).filter_by(company="cacao", item_code="ART01", warehouse="BOD01")
        ).scalar_one()
        assert second_bin.reserved_qty == Decimal("1")
        assert database.session.get(SalesOrder, second_order.id).stock_reservation_status == "reserved"


def test_pos_outflow_cannot_consume_reserved_units(entorno_contable_aislado) -> None:
    """The posting lock rejects a non-order sale that would consume held stock."""
    app = entorno_contable_aislado.app
    with app.app_context():
        _set_stock("ART01", actual="2", reserved="1")
        from cacao_accounting.contabilidad.posting_service import _upsert_stock_bin

        with pytest.raises(InsufficientStockError) as error:
            _upsert_stock_bin(
                company="cacao",
                item_code="ART01",
                warehouse="BOD01",
                qty_change=Decimal("-2"),
                valuation_rate=Decimal("1"),
                value_change=Decimal("-2"),
                protect_reserved_qty=True,
            )
        assert error.value.code == "insufficient_stock"
        bin_row = database.session.execute(
            database.select(StockBin).filter_by(company="cacao", item_code="ART01", warehouse="BOD01")
        ).scalar_one()
        assert bin_row.actual_qty == Decimal("2")
        assert bin_row.reserved_qty == Decimal("1")


def test_two_orders_compete_for_last_unit_in_postgresql() -> None:
    """PostgreSQL row locks permit exactly one reservation for the final unit."""
    if os.environ.get("CHECK_DATABASE", "").strip().lower() not in {"1", "true", "yes"}:
        pytest.skip("Requiere CHECK_DATABASE=true y PostgreSQL.")
    uri = str(configuracion.get("SQLALCHEMY_DATABASE_URI", ""))
    if not uri.startswith(("postgresql:", "postgresql+", "postgres:")):
        pytest.skip("La prueba concurrente requiere PostgreSQL real.")

    from test_purchase_receipt_return_cancel_postgresql import _drop, _isolated_url, _seed

    url, database_name = _isolated_url()
    try:
        app = create_app(
            {
                **configuracion,
                "SQLALCHEMY_DATABASE_URI": url.render_as_string(hide_password=False),
                "TESTING": True,
                "SECRET_KEY": "test-reservation-2435",
                "WTF_CSRF_ENABLED": False,
                "MODO_ESCRITORIO": False,
            }
        )
        suffix = uuid4().hex[:6].upper()
        seed = _seed(app, suffix)
        order_ids: list[str] = []
        with app.app_context():
            for index in (1, 2):
                order = SalesOrder(
                    company=seed["company"],
                    posting_date=date(2026, 5, 15),
                    transaction_currency=seed["currency"],
                    base_currency=seed["currency"],
                    exchange_rate=Decimal("1"),
                    status="open",
                    docstatus=0,
                )
                database.session.add(order)
                database.session.flush()
                database.session.add(
                    SalesOrderItem(
                        sales_order_id=order.id,
                        item_code=f"IT{suffix}",
                        qty=Decimal("1"),
                        qty_in_base_uom=Decimal("1"),
                        uom=f"U{suffix}",
                        warehouse=f"W{suffix}",
                    )
                )
                order_ids.append(order.id)
            database.session.add(
                StockBin(
                    company=seed["company"],
                    item_code=f"IT{suffix}",
                    warehouse=f"W{suffix}",
                    actual_qty=Decimal("1"),
                    reserved_qty=Decimal("0"),
                    stock_value=Decimal("10"),
                )
            )
            database.session.commit()

        barrier = Barrier(2, timeout=20)

        def reserve(order_id: str) -> str:
            with app.app_context():
                try:
                    barrier.wait(timeout=10)
                    reserve_sales_order_stock(order_id)
                    database.session.commit()
                    return "reserved"
                except InsufficientStockError:
                    database.session.rollback()
                    return "insufficient"
                finally:
                    database.session.remove()

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(reserve, order_ids))

        assert sorted(outcomes) == ["insufficient", "reserved"]
        with app.app_context():
            bin_row = database.session.execute(
                database.select(StockBin).filter_by(company=seed["company"], item_code=f"IT{suffix}", warehouse=f"W{suffix}")
            ).scalar_one()
            assert bin_row.actual_qty == Decimal("1")
            assert bin_row.reserved_qty == Decimal("1")
            reserved_orders = database.session.execute(
                database.select(func.count(SalesOrder.id)).where(
                    SalesOrder.id.in_(order_ids), SalesOrder.stock_reservation_status == "reserved"
                )
            ).scalar_one()
            assert reserved_orders == 1
    finally:
        _drop(url, database_name)
