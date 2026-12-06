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
from decimal import Decimal, InvalidOperation
import hashlib
from typing import Any, Callable, Iterable

from sqlalchemy import func, select

from cacao_accounting.database import (
    ARAPLedgerEntry,
    ARAPOpenItem as ARAPOpenItemModel,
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
    query = select(
        ARAPLedgerEntry.document_id,
        ARAPLedgerEntry.document_type,
        ARAPLedgerEntry.currency,
        ARAPLedgerEntry.company,
        ARAPLedgerEntry.party_type,
        ARAPLedgerEntry.party_id,
        ARAPLedgerEntry.ledger_type,
        ARAPLedgerEntry.economic_line_id,
        func.sum(ARAPLedgerEntry.document_amount).label("outstanding"),
        func.max(ARAPLedgerEntry.posting_date).label("posting_date"),
        func.max(ARAPLedgerEntry.document_no).label("document_no"),
        select(func.max(ARAPOpenItemModel.line_number))
        .where(
            ARAPOpenItemModel.document_type == ARAPLedgerEntry.document_type,
            ARAPOpenItemModel.document_id == ARAPLedgerEntry.document_id,
            ARAPOpenItemModel.economic_line_id == ARAPLedgerEntry.economic_line_id,
        )
        .correlate(ARAPLedgerEntry)
        .scalar_subquery()
        .label("line_number"),
    ).group_by(
        ARAPLedgerEntry.document_id,
        ARAPLedgerEntry.document_type,
        ARAPLedgerEntry.currency,
        ARAPLedgerEntry.company,
        ARAPLedgerEntry.party_type,
        ARAPLedgerEntry.party_id,
        ARAPLedgerEntry.ledger_type,
        ARAPLedgerEntry.economic_line_id,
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
