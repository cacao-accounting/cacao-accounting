# Revisión del posteo de costo de importación — #2438

## Hallazgo

El recorrido HTTP de una recepción con líneas de inventario fallaba antes de
crear el documento. `_create_purchase_receipt_from_form` guardaba la moneda
transaccional, pero dejaba `base_currency` sin asignar hasta el recálculo de
totales, que sucede después de guardar las líneas. El guardado de cada línea
cuantiza su importe base y requiere ya la moneda funcional; por eso lanzaba
`Currency code is required` y revertía la operación.

## Corrección y cobertura

La creación de la recepción ahora resuelve la moneda funcional de la compañía
antes de guardar líneas y la asigna al documento. Si la compañía no tiene una
moneda funcional configurada, la operación falla con un mensaje de validación
específico antes de persistir evidencia.

La prueba HTTP de costo de importación crea y postea una recepción, crea y
postea la factura vinculada, y después crea y postea el landed cost. Comprueba
que la recepción conserve `NIO` como moneda funcional y reconcilia cantidad,
valor de inventario, valorización, ledger de stock y GL balanceado por libro.

## Verificación

`tests/test_landed_cost_import_items_form_1435.py` pasa en Desktop SQLite,
Cloud SQLite de diagnóstico y PostgreSQL 16 con un esquema aislado. No se
crean documentos posteados mediante ORM; las operaciones recorren las rutas
HTTP con sesión autenticada y controles internos habilitados.

Este resultado cubre el escenario de capitalización de costo de importación;
no completa la auditoría general de los cinco flujos del #2438.

Refs: #2438
