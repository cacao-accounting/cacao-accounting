# Ciclo O2C por HTTP en PostgreSQL — #2438

**Fecha:** 2026-12-05  
**Motores:** SQLite Desktop, SQLite Cloud diagnóstico y PostgreSQL 16 aislado.  
**Prueba:** `tests/test_o2c_http_lifecycle_2438.py`.

La app Flask oficial inicializa cada escenario mediante el fixture Tier 1 y
`create_all()`. Todos los documentos posteados se crean por rutas HTTP con un
cliente autenticado y `INTERNAL_CONTROLS_ENFORCE=True`. La existencia inicial
se registra mediante una recepción de inventario HTTP; no se siembran
facturas, pagos ni otros documentos posteados por ORM.

El recorrido crea una orden de venta de 8 unidades a NIO 80, entrega 3 y luego
5 unidades, factura ambas entregas por NIO 240 y NIO 400, y registra cobros de
NIO 100 y NIO 400. Incluye un intento de sobreentrega de una unidad, que no
crea documento ni cambia SLE/GL, y reenvía el submit del cobro total, que
responde HTTP 400 sin duplicar pagos o GL.

Se verifican las cantidades derivadas entregadas, el saldo de stock 2/NIO 100,
los movimientos SLE −3/NIO 150 y −5/NIO 250, saldos AR de NIO 140 y NIO 0,
`ARAPLedgerEntry.document_balance()` y balance GL por libro. No se reprodujo
una diferencia entre los motores ni un bloqueo funcional en este ciclo O2C.

Resultado: **3 passed** en la matriz Desktop SQLite, Cloud SQLite diagnóstico
y PostgreSQL Cloud. Black, Ruff, Flake8, mypy (263 archivos), Pylint
errors-only, pydocstyle, complexipy (máximo 20) y `git diff --check` pasaron.

Commit: `a80af7ef` (`test: recorre ciclo O2C HTTP en PostgreSQL`).

Este escenario cubre el ciclo comercial y de cobro seleccionado; no certifica
todos los escenarios O2C de #2426 ni reemplaza QA independiente.

Refs: #2438
