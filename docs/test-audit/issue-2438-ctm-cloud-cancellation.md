# Evidencia CTM Cloud: cancelación de pago bloqueada por auditoría

**Fecha:** 2026-12-05

**Refs:** #2438

**Entorno:** SQLite sintético persistente, aplicación Flask oficial, modo Cloud, Flask test client autenticado y `INTERNAL_CONTROLS_ENFORCE=True`. No se usó PostgreSQL ni una base real.

## Reproducción

Sobre la instalación sintética Cloud de S2P, la factura `cacao-PI-2026-05-00001` estaba posteada por NIO 3,000. Se creó por HTTP una cuenta bancaria NIO sin `gl_account_id`, se registró por HTTP un pago parcial de NIO 300 y se posteó por HTTP.

El posteo terminó correctamente: estado `docstatus=1`, saldo de factura NIO 2,700 y cuatro líneas GL balanceadas en los dos libros activos (NIO 600 débito y NIO 600 crédito en total).

La cancelación HTTP falló y la transacción se revirtió íntegramente: el pago continuó posteado, la factura conservó NIO 2,700, las cuatro líneas GL originales siguieron activas y no se insertaron reversos.

## Causa

`cancel_document()` asigna `database.func.now()` a `PaymentEntry.cancelled_at`. Durante el flush de esa transición, el listener `internal_control_service._audit_update()` construía `changes` comparando directamente el valor previo con el valor ORM actual. La comparación de `None` con la expresión SQL produjo una `BinaryExpression`; Python intentó evaluarla como booleano y levantó `TypeError: Boolean value of this clause is not defined` en `internal_control_service.py`.

## Fix local y verificación

El listener ahora compara normalmente los valores escalares y, si `==` devuelve un objeto no booleano, compara sus serializaciones de snapshot con el serializador de auditoría existente. No cambia la protección append-only ni los valores financieros; permite que el evento de auditoría y la cancelación compartan la transacción.

Tras el cambio, la misma cancelación HTTP terminó con `docstatus=2`, saldo restaurado a NIO 3,000, cuatro líneas originales bajo lápida, cuatro líneas de reversión append-only y la referencia de pago preservada.

La prueba automatizada `test_cancelar_pago_cloud_audita_timestamp_sql_y_revierte_saldo` recorre la cancelación con controles Cloud activos y verifica saldo AP, referencias, tombstones GL, reversos y evento de auditoría. Las pruebas de `test_payment_withholding_cancellation_1807.py` pasan (2 casos).

El resultado usa SQLite Cloud diagnóstico; queda pendiente validar PostgreSQL. La configuración de cuenta bancaria sin cuenta GL usa el fallback de cuenta bancaria predeterminada de la compañía en el posteo; esta prueba no certifica la conciliación bancaria de esa configuración.
