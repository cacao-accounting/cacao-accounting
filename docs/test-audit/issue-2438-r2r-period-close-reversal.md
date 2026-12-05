# Evidencia exploratoria R2R: cierre y reversión interperíodo

**Fecha:** 2026-12-05

**Refs:** #2438; escenarios de referencia #2477 y #2478

**Estado:** recorrido diagnóstico en SQLite; no es PASS de certificación. Los
escenarios de referencia conservan su estado `needs-review`.

## Entorno y ejecución

Se usaron dos SQLite persistentes e independientes con el esquema creado por
`create_app()`/`create_all()`: Desktop (`MODO_ESCRITORIO=True`) y Cloud
diagnóstico (`MODO_ESCRITORIO=False`). En ambos casos se autenticó al usuario
admin sintético mediante Flask test client y se mantuvo
`INTERNAL_CONTROLS_ENFORCE=True`. No se usaron datos ni conexiones reales.

Las rutas HTTP de Contabilidad crearon y postearon un asiento balanceado de
NIO 100 en mayo, distribuido en los libros `DEFAULT_BOOK` y `NIIF`. También se
intentaron asientos descuadrados y líneas contra una cuenta de grupo: ambos se
rechazaron sin incremento de borradores, GL ni AuditTrail.

## Cierre mensual

El primer intento no pudo ejecutar revaluación: la compañía sintética no tenía
configuradas las cuentas de ganancia y pérdida cambiaria no realizadas. El
cierre quedó abierto y registró el control como `failed`; el mensaje fue
`No existe cuenta de ganancia cambiaria no realizada configurada.` Esto fue
una precondición incompleta del escenario, no una falla de la ruta de cierre.

Se crearon las dos cuentas sintéticas y se asignaron desde las rutas de catálogo
y configuración de cuentas predeterminadas. Al repetir los controles, la
revaluación y capitalización pasaron, las plantillas recurrentes quedaron
`skipped` al no existir plantillas aplicables, y los controles de integridad
contable y submayores pasaron. El cierre mensual puso `run_status=closed` y
`is_closed=True` en ambos modos.

## Período cerrado y reversión

Tras cerrar mayo, la ruta permitió guardar un nuevo borrador de ese período.
Al intentar postearlo devolvió el mensaje de período cerrado; el estado siguió
`draft` y el intento no añadió líneas GL ni documentos. Por tanto, el borrador
editable no evade el control de posteo.

Se creó junio mediante la ruta de períodos contables. La reversión del asiento
posteado de mayo, con fecha 2026-06-15 y motivo, se creó como borrador y se
posteó por HTTP en Desktop y Cloud. Cada reversión añadió cuatro líneas GL (dos
libros), asignadas al período abierto de junio. Las líneas originales de mayo
se conservaron y las de reversión invirtieron débitos/créditos por cuenta y
libro; la suma débito menos crédito de la reversión fue cero.

## Propuesta local

No propongo modificar el core por este recorrido: las protecciones de período,
la atomicidad del posteo y la reversión entre períodos funcionaron. Para
reproducir el cierre de forma útil, el escenario automatizado debe crear y
asignar las cuentas cambiarias no realizadas antes de ejecutar el control. La
validación debe conservar la configuración ausente como caso negativo y
confirmar que el cierre permanezca abierto hasta que el requisito se satisfaga.

Cloud se probó solo sobre SQLite; la validación PostgreSQL sigue pendiente. Esta
evidencia es exploratoria y no modifica el estado de #2426 ni sus escenarios.
