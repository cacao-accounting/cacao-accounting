# Contrato de instantes UTC

Cacao Accounting distingue dos conceptos que nunca deben mezclarse:

- **Instante**: un punto en el tiempo (creación, modificación, aprobación, expiración,
  auditoría). Se almacena en UTC y se presenta en la zona local del usuario.
- **Fecha civil o contable**: un día del calendario (`posting_date`, vencimientos,
  períodos fiscales). Se transmite como `YYYY-MM-DD` y **no** se convierte de zona.

## Almacenamiento

El tipo central `UTCDateTime` (`cacao_accounting/database/utc.py`) se usa en toda
columna de instante:

| Motor | Tipo físico | Representación |
| --- | --- | --- |
| PostgreSQL | `TIMESTAMP WITH TIME ZONE` | instante aware, microsegundos |
| MySQL | `DATETIME(6)` | UTC sin offset, microsegundos |
| SQLite | texto | UTC uniforme sin offset, seis dígitos fraccionarios |

Reglas de escritura y lectura:

- El código de dominio entrega `datetime` **aware**. Un valor naive se rechaza: no se
  infiere la zona del servidor.
- La conversión usa `astimezone(UTC)`; nunca `replace(tzinfo=UTC)`, que reinterpretaría
  la hora de otra zona.
- Al leer, un valor sin offset (SQLite/MySQL) se interpreta como UTC y se devuelve aware;
  un valor con offset se normaliza al mismo instante en UTC.
- Los defaults y `onupdate` usan el reloj de aplicación `utcnow()` (evaluado por
  operación), no el reloj del servidor de base de datos.

## Transporte y presentación

- APIs, MCP y JSON transmiten instantes ISO 8601 con UTC explícito (`Z` o `+00:00`).
- La interfaz muestra los instantes en la zona local del usuario mediante
  `local-time.js` y el macro Jinja `local_datetime`. Si existe una zona configurada
  (`__CACAO_TIMEZONE__`, como en #1514), se respeta; si no, se usa la del navegador.
- Los filtros de rango se expresan en hora local y se traducen a límites UTC antes de
  consultar; nunca se comparan cadenas localizadas.

## Auditoría

La cadena de auditoría conserva su canonicalización UTC y su `hash_version`. El
timestamp usado para calcular el hash es exactamente el recuperado de la base,
incluidos los microsegundos. Los registros históricos no se recalculan.
