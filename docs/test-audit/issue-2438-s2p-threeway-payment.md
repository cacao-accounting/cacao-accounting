# Evidencia S2P: compra 3-way y pago parcial

**Fecha:** 2026-12-05

**Refs:** #2438; escenario de referencia #2456

**Estado:** recorrido diagnóstico; no es PASS de certificación. #2456 conserva
`needs-review` y no se modificó el estado del Master Tracker #2426.

## Entorno

Se crearon dos instalaciones SQLite persistentes e independientes en archivos
temporales mediante la factoría Flask oficial y `database.create_all()`: modo
Desktop y modo Cloud diagnóstico. Cada una tuvo compañía, usuario admin, roles,
período mayo 2026 abierto, libros `DEFAULT_BOOK`/`NIIF`, NIO, proveedor, artículo
y UOM sintéticos. `INTERNAL_CONTROLS_ENFORCE=True` durante todos los POST. No se
usó `/root/env`, una base real, PostgreSQL ni documentos posteados sembrados por
ORM.

La configuración del escenario creó por HTTP una cuenta GL de inventario y su
bodega, además de la cuenta bancaria GL y la `BankAccount`. La cuenta puente y
el `PurchaseMatchingConfig` 3-way se prepararon como configuración sintética;
el registro Bank fue dato maestro sintético. Los archivos temporales se
eliminaron al terminar cada ejecución.

## Recorrido por rutas HTTP

1. Crear y aprobar una orden de compra: 10 UND × NIO 50.
2. Crear y aprobar una recepción desde la orden: 10 UND en la bodega.
3. Crear y postear factura desde la recepción con matching 3-way.
4. Crear y postear pago parcial de proveedor por NIO 300.
5. Intentar otro pago por NIO 300 contra el saldo restante de NIO 200.

El exceso se rechazó con “El monto aplicado (300) no puede ser mayor al saldo
pendiente (200.0000)”. Antes y después permanecieron iguales los conteos de
`PaymentEntry` y `GLEntry`; la factura y sus ledgers conservaron saldo NIO 200.

## Resultado verificado

Los dos modos dieron los mismos resultados:

- Orden, recepción, factura y pago quedaron posteados mediante sus rutas HTTP.
- La orden conserva `qty=10` y `rate=50`; caches `received_qty=10` y
  `billed_qty=10`.
- La conciliación 3-way quedó reconciliada por NIO 500 y existen dos relaciones
  documentales activas (orden→recepción y recepción→factura).
- El ledger de inventario registró +10 UND y +NIO 500.
- El pago conserva una referencia asignada por NIO 300; tanto el saldo AP de la
  factura como `ARAPLedgerEntry.document_balance` terminan en NIO 200.
- Por libro, las líneas del recibo, factura y pago suman NIO 1,300 débito y
  NIO 1,300 crédito (`DEFAULT_BOOK` y `NIIF`).
- La ruta que excede el saldo no inserta pago ni GL y no altera AP.

Este recorrido confirma una integración S2P de extremo a extremo en ambas
instalaciones SQLite y no reprodujo un bloqueo con controles activos. Cloud es
solo diagnóstico; la validación adicional sobre PostgreSQL se registra abajo.
El resultado no certifica #2456 ni cambia los estados de #2426.

## Posting 2-way/3-way en PostgreSQL

La regresión `test_purchase_invoice_flow_posting_2438.py` se amplió para
ejecutar el posting HTTP de facturas basadas en recepción con matching 2-way y
3-way, con controles internos activos, en Desktop SQLite, Cloud diagnóstico
SQLite y Cloud PostgreSQL 16. PostgreSQL usa un esquema aislado descartado al
final de cada variante.

Resultado: **6 passed** al ejecutar los tres entornos juntos; la corrida
SQLite independiente dio **4 passed, 2 skipped** porque las variantes
PostgreSQL requieren habilitación explícita. Black, Ruff, Flake8, mypy,
Pylint errors-only, pydocstyle y `git diff --check` pasaron. No se reprodujo
una incompatibilidad del motor en el posting ni en la persistencia de la
conciliación 3-way.

Commit: `bde180c0` (`test: prueba factura S2P en PostgreSQL`).
