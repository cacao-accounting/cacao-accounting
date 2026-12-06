# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1733: la edición general de contadores externos conserva last_used."""

from cacao_accounting.database import ExternalCounter, ExternalCounterAuditLog, User, database


def _crear_contador(*, last_used: int = 10) -> str:
    """Crea un contador externo activo y devuelve su ID."""
    counter = ExternalCounter(company="cacao", name="Contador external", last_used=last_used, is_active=True)
    database.session.add(counter)
    database.session.commit()
    return counter.id


def _cliente(application, user_id: str):
    """Devuelve un cliente autenticado en la app aislada de la prueba."""
    client = application.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_fresh"] = True
    return client


def test_editar_contador_no_cambia_last_used_ni_registra_auditoria(entorno_contable_aislado):
    """El formulario general de edición conserva last_used fuera de su alcance (#1733)."""
    application = entorno_contable_aislado.app
    with application.app_context():
        user_id = str(database.session.execute(database.select(User.id).filter_by(user="admin")).scalar_one())
        counter_id = _crear_contador()
    client = _cliente(application, user_id)
    response = client.post(
        f"/accounting/external-counter/{counter_id}/edit",
        data={
            "company": "cacao",
            "nombre": "Contador external editado",
            "counter_type": "checkbook",
            "prefix": "CHK-",
            "last_used": "999",
            "padding": "5",
            "is_active": "true",
            "description": "",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200

    with application.app_context():
        counter = database.session.get(ExternalCounter, counter_id)
        assert counter is not None
        assert counter.name == "Contador external editado"
        assert counter.last_used == 10
        audit_rows = (
            database.session.execute(
                database.select(ExternalCounterAuditLog).where(ExternalCounterAuditLog.external_counter_id == counter_id)
            )
            .scalars()
            .all()
        )
        assert audit_rows == []


def test_ajuste_dedicado_registra_auditoria_y_cambia_last_used(entorno_contable_aislado):
    """El ajuste dedicado sigue registrando la traza y aplicando el cambio (#1733)."""
    application = entorno_contable_aislado.app
    with application.app_context():
        user_id = str(database.session.execute(database.select(User.id).filter_by(user="admin")).scalar_one())
        counter_id = _crear_contador(last_used=10)
    client = _cliente(application, user_id)
    response = client.post(
        f"/accounting/external-counter/{counter_id}/adjust",
        data={"new_last_used": "42", "reason": "Ajuste manual de prueba"},
        follow_redirects=True,
    )
    assert response.status_code == 200

    with application.app_context():
        counter = database.session.get(ExternalCounter, counter_id)
        assert counter is not None
        assert counter.last_used == 42
        audit_rows = (
            database.session.execute(
                database.select(ExternalCounterAuditLog).where(ExternalCounterAuditLog.external_counter_id == counter_id)
            )
            .scalars()
            .all()
        )
        assert len(audit_rows) == 1
        assert audit_rows[0].previous_value == 10
        assert audit_rows[0].new_value == 42
        assert audit_rows[0].reason == "Ajuste manual de prueba"
        assert audit_rows[0].changed_by == user_id
