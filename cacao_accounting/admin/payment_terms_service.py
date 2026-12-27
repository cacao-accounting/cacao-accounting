# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Escritura del catálogo de condiciones de pago, independiente de HTTP."""

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Any

from cacao_accounting.audit_trail_service import log_create, log_update
from cacao_accounting.database import PaymentTerms, database
from cacao_accounting.i18n import _
from cacao_accounting.master_data_authorization import require_master_action


def _optional_non_negative_int(raw: Any, label: str) -> int | None:
    """Convierte un entero opcional no negativo o explica el rechazo."""
    value = str(raw if raw is not None else "").strip()
    if not value:
        return None
    try:
        parsed = int(value)
    except ValueError as exc:
        raise ValueError(_("%(label)s debe ser un número entero.") % {"label": label}) from exc
    if parsed < 0:
        raise ValueError(_("%(label)s no puede ser negativo.") % {"label": label})
    return parsed


def _payment_terms_values(values: Mapping[str, Any]) -> dict[str, Any]:
    """Normaliza y valida los campos editables de una condición."""
    name = str(values.get("name") or "").strip()
    if not name:
        raise ValueError(_("El nombre de la condición de pago es obligatorio."))
    due_days = _optional_non_negative_int(values.get("due_days") or "0", _("El plazo en días")) or 0
    discount_days = _optional_non_negative_int(values.get("discount_days"), _("Los días de descuento"))
    discount_value = values.get("discount_percent")
    discount_raw = str(discount_value if discount_value is not None else "").strip()
    discount_percent = None
    if discount_raw:
        try:
            discount_percent = Decimal(discount_raw).quantize(Decimal("0.01"))
        except InvalidOperation as exc:
            raise ValueError(_("El porcentaje de descuento no es válido.")) from exc
        if not discount_percent.is_finite():
            raise ValueError(_("El porcentaje de descuento no es válido."))
        if discount_percent < 0 or discount_percent > 100:
            raise ValueError(_("El porcentaje de descuento debe estar entre 0 y 100."))
    if (discount_days is None) != (discount_percent is None):
        raise ValueError(_("Los días y el porcentaje de descuento deben configurarse juntos."))
    active = values.get("is_active")
    return {
        "name": name,
        "description": str(values.get("description") or "").strip() or None,
        "due_days": due_days,
        "discount_days": discount_days,
        "discount_percent": discount_percent,
        "is_active": active if isinstance(active, bool) else active is not None,
    }


def _snapshot(terms: PaymentTerms) -> dict[str, Any]:
    """Captura los campos persistentes para la bitácora."""
    return {column.name: getattr(terms, column.name) for column in terms.__table__.columns}


def save_payment_terms(values: Mapping[str, Any], *, terms: PaymentTerms | None = None, partial: bool = False) -> PaymentTerms:
    """Crea o edita una condición con autorización y auditoría transaccional."""
    require_master_action("admin", "configurar")
    before = _snapshot(terms) if terms is not None else None
    if partial and terms is not None:
        complete = {
            field: getattr(terms, field)
            for field in ("name", "description", "due_days", "discount_days", "discount_percent", "is_active")
        }
        complete.update(values)
        values = complete
    normalized = _payment_terms_values(values)
    query = database.select(PaymentTerms.id).where(PaymentTerms.name == normalized["name"])
    if terms is not None:
        query = query.where(PaymentTerms.id != terms.id)
    if database.session.execute(query.limit(1)).scalar_one_or_none() is not None:
        raise ValueError(_("Ya existe una condición de pago con ese nombre."))
    if terms is None:
        terms = PaymentTerms()
        database.session.add(terms)
    for field, value in normalized.items():
        setattr(terms, field, value)
    database.session.flush()
    if before is None:
        log_create(terms)
    else:
        log_update(terms, before=before, after=_snapshot(terms))
    return terms


def toggle_payment_terms(terms: PaymentTerms) -> PaymentTerms:
    """Cambia únicamente el estado, conservando el resto del catálogo."""
    require_master_action("admin", "configurar")
    before = _snapshot(terms)
    terms.is_active = not terms.is_active
    log_update(terms, before=before, after=_snapshot(terms))
    return terms
