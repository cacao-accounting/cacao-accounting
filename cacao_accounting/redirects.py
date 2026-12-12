# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

r"""Validación de destinos de redirección internos.

Un parámetro ``next`` controlado por el cliente no puede producir una
redirección abierta. Los navegadores normalizan la barra invertida como
separador y eliminan tabuladores y saltos de línea antes de interpretar la
URL, por lo que ``/\\evil.example`` o ``/<TAB>/evil.example`` terminan en el
host del atacante. La validación se concentra aquí para que el login y los
flujos operativos apliquen exactamente las mismas reglas.
"""

from __future__ import annotations

from urllib.parse import unquote, urlsplit


def _has_unsafe_character(value: str) -> bool:
    """Detecta barras invertidas y caracteres de control C0/C1.

    Los controles incluyen NUL, tabulador, salto de línea, retorno de carro,
    DEL y el rango C1. Los navegadores los eliminan o codifican durante el
    análisis de la URL, de modo que aceptarlos permite construir variantes
    ambiguas del destino.
    """
    return any(character == "\\" or ord(character) < 0x20 or 0x7F <= ord(character) <= 0x9F for character in value)


def safe_internal_redirect_path(target: str | None) -> str | None:
    r"""Devuelve una ruta interna segura o ``None`` si el destino no lo es.

    Solo se aceptan rutas absolutas del propio sitio (una única ``/`` inicial).
    Se rechazan rutas relativas a la autoridad (``//host``), esquemas, hosts,
    barras invertidas y caracteres de control, tanto en el valor recibido como
    en su forma decodificada.

    Args:
        target: Valor recibido en el parámetro ``next`` u otro equivalente.

    Returns:
        La ruta interna original, o ``None`` cuando el destino no es seguro.
    """
    if not target:
        return None
    value = str(target)
    for candidate in (value, unquote(value)):
        if not candidate.startswith("/") or candidate.startswith("//"):
            return None
        if _has_unsafe_character(candidate):
            return None
        parsed = urlsplit(candidate)
        if parsed.scheme or parsed.netloc:
            return None
    return value
