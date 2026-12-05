# Evidencia CTM: transferencia y conciliación bilateral

**Fecha:** 2026-12-05  
**Refs:** #2438; escenario de referencia #2470  
**Código productivo ejecutado:** snapshot de `2aaa8504`; `git diff 2aaa8504..77bb057d -- cacao_accounting` vacío.  
**Entorno:** dos instalaciones persistentes SQLite sintéticas e independientes; Desktop y Cloud diagnóstico. `create_all()`, Flask app oficial, sesión admin autenticada y controles internos activos. No se usó PostgreSQL.

## Ejecución

En ambas instalaciones se creó por HTTP una transferencia propia de NIO 100 entre dos cuentas bancarias NIO, se posteó y se conciliaron las dos piernas con movimientos de extracto de retiro NIO 100 y depósito NIO 100.

- Cloud: el extracto de dos filas se cargó, validó y ejecutó por el asistente HTTP de importación; el lote terminó con `import_status=5` y `success_rows=2`.
- Desktop: `GET /imports/new` devolvió HTTP 403. El modo Desktop bloquea expresamente el asistente; `tests/test_bank_statement_import_legacy_redirect.py` documenta el skip esperado. La persona responsable confirmó que Desktop es de bajo uso y no requiere importaciones masivas; por tanto, el asistente de lotes no es criterio de aceptación para ese modo. Para probar la conciliación se construyeron los movimientos del extracto con `BankStatementAdapter` y su `persist_document()` público; la conciliación sí se aplicó por la ruta HTTP `/cash_management/bank-reconciliation/apply`.
- Cada instalación persistió dos partidas `ReconciliationItem` para el pago, una por cuenta, ambas con estado `reconciled`; los dos movimientos quedaron conciliados.
- GL inicial: 4 filas (dos piernas por cada uno de los dos libros). Tras cancelar el pago por HTTP, GL quedó con 8 filas append-only, débitos y créditos balanceados en cada libro. El pago quedó en `docstatus=2`.
- Las dos partidas de conciliación cambiaron a `cancelled`; ambos movimientos bancarios volvieron a `is_reconciled=False` y `payment_entry_id=None`. No se duplicaron asignaciones.

## Alcance y hallazgo

La transferencia, conciliación bilateral y reversión mediante cancelación del documento completaron en Desktop y Cloud SQLite. La operación de reversión que se ejercitó fue cancelar la transferencia posteada: no encontré una ruta independiente para deshacer una conciliación bancaria y conservar vigente el documento subyacente.

El escenario #2470 permanece `needs-review`; no se interpreta este recorrido como certificación ni se cambió su estado. El usuario confirmó que no se requiere importación masiva en Desktop. Este escenario no verifica una ruta de captura manual de extractos; el adaptador se usó para preparar datos sintéticos y no se presenta como equivalente a una UI de captura.

Refs: #2438 #2470
