# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""La exportación completa y la agrupación del movimiento contable son correctas."""

from __future__ import annotations

from importlib import import_module
from datetime import date
from decimal import Decimal
from uuid import uuid4

from cacao_accounting.database import (
    Accounts,
    Book,
    ComprobanteContable,
    Currency,
    Entity,
    GLEntry,
    Party,
    database,
)
from cacao_accounting.reportes.services import FinancialReportFilters, get_account_movement_detail

FECHA = date(2026, 5, 15)
COMPANIA = "cacao"


def _scenario(app) -> str:
    with app.app_context():
        if database.session.execute(database.select(Currency).filter_by(code="NIO")).scalar_one_or_none() is None:
            database.session.add(Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True))
        if database.session.execute(database.select(Entity).filter_by(code=COMPANIA)).scalar_one_or_none() is None:
            database.session.add(
                Entity(
                    code=COMPANIA,
                    name="Cacao",
                    company_name="Cacao SA",
                    tax_id="J0001",
                    currency="NIO",
                    enabled=True,
                    status="default",
                )
            )
        book = database.session.execute(database.select(Book).filter_by(entity=COMPANIA)).scalars().first()
        if book is None:
            book = Book(
                entity=COMPANIA,
                code="DEFAULT_BOOK",
                name="Default",
                status="activo",
                is_primary=True,
                currency="NIO",
            )
            database.session.add(book)
            database.session.flush()
        cuenta = database.session.execute(
            database.select(Accounts).filter_by(entity=COMPANIA, code="1101")
        ).scalar_one_or_none()
        if cuenta is None:
            cuenta = Accounts(
                entity=COMPANIA,
                code="1101",
                name="Caja",
                classification="asset",
                account_type="cash",
                group=False,
                active=True,
                enabled=True,
            )
            database.session.add(cuenta)
            database.session.flush()

        marker = f"MOV-{uuid4().hex[:8]}"
        for index in range(102):
            voucher = ComprobanteContable(
                entity=COMPANIA,
                date=FECHA,
                document_no=f"{marker}-{index}",
                status="submitted",
            )
            database.session.add(voucher)
            database.session.flush()
            database.session.add(
                GLEntry(
                    company=COMPANIA,
                    ledger_id=book.id,
                    account_id=cuenta.id,
                    account_code=cuenta.code,
                    voucher_type="journal_entry",
                    voucher_id=voucher.id,
                    document_no=f"{marker}-{index}",
                    posting_date=FECHA,
                    debit=Decimal("1"),
                    credit=Decimal("0"),
                    is_cancelled=False,
                )
            )
        database.session.commit()
    return marker


def test_export_all_devuelve_todas_las_filas(app, entorno_contable):
    """`export_all=True` supera el límite de página de 100."""
    _scenario(app)
    with app.app_context():
        filters = FinancialReportFilters(company=COMPANIA, page=1, page_size=100, export_all=False)
        paginated = get_account_movement_detail(filters)
        full = get_account_movement_detail(FinancialReportFilters(company=COMPANIA, page=1, page_size=100, export_all=True))

        assert paginated.total_rows >= 102
        assert len(paginated.rows) == 100
        assert "__party_group_label" not in paginated.columns
        assert len(full.rows) == full.total_rows
        assert len(full.rows) >= 102


def test_agrupacion_por_tercero_conserva_identidades_distintas(app, entorno_contable, authenticated_client):
    """Parties sharing a display name remain separate accounting groups."""
    _scenario(app)
    with app.app_context():
        ledger = database.session.execute(database.select(Book).filter_by(entity=COMPANIA)).scalars().first()
        account = database.session.execute(database.select(Accounts).filter_by(entity=COMPANIA, code="1101")).scalar_one()
        parties = [Party(code=f"DUP-{index}", name="Mismo tercero", is_customer=True) for index in range(2)]
        database.session.add_all(parties)
        database.session.flush()
        for index, party in enumerate(parties):
            voucher = ComprobanteContable(
                entity=COMPANIA,
                date=FECHA,
                document_no=f"PARTY-{index}-{uuid4().hex[:6]}",
                status="submitted",
            )
            database.session.add(voucher)
            database.session.flush()
            database.session.add(
                GLEntry(
                    company=COMPANIA,
                    ledger_id=ledger.id,
                    account_id=account.id,
                    account_code=account.code,
                    voucher_type="journal_entry",
                    voucher_id=voucher.id,
                    posting_date=FECHA,
                    debit=Decimal("1"),
                    credit=Decimal("0"),
                    party_type="customer",
                    party_id=party.id,
                    is_cancelled=False,
                )
            )
        database.session.commit()

    response = authenticated_client().get(
        "/reports/account-movement",
        query_string={
            "apply_filters": "1",
            "company": COMPANIA,
            "party_type": "customer",
            "group_by": "party_id",
            "page_size": "500",
        },
    )
    assert response.status_code == 200
    rendered_report = response.get_data(as_text=True)
    assert "DUP-0" in rendered_report
    assert "DUP-1" in rendered_report


def test_export_pdf_incluye_todas_las_filas_filtradas(app, entorno_contable, authenticated_client, monkeypatch):
    """La ruta pasa al exportador PDF el conjunto completo de movimientos filtrados."""
    marker = _scenario(app)
    export_args = {}

    def capture_pdf(_code, _title, _columns, rows, **_metadata):
        export_args["rows"] = rows
        return b"%PDF-test"

    report_helpers = import_module("cacao_accounting.reportes.helpers")
    monkeypatch.setattr(report_helpers, "_pdf_support_available", lambda: True)
    monkeypatch.setattr(report_helpers, "_write_report_pdf", capture_pdf)
    response = authenticated_client().get(
        "/reports/account-movement",
        query_string={
            "apply_filters": "1",
            "company": COMPANIA,
            "voucher_number": marker,
            "page_size": "1",
            "export": "pdf",
        },
    )

    assert response.status_code == 200
    assert response.mimetype == "application/pdf"
    rows = export_args["rows"]
    assert len(rows) == 102
    assert any(f"{marker}-0" in row for row in rows)
    assert any(f"{marker}-101" in row for row in rows)
