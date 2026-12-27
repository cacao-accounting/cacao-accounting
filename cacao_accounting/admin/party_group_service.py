# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Alta y edición auditadas de grupos globales de terceros."""

from collections.abc import Mapping
from typing import Any

from cacao_accounting.audit_trail_service import log_create, log_update
from cacao_accounting.database import Party, PartyGroup, database
from cacao_accounting.i18n import _
from cacao_accounting.master_data_authorization import require_master_action


def _active_value(value: Any) -> bool:
    """Acepta booleanos explícitos y la convención del checkbox web."""
    return value if isinstance(value, bool) else value is not None


def _validate_type(group_type: str) -> None:
    if group_type not in {"customer", "supplier"}:
        raise ValueError(_("El tipo de grupo de terceros debe ser cliente o proveedor."))


def _validate_type_change(group: PartyGroup, submitted_type: str) -> None:
    """Impide dejar terceros asignados a un tipo incompatible."""
    _validate_type(submitted_type)
    if submitted_type == group.group_type:
        return
    if submitted_type == "customer":
        incompatible = database.or_(Party.is_customer.is_(False), Party.is_supplier.is_(True))
    else:
        incompatible = database.or_(Party.is_supplier.is_(False), Party.is_customer.is_(True))
    if database.session.execute(database.select(Party.id).where(Party.party_group_id == group.id, incompatible)).first():
        raise ValueError(
            _(
                "No se puede cambiar el tipo del grupo mientras existan terceros asignados "
                "incompatibles con el nuevo tipo. Reasigne esas relaciones primero."
            )
        )


def _snapshot(group: PartyGroup) -> dict[str, Any]:
    return {column.name: getattr(group, column.name) for column in group.__table__.columns}


def create_party_group(values: Mapping[str, Any]) -> PartyGroup:
    """Crea un grupo y su auditoría en la transacción del llamador."""
    require_master_action("admin", "configurar")
    group_type = values.get("group_type") or "customer"
    _validate_type(group_type)
    group = PartyGroup(
        group_type=group_type,
        name=values.get("name") or "",
        description=values.get("description") or None,
        is_active=_active_value(values.get("is_active")),
    )
    database.session.add(group)
    database.session.flush()
    log_create(group)
    return group


def update_party_group(group_id: str, values: Mapping[str, Any], *, partial: bool = False) -> PartyGroup:
    """Edita un grupo bajo el bloqueo que protege sus terceros asociados."""
    from cacao_accounting.party_management import locked_party_group

    require_master_action("admin", "configurar")
    group = locked_party_group(group_id)
    if group is None:
        raise LookupError("Party group not found")
    before = _snapshot(group)
    group_type = values.get("group_type") or group.group_type
    _validate_type_change(group, group_type)
    group.group_type = group_type
    if not partial or "name" in values:
        group.name = values.get("name") or ""
    if not partial or "description" in values:
        group.description = values.get("description") or None
    if not partial or "is_active" in values:
        group.is_active = _active_value(values.get("is_active"))
    database.session.flush()
    log_update(group, before=before, after=_snapshot(group))
    return group


def toggle_party_group(group: PartyGroup) -> PartyGroup:
    """Cambia solamente el estado de un grupo existente."""
    require_master_action("admin", "configurar")
    before = _snapshot(group)
    group.is_active = not group.is_active
    log_update(group, before=before, after=_snapshot(group))
    return group
