| Elemento | Estado |
|---|---|
| Archivos de prueba actuales | 948 (`tests/**/test_*.py`) |
| Auditados con evidencia por archivo | 581 |
| Pendientes | 367 (incluye 4 archivos nuevos del trabajo paralelo: `test_currency_precision_policy_2534.py`, `test_currency_rounding_multi_ledger_2534.py`, `test_purchase_service_invoice_flow_2438.py` y `test_r2r_journal_http_reports_2438.py`) |
| Fixtures de soporte pendientes | `tests/conftest.py` |
| Línea base | 962 archivos; 5.740 casos recogidos; 5.677 passed, 63 skipped; 20:35; 4 workers |
| Última corrida local completa | HEAD `f446bdf6`: 5.648 casos; 5.587 passed, 61 skipped, 201 warnings; 27:02; 4 workers; exit 0. Corresponde al archivo antes de agregar dos escenarios sin cambios productivos posteriores |
| Último archivo auditado | `tests/test_payment_reconciliation_negative_gain_loss_1403.py`: KEEP 2, ADD 1 recuperación tras rechazo; HTTP 409 sin evidencia parcial y aplicación completa posterior; 3 passed; mutación del guard detectada; seis linters OK; commit `67fd7e48`; Refs: #1403 |
| En progreso / decisión requerida | `tests/test_payment_target_allocation_contract.py`: baseline 3 passed; el caso de factura sin compañía contradice la expectativa de rechazo de fuentes sin compañía verificable en pruebas de alcance. Pendiente de resolver el contrato; no se modificó el archivo. |
| Cambios al código productivo | #2532 en `0af9c4d3`; #2438 en `025791e4`, `1ddc35bf` y `f446bdf6`; suite completa pasó en `f446bdf6` |
| Rama / último commit de auditoría | `development` / pendiente del commit de documentación |
| CI GitHub | #2532 verde en `0af9c4d3`: [run 47472358363](https://github.com/cacao-accounting/cacao-accounting/actions/runs/47472358363); CI de `77b87d9a` falló solo en desktop por `test_numeric_configuration_boundaries.py` (403 de la matriz Cloud); corregido en `5fb5df02` y pendiente de publicar |
| Criterio de conciliación | Inventario actual de `tests/**/test_*.py` (948) menos rutas con estado `audited` en `audit-details.md` (579), incluyendo los 4 archivos nuevos del trabajo paralelo; la lista íntegra de pendientes está en `docs/test-audit/test_pending.md` (369). Se retiraron 34 filas obsoletas que ya tenían auditoría registrada. |
| Working tree | Sin cambios rastreados ajenos a la auditoría; se preservan los untracked `cacao_accounting/migrations/script.py.mako` y `review.md`. |
