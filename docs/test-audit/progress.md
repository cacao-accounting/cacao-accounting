| Elemento | Estado | Evidencia / siguiente acción |
|---|---|---|
| Archivos de pruebas actuales | 947 | `tests/**/test_*.py`; inventario contado al 2026-12-05 |
| Archivos auditados presentes | 946 | Registro detallado conservado en [audit-details.md](audit-details.md) |
| Archivos pendientes | 1 | Diferencia entre el inventario actual y las rutas auditadas presentes |
| Cambios de inventario desde la línea base | 17 eliminados, 2 agregados | 962 iniciales → 947 actuales |
| Último archivo conciliado | `tests/test_purchase_invoice_flow_posting_2438.py` | Auditado; controles Cloud activos; xdist 1 + lote 42 passed; mutation detectada; linters workflow pasan; Pylint global 9.59/10 (exit 28, avisos preexistentes); commit en curso |
| Siguiente archivo pendiente | `tests/test_purchase_invoice_traceability_display_2533.py` | Establecer baseline después de completar commit del anterior |
| Fixtures/configuración/helpers de prueba | Pendiente de inventario transversal | Incluye `tests/conftest.py` y configuración pytest |
| Rama / HEAD de código probado | `development` / `46d3cf76bc0995ea9960232959fc94ff2a19b975` | El commit de bitácora posterior es documentación solamente |
| HEAD local previo a esta actualización | `b9aa41d1` | No publicado; commit de auditoría #2438 pendiente |
| CI GitHub del estado local | No verificado | No se hizo push |
| Cambios al código productivo | Ninguno | Mutaciones temporales restauradas; árbol productivo limpio |
| Prueba global final en HEAD actual | Pendiente | `pytest -n auto` y worker-count alternativo |
| Validación MySQL/PostgreSQL | Matrices de base de datos pasaron | MySQL 8.4: 271 passed, 39 skipped; PostgreSQL 16: 296 passed, 14 skipped; ejecución serial |
| Fallo observado | MySQL con xdist compartiendo DB: 9 fallos | Corrida exploratoria no oficial; detalles en `audit-details.md` |
| Working tree | Solo `cacao_accounting/migrations/script.py.mako` untracked | Archivo preexistente preservado |
| Estado del objetivo | Activo | Continuar auditoría secuencial |
| Auditorías recientes | 7 archivos validados | Matching hydration/legacy; admin sesión, SMTP, tablas, password y CSRF. Commits en `audit-details.md` |
| Reejecución sin cambios | `tests/test_balance_confirmation_applied_notes_1547.py`: 7 passed (13.77 s) | Ya estaba auditado en el historial; no se editó ni se cuenta como nuevo trabajo |
