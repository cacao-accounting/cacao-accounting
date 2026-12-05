# Evidencia CTM: configuración de moneda de cuenta bancaria

**Fecha:** 2026-12-05

**Refs:** #2438

**Estado:** recorrido diagnóstico; no es PASS de certificación.

## Hallazgo

La ruta HTTP para asociar una cuenta bancaria exige que `BankAccount.currency`
coincida con `Accounts.currency`. El formulario contable de alta/edición no
exponía ese campo, por lo que una cuenta bancaria GL creada desde la UI quedaba
sin moneda y no podía asociarse a la cuenta bancaria que necesita CTM. El
validador y el modelo ya soportaban la moneda; el formulario y sus rutas no
completaban la configuración.

## Ejecución persistente

Se crearon dos instalaciones SQLite en archivos temporales independientes con
`create_app()` y `database.create_all()`: una Desktop y otra Cloud diagnóstica.
En ambas se sembraron compañías, libros, período abierto, monedas, usuario y
roles sintéticos. Se autenticó al usuario admin mediante sesión Flask y se
mantuvo `INTERNAL_CONTROLS_ENFORCE=True`.

En cada instalación recorrí por Flask test client:

1. Crear una cuenta GL tipo `bank`, asignando NIO mediante
   `/accounting/account/new`.
2. Crear una cuenta bancaria y asociarla a esa cuenta GL mediante
   `/cash_management/bank-account/new`.
3. Crear por `/cash_management/payment/new` un borrador de anticipo a proveedor
   de NIO 25, sin factura asociada.

Resultados en ambas bases: las rutas respondieron redirect de éxito, la cuenta
GL y `BankAccount` conservaron moneda NIO, y `PaymentEntry` persistió como
borrador (`docstatus=0`, `is_advance=True`, saldo sin asignar NIO 25). No se
creó ni se sembró por ORM ningún documento posteado para esta reproducción.
El flujo no posteó el anticipo; solo verifica que la configuración necesaria
para iniciar el pago ya no lo bloquea.

## Corrección propuesta local

- Añadir selector de moneda al formulario de cuenta GL.
- Validar de nuevo que la moneda elegida siga activa al guardar.
- Preservar una moneda inactiva existente al editar otros campos.
- Rechazar el cambio de moneda cuando hay cuenta bancaria vinculada o historial
  GL.
- Bloquear y refrescar la cuenta GL al validar la asociación bancaria para
  evitar aprobar una moneda obsoleta por una edición concurrente.

La regresión automatizada cubre alta por HTTP en Desktop y Cloud SQLite,
asociación, borrador de anticipo, elección obsoleta, edición sin uso,
preservación de moneda inactiva y rechazo de cambio después de asociar banco.
El borrador de prueba no depende de insertar una factura posteada por ORM.
El lote relacionado, repetido después de ese ajuste, reportó 33 passed con
`pytest -n auto`.

Cloud se ejecutó solo sobre SQLite diagnóstico; PostgreSQL queda pendiente.
Los archivos temporales se eliminaron al finalizar cada ejecución.

## Controles de calidad

El lote focal quedó en 33 passed. Pasaron Black, Ruff, Flake8, mypy,
pydocstyle, complexipy (máximo 20), bandit y `pylint --errors-only` sobre los
módulos productivos modificados. Pylint sin `--errors-only` informa advertencias
preexistentes en esos módulos (incluidas funciones extensas, reimportaciones y
parámetros); no se identificó una advertencia nueva en los helpers agregados.
La ejecución de bandit terminó correctamente con una advertencia existente
`nosec` en `cacao_accounting/cli.py`.
