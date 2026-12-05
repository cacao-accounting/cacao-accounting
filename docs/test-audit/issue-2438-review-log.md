# Bitácora de revisión operativa — #2438

**Fecha de actualización:** 2026-12-05

**Tracker:** [#2438](https://github.com/cacao-accounting/cacao-accounting/issues/2438)

**Objetivo activo:** identificar y resolver bloqueos funcionales reproducibles en los flujos integrados de Cacao Accounting.

**Código productivo de los recorridos recientes:** snapshot `49c99a17`; `6a7fb1ad` y los cambios locales de esta actualización solo modifican pruebas/documentación.

## Método y límites

- Se usó la aplicación Flask oficial y el esquema `create_all()`. Los dos recorridos I2F HTTP agregados en esta revisión usan un archivo SQLite temporal persistente, autenticación HTTP y `INTERNAL_CONTROLS_ENFORCE=True`; las regresiones existentes reutilizadas conservan sus fixtures SQLite (en memoria o archivo, según cada fixture).
- Desktop y Cloud diagnóstico se ejecutaron en bases independientes. La instancia Cloud usó SQLite; esto no valida PostgreSQL.
- Los recorridos que validan composición de formularios y rutas crean/postean documentos por HTTP. Los escenarios que aíslan invariantes de posting/reversa también invocan servicios públicos; esa diferencia se indica en cada resultado. Para extractos, Cloud usó el asistente HTTP y Desktop el adaptador público porque su asistente HTTP está deshabilitado.
- No se usó `/root/env`, credenciales reales, una base real ni datos del cliente. Las bases temporales se eliminaron al terminar cada proceso.
- La evidencia es diagnóstica. No cambia estados de certificación `needs-review`, no certifica #2426 ni sustituye la revisión independiente requerida.

### Configuración de libros contables

La creación de libros después de iniciar transacciones se clasifica como error de configuración inicial. Los libros requeridos deben existir desde el inicio de las operaciones; agregar posteriormente un libro faltante no es un flujo válido ni una política de vigencia pendiente. Un caso que dependa de esa configuración no se contará como bloqueo funcional del core.

## Resultados verificados

### S2P: compra 3-way y pago parcial

En ambos modos se creó y posteó por HTTP una OC de 10 × NIO 50, recepción, factura y pago parcial de NIO 300. La conciliación 3-way fue NIO 500; la orden conservó cantidades/precios, AP quedó en NIO 200 y el stock en 10 unidades/NIO 500. El sobrepago de NIO 300 contra saldo NIO 200 fue rechazado antes de crear pago o GL.

Evidencia previa: [compra 3-way y pago parcial](issue-2438-s2p-threeway-payment.md).

### O2C: entregas parciales, factura, cobro parcial y cobro total

En Desktop y Cloud SQLite se posteó una orden de 8 × NIO 80 con entregas 3+5. `delivered_qty=8`, reserva final cero, salidas de inventario NIO 150 y NIO 250, y saldo de stock de 2/NIO 100. Una factura de NIO 240 con cobro parcial NIO 100 dejó AR NIO 140, igual al ledger documental. La factura de la segunda entrega por NIO 400, cobrada completamente, dejó AR en cero y debitó NIO 400 a banco por libro.

Los controles negativos rechazaron una tercera entrega de 1 unidad sin crear borrador ni filas SLE/GL; repetir el submit de una entrega posteada devolvió HTTP 400. Reintentar el submit del cobro total también devolvió 400 y no duplicó `PaymentEntry` ni `GLEntry`.

Evidencia y commits: [factura y cobro O2C](issue-2438-o2c-invoice-collection.md), `6ffda987`, `ed220597`, `61206991`.

### CTM: cuenta bancaria, transferencia y conciliación bilateral

En ambos modos se creó por HTTP una transferencia interna NIO 100, se conciliaron sus dos piernas contra movimientos de extracto separados y luego se canceló con reversión. Las partidas de conciliación quedaron canceladas, los movimientos externos volvieron a sin conciliar, y GL conservó evidencia original y reversora balanceada por libro (4→8 filas).

Cloud importó dos filas por el asistente HTTP. En Desktop `/imports/new` responde 403 deliberadamente. El usuario aclaró que Desktop es de bajo uso y no requiere importaciones masivas; se clasifica esa limitación como intencional, sin exigir el asistente Cloud en Desktop. Para aislar la conciliación restante se usó `BankStatementAdapter.persist_document()` público y la ruta HTTP de conciliación.

Evidencia: [transferencia y conciliación bilateral CTM](issue-2438-ctm-transfer-reconciliation.md), commit `871276eb`. No se encontró una ruta independiente para desconciliar y mantener vigente el pago; la reversión probada fue la cancelación del documento.

### S2P: devolución física y nota de crédito — saldo efectivo reconciliado

En Desktop y Cloud SQLite, después de la compra anterior, una devolución física de 2 unidades y NIO 100, seguida de nota de crédito física por HTTP, redujo el stock de 2/NIO 100 a 0/NIO 0. Cancelar la nota de crédito y luego la devolución restauró el stock y el AP neto; la asignación de crédito físico fue única y quedó cancelada.

Se ejecutó la devolución física y la nota física en Desktop y Cloud SQLite. La operación dejó stock en 0 y, al cancelar primero la nota y luego la devolución, restauró stock y evidencia AP append-only. La prueba por servicio inicialmente omitía `_persist_purchase_reversal_relation()`, que la ruta HTTP sí ejecuta después del posteo; sin ese vínculo documental no se refleja la aplicación comercial en el saldo por documento.

La regresión ahora persiste la relación igual que la ruta real y compara el flujo efectivo: factura origen con `ARAPLedgerEntry.document_balance()` NIO 100, nota con ledger directo −NIO 40, factura con saldo abierto NIO 60 y nota aplicada con saldo abierto cero. Aging muestra la factura con NIO 60; el subledger conserva además la fila de nota en cero y su total reconcilia con Aging. No se duplica GL para expresar la aplicación: la nota conserva sus asientos originales y la relación de AP junto con `PurchaseCreditNoteAllocation` aporta la aplicación documental y evidencia por línea. Una cancelación posterior de la nota sigue las contrapartidas existentes y libera la devolución.

### O2C/I2F: devolución física de cliente y cancelación

La ruta HTTP publicó una devolución de 2 unidades contra una entrega de 2: el stock regresó de 3/NIO30 a 5/NIO50, SLE registró +2/NIO20 y cada libro tuvo GL de débito a inventario y crédito a COGS por NIO20. La ruta HTTP de cancelación revirtió la devolución: stock volvió a 3/NIO30, las filas GL/Stock originales permanecieron y la relación con la entrega origen quedó revertida. Prueba: `test_delivery_note_return_source_1802.py::test_cancelar_http_devolucion_reversa_stock_y_gl_sin_borrar_evidencia`. El flujo de reembolso de una nota de crédito no aplicada mantiene cobertura de aplicación parcial/cancelación en `test_o2c_credit_sale.py`; la creación/contabilización de reembolso usa el servicio público `create_target_document` para aislar la referencia financiera.

### AR/AP: aplicación de notas de crédito y saldo abierto por documento

Se comprobó la semántica de `ARAPLedgerEntry.document_balance()`: suma los movimientos `document_amount` registrados directamente contra el `document_type`/`document_id` al corte. No incorpora asignaciones documentales representadas solo por `DocumentRelation`; por tanto, no equivale por sí sola al saldo abierto efectivo cuando existe una aplicación que aún no tiene movimiento AR/AP propio. El saldo efectivo requiere combinar los movimientos directos con las aplicaciones documentales no representadas en el ledger, sin duplicarlas.

La revisión halló que el cálculo mezclaba el vínculo de línea `return` y el vínculo de cabecera `invoice_reversal` como dos aplicaciones del mismo documento. Eso podía reducir dos veces la factura origen. También podía volver a consumir la nota cuando su aplicación ya tenía un evento `allocation` directo en AR/AP. Se corrigió la agregación para consolidar relaciones duplicadas de la misma nota y se evita descontar del saldo de la nota una aplicación ya representada por su propio evento de ledger. En nota de crédito, la aplicación reduce el saldo firmado negativo acercándolo a cero; en factura, reduce el saldo positivo. No se generan movimientos GL adicionales por la aplicación.

La regresión O2C compara explícitamente el saldo ledger directo de una nota no aplicada (−NIO 40) con su saldo abierto firmado (−NIO 40), Aging y subledger. El reembolso parcial de NIO 20 deja NIO 20 disponibles y su cancelación restaura NIO 40. Una nota vinculada y aplicada no se presenta como crédito disponible para reembolsar. La regresión AP/AR parcial compara una nota de NIO 20 con vínculo de aplicación de NIO 10 y movimiento `allocation` directo por NIO 5: `document_balance()` queda en −NIO 15, mientras el saldo efectivo y Aging son −NIO 10. Así se resta del vínculo únicamente la parte ya representada en el ledger. Los escenarios existentes verifican aplicación completa/parcial, créditos sin aplicar, aplicación posterior al corte, prevención de doble consumo por evento `allocation`, y simetría de compras y ventas.

Verificación local: `test_purchase_receipt_return_posting.py`, `test_purchase_credit_note_cancellation.py`, `test_arap_aging_signed_credits_1585.py`, `test_balance_confirmation_applied_notes_1547.py`, `test_o2c_credit_sale.py` y `test_payment_reference_requires_relation.py`: 41 pruebas pasaron. Black, Ruff, Flake8, mypy y complexipy (máximo 20) también pasaron sobre el código contable; PostgreSQL Cloud queda pendiente.

La revisión adicional de cortes y reversión interperíodo ejecutó 8 casos: cuatro variantes de `test_ar_ap_application_concurrency.py::test_manual_reversal_restores_closed_or_partial_arap_reference` revierten referencias AP/AR parciales y totales en el período posterior y verifican cachés, movimientos y valuación por libro; cuatro de `test_arap_aging_signed_credits_1585.py` verifican que la emisión/aplicación posterior de notas no reescribe el corte anterior. Todos pasaron. Los dos lados están cubiertos por separado; aún no existe una misma regresión que compare Aging y subledger históricos antes/después de la reversión interperíodo.

### AR/AP: cancelación de anticipos con neteo automático

La cancelación de un anticipo aplicado reabría el saldo de la factura en AR/AP, pero dejaba vigente el comprobante GL automático «Neteo de anticipo contra factura». La reproducción con factura y anticipo posteados mostró CxC activa en cero en lugar de NIO 3,650 por libro luego de cancelar; la misma ruta podía dejar un saldo residual en la cuenta de anticipos. El defecto se debía a que el neteo era un comprobante contable independiente sin relación documental con el pago, por lo que el gancho de cancelación del pago no podía encontrarlo ni revertirlo.

Se añadió una relación `payment_entry → journal_entry` de tipo `advance_settlement` para cada neteo automático. Al cancelar un pago, el flujo recupera los comprobantes relacionados y usa el servicio de anulación de comprobantes para conservar la evidencia original, añadir reversas GL y cancelar la relación. Cada neteo se anula en su fecha original; el pago conserva la fecha efectiva de su propia transición. No se duplica GL para la aplicación AP/AR.

Las regresiones cubren anticipo de cliente parcial y total en libros múltiples, anticipo de proveedor parcial, saldo abierto y saldo cacheado después de la cancelación, reversión de la cuenta de anticipo, estado de la relación y permanencia de las filas GL originales. También se extendió la prueba que crea un anticipo de proveedor por ruta HTTP y luego cancela el pago mediante el servicio autorizado, verificando factura y ledger append-only. Verificación local: los cuatro módulos de pruebas de anticipos/asignación sumaron 27 pruebas pasadas; Black, Ruff, Flake8, mypy, pydocstyle y complexipy (máximo 20) pasaron en los archivos productivos editados. Pylint completo termina con avisos estructurales en módulos existentes y funciones de prueba extensas (código 28); `pylint --errors-only` no encuentra errores. El workflow de lint de CI no ejecuta Pylint. Se mantiene pendiente validar PostgreSQL Cloud.

### S2P: factura de servicio y costo de importación por HTTP

En instalaciones SQLite independientes para Desktop y Cloud diagnóstico, con controles internos habilitados, se creó y posteó por rutas HTTP una factura de servicio sin OC/recepción bajo una configuración explícita 2-way que permite ese camino. En ambos modos AP quedó en NIO 250 y el gasto/pasivo se registró balanceado por cada libro activo, sin SLE ni capa de valoración. No se encontró bloqueo al completar el camino con la configuración permitida.

También se extendió el recorrido HTTP de alta de costo de importación para publicarlo en instalaciones SQLite independientes para Desktop y Cloud diagnóstico. En ambos modos, un cargo capitalizable de NIO 20 sobre dos unidades disponibles dejó la cantidad en 2, elevó el valor del bin de NIO 200 a 220, creó el movimiento de valor cero cantidad y una capa de NIO 20, persistió valoración por cada libro y generó GL balanceado por libro. Las primeras ejecuciones encontraron setup incompleto en el escenario sintético (línea fuente sin bodega y compañía sin cuentas puente/inventario por bodega); una vez configuradas esas dependencias, la ruta concluyó. Esto no se clasifica como defecto de producto.

Verificación conjunta: `test_purchase_service_invoice_flow_2438.py`, `test_landed_cost_import_items_form_1435.py`, `test_purchase_receipt_return_posting.py`, `test_cancel_purchase_invoice_own_landed_cost.py`, `test_landed_cost_cancel_layer_origin_1211.py`, `test_import_landed_cost_server_validation_1791.py` y `test_import_landed_cost_creation_event.py`: **30 passed**, incluyendo ambas variantes Desktop y Cloud SQLite de cada recorrido nuevo. Black, Ruff, Flake8, mypy, Pylint (10/10), pydocstyle y complexipy (máximo 20) pasaron para los dos archivos de prueba editados; `git diff --check` pasó. El caso de costo de importación se ejercita por HTTP; la anulación y los consumos siguen cubiertos por pruebas existentes del servicio.

### I2F: ajustes, transferencias, salidas y reversión de valoración

El grupo ampliado ejecutó **27 pruebas** de `test_stock_zero_value_regularization.py`, `test_stock_entry_outflow_functional_gl.py`, `test_stock_entry_line_warehouses_1450.py`, `test_stock_reversal_bin_sle_integration.py` y `test_stock_entry_cancel_batch_flow_2364.py`. Cubren ajustes de solo valor, agotamiento exacto y residuo de precisión, reversión de agotamiento, costo capitalizado consumido en FIFO y promedio móvil, moneda funcional USD→NIO, reversas de stock/lote y seriales, y transferencias por bodega de línea.

Los dos recorridos HTTP nuevos corrieron en archivo SQLite persistente temporal, con la app oficial, esquema real, autenticación y controles internos, para Desktop y Cloud diagnóstico. El recorrido positivo recibe 5 unidades, transfiere 2 a la bodega de línea y cancela en la misma fecha: los bins pasan de 5/NIO50 a 3/NIO30 + 2/NIO20 y regresan a 5/NIO50 + 0/NIO0; conserva dos SLE originales cancelados y añade dos reversas. El control negativo recibe 5, despacha 2 y trata de cancelar la recepción consumida; la ruta rechaza la operación y deja docstatus, bins, SLE, GL y transiciones de cancelación sin cambios. No se reprodujo un bloqueo funcional adicional. Otros escenarios de posting/reversa de valoración invocan servicios públicos directamente. PostgreSQL Cloud sigue pendiente.

## Correcciones locales relacionadas con #2438

El historial local contiene los fixes ya propuestos para las dos incompatibilidades originales: actualización legítima de caches derivados y nueva evidencia append-only de conciliación 3-way al postear una factura. También existe el arreglo CTM para configurar moneda de la cuenta GL bancaria desde la UI. Los detalles, pruebas y commits se conservan en los comentarios de #2438 y los documentos de auditoría enlazados arriba; no se declara #2438 aceptado ni cerrado.

## Pendiente de la auditoría

- Integrar en un mismo recorrido una reversión AP/AR interperíodo y la comparación histórica de Aging/subledger; recorrer otros casos de saldos agregados de anticipos.
- Completar los movimientos de inventario/valoración restantes por rutas integradas y extender el mismo chequeo Desktop/Cloud a las rutas nuevas aplicables; ampliar el reembolso O2C a ruta HTTP si el recorrido operativo descubre una incompatibilidad de composición.
- Mantener la limitación de PostgreSQL Cloud como pendiente de entorno; los resultados Cloud SQLite son diagnósticos.
- No modificar las etiquetas/estados de escenarios #2426 ni presentar estas pruebas como PASS de certificación.

Refs: #2438 #2458 #2460 #2461 #2462 #2465 #2470
