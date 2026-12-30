# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Regresiones del comprobante manual: centros de costo y recuperación de datos."""

import json
import re

import pytest
from sqlalchemy import select

from cacao_accounting.contabilidad.journal_service import JournalValidationError, create_journal_draft, submit_journal
from cacao_accounting.database import (
    ComprobanteContable,
    ComprobanteContableDetalle,
    CostCenter,
    Entity,
    GLEntry,
    User,
    database,
)


def _payload(center="MAIN"):
    return {
        "company": "cacao",
        "posting_date": "2026-05-15",
        "books": [],
        "transaction_currency": "NIO",
        "reference": "PRUEBA-2848",
        "naming_series_label": "Serie elegida",
        "lines": [
            {"account": "5201", "cost_center": center, "debit": "100", "credit": ""},
            {"account": "1101", "debit": "", "credit": "100"},
        ],
    }


def _initial(html):
    match = re.search(r"journalEntryForm\((\{.*?\})\)'", html, re.S)
    assert match
    return json.loads(match.group(1))["initialJournal"]


def test_centro_de_gasto_llega_a_cada_libro_y_rechaza_centro_inexistente(entorno_contable_aislado_o_postgresql):
    """La dimensión debe pertenecer a la compañía y permanecer en GL por libro."""
    app = entorno_contable_aislado_o_postgresql.app
    with app.app_context():
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        database.session.add(
            Entity(code="OTHER", name="Otra", company_name="Otra", tax_id="J-OTHER", currency="NIO", enabled=True)
        )
        database.session.flush()
        database.session.add_all(
            [
                CostCenter(code="MAIN", entity="cacao", name="Principal", active=True, enabled=True, group=False),
                CostCenter(code="FOREIGN", entity="OTHER", name="Otro", active=True, enabled=True, group=False),
            ]
        )
        database.session.commit()
        with pytest.raises(JournalValidationError, match="centro de costo"):
            create_journal_draft(_payload("FOREIGN"), user_id=actor.id)
        assert database.session.scalar(select(ComprobanteContable.id).filter_by(reference="PRUEBA-2848")) is None
        with pytest.raises(JournalValidationError, match="requieren centro"):
            create_journal_draft(_payload(""), user_id=actor.id)
        journal = create_journal_draft(_payload(), user_id=actor.id)
        expense = database.session.scalar(
            select(ComprobanteContableDetalle).filter_by(transaction_id=journal.id, account="5201")
        )
        expense.cost_center = "FOREIGN"
        database.session.commit()
        with pytest.raises(JournalValidationError, match="centro de costo"):
            submit_journal(journal.id, user_id=actor.id)
        assert not database.session.scalars(select(GLEntry).filter_by(voucher_id=journal.id)).all()
        expense.cost_center = "MAIN"
        database.session.commit()
        submit_journal(journal.id, user_id=actor.id)
        entries = database.session.scalars(select(GLEntry).filter_by(voucher_id=journal.id)).all()
        expenses = [entry for entry in entries if entry.account_code == "5201"]
        assert len(expenses) == 2
        assert all(entry.cost_center_code == "MAIN" for entry in expenses)


def test_rechazo_al_editar_conserva_la_captura_sin_alterar_borrador(entorno_contable_aislado):
    """El rechazo no descarta el formulario ni modifica el borrador almacenado."""
    app = entorno_contable_aislado.app
    with app.app_context():
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        database.session.add(CostCenter(code="MAIN", entity="cacao", name="Principal", active=True, enabled=True, group=False))
        database.session.commit()
        journal = create_journal_draft(_payload(), user_id=actor.id)
        journal_id, actor_id = str(journal.id), str(actor.id)
        auth_version = actor.auth_version
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = actor_id
        session["_auth_version"] = auth_version
        session["_fresh"] = True
    changed = _payload("")
    changed["reference"] = "SIN-PERDER"
    response = client.post(f"/accounting/journal/edit/{journal_id}", data={"journal_payload": json.dumps(changed)})
    assert response.status_code == 200
    state = _initial(response.get_data(as_text=True))
    assert state["reference"] == "SIN-PERDER"
    assert state["company"] == "cacao"
    assert state["naming_series_label"] == "Serie elegida"
    assert state["lines"] == changed["lines"]
    with app.app_context():
        assert database.session.get(ComprobanteContable, journal_id).reference == "PRUEBA-2848"
        assert not database.session.scalars(select(GLEntry).filter_by(voucher_id=journal_id)).all()


def test_validacion_previa_no_escribe_y_utiliza_las_reglas_contables(entorno_contable_aislado):
    """La comprobación previa detecta errores y no crea documentos ni asientos."""
    app = entorno_contable_aislado.app
    with app.app_context():
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        actor_id, auth_version = str(actor.id), actor.auth_version
        database.session.add(CostCenter(code="MAIN", entity="cacao", name="Principal", active=True, enabled=True, group=False))
        database.session.commit()
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = actor_id
        session["_auth_version"] = auth_version
        session["_fresh"] = True
    invalid = client.post("/accounting/journal/validate", json={"payload": _payload("")})
    assert invalid.status_code == 200
    assert invalid.json["valid"] is False
    assert "centro de costo" in invalid.json["error"]
    valid = client.post("/accounting/journal/validate", json={"payload": _payload()})
    assert valid.status_code == 200
    assert valid.json == {"valid": True}
    rejected = client.post(
        "/accounting/journal/new",
        data={"journal_payload": json.dumps(_payload(""))},
        headers={"X-Requested-With": "XMLHttpRequest"},
    )
    assert rejected.status_code == 422
    assert "centro de costo" in rejected.json["error"]
    with app.app_context():
        assert database.session.scalar(select(ComprobanteContable.id).filter_by(reference="PRUEBA-2848")) is None
        assert database.session.scalars(select(GLEntry)).all() == []


def test_validacion_recurrente_usa_decimales_exactos_y_no_guarda(entorno_contable_aislado):
    """Una diferencia subcentavo no se acepta por tolerancia de coma flotante."""
    app = entorno_contable_aislado.app
    with app.app_context():
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        actor_id, auth_version = str(actor.id), actor.auth_version
        database.session.add(CostCenter(code="MAIN", entity="cacao", name="Principal", active=True, enabled=True, group=False))
        database.session.commit()
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = actor_id
        session["_auth_version"] = auth_version
        session["_fresh"] = True
    items = [
        {"account_code": "5201", "cost_center": "MAIN", "debit": "0.10000001", "credit": "0"},
        {"account_code": "1101", "debit": "0", "credit": "0.10000000"},
    ]
    data = {"company": "cacao", "books": ["DEFAULT_BOOK"], "items": items}
    response = client.post("/accounting/journal/recurring/validate", json=data)
    assert response.status_code == 200
    assert response.json["valid"] is False
    items[1]["credit"] = "0.10000001"
    assert client.post("/accounting/journal/recurring/validate", json=data).json == {"valid": True}
    with app.app_context():
        assert not database.session.scalars(select(GLEntry)).all()
