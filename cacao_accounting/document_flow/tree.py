# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Servicio reutilizable de árbol de flujo documental recursivo.

Construye un árbol upstream/downstream desde cualquier documento del
sistema, con soporte para relaciones N:N, prevención de ciclos y límite
de profundidad configurable.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from flask_login import current_user
from werkzeug.routing import BuildError

from cacao_accounting.auth.permisos import Permisos

from cacao_accounting.database import DocumentRelation, PaymentEntry, PaymentReference, database
from cacao_accounting.document_flow.registry import DOCUMENT_TYPES, normalize_doctype
from cacao_accounting.document_flow.repository import (
    document_matches_type,
    get_document,
    get_document_company,
)
from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre
from cacao_accounting.document_flow.status import document_status_payload

DEFAULT_MAX_DEPTH: int = 10
DEFAULT_MAX_NODES: int = 100
# Límites duros: el recorrido es recursivo y el payload no debe crecer sin
# control desde parámetros de la API (#1517).
MAX_DEPTH_LIMIT: int = 200
MAX_NODES_LIMIT: int = 2000

_CURRENCY_FIELDS = ("currency", "transaction_currency")
_PARTY_NAME_FIELDS = ("party_name", "supplier_name", "customer_name")
_PAYMENT_REFERENCE_DOCTYPES = {
    "sales_invoice",
    "purchase_invoice",
    "sales_debit_note",
    "purchase_debit_note",
    "sales_credit_note",
    "purchase_credit_note",
    "sales_order",
    "purchase_order",
}


def clamp_tree_limits(max_depth: int, max_nodes: int) -> tuple[int, int]:
    """Acota profundidad y cantidad de nodos a valores seguros.

    ``max_depth`` no puede superar ``MAX_DEPTH_LIMIT`` para no alcanzar el
    límite de recursión de Python; ``max_nodes`` acota el tamaño del payload.
    Los valores negativos se normalizan al mínimo permitido.
    """
    depth = min(max(int(max_depth), 0), MAX_DEPTH_LIMIT)
    nodes = min(max(int(max_nodes), 1), MAX_NODES_LIMIT)
    return depth, nodes


# ---------------------------------------------------------------------------
# Nodo individual
# ---------------------------------------------------------------------------

_ALTERNATE_READ_MODULES = {
    "delivery_note": ("sales", "inventory"),
    "purchase_order": ("purchases", "inventory"),
    "purchase_receipt": ("purchases", "inventory"),
}


def _node_readable(document_type: str, document_id: str) -> bool:
    """Indica si el usuario actual puede leer el documento relacionado (#1407).

    El árbol raíz ya está autorizado por la ruta; cada nodo debe revalidar el
    módulo dueño del documento (con los módulos alternativos de los flujos
    operativos) y el acceso a su compañía. Sin sesión, el servicio conserva su
    comportamiento para tareas internas.
    """
    try:
        authenticated = bool(current_user and current_user.is_authenticated)
    except Exception:  # pragma: no cover - fuera de request context
        return True
    if not authenticated:
        return True
    doctype = normalize_doctype(document_type)
    document = get_document(doctype, document_id)
    if document is None:
        return False
    # #998 QA2 B11: el nodo relacionado también respeta el subtipo lógico; un
    # alias de nota no puede mostrar una factura común del mismo modelo.
    if not document_matches_type(doctype, document):
        return False
    # El comprobante contable guarda la compañía en `entity`; el helper cubre
    # ambos atributos (#1407, QA2 A1).
    company = get_document_company(doctype, document_id)
    spec = DOCUMENT_TYPES.get(doctype)
    if spec is None:
        return True
    modules: tuple[str, ...] | None = _ALTERNATE_READ_MODULES.get(doctype)
    if modules is None:
        module = spec.permission_module or spec.module
        if not module or module == "general":
            return True
        modules = (module,)
    return any(_node_module_access(module, company) for module in modules)


def _node_module_access(module: str, company: str | None) -> bool:
    """Resuelve consulta del módulo y compañía una vez por petición (#1407).

    El árbol puede visitar hasta ``max_nodes`` documentos; cachear por
    ``(módulo, compañía)`` evita instanciar `Permisos` y repetir la consulta de
    acceso para cada nodo del mismo tipo.
    """
    from flask import g, has_request_context

    cache: dict[tuple[str, str], bool] | None = None
    if has_request_context():
        cache = getattr(g, "_document_tree_permissions", None)
        if cache is None:
            cache = {}
            g._document_tree_permissions = cache
        key = (module, str(company or ""))
        if key in cache:
            return cache[key]

    permissions = Permisos(modulo=obtener_id_modulo_por_nombre(module), usuario=current_user.id)
    allowed = bool(permissions.consultar and permissions.tiene_acceso_compania(company))
    if cache is not None:
        cache[(module, str(company or ""))] = allowed
    return allowed


def get_document_node(
    document_type: str,
    document_id: str,
    *,
    include_payment_balance: bool = False,
) -> dict[str, Any]:
    """Construye el payload de metadatos de un nodo del árbol.

    Devuelve campos enriquecidos: label, url de detalle, estado, fecha,
    tercero, moneda y monto, compatibles con la respuesta JSON del endpoint
    /api/document-flow/tree.
    """
    doctype = normalize_doctype(document_type)
    spec = DOCUMENT_TYPES.get(doctype)
    document = get_document(doctype, document_id)
    if document is not None and not document_matches_type(doctype, document):
        # No se presentan metadatos de un subtipo distinto; el nodo queda con
        # el identificador solicitado y sin datos del documento cargado.
        document = None

    label = spec.label if spec and spec.label else doctype
    detail_url = _build_detail_url(spec, document_id) if spec else None

    node: dict[str, Any] = {
        "document_type": doctype,
        "document_id": document_id,
        "document_no": getattr(document, "document_no", None) or document_id,
        "label": str(label) if label else doctype,
        "docstatus": _resolve_docstatus(document),
        "posting_date": _serialize_date(_resolve_date(document, spec)),
        "party_name": _resolve_party_name(document, spec),
        "currency": _resolve_currency(document),
        "total": _resolve_total(document, spec),
        "url": detail_url,
        "status": document_status_payload(doctype, document_id) if document else None,
    }
    if include_payment_balance and doctype == "payment_entry" and document is not None:
        from cacao_accounting.document_flow.payment import compute_payment_unallocated_amount

        node["unallocated_amount"] = str(compute_payment_unallocated_amount(document))
    return node


def _base_relation_type(doctype: str) -> str:
    """Mapea tipos de documento específicos al tipo técnico base usado en relaciones."""
    if doctype in ("purchase_credit_note", "purchase_debit_note"):
        return "purchase_invoice"
    if doctype in ("sales_return", "sales_credit_note", "sales_debit_note"):
        return "sales_invoice"
    return doctype


# ---------------------------------------------------------------------------
# Árbol recursivo
# ---------------------------------------------------------------------------


def get_upstream_tree(
    document_type: str,
    document_id: str,
    *,
    visited: set[tuple[str, str]] | None = None,
    depth: int = 0,
    max_depth: int = DEFAULT_MAX_DEPTH,
    node_counter: list[int] | None = None,
    max_nodes: int = DEFAULT_MAX_NODES,
    limit_state: list[bool] | None = None,
) -> list[dict[str, Any]]:
    """Devuelve la lista de nodos origen (upstream) con hijos recursivos.

    Cada elemento de la lista es un nodo con el campo ``children`` que a su
    vez puede contener más nodos upstream.  Se protege contra ciclos mediante
    el conjunto ``visited`` y contra explosión de profundidad/nodos con los
    límites configurables.
    """
    is_root = limit_state is None
    if visited is None:
        visited = set()
    if node_counter is None:
        node_counter = [0]
    if limit_state is None:
        limit_state = [False]

    doctype = normalize_doctype(document_type)
    key = (doctype, document_id)
    if key in visited:
        return [{"cycle_detected": True, "document_type": doctype, "document_id": document_id}]
    visited.add(key)

    rel_types = {doctype, _base_relation_type(doctype)}
    rows: list[DocumentRelation] = list(
        database.session.execute(
            database.select(DocumentRelation)
            .filter(DocumentRelation.target_type.in_(rel_types), DocumentRelation.target_id == document_id)
            .order_by(DocumentRelation.created, DocumentRelation.id)
        )
        .scalars()
        .all()
    )

    relation_groups = _group_relations_by_document_pair(rows, upstream=True)
    if depth >= max_depth:
        visited.discard(key)
        return [{"max_depth_reached": True}] if relation_groups else []
    result: list[dict[str, Any]] = []

    for pair, pair_rows in relation_groups.items():
        src_type, src_id = pair
        row = _current_document_relation(pair_rows)

        if node_counter[0] >= max_nodes:
            limit_state[0] = True
            break
        if not _node_readable(src_type, src_id):
            continue

        node = get_document_node(src_type, src_id)
        node["relation_type"] = row.relation_type
        node["relation_status"] = row.status
        node_counter[0] += 1

        node["children"] = get_upstream_tree(
            src_type,
            src_id,
            visited=visited,
            depth=depth + 1,
            max_depth=max_depth,
            node_counter=node_counter,
            max_nodes=max_nodes,
            limit_state=limit_state,
        )
        result.append(node)

    visited.discard(key)
    if is_root and limit_state[0]:
        result.append({"max_nodes_reached": True})
    return result


def get_downstream_tree(
    document_type: str,
    document_id: str,
    *,
    visited: set[tuple[str, str]] | None = None,
    depth: int = 0,
    max_depth: int = DEFAULT_MAX_DEPTH,
    node_counter: list[int] | None = None,
    max_nodes: int = DEFAULT_MAX_NODES,
    limit_state: list[bool] | None = None,
) -> list[dict[str, Any]]:
    """Devuelve la lista de nodos derivados (downstream) con hijos recursivos.

    Funciona simétricamente a ``get_upstream_tree``, recorriendo las
    relaciones cuyo source es el documento actual.  Para ``payment_entry``
    también incluye los documentos aplicados vía ``PaymentReference``.
    """
    is_root = limit_state is None
    if visited is None:
        visited = set()
    if node_counter is None:
        node_counter = [0]
    if limit_state is None:
        limit_state = [False]

    doctype = normalize_doctype(document_type)
    key = (doctype, document_id)
    if key in visited:
        return [{"cycle_detected": True, "document_type": doctype, "document_id": document_id}]
    visited.add(key)

    rel_types = {doctype, _base_relation_type(doctype)}
    rows: list[DocumentRelation] = list(
        database.session.execute(
            database.select(DocumentRelation)
            .filter(DocumentRelation.source_type.in_(rel_types), DocumentRelation.source_id == document_id)
            .order_by(DocumentRelation.created, DocumentRelation.id)
        )
        .scalars()
        .all()
    )

    relation_groups = _group_relations_by_document_pair(rows, upstream=False)
    seen_pairs = set(relation_groups)
    if depth >= max_depth:
        visited.discard(key)
        if relation_groups or _has_payment_reference_downstream(doctype, document_id):
            return [{"max_depth_reached": True}]
        return []
    result: list[dict[str, Any]] = []

    for pair, pair_rows in relation_groups.items():
        tgt_type, tgt_id = pair
        row = _current_document_relation(pair_rows)

        if node_counter[0] >= max_nodes:
            limit_state[0] = True
            break
        if not _node_readable(tgt_type, tgt_id):
            continue

        node = get_document_node(tgt_type, tgt_id)
        node["relation_type"] = row.relation_type
        node["relation_status"] = row.status
        node_counter[0] += 1

        node["children"] = get_downstream_tree(
            tgt_type,
            tgt_id,
            visited=visited,
            depth=depth + 1,
            max_depth=max_depth,
            node_counter=node_counter,
            max_nodes=max_nodes,
            limit_state=limit_state,
        )
        result.append(node)

    # Agrega referencias de pago para documentos que actúan como fuente de cobro/pago.
    _append_payment_reference_nodes(
        doctype,
        document_id,
        seen_pairs,
        result,
        visited=visited,
        depth=depth,
        max_depth=max_depth,
        node_counter=node_counter,
        max_nodes=max_nodes,
        limit_state=limit_state,
    )

    visited.discard(key)
    if is_root and limit_state[0]:
        result.append({"max_nodes_reached": True})
    return result


def _group_relations_by_document_pair(
    rows: list[DocumentRelation], *, upstream: bool
) -> dict[tuple[str, str], list[DocumentRelation]]:
    """Group relation history by the related document shown in the tree."""
    grouped: dict[tuple[str, str], list[DocumentRelation]] = {}
    for relation in rows:
        if upstream:
            pair = (relation.source_type, relation.source_id)
        else:
            pair = (relation.target_type, relation.target_id)
        grouped.setdefault(pair, []).append(relation)
    return grouped


def _current_document_relation(relations: list[DocumentRelation]) -> DocumentRelation:
    """Use an active line relation when present, otherwise its latest history row."""
    for relation in reversed(relations):
        if relation.status == "active":
            return relation
    return relations[-1]


def build_document_flow_tree(
    document_type: str,
    document_id: str,
    *,
    direction: str = "all",
    max_depth: int = DEFAULT_MAX_DEPTH,
    max_nodes: int = DEFAULT_MAX_NODES,
) -> dict[str, Any]:
    """Construye el árbol completo upstream + downstream de un documento.

    Parámetros
    ----------
    document_type:
        Tipo documental normalizado o alias (p.ej. ``sales_invoice``).
    document_id:
        Identificador primario del documento.
    direction:
        ``"all"`` (defecto), ``"upstream"`` o ``"downstream"``.
    max_depth:
        Profundidad máxima de recursión (defecto 10).
    max_nodes:
        Número máximo de nodos totales a incluir (defecto 100).

    Devuelve
    --------
    dict con claves ``current``, ``upstream``, ``downstream`` y ``meta``.
    """
    doctype = normalize_doctype(document_type)
    max_depth, max_nodes = clamp_tree_limits(max_depth, max_nodes)
    current = get_document_node(doctype, document_id, include_payment_balance=True)

    node_counter: list[int] = [0]
    cycle_detected = False
    max_nodes_reached = False

    upstream: list[dict[str, Any]] = []
    downstream: list[dict[str, Any]] = []

    if direction in ("all", "upstream"):
        upstream = get_upstream_tree(
            doctype,
            document_id,
            max_depth=max_depth,
            node_counter=node_counter,
            max_nodes=max_nodes,
        )
        cycle_detected = cycle_detected or _has_cycle_flag(upstream)
        max_nodes_reached = max_nodes_reached or _has_node_limit_flag(upstream)

    if direction in ("all", "downstream"):
        downstream = get_downstream_tree(
            doctype,
            document_id,
            max_depth=max_depth,
            node_counter=node_counter,
            max_nodes=max_nodes,
        )
        cycle_detected = cycle_detected or _has_cycle_flag(downstream)
        max_nodes_reached = max_nodes_reached or _has_node_limit_flag(downstream)

    return {
        "current": current,
        "upstream": upstream,
        "downstream": downstream,
        "create_actions": _get_create_actions(doctype, document_id),
        "meta": {
            "max_depth": max_depth,
            "max_nodes": max_nodes,
            "node_count": node_counter[0],
            "cycle_detected": cycle_detected,
            "max_nodes_reached": max_nodes_reached,
        },
    }


def _get_create_actions(doctype: str, document_id: str) -> list[dict[str, Any]]:
    """Devuelve las acciones disponibles para crear documentos derivados."""
    from cacao_accounting.document_flow.tracing import (
        _action_is_applicable,
        _create_action_payload,
        _is_create_actions_enabled,
    )

    spec = DOCUMENT_TYPES.get(doctype)
    if not spec:
        return []
    document = get_document(doctype, document_id)
    if not _is_create_actions_enabled(document):
        return []
    return [
        _create_action_payload(action, document_id)
        for action in spec.create_actions
        if action.enabled and _action_is_applicable(action, document)
    ]


# ---------------------------------------------------------------------------
# Helpers privados
# ---------------------------------------------------------------------------


def _build_detail_url(spec: Any, document_id: str) -> str | None:
    """Construye la URL de detalle de un documento usando su spec."""
    if not spec or not spec.detail_endpoint:
        return None
    try:
        from flask import url_for

        kwargs: dict[str, str] = {spec.detail_arg: document_id}
        return url_for(spec.detail_endpoint, **kwargs)  # type: ignore[arg-type]
    except (BuildError, RuntimeError):
        return None


def _serialize_date(value: Any) -> str | None:
    """Serializa una fecha a ISO-8601 si existe."""
    if value is None:
        return None
    return str(value)


def _resolve_date(document: Any, spec: Any) -> Any | None:
    """Obtiene la fecha principal del documento."""
    if document is None:
        return None
    if spec and spec.date_field:
        val = getattr(document, spec.date_field, None)
        if val:
            return val
    return getattr(document, "posting_date", None) or getattr(document, "date", None)


def _resolve_docstatus(document: Any) -> int | None:
    """Obtiene docstatus numérico, incluyendo comprobantes manuales."""
    if document is None:
        return None
    docstatus = getattr(document, "docstatus", None)
    if docstatus is not None:
        return int(docstatus)
    status = str(getattr(document, "status", "") or "").lower()
    if status in {"draft", "rejected"}:
        return 0
    if status == "submitted":
        return 1
    if status == "cancelled":
        return 2
    return None


def _resolve_party_name(document: Any, spec: Any) -> str | None:
    """Obtiene el nombre de tercero del documento."""
    if document is None:
        return None
    for field in _PARTY_NAME_FIELDS:
        val = getattr(document, field, None)
        if val:
            return str(val)
    if spec and spec.party_field:
        val = getattr(document, spec.party_field, None)
        if val:
            return str(val)
    return None


def _resolve_currency(document: Any) -> str | None:
    """Obtiene el código de moneda del documento."""
    if document is None:
        return None
    for field in _CURRENCY_FIELDS:
        val = getattr(document, field, None)
        if val:
            return str(val)
    return None


def _resolve_total(document: Any, spec: Any) -> str | None:
    """Obtiene el monto total del documento."""
    if document is None or spec is None:
        return None
    if spec.key == "journal_entry":
        return _resolve_journal_total(document)
    if spec.key == "payment_entry":
        val = getattr(document, "paid_amount", None) or getattr(document, "received_amount", None)
        if val is None:
            val = getattr(document, "paid_amount", None)
    else:
        field = spec.total_field or "grand_total"
        val = getattr(document, field, None)
    if val is None:
        return None
    try:
        return str(Decimal(str(val)))
    except (TypeError, ValueError):
        return None


def _resolve_journal_total(document: Any) -> str | None:
    """Calcula el total visible de un comprobante contable."""
    from cacao_accounting.database import ComprobanteContableDetalle

    lines = database.session.execute(
        database.select(ComprobanteContableDetalle).filter_by(transaction="journal_entry", transaction_id=document.id)
    ).scalars()
    debit = Decimal("0")
    credit = Decimal("0")
    for line in lines:
        value = Decimal(str(getattr(line, "value", 0) or 0))
        if value >= 0:
            debit += value
        else:
            credit += abs(value)
    total = max(debit, credit)
    return str(total) if total else None


def _has_cycle_flag(nodes: list[dict[str, Any]]) -> bool:
    """Indica si algún nodo del árbol tiene la bandera cycle_detected."""
    for node in nodes:
        if node.get("cycle_detected"):
            return True
        if _has_cycle_flag(node.get("children") or []):
            return True
    return False


def _has_node_limit_flag(nodes: list[dict[str, Any]]) -> bool:
    """Indica si algún nodo representa documentos omitidos por el límite."""
    for node in nodes:
        if node.get("max_nodes_reached"):
            return True
        if _has_node_limit_flag(node.get("children") or []):
            return True
    return False


def _payment_reference_documents(doctype: str, document_id: str) -> list[PaymentReference]:
    """Devuelve referencias de pago relacionadas con un documento."""
    ref_types = {doctype, _base_relation_type(doctype)}
    return list(
        database.session.execute(
            database.select(PaymentReference)
            .filter(PaymentReference.reference_type.in_(ref_types), PaymentReference.reference_id == document_id)
            .order_by(PaymentReference.created)
        )
        .scalars()
        .all()
    )


def _payment_entry_references(document_id: str) -> list[PaymentReference]:
    """Devuelve referencias de pago asociadas a un pago."""
    return list(
        database.session.execute(
            database.select(PaymentReference).filter_by(payment_id=document_id).order_by(PaymentReference.created)
        )
        .scalars()
        .all()
    )


def _payment_reference_relation_status(reference: PaymentReference) -> str:
    """Return the latest flow status attached to a payment reference."""
    relation = (
        database.session.execute(
            database.select(DocumentRelation)
            .filter_by(
                target_type="payment_entry",
                target_id=reference.payment_id,
                target_item_id=reference.id,
            )
            .order_by(DocumentRelation.revision.desc(), DocumentRelation.created.desc())
        )
        .scalars()
        .first()
    )
    if relation:
        return relation.status
    payment = database.session.get(PaymentEntry, reference.payment_id)
    return "reverted" if payment and payment.docstatus == 2 else "active"


def _has_payment_reference_downstream(doctype: str, document_id: str) -> bool:
    """Indica si existen referencias de pago visibles como downstream."""
    if doctype in _PAYMENT_REFERENCE_DOCTYPES:
        return bool(_payment_reference_documents(doctype, document_id))
    if doctype == "payment_entry":
        return bool(_payment_entry_references(document_id))
    return False


@dataclass(frozen=True)
class _PaymentReferenceNode:
    """Datos del nodo PaymentReference que se agrega al árbol."""

    pair: tuple[str, str]
    relation_type: str
    relation_status: str
    related_doctype: str
    related_id: str
    allocated_amount: str


def _append_payment_reference_node(
    result: list[dict[str, Any]],
    *,
    seen_pairs: set[tuple[str, str]],
    node_data: _PaymentReferenceNode,
    visited: set[tuple[str, str]],
    depth: int,
    max_depth: int,
    node_counter: list[int],
    max_nodes: int,
    limit_state: list[bool] | None = None,
) -> bool:
    """Agrega un nodo de PaymentReference al árbol si aún no fue visto.

    Devuelve ``False`` cuando se alcanzó el límite de nodos para que el
    llamador detenga el resto de referencias con un único marcador (#1517).
    """
    if limit_state is None:
        limit_state = [False]
    if node_data.pair in seen_pairs:
        return True
    seen_pairs.add(node_data.pair)

    if node_counter[0] >= max_nodes:
        limit_state[0] = True
        return False
    if not _node_readable(node_data.related_doctype, node_data.related_id):
        return True

    node = get_document_node(node_data.related_doctype, node_data.related_id)
    node["relation_type"] = node_data.relation_type
    node["relation_status"] = node_data.relation_status
    node["applied_amount"] = node_data.allocated_amount
    node_counter[0] += 1
    node["children"] = get_downstream_tree(
        node_data.related_doctype,
        node_data.related_id,
        visited=visited,
        depth=depth + 1,
        max_depth=max_depth,
        node_counter=node_counter,
        max_nodes=max_nodes,
        limit_state=limit_state,
    )
    result.append(node)
    return True


def _append_payment_reference_nodes(
    doctype: str,
    document_id: str,
    seen_pairs: set[tuple[str, str]],
    result: list[dict[str, Any]],
    *,
    visited: set[tuple[str, str]],
    depth: int,
    max_depth: int,
    node_counter: list[int],
    max_nodes: int,
    limit_state: list[bool] | None = None,
) -> None:
    """Agrega nodos derivados desde PaymentReference cuando corresponda.

    Las facturas y notas cuyo ``document_id`` aparece como
    ``reference_id`` en ``PaymentReference`` se exponen como downstream
    del pago correspondiente. Esto garantiza visibilidad de relaciones N:N
    aun cuando no exista DocumentRelation explícita.
    """
    if doctype in _PAYMENT_REFERENCE_DOCTYPES:
        pay_refs = _payment_reference_documents(doctype, document_id)
        for ref in pay_refs:
            if not _append_payment_reference_node(
                result,
                seen_pairs=seen_pairs,
                node_data=_PaymentReferenceNode(
                    pair=("payment_entry", ref.payment_id),
                    relation_type="payment",
                    relation_status=_payment_reference_relation_status(ref),
                    related_doctype="payment_entry",
                    related_id=ref.payment_id,
                    allocated_amount=str(
                        Decimal(str(ref.payment_amount if ref.payment_amount is not None else ref.allocated_amount or 0))
                    ),
                ),
                visited=visited,
                depth=depth,
                max_depth=max_depth,
                node_counter=node_counter,
                max_nodes=max_nodes,
                limit_state=limit_state,
            ):
                break
        return

    if doctype != "payment_entry":
        return

    refs = _payment_entry_references(document_id)
    for ref in refs:
        ref_type = normalize_doctype(ref.flow_source_type or ref.reference_type)
        if not _append_payment_reference_node(
            result,
            seen_pairs=seen_pairs,
            node_data=_PaymentReferenceNode(
                pair=(ref_type, ref.reference_id),
                relation_type="payment_reference",
                relation_status=_payment_reference_relation_status(ref),
                related_doctype=ref_type,
                related_id=ref.reference_id,
                allocated_amount=str(Decimal(str(ref.allocated_amount or 0))),
            ),
            visited=visited,
            depth=depth,
            max_depth=max_depth,
            node_counter=node_counter,
            max_nodes=max_nodes,
            limit_state=limit_state,
        ):
            break
