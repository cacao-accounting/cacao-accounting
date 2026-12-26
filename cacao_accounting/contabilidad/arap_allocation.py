# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Motor reutilizable para resolver, planear y aplicar asignaciones AR/AP.

Los montos de las solicitudes están en la moneda documental. La tasa expresa
cuánto efectivo de la moneda origen consume una unidad documental. La
persistencia se delega a un callback para compartir reglas entre pagos y
referencias de diarios, manteniendo el control de la transacción en el flujo
que la invoca.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
import hashlib
from typing import Any, Callable, Iterable

from sqlalchemy import and_, func, or_, select

from cacao_accounting.database import (
    ARAPLedgerBookEntry,
    ARAPLedgerEntry,
    ARAPOpenItem as ARAPOpenItemModel,
    AccountingPeriod,
    Book,
    FiscalYear,
    GLEntry,
    PaymentReference,
    database,
)


from cacao_accounting.i18n import _


class AllocationError(ValueError):
    """Error de negocio al resolver, planear o aplicar una asignación."""


class AllocationCurrencyError(AllocationError):
    """La moneda o la tasa necesaria no es válida."""


class AllocationOverpaymentError(AllocationError):
    """La asignación excede el saldo documental o efectivo disponible."""


class AllocationIdempotencyError(AllocationError):
    """Una clave existente se intentó reutilizar con otro importe."""


def _decimal(value: Any) -> Decimal:
    """Convierte un monto a ``Decimal`` sin cálculos binarios."""
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise AllocationError(_("Monto inválido: %(value)r.") % {"value": value}) from exc


@dataclass(frozen=True)
class ARAPOpenItem:
    """Documento con saldo pendiente en moneda documental."""

    document_id: str
    document_type: str
    currency: str
    outstanding: Decimal
    company: str | None = None
    document_no: str | None = None
    economic_line_id: str | None = None
    account_id: str | None = None
    party_type: str | None = None
    party_id: str | None = None
    ledger_type: str | None = None
    posting_date: Any = None
    direction: str | None = None
    open_item_id: str | None = None
    line_number: int | None = None

    def __post_init__(self) -> None:
        """Valida identificadores y saldo no negativo."""
        amount = _decimal(self.outstanding)
        if not self.document_id or not self.document_type or not self.currency:
            raise AllocationError(_("Un open item requiere documento y moneda explícitos."))
        if amount < 0:
            raise AllocationError(_("El saldo pendiente no puede ser negativo."))
        object.__setattr__(self, "outstanding", amount)
        if self.direction is not None and self.direction not in {"debit", "credit"}:
            raise AllocationError(_("La dirección del open item debe ser debit o credit."))

    @classmethod
    def from_model(cls, model: Any) -> "ARAPOpenItem":
        """Convierte una fila ``database.ARAPOpenItem`` a DTO de dominio."""
        return cls(
            document_id=str(model.document_id),
            document_type=str(model.document_type),
            currency=str(model.currency),
            outstanding=_decimal(getattr(model, "unallocated_amount", 0)),
            company=getattr(model, "company", None),
            document_no=getattr(model, "document_no", None),
            economic_line_id=getattr(model, "economic_line_id", None),
            account_id=getattr(model, "account_id", None),
            party_type=getattr(model, "party_type", None),
            party_id=getattr(model, "party_id", None),
            ledger_type=getattr(model, "ledger_type", None),
            posting_date=getattr(model, "posting_date", None),
            direction=getattr(model, "direction", None),
            open_item_id=getattr(model, "id", None),
            line_number=getattr(model, "line_number", None),
        )


# Nombre corto para consumidores que no necesitan distinguir otros subledgers.
OpenItem = ARAPOpenItem


@dataclass(frozen=True)
class AllocationRequest:
    """Solicitud de aplicar ``amount`` en la moneda del documento."""

    document_id: str
    amount: Decimal | None = None
    rate: Decimal | None = None
    idempotency_key: str | None = None


# Alias explícito para consumidores que distinguen la solicitud de su línea resultante.
AllocationLineRequest = AllocationRequest


@dataclass(frozen=True)
class AllocationLine:
    """Línea validada lista para persistirse como movimiento append-only."""

    document_id: str
    document_type: str
    document_currency: str
    source_currency: str
    document_amount: Decimal
    source_amount: Decimal
    rate: Decimal
    idempotency_key: str | None = None
    open_item_id: str | None = None
    economic_line_id: str | None = None
    company: str | None = None
    party_type: str | None = None
    party_id: str | None = None
    account_id: str | None = None


def _canonical_decimal(value: Decimal) -> str:
    """Serializa un decimal con precisión estable para calcular huellas."""
    return format(_decimal(value).quantize(Decimal("0.000000001")), "f")


def allocation_fingerprint(line: AllocationLine) -> str:
    """Calcula la huella determinista del contenido económico de una asignación (#1836)."""
    payload = "\x1f".join(
        (
            str(line.idempotency_key or ""),
            str(line.document_id),
            str(line.document_type),
            str(line.document_currency),
            str(line.source_currency),
            _canonical_decimal(line.document_amount),
            _canonical_decimal(line.source_amount),
            _canonical_decimal(line.rate),
            str(line.open_item_id or ""),
            str(line.economic_line_id or ""),
        )
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def load_existing_allocation_fingerprints(payment_id: str) -> dict[str, str | None]:
    """Carga las huellas persistidas de un pago para verificar repeticiones (#1836)."""
    rows = database.session.execute(
        select(PaymentReference.idempotency_key, PaymentReference.allocation_fingerprint).where(
            PaymentReference.payment_id == payment_id
        )
    ).all()
    return {key: fingerprint for key, fingerprint in rows if key}


@dataclass(frozen=True)
class AllocationPlan:
    """Plan validado sin modificar saldos."""

    source_currency: str
    source_amount: Decimal
    lines: tuple[AllocationLine, ...]
    replayed_lines: tuple[AllocationLine, ...] = ()

    @property
    def allocated_source_amount(self) -> Decimal:
        """Total de efectivo consumido por el plan."""
        return sum((line.source_amount for line in self.lines), Decimal("0"))

    @property
    def remaining_source_amount(self) -> Decimal:
        """Efectivo no asignado."""
        return self.source_amount - self.allocated_source_amount

    @property
    def is_full(self) -> bool:
        """Indica si el plan consume todo el efectivo disponible."""
        return self.remaining_source_amount == 0


class OpenItemResolver:
    """Índice transaccional de documentos y saldos abiertos."""

    def __init__(self, items: Iterable[ARAPOpenItem] = ()) -> None:
        """Inicializa el índice y rechaza documentos duplicados."""
        self._items: dict[str, ARAPOpenItem] = {}
        self._applied: dict[str, AllocationLine] = {}
        for item in items:
            self.add(item)

    @staticmethod
    def _key(item: ARAPOpenItem) -> str:
        """Build a stable in-memory key without exposing a synthetic database ID."""
        return item.open_item_id or (
            f"{item.document_id}:{item.economic_line_id}" if item.economic_line_id else item.document_id
        )

    @classmethod
    def from_ledger(cls, **filters: Any) -> "OpenItemResolver":
        """Construye un resolver leyendo saldos reconstruidos del ledger."""
        return cls(list_open_items(**filters))

    @classmethod
    def from_models(cls, models: Iterable[Any]) -> "OpenItemResolver":
        """Construye un resolver desde filas ORM de ``ARAPOpenItem``."""
        return cls(ARAPOpenItem.from_model(model) for model in models)

    def add(self, item: ARAPOpenItem) -> None:
        """Añade un documento al índice."""
        key = self._key(item)
        if key in self._items:
            raise AllocationError(_("El documento %(document_id)s está duplicado.") % {"document_id": item.document_id})
        self._items[key] = item

    def resolve(self, document_id: str) -> ARAPOpenItem:
        """Obtiene un documento por id."""
        exact = self._items.get(document_id)
        if exact is not None:
            return exact
        matches = [item for item in self._items.values() if item.document_id == document_id]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise AllocationError(
                _("El documento %(document_id)s tiene varias líneas abiertas; indique el open item.")
                % {"document_id": document_id}
            )
        raise AllocationError(_("No existe open item para %(document_id)s.") % {"document_id": document_id})

    def all(self) -> tuple[ARAPOpenItem, ...]:
        """Devuelve una instantánea de los documentos indexados."""
        return tuple(self._items.values())

    @staticmethod
    def _validate_identity(
        item: ARAPOpenItem,
        *,
        document_id: str,
        document_type: str | None,
        currency: str | None,
        company: str | None,
        party_type: str | None,
        party_id: str | None,
        account_id: str | None,
        explicit_id: str,
        require_scope: bool,
    ) -> None:
        """Rechaza una identidad explícita que no conserva el ámbito autorizado."""
        if require_scope:
            mismatches = (
                item.document_id != document_id
                or item.document_type != document_type
                or item.currency != currency
                or item.company != company
                or item.party_type != party_type
                or str(item.party_id) != str(party_id)
                or str(item.account_id) != str(account_id)
            )
        else:
            mismatches = (
                item.document_id != document_id
                or (document_type is not None and item.document_type != document_type)
                or (currency is not None and item.currency != currency)
                or (company is not None and item.company != company)
                or (party_type is not None and item.party_type != party_type)
                or (party_id is not None and str(item.party_id) != party_id)
                or (account_id is not None and str(item.account_id) != account_id)
            )
        if mismatches:
            raise AllocationError(
                _("El open item explícito %(open_item_id)s ya no está abierto.") % {"open_item_id": explicit_id}
            )

    def consume(
        self,
        document_id: str,
        amount: Decimal,
        *,
        open_item_id: str | None = None,
        economic_line_id: str | None = None,
        document_type: str | None = None,
        currency: str | None = None,
        company: str | None = None,
        party_type: str | None = None,
        party_id: str | None = None,
        account_id: str | None = None,
    ) -> None:
        """Consume saldo de la identidad de línea elegida, no solo del documento.

        #2394: cuando el plan conserva una identidad explícita, esa identidad es
        autoritativa. Si dejó de estar abierta no se sustituye por otra línea
        hermana del mismo documento; la búsqueda por documento queda reservada
        a referencias legacy sin identidad.
        """
        item = None
        if open_item_id:
            item = self._items.get(str(open_item_id))
        elif economic_line_id:
            item = self._items.get(f"{document_id}:{economic_line_id}")
        if item is None and (open_item_id or economic_line_id):
            raise AllocationError(
                _("El open item explícito %(open_item_id)s ya no está abierto.")
                % {"open_item_id": open_item_id or economic_line_id}
            )
        if item is None:
            item = self.resolve(document_id)
        self._validate_identity(
            item,
            document_id=document_id,
            document_type=document_type,
            currency=currency,
            company=company,
            party_type=party_type,
            party_id=party_id,
            account_id=account_id,
            explicit_id=open_item_id or economic_line_id or item.open_item_id or item.document_id,
            require_scope=bool(open_item_id or economic_line_id),
        )
        key = self._key(item)
        amount = _decimal(amount)
        if amount <= 0 or amount > item.outstanding:
            raise AllocationOverpaymentError(
                _("La asignación excede el saldo de %(document_id)s.") % {"document_id": document_id}
            )
        self._items[key] = ARAPOpenItem(
            document_id=item.document_id,
            document_type=item.document_type,
            currency=item.currency,
            outstanding=item.outstanding - amount,
            company=item.company,
            document_no=item.document_no,
            economic_line_id=item.economic_line_id,
            account_id=item.account_id,
            party_type=item.party_type,
            party_id=item.party_id,
            ledger_type=item.ledger_type,
            posting_date=item.posting_date,
            direction=item.direction,
            open_item_id=item.open_item_id,
            line_number=item.line_number,
        )

    def snapshot(self) -> dict[str, ARAPOpenItem]:
        """Captura el índice para rollback."""
        return dict(self._items)

    def restore(self, snapshot: dict[str, ARAPOpenItem]) -> None:
        """Restaura un snapshot anterior."""
        self._items = dict(snapshot)


def list_open_items(
    *,
    company: str | None = None,
    party_type: str | None = None,
    party_id: str | None = None,
    currency: str | None = None,
    as_of_date: Any = None,
    session: Any = None,
) -> tuple[ARAPOpenItem, ...]:
    """Reconstruye open items desde el ledger documental hasta una fecha."""
    db_session = session or database.session
    # Las aperturas documentales antiguas omiten la línea; sus aplicaciones
    # y su proyección utilizan el identificador del documento como línea.
    economic_line_id = func.coalesce(ARAPLedgerEntry.economic_line_id, ARAPLedgerEntry.document_id)
    open_item_lines = (
        select(
            ARAPOpenItemModel.document_type.label("document_type"),
            ARAPOpenItemModel.document_id.label("document_id"),
            ARAPOpenItemModel.economic_line_id.label("economic_line_id"),
            func.max(ARAPOpenItemModel.line_number).label("line_number"),
        )
        .group_by(
            ARAPOpenItemModel.document_type,
            ARAPOpenItemModel.document_id,
            ARAPOpenItemModel.economic_line_id,
        )
        .subquery()
    )
    query = (
        select(
            ARAPLedgerEntry.document_id,
            ARAPLedgerEntry.document_type,
            ARAPLedgerEntry.currency,
            ARAPLedgerEntry.company,
            ARAPLedgerEntry.party_type,
            ARAPLedgerEntry.party_id,
            ARAPLedgerEntry.ledger_type,
            economic_line_id.label("economic_line_id"),
            func.sum(ARAPLedgerEntry.document_amount).label("outstanding"),
            func.min(ARAPLedgerEntry.posting_date).label("posting_date"),
            func.max(ARAPLedgerEntry.document_no).label("document_no"),
            func.max(open_item_lines.c.line_number).label("line_number"),
        )
        .outerjoin(
            open_item_lines,
            and_(
                open_item_lines.c.document_type == ARAPLedgerEntry.document_type,
                open_item_lines.c.document_id == ARAPLedgerEntry.document_id,
                open_item_lines.c.economic_line_id == economic_line_id,
            ),
        )
        .group_by(
            ARAPLedgerEntry.document_id,
            ARAPLedgerEntry.document_type,
            ARAPLedgerEntry.currency,
            ARAPLedgerEntry.company,
            ARAPLedgerEntry.party_type,
            ARAPLedgerEntry.party_id,
            ARAPLedgerEntry.ledger_type,
            economic_line_id,
        )
    )
    if company is not None:
        query = query.where(ARAPLedgerEntry.company == company)
    if party_type is not None:
        query = query.where(ARAPLedgerEntry.party_type == party_type)
    if party_id is not None:
        query = query.where(ARAPLedgerEntry.party_id == party_id)
    if currency is not None:
        query = query.where(ARAPLedgerEntry.currency == currency)
    if as_of_date is not None:
        query = query.where(ARAPLedgerEntry.posting_date <= as_of_date)
    rows = db_session.execute(query).all()
    return tuple(
        ARAPOpenItem(
            document_id=str(row.document_id),
            document_type=str(row.document_type),
            currency=str(row.currency),
            outstanding=abs(_decimal(row.outstanding)),
            company=row.company,
            document_no=row.document_no,
            economic_line_id=row.economic_line_id,
            account_id=None,
            party_type=row.party_type,
            party_id=row.party_id,
            ledger_type=row.ledger_type,
            posting_date=row.posting_date,
            line_number=row.line_number,
            direction="debit" if _decimal(row.outstanding) > 0 else "credit",
        )
        for row in rows
        if _decimal(row.outstanding) != 0
    )


@dataclass(frozen=True)
class SettlementCandidate:
    """Partida al corte y su valoración opcional en la moneda de aplicación.

    ``problem`` permite mostrar partidas que no deben poder seleccionarse:
    falta de identidad verificable, datos incoherentes o tasa no disponible.
    """

    item: ARAPOpenItem
    direction: str
    original_amount: Decimal | None
    application_currency: str
    at_date: date
    exchange_rate: Decimal | None
    original_in_application_currency: Decimal | None
    outstanding_in_application_currency: Decimal | None
    problem: str | None = None


def _settlement_conversion_rate(origin: str, target: str, base: str | None, at_date: date) -> Decimal:
    """Resuelve el par directamente o a través de la moneda funcional."""
    from cacao_accounting.document_flow.currency_resolver import MissingConversionRateError, resolve_conversion_rate

    try:
        return resolve_conversion_rate(origin, target, at_date)
    except MissingConversionRateError:
        if not base or origin == base or target == base:
            raise
        return resolve_conversion_rate(origin, base, at_date) / resolve_conversion_rate(target, base, at_date)


def _candidate_projection_problem(item: ARAPOpenItem, projection: Any, openings: list[Any]) -> str | None:
    """Rechaza proyecciones que no identifican exactamente el saldo del ledger."""
    if projection is None:
        return "missing_open_item"
    if len(openings) != 1:
        return "inconsistent_open_item"
    opening = openings[0]
    opening_amount = _decimal(opening.document_amount)
    if (
        projection.company != item.company
        or projection.party_type != item.party_type
        or projection.party_id != item.party_id
        or projection.ledger_type != item.ledger_type
        or projection.currency != item.currency
        or projection.direction != item.direction
        or ("debit" if opening_amount > 0 else "credit") != item.direction
        or abs(opening_amount) != _decimal(projection.original_amount)
        or not projection.account_id
        or item.outstanding > _decimal(projection.original_amount)
    ):
        return "inconsistent_open_item"
    return None


def _settlement_evidence(
    company: str, party_type: str, party_id: str, at_date: date
) -> tuple[dict[tuple[str, str, str], Any], dict[tuple[str, str, str], list[Any]]]:
    """Carga en lote las proyecciones y aperturas del tercero al corte."""
    projections = database.session.execute(
        select(ARAPOpenItemModel).where(
            ARAPOpenItemModel.company == company,
            ARAPOpenItemModel.party_type == party_type,
            ARAPOpenItemModel.party_id == party_id,
        )
    ).scalars()
    by_identity = {(row.document_type, row.document_id, row.economic_line_id): row for row in projections}
    openings: dict[tuple[str, str, str], list[Any]] = {}
    opening_rows = database.session.execute(
        select(ARAPLedgerEntry).where(
            ARAPLedgerEntry.company == company,
            ARAPLedgerEntry.party_type == party_type,
            ARAPLedgerEntry.party_id == party_id,
            ARAPLedgerEntry.event_type == "opening",
            ARAPLedgerEntry.is_reversal.is_(False),
            ARAPLedgerEntry.posting_date <= at_date,
        )
    ).scalars()
    for row in opening_rows:
        key = (str(row.document_type), str(row.document_id), str(row.economic_line_id or row.document_id))
        openings.setdefault(key, []).append(row)
    return by_identity, openings


def _settlement_rates(
    items: Iterable[ARAPOpenItem], application_currency: str, base_currency: str | None, at_date: date
) -> dict[str, Decimal | None]:
    """Resuelve una sola tasa por moneda original sin ocultar tasas faltantes."""
    from cacao_accounting.document_flow.currency_resolver import MissingConversionRateError

    rates: dict[str, Decimal | None] = {}
    for item in items:
        if item.currency not in rates:
            try:
                rates[item.currency] = _settlement_conversion_rate(item.currency, application_currency, base_currency, at_date)
            except MissingConversionRateError:
                rates[item.currency] = None
    return rates


def _settlement_book_coverage(
    company: str,
    party_type: str,
    party_id: str,
    at_date: date,
    openings: dict[tuple[str, str, str], list[Any]],
    projections: dict[tuple[str, str, str], Any],
) -> dict[str, bool]:
    """Comprueba evidencia AR/AP y GL de la cuenta y tercero en cada libro activo."""
    active_books = set(
        database.session.execute(select(Book.id).where(Book.entity == company, Book.status == "activo")).scalars()
    )
    opening_rows = [(key, row) for key, rows in openings.items() for row in rows]
    opening_ids = [str(row.id) for _, row in opening_rows]
    covered: dict[str, set[str]] = {}
    if opening_ids:
        book_rows = database.session.execute(
            select(ARAPLedgerBookEntry.ledger_entry_id, ARAPLedgerBookEntry.ledger_id).where(
                ARAPLedgerBookEntry.ledger_entry_id.in_(opening_ids)
            )
        )
        for opening_id, book_id in book_rows:
            covered.setdefault(str(opening_id), set()).add(str(book_id))
    vouchers = {str(row.voucher_id or row.document_id) for _, row in opening_rows}
    gl_scopes: dict[tuple[str, str], set[str]] = {}
    if vouchers:
        gl_rows = database.session.execute(
            select(GLEntry.voucher_id, GLEntry.account_id, GLEntry.ledger_id).where(
                GLEntry.company == company,
                GLEntry.party_type == party_type,
                GLEntry.party_id == party_id,
                GLEntry.posting_date <= at_date,
                GLEntry.voucher_id.in_(vouchers),
            )
        )
        for voucher, account, book in gl_rows:
            gl_scopes.setdefault((str(voucher), str(account)), set()).add(str(book))
    coverage = {}
    for key, row in opening_rows:
        projection = projections.get(key)
        account_id = str(projection.account_id) if projection is not None else ""
        voucher_id = str(row.voucher_id or row.document_id)
        gl_books = gl_scopes.get((voucher_id, account_id), set())
        coverage[str(row.id)] = bool(active_books) and active_books.issubset(covered.get(str(row.id), set()) & gl_books)
    return coverage


def _settlement_candidate(
    item: ARAPOpenItem,
    projection: Any,
    openings: list[Any],
    *,
    application_currency: str,
    at_date: date,
    rate: Decimal | None,
    decimals: int,
    complete_books: bool,
) -> SettlementCandidate:
    """Combina una partida histórica con identidad y valoración comprobadas."""
    from dataclasses import replace

    from cacao_accounting.numbers import quantize_money

    problem = _candidate_projection_problem(item, projection, openings)
    direction = item.direction
    if item.ledger_type == "AP":
        direction = "credit" if direction == "debit" else "debit"
    if projection is not None and problem is None:
        item = replace(
            item, open_item_id=str(projection.id), account_id=str(projection.account_id), posting_date=openings[0].posting_date
        )
    if rate is None and problem is None:
        problem = "missing_rate"
    if not complete_books and problem is None:
        problem = "incomplete_books"
    original = _decimal(projection.original_amount) if projection is not None and problem != "inconsistent_open_item" else None
    return SettlementCandidate(
        item=item,
        direction=str(direction),
        original_amount=original,
        application_currency=application_currency,
        at_date=at_date,
        exchange_rate=rate,
        original_in_application_currency=quantize_money(original * rate, decimals) if original is not None and rate else None,
        outstanding_in_application_currency=quantize_money(item.outstanding * rate, decimals) if rate else None,
        problem=problem,
    )


OPERATIONAL_SETTLEMENT_MODULES = frozenset({"purchases", "sales", "cash", "inventory"})


def _has_operational_journal_relation(document_id: str) -> bool:
    """Check whether a journal has an active relation from an operational document."""
    from cacao_accounting.database import DocumentRelation
    from cacao_accounting.document_flow.registry import DOCUMENT_TYPES

    source_types = {key for key, spec in DOCUMENT_TYPES.items() if spec.module in OPERATIONAL_SETTLEMENT_MODULES}
    if not source_types:
        return False
    relation_id = database.session.execute(
        select(DocumentRelation.id)
        .where(
            DocumentRelation.target_type == "journal_entry",
            DocumentRelation.target_id == document_id,
            DocumentRelation.source_type.in_(source_types),
            DocumentRelation.relation_type == "accounting",
            DocumentRelation.status == "active",
        )
        .limit(1)
    ).scalar_one_or_none()
    return relation_id is not None


def _is_operational_settlement_type(document_type: str, document_id: str | None = None) -> bool:
    """Accept operational documents and journals with operational origin evidence."""
    from cacao_accounting.document_flow.registry import DOCUMENT_TYPES, normalize_doctype

    normalized = normalize_doctype(document_type)
    spec = DOCUMENT_TYPES.get(normalized)
    if spec is not None and spec.module in OPERATIONAL_SETTLEMENT_MODULES:
        return True
    return normalized == "journal_entry" and bool(document_id) and _has_operational_journal_relation(str(document_id))


def _operational_journal_source_ids(
    journal_ids: set[str], company: str, party_type: str, party_id: str, at_date: date
) -> set[str]:
    """Resolve active operational sources for journals to the same party and company."""
    from cacao_accounting.database import DocumentRelation
    from cacao_accounting.document_flow.payment import _document_active_at_cutoff
    from cacao_accounting.document_flow.registry import DOCUMENT_TYPES, normalize_doctype
    from cacao_accounting.document_flow.repository import document_matches_type

    if not journal_ids:
        return set()
    relations = list(
        database.session.execute(
            select(DocumentRelation).where(
                DocumentRelation.target_type == "journal_entry",
                DocumentRelation.target_id.in_(journal_ids),
                DocumentRelation.company == company,
                DocumentRelation.relation_type == "accounting",
                DocumentRelation.status == "active",
            )
        ).scalars()
    )
    by_type: dict[str, list[DocumentRelation]] = {}
    for relation in relations:
        source_type = normalize_doctype(str(relation.source_type))
        spec = DOCUMENT_TYPES.get(source_type)
        if spec is not None and spec.module in OPERATIONAL_SETTLEMENT_MODULES:
            by_type.setdefault(source_type, []).append(relation)
    valid_journals: set[str] = set()
    for source_type, source_relations in by_type.items():
        spec = DOCUMENT_TYPES[source_type]
        model = spec.header_model
        company_column = getattr(model, "company", None) or getattr(model, "entity", None)
        if model is None or not hasattr(model, "docstatus") or company_column is None:
            continue
        source_ids = {str(relation.source_id) for relation in source_relations}
        query = select(model).where(
            model.id.in_(source_ids),
            company_column == company,
            _document_active_at_cutoff(model, at_date),
        )
        if spec.party_field:
            query = query.where(getattr(model, spec.party_field) == party_id)
        if hasattr(model, "party_type"):
            query = query.where(model.party_type == party_type)
        valid_source_ids = {
            str(document.id)
            for document in database.session.execute(query).scalars()
            if document_matches_type(source_type, document)
        }
        valid_journals.update(
            str(relation.target_id) for relation in source_relations if str(relation.source_id) in valid_source_ids
        )
    return valid_journals


def _journal_active_at_cutoff(model: Any, at_date: date) -> Any:
    """Keep submitted journals and journals cancelled after the historical cutoff."""
    from cacao_accounting.database import DocumentTransition

    cancellation_date = (
        select(func.min(DocumentTransition.posting_date))
        .where(
            DocumentTransition.source_type == "journal_entry",
            DocumentTransition.source_id == model.id,
            DocumentTransition.transition_type == "cancellation",
        )
        .correlate(model)
        .scalar_subquery()
    )
    active_status = or_(model.status == "submitted", and_(model.status == "cancelled", cancellation_date > at_date))
    return and_(model.date <= at_date, active_status)


def _settlement_source_is_posted(document_type: str, document: Any) -> bool:
    """Recheck current posting state for a selected source document."""
    from cacao_accounting.document_flow.registry import normalize_doctype

    if normalize_doctype(document_type) == "journal_entry":
        return getattr(document, "status", None) == "submitted"
    return getattr(document, "docstatus", None) == 1


def _settlement_source_document_query(
    document_type: str,
    spec: Any,
    document_ids: set[str],
    company: str,
    party_type: str,
    party_id: str,
    at_date: date,
) -> Any | None:
    """Build a posted source query with the document-specific date contract."""
    from cacao_accounting.document_flow.payment import _document_active_at_cutoff

    model = spec.header_model
    company_column = getattr(model, "company", None) or getattr(model, "entity", None)
    if model is None or company_column is None:
        return None
    if document_type == "journal_entry":
        active_at_cutoff = _journal_active_at_cutoff(model, at_date)
    elif hasattr(model, "docstatus"):
        active_at_cutoff = _document_active_at_cutoff(model, at_date)
    else:
        return None
    query = select(model).where(model.id.in_(document_ids), company_column == company, active_at_cutoff)
    if spec.party_field:
        query = query.where(getattr(model, spec.party_field) == party_id)
    if hasattr(model, "party_type"):
        query = query.where(model.party_type == party_type)
    return query


def _settlement_source_documents(
    items: Iterable[ARAPOpenItem], company: str, party_type: str, party_id: str, at_date: date
) -> set[tuple[str, str]]:
    """Resolve posted documents and active operational origins at the cutoff."""
    from cacao_accounting.document_flow.registry import DOCUMENT_TYPES, normalize_doctype
    from cacao_accounting.document_flow.repository import document_matches_type

    ids_by_type: dict[str, set[str]] = {}
    for item in items:
        ids_by_type.setdefault(normalize_doctype(item.document_type), set()).add(item.document_id)
    valid_journal_ids = _operational_journal_source_ids(
        ids_by_type.get("journal_entry", set()), company, party_type, party_id, at_date
    )
    valid: set[tuple[str, str]] = set()
    for document_type, ids in ids_by_type.items():
        query = _settlement_source_document_query(
            document_type, DOCUMENT_TYPES[document_type], ids, company, party_type, party_id, at_date
        )
        if query is None:
            continue
        for document in database.session.execute(query).scalars():
            has_operational_origin = document_type != "journal_entry" or str(document.id) in valid_journal_ids
            if has_operational_origin and document_matches_type(document_type, document):
                valid.add((document_type, str(document.id)))
    return valid


def list_settlement_candidates(
    *, company: str, party_type: str, party_id: str, application_currency: str, at_date: date
) -> tuple[SettlementCandidate, ...]:
    """Lista partidas no manuales del tercero al corte, sin filtrar por moneda.

    El llamador debe autorizar el contexto antes de consultar. Los saldos se
    reconstruyen del ledger; la proyección aporta identidad, cuenta e importe
    original, nunca el saldo actual usado para simular fechas anteriores.
    """
    from cacao_accounting.currency_precision import currency_decimals
    from cacao_accounting.document_flow.currency_resolver import company_functional_currency
    from cacao_accounting.document_flow.registry import normalize_doctype

    if not company or party_type not in {"customer", "supplier"} or not party_id or not application_currency:
        raise AllocationError(_("Debe indicar compañía, tipo de tercero y tercero."))
    decimals = currency_decimals(application_currency)
    items = tuple(
        item
        for item in list_open_items(company=company, party_type=party_type, party_id=party_id, as_of_date=at_date)
        if _is_operational_settlement_type(item.document_type, item.document_id)
    )
    valid_sources = _settlement_source_documents(items, company, party_type, party_id, at_date)
    items = tuple(item for item in items if (normalize_doctype(item.document_type), item.document_id) in valid_sources)
    by_identity, openings = _settlement_evidence(company, party_type, party_id, at_date)
    coverage = _settlement_book_coverage(company, party_type, party_id, at_date, openings, by_identity)
    rates = _settlement_rates(items, application_currency, company_functional_currency(company), at_date)
    candidates = []
    for item in items:
        key = (item.document_type, item.document_id, str(item.economic_line_id))
        item_openings = openings.get(key, [])
        candidates.append(
            _settlement_candidate(
                item,
                by_identity.get(key),
                item_openings,
                application_currency=application_currency,
                at_date=at_date,
                rate=rates[item.currency],
                decimals=decimals,
                complete_books=len(item_openings) == 1 and coverage.get(str(item_openings[0].id), False),
            )
        )
    return tuple(
        sorted(
            candidates,
            key=lambda candidate: (
                candidate.item.posting_date,
                candidate.item.document_id,
                candidate.item.economic_line_id or "",
            ),
        )
    )


@dataclass(frozen=True)
class SettlementSelection:
    """Importe solicitado para una partida, en moneda de aplicación."""

    open_item_id: str
    amount: Decimal


@dataclass(frozen=True)
class SettlementPlannedItem:
    """Consumo validado de una partida en ambas monedas."""

    candidate: SettlementCandidate
    application_amount: Decimal
    original_amount: Decimal
    conversion_difference: Decimal


@dataclass(frozen=True)
class SettlementPair:
    """Relación reproducible entre dos partidas en moneda de aplicación."""

    debit_id: str
    credit_id: str
    amount: Decimal


@dataclass(frozen=True)
class SettlementPlan:
    """Plan N:N sin efectos persistentes; debe revalidarse al contabilizar."""

    items: tuple[SettlementPlannedItem, ...]
    pairs: tuple[SettlementPair, ...]
    total: Decimal


def _settlement_item_amount(
    candidate: SettlementCandidate, value: Any, *, application_decimals: int, original_decimals: int
) -> SettlementPlannedItem:
    """Valida el importe elegido y calcula el nominal que deja de estar abierto."""
    from cacao_accounting.numbers import quantize_money

    amount = _decimal(value)
    if not amount.is_finite() or amount <= 0:
        raise AllocationError(_("El importe de aplicación debe ser positivo y finito."))
    try:
        if quantize_money(amount, application_decimals) != amount:
            raise AllocationError(_("El importe de aplicación excede la precisión de la moneda."))
        rate = candidate.exchange_rate
        available = candidate.outstanding_in_application_currency
        if rate is None or not rate.is_finite() or rate <= 0 or available is None or amount > available:
            raise AllocationOverpaymentError(_("El importe de aplicación supera el saldo disponible o carece de tasa."))
        nominal = candidate.item.outstanding if amount == available else quantize_money(amount / rate, original_decimals)
        if nominal <= 0 or nominal > candidate.item.outstanding:
            raise AllocationError(_("El importe no puede expresarse con la precisión de la moneda original."))
        conversion_difference = amount - quantize_money(nominal * rate, application_decimals)
    except InvalidOperation as exc:
        raise AllocationError(_("El importe de aplicación no es válido.")) from exc
    return SettlementPlannedItem(
        candidate=candidate, application_amount=amount, original_amount=nominal, conversion_difference=conversion_difference
    )


def _pair_settlement_items(items: list[SettlementPlannedItem]) -> tuple[SettlementPair, ...]:
    """Distribuye por ID estable sin establecer una prioridad comercial."""
    debits = sorted(
        (item for item in items if item.candidate.direction == "debit"), key=lambda row: row.candidate.item.open_item_id or ""
    )
    credits = sorted(
        (item for item in items if item.candidate.direction == "credit"), key=lambda row: row.candidate.item.open_item_id or ""
    )
    pairs: list[SettlementPair] = []
    debit_index = credit_index = 0
    debit_remaining = debits[0].application_amount
    credit_remaining = credits[0].application_amount
    while debit_index < len(debits) and credit_index < len(credits):
        amount = min(debit_remaining, credit_remaining)
        pairs.append(
            SettlementPair(
                str(debits[debit_index].candidate.item.open_item_id),
                str(credits[credit_index].candidate.item.open_item_id),
                amount,
            )
        )
        debit_remaining -= amount
        credit_remaining -= amount
        if not debit_remaining:
            debit_index += 1
            if debit_index < len(debits):
                debit_remaining = debits[debit_index].application_amount
        if not credit_remaining:
            credit_index += 1
            if credit_index < len(credits):
                credit_remaining = credits[credit_index].application_amount
    return tuple(pairs)


def _validate_future_settlement_balances(items: list[SettlementPlannedItem]) -> None:
    """Impide que una aplicación retroactiva desfinancie movimientos posteriores."""
    if not items:
        return
    first = items[0].candidate
    line_id = func.coalesce(ARAPLedgerEntry.economic_line_id, ARAPLedgerEntry.document_id)
    by_key = {
        (row.candidate.item.document_type, row.candidate.item.document_id, row.candidate.item.economic_line_id): row
        for row in items
    }
    conditions = [
        and_(ARAPLedgerEntry.document_type == key[0], ARAPLedgerEntry.document_id == key[1], line_id == key[2])
        for key in by_key
    ]
    movements = database.session.execute(
        select(
            ARAPLedgerEntry.document_type,
            ARAPLedgerEntry.document_id,
            line_id.label("line_id"),
            ARAPLedgerEntry.posting_date,
            func.sum(ARAPLedgerEntry.document_amount),
        )
        .where(
            ARAPLedgerEntry.company == first.item.company,
            ARAPLedgerEntry.party_type == first.item.party_type,
            ARAPLedgerEntry.party_id == first.item.party_id,
            ARAPLedgerEntry.posting_date > first.at_date,
            or_(*conditions),
        )
        .group_by(ARAPLedgerEntry.document_type, ARAPLedgerEntry.document_id, line_id, ARAPLedgerEntry.posting_date)
        .order_by(ARAPLedgerEntry.posting_date)
    )
    remaining = {key: row.candidate.item.outstanding - row.original_amount for key, row in by_key.items()}
    for document_type, document_id, economic_line_id, _posting_date, amount in movements:
        key = (document_type, document_id, economic_line_id)
        direction = by_key[key].candidate.item.direction
        remaining[key] += _decimal(amount) if direction == "debit" else -_decimal(amount)
        if remaining[key] < 0:
            raise AllocationOverpaymentError(_("La aplicación dejaría sin saldo una operación posterior."))


def plan_open_item_settlement(
    candidates: Iterable[SettlementCandidate], selections: Iterable[SettlementSelection], *, application_currency: str
) -> SettlementPlan:
    """Valida una selección N:N usando candidatos resueltos por el servidor.

    El plan no persiste nada; al contabilizar se deben bloquear y reconstruir
    las partidas y tasas antes de volver a validarlo dentro de la transacción.
    """
    from cacao_accounting.currency_precision import currency_decimals

    rows = list(candidates)
    by_id = {row.item.open_item_id: row for row in rows if row.item.open_item_id}
    if len(by_id) != sum(row.item.open_item_id is not None for row in rows):
        raise AllocationError(_("La selección contiene partidas duplicadas o no elegibles."))
    decimals = currency_decimals(application_currency)
    original_precisions: dict[str, int] = {}
    seen: set[str] = set()
    planned: list[SettlementPlannedItem] = []
    for selection in selections:
        candidate = by_id.get(selection.open_item_id)
        if (
            selection.open_item_id in seen
            or candidate is None
            or candidate.problem is not None
            or candidate.application_currency != application_currency
            or candidate.direction not in {"debit", "credit"}
            or not _is_operational_settlement_type(candidate.item.document_type, candidate.item.document_id)
        ):
            raise AllocationError(_("La selección contiene partidas duplicadas o no elegibles."))
        seen.add(selection.open_item_id)
        currency = candidate.item.currency
        if currency not in original_precisions:
            original_precisions[currency] = currency_decimals(currency)
        planned.append(
            _settlement_item_amount(
                candidate, selection.amount, application_decimals=decimals, original_decimals=original_precisions[currency]
            )
        )
    debit_total = sum((row.application_amount for row in planned if row.candidate.direction == "debit"), Decimal("0"))
    credit_total = sum((row.application_amount for row in planned if row.candidate.direction == "credit"), Decimal("0"))
    contexts = {
        (row.candidate.item.company, row.candidate.item.party_type, row.candidate.item.party_id, row.candidate.at_date)
        for row in planned
    }
    if len(contexts) > 1 or any(not all(context) for context in contexts):
        raise AllocationError(_("La selección contiene partidas duplicadas o no elegibles."))
    if debit_total <= 0 or debit_total != credit_total:
        raise AllocationError(_("La conciliación requiere débitos y créditos iguales y mayores que cero."))
    _validate_future_settlement_balances(planned)
    return SettlementPlan(items=tuple(planned), pairs=_pair_settlement_items(planned), total=debit_total)


def _validate_locked_settlement_balances(plan: SettlementPlan, locked_items: dict[str, Any]) -> None:
    """Comprueba que las proyecciones actuales coincidan con el ledger completo."""
    first = plan.items[0].candidate.item
    current = list_open_items(company=first.company, party_type=first.party_type, party_id=first.party_id)
    by_key = {(item.document_type, item.document_id, item.economic_line_id): item for item in current}
    for planned in plan.items:
        item = planned.candidate.item
        locked = locked_items[str(item.open_item_id)]
        latest = by_key.get((item.document_type, item.document_id, item.economic_line_id))
        if (
            latest is None
            or latest.direction != locked.direction
            or latest.outstanding != _decimal(locked.unallocated_amount)
            or latest.outstanding < planned.original_amount
        ):
            raise AllocationOverpaymentError(_("La aplicación excede el saldo pendiente del documento."))


def _lock_settlement_sources(rows: Iterable[Any]) -> None:
    """Coordina los documentos con aplicaciones y anulaciones existentes."""
    from cacao_accounting.contabilidad.arap_ledger_service import _lock_source_document_headers
    from cacao_accounting.document_flow.repository import document_matches_type, get_document_fresh
    from cacao_accounting.document_flow.service import lock_document_flow_document

    selected = list(rows)
    identities = sorted({(str(row.document_type), str(row.document_id)) for row in selected})
    if any(not _is_operational_settlement_type(document_type, document_id) for document_type, document_id in identities):
        raise AllocationError(_("La selección contiene partidas duplicadas o no elegibles."))
    for document_type, document_id in identities:
        lock_document_flow_document(document_type, document_id)
    _lock_source_document_headers(selected, None)
    for document_type, document_id in identities:
        document = get_document_fresh(document_type, document_id)
        if (
            document is None
            or not _settlement_source_is_posted(document_type, document)
            or not document_matches_type(document_type, document)
        ):
            raise AllocationError(_("La selección contiene partidas duplicadas o no elegibles."))


def lock_open_item_settlement_plan(
    *,
    company: str,
    party_type: str,
    party_id: str,
    application_currency: str,
    at_date: date,
    period_id: str,
    selections: Iterable[SettlementSelection],
) -> SettlementPlan:
    """Bloquea y revalida un plan dentro de la transacción que lo contabilizará.

    El llamador autentica y autoriza el contexto y mantiene abierta la misma
    transacción hasta completar todas las escrituras o revertirlas. No se
    modifica el saldo ni se hace commit aquí.
    """
    from cacao_accounting.contabilidad.arap_ledger_service import _lock_open_item_caches, _reserve_sqlite_open_item_writer
    from cacao_accounting.document_identifiers import resolve_accounting_period, validate_accounting_period

    requested = tuple(selections)
    ids = [str(selection.open_item_id) for selection in requested]
    if not ids or len(ids) != len(set(ids)):
        raise AllocationError(_("La selección contiene partidas duplicadas o no elegibles."))
    _reserve_sqlite_open_item_writer()
    period = resolve_accounting_period(company, at_date)
    if str(period.id) != str(period_id):
        raise AllocationError(_("La fecha elegida no pertenece al período seleccionado."))
    rows = (
        database.session.execute(
            select(ARAPOpenItemModel).where(
                ARAPOpenItemModel.id.in_(ids),
                ARAPOpenItemModel.company == company,
                ARAPOpenItemModel.party_type == party_type,
                ARAPOpenItemModel.party_id == party_id,
            )
        )
        .scalars()
        .all()
    )
    if len(rows) != len(ids):
        raise AllocationError(_("La selección contiene partidas duplicadas o no elegibles."))
    _lock_settlement_sources(rows)
    if period.fiscal_year_id:
        database.session.execute(
            select(FiscalYear)
            .where(FiscalYear.id == period.fiscal_year_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one()
    locked_period = database.session.execute(
        select(AccountingPeriod)
        .where(AccountingPeriod.id == period.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one()
    validate_accounting_period(company, at_date)
    if str(resolve_accounting_period(company, at_date).id) != str(period_id):
        raise AllocationError(_("La fecha elegida no pertenece al período seleccionado."))
    if locked_period.entity != company or not locked_period.enabled or locked_period.is_closed:
        raise AllocationError(_("El período contable de la fecha elegida está cerrado o deshabilitado."))
    locked_items = _lock_open_item_caches(*rows)
    if len(locked_items) != len(ids):
        raise AllocationError(_("La selección contiene partidas duplicadas o no elegibles."))
    candidates = list_settlement_candidates(
        company=company, party_type=party_type, party_id=party_id, application_currency=application_currency, at_date=at_date
    )
    plan = plan_open_item_settlement(candidates, requested, application_currency=application_currency)
    _validate_locked_settlement_balances(plan, locked_items)
    return plan


def list_cached_open_items(
    *,
    company: str | None = None,
    party_type: str | None = None,
    party_id: str | None = None,
    currency: str | None = None,
    session: Any = None,
) -> tuple[ARAPOpenItem, ...]:
    """Lista snapshots positivos de ``ARAPOpenItem`` para consultas rápidas.

    El cache no reemplaza ``list_open_items`` para auditoría; esta función es
    útil en pantallas que necesitan el saldo actual sin reconstruir el ledger.
    """
    db_session = session or database.session
    query = select(ARAPOpenItemModel).where(ARAPOpenItemModel.unallocated_amount > 0)
    if company is not None:
        query = query.where(ARAPOpenItemModel.company == company)
    if party_type is not None:
        query = query.where(ARAPOpenItemModel.party_type == party_type)
    if party_id is not None:
        query = query.where(ARAPOpenItemModel.party_id == party_id)
    if currency is not None:
        query = query.where(ARAPOpenItemModel.currency == currency)
    return tuple(ARAPOpenItem.from_model(model) for model in db_session.execute(query).scalars())


class AllocationPlanner:
    """Valida monedas, saldos e importes antes de ejecutar."""

    def __init__(self, resolver: OpenItemResolver) -> None:
        """Asocia el planificador a un resolver."""
        self.resolver = resolver

    def plan(
        self,
        source_amount: Decimal,
        source_currency: str,
        requests: Iterable[AllocationRequest],
        *,
        existing_keys: Mapping[str, str | None] | Iterable[str] = (),
    ) -> AllocationPlan:
        """Crea un plan sin mutar saldos y verifica el contenido de las claves existentes."""
        available = _decimal(source_amount)
        if available <= 0 or not source_currency:
            raise AllocationError(_("El efectivo y su moneda deben ser mayores que cero."))
        existing: Mapping[str, str | None] = (
            existing_keys if isinstance(existing_keys, Mapping) else {key: None for key in existing_keys}
        )
        lines: list[AllocationLine] = []
        replayed: list[AllocationLine] = []
        requested: dict[str, Decimal] = {}
        seen_keys: set[str] = set()
        consumed = Decimal("0")
        for request in requests:
            item = self.resolver.resolve(request.document_id)
            key = request.idempotency_key
            # #1144: una clave repetida dentro del mismo plan duplicaría el
            # importe planificado mientras el ejecutor procesa una sola línea.
            if key:
                if key in seen_keys:
                    raise AllocationIdempotencyError(_("La clave %(key)s está repetida en el mismo plan.") % {"key": key})
                seen_keys.add(key)
            amount = item.outstanding if request.amount is None else _decimal(request.amount)
            if amount <= 0:
                raise AllocationError(
                    _("El importe aplicado a %(document_id)s debe ser mayor que cero.") % {"document_id": item.document_id}
                )
            rate = self._rate(item.currency, source_currency, request.rate)
            from cacao_accounting.currency_precision import quantize_currency_amount

            source_line = quantize_currency_amount(amount * rate, source_currency)
            line = AllocationLine(
                document_id=item.document_id,
                document_type=item.document_type,
                document_currency=item.currency,
                source_currency=source_currency,
                document_amount=amount,
                source_amount=source_line,
                rate=rate,
                idempotency_key=key,
                open_item_id=item.open_item_id,
                economic_line_id=item.economic_line_id,
                company=item.company,
                party_type=item.party_type,
                party_id=item.party_id,
                account_id=item.account_id,
            )
            # #1836: una clave solo es repetición si coincide todo el contenido.
            if key and key in existing:
                self._validate_replay(key, line, existing[key])
                replayed.append(line)
                continue
            item_key = self.resolver._key(item)
            total = requested.get(item_key, Decimal("0")) + amount
            if total > item.outstanding:
                raise AllocationOverpaymentError(
                    _("La asignación excede el saldo de %(document_id)s.") % {"document_id": item.document_id}
                )
            requested[item_key] = total
            if consumed + source_line > available:
                raise AllocationOverpaymentError(_("Las asignaciones exceden el efectivo disponible."))
            consumed += source_line
            lines.append(line)
        return AllocationPlan(
            source_currency=source_currency,
            source_amount=available,
            lines=tuple(lines),
            replayed_lines=tuple(replayed),
        )

    @staticmethod
    def _validate_replay(key: str, line: AllocationLine, persisted: str | None) -> None:
        """Acepta solo repeticiones idénticas y rechaza contenido distinto (#1836)."""
        if persisted is None:
            raise AllocationIdempotencyError(
                _("La clave %(key)s no tiene contenido persistido para verificar.") % {"key": key}
            )
        if persisted != allocation_fingerprint(line):
            raise AllocationIdempotencyError(_("La clave %(key)s ya fue usada con otro contenido.") % {"key": key})

    @staticmethod
    def _rate(document_currency: str, source_currency: str, requested_rate: Decimal | None) -> Decimal:
        """Valida la tasa documento→origen."""
        if document_currency == source_currency:
            if requested_rate is not None and _decimal(requested_rate) != 1:
                raise AllocationCurrencyError(_("La tasa en la misma moneda debe ser 1."))
            return Decimal("1")
        if requested_rate is None or _decimal(requested_rate) <= 0:
            raise AllocationCurrencyError(_("Se requiere una tasa positiva entre monedas distintas."))
        return _decimal(requested_rate)


class AllocationExecutor:
    """Ejecuta planes con rollback e idempotencia por clave."""

    def __init__(self, resolver: OpenItemResolver) -> None:
        """Inicializa el ejecutor."""
        self.resolver = resolver
        # La memoria de idempotencia vive en el resolver para que dos
        # invocaciones de ``apply_allocation`` compartan la misma operación.
        self._applied = resolver._applied

    def execute(
        self,
        plan: AllocationPlan,
        *,
        persist: Callable[[AllocationLine], Any] | None = None,
        rollback: Callable[[], Any] | None = None,
    ) -> tuple[AllocationLine, ...]:
        """Aplica un plan y revierte el estado si la persistencia falla."""
        state = self.resolver.snapshot()
        applied = dict(self._applied)
        output: list[AllocationLine] = []
        try:
            for line in plan.lines:
                key = line.idempotency_key
                if key and key in self._applied:
                    if self._applied[key] != line:
                        raise AllocationIdempotencyError(_("La clave %(key)s ya fue usada con otro importe.") % {"key": key})
                    output.append(line)
                    continue
                self.resolver.consume(
                    line.document_id,
                    line.document_amount,
                    open_item_id=line.open_item_id,
                    economic_line_id=line.economic_line_id,
                    document_type=line.document_type,
                    currency=line.document_currency,
                    company=line.company,
                    party_type=line.party_type,
                    party_id=line.party_id,
                    account_id=line.account_id,
                )
                if persist is not None:
                    persist(line)
                if key:
                    self._applied[key] = line
                output.append(line)
        except Exception:
            self.resolver.restore(state)
            self._applied.clear()
            self._applied.update(applied)
            if rollback is not None:
                rollback()
            raise
        return tuple(output)


def plan_allocation(
    source_amount: Decimal,
    source_currency: str,
    requests: Iterable[AllocationRequest],
    *,
    resolver: OpenItemResolver,
    existing_keys: Mapping[str, str | None] | Iterable[str] = (),
) -> AllocationPlan:
    """Planea una asignación mediante la API estable del motor."""
    return AllocationPlanner(resolver).plan(source_amount, source_currency, requests, existing_keys=existing_keys)


def apply_allocation(
    plan: AllocationPlan,
    *,
    resolver: OpenItemResolver,
    persist: Callable[[AllocationLine], Any] | None = None,
    rollback: Callable[[], Any] | None = None,
) -> tuple[AllocationLine, ...]:
    """Aplica una asignación mediante la API estable del motor."""
    return AllocationExecutor(resolver).execute(plan, persist=persist, rollback=rollback)
