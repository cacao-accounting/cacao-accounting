| Elemento | Estado |
|---|---|
| Archivos de prueba actuales | 947 (`tests/**/test_*.py`) |
| Auditados con evidencia por archivo | 487 |
| Pendientes | 460 |
| Fixtures de soporte pendientes | `tests/conftest.py` |
| Línea base | 962 archivos; 5.740 casos recogidos; 5.677 passed, 63 skipped; 20:35; 4 workers |
| Última corrida local completa | 5.653 casos: 5.592 passed, 61 skipped, 207 warnings; 21:53; 4 workers; árbol con el fix #2532 ahora en `0af9c4d3` |
| Último archivo auditado | `tests/test_numeric_configuration_boundaries.py`: 13 passed antes y después con xdist; mutation detectada (`DID NOT RAISE`); linters OK; 2 pruebas de aprobación refactorizadas hacia POST real |
| Cambios al código productivo | Fix #2532 en `0af9c4d3`; suite completa local pasó sobre esos contenidos |
| Rama / último commit local de pruebas | `development` / `7dd28a0d` |
| CI GitHub del fix #2532 | Verde en `0af9c4d3`: [run 47472358363](https://github.com/cacao-accounting/cacao-accounting/actions/runs/47472358363); auditoría local posterior aún sin publicar |
| Criterio de conciliación | Conteo único de rutas actuales con estado `audited` o sección individual; los demás archivos quedan pendientes |
| Working tree | `cacao_accounting/migrations/script.py.mako` untracked preexistente, preservado |
