# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2792: el prorrateo parcial usa la cantidad planeada del embarque."""

from __future__ import annotations

from decimal import Decimal

from cacao_accounting.accounting_engine.document_builders import _shipment_planned_base_qty
from cacao_accounting.database import DocumentRelation


def _relation(qty: str, metadata_json: str | None = None) -> DocumentRelation:
    """Build an in-memory OC→ILC relation for planned-quantity resolution."""
    return DocumentRelation(qty_in_base_uom=Decimal(qty), metadata_json=metadata_json)


def test_relation_parcial_conserva_cantidad_planeada_en_metadata():
    """Una recepción parcial no reduce la base del prorrateo de cargos."""
    relation = _relation("30", '{"planned_qty_in_base_uom": "100"}')
    assert _shipment_planned_base_qty(relation) == Decimal("100")


def test_relation_sin_metadata_usa_cantidad_de_la_relacion():
    """Las relaciones sin revisión parcial conservan su cantidad original."""
    assert _shipment_planned_base_qty(_relation("100")) == Decimal("100")
    assert _shipment_planned_base_qty(_relation("100", "no-es-json")) == Decimal("100")
    assert _shipment_planned_base_qty(_relation("100", '{"planned_qty_in_base_uom": "0"}')) == Decimal("100")
