| Elemento | Estado |
|---|---|
| Archivos de prueba actuales | 944 (`tests/**/test_*.py`) |
| Auditados con evidencia por archivo | 547 |
| Pendientes | 397 |
| Fixtures de soporte pendientes | `tests/conftest.py` |
| Línea base | 962 archivos; 5.740 casos recogidos; 5.677 passed, 63 skipped; 20:35; 4 workers |
| Última corrida local completa | HEAD `f446bdf6`: 5.648 casos; 5.587 passed, 61 skipped, 201 warnings; 27:02; 4 workers; exit 0. Corresponde al archivo antes de agregar dos escenarios sin cambios productivos posteriores |
| Último archivo auditado | `tests/test_payment_reconciliation_replay_2347.py`: baseline 3, final 2; REFACTOR 2, REMOVE 1 replay duplicado; saldos económicos coherentes 75 NIO y conflicto por contenido distinto; 2 passed con xdist; mutación detectada; commit `dc3f7f5b`; Refs: #2347 #1836 |
| Cambios al código productivo | #2532 en `0af9c4d3`; #2438 en `025791e4`, `1ddc35bf` y `f446bdf6`; suite completa pasó en `f446bdf6` |
| Rama / último commit de pruebas | `development` / `dc3f7f5b` |
| CI GitHub | #2532 verde en `0af9c4d3`: [run 47472358363](https://github.com/cacao-accounting/cacao-accounting/actions/runs/47472358363); CI de `f446bdf6` no verificado ni publicado |
| Criterio de conciliación | Conteo único de rutas actuales con estado `audited` o sección individual; los demás archivos quedan pendientes |
| Working tree | Se preservan sin incluir `cacao_accounting/migrations/script.py.mako` y `review.md` (untracked preexistentes); también siguen sin staging cambios ajenos visibles en `cacao_accounting/internal_control_service.py` y `tests/test_payment_withholding_cancellation_1807.py` |
