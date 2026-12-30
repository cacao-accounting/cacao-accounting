# Servicio público de cobro de Bancos

`cacao_accounting.bancos.collection_service` expone la creación y el posteo de
cobros fuera de una petición HTTP. También se reexporta desde
`cacao_accounting.bancos.services`:

- `create_customer_collection(CollectionRequest(...)) -> PaymentEntry`
- `create_payment(payload, ...) -> PaymentEntry`
- `submit_payment(payment, ...) -> PaymentEntry`

## Contrato de cobro

`create_customer_collection` recibe un `CollectionRequest` con compañía, actor,
una `BankAccount` activa y autorizada (`bank` o `cash`), moneda, importe,
referencia y la factura de venta
aplicada. Opcionalmente acepta `destination_account_id` para una cuenta contable
explícita validada (por ejemplo el puente de tarjetas del POS) y
`mode_of_payment_code` para conservar el código del medio POS en el documento,
manteniendo siempre la identidad de la `BankAccount` para validaciones y
posting. Valida la factura aprobada de la compañía y su cliente, bloquea la
cuenta y la factura con `FOR UPDATE`, y delega en las mismas validaciones,
numeración, creación de `PaymentReference`/`DocumentRelation`, huella fiscal,
auditoría (`log_create`/`log_submit`) y posting (`submit_document`) de Bancos.
No usa `request`, CSRF, sesión, `flash`, plantillas ni redirecciones y **no hace
commit ni rollback**.

El llamador conserva la transacción: factura, cobro, GL, subledger AR/AP y la
reserva de idempotencia se confirman o revierten juntos.

## Autorización

- `authorization="cash"`: exige permisos de Tesorería (`crear`; `autorizar`
  cuando `post=True`) y acceso a la compañía.
- `authorization="pos"`: permite la autorización POS explícita verificando el
  módulo `pos` (`crear`) y el acceso a la compañía mediante Ventas, sin conceder
  roles generales de Bancos. El posting se ejecuta bajo el alcance autorizado
  del cobro.
- La identidad se resuelve desde el `User` persistido; un `actor_id` ausente,
  inactivo o sin permiso produce `CollectionAuthorizationError`
  (`PermissionError`).

## Idempotencia y concurrencia

- `idempotency_key` opcional se reserva con un upsert atómico en
  `CacaoConfig` (clave derivada de actor, compañía y clave; huella SHA-256 del
  payload normalizado, incluidas la cuenta de destino y el código de medio
  explícitos). Un reintento con la misma clave y huella devuelve el pago
  existente; una huella distinta produce `CollectionConflictError`.
- Si el llamador revierte, la reserva se revierte con el pago y el reintento
  posterior puede ejecutarse.
- Las facturas y cuentas se bloquean con `SELECT ... FOR UPDATE` en PostgreSQL
  y la escritura se serializa en SQLite; el bloqueo de la factura y la
  revalidación de saldo impiden aplicar dos cobros concurrentes sobre el mismo
  saldo. La numeración conserva los bloqueos canónicos de series/chequeras.

## Errores

- `CollectionAuthorizationError` (`PermissionError`): actor, canal o compañía
  no autorizados.
- `CollectionError` (`ValueError`): validaciones de negocio, como factura
  inexistente/no aprobada/ajena, cuenta inactiva/ajena, moneda inválida,
  importe inválido, referencia no aplicable o período cerrado.
- `CollectionConflictError` (`CollectionError`): conflicto de idempotencia o
  conflicto documental (por ejemplo referencia en disputa o compañía cruzada).
- `PostingError`: error de contabilización del motor contable.

El servicio no revierte la sesión ante excepción; el llamador debe ejecutar
`rollback` y, si corresponde, devolver el error de negocio de su canal.

## Integración web y POS

La ruta web `/cash_management/payment/new` llama a `create_payment` con
`post=False` y conserva sus permisos, mensajes, plantilla, commit y
redirección; `/payment/<id>/submit` llama a `submit_payment`. El POS usa
`create_customer_collection` con `authorization="pos"` para mantener factura y
cobro en la misma transacción y debe seleccionar explícitamente una cuenta
`BankAccount` válida en sus medios de pago, sin inferirla desde una cuenta GL.
