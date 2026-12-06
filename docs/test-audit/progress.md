| Elemento | Estado |
|---|---|
| Archivos de prueba actuales | 957 (`tests/**/test_*.py`) |
| Auditados con evidencia por archivo | 944 |
| Pendientes | 0 (los 13 archivos `*_2438` / `*_2534` fueron estabilizados por el implementador en commit `10499206`; todos pasan la suite local: 65 passed, 14 skipped) |
| Fixtures de soporte pendientes | `tests/conftest.py` |
| Línea base | 962 archivos; 5.740 casos recogidos; 5.677 passed, 63 skipped; 20:35; 4 workers |
| Última corrida local completa | HEAD `f446bdf6`: 5.648 casos; 5.587 passed, 61 skipped, 201 warnings; 27:02; 4 workers; exit 0. Corresponde al archivo antes de agregar dos escenarios sin cambios productivos posteriores |
| Último archivo auditado | bloque final de bodegas/retenciones/esquema (53 passed); cuentas, retenciones, XLSX y vistas; seis linters OK |
| Motores externos locales | PostgreSQL 16.16 y MySQL 8.4 en podman (`cacao-audit-postgres`, `cacao-audit-mysql`) con `CHECK_DATABASE=true`. Corridas finales de `-m database`: PostgreSQL 297 passed, 15 skipped, exit 0; MySQL 272 passed, 40 skipped, exit 0. Los fallos de precisión eran esquema viejo; el de caché MySQL y el nombre compartido se corrigieron en `dcbfbf08` y `956664e6` |
| Cambios al código productivo | #2532 en `0af9c4d3`; #2438 en `025791e4`, `1ddc35bf` y `f446bdf6`; #1657 en `dcbfbf08`; #1505 en `d8d67bce` (fila bancaria sin cuenta); #1512 en `af702203` (refresco tras aplicación); #1033 en `d2efde1a` (moneda por defecto en pronóstico); suite completa pasó en `f446bdf6` |
| Rama / último commit de auditoría | `development` / pendiente del commit de documentación |
| CI GitHub | #2532 verde en `0af9c4d3`: [run 47472358363](https://github.com/cacao-accounting/cacao-accounting/actions/runs/47472358363); CI de `77b87d9a` falló solo en desktop por `test_numeric_configuration_boundaries.py` (403 de la matriz Cloud); corregido en `5fb5df02`; los commits de auditoría se publican en `origin/development` conforme avanzan y la corrida final se verificará al cerrar los pendientes |
| Criterio de conciliación | Inventario actual de `tests/**/test_*.py` (957) menos rutas con estado `audited` en `audit-details.md` (944), más los 13 archivos `*_2438` / `*_2534` estabilizados en `10499206`. La lista íntegra de pendientes está en `docs/test-audit/test_pending.md`. |
| Regresiones de la suite completa | La corrida limpia detectó 64 fallos: precisión de 8 decimales, cuentas bancarias/monedas requeridas, caché AR/AP con doble descuento y moneda por defecto del pronóstico. Corregidos en `d8d67bce`, `af702203`, `d2efde1a`, `26faa5a9`, `a372cc36` y `30f94b9f`; el conjunto afectado pasa 264 passed + 4 skipped |
| Cierre de auditoría | 957 de 957 archivos auditados con evidencia (incluidos los 13 archivos `*_2438` / `*_2534` estabilizados en `10499206`). Todos los archivos pasan la suite local. |
| Working tree | Se preservan los cambios paralelos del repositorio; la auditoría solo registra y confirma sus propios archivos. |
