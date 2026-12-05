| Elemento | Estado |
|---|---|
| Archivos de prueba actuales | 947 (`tests/**/test_*.py`) |
| Auditados con evidencia por archivo | 478 |
| Pendientes | 469 |
| Fixtures de soporte pendientes | `tests/conftest.py` |
| Línea base | 962 archivos; 5.740 casos recogidos; 5.677 passed, 63 skipped; 20:35; 4 workers |
| Última corrida local completa | 5.653 casos: 5.592 passed, 61 skipped, 207 warnings; 21:53; 4 workers; árbol con el fix #2532 ahora en `0af9c4d3` |
| Validaciones recientes | `test_monthly_close_recurring_replay_1816.py`: 5 passed; `test_multicurrency_proforma_corrector.py`: 3 passed; seis linters OK en ambos |
| Cambios al código productivo | Fix #2532 en `0af9c4d3`; suite completa local pasó sobre esos contenidos |
| Rama / último commit local de pruebas | `development` / `66ce4d18` |
| CI GitHub del fix #2532 | En ejecución: [run 47472358363](https://github.com/cacao-accounting/cacao-accounting/actions/runs/47472358363) |
| Criterio de conciliación | Conteo único de rutas actuales con estado `audited` o sección individual; los demás archivos quedan pendientes |
| Working tree | `cacao_accounting/migrations/script.py.mako` untracked preexistente, preservado |
