# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Coerción y validación de números decimales en fronteras de entrada."""

from __future__ import annotations

from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from typing import Any

from cacao_accounting.i18n import _

#: Precisión monetaria máxima configurable por moneda.
MAX_CURRENCY_DECIMALS = 8


def money_quantum(currency_decimals: int) -> Decimal:
    """Return the smallest monetary unit configured for a currency.

    The quantum is determined by ``Currency.decimals``. It never depends on
    the source amount's textual precision or on a global minimum scale.
    """
    if (
        isinstance(currency_decimals, bool)
        or not isinstance(currency_decimals, int)
        or not 0 <= currency_decimals <= MAX_CURRENCY_DECIMALS
    ):
        raise ValueError(f"currency_decimals must be between 0 and {MAX_CURRENCY_DECIMALS}")
    return Decimal(1).scaleb(-currency_decimals)


def quantize_money(amount: Decimal, currency_decimals: int) -> Decimal:
    """Quantize a final monetary amount using its destination currency.

    El modo es explícito para que un ``localcontext`` accidental no cambie
    cifras contables de forma silenciosa.
    """
    return amount.quantize(money_quantum(currency_decimals), rounding=ROUND_HALF_EVEN)


def quantize_scale(amount: Decimal, scale: int) -> Decimal:
    """Cuantiza al contrato de una columna ``Numeric(p, s)`` con modo explícito.

    Se usa únicamente en fronteras que ya decidieron almacenar con esa escala;
    no sustituye la cuantización monetaria del servicio de dominio.
    """
    if isinstance(scale, bool) or not isinstance(scale, int) or scale < 0:
        raise ValueError("scale must be a non-negative integer")
    return amount.quantize(Decimal(1).scaleb(-scale), rounding=ROUND_HALF_EVEN)


#: Escala de almacenamiento de las columnas de tasa de cambio ``Numeric(20, 9)``.
EXCHANGE_RATE_SCALE = 9

#: Escala de las columnas derivadas ``base_rate`` de línea ``Numeric(24, 8)``.
BASE_RATE_SCALE = 8


def quantize_base_rate(rate: Decimal) -> Decimal:
    """Cuantiza una tasa efectiva al contrato de las columnas ``base_rate``.

    Las tasas de cambio se almacenan con ``EXCHANGE_RATE_SCALE`` decimales,
    pero las columnas derivadas ``base_rate`` de las líneas de documentos usan
    ``Numeric(24, 8)``. Los importes base se calculan con la tasa exacta; solo
    el valor persistido se ajusta a la escala de su columna.
    """
    return quantize_scale(coerce_decimal(rate, "tasa_base"), BASE_RATE_SCALE)


def quantize_exchange_rate(rate: Decimal) -> Decimal:
    """Cuantiza una tasa al contrato de almacenamiento ``Numeric(20, 9)``.

    Es la única frontera de cuantización de tasas: los cálculos intermedios
    conservan la tasa exacta y solo el valor que se persiste se ajusta a la
    escala de la columna. Una tasa que se colapsa a cero no es representable y
    se rechaza en lugar de sustituirse por 1.
    """
    value = coerce_decimal(rate, "tipo_cambio")
    if value == 0:
        raise ValueError("La tasa de cambio no puede ser cero.")
    quantized = quantize_scale(value, EXCHANGE_RATE_SCALE)
    if quantized == 0:
        raise ValueError(f"La tasa de cambio {value} no es representable con escala {EXCHANGE_RATE_SCALE}.")
    return quantized


def format_decimal_plain(value: Decimal) -> str:
    """Presenta un decimal sin notaci\u00f3n cient\u00edfica ni ceros fraccionarios finales."""
    if value.is_zero():
        return "0"
    formatted = format(value, "f")
    if "." not in formatted:
        return formatted
    return formatted.rstrip("0").rstrip(".")


def coerce_decimal(
    value: Any,
    field_name: str,
    *,
    positive: bool = False,
    non_negative: bool = False,
    max_fractional_digits: int | None = None,
) -> Decimal:
    """Convierte una entrada a ``Decimal`` y aplica restricciones declaradas por campo.

    No se impone signo si el caller no lo solicita: descuentos, reversas y
    ajustes pueden tener convenciones distintas según su flujo contable.
    """
    if positive and non_negative:
        raise ValueError("positive and non_negative cannot both be enabled")
    if max_fractional_digits is not None and max_fractional_digits < 0:
        raise ValueError("max_fractional_digits must be non-negative")
    try:
        number = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(_("El campo %(field)s debe ser un número válido.") % {"field": field_name}) from exc
    if not number.is_finite():
        raise ValueError(_("El campo %(field)s debe ser un número finito.") % {"field": field_name})
    if positive and number <= 0:
        raise ValueError(_("El campo %(field)s debe ser mayor que cero.") % {"field": field_name})
    if non_negative and number < 0:
        raise ValueError(_("El campo %(field)s no puede ser negativo.") % {"field": field_name})
    if max_fractional_digits is not None and _fractional_digits(number) > max_fractional_digits:
        raise ValueError(
            _("El campo %(field)s admite como máximo %(digits)s decimales.")
            % {"field": field_name, "digits": max_fractional_digits}
        )
    return number


def coerce_boolean(value: Any, field_name: str) -> bool:
    """Convierte un booleano o su representación textual aceptada.

    Acepta ``True``/``False`` nativos y las formas textuales inequívocas
    (``true``/``false``, ``1``/``0``, ``yes``/``no``, ``si``/``sí``,
    ``on``/``off``). Un valor desconocido es un error de validación en vez
    de asumirse verdadero.
    """
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    normalized = str(value).strip().lower()
    if normalized in {"true", "1", "yes", "si", "sí", "on"}:
        return True
    if normalized in {"false", "0", "no", "off", ""}:
        return False
    raise ValueError(_("El campo %(field)s debe ser un valor booleano válido.") % {"field": field_name})


def _fractional_digits(number: Decimal) -> int:
    """Cuenta los decimales significativos sin redondear ni alterar el valor."""
    digits = number.as_tuple().digits
    exponent = number.as_tuple().exponent
    if not isinstance(exponent, int) or exponent >= 0:
        return 0
    trailing_zeros = 0
    for digit in reversed(digits):
        if digit != 0:
            break
        trailing_zeros += 1
    return max(0, -exponent - trailing_zeros)
