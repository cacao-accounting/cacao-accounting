# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Shared Cloud approval authority and independent-preparer policy."""

from typing import Any

from sqlalchemy import select

from cacao_accounting.database import Entity, Modules, Roles, RolesAccess, RolesUser, User, UserCompanyAccess, database
from cacao_accounting.document_flow.registry import get_document_type


def is_admin(user: Any) -> bool:
    """Recognize classification and active administrative role assignments."""
    if getattr(user, "classification", None) == "admin":
        return True
    return (
        database.session.execute(
            select(RolesUser.id)
            .join(Roles, Roles.id == RolesUser.role_id)
            .where(RolesUser.user_id == getattr(user, "id", None), RolesUser.active.is_(True), Roles.name == "admin")
        ).first()
        is not None
    )


def module_access(user: Any, module_name: str) -> list[Any]:
    """Load permissions from active roles for an enabled module."""
    return list(
        database.session.execute(
            select(RolesAccess)
            .join(Modules, Modules.id == RolesAccess.module_id)
            .join(RolesUser, RolesUser.role_id == RolesAccess.rol_id)
            .where(
                RolesUser.user_id == getattr(user, "id", None),
                RolesUser.active.is_(True),
                Modules.module == module_name,
                Modules.enabled.is_(True),
            )
        ).scalars()
    )


def module_rank(user: Any, module_name: str) -> int | None:
    """Return the highest explicitly classified active rank without granting permissions."""
    if is_admin(user):
        return 4
    ranks = [row.approval_rank for row in module_access(user, module_name) if row.approval_rank in {1, 2, 3}]
    return max(ranks) if ranks else None


def authorized(
    user: Any,
    company: str,
    module_name: str,
    action: str = "approve",
    *,
    cache: dict[tuple[str, str, str], bool] | None = None,
) -> bool:
    """Check active identity, enabled company, module permissions and tenant scope."""
    cache_key = (str(getattr(user, "id", "")), company, f"{module_name}:{action}")
    if cache is not None and cache_key in cache:
        return cache[cache_key]
    if getattr(user, "active", None) is not True:
        result = False
    else:
        result = _authorized_active_user(user, company, module_name, action)
    if cache is not None:
        cache[cache_key] = result
    return result


def _authorized_active_user(user: Any, company: str, module_name: str, action: str) -> bool:
    """Check tenant, module and role permissions for an active identity."""
    entity = database.session.execute(select(Entity).where(Entity.code == company, Entity.enabled.is_(True))).first()
    module_enabled = database.session.execute(
        select(Modules.id).where(Modules.module == module_name, Modules.enabled.is_(True))
    ).first()
    if not entity or not module_enabled:
        return False
    scoped = database.session.execute(
        select(UserCompanyAccess.id).where(UserCompanyAccess.user_id == user.id, UserCompanyAccess.company_code == company)
    ).first()
    if is_admin(user):
        # Desktop conserva el bypass administrativo; en Cloud el administrador
        # también necesita la concesión explícita de la compañía (#2059).
        from cacao_accounting.runtime_mode import is_desktop_mode

        return is_desktop_mode() or scoped is not None
    permissions = module_access(user, module_name)
    return bool(scoped and any(row.access for row in permissions) and any(getattr(row, action, False) for row in permissions))


def document_module(doctype: str, document: Any | None = None) -> str:
    """Resolve authority from the document registry and a settlement's entry module."""
    match doctype:
        case "import_landed_cost":
            return "purchases"
        case "bank_transaction":
            return "cash"
        case "arap_settlement" if document is not None:
            from cacao_accounting.database import ReconciliationItem

            source_module = database.session.execute(
                select(ReconciliationItem.source_id).where(
                    ReconciliationItem.reconciliation_id == document.id,
                    ReconciliationItem.reference_type == "arap_settlement_request",
                )
            ).scalar_one_or_none()
            if source_module in {"sales", "purchases", "cash", "accounting"}:
                return str(source_module)
    spec = get_document_type(doctype)
    return str(spec.permission_module or spec.module)


def build_policy(document: Any, requester_id: str, doctype: str) -> dict[str, Any]:
    """Freeze preparer provenance and ranks before an independent review starts."""
    module = document_module(doctype, document)
    creator_id = getattr(document, "created_by", None) or getattr(document, "user_id", None)
    if not creator_id:
        raise ValueError("missing_preparer")
    ids = {str(value) for value in (creator_id, getattr(document, "modified_by", None), requester_id) if value}
    preparers = []
    for user_id in sorted(ids):
        user = database.session.get(User, user_id)
        rank = module_rank(user, module) if user else None
        if rank is None:
            raise ValueError("unclassified_preparer")
        preparers.append({"user_id": user_id, "rank": rank})
    return {"requires_independent": True, "module": module, "preparers": preparers}


def permits_independent_approval(
    snapshot: dict[str, Any],
    user: Any,
    company: str,
    *,
    authorization_cache: dict[tuple[str, str, str], bool] | None = None,
) -> bool:
    """Enforce strict independence and seniority under the frozen review snapshot.

    The review must be performed by a different, active approver whose explicit
    approval rank is at least as high as the highest preparer rank. This keeps
    four-eyes review auditable and prevents an implicit manager override of an
    admin-prepared document.
    """
    module = snapshot.get("module", "")
    if not authorized(user, company, module, cache=authorization_cache):
        return False
    preparers = snapshot.get("preparers", [])
    if not preparers or any(str(item["user_id"]) == str(user.id) for item in preparers):
        return False
    rank = module_rank(user, module)
    if rank is None:
        return False
    preparer_ranks = [item["rank"] for item in preparers if item.get("rank") in {1, 2, 3, 4}]
    if not preparer_ranks:
        return False
    return rank >= max(preparer_ranks)


MCP_APPROVAL_ENGINE_KEY = "approval_engine_enabled_{company}"
_CONFIG_TRUTHY = frozenset({"1", "true", "yes", "on", "enabled"})


def approval_engine_explicit_state(company: str | None) -> bool | None:
    """Estado persistido de la configuración general de aprobación/cuatro ojos.

    Devuelve ``True`` si el motor de aprobación está expresamente activado para
    la compañía, ``False`` si la fila existe y lo desactiva expresamente, y
    ``None`` cuando la clave no está configurada (estado implícito no
    verificable). Reutiliza la única configuración general de cuatro ojos
    (``approval_engine_enabled_<compañía>`` que escribe la matriz de aprobación);
    no crea una configuración paralela ni infiere el estado de la ausencia de
    reglas o de solicitudes pendientes.
    """
    if not company:
        return None
    from cacao_accounting.database import CacaoConfig

    stored = database.session.execute(
        select(CacaoConfig.value).filter_by(key=MCP_APPROVAL_ENGINE_KEY.format(company=company))
    ).scalar_one_or_none()
    if stored is None:
        return None
    value = str(stored).strip().lower()
    if value in {"0", "false", "no", "off", "disabled"}:
        return False
    return True if value in _CONFIG_TRUTHY else None


def four_eyes_explicitly_disabled(company: str | None) -> bool:
    """Indica si cuatro ojos está expresamente desactivado para la compañía.

    Solo una configuración persistida y explícitamente falsa lo confirma; la
    ausencia de la clave o el motor activado devuelven ``False`` para que la
    elegibilidad falle cerrado.
    """
    if approval_engine_explicit_state(company) is not False:
        return False
    from cacao_accounting.database import CacaoConfig

    # Legacy installations may omit the secondary flag. A contradictory
    # or unrecognized persisted setting must never enable delegation.
    independent = database.session.execute(
        select(CacaoConfig.value).filter_by(key=f"approval_require_different_approver_{company}")
    ).one_or_none()
    return independent is None or str(independent[0]).strip().lower() in {"0", "false", "no", "off", "disabled"}


def _effective_company_access(user: Any, company: str) -> bool:
    """Replica el control ordinario de acceso efectivo a una compañía activa."""
    entity = database.session.execute(select(Entity).where(Entity.code == company, Entity.enabled.is_(True))).first()
    if entity is None:
        return False
    scoped = database.session.execute(
        select(UserCompanyAccess.id).where(
            UserCompanyAccess.user_id == getattr(user, "id", None),
            UserCompanyAccess.company_code == company,
        )
    ).first()
    if is_admin(user):
        # Desktop conserva el bypass administrativo de un solo usuario; en Cloud
        # el administrador requiere la concesión explícita de la compañía (#2059).
        from cacao_accounting.runtime_mode import is_desktop_mode

        return is_desktop_mode() or scoped is not None
    return scoped is not None


def mcp_autoapproval_eligibility(user: Any, company: str | None) -> bool:
    """Consulta interna fail-closed de elegibilidad para autoaprobación MCP.

    Exige cuenta activa, rol de administrador, acceso efectivo a la compañía,
    cuatro ojos expresamente desactivado y consentimiento personal vigente.
    Si alguna condición no puede verificarse, deniega; el consentimiento por sí
    solo nunca otorga permisos. Se reevalúa contra la base en cada llamada, sin
    caché de sesión: la revocación del consentimiento, la baja del usuario, la
    pérdida de rol o de acceso o la reactivación de cuatro ojos invalidan la
    elegibilidad de inmediato, incluso con la sesión ya abierta.

    La autoaprobación MCP es una capacidad exclusiva de Cloud (decisión del
    mantenedor en #2842, opción B): Desktop opera por diseño con un único
    usuario, el principio de cuatro ojos no existe en ese modo y por tanto el
    consentimiento de autoaprobación no tiene objeto; la elegibilidad deniega
    con independencia de la configuración persistida o del consentimiento
    otorgado.
    """
    from cacao_accounting.runtime_mode import is_desktop_mode

    if is_desktop_mode():
        return False
    if not company or not getattr(user, "id", None):
        return False
    actor = database.session.get(User, str(user.id))
    if actor is None or getattr(actor, "active", None) is not True:
        return False
    if not is_admin(actor):
        return False
    if not _effective_company_access(actor, company):
        return False
    if not four_eyes_explicitly_disabled(company):
        return False
    return getattr(actor, "mcp_autoapproval_consent", False) is True
