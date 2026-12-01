# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1363: el replay de conciliacion normaliza los tipos de evento persistidos."""

from __future__ import annotations

import json
from uuid import uuid4

from cacao_accounting.compras.purchase_reconciliation_service import reconstruct_reconciliation_state
from cacao_accounting.database import PurchaseEconomicEvent, database


def _event(document_id: str, event_type: str, payload: dict | None = None) -> None:
    database.session.add(
        PurchaseEconomicEvent(
            company="cacao",
            document_type="purchase_reconciliation",
            document_id=document_id,
            event_type=event_type,
            payload=json.dumps(payload or {}),
            processing_status="processed",
        )
    )


def test_replay_deriva_estados_desde_eventos_de_texto(entorno_contable):
    """MATCH_COMPLETED, PARTIAL, FAILED y CANCELLED se reconocen desde String."""
    with entorno_contable.app.app_context():
        suffix = uuid4().hex[:10]
        cases = [
            ("MATCH_COMPLETED", {"matching_result": "MATCH_OK"}, "reconciled"),
            ("MATCH_COMPLETED", {"matching_result": "MATCH_PARTIAL"}, "partial"),
            ("MATCH_FAILED", {}, "disputed"),
            ("MATCH_CANCELLED", {}, "cancelled"),
        ]
        for index, (event_type, payload, expected) in enumerate(cases):
            document_id = f"REC-{suffix}-{index}"
            _event(document_id, event_type, payload)
            database.session.flush()

            snapshot = reconstruct_reconciliation_state("cacao", document_id)

            assert snapshot.current_status == expected, (event_type, payload)
            assert snapshot.events[0]["event_type"] == event_type
