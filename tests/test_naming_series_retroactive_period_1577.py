# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1577/#1293: una emisión retroactiva no reinicia el contador del período vigente."""

from __future__ import annotations

from datetime import date
from uuid import uuid4

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.database import NamingSeries, Sequence, database
from cacao_accounting.document_identifiers import generate_identifier


def test_emision_retroactiva_no_reutiliza_el_siguiente_numero():
    """2025 -> 2024 -> 2025 produce el segundo identificador de 2025, no el primero."""
    app = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": True,
        }
    )
    suffix = uuid4().hex[:6]
    with app.app_context():
        database.create_all()
        series = NamingSeries(
            name=f"RETRO-{suffix}",
            entity_type="sales_invoice",
            company=None,
            prefix_template=f"RETRO-{suffix}-*YYYY*-",
            is_active=True,
            is_default=False,
        )
        sequence = Sequence(
            name=f"RETRO-SEQ-{suffix}",
            current_value=0,
            increment=1,
            padding=5,
            reset_policy="yearly",
        )
        database.session.add_all([series, sequence])
        database.session.commit()

        first_2025 = generate_identifier(
            "sales_invoice",
            f"INV-2025-A-{suffix}",
            date(2025, 1, 1),
            naming_series_id=series.id,
            sequence_id=sequence.id,
        )
        retro_2024 = generate_identifier(
            "sales_invoice",
            f"INV-2024-{suffix}",
            date(2024, 12, 31),
            naming_series_id=series.id,
            sequence_id=sequence.id,
        )
        second_2025 = generate_identifier(
            "sales_invoice",
            f"INV-2025-B-{suffix}",
            date(2025, 2, 1),
            naming_series_id=series.id,
            sequence_id=sequence.id,
        )

    assert first_2025.endswith("00001")
    assert retro_2024.endswith("00001")
    assert second_2025.endswith("00002")
    assert second_2025 != first_2025
