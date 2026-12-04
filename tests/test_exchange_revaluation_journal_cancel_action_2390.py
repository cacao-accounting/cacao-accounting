# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2390: los journals de revaluación no ofrecen la anulación genérica.

La ruta dedicada rechaza la anulación genérica de una corrida de revaluación,
pero la pantalla seguía mostrando «Anular comprobante». El detalle debe dirigir
al flujo dedicado y conservar la anulación para journals manuales.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import select

from cacao_accounting.database import ComprobanteContable, ExchangeRevaluation, GLEntry, User, database

REVALUATION_TYPE = "exchange_revaluation"


def _journal(entity: str, voucher_type: str, voucher_id: str | None = None) -> ComprobanteContable:
    """Crea un comprobante contabilizado para la prueba."""
    journal = ComprobanteContable(
        entity=entity,
        date=date(2026, 5, 31),
        status="submitted",
        voucher_type=voucher_type,
        voucher_id=voucher_id,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        document_no=f"J-{uuid4().hex[:8]}",
    )
    database.session.add(journal)
    database.session.flush()
    return journal


def _revaluation_with_journal() -> tuple[ExchangeRevaluation, ComprobanteContable]:
    """Crea una corrida real y su journal vinculado para probar el flujo dedicado."""
    run = ExchangeRevaluation(
        company="cacao",
        status="posted",
        docstatus=1,
        run_date=date(2026, 5, 31),
        month=5,
        year=2026,
        currency="NIO",
        generated_journal=True,
        total_gain=Decimal("0"),
        total_loss=Decimal("0"),
    )
    database.session.add(run)
    database.session.flush()
    journal = _journal("cacao", REVALUATION_TYPE, run.id)
    run.journal_entry_id = journal.id
    return run, journal


def _client(app) -> tuple:
    """Cliente autenticado y app listos para las peticiones HTTP."""
    client = app.test_client()
    with app.app_context():
        admin_id = str(database.session.execute(select(User.id).filter_by(user="admin")).scalar_one())
    with client.session_transaction() as session:
        session["_user_id"] = admin_id
        session["_fresh"] = True
    return client, admin_id


def test_revaluacion_no_ofrece_la_anulacion_generica(entorno_contable_aislado):
    """El detalle enlaza al flujo dedicado en lugar del POST genérico."""
    app = entorno_contable_aislado.app
    with app.app_context():
        _run, journal = _revaluation_with_journal()
        run_id = journal.voucher_id
        journal_id = journal.id
        database.session.commit()
    client, _admin_id = _client(app)

    response = client.get(f"/accounting/journal/{journal_id}")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert f"/accounting/journal/{journal_id}/cancel" not in html
    assert "Anular comprobante" not in html
    assert f"/accounting/exchange-revaluation/{run_id}" in html


def test_journal_manual_conserva_la_anulacion_generica(entorno_contable_aislado):
    """Un comprobante manual mantiene su acción de anulación."""
    app = entorno_contable_aislado.app
    with app.app_context():
        journal = _journal("cacao", "journal_entry")
        journal_id = journal.id
        database.session.commit()
    client, _admin_id = _client(app)

    response = client.get(f"/accounting/journal/{journal_id}")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert f"/accounting/journal/{journal_id}/cancel" in html
    assert "Anular comprobante" in html


def test_post_generico_sobre_revaluacion_no_muta_el_journal(entorno_contable_aislado):
    """El guard del servidor sigue rechazando la anulación genérica."""
    app = entorno_contable_aislado.app
    with app.app_context():
        run, journal = _revaluation_with_journal()
        run_id = run.id
        journal_id = journal.id
        database.session.commit()
    client, _admin_id = _client(app)

    response = client.post(
        f"/accounting/journal/{journal_id}/cancel",
        data={"reason": "Anulación genérica", "cancellation_date": "2026-05-31"},
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith(f"/accounting/journal/{journal_id}")
    with client.session_transaction() as session:
        flashes = [message for _category, message in session.get("_flashes", [])]
    assert any("se anula desde su flujo dedicado" in message for message in flashes)
    with app.app_context():
        journal = database.session.get(ComprobanteContable, journal_id)
        assert journal is not None and journal.status == "submitted"
        run = database.session.get(ExchangeRevaluation, run_id)
        assert run is not None and run.status == "posted"
        assert (
            database.session.execute(
                select(GLEntry.id).where(GLEntry.voucher_type == "journal_entry", GLEntry.voucher_id == journal_id)
            )
            .scalars()
            .all()
        ) == []
