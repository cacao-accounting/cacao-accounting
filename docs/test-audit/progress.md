| Elemento | Estado |
|---|---|
| Archivos de prueba actuales | 944 (`tests/**/test_*.py`) |
| Auditados con evidencia por archivo | 568 |
| Pendientes | 376 |
| Fixtures de soporte pendientes | `tests/conftest.py` |
| Línea base | 962 archivos; 5.740 casos recogidos; 5.677 passed, 63 skipped; 20:35; 4 workers |
| Última corrida local completa | HEAD `f446bdf6`: 5.648 casos; 5.587 passed, 61 skipped, 201 warnings; 27:02; 4 workers; exit 0. Corresponde al archivo antes de agregar dos escenarios sin cambios productivos posteriores |
| Último archivo auditado | `tests/test_petty_cash_edit_name_conflict.py`: 8 casos conservados; rollback completo de campos tras conflicto y rechazo de IntegrityError ajeno ejercitados por servicio. Baseline 8 passed (13.91 s), final 8 passed (16.22 s) con xdist; seis linters OK; SQLite local; sin cambios productivos; Refs: #1646/#1088 |
| En progreso / decisión requerida | `tests/test_payment_target_allocation_contract.py`: baseline 3 passed; el caso de factura sin compañía contradice la expectativa de rechazo de fuentes sin compañía verificable en pruebas de alcance. Pendiente de resolver el contrato; no se modificó el archivo. |
| Cambios al código productivo | #2532 en `0af9c4d3`; #2438 en `025791e4`, `1ddc35bf` y `f446bdf6`; suite completa pasó en `f446bdf6` |
| Rama / último commit de auditoría | `development` / pendiente de commit |
| CI GitHub | #2532 verde en `0af9c4d3`: [run 47472358363](https://github.com/cacao-accounting/cacao-accounting/actions/runs/47472358363); CI de `f446bdf6` no verificado ni publicado |
| Criterio de conciliación | Conteo único de rutas actuales con estado `audited` o sección individual; los demás archivos quedan pendientes |
| Working tree | Se preservan sin incluir: `cacao_accounting/bancos/services.py`, `cacao_accounting/contabilidad/forms.py`, `cacao_accounting/contabilidad/routes.py`, `cacao_accounting/contabilidad/templates/contabilidad/cuenta_crear.html`, `cacao_accounting/translations/en/LC_MESSAGES/messages.po`, `tests/test_bank_account_currency_validation.py`, y untracked `cacao_accounting/migrations/script.py.mako`, `review.md`. |
