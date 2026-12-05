# Nota de crédito comercial AP en PostgreSQL — #2438

**Fecha:** 2026-12-05  
**Motor:** PostgreSQL 16 en Podman, esquema aislado temporal.  
**Evidencia:** `tests/test_purchase_credit_note_cancellation.py`.

La regresión crea una factura de proveedor y dos notas comerciales referidas a
ella, las contabiliza mediante el servicio autorizado, cancela la primera en su
fecha contable y luego confirma que la capacidad liberada permite registrar la
segunda. Verifica que la asignación pase a `cancelled`, se conserven las filas
GL y AP originales junto con sus contrapartidas, que el saldo de la nota
cancelada cierre en cero y que el GL reversor balancee por libro.

Resultado: SQLite **1 passed** (la variante PostgreSQL se omite en esa corrida);
PostgreSQL habilitado **2 passed** (SQLite y PostgreSQL). Black, Ruff, Flake8,
mypy (263 archivos), Pylint errors-only, pydocstyle, complexipy (máximo 20) y
`git diff --check` pasaron.

No se detectó discrepancia de motor en esta cancelación de nota de crédito
comercial AP. Esta prueba usa servicios de posting/cancelación para aislar el
contrato financiero; no es un ciclo HTTP de compras completo ni cubre notas AR.

Commit de regresión: `dc8abf72` (`test: valida cancelación de nota AP en PostgreSQL`).

Refs: #2438
