| Elemento | Estado |
|---|---|
| Archivos de prueba actuales | 943 (`tests/**/test_*.py`) |
| Auditados con evidencia por archivo | 533 |
| Pendientes | 410 |
| Fixtures de soporte pendientes | `tests/conftest.py` |
| Línea base | 962 archivos; 5.740 casos recogidos; 5.677 passed, 63 skipped; 20:35; 4 workers |
| Última corrida local completa | HEAD `478e3066`: 5.652 casos; 5.591 passed, 61 skipped, 201 warnings; 22:38; 4 workers; exit 0. Incluye fix productivo #2438 (`025791e4`); aparecieron dos `PytestUnraisableExceptionWarning` de callback SQLAlchemy/Python con `KeyboardInterrupt` al cierre |
| Último archivo auditado | `tests/test_payment_gl_account_validation.py` (eliminado): MERGE 4 verificaciones redundantes del helper privado y REPLACE el caso multiempresa con rechazo HTTP persistido en `test_bank_note_gl_account_validation.py`; archivo relacionado 7 casos, grupo relacionado 22 passed con xdist y seis checks OK; commit `286fe6b8`; Refs: #2180 |
| Cambios al código productivo | Fix #2532 en `0af9c4d3` y fix #2438 en `025791e4`; suite completa local pasó sobre HEAD `478e3066` |
| Rama / último commit local de pruebas | `development` / `286fe6b8` |
| CI GitHub del fix #2532 | Verde en `0af9c4d3`: [run 47472358363](https://github.com/cacao-accounting/cacao-accounting/actions/runs/47472358363); auditoría local posterior aún sin publicar |
| Criterio de conciliación | Conteo único de rutas actuales con estado `audited` o sección individual; los demás archivos quedan pendientes |
| Working tree | Se preservan sin incluir: `cacao_accounting/migrations/script.py.mako` (untracked preexistente) y `review.md` (registro QA1 preexistente) |
