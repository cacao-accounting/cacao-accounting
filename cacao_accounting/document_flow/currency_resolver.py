# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Primitivas comunes para resolucion y validacion de moneda transaccional.

Refs: #758

El contrato de moneda exige que toda transaccion persistida tenga una
moneda transaccional explícita y que el posting rechace cualquier inferencia
silenciosa. Este modulo concentra la prelacion:

    1. Moneda del documento origen en Document Flow (heredada, no sustituible).
    2. Moneda seleccionada explícitamente por el usuario.
    3. Moneda funcional de la compañía.

Cuando existe un origen de Document Flow la moneda se hereda obligatoriamente;
el usuario no puede sustituirla y los origenes deben compartir moneda o la
operacion se rechaza antes de crear el documento derivado.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Sequence

from sqlalchemy import select

from cacao_accounting.database import Entity, ExchangeRate, database
from cacao_accounting.document_flow import DocumentFlowError
from cacao_accounting.i18n import _
from cacao_accounting.numbers import quantize_scale


@dataclass(frozen=True)
class ResolvedCurrency:
    """Resultado de la resolucion de moneda transaccional."""

    transaction_currency: str
    base_currency: str
    source: str  # source | user | company


class CurrencyResolverError(ValueError):
    """Error controlado al resolver una conversión monetaria."""


class MissingConversionRateError(CurrencyResolverError):
    """No existe una tasa aplicable al par y fecha solicitados."""


class InvalidConversionRateError(CurrencyResolverError):
    """La tasa encontrada no es positiva."""


class InvalidConversionDateError(CurrencyResolverError):
    """La fecha usada para buscar la tasa no es válida."""


def lookup_conversion_rate_details(origin: str, destination: str, at_date: Any) -> tuple[Decimal, date | None]:
    """Resuelve la tasa directa o inversa más reciente hasta la fecha indicada."""
    if isinstance(at_date, datetime):
        rate_date = at_date.date()
    elif isinstance(at_date, date):
        rate_date = at_date
    else:
        try:
            rate_date = date.fromisoformat(str(at_date))
        except (TypeError, ValueError) as exc:
            raise InvalidConversionDateError(_("La fecha de contabilización es inválida.")) from exc
    if origin == destination:
        return Decimal("1"), None

    def latest_rate(source: str, target: str) -> ExchangeRate | None:
        return (
            database.session.execute(
                select(ExchangeRate)
                .where(ExchangeRate.origin == source, ExchangeRate.destination == target, ExchangeRate.date <= rate_date)
                .order_by(ExchangeRate.date.desc())
                .with_for_update()
            )
            .scalars()
            .first()
        )

    direct = latest_rate(origin, destination)
    if direct is not None:
        value = Decimal(str(direct.rate))
        if value <= 0:
            raise InvalidConversionRateError(_("El tipo de cambio debe ser mayor que cero."))
        return value, direct.date
    inverse = latest_rate(destination, origin)
    if inverse is not None:
        value = Decimal(str(inverse.rate))
        if value <= 0:
            raise InvalidConversionRateError(_("El tipo de cambio debe ser mayor que cero."))
        # La tasa inversa se cuantiza a la escala de almacenamiento de las
        # tasas (9 decimales, ROUND_HALF_EVEN) en esta frontera: la división
        # decimal no es terminante y el valor crudo excede la escala de la
        # columna donde se persiste. La cuantización monetaria de los importes
        # sigue siendo responsabilidad del servicio de dominio.
        return quantize_scale(Decimal("1") / value, 9), inverse.date

    raise MissingConversionRateError(
        _("No existe tipo de cambio registrado para %(origin)s -> %(destination)s en la fecha %(at_date)s.")
        % {"origin": origin, "destination": destination, "at_date": rate_date}
    )


def resolve_conversion_rate(origin: str, destination: str, at_date: date) -> Decimal:
    """Resuelve la tasa del par monetario a la fecha indicada."""
    return lookup_conversion_rate_details(origin, destination, at_date)[0]


def convert_currency_amount(amount: Decimal, origin: str, destination: str, at_date: date) -> Decimal:
    """Convierte un importe sin redondear los cálculos intermedios."""
    rate = resolve_conversion_rate(origin, destination, at_date)
    return amount * rate


def convert_currency_amount_via_base(
    amount: Decimal,
    origin: str,
    destination: str,
    base_currency: str,
    at_date: date,
) -> Decimal:
    """Convierte un importe usando la moneda funcional como pivote.

    Se usa cuando las tasas están registradas contra la moneda funcional y no
    necesariamente contra el par origen/destino. No redondea el resultado.
    """
    if not base_currency:
        raise MissingConversionRateError(_("La compañía requiere una moneda funcional configurada."))
    if origin == destination:
        return amount
    origin_rate = resolve_conversion_rate(origin, base_currency, at_date)
    destination_rate = resolve_conversion_rate(destination, base_currency, at_date)
    return amount * origin_rate / destination_rate


def company_functional_currency(company: str | None) -> str | None:
    """Devuelve la moneda funcional vigente de la compañía o ``None``.

    No aplica fallback; devuelve ``None`` cuando la compañía no existe o no
    tiene moneda funcional configurada. Los consumidores deben tratar el
    resultado como dato y nunca como inferencia.
    """
    if not company:
        return None
    entity = database.session.execute(database.select(Entity).filter_by(code=company)).scalars().first()
    if entity is None:
        return None
    return str(entity.currency) if entity.currency else None


def _require_explicit_currency(code: str | None, *, context: str) -> str:
    """Falla si la moneda es vacia o no es una cadena valida."""
    if not code or not isinstance(code, str) or not code.strip():
        raise DocumentFlowError(
            _("La %(context)s requiere una moneda transaccional explícita antes de persistirse.") % {"context": context},
            400,
        )
    return code.strip()


def source_transaction_currencies(sources: Sequence[Any] | None) -> list[str]:
    """Devuelve la lista de monedas transaccionales explícitas de cada origen.

    Un origen sin ``transaction_currency`` falla explícitamente; nunca se
    infiere desde la compañía para preservar la regla de no-inferencia.
    """
    if not sources:
        return []
    currencies: list[str] = []
    for source in sources:
        currency = getattr(source, "transaction_currency", None)
        if not currency:
            raise DocumentFlowError(
                _("El documento origen no tiene moneda transaccional explícita; no se permite inferirla desde la compañía."),
                400,
            )
        currencies.append(str(currency))
    return currencies


def validate_flow_currency_homogeneity(sources: Sequence[Any] | None) -> str | None:
    """Valida que todos los origenes compartan la misma moneda transaccional.

    Devuelve la moneda comun cuando existe o ``None`` cuando no hay origenes.
    Lanza ``DocumentFlowError`` cuando los origenes existen pero mezclan
    monedas o cuando alguno carece de ``transaction_currency`` explícita.
    """
    if not sources:
        return None
    currencies = source_transaction_currencies(sources)
    first = currencies[0]
    for index, currency in enumerate(currencies[1:], start=1):
        if currency != first:
            raise DocumentFlowError(
                _(
                    "Los documentos origen usan monedas distintas "
                    "({0} vs {1} en el origen #{2}); "
                    "no se permite crear el documento derivado."
                ).format(first, currency, index + 1),
                400,
            )
    return first


def resolve_transaction_currency(
    *,
    company: str | None,
    user_selection: str | None = None,
    sources: Sequence[Any] | None = None,
    context: str = "documento",
) -> ResolvedCurrency:
    """Resuelve la moneda transaccional segun la prelacion del contrato.

    Reglas:

    - Si hay origenes de Document Flow se exige moneda homogenea explícita;
      el usuario no puede sustituirla.
    - Si no hay origenes y el usuario eligio moneda, gana la eleccion.
    - Si no hay eleccion del usuario, se usa la moneda funcional de la compañía.

    El resultado siempre incluye ``transaction_currency`` y ``base_currency``
    explícitas; la funcion nunca devuelve valores nulos en presencia de
    compañía configurada.
    """
    base_currency = company_functional_currency(company)
    if not base_currency:
        raise DocumentFlowError(
            _("La compañía %(company)r requiere una moneda funcional configurada antes de crear %(context)s.")
            % {"company": company, "context": context},
            400,
        )

    if sources:
        inherited = validate_flow_currency_homogeneity(sources)
        if inherited and user_selection and user_selection != inherited:
            raise DocumentFlowError(
                (
                    _(
                        "La moneda del %(context)s no puede diferir de la heredada por Document Flow "
                        "(%(inherited)r vs %(user_selection)r)."
                    )
                    % {"context": context, "inherited": inherited, "user_selection": user_selection}
                ),
                400,
            )
        return ResolvedCurrency(
            transaction_currency=_require_explicit_currency(inherited, context=context),
            base_currency=base_currency,
            source="source",
        )

    if user_selection:
        return ResolvedCurrency(
            transaction_currency=_require_explicit_currency(user_selection, context=context),
            base_currency=base_currency,
            source="user",
        )

    return ResolvedCurrency(
        transaction_currency=_require_explicit_currency(base_currency, context=context),
        base_currency=base_currency,
        source="company",
    )


def assert_currency_explicit(
    document: Any | None,
    *,
    field: str = "transaction_currency",
    context: str = "documento",
) -> str:
    """Asegura que un documento persistido tenga la moneda transaccional.

    A diferencia de ``resolve_transaction_currency`` esta funcion no infiere;
    un documento guardado sin moneda se considera invalido y se rechaza con
    ``DocumentFlowError``. Pensada para validacion al transicionar de borrador
    a aprobado.
    """
    if document is None:
        raise DocumentFlowError(_("%(context)s no encontrado.") % {"context": context.capitalize()}, 404)
    value = getattr(document, field, None)
    if not value or not isinstance(value, str) or not value.strip():
        raise DocumentFlowError(
            _("El %(context)s requiere una %(field)s explícita antes de contabilizarse.")
            % {"context": context, "field": field},
            400,
        )
    return value.strip()


def assert_base_currency_snapshot(
    document: Any | None,
    *,
    company: str | None,
    context: str = "documento",
) -> str:
    """Asegura que el documento tenga snapshot de ``base_currency`` consistente.

    El snapshot se persiste al crear el borrador y debe coincidir con la moneda
    funcional vigente de la compañía. Si difiere, el documento requiere
    revalidación; en caso de no existir, se rechaza.
    """
    if document is None:
        raise DocumentFlowError(_("%(context)s no encontrado.") % {"context": context.capitalize()}, 404)
    expected = company_functional_currency(company)
    if not expected:
        raise DocumentFlowError(
            _("La compañía %(company)r requiere una moneda funcional configurada.") % {"company": company},
            400,
        )
    snapshot = getattr(document, "base_currency", None)
    if not snapshot or not isinstance(snapshot, str) or not snapshot.strip():
        raise DocumentFlowError(
            _("El %(context)s requiere un snapshot de base_currency explicito antes de contabilizarse.")
            % {"context": context},
            400,
        )
    if snapshot != expected:
        raise DocumentFlowError(
            (
                _(
                    "El snapshot de base_currency del %(context)s (%(snapshot)r) no coincide con la "
                    "moneda funcional vigente (%(expected)r); el documento requiere revalidación."
                )
                % {"context": context, "snapshot": snapshot, "expected": expected}
            ),
            400,
        )
    return expected


__all__ = [
    "ResolvedCurrency",
    "CurrencyResolverError",
    "InvalidConversionDateError",
    "InvalidConversionRateError",
    "MissingConversionRateError",
    "assert_base_currency_snapshot",
    "assert_currency_explicit",
    "company_functional_currency",
    "convert_currency_amount",
    "convert_currency_amount_via_base",
    "lookup_conversion_rate_details",
    "resolve_conversion_rate",
    "resolve_transaction_currency",
    "source_transaction_currencies",
    "validate_flow_currency_homogeneity",
]
