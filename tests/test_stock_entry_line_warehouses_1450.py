# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1450: la importación y el guardado conservan bodegas por línea."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select

from cacao_accounting.database import (
    Accounts,
    CompanyDefaultAccount,
    DocumentTransition,
    GLEntry,
    NamingSeries,
    StockBin,
    StockEntry,
    StockEntryItem,
    StockLedgerEntry,
    User,
    Warehouse,
    WarehouseCompanyAccount,
    database,
)
from cacao_accounting.document_identifiers import ensure_default_naming_series_for_company


def _cliente(app):
    """Cliente autenticado sobre la base aislada del escenario."""
    client = app.test_client()
    with app.app_context():
        admin_id = str(database.session.execute(select(User.id).filter_by(user="admin")).scalar_one())
    with client.session_transaction() as session:
        session["_user_id"] = admin_id
        session["_fresh"] = True
    return client


def _series_id() -> str:
    """Devuelve la serie de stock entry del escenario aislado."""
    ensure_default_naming_series_for_company("cacao", ["stock_entry"])
    database.session.commit()
    return str(
        database.session.execute(select(NamingSeries.id).filter_by(entity_type="stock_entry", company="cacao")).scalar_one()
    )


def _payload(series_id: str, marker: str, targets: tuple[str, str]) -> dict[str, str]:
    """Transferencia con bodegas de línea distintas a las del encabezado."""
    data = {
        "purpose": "material_transfer",
        "company": "cacao",
        "naming_series": series_id,
        "posting_date": "2026-05-15",
        "transaction_currency": "NIO",
        "from_warehouse": "BOD01",
        "to_warehouse": "BOD01",
        "remarks": marker,
    }
    for index, target in enumerate(targets):
        data.update(
            {
                f"item_code_{index}": "ART01",
                f"qty_{index}": "1",
                f"rate_{index}": "10",
                f"uom_{index}": "UND",
                f"source_warehouse_{index}": "BOD01",
                f"target_warehouse_{index}": target,
            }
        )
    return data


def test_grid_publica_bodegas_de_linea_1450():
    """El grid emite los campos source/target que consume el guardado."""
    template = Path(__file__).parents[1] / "cacao_accounting/templates/transaction_form_macros.html"
    content = template.read_text(encoding="utf-8")
    assert ":name=\"'source_warehouse_' + index\"" in content
    assert ":name=\"'target_warehouse_' + index\"" in content
    assert 'x-model="line.source_warehouse"' in content
    assert 'x-model="line.target_warehouse"' in content


def test_transferencia_guarda_bodegas_distintas_por_linea(entorno_contable_aislado):
    """Las bodegas importadas prevalecen sobre el encabezado y persisten."""
    app = entorno_contable_aislado.app
    marker = f"SE-WH-{uuid4().hex[:8]}"
    with app.app_context():
        for code in ("BOD1450B", "BOD1450C"):
            if database.session.execute(select(Warehouse).filter_by(code=code)).scalar_one_or_none() is None:
                database.session.add(Warehouse(code=code, name=code, company="cacao", is_active=True))
        database.session.commit()
        series_id = _series_id()

    client = _cliente(app)
    form = client.get("/inventory/stock-entry/material-transfer/new")
    assert form.status_code == 200
    assert '"showLineWarehouses": true' in form.get_data(as_text=True)

    response = client.post(
        "/inventory/stock-entry/material-transfer/new",
        data=_payload(series_id, marker, ("BOD1450B", "BOD1450C")),
    )

    assert response.status_code == 302
    with app.app_context():
        entry = database.session.execute(select(StockEntry).filter_by(remarks=marker)).scalar_one()
        lines = list(database.session.execute(select(StockEntryItem).filter_by(stock_entry_id=entry.id)).scalars().all())
        assert len(lines) == 2
        assert {line.source_warehouse for line in lines} == {"BOD01"}
        assert {line.target_warehouse for line in lines} == {"BOD1450B", "BOD1450C"}


def test_transferencia_rechaza_bodega_inactiva_por_linea(entorno_contable_aislado):
    """Una bodega inválida no deja una entrada parcialmente guardada."""
    app = entorno_contable_aislado.app
    marker = f"SE-WH-BAD-{uuid4().hex[:8]}"
    with app.app_context():
        database.session.add(Warehouse(code="BOD1450X", name="Bodega inactiva", company="cacao", is_active=False))
        database.session.commit()
        series_id = _series_id()

    response = _cliente(app).post(
        "/inventory/stock-entry/material-transfer/new",
        data=_payload(series_id, marker, ("BOD1450X", "BOD01")),
    )

    assert response.status_code == 200
    assert "La bodega BOD1450X está inactiva." in response.get_data(as_text=True)
    with app.app_context():
        assert database.session.execute(select(StockEntry).filter_by(remarks=marker)).scalar_one_or_none() is None


def _configurar_cuentas_transferencia(app, destination: str) -> None:
    """Configura cuentas de inventario y bodegas para los recorridos HTTP."""
    with app.app_context():
        inventory = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1109")).scalar_one()
        adjustment = database.session.execute(select(Accounts).filter_by(entity="cacao", code="5201")).scalar_one()
        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        defaults.inventory_adjustment_account_id = adjustment.id
        for warehouse_code in ("BOD01", destination):
            warehouse = database.session.execute(select(Warehouse).filter_by(code=warehouse_code)).scalar_one_or_none()
            if warehouse is None:
                warehouse = Warehouse(code=warehouse_code, name=warehouse_code, company="cacao", is_active=True)
                database.session.add(warehouse)
                database.session.flush()
            mapping = database.session.execute(
                select(WarehouseCompanyAccount).filter_by(company="cacao", warehouse_code=warehouse_code)
            ).scalar_one_or_none()
            if mapping is None:
                database.session.add(
                    WarehouseCompanyAccount(
                        company="cacao",
                        warehouse_code=warehouse_code,
                        inventory_account_id=inventory.id,
                        is_active=True,
                    )
                )
            else:
                mapping.inventory_account_id = inventory.id
                mapping.is_active = True
        database.session.commit()


def _crear_recepcion_inicial(client, app, series_id: str) -> str:
    """Postea por HTTP la existencia inicial usada por la transferencia."""
    marker = f"SE-1450-OPEN-{uuid4().hex[:8]}"
    response = client.post(
        "/inventory/stock-entry/material-receipt/new",
        data={
            "purpose": "material_receipt",
            "company": "cacao",
            "naming_series": series_id,
            "posting_date": "2026-05-15",
            "transaction_currency": "NIO",
            "to_warehouse": "BOD01",
            "remarks": marker,
            "item_code_0": "ART01",
            "qty_0": "5",
            "rate_0": "10",
            "uom_0": "UND",
            "target_warehouse_0": "BOD01",
        },
    )
    assert response.status_code == 302
    with app.app_context():
        receipt = database.session.execute(select(StockEntry).filter_by(remarks=marker)).scalar_one()
        receipt_id = str(receipt.id)
    assert client.post(f"/inventory/stock-entry/{receipt_id}/submit").status_code == 302
    return receipt_id


def _crear_transferencia(client, app, series_id: str, destination: str) -> str:
    """Crea y postea por HTTP una transferencia de dos unidades."""
    marker = f"SE-1450-MOVE-{uuid4().hex[:8]}"
    response = client.post(
        "/inventory/stock-entry/material-transfer/new",
        data={
            "purpose": "material_transfer",
            "company": "cacao",
            "naming_series": series_id,
            "posting_date": "2026-05-15",
            "transaction_currency": "NIO",
            "from_warehouse": "BOD01",
            "to_warehouse": destination,
            "remarks": marker,
            "item_code_0": "ART01",
            "qty_0": "2",
            "rate_0": "10",
            "uom_0": "UND",
            "source_warehouse_0": "BOD01",
            "target_warehouse_0": destination,
        },
    )
    assert response.status_code == 302
    with app.app_context():
        transfer = database.session.execute(select(StockEntry).filter_by(remarks=marker)).scalar_one()
        transfer_id = str(transfer.id)
    assert client.post(f"/inventory/stock-entry/{transfer_id}/submit").status_code == 302
    return transfer_id


def _crear_salida_inventario(client, app, series_id: str) -> str:
    """Postea por HTTP una salida que consume parte de la recepción."""
    marker = f"SE-1450-ISSUE-{uuid4().hex[:8]}"
    response = client.post(
        "/inventory/stock-entry/material-issue/new",
        data={
            "purpose": "material_issue",
            "company": "cacao",
            "naming_series": series_id,
            "posting_date": "2026-05-15",
            "transaction_currency": "NIO",
            "from_warehouse": "BOD01",
            "remarks": marker,
            "item_code_0": "ART01",
            "qty_0": "2",
            "rate_0": "10",
            "uom_0": "UND",
            "source_warehouse_0": "BOD01",
        },
    )
    assert response.status_code == 302
    with app.app_context():
        issue = database.session.execute(select(StockEntry).filter_by(remarks=marker)).scalar_one()
        issue_id = str(issue.id)
    assert client.post(f"/inventory/stock-entry/{issue_id}/submit").status_code == 302
    return issue_id


def _assert_bins(app, destination: str, expected: tuple[str, str, str, str]) -> None:
    """Comprueba cantidades y valores derivados en las dos bodegas."""
    source_qty, source_value, target_qty, target_value = expected
    with app.app_context():
        source = database.session.execute(
            select(StockBin).filter_by(company="cacao", item_code="ART01", warehouse="BOD01")
        ).scalar_one()
        target = database.session.execute(
            select(StockBin).filter_by(company="cacao", item_code="ART01", warehouse=destination)
        ).scalar_one()
        assert (source.actual_qty, source.stock_value) == (Decimal(source_qty), Decimal(source_value))
        assert (target.actual_qty, target.stock_value) == (Decimal(target_qty), Decimal(target_value))


def _stock_posting_evidence(receipt_id: str, issue_id: str) -> tuple[list[tuple], list[tuple]]:
    """Snapshot immutable SLE and GL evidence for the receipt and its issue."""
    movements = database.session.scalars(
        select(StockLedgerEntry).where(StockLedgerEntry.voucher_id.in_([receipt_id, issue_id]))
    ).all()
    entries = database.session.scalars(select(GLEntry).where(GLEntry.voucher_id.in_([receipt_id, issue_id]))).all()
    stock_snapshot = [(row.id, row.qty_change, row.stock_value_difference, row.is_cancelled) for row in movements]
    gl_snapshot = [(row.id, row.debit, row.credit, row.is_cancelled) for row in entries]
    return stock_snapshot, gl_snapshot


def _cancelar_y_verificar_transferencia(client, app, transfer_id: str, destination: str) -> None:
    """Cancela la transferencia por HTTP y valida evidencia append-only."""
    response = client.post(
        f"/inventory/stock-entry/{transfer_id}/cancel",
        data={"reason": "Reversa de transferencia de prueba", "cancellation_date": "2026-05-15"},
    )
    assert response.status_code == 302
    _assert_bins(app, destination, ("5", "50", "0", "0"))
    with app.app_context():
        movements = database.session.scalars(
            select(StockLedgerEntry).filter_by(voucher_type="stock_entry", voucher_id=transfer_id)
        ).all()
        originals = [movement for movement in movements if not movement.is_reversal]
        reversals = [movement for movement in movements if movement.is_reversal]
        assert len(originals) == len(reversals) == 2
        assert all(movement.is_cancelled for movement in originals)


@pytest.mark.parametrize(
    ("environment_fixture", "desktop_mode"),
    [
        ("entorno_contable_sqlite_persistente", True),
        ("entorno_contable_sqlite_persistente", False),
        ("entorno_contable_postgresql", False),
    ],
    ids=["desktop-sqlite", "cloud-sqlite", "cloud-postgresql"],
)
def test_transferencia_http_se_postea_y_cancela_con_evidencia_append_only(request, environment_fixture, desktop_mode):
    """A real receipt and line-level transfer remain reconciled after cancellation."""
    app = request.getfixturevalue(environment_fixture).app
    app.config["MODO_ESCRITORIO"] = desktop_mode
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    destination = f"BOD1450-{uuid4().hex[:6].upper()}"
    _configurar_cuentas_transferencia(app, destination)
    with app.app_context():
        series_id = _series_id()
    client = _cliente(app)
    _crear_recepcion_inicial(client, app, series_id)
    transfer_id = _crear_transferencia(client, app, series_id, destination)
    with app.app_context():
        assert (
            database.session.execute(select(StockEntry).filter_by(id=transfer_id, docstatus=1)).scalar_one_or_none()
            is not None
        )
    _assert_bins(app, destination, ("3", "30", "2", "20"))
    with app.app_context():
        movements = database.session.scalars(
            select(StockLedgerEntry).filter_by(voucher_type="stock_entry", voucher_id=transfer_id)
        ).all()
        assert len(movements) == 2
        assert {movement.qty_change for movement in movements} == {Decimal("-2"), Decimal("2")}
    _cancelar_y_verificar_transferencia(client, app, transfer_id, destination)


@pytest.mark.parametrize(
    ("environment_fixture", "desktop_mode"),
    [
        ("entorno_contable_sqlite_persistente", True),
        ("entorno_contable_sqlite_persistente", False),
        ("entorno_contable_postgresql", False),
    ],
    ids=["desktop-sqlite", "cloud-sqlite", "cloud-postgresql"],
)
def test_cancelar_por_http_recepcion_consumida_rechaza_sin_evidencia_parcial(request, environment_fixture, desktop_mode):
    """A consumed receipt cannot be reversed into negative stock or partially cancelled."""
    app = request.getfixturevalue(environment_fixture).app
    app.config["MODO_ESCRITORIO"] = desktop_mode
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    _configurar_cuentas_transferencia(app, "BOD01")
    with app.app_context():
        series_id = _series_id()
    client = _cliente(app)
    receipt_id = _crear_recepcion_inicial(client, app, series_id)
    issue_id = _crear_salida_inventario(client, app, series_id)
    _assert_bins(app, "BOD01", ("3", "30", "3", "30"))

    with app.app_context():
        evidence_before = _stock_posting_evidence(receipt_id, issue_id)

    response = client.post(
        f"/inventory/stock-entry/{receipt_id}/cancel",
        data={"reason": "La recepción ya fue consumida", "cancellation_date": "2026-05-15"},
        follow_redirects=True,
    )
    assert response.status_code == 200
    _assert_bins(app, "BOD01", ("3", "30", "3", "30"))
    with app.app_context():
        receipt = database.session.get(StockEntry, receipt_id)
        issue = database.session.get(StockEntry, issue_id)
        assert receipt is not None and receipt.docstatus == 1
        assert issue is not None and issue.docstatus == 1
        after_sle = database.session.scalars(
            select(StockLedgerEntry).where(StockLedgerEntry.voucher_id.in_([receipt_id, issue_id]))
        ).all()
        after_gl = database.session.scalars(select(GLEntry).where(GLEntry.voucher_id.in_([receipt_id, issue_id]))).all()
        evidence_after = (
            [(row.id, row.qty_change, row.stock_value_difference, row.is_cancelled) for row in after_sle],
            [(row.id, row.debit, row.credit, row.is_cancelled) for row in after_gl],
        )
        assert evidence_after == evidence_before
        assert (
            database.session.execute(
                select(DocumentTransition).where(
                    DocumentTransition.source_type == "stock_entry",
                    DocumentTransition.source_id == receipt_id,
                    DocumentTransition.transition_type == "cancellation",
                )
            ).scalar_one_or_none()
            is None
        )
