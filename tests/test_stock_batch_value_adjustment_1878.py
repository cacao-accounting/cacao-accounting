# SPDX-License-Identifier: Apache-2.0
"""#1878: ajuste de solo valor por lote no debe dejar valor de lote negativo."""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from threading import Event
from time import monotonic
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.engine import make_url

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.contabilidad.posting_service import PostingError, _movement_outflow_issue
from cacao_accounting.contabilidad import posting_service
from cacao_accounting.database import (
    AccountingPeriod,
    Batch,
    Book,
    Currency,
    Entity,
    FiscalYear,
    Item,
    StockBin,
    StockLedgerEntry,
    StockValuationLayer,
    UOM,
    Warehouse,
    database,
)


def _confirmar_espera_por_lock(app, pid: int, timeout: float) -> str:
    """Espera hasta que PostgreSQL reporte a la sesiÃ³n bloqueada."""
    deadline = monotonic() + timeout
    with app.app_context():
        while monotonic() < deadline:
            result = (
                database.session.execute(
                    text("SELECT wait_event_type, wait_event FROM pg_stat_activity WHERE pid = :pid"), {"pid": pid}
                )
                .mappings()
                .first()
            )
            if result is not None and result["wait_event_type"] == "Lock":
                return str(result["wait_event"])
            database.session.remove()
    pytest.fail(f"PostgreSQL no reportÃ³ espera por lock para pid={pid} en {timeout}s.")
    return ""


def _crear_base_postgresql_aislada():
    """Crea una base desechable para la regresiÃ³n concurrente PostgreSQL."""
    url = make_url(str(configuracion["SQLALCHEMY_DATABASE_URI"]))
    if os.environ.get("CHECK_DATABASE", "").strip().lower() not in {"1", "true", "yes", "on"}:
        pytest.skip("La prueba concurrente requiere CHECK_DATABASE=true.")
    if not url.drivername.startswith("postgresql"):
        pytest.skip("La prueba concurrente requiere PostgreSQL.")
    name = f"batch_value_{uuid4().hex[:10]}"
    admin = create_engine(url.set(database="postgres"))
    with admin.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    admin.dispose()
    return url.set(database=name), name


def _eliminar_base_postgresql_aislada(url, name: str) -> None:
    """Elimina la base desechable aun si una aserciÃ³n de concurrencia falla."""
    admin = create_engine(url.set(database="postgres"))
    try:
        with admin.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            try:
                connection.execute(
                    text(
                        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                        "WHERE datname = :name AND pid <> pg_backend_pid()"
                    ),
                    {"name": name},
                )
            except ProgrammingError:
                pass
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
    finally:
        admin.dispose()


@pytest.fixture
def app_1878():
    app = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "TESTING": True,
        }
    )
    with app.app_context():
        database.create_all()
        database.session.add(Currency(code="NIO", name="Cordoba", decimals=2, active=True, default=True))
        database.session.add(
            Entity(
                code="cacao",
                name="Cacao",
                company_name="Cacao SA",
                tax_id="J1",
                currency="NIO",
                enabled=True,
                status="default",
            )
        )
        database.session.flush()
        database.session.add(Book(entity="cacao", code="B1", name="B1", currency="NIO", status="activo", is_primary=True))
        fy = FiscalYear(
            entity="cacao",
            name="2026",
            year_start_date=date(2026, 1, 1),
            year_end_date=date(2026, 12, 31),
            is_closed=False,
        )
        database.session.add(fy)
        database.session.flush()
        database.session.add(
            AccountingPeriod(
                fiscal_year_id=fy.id,
                entity="cacao",
                name="2026-05",
                start=date(2026, 5, 1),
                end=date(2026, 5, 31),
                is_closed=False,
                enabled=True,
            )
        )
        database.session.add(UOM(code="UND", name="Unidad", is_active=True))
        database.session.commit()
        database.session.add(
            Item(
                code="IT-1878",
                name="Item 1878",
                item_type="goods",
                is_stock_item=True,
                default_uom="UND",
                allow_negative_stock=False,
            )
        )
        database.session.add(Warehouse(code="WH-1878", name="Bodega 1878", company="cacao"))
        database.session.commit()
        database.session.add_all(
            [
                Batch(id="LOT-A", item_code="IT-1878", batch_no="LOT-A"),
                Batch(id="LOT-B", item_code="IT-1878", batch_no="LOT-B"),
            ]
        )
        database.session.commit()
    yield app
    with app.app_context():
        database.session.remove()
        database.engine.dispose()


def test_value_only_negative_adjustment_cannot_make_batch_value_negative(app_1878):
    with app_1878.app_context():
        database.session.add(
            StockBin(
                company="cacao",
                item_code="IT-1878",
                warehouse="WH-1878",
                actual_qty=Decimal("2"),
                stock_value=Decimal("101"),
                valuation_rate=Decimal("50.5"),
            )
        )
        database.session.add_all(
            [
                StockLedgerEntry(
                    posting_date=date(2026, 5, 1),
                    company="cacao",
                    item_code="IT-1878",
                    warehouse="WH-1878",
                    qty_change=Decimal("1"),
                    stock_value_difference=Decimal("1"),
                    valuation_rate=Decimal("1"),
                    qty_after_transaction=Decimal("1"),
                    stock_value=Decimal("1"),
                    voucher_type="stock_entry",
                    voucher_id="SE-A",
                    batch_id="LOT-A",
                    is_cancelled=False,
                ),
                StockLedgerEntry(
                    posting_date=date(2026, 5, 1),
                    company="cacao",
                    item_code="IT-1878",
                    warehouse="WH-1878",
                    qty_change=Decimal("1"),
                    stock_value_difference=Decimal("100"),
                    valuation_rate=Decimal("100"),
                    qty_after_transaction=Decimal("2"),
                    stock_value=Decimal("101"),
                    voucher_type="stock_entry",
                    voucher_id="SE-B",
                    batch_id="LOT-B",
                    is_cancelled=False,
                ),
            ]
        )
        database.session.commit()

        doc = SimpleNamespace(
            company="cacao",
            base_currency="NIO",
            transaction_currency="NIO",
            exchange_rate=Decimal("1"),
            from_warehouse="WH-1878",
        )
        line = SimpleNamespace(
            item_code="IT-1878",
            source_warehouse="WH-1878",
            amount=Decimal("10"),
            valuation_rate=Decimal("0"),
            basic_rate=Decimal("0"),
            batch_id="LOT-A",
        )

        with pytest.raises(PostingError, match="lote.*debajo de cero"):
            _movement_outflow_issue(doc, line, Decimal("0"))


def test_salida_no_puede_dejar_el_valor_del_lote_negativo(app_1878):
    """#2373: una salida se rechaza si el ajuste previo dejó el lote sin valor."""
    with app_1878.app_context():
        database.session.add(
            StockBin(
                company="cacao",
                item_code="IT-1878",
                warehouse="WH-1878",
                actual_qty=Decimal("10"),
                stock_value=Decimal("10"),
                valuation_rate=Decimal("1"),
            )
        )
        database.session.add(
            StockValuationLayer(
                item_code="IT-1878",
                warehouse="WH-1878",
                company="cacao",
                qty=Decimal("10"),
                rate=Decimal("1"),
                stock_value_difference=Decimal("10"),
                remaining_qty=Decimal("10"),
                remaining_stock_value=Decimal("10"),
                voucher_type="stock_entry",
                voucher_id="SE-OPEN-1878",
                posting_date=date(2026, 5, 1),
            )
        )
        database.session.add(
            StockLedgerEntry(
                posting_date=date(2026, 5, 1),
                company="cacao",
                item_code="IT-1878",
                warehouse="WH-1878",
                qty_change=Decimal("10"),
                qty_after_transaction=Decimal("10"),
                valuation_rate=Decimal("1"),
                stock_value_difference=Decimal("10"),
                stock_value=Decimal("10"),
                voucher_type="stock_entry",
                voucher_id="SE-OPEN-1878",
                batch_id="LOT-A",
                is_cancelled=False,
            )
        )
        database.session.commit()

        doc = SimpleNamespace(
            company="cacao",
            base_currency="NIO",
            transaction_currency="NIO",
            exchange_rate=Decimal("1"),
            from_warehouse="WH-1878",
            purpose="material_issue",
            posting_date=date(2026, 5, 2),
        )
        ajuste = SimpleNamespace(
            item_code="IT-1878",
            source_warehouse="WH-1878",
            amount=Decimal("8"),
            valuation_rate=Decimal("0"),
            basic_rate=Decimal("0"),
            batch_id="LOT-A",
        )
        salida = SimpleNamespace(
            item_code="IT-1878",
            source_warehouse="WH-1878",
            amount=Decimal("5"),
            valuation_rate=Decimal("1"),
            basic_rate=Decimal("1"),
            batch_id="LOT-A",
        )

        movimientos = _movement_outflow_issue(doc, ajuste, Decimal("0"))
        database.session.add_all(movimientos)
        database.session.commit()
        valor_tras_ajuste = database.session.execute(
            database.select(database.func.coalesce(database.func.sum(StockLedgerEntry.stock_value_difference), 0)).where(
                StockLedgerEntry.company == "cacao",
                StockLedgerEntry.item_code == "IT-1878",
                StockLedgerEntry.warehouse == "WH-1878",
                StockLedgerEntry.batch_id == "LOT-A",
                StockLedgerEntry.is_cancelled.is_(False),
            )
        ).scalar_one()
        assert Decimal(str(valor_tras_ajuste)) == Decimal("2")

        with pytest.raises(PostingError, match="debajo de cero"):
            _movement_outflow_issue(doc, salida, Decimal("5"))
        database.session.rollback()

        valor = database.session.execute(
            database.select(database.func.coalesce(database.func.sum(StockLedgerEntry.stock_value_difference), 0)).where(
                StockLedgerEntry.company == "cacao",
                StockLedgerEntry.item_code == "IT-1878",
                StockLedgerEntry.warehouse == "WH-1878",
                StockLedgerEntry.batch_id == "LOT-A",
                StockLedgerEntry.is_cancelled.is_(False),
            )
        ).scalar_one()
        assert Decimal(str(valor)) == Decimal("2")


@pytest.mark.database
def test_ajuste_y_salida_concurrentes_comparten_lock_y_revalidan_el_lote():
    """#2373: el ajuste ganador debe proteger su valor de una salida concurrente."""
    url, database_name = _crear_base_postgresql_aislada()
    settings = {
        **configuracion,
        "SQLALCHEMY_DATABASE_URI": url.render_as_string(hide_password=False),
        "SQLALCHEMY_TRACK_MODIFICATIONS": False,
        "TESTING": True,
        "WTF_CSRF_ENABLED": False,
        "MODO_ESCRITORIO": False,
        "SQLALCHEMY_ENGINE_OPTIONS": {"pool_size": 4, "max_overflow": 0},
    }
    ajuste_app = create_app(settings)
    salida_app = create_app(settings)
    suffix = uuid4().hex[:8].upper()
    company = f"B{suffix}"
    currency = f"C{suffix}"
    item_code = f"I{suffix}"
    warehouse_code = f"W{suffix}"
    batch_id = f"LOT-{suffix}"
    ajuste_id = f"ADJ-{suffix}"
    salida_id = f"OUT-{suffix}"
    lock_observed = Event()
    release_adjustment = Event()
    outgoing_attempting = Event()
    outgoing_pid: list[int] = []
    original_lock = posting_service._lock_stock_batch_value

    try:
        with ajuste_app.app_context():
            database.create_all()
            database.session.add_all(
                [
                    Currency(code=currency, name="Moneda de prueba", decimals=2, active=True, default=False),
                    Entity(
                        code=company,
                        name=f"Empresa {suffix}",
                        company_name=f"Empresa {suffix} SA",
                        tax_id=f"T{suffix}",
                        currency=currency,
                        enabled=True,
                        status="default",
                    ),
                ]
            )
            database.session.flush()
            database.session.add(UOM(code=f"U{suffix}", name="Unidad", is_active=True))
            database.session.flush()
            database.session.add_all(
                [
                    Warehouse(code=warehouse_code, name="Bodega de prueba", company=company),
                    Item(
                        code=item_code,
                        name="ArtÃ­culo por lote",
                        item_type="goods",
                        is_stock_item=True,
                        has_batch=True,
                        default_uom=f"U{suffix}",
                        allow_negative_stock=False,
                    ),
                ]
            )
            database.session.flush()
            database.session.add(Batch(id=batch_id, item_code=item_code, batch_no=batch_id))
            database.session.add(
                StockBin(
                    company=company,
                    item_code=item_code,
                    warehouse=warehouse_code,
                    actual_qty=Decimal("10"),
                    stock_value=Decimal("10"),
                    valuation_rate=Decimal("1"),
                )
            )
            database.session.add(
                StockLedgerEntry(
                    posting_date=date(2026, 5, 1),
                    company=company,
                    item_code=item_code,
                    warehouse=warehouse_code,
                    qty_change=Decimal("10"),
                    qty_after_transaction=Decimal("10"),
                    valuation_rate=Decimal("1"),
                    stock_value_difference=Decimal("10"),
                    stock_value=Decimal("10"),
                    voucher_type="stock_entry",
                    voucher_id=f"OPEN-{suffix}",
                    batch_id=batch_id,
                    is_cancelled=False,
                )
            )
            database.session.add(
                StockValuationLayer(
                    item_code=item_code,
                    warehouse=warehouse_code,
                    company=company,
                    qty=Decimal("10"),
                    rate=Decimal("1"),
                    stock_value_difference=Decimal("10"),
                    remaining_qty=Decimal("10"),
                    remaining_stock_value=Decimal("10"),
                    voucher_type="stock_entry",
                    voucher_id=f"OPEN-{suffix}",
                    posting_date=date(2026, 5, 1),
                    batch_id=batch_id,
                )
            )
            database.session.commit()
            database.session.remove()

        document = SimpleNamespace(
            id=ajuste_id,
            company=company,
            base_currency=currency,
            transaction_currency=currency,
            exchange_rate=Decimal("1"),
            from_warehouse=warehouse_code,
            purpose="material_issue",
            posting_date=date(2026, 5, 2),
        )
        adjustment_line = SimpleNamespace(
            item_code=item_code,
            source_warehouse=warehouse_code,
            amount=Decimal("8"),
            valuation_rate=Decimal("0"),
            basic_rate=Decimal("0"),
            batch_id=batch_id,
        )
        outgoing_line = SimpleNamespace(
            item_code=item_code,
            source_warehouse=warehouse_code,
            amount=Decimal("0"),
            valuation_rate=Decimal("1"),
            basic_rate=Decimal("1"),
            batch_id=batch_id,
            qty=Decimal("5"),
            qty_in_base_uom=Decimal("5"),
            uom=f"U{suffix}",
        )
        salida_document = SimpleNamespace(**vars(document))
        salida_document.id = salida_id

        def hold_adjustment_lock(doc, line, warehouse):
            result = original_lock(doc, line, warehouse)
            if doc.id == ajuste_id:
                lock_observed.set()
                assert outgoing_attempting.wait(timeout=15)
                release_adjustment.wait(timeout=20)
            return result

        posting_service._lock_stock_batch_value = hold_adjustment_lock

        def adjust_batch() -> str:
            with ajuste_app.app_context():
                try:
                    movements = _movement_outflow_issue(document, adjustment_line, Decimal("0"))
                    database.session.add_all(movements)
                    database.session.flush()
                    database.session.commit()
                    return "adjusted"
                except Exception:
                    database.session.rollback()
                    raise
                finally:
                    database.session.remove()

        def reduce_batch() -> str:
            with salida_app.app_context():
                try:
                    outgoing_pid.append(int(database.session.execute(text("SELECT pg_backend_pid()")).scalar_one()))
                    outgoing_attempting.set()
                    movements = _movement_outflow_issue(salida_document, outgoing_line, Decimal("5"))
                    database.session.add_all(movements)
                    database.session.commit()
                    return "outflow-posted"
                except PostingError:
                    database.session.rollback()
                    return "outflow-rejected"
                finally:
                    database.session.remove()

        with ThreadPoolExecutor(max_workers=2) as pool:
            adjustment = pool.submit(adjust_batch)
            try:
                assert lock_observed.wait(timeout=15)
                outgoing = pool.submit(reduce_batch)
                assert outgoing_attempting.wait(timeout=10)
                assert outgoing_pid
                wait_event = _confirmar_espera_por_lock(salida_app, outgoing_pid[0], timeout=15)
                assert wait_event
                release_adjustment.set()
                assert adjustment.result(timeout=20) == "adjusted"
                assert outgoing.result(timeout=20) == "outflow-rejected"
            finally:
                release_adjustment.set()

        with ajuste_app.app_context():
            database.session.expire_all()
            database.session.refresh(
                database.session.execute(
                    database.select(StockBin).filter_by(company=company, item_code=item_code, warehouse=warehouse_code)
                ).scalar_one()
            )
            stock_value = database.session.execute(
                database.select(database.func.coalesce(database.func.sum(StockLedgerEntry.stock_value_difference), 0)).where(
                    StockLedgerEntry.company == company,
                    StockLedgerEntry.item_code == item_code,
                    StockLedgerEntry.warehouse == warehouse_code,
                    StockLedgerEntry.batch_id == batch_id,
                    StockLedgerEntry.is_cancelled.is_(False),
                )
            ).scalar_one()
            assert Decimal(str(stock_value)) == Decimal("2")
            assert (
                database.session.execute(database.select(StockLedgerEntry).filter_by(voucher_id=salida_id)).scalars().all()
                == []
            )
            assert (
                database.session.execute(database.select(StockValuationLayer).filter_by(voucher_id=salida_id)).scalars().all()
                == []
            )
            bin_row = database.session.execute(
                database.select(StockBin).filter_by(company=company, item_code=item_code, warehouse=warehouse_code)
            ).scalar_one()
            assert bin_row.actual_qty == Decimal("10")
            assert bin_row.stock_value == Decimal("2")
    finally:
        release_adjustment.set()
        with ajuste_app.app_context():
            database.session.remove()
            database.engine.dispose()
        with salida_app.app_context():
            database.session.remove()
            database.engine.dispose()
        _eliminar_base_postgresql_aislada(url, database_name)


def test_ajustes_concurrentes_del_mismo_lote_se_serializan(tmp_path, monkeypatch):
    """#1878: dos ajustes de 8 contra un lote de 10 no pueden confirmar ambos."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier, BrokenBarrierError
    from uuid import uuid4

    from cacao_accounting.contabilidad import posting_service

    uri = f"sqlite:///{tmp_path / 'batch-value-1878.sqlite'}"
    settings = {
        **configuracion,
        "SQLALCHEMY_DATABASE_URI": uri,
        "SQLALCHEMY_TRACK_MODIFICATIONS": False,
        "TESTING": True,
        "WTF_CSRF_ENABLED": False,
    }
    writer = create_app(settings)
    reader = create_app(settings)
    with writer.app_context():
        database.create_all()
        database.session.add(Currency(code="NIO", name="Cordoba", decimals=2, active=True, default=True))
        database.session.add(
            Entity(
                code="cacao",
                name="Cacao",
                company_name="Cacao SA",
                tax_id="J1",
                currency="NIO",
                enabled=True,
                status="default",
            )
        )
        database.session.flush()
        database.session.add(UOM(code="UND", name="Unidad", is_active=True))
        database.session.add(Warehouse(code="WH-1878", name="Bodega 1878", company="cacao"))
        database.session.flush()
        database.session.add(
            Item(
                code="IT-1878",
                name="Item 1878",
                item_type="goods",
                is_stock_item=True,
                default_uom="UND",
                allow_negative_stock=False,
            )
        )
        database.session.flush()
        database.session.add_all(
            [
                Batch(id="LOT-A", item_code="IT-1878", batch_no="LOT-A"),
                Batch(id="LOT-B", item_code="IT-1878", batch_no="LOT-B"),
            ]
        )
        database.session.commit()
        database.session.add(
            StockBin(
                company="cacao",
                item_code="IT-1878",
                warehouse="WH-1878",
                actual_qty=Decimal("2"),
                stock_value=Decimal("101"),
                valuation_rate=Decimal("50.5"),
            )
        )
        database.session.add_all(
            [
                StockLedgerEntry(
                    posting_date=date(2026, 5, 1),
                    company="cacao",
                    item_code="IT-1878",
                    warehouse="WH-1878",
                    qty_change=Decimal("1"),
                    stock_value_difference=Decimal("10"),
                    valuation_rate=Decimal("10"),
                    qty_after_transaction=Decimal("10"),
                    stock_value=Decimal("10"),
                    voucher_type="stock_entry",
                    voucher_id="SE-A",
                    batch_id="LOT-A",
                    is_cancelled=False,
                ),
                StockLedgerEntry(
                    posting_date=date(2026, 5, 1),
                    company="cacao",
                    item_code="IT-1878",
                    warehouse="WH-1878",
                    qty_change=Decimal("1"),
                    stock_value_difference=Decimal("100"),
                    valuation_rate=Decimal("100"),
                    qty_after_transaction=Decimal("2"),
                    stock_value=Decimal("110"),
                    voucher_type="stock_entry",
                    voucher_id="SE-B",
                    batch_id="LOT-B",
                    is_cancelled=False,
                ),
            ]
        )
        database.session.commit()

    def _fake_movement(document, line, warehouse, qty_change, valuation_rate, value_change, **kwargs):
        del document, warehouse, qty_change, valuation_rate, kwargs
        try:
            movement_barrier.wait(timeout=0.2)
        except BrokenBarrierError:
            pass
        database.session.add(
            StockLedgerEntry(
                posting_date=date(2026, 5, 2),
                company="cacao",
                item_code=line.item_code,
                warehouse="WH-1878",
                qty_change=Decimal("0"),
                stock_value_difference=value_change,
                valuation_rate=Decimal("0"),
                qty_after_transaction=Decimal("2"),
                stock_value=Decimal("101") + value_change,
                voucher_type="stock_entry",
                voucher_id=f"ADJ-{uuid4().hex[:8]}",
                batch_id=line.batch_id,
                is_cancelled=False,
            )
        )
        database.session.flush()
        return []

    monkeypatch.setattr(posting_service, "_create_stock_movement", _fake_movement)
    movement_barrier = Barrier(2, timeout=10)
    doc = SimpleNamespace(
        company="cacao",
        base_currency="NIO",
        transaction_currency="NIO",
        exchange_rate=Decimal("1"),
        from_warehouse="WH-1878",
    )
    line = SimpleNamespace(
        item_code="IT-1878",
        source_warehouse="WH-1878",
        amount=Decimal("8"),
        valuation_rate=Decimal("0"),
        basic_rate=Decimal("0"),
        batch_id="LOT-A",
    )
    barrier = Barrier(2, timeout=30)

    def _adjust(app) -> str:
        with app.app_context():
            try:
                barrier.wait(timeout=10)
                _movement_outflow_issue(doc, line, Decimal("0"))
                database.session.commit()
                return "ajustado"
            except PostingError:
                database.session.rollback()
                return "rechazado"
            finally:
                database.session.remove()

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = [workers.submit(_adjust, writer), workers.submit(_adjust, reader)]
        outcomes = sorted(future.result(timeout=30) for future in results)

    assert outcomes == ["ajustado", "rechazado"]
    with writer.app_context():
        database.session.expire_all()
        batch_value = database.session.execute(
            database.select(database.func.coalesce(database.func.sum(StockLedgerEntry.stock_value_difference), 0)).where(
                StockLedgerEntry.company == "cacao",
                StockLedgerEntry.item_code == "IT-1878",
                StockLedgerEntry.warehouse == "WH-1878",
                StockLedgerEntry.batch_id == "LOT-A",
                StockLedgerEntry.is_cancelled.is_(False),
            )
        ).scalar_one()
        assert Decimal(str(batch_value)) == Decimal("2")
        database.session.remove()
        database.engine.dispose()
    with reader.app_context():
        database.session.remove()
        database.engine.dispose()
