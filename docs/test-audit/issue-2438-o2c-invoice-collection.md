# Evidencia O2C: factura y cobro parcial para #2438

**Fecha:** 2026-12-05  
**HEAD ejecutado:** `5e458ed6`  
**Entorno:** dos instalaciones independientes, SQLite persistente temporal, una en modo Desktop y otra en modo Cloud diagnóstico.  
**Interfaz:** Flask test client autenticado; rutas HTTP reales; `create_all()`; controles internos activos.

**Recorrido positivo ejecutado sobre:** `5e458ed6`.

## Recorrido ejecutado

En cada instalación se ejecutó mediante rutas HTTP una orden de venta por 8 unidades a NIO 80 y dos entregas parciales de 3 y 5 unidades. Se facturaron las 3 unidades de la primera entrega por NIO 240 y se aplicó un cobro de NIO 100. El stock inicial de 10 unidades/NIO 500 procedía de una compra S2P posteada por HTTP en la misma base sintética; no se insertaron documentos financieros posteados directamente con ORM.

Resultados idénticos en Desktop y Cloud SQLite:

- Orden, entrega, factura y recibo de cliente quedaron posteados.
- La línea de la orden reflejó 8 unidades entregadas; la reserva final fue cero.
- Las entregas generaron salidas respectivas de 3 unidades/NIO 150 y 5 unidades/NIO 250. El saldo final quedó en 2 unidades/NIO 100.
- El AR de la factura quedó en NIO 140; `ARAPLedgerEntry.document_balance` también devolvió NIO 140.
- GL quedó balanceado por libro (`DEFAULT_BOOK` y `NIIF`) para cada comprobante. El desglose agregado de `payment_entry` incluye también el pago S2P de NIO 300 del mismo recorrido; ambos comprobantes están balanceados.
- La compra S2P precedente conserva 10 unidades/NIO 500 de stock, AP de NIO 200 después de pagar NIO 300, conciliación 3-way de NIO 500 y sus relaciones activas.

## Resultado y alcance

No se reprodujo un bloqueo funcional en el recorrido O2C de factura y cobro parcial sobre SQLite, con controles activos, en ninguno de los dos modos. El escenario es una verificación diagnóstica sintética; no certifica todos los escenarios de O2C del Master Tracker ni sustituye PostgreSQL para Cloud.

Durante el recorrido se intentó además sobreasignar NIO 300 a la factura de compra que conservaba NIO 200 pendientes. La ruta rechazó la solicitud antes de crear evidencia; AP permaneció en NIO 200. La operación negativa es evidencia S2P complementaria, no un fallo O2C.

## Controles O2C negativos en ambos modos

**HEAD del control negativo:** `2aaa8504`. Entre el recorrido positivo y este control no cambiaron archivos productivos (`cacao_accounting/`).

Después de aprobar las dos entregas (3 y 5 unidades), se intentó crear otra entrega de 1 unidad con la misma línea de la orden como fuente. Desktop y Cloud devolvieron HTTP 200 mostrando el formulario con el error “La cantidad relacionada excede el pendiente disponible”; no se creó borrador. Reenviar el submit de la segunda entrega ya posteada devolvió HTTP 400.

En ambos intentos y modos se verificó que `delivered_qty` siguiera en 8, la reserva en cero, el stock en 2 unidades/NIO 100, y que los conteos globales de SLE y GL no cambiaran. Quedaron exactamente dos entregas posteadas para la orden.

## Venta cobrada en su totalidad

Con el mismo snapshot productivo `2aaa8504` se facturaron las 5 unidades de la segunda entrega por NIO 400 y se aplicó un recibo de cliente por NIO 400, en Desktop y Cloud SQLite. La factura y el recibo quedaron posteados; `ARAPLedgerEntry.document_balance` y `outstanding_amount` quedaron en cero. La cuenta bancaria recibió débito NIO 400 en cada libro activo. Reenviar el submit del recibo devolvió HTTP 400 y no cambió los conteos de `PaymentEntry` ni `GLEntry` ni el saldo AR.

Refs: #2438 #2461 #2462
