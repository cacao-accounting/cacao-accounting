# Asiento multilibro y balanza R2R — #2438

**Fecha:** 2026-12-05  
**Motores:** SQLite Desktop, SQLite Cloud diagnóstico y PostgreSQL 16 aislado.  
**Evidencia:** `tests/test_r2r_journal_http_reports_2438.py`.

La regresión crea un diario balanceado de NIO 100 en los libros activos,
verifica las piernas y el balance GL por libro, consulta por HTTP la balanza de
cada libro y confirma sus valores de débito/crédito. Luego cierra el período y
comprueba que un nuevo asiento se rechaza sin crear filas GL.

Resultado conjunto con PostgreSQL habilitado: **3 passed** (Desktop SQLite,
Cloud SQLite y PostgreSQL Cloud); la corrida SQLite independiente: **2 passed,
1 skipped**. Black, Ruff, Flake8, mypy (263 archivos), Pylint errors-only,
pydocstyle, complexipy (máximo 20) y `git diff --check` pasaron.

Esta regresión prueba composición de diario y consulta de balanza para un
escenario representativo; no cubre todos los reportes financieros ni todos los
ciclos de R2R.

Commit: `1de08457` (`test: valida diario y balanza por libro`).

Refs: #2438
