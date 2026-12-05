# Evidencia adicional de #2438: posting O2C en Cloud SQLite

**Fecha:** 2026-12-05

**HEAD ejecutado:** `f446bdf6`

**Base:** SQLite sintética persistente e independiente, configurada en modo Cloud.

**Interfaz:** Flask test client autenticado; rutas HTTP reales; controles internos activos.

## Ejecución

Se creó y aprobó por HTTP la orden `cacao-SO-2026-05-00001`, por 8 unidades a NIO 80. Luego se crearon y aprobaron dos notas de entrega: 3 y 5 unidades.

La base tenía inventario inicial de 100 unidades y NIO 5,000, resultado de la ejecución previa de compras. Después del posting:

- `delivered_qty`: 8; cantidad reservada: 0.
- Inventario: 92 unidades y NIO 4,600.
- Ledger de inventario: dos salidas, −3/NIO 150 y −5/NIO 250.
- GL en `DEFAULT_BOOK` y `NIIF`: NIO 400 de débito y crédito por libro; ambos balanceados.

Las dos notas completaron el flujo parcial y no reprodujeron un bloqueo en modo Cloud sobre SQLite. Este resultado no valida el contrato numérico exacto de CERT-02-01 (#2460), que usa un saldo inicial distinto. Los controles negativos complementarios se detallan abajo. No se probó PostgreSQL.

## Controles negativos complementarios

Con la relación activa de línea de origen incluida en la solicitud, intenté crear una entrega adicional de 1 unidad después de completar las 8 de la orden. La ruta rechazó la operación con “La cantidad relacionada excede el pendiente disponible”. Reenviar el submit de una entrega ya aprobada devolvió HTTP 400.

Antes y después de ambos intentos se conservaron 2 notas, `delivered_qty=8`, stock de 92 unidades/NIO 4,600 y 4 SLE. No se insertó evidencia nueva ni se alteró el inventario.

## Fix local relacionado con #2438

El bloqueo de conciliación 3-way reproducido en la factura de compra se corrige localmente en `025791e4` (`fix: permite conciliación 3-way en posteo`). El guard permite únicamente la nueva fila append-only de `PurchaseReconciliation` vinculada a la factura que está siendo posteada y a su recepción/orden exactas, bajo autorización de posting. Las mutaciones de evidencia existente y las inserciones fuera de ese alcance siguen rechazadas.

La regresión HTTP correspondiente está en `tests/test_purchase_invoice_flow_posting_2438.py`; pasó con `pytest -n auto` (2 passed). Esta evidencia O2C es complementaria y no cambia el alcance ni el estado de los escenarios #2426/#2460.

Refs: #2438 #2460
