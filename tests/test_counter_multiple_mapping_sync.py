# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1734: al editar un contador, sus condiciones siguen vinculadas a la serie elegida."""

from __future__ import annotations

from uuid import uuid4

from cacao_accounting.database import (
    ExternalCounter,
    NamingSeries,
    SeriesExternalCounterMap,
    database,
)


def test_editar_serie_actualiza_todos_los_mapeos_del_contador(app, authenticated_client):
    """La edición pública conserva las condiciones y cambia todos los mapeos."""
    suffix = uuid4().hex[:6]
    actual = NamingSeries(
        name=f"Serie actual {suffix}",
        entity_type="bank_payment",
        company="cacao",
        prefix_template="PAG-*YYYY*-",
    )
    nueva = NamingSeries(
        name=f"Serie nueva {suffix}",
        entity_type="bank_payment",
        company="cacao",
        prefix_template="PAG-*YYYY*-",
    )
    counter = ExternalCounter(
        company="cacao",
        name=f"Chequera {suffix}",
        counter_type="checkbook",
        naming_series_id=actual.id,
    )
    counter_id = None
    actual_id = None
    nueva_id = None
    counter_name = counter.name
    try:
        with app.app_context():
            database.session.add_all([actual, nueva, counter])
            database.session.flush()
            counter_id = counter.id
            actual_id = actual.id
            nueva_id = nueva.id
            database.session.add_all(
                [
                    SeriesExternalCounterMap(
                        naming_series_id=actual.id,
                        external_counter_id=counter.id,
                        priority=0,
                        condition_json='{"bank_account_id": "BANK-1"}',
                    ),
                    SeriesExternalCounterMap(
                        naming_series_id=actual.id,
                        external_counter_id=counter.id,
                        priority=1,
                        condition_json='{"bank_account_id": "BANK-2"}',
                    ),
                ]
            )
            database.session.commit()

        client = authenticated_client("admin")
        response = client.post(
            f"/accounting/external-counter/{counter_id}/edit",
            data={
                "company": "cacao",
                "nombre": counter_name,
                "counter_type": "checkbook",
                "prefix": "CHK-",
                "last_used": "0",
                "padding": "5",
                "is_active": "y",
                "description": "",
                "naming_series_id": nueva_id,
            },
            follow_redirects=True,
        )
        assert response.status_code == 200

        with app.app_context():
            saved_counter = database.session.get(ExternalCounter, counter_id)
            assert saved_counter is not None
            assert saved_counter.naming_series_id == nueva_id
            mappings = (
                database.session.execute(
                    database.select(SeriesExternalCounterMap)
                    .filter_by(external_counter_id=counter_id)
                    .order_by(SeriesExternalCounterMap.priority)
                )
                .scalars()
                .all()
            )
            assert [(row.naming_series_id, row.priority, row.condition_json) for row in mappings] == [
                (nueva_id, 0, '{"bank_account_id": "BANK-1"}'),
                (nueva_id, 1, '{"bank_account_id": "BANK-2"}'),
            ]

        response = client.post(
            f"/accounting/external-counter/{counter_id}/edit",
            data={
                "company": "cacao",
                "nombre": counter_name,
                "counter_type": "checkbook",
                "prefix": "CHK-",
                "last_used": "0",
                "padding": "5",
                "is_active": "y",
                "description": "",
                "naming_series_id": "",
            },
            follow_redirects=True,
        )
        assert response.status_code == 200

        with app.app_context():
            saved_counter = database.session.get(ExternalCounter, counter_id)
            assert saved_counter is not None
            assert saved_counter.naming_series_id is None
            assert (
                database.session.execute(database.select(SeriesExternalCounterMap).filter_by(external_counter_id=counter_id))
                .scalars()
                .all()
                == []
            )
    finally:
        if counter_id is not None:
            with app.app_context():
                database.session.execute(
                    database.delete(SeriesExternalCounterMap).where(SeriesExternalCounterMap.external_counter_id == counter_id)
                )
                database.session.execute(database.delete(ExternalCounter).where(ExternalCounter.id == counter_id))
                database.session.execute(database.delete(NamingSeries).where(NamingSeries.id.in_([nueva_id, actual_id])))
                database.session.commit()
