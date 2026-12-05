| Elemento | Estado |
|---|---|
| Archivos de prueba actuales | 944 (`tests/**/test_*.py`) |
| Auditados con evidencia por archivo | 544 |
| Pendientes | 400 |
| Fixtures de soporte pendientes | `tests/conftest.py` |
| Línea base | 962 archivos; 5.740 casos recogidos; 5.677 passed, 63 skipped; 20:35; 4 workers |
| Última corrida local completa | HEAD `f446bdf6`: 5.648 casos; 5.587 passed, 61 skipped, 201 warnings; 27:02; 4 workers; exit 0. Corresponde al archivo antes de agregar dos escenarios sin cambios productivos posteriores |
| Último archivo auditado | `tests/test_payment_posting_lock_concurrency.py`: REFACTOR 1; `sleep` reemplazado por señal del intento SQL de lock; fixture con moneda y tasa requeridas, error de posting ya no se oculta. PostgreSQL final 1 passed (26.31 s), modo local 1 skip por requisito DB real; seis linters OK; commit `80ed1b76`; Refs: #2306 |
| En progreso / decisión requerida | `tests/test_payment_target_allocation_contract.py`: baseline 3 passed; el caso de factura sin compañía contradice la expectativa de rechazo de fuentes sin compañía verificable en pruebas de alcance. Pendiente de resolver el contrato; no se modificó el archivo. |
| Cambios al código productivo | #2532 en `0af9c4d3`; #2438 en `025791e4`, `1ddc35bf` y `f446bdf6`; suite completa pasó en `f446bdf6` |
| Rama / último commit de auditoría | `development` / pendiente del commit de documentación |
| CI GitHub | #2532 verde en `0af9c4d3`: [run 47472358363](https://github.com/cacao-accounting/cacao-accounting/actions/runs/47472358363); CI de `f446bdf6` no verificado ni publicado |
| Criterio de conciliación | Inventario actual de `tests/**/test_*.py` menos rutas con estado `audited` o sección individual documentada; la lista íntegra está en `docs/test-audit/test_pending.md` |
| Working tree | Sin cambios rastreados ajenos a la auditoría; se preservan los untracked `cacao_accounting/migrations/script.py.mako` y `review.md`. |
