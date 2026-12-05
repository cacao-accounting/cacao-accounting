# Regresión I2F de conversión UOM — #2438

## Recorrido

tests/test_i2f_uom_transfer_http_2438.py usa la factoría Flask de pruebas,
instalaciones independientes por variante, sesión admin autenticada y
INTERNAL_CONTROLS_ENFORCE=True. El artículo, las UOM y las cuentas son datos
maestros sintéticos; recepción, transferencia y sobretransferencia pasan por
rutas HTTP. Ningún documento posteado se crea por ORM.

La conversión configurada es 1 caja = 12 unidades base. La recepción de 2 cajas
a NIO 120 por caja debe producir 24 unidades/NIO 240. El traslado de una caja
debe dejar 12 unidades/NIO 120 en cada bodega y generar dos movimientos de
stock valorizados en ±NIO 120.

## Invariantes verificados

- Cantidad comercial, cantidad base, tarifa e importe en las líneas.
- StockBin, movimientos del Stock Ledger y capas de valoración.
- Valor por libro de cada movimiento de stock y débitos/créditos GL balanceados
  en cada libro activo.
- Una transferencia de 2 cajas, cuando queda solo 1, permanece en borrador y
  no agrega GL, Stock Ledger ni variaciones de bins.

## Resultado

Desktop SQLite, Cloud SQLite de diagnóstico y Cloud PostgreSQL 16: **3 passed**.
La prueba no cambia el código productivo ni el estado de certificación de #2465
o del Master Tracker #2426.

Refs: #2438 #2465
