# Servicio central de hidratación documental

## Autoridad única

`cacao_accounting/document_flow/hydration.py` es la autoridad de hidratación
documental. Resuelve documentos fuente, valida compatibilidad, construye
cabeceras y proyecta líneas. No persiste, no postea, no calcula impuestos, no
valora inventario y no aprueba documentos.

La persistencia y el posting siguen en los servicios de negocio existentes:
`document_flow.service.create_target_document`, los servicios de compras,
ventas, bancos e inventario, y `contabilidad.posting_service`.

## Contratos públicos

### `prepare_derived_document`

```python
prepare_derived_document(
    source_type,
    source_id,
    target_type,
    *,
    purpose=None,
    payload=None,
    company=None,
    posting_date=None,
    include_lines=True,
    allow_draft=False,
) -> {
    "source": ...,
    "sources": [...],
    "spec": HydrationSpec,
    "header": {...},
    "lines": [...],
    "missing": [...],
}
```

Prepara una propuesta no persistida. La cabecera incluye compañía, tercero
con identificador y etiqueta visible, moneda transaccional, moneda funcional,
tasa resuelta para la fecha del destino y logisticas/dimensiones aplicables.
Las líneas se proyectan con cantidades pendientes y referencias de origen.

`allow_draft=True` se usa en los formularios que previsualizan un destino desde
una orden, recepción o documento en borrador. Los documentos anulados
(`docstatus == 2`) se rechazan siempre. La persistencia y el posting vuelven a
validar el estado con los servicios canónicos; la hidratación nunca postea ni
crea evidencia financiera.

### `prepare_append_source_lines`

```python
prepare_append_source_lines(
    target_type,
    target_context,
    sources,
    *,
    purpose=None,
    selected_lines=None,
    company=None,
) -> {
    "header": {...},
    "lines": [...],
    "conflicts": [...],
    "sources": [...],
    "spec": HydrationSpec,
}
```

`target_context` contiene la cabecera y las líneas ya capturadas. La operación:

- completa campos vacíos;
- conserva los valores capturados por el usuario;
- reporta conflictos de campos obligatorios;
- calcula el remanente elegible descontando lo ya incorporado al destino;
- evita duplicar líneas;
- no reconstruye ni reemplaza el documento.

El endpoint `/api/document-flow/pending-lines` devuelve `items`, `header` y
`conflicts`. El formulario envía su cabecera y líneas actuales en
`target_context`, aplica solo los campos vacíos y conserva los valores editados.
Si hay conflictos obligatorios, no aplica la carga y muestra el conflicto.

### `prepare_source_context`

Resuelve solo la cabecera común de una colección de orígenes. Se usa para
operaciones especializadas, como el pago, donde las líneas de asignación
pertenecen al servicio de pagos.

### `project_source_line`

Proyecta una línea origen al contrato canónico de líneas. `document_flow.service`
la reutiliza para `pending-lines`, `create-target` y consultas de pendientes.

## Contrato declarativo

`HydrationSpec` declara, por par origen→destino y propósito:

- tipos de origen y destino;
- propósito de la transformación;
- campo de tercero y etiqueta visible;
- reglas de cabecera (`HeaderRule`);
- reglas de línea (`LineRule`);
- campos obligatorios;
- campos preservados;
- campos recalculados;
- campos prohibidos;
- proveedor de logística del módulo;
- modo de líneas y admisión de múltiples fuentes.

Las reglas comunes se derivan del tipo destino y se complementan con el
propósito (`billing`, `receipt`, `delivery`, `order`, `credit_note`,
`debit_note`, `return`, `landed_cost`, `payment`, `reuse`). No se usa reflexión
sobre todas las columnas de SQLAlchemy ni una cadena monolítica de condicionales.

## Tasas históricas y fecha del destino

La tasa del destino se resuelve con la fecha del documento destino, no con la
tasa histórica del origen. Dos orígenes con la misma moneda transaccional y
tasas históricas distintas son compatibles; sus tasas permanecen intactas para
valoración, matching y diferencias cambiarias.

Si la moneda transaccional del destino difiere de la moneda funcional, la tasa
se busca para la fecha de destino. Si no existe, la propuesta conserva la
moneda y deja la tasa sin inventar; el posting la exigirá.

## Precedencia del payload

Los campos obligatorios heredados del origen prevalecen sobre el navegador:
compañía, moneda transaccional, moneda base, tasa, proveedor y cliente. Un
payload que intente sustituirlos se rechaza con error controlado. Los campos
editables legítimos (bodega, plantilla fiscal, observaciones, dimensiones)
pueden completarse desde el payload cuando el contrato del destino lo permite.

## Entradas migradas

| Entrada | Uso del servicio |
| --- | --- |
| `/buying/purchase-receipt/new` | `prepare_derived_document` para cabecera desde orden o recepción |
| `/buying/purchase-invoice/new` | `prepare_derived_document` para factura, notas y devoluciones |
| `/buying/import-landed-cost/new` | `prepare_derived_document` para cabecera y líneas de factura |
| `/buying/purchase-order/new` | `prepare_derived_document` para cabecera desde solicitud/cotización |
| `/sales/sales-order/new` | `prepare_derived_document` para cabecera desde solicitud/cotización |
| `/sales/delivery-note/new` | `prepare_derived_document` para cabecera desde orden o entrega |
| `/sales/sales-invoice/new` | `prepare_derived_document` para factura, notas y devoluciones |
| `/cash_management/payment/new` | `prepare_source_context` para compañía, tercero, moneda y perfil |
| `/api/document-flow/pending-lines` | `prepare_append_source_lines` vía `service.get_pending_lines` |
| `/api/document-flow/create-target` | `prepare_source_context` + `project_source_line` al persistir |
| Formularios de devolución de recepción | `pending-lines` con origen y destino `purchase_receipt` |

`/api/document-flow/source-documents` sigue siendo una consulta de catálogo y
no crea ni modifica documentos.

## Duplicaciones retiradas

- `service._line_payload` delega en `hydration.project_source_line`; la
  proyección de líneas ya no tiene dos implementaciones.
- `service._target_source_documents`, `_single_source_value` y
  `_target_source_context` fueron sustituidos por el contexto de hidratación.
- `service.get_pending_lines` delega en `prepare_append_source_lines`.
- Las cabeceras de recepción, factura de compra, costo de importación, factura
  de venta, orden de compra, orden de venta, nota de entrega y pago se
  construyen con el servicio, no con diccionarios ad hoc de cada ruta.
- `create-target` conserva su contrato persistente, pero su contexto y sus
  líneas usan el mismo núcleo.

## Pruebas de equivalencia

`tests/test_hydration_architecture_2535.py` verifica resultados observables:

- la misma orden produce la misma cabecera y línea por “crear desde” y por
  “cargar elementos desde”;
- dos tasas históricas distintas no bloquean la consolidación y la tasa del
  destino se resuelve en su fecha;
- el payload no puede sustituir tercero ni moneda;
- la preparación no crea GL;
- monedas distintas se rechazan;
- una línea ya incorporada no se duplica y el remanente parcial es correcto;
- `create-target` rechaza la manipulación del tercero.

Las regresiones funcionales previas de #2535 permanecen en
`tests/test_document_flow_hydration_2535.py`.

## Límites reales

- `stock_entry_source_header` conserva su contrato intencional: un origen sin
  moneda deja la cabecera editable y no se infiere moneda (#1874). Su cabecera
  se resuelve con `prepare_source_context` cuando el origen sí declara moneda.
- Los proveedores de logística y dimensiones siguen perteneciendo a Compras y
  Ventas; hidratación los invoca como reglas del flujo, no los reimplementa.
- La selección de líneas del frontend se valida de nuevo al persistir/postear
  con los mecanismos de Document Flow existentes.
- No se añadieron dependencias, migraciones ni cambios de esquema.

## Correcciones derivadas de la revisión QA

- Los campos obligatorios del registro se derivan de las reglas declarativas,
  no de una lista fija que solo contenía `company`.
- Las reglas de línea y los campos prohibidos tienen efecto funcional en
  `create-target`; no son metadatos decorativos.
- `create-target` recibe la fecha elegida por la persona usuaria y resuelve la
  tasa del destino con esa fecha. Si no se elige fecha, el formulario usa la
  fecha actual, conforme a la decisión de producto.
- Los orígenes de pago y cobro no se mezclan: se valida que todos compartan el
  mismo perfil de dirección.
- `import_landed_cost` se clasifica como destino de compra y conserva el
  proveedor, no un cliente.
