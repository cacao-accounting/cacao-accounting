# Bitácora de revisión operativa — #2438

**Fecha de actualización:** 2026-12-05

**Tracker:** [#2438](https://github.com/cacao-accounting/cacao-accounting/issues/2438)

**Objetivo activo:** identificar y resolver bloqueos funcionales reproducibles en los flujos integrados de Cacao Accounting.

**Código productivo de los recorridos recientes:** snapshot `2aaa8504`; los commits posteriores inspeccionados hasta preparar esta bitácora no cambiaron `cacao_accounting/` y fueron de pruebas/documentación.

## Método y límites

- Se usó la aplicación Flask oficial, `create_all()`, SQLite en archivos temporales persistentes mientras duró cada ejecución, sesiones HTTP autenticadas y `INTERNAL_CONTROLS_ENFORCE=True`.
- Desktop y Cloud diagnóstico se ejecutaron en bases independientes. La instancia Cloud usó SQLite; esto no valida PostgreSQL.
- Los documentos financieros posteados de los recorridos fueron creados por rutas HTTP. La excepción de entrada de extractos se indica en cada modo: Cloud usó el asistente HTTP; Desktop usó el adaptador público porque su asistente HTTP está deshabilitado.
- No se usó `/root/env`, credenciales reales, una base real ni datos del cliente. Las bases temporales se eliminaron al terminar cada proceso.
- La evidencia es diagnóstica. No cambia estados de certificación `needs-review`, no certifica #2426 ni sustituye la revisión independiente requerida.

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

### S2P: devolución física y nota de crédito — discrepancia reproducida, contrato pendiente

En Desktop y Cloud SQLite, después de la compra anterior, una devolución física de 2 unidades y NIO 100, seguida de nota de crédito física por HTTP, redujo el stock de 2/NIO 100 a 0/NIO 0. Cancelar la nota de crédito y luego la devolución restauró el stock y el AP neto; la asignación de crédito físico fue única y quedó cancelada.

Se reprodujo en ambos modos una diferencia que requiere investigación antes de considerar el camino validado: tras registrar la devolución, el `outstanding_amount` cacheado de la factura original fue NIO 100, mientras `ARAPLedgerEntry.document_balance("purchase_invoice", factura_original)` fue NIO 200 y el saldo de la nota de crédito fue −NIO 100. El neto de los dos documentos fue NIO 100. La cancelación restauró el caché/ledger de la factura original a NIO 200, el saldo de la nota a cero y el stock a 2/NIO 100.

La inspección de `compute_outstanding_amount()` confirma que la consulta del saldo operativo de la factura descuenta notas activas enlazadas, pero `ARAPLedgerEntry.document_balance()` solo suma los asientos identificados con el documento consultado. El posting conserva la nota de crédito como documento separado y la asignación `PurchaseCreditNoteAllocation` como evidencia de línea. El intento HTTP de pagar NIO 150 contra el saldo operativo relacionado de NIO 100 fue rechazado; los conteos de `PaymentEntry` y `GLEntry` no cambiaron. El neto de ledger de la factura y la nota fue NIO 100, igual al saldo operativo de la factura. La diferencia entre la consulta de ledger aislada por factura y el saldo operativo relacionado no bloqueó la operación. No se modificó código; se mantiene documentada para revisar la presentación de saldos por documento en la auditoría general.

### O2C: reembolso de nota de crédito — bloqueo reproducido

En Desktop SQLite se creó por HTTP una factura dedicada de NIO 40 sin vínculo a entrega y se posteó. La nota de crédito ligada se creó y posteó por HTTP, pero el validador de precio limitó su importe a NIO 10 (la línea quedó en 0,25 × NIO 40). La factura original tenía `outstanding_amount` NIO 40 antes de la nota; tras postearla, el caché operativo quedó en NIO 20 mientras el ledger de la factura fuente permaneció NIO 40.

La nota tiene tipo `sales_credit_note`, `grand_total=10`, `outstanding_amount=10` y saldo ledger firmado −NIO 10. El post HTTP para crear un reembolso a esa nota llegó a `_reference_outstanding()` con el documento correcto (ID y número de la nota, `document_type=sales_credit_note`, `docstatus=1`, `grand_total=10`, caché NIO 10, flujo `sales_credit_note`), pero el helper devolvió NIO 0. El POST fue rechazado con «El documento … no tiene saldo pendiente (Saldo: 0.0000)» y no creó el reembolso. La traza muestra dos `DocumentRelation` activas de NIO 10 para la nota: una relación de línea `sales_invoice → sales_invoice` (`return`) y otra `sales_invoice → sales_credit_note` (`invoice_reversal`). `_compute_applied_credit_amount()` suma ambas relaciones dirigidas a la nota como créditos aplicados, por lo que su total excede el saldo ledger de la nota y el saldo disponible se normaliza a cero.

Este es un bloqueo funcional reproducible en el reembolso O2C y requiere corrección antes de cerrar este recorrido. No se cambió código todavía. No se ejecutó la cancelación del reembolso porque no se pudo crear el pago.

## Correcciones locales relacionadas con #2438

El historial local contiene los fixes ya propuestos para las dos incompatibilidades originales: actualización legítima de caches derivados y nueva evidencia append-only de conciliación 3-way al postear una factura. También existe el arreglo CTM para configurar moneda de la cuenta GL bancaria desde la UI. Los detalles, pruebas y commits se conservan en los comentarios de #2438 y los documentos de auditoría enlazados arriba; no se declara #2438 aceptado ni cerrado.

## Pendiente de la auditoría

- Revisar en los recorridos restantes la conciliación del saldo operativo y el subledger agregado cuando hay documentos relacionados (notas, anticipos, aplicaciones y reversiones).
- Corregir y verificar el reembolso O2C descrito arriba, incluyendo cancelación, restauración de saldos y evidencia GL append-only.
- Recorrer devoluciones de cliente y reembolso, anticipo de proveedor y aplicación, compras de servicios sin stock, y movimientos de inventario/valoración no cubiertos por los recorridos ya ejecutados.
- Mantener la limitación de PostgreSQL Cloud como pendiente de entorno; los resultados Cloud SQLite son diagnósticos.
- No modificar las etiquetas/estados de escenarios #2426 ni presentar estas pruebas como PASS de certificación.

Refs: #2438 #2458 #2460 #2461 #2462 #2465 #2470
