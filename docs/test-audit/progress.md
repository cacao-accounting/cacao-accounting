| Elemento | Estado |
|---|---|
| Archivos de prueba actuales | 945 (`tests/**/test_*.py`) |
| Auditados con evidencia por archivo | 525 |
| Pendientes | 420 |
| Fixtures de soporte pendientes | `tests/conftest.py` |
| Línea base | 962 archivos; 5.740 casos recogidos; 5.677 passed, 63 skipped; 20:35; 4 workers |
| Última corrida local completa | 5.653 casos: 5.592 passed, 61 skipped, 207 warnings; 21:53; 4 workers; árbol con el fix #2532 ahora en `0af9c4d3` |
| Último archivo auditado | `tests/test_party_tax_template_1297.py`: 2 pasaron antes y después con xdist; ahora comprueba en facturas persistidas la herencia de plantilla del tercero para compras/ventas y la precedencia explícita; seis checks OK; commit `525f22ce`; Refs: #1297 #1059 |
| Cambios al código productivo | Fix #2532 en `0af9c4d3`; suite completa local pasó sobre esos contenidos |
| Rama / último commit local de pruebas | `development` / `525f22ce` |
| CI GitHub del fix #2532 | Verde en `0af9c4d3`: [run 47472358363](https://github.com/cacao-accounting/cacao-accounting/actions/runs/47472358363); auditoría local posterior aún sin publicar |
| Criterio de conciliación | Conteo único de rutas actuales con estado `audited` o sección individual; los demás archivos quedan pendientes |
| Working tree | Fuera de este archivo: modificaciones pendientes en `cacao_accounting/internal_control_service.py` y `tests/test_purchase_invoice_flow_posting_2438.py`, no incluidas en los commits de auditoría; `cacao_accounting/migrations/script.py.mako` sigue untracked preexistente y preservado |
