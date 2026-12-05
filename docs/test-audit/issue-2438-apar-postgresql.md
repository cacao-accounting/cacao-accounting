# Verificación AP/AR en PostgreSQL — #2438

**Fecha:** 2026-12-05  
**Motor:** PostgreSQL 16 en contenedor Podman de auditoría.  
**Aislamiento:** esquema temporal dedicado, eliminado al terminar la prueba.

Se volvió a ejecutar `tests/test_ar_ap_application_concurrency.py` con
`CHECK_DATABASE=true` contra PostgreSQL. La batería creó datos sintéticos
mediante `create_all()` y cubrió asignaciones parciales y totales de AR/AP,
concurrencia, anticipos y reversiones interperíodo.

**Resultado: 13 passed en 55.64 s.** No se reprodujo un fallo específico de
PostgreSQL en esos escenarios. Esta ejecución no incluyó rutas HTTP completas
de los cinco flujos y no sustituye la comparación histórica conjunta de Aging
y subledger indicada como pendiente en la bitácora general.

Refs: #2438

## Devolución O2C por HTTP

Se amplió `tests/test_delivery_note_return_source_1802.py` para ejecutar los
mismos casos tanto con su escenario SQLite como con
`entorno_contable_postgresql`, que prepara y descarta un esquema PostgreSQL
aislado. La app quedó en modo Cloud diagnóstico y el submit/cancelación se
realizó por Flask test client autenticado.

Submit, cancelación append-only y los dos rechazos negativos pasaron en ambos
motores: **8 passed en SQLite; 4 passed en PostgreSQL**. PostgreSQL no presentó
una discrepancia en esos recorridos. El origen de la entrega se prepara con
datos sintéticos en el escenario; la operación probada por HTTP es la
devolución y su cancelación.

Commit: `bd124290` (`test: valida devolución O2C en PostgreSQL`).

## Transferencia I2F por HTTP

Se extendieron a `entorno_contable_postgresql` dos escenarios de
`tests/test_stock_entry_line_warehouses_1450.py`, conservando sus variantes
Desktop y Cloud diagnóstico SQLite: recepción seguida de transferencia entre
bodegas y cancelación; y recepción parcialmente consumida cuya cancelación se
rechaza sin alterar evidencia.

En SQLite, el módulo completo dio **7 passed, 2 skipped**; los dos skips
corresponden a las variantes PostgreSQL fuera de esa corrida. En PostgreSQL,
los dos casos nuevos dieron **2 passed**. No se reprodujo una diferencia de
motor en esos caminos. El recorrido usa rutas HTTP autenticadas y controles
internos activos.

Commit: `01beadd7` (`test: verifica transferencias I2F en PostgreSQL`).

## Cobro parcial y anulación O2C

La prueba `test_venta_credito_abono_parcial_y_anulacion_conservan_evidencia`
ahora selecciona entre el fixture SQLite aislado y el esquema temporal
PostgreSQL. En ambos caminos postea factura de crédito, aplica un cobro
parcial, rechaza una fecha de cancelación distinta a la fecha contable y
después cancela en fecha válida. Comprueba que el saldo de AR se reabra y que
las filas GL/AR-AP originales no se borren ni reactiven.

SQLite pasó (**1 passed**) y omitió su variante PostgreSQL cuando no se habilitó
el motor (**1 skipped**). Con PostgreSQL habilitado pasaron ambos fixtures
(**2 passed**: SQLite y PostgreSQL). La cancelación se prueba mediante el
servicio autorizado, no por ruta HTTP.

Commit: `9e12ee18` (`test: verifica anulación O2C en PostgreSQL`).

## Transferencia y conciliación CTM

El nuevo `tests/test_ctm_transfer_reconciliation_2438.py` recorre creación,
posting de una transferencia bancaria interna, conciliación HTTP de ambas
piernas y cancelación. Conserva IDs GL originales, exige 8 filas tras la
reversa y valida balance por libro; ambas partidas de conciliación quedan
canceladas y los dos movimientos bancarios se liberan.

La prueba pasó en **Desktop SQLite, Cloud SQLite diagnóstico y Cloud
PostgreSQL** (2 pasadas en SQLite; 1 en PostgreSQL). El extractor sintético se
prepara con `BankStatementAdapter.persist_document()` y la conciliación es por
ruta HTTP. No representa una UI de importación en Desktop; ese modo no requiere
importaciones masivas según la decisión registrada en `SESSIONS.md`.

Commit: `c33712c6` (`test: recorre conciliación CTM en PostgreSQL`).

## Corte de Aging/subledger tras reversión AP y AR

`test_reversion_interperiodo_conserva_corte_aging_y_subledger` crea y postea
facturas reales de venta y compra, las aplica parcialmente mediante un diario
contable autorizado y revierte cada diario en el período siguiente. En cada
corte compara Aging, subledger y `ARAPLedgerEntry.document_balance()`, además
del saldo cacheado del documento/open item. Comprueba también que el GL
original permanece idéntico y que la reversa cuadra por libro.

SQLite pasó **2 casos** (AR y AP). PostgreSQL pasó **4 casos** al ejecutar
ambos motores en la misma corrida (SQLite y PostgreSQL, AR y AP). El corte
antes de la aplicación refleja 100; después de aplicar 40, 60; el corte previo
a la reversión conserva 60; y el corte de la reversión restaura 100. No se
encontró discrepancia ni se duplicó evidencia GL.

La prueba AP prepara una factura de servicio válida sin orden/recepción,
configurada con matching de dos vías, y una factura AR de venta a crédito. La
aplicación y reversión se efectúan mediante el servicio autorizado de diarios.

Commits: `9219381d` (`test: valida aging tras reversión AR`) y `3e331812`
(`test: extiende reversión histórica a AP`).
