| Elemento | Estado |
|---|---|
| Archivos de prueba actuales | 944 (`tests/**/test_*.py`) |
| Auditados con evidencia por archivo | 574 |
| Pendientes | 370 |
| Fixtures de soporte pendientes | `tests/conftest.py` |
| Línea base | 962 archivos; 5.740 casos recogidos; 5.677 passed, 63 skipped; 20:35; 4 workers |
| Última corrida local completa | HEAD `f446bdf6`: 5.648 casos; 5.587 passed, 61 skipped, 201 warnings; 27:02; 4 workers; exit 0. Corresponde al archivo antes de agregar dos escenarios sin cambios productivos posteriores |
| Último archivo auditado | `tests/test_petty_cash_fund_scope.py`: KEEP 10 contratos de alcance por compañía (rutas, precarga, cancelación y servicio); fortalece controles positivos para evitar fuga ajena y duplicados. Baseline 10 passed (20.72 s), final 10 passed (22.89 s) con xdist; seis linters OK; advertencias JWT preexistentes; commit `8aa566c9`; Refs: #1322/#2303 |
| En progreso / decisión requerida | `tests/test_payment_target_allocation_contract.py`: baseline 3 passed; el caso de factura sin compañía contradice la expectativa de rechazo de fuentes sin compañía verificable en pruebas de alcance. Pendiente de resolver el contrato; no se modificó el archivo. |
| Cambios al código productivo | #2532 en `0af9c4d3`; #2438 en `025791e4`, `1ddc35bf` y `f446bdf6`; suite completa pasó en `f446bdf6` |
| Rama / último commit de auditoría | `development` / `8aa566c9` |
| CI GitHub | #2532 verde en `0af9c4d3`: [run 47472358363](https://github.com/cacao-accounting/cacao-accounting/actions/runs/47472358363); CI de `f446bdf6` no verificado ni publicado |
| Criterio de conciliación | Conteo único de rutas actuales con estado `audited` o sección individual; los demás archivos quedan pendientes |
| Working tree | Sin cambios rastreados ajenos a la auditoría; se preservan los untracked `cacao_accounting/migrations/script.py.mako` y `review.md`. |
