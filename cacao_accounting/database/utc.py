# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes
"""Contrato único de instantes UTC para las columnas fecha-hora.

La base de datos almacena instantes en UTC y la interfaz los muestra en la
zona local del usuario. Este módulo centraliza el tipo SQLAlchemy, el reloj de
aplicación y la normalización, de modo que SQLite, PostgreSQL y MySQL
compartan la misma semántica:

* Al escribir se exige un ``datetime`` aware; uno naive se rechaza porque no
  representa un instante inequívoco.
* Antes de persistir se convierte con ``astimezone(UTC)`` (nunca
  ``replace(tzinfo=UTC)``, que reinterpretaría la hora de otra zona).
* Al leer, un valor sin offset (SQLite y MySQL guardan UTC sin zona) se
  interpreta como UTC; un valor con offset se normaliza a UTC.

Las fechas civiles o contables (``Date``, ``posting_date``, períodos) no usan
este tipo: una fecha civil no es un instante y no debe convertirse de zona.
"""

# ---------------------------------------------------------------------------------------
# Libreria estandar
# ---------------------------------------------------------------------------------------
from datetime import datetime, timezone
from typing import Any, Optional

# ---------------------------------------------------------------------------------------
# Librerias de terceros
# ---------------------------------------------------------------------------------------
from sqlalchemy import DateTime
from sqlalchemy.dialects.mysql import DATETIME as MySQLDateTime
from sqlalchemy.types import TypeDecorator


def utcnow() -> datetime:
    """Devuelve el instante UTC actual, con microsegundos y zona explícita.

    Es el único reloj de aplicación para defaults, ``onupdate`` y eventos que
    participan en hashes o en ordenamientos. Se evalúa por operación, no al
    importar el módulo.
    """
    return datetime.now(timezone.utc)


def as_utc(value: datetime) -> datetime:
    """Convierte un instante aware a UTC.

    Rechaza ``datetime`` naive: inferir la zona del servidor produciría un
    instante distinto según el entorno.
    """
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Se requiere un datetime con zona horaria explícita para un instante UTC.")
    return value.astimezone(timezone.utc)


def ensure_utc(value: Optional[datetime]) -> Optional[datetime]:
    """Normaliza un valor leído de la base a UTC aware.

    SQLite y MySQL almacenan UTC sin offset: un valor naive se interpreta como
    UTC. Un valor aware se convierte al mismo instante en UTC.
    """
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


class UTCDateTime(TypeDecorator):
    """Tipo de instante UTC portable entre SQLite, PostgreSQL y MySQL.

    PostgreSQL conserva ``TIMESTAMP WITH TIME ZONE``; MySQL usa
    ``DATETIME(6)`` para no perder microsegundos y SQLite guarda el texto UTC
    uniforme con seis dígitos fraccionarios. La escritura y la lectura se
    normalizan a UTC en todos los motores.
    """

    impl = DateTime(timezone=True)
    cache_ok = True

    def load_dialect_impl(self, dialect: Any) -> Any:
        """Usa DATETIME(6) en MySQL y timestamp con zona en el resto."""
        if dialect.name == "mysql":
            return dialect.type_descriptor(MySQLDateTime(fsp=6))
        return dialect.type_descriptor(DateTime(timezone=True))

    def process_bind_param(self, value: Any, dialect: Any) -> Any:
        """Valida el instante de dominio y lo convierte a UTC antes de persistir."""
        if value is None:
            return None
        if isinstance(value, str):
            texto = value[:-1] + "+00:00" if value.endswith("Z") else value
            try:
                value = datetime.fromisoformat(texto)
            except ValueError as error:
                raise ValueError(f"Valor de instante no reconocido: {value!r}") from error
        if not isinstance(value, datetime):
            raise TypeError(f"Tipo no admitido para un instante: {type(value).__name__}")
        instante = as_utc(value)
        if dialect.name in {"sqlite", "mysql"}:
            # Ambos motores almacenan UTC sin offset; se repone al leer.
            return instante.replace(tzinfo=None)
        return instante

    def process_result_value(self, value: Any, dialect: Any) -> Any:
        """Devuelve siempre un datetime aware en UTC.

        Un texto ISO (escritura externa o dato heredado) se interpreta como
        instante: con offset se respeta; sin offset se asume UTC, igual que
        SQLite y MySQL almacenan las columnas.
        """
        del dialect
        if value is None:
            return None
        if isinstance(value, str):
            texto = value[:-1] + "+00:00" if value.endswith("Z") else value
            try:
                value = datetime.fromisoformat(texto)
            except ValueError as error:
                raise ValueError(f"Valor de instante no reconocido: {value!r}") from error
        if not isinstance(value, datetime):
            raise ValueError(f"Tipo no admitido para un instante: {type(value).__name__}")
        return ensure_utc(value)
