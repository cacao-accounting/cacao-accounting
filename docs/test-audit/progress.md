| Elemento | Estado |
|---|---|
| Archivos de prueba actuales | 957 (`tests/**/test_*.py`) |
| Auditados con evidencia por archivo | 770 |
| Pendientes | 187 (incluye 13 archivos del trabajo paralelo: `test_ar_credit_note_http_2438.py`, `test_ctm_transfer_reconciliation_2438.py`, `test_currency_precision_policy_2534.py`, `test_currency_rounding_multi_ledger_2534.py`, `test_i2f_uom_transfer_http_2438.py`, `test_inventory_return_cost_precision_2534.py`, `test_journal_currency_rounding_2534.py`, `test_o2c_http_lifecycle_2438.py`, `test_payment_discount_precision_2534.py`, `test_purchase_invoice_two_way_auto_2438.py`, `test_purchase_service_invoice_flow_2438.py`, `test_r2r_journal_http_reports_2438.py` y `test_sales_currency_rounding_2534.py`) |
| Fixtures de soporte pendientes | `tests/conftest.py` |
| Línea base | 962 archivos; 5.740 casos recogidos; 5.677 passed, 63 skipped; 20:35; 4 workers |
| Última corrida local completa | HEAD `f446bdf6`: 5.648 casos; 5.587 passed, 61 skipped, 201 warnings; 27:02; 4 workers; exit 0. Corresponde al archivo antes de agregar dos escenarios sin cambios productivos posteriores |
| Último archivo auditado | `tests/test_sales_catalog_price_currency.py`: KEEP 10; conversión y precisión de precios; 10 passed; sin cambios; seis linters OK; Refs: #2107 |
| Motores externos locales | PostgreSQL 16.16 y MySQL 8.4 en podman (`cacao-audit-postgres`, `cacao-audit-mysql`) con `CHECK_DATABASE=true`. Primeras corridas completas: PG 296 passed + 15 skipped + 1 fallo, MySQL 271 passed + 40 skipped + 1 fallo. Ambos fallos corregidos (`dcbfbf08`, `956664e6`) y reejecutados en verde; el caso de cadena global de auditoría requiere ejecución secuencial en PG compartido |
| Cambios al código productivo | #2532 en `0af9c4d3`; #2438 en `025791e4`, `1ddc35bf` y `f446bdf6`; #1657 en `dcbfbf08` (lecturas `FOR UPDATE` en anulación MySQL); suite completa pasó en `f446bdf6` |
| Rama / último commit de auditoría | `development` / pendiente del commit de documentación |
| CI GitHub | #2532 verde en `0af9c4d3`: [run 47472358363](https://github.com/cacao-accounting/cacao-accounting/actions/runs/47472358363); CI de `77b87d9a` falló solo en desktop por `test_numeric_configuration_boundaries.py` (403 de la matriz Cloud); corregido en `5fb5df02`; los commits de auditoría se publican en `origin/development` conforme avanzan y la corrida final se verificará al cerrar los pendientes |
| Criterio de conciliación | Inventario actual de `tests/**/test_*.py` (957) menos rutas con estado `audited` en `audit-details.md` (770), incluyendo los 13 archivos del trabajo paralelo; la lista íntegra de pendientes está en `docs/test-audit/test_pending.md` (187). Se retiraron 34 filas obsoletas que ya tenían auditoría registrada. |
| Working tree | Se preservan los cambios paralelos del repositorio; la auditoría solo registra y confirma sus propios archivos. |
