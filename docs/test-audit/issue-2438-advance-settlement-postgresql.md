# Cancelación de anticipo AP y neteo automático — #2438

**Fecha:** 2026-12-05  
**Motores:** SQLite y PostgreSQL 16 en esquema temporal aislado.  
**Prueba:** `tests/test_payment_advance_cloud_flow.py`.

Al habilitar la política de aplicación automática, el recorrido reveló un
bloqueo que la prueba previa no alcanzaba: el diario generado se insertaba con
estado `submitted` antes de asignarle `document_no`. El autoflush de la
consulta de cuentas detectaba ese cambio como edición de un comprobante ya
posteado. Tras mantener el diario en `draft` durante su construcción, el
posting requería que el diario derivado estuviera dentro de la autorización
aprobada del pago que originó la aplicación.

La corrección mantiene el diario en borrador hasta construir su identificador
y líneas; luego lo contabiliza mediante `approved_child_execution` ligado al
pago aprobado, y cambia el estado después de generar GL. La regresión crea y
posteada una factura de servicio válida por el servicio autorizado; crea,
aprueba y cancela el anticipo por rutas HTTP; aplica el anticipo mediante el
servicio público bajo el contexto aprobado del pago.

Se verifica saldo AP y AR/AP reabierto a NIO 25, filas GL originales
preservadas, diario de neteo cancelado, relación `advance_settlement`
revertida, contrapartidas append-only balanceadas en todos los libros y saldo
cero de la cuenta de anticipos después de la cancelación. El control negativo
confirma que un pago ordinario no se puede usar como anticipo.

Resultado conjunto con PostgreSQL habilitado: **4 passed** (dos escenarios en
SQLite y dos en PostgreSQL). Black, Ruff, Flake8, mypy (263 archivos), Pylint
errors-only, pydocstyle, complexipy (máximo 20) y `git diff --check` pasaron.

Commits: `c6bcb68a` (`test: valida anticipo AP en PostgreSQL`) y `a3efbc51`
(`fix: autoriza el neteo derivado del anticipo`).

Este recorrido no sustituye la cobertura de anticipos de cliente ni todos los
caminos de aplicación y reversión AP/AR.

Refs: #2438
