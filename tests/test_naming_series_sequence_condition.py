# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2129: la secuencia se elige según la condición del mapeo."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest

from cacao_accounting.database import GeneratedIdentifierLog, NamingSeries, Sequence, SeriesSequenceMap, database
from cacao_accounting.document_identifiers import IdentifierConfigurationError, assign_document_identifier


@pytest.fixture(name="series_con_condiciones")
def _series_con_condiciones_fixture(entorno_contable_aislado):
    """Serie bancaria con secuencias condicionadas y un fallback persistente."""
    suffix = uuid4().hex[:6]
    with entorno_contable_aislado.app.app_context():
        series = NamingSeries(
            name=f"COND-{suffix}",
            entity_type="payment_entry",
            company="cacao",
            prefix_template=f"COND-{suffix}-",
            is_active=True,
            is_default=False,
        )
        sequences = {
            name: Sequence(
                name=f"{name}-{suffix}",
                current_value=10 if name == "B" else 0,
                increment=1,
                padding=5,
                reset_policy="never",
            )
            for name in ("A", "B", "F")
        }
        database.session.add_all([series, *sequences.values()])
        database.session.flush()
        database.session.add_all(
            [
                SeriesSequenceMap(
                    naming_series_id=series.id,
                    sequence_id=sequences["A"].id,
                    priority=0,
                    condition='{"bank_account_id": "BANK-A"}',
                ),
                SeriesSequenceMap(
                    naming_series_id=series.id,
                    sequence_id=sequences["B"].id,
                    priority=1,
                    condition='{"bank_account_id": "BANK-B"}',
                ),
                SeriesSequenceMap(
                    naming_series_id=series.id,
                    sequence_id=sequences["F"].id,
                    priority=2,
                    condition=None,
                ),
            ]
        )
        database.session.commit()
        return {
            "app": entorno_contable_aislado.app,
            "series": series.id,
            "sequences": {name: sequence.id for name, sequence in sequences.items()},
            "prefix": series.prefix_template,
        }


def _document() -> SimpleNamespace:
    """Crea el estado observable mínimo que acepta el asignador público."""
    return SimpleNamespace(
        id=str(uuid4()),
        company="cacao",
        document_no="",
        posting_date=None,
        naming_series_id=None,
        external_counter_id=None,
        external_number=None,
    )


def _assign(document, series_id: str, context: dict | None) -> None:
    """Asigna un folio por el flujo público de numeración de documentos."""
    assign_document_identifier(
        document=document,
        entity_type="payment_entry",
        posting_date_raw="2026-05-15",
        naming_series_id=series_id,
        external_context=context,
    )


def test_selecciona_la_secuencia_cuya_condicion_coincide(series_con_condiciones):
    """El folio emitido usa la secuencia asociada al banco del contexto."""
    scenario = series_con_condiciones
    with scenario["app"].app_context():
        documents = {bank: _document() for bank in ("A", "B")}
        for bank, document in documents.items():
            _assign(document, scenario["series"], {"bank_account_id": f"BANK-{bank}"})

        assert {bank: document.document_no for bank, document in documents.items()} == {
            "A": f'{scenario["prefix"]}00001',
            "B": f'{scenario["prefix"]}00011',
        }
        logs = database.session.execute(
            database.select(GeneratedIdentifierLog).where(
                GeneratedIdentifierLog.entity_id.in_([document.id for document in documents.values()])
            )
        ).scalars()
        assert {entry.entity_id: entry.sequence_id for entry in logs} == {
            documents["A"].id: scenario["sequences"]["A"],
            documents["B"].id: scenario["sequences"]["B"],
        }


def test_usa_el_fallback_sin_condicion(series_con_condiciones):
    """Un contexto no cubierto usa el mapeo sin condición y comparte su contador."""
    scenario = series_con_condiciones
    with scenario["app"].app_context():
        documents = [_document(), _document()]
        _assign(documents[0], scenario["series"], {"bank_account_id": "BANK-C"})
        _assign(documents[1], scenario["series"], None)

        assert [document.document_no for document in documents] == [
            f'{scenario["prefix"]}00001',
            f'{scenario["prefix"]}00002',
        ]
        logs = database.session.execute(
            database.select(GeneratedIdentifierLog).where(
                GeneratedIdentifierLog.entity_id.in_([document.id for document in documents])
            )
        ).scalars()
        assert {entry.sequence_id for entry in logs} == {scenario["sequences"]["F"]}


def test_serie_sin_mapeos_falla(entorno_contable_aislado):
    """Una serie sin secuencias no asigna un folio ni crea evidencia."""
    with entorno_contable_aislado.app.app_context():
        suffix = uuid4().hex[:6]
        series = NamingSeries(
            name=f"SIN-MAPA-{suffix}",
            entity_type="sales_invoice",
            company="cacao",
            prefix_template="SIN-",
            is_active=True,
            is_default=False,
        )
        database.session.add(series)
        database.session.commit()
        document = _document()
        with pytest.raises(IdentifierConfigurationError):
            assign_document_identifier(
                document=document,
                entity_type="sales_invoice",
                posting_date_raw="2026-05-15",
                naming_series_id=series.id,
            )

        assert document.document_no == ""
        assert (
            database.session.execute(
                database.select(GeneratedIdentifierLog).where(GeneratedIdentifierLog.entity_id == document.id)
            ).scalar_one_or_none()
            is None
        )
