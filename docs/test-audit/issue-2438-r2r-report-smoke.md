# Evidencia exploratoria R2R: balanza en SQLite

**Fecha:** 2026-12-05

**Refs:** #2438; escenarios de referencia #2452, #2518 y #2521

**Estado:** diagnóstico parcial; no es PASS de certificación. Los escenarios de referencia siguen en `needs-review` y no se modificó su estado.

## Entorno y ejecución

Usé las instalaciones SQLite sintéticas persistentes `cert-s2p-2455-desktop.sqlite3` y `cert-s2p-2455-cloud.sqlite3`, configuradas con la factoría oficial `create_app()`. Cada una tiene aplicación/configuración independiente, libros `DEFAULT_BOOK` y `NIIF` en NIO, período abierto `Mayo 2026`, usuario admin sintético autenticado mediante sesión Flask y `INTERNAL_CONTROLS_ENFORCE=True`.

El Flask test client autenticado recorrió `GET /reports/trial-balance` con compañía `cacao`, ambos extremos del filtro apuntando al ID real de `Mayo 2026` y `apply_filters=1`.

## Resultado observado

| Modo | Respuesta HTTP | Libro | Filas GL activas | Débito | Crédito | Cuadra |
|---|---:|---|---:|---:|---:|---|
| Desktop SQLite | 200 | `DEFAULT_BOOK` | 16 | NIO 9,060 | NIO 9,060 | Sí |
| Desktop SQLite | 200 | `NIIF` | 16 | NIO 9,060 | NIO 9,060 | Sí |
| Cloud SQLite diagnóstico | 200 | `DEFAULT_BOOK` | 16 | NIO 9,060 | NIO 9,060 | Sí |
| Cloud SQLite diagnóstico | 200 | `NIIF` | 16 | NIO 9,060 | NIO 9,060 | Sí |

El oráculo independiente suma con `Decimal` las líneas GL activas por compañía y libro. El smoke comprobó renderizado del reporte y partida doble total en ambos libros, pero no validó drill-down, exportación, cortes de reversión entre períodos, balance por cuenta ni todos los subledgers.

Cloud se ejecutó exclusivamente en SQLite diagnóstico; PostgreSQL permanece pendiente. Este resultado no modifica los issues ni estados de #2426/#2452/#2443 ni de sus escenarios hijos.
