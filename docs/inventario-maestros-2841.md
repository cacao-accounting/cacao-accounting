# Inventario de operaciones de maestros — #2841

Estado: **en verificación**. Las altas y ediciones inventariadas se resuelven en
funciones Python reutilizables que reciben datos explícitos, usan la identidad
confiable del actor (`current_audit_actor`), aplican las reglas de negocio y la
auditoría del core y no dependen de `request`, CSRF, `flash`, renderizado ni
respuestas HTTP. Las vistas web conservan sesión, CSRF, módulo habilitado,
permisos por rol/compañía, lectura del formulario, mensajes, plantillas,
redirecciones, caché y los límites de transacción (`commit`/`rollback`).

La mayoría de los servicios no confirman ni revierten la transacción: el
llamador controla la atomicidad. Los servicios heredados de caja chica y mapeo
de libros conservan su parámetro `_commit`/`commit` por compatibilidad con
consumidores existentes; la ruta web y los servicios headless nuevos usan
`_commit=False`/`commit=False` y confirman en la ruta.

## Decisión de alcance headless

La persona responsable definió Compras, Ventas, Inventario y Bancos como
módulos operativos que deben poder utilizarse sin interfaz web. La
configuración global y, en general, Contabilidad quedan fuera de su
exposición headless; la configuración del sistema corresponde a una
persona. Los servicios internos existentes no autorizan por sí solos
su exposición. La matriz de maestros no demuestra por sí sola la
cobertura completa de los flujos operativos.

La sección de Contabilidad se conserva únicamente como inventario de las rutas
y servicios web existentes. Sus operaciones no forman parte de la cobertura ni
de la exposición headless aceptada para este issue.

## Matriz de maestros

Las rutas son relativas al prefijo del blueprint. Los servicios indicados son el
punto de escritura compartido final entre la vista web y el consumidor interno.

### Terceros

| Maestro o configuración | Alta | Edición / acciones | Servicio compartido | Pruebas |
| --- | --- | --- | --- | --- |
| Proveedor | compras `/supplier/new` | `/supplier/<id>/edit` | `create_supplier`, `update_supplier` | `test_master_data_service_parity_2841.py`, `test_master_company_mapping_2841.py`, `test_supplier_create_inactive.py` |
| Cliente | ventas `/customer/new` | `/customer/<id>/edit` | `create_customer`, `update_customer` | `test_master_data_service_parity_2841.py`, `test_master_company_mapping_2841.py` |
| Configuración de tercero por compañía | compras/ventas `/<rol>/<id>/company-settings` | misma ruta | `save_party_company_settings` (`upsert_party_company_settings_rows`) | `test_party_master_service_2841.py`, `test_party_company_settings_validation.py`, `test_party_dual_role_preserves_customer_preferences.py` |
| Contactos y direcciones de terceros | `/<rol>/<id>/contacts`, `/<rol>/<id>/addresses` | `.../edit`, `.../deactivate` | `save_party_contact`, `deactivate_party_contact_authorized`, `save_party_address`, `deactivate_party_address_authorized` | `test_party_master_service_2841.py`, `test_party_shared_contact_deactivate_1551.py`, `test_party_contact_email_validation.py` |
| Roles cruzados cliente/proveedor | `/<rol>/<id>/habilitar-*` | `.../deshabilitar-*` | `toggle_party_role` | `test_party_master_service_2841.py`, `test_party_role_audit.py` |

Validaciones compartidas: actor activo, acción del módulo, alcance de compañías
del tercero y de las compañías enviadas, nombre, identidad fiscal única, grupo
compatible, correo de contacto, compartido entre compañías y bloqueo de cambios
de rol inválidos. Efectos: tercero, filas por compañía, contactos, direcciones y
auditoría en la misma transacción.

### Inventario

| Maestro o configuración | Alta | Edición | Servicio compartido | Pruebas |
| --- | --- | --- | --- | --- |
| Artículo y conversiones | inventario `/item/new` | `/item/<id>/edit` | `create_item_with_uoms`, `update_item_with_uoms` | `test_item_master_service_2841.py`, `test_item_edit_company_scope.py`, `test_item_operational_uom_conversion.py`, `test_item_uom_edit_2721.py` |
| Unidad de medida | inventario `/uom/new` | no existe ruta de edición | `create_uom` | `test_uom_master_service_2841.py`, `test_inventory_master_duplicate_codes.py` |
| Bodega y cuentas por compañía | inventario `/warehouse/new` | no existe ruta de edición | `create_warehouse` | `test_warehouse_master_service_2841.py`, `test_warehouse_account_validation.py`, `test_warehouse_inventory_account_validation.py` |
| Lote | inventario `/batch/new` | no existe ruta de edición | `create_batch` | `test_batch_master_service_2841.py`, `test_inventory_batch_creation_race.py`, `test_inventory_batch_company_scope.py` |

Validaciones compartidas: actor y permiso de creación/edición, alcance de
compañía, campos obligatorios, unicidad de códigos/lotes, referencias activas,
UOM y conversiones, cuentas de inventario/gasto/ingreso/COGS, centro de costo,
dimensiones, controles históricos y edición parcial en artículo. Efectos:
artículo y filas asociadas (conversiones, cuentas), bodega y cuentas por
compañía, lote y auditoría. No se mueve stock ni se postea contabilidad como
efecto de un alta/edición de maestro.

### Tesorería

| Maestro o configuración | Alta | Edición / acciones | Servicio compartido | Pruebas |
| --- | --- | --- | --- | --- |
| Banco | bancos `/bank/new` | `/bank/<id>/edit`, `/bank/<id>/toggle-active` | `create_bank`, `update_bank` | `test_bank_master_service_2841.py`, `test_bank_crud.py` |
| Cuenta bancaria y numeración | bancos `/bank-account/new` | `/bank-account/<id>/numbering-config` | `create_bank_account`, `save_bank_account_numbering_configs` | `test_bank_account_petty_cash_2841.py`, `test_bank_account_form_validation.py`, `test_bank_account_reference_validation.py`, `test_bank_numbering_conflict_feedback.py`, `test_bank_numbering_csrf.py` |
| Caja chica | bancos `/petty-cash/new` | `/petty-cash/<id>/edit`, `.../default`, `.../toggle` | `create_petty_cash_fund`, `update_petty_cash_fund`, `set_petty_cash_fund_default`, `toggle_petty_cash_fund` | `test_bank_account_petty_cash_2841.py`, `test_petty_cash_account_change_history_1264.py`, `test_petty_cash_custodian_close_2719.py`, `test_petty_cash_edit_name_conflict.py` |

Validaciones compartidas: actor y acción de Tesorería, compañía autorizada,
banco/moneda/cuenta GL activos y compatibles, tipo de cuenta, longitudes,
nombre único de caja chica, cuenta contable de caja chica, custodio con acceso
a Tesorería, arqueo aprobado para cambio de custodio, historial de movimientos y
configuración de numeración por tipo de pago. Efectos: banco, cuenta bancaria
con sus cinco configuraciones de numeración, caja chica y auditoría con
instantáneas.

### Contabilidad — inventario informativo fuera del alcance headless

| Maestro o configuración | Alta | Edición / acciones | Servicio compartido | Pruebas |
| --- | --- | --- | --- | --- |
| Moneda | contabilidad `/currency/new` | `/currency/<code>/edit`, `/currency/<code>/toggle-active` | `nueva_moneda`, `editar_moneda`, `currency_toggle_active` | `test_accounting_master_services_2841.py`, pruebas existentes de moneda/`CurrencyGuard` |
| Compañía | contabilidad `/entity/new` | `/entity/edit/<id>`, `set_active`, `set_inactive`, `set_default` | `nueva_entidad`, `editar_entidad`, `inactivar_entidad`, `activar_entidad`, `predeterminar_entidad` | `test_accounting_master_services_2841.py`, pruebas existentes de entidad/alta de compañía |
| Unidad de negocio | contabilidad `/unit/new` | `/unit/<id>/edit` | `nueva_unidad`, `editar_unidad` | `test_accounting_master_services_2841.py`, pruebas existentes de jerarquía de unidades |
| Libro contable | contabilidad `/book/new` | `/book/edit/<id>` | `nuevo_libro`, `editar_libro` | `test_accounting_master_services_2841.py`, pruebas existentes de libros/multilibro |
| Cuenta contable | contabilidad `/account/new` | `/account/<id>/edit` | `nueva_cuenta`, `editar_cuenta` | `test_accounting_master_services_2841.py`, pruebas existentes de catálogo de cuentas |
| Centro de costo | contabilidad `/costs_center/new` | `/costs_center/<id>/edit` | `nuevo_centro_costo`, `editar_centro_costo` | `test_accounting_master_services_2841.py`, pruebas existentes de centros de costo |
| Proyecto | contabilidad `/project/new` | `/project/<id>/edit` | `nuevo_proyecto`, `editar_proyecto` | `test_accounting_master_services_2841.py`, pruebas existentes de proyectos |
| Año fiscal | contabilidad `/fiscal_year/new` | `/fiscal_year/<id>/edit` | `fiscal_year_new`, `fiscal_year_edit` | `test_accounting_master_services_2841.py`, pruebas existentes de años fiscales |
| Período contable | contabilidad `/accounting_period/new` | `/accounting_period/<id>/edit` | `accounting_period_new`, `accounting_period_edit` | `test_accounting_master_services_2841.py`, pruebas existentes de períodos |
| Tasa de cambio | contabilidad `/exchange/new` | `/exchange/<id>/edit` | `nueva_tasa_cambio`, `editar_tasa_cambio` | `test_accounting_master_services_2841.py`, pruebas existentes de tasas |
| Serie de numeración | contabilidad `/naming-series/new` | `/naming-series/<id>/edit`, `toggle-default`, `toggle-active`, `delete` | `naming_series_new`, `naming_series_edit`, `naming_series_toggle_default`, `naming_series_toggle_active`, `naming_series_delete` | `test_accounting_master_services_2841.py`, pruebas existentes de series |
| Contador externo | contabilidad `/external-counter/new` | `/external-counter/<id>/edit`, `toggle-active` | `external_counter_new`, `external_counter_edit`, `external_counter_toggle_active` | `test_accounting_master_services_2841.py`, pruebas existentes de contadores externos |
| Clasificación de flujo de efectivo | contabilidad `/cash-flow-config` | misma ruta | `guardar_clasificacion_flujo_efectivo` | `test_accounting_master_services_2841.py`, pruebas existentes de flujo de efectivo |

Validaciones compartidas: actor administrador de Contabilidad cuando aplica,
permisos de creación/edición/eliminación, acceso a la compañía anterior y nueva,
compañía habilitada, unicidad de códigos por compañía, referencias activas
(moneda, libro, cuenta padre, cuenta de capitalización, año fiscal), jerarquía
sin ciclos, cambios de compañía/moneda bloqueados con historial contable,
moneda activa para libros activos, tasas positivas y únicas, fechas válidas,
períodos no solapados y series/contadores con alcance y predeterminado único.
Efectos: registro maestro, datos asociados (configuración de compañía, cuentas
por compañía, secuencias, mapas de series, acceso de administradores al crear
compañía) y auditoría en la misma transacción.

### Administración y catálogos fiscales/comerciales

| Maestro o configuración | Alta | Edición / acciones | Servicio compartido | Pruebas |
| --- | --- | --- | --- | --- |
| Lista de precios | admin `/settings/price-lists` | `/settings/price-lists/<id>` | `create_price_list`, `update_price_list` | `test_price_list_master_service_2841.py`, `test_price_list_reference_validation.py`, `test_price_list_revoked_role.py` |
| Precio de artículo | admin `/settings/item-prices` | `/settings/item-prices/<id>` | `create_item_price`, `update_item_price` | `test_admin_catalog_master_service_2841.py`, `test_admin_price_forms_csrf.py`, `test_item_price_nonnegative.py`, `test_item_price_quick_edit_concurrency.py` |
| Condición de pago | admin `/settings/payment-terms` | misma ruta (guardar/alternar) | `save_payment_terms`, `toggle_payment_terms` | `test_payment_terms_master_service_2841.py`, `test_party_payment_terms_2720.py` |
| Grupo de terceros | admin `/settings/party-groups` | `/settings/party-groups/<id>/edit`, `.../toggle` | `create_party_group`, `update_party_group`, `toggle_party_group` | `test_party_group_master_service_2841.py`, `test_party_group_type_change_guard.py`, `test_party_group_type_concurrency_2271.py` |
| Impuesto o cargo | admin `/settings/taxes` | no existe ruta de edición | `create_tax` | `test_admin_catalog_master_service_2841.py`, `test_admin_tax_type_validation.py`, `test_admin_reference_validation_2324.py` |
| Plantilla de impuestos y líneas | admin `/settings/tax-templates`, `/<id>/items` | no existe ruta de edición | `create_tax_template`, `create_tax_template_item` | `test_admin_catalog_master_service_2841.py`, `test_tax_template_applicability.py`, `test_tax_template_sequence_validation.py`, `test_tax_template_item_behavior_validation.py` |
| Regla fiscal | admin `/settings/tax-rules` | `/settings/tax-rules/<id>/edit`, `<id>/deactivate` | `save_tax_rule`, `deactivate_tax_rule_authorized` | `test_admin_catalog_master_service_2841.py`, pruebas existentes de reglas fiscales |
| Regla de mapeo entre libros | admin `/settings/ledger-mapping-rules` | `/settings/ledger-mapping-rules/<id>/deactivate` | `save_ledger_mapping_rule`, `deactivate_ledger_mapping_rule_authorized` | `test_admin_catalog_master_service_2841.py`, `test_ledger_mapping_rule_concurrency.py` |
| Tipos y valores de dimensión | admin `/settings/dimensions` | acciones de activación | `create_dimension_type`, `create_dimension_value`, `toggle_dimension` | `test_dimension_master_service_2841.py`, `test_dimension_value_uniqueness_1340.py` |

Validaciones compartidas: actor administrador o editor autorizado de precios,
alcance de compañía, referencias activas y compatibles, duplicados por
criterios exactos, bloqueo de lista y sustitución de predeterminado, control de
versión optimista de precio, estructura de descuentos, tipo de grupo y
compatibilidad de terceros, aplicabilidad de impuestos a la plantilla, enums y
rangos fiscales, unicidad normalizada de dimensiones y dirección primario→
secundario de reglas de mapeo. Efectos: catálogo, datos asociados y auditoría;
los servicios no confirman la transacción del llamador.

## Exclusiones justificadas

- **Documentos operativos y evidencia**: comprobantes, facturas, órdenes,
  recepciones, entregas, pagos, transferencias, movimientos de inventario,
  conciliaciones, cierres y revaluaciones no son datos maestros y conservan sus
  flujos de negocio y servicios propios. La cobertura headless de los módulos
  operativos debe verificarse por separado; esta matriz no la certifica.
- **Seguridad y acceso**: altas/ediciones de usuarios, contraseñas, asignación de
  roles/permisos, accesos por compañía, desbloqueo de sesiones y matriz de
  aprobación son administración de identidad/acceso; conservan su flujo web con
  sesión/CSRF y no forman parte de los catálogos operativos consumidos por MCP.
- **Configuración global o de módulo**: idioma, módulos habilitados, correo,
  validación externa de documentos, valoración de inventario, conciliación de
  compras/ventas, control presupuestario, cuentas predeterminadas y seguridad de
  sesión son ajustes de configuración, no altas/ediciones de un maestro.
- **Importaciones masivas** de precios y tasas: son procesos de carga por lote
  que ya delegan en servicios de importación dedicados; no se clasifican como
  alta/edición individual de un maestro.

## Verificación

Las pruebas focalizadas nuevas viven en:

- `tests/test_master_data_service_parity_2841.py`
- `tests/test_master_company_mapping_2841.py`
- `tests/test_party_master_service_2841.py`
- `tests/test_item_master_service_2841.py`
- `tests/test_uom_master_service_2841.py`
- `tests/test_warehouse_master_service_2841.py`
- `tests/test_batch_master_service_2841.py`
- `tests/test_bank_master_service_2841.py`
- `tests/test_bank_account_petty_cash_2841.py`
- `tests/test_admin_catalog_master_service_2841.py`
- `tests/test_dimension_master_service_2841.py`
- `tests/test_party_group_master_service_2841.py`
- `tests/test_payment_terms_master_service_2841.py`
- `tests/test_price_list_master_service_2841.py`
- `tests/test_accounting_master_services_2841.py`

Cubren paridad web/servicio, alta y edición parcial, errores sin escrituras
parciales, duplicados, referencias inválidas, permisos/actor anónimo o sin
compañía, intentos cruzados entre compañías, rollback y auditoría. Los controles
de formato, lint, tipos, docstrings, complejidad y pruebas se ejecutaron con el
entorno `.venv` del proyecto; SQLite es la verificación local y PostgreSQL Cloud
queda sujeto a la disponibilidad del motor en CI.

## Confirmación de borradores operativos

Las vistas de Compras, Ventas e Inventario comparten las validaciones y los
efectos de confirmación con los servicios de cada módulo en `submission.py`.
La vista conserva el control de sesión, CSRF, mensajes y revisión humana.
Los consumidores autorizados del canal MCP llaman a
`document_flow.operational_submission.submit_operational_draft` con tipo,
identificador, compañía y una función de revalidación de la credencial.
El consumidor debe confirmar el resultado y la reserva de idempotencia en
la misma transacción, y revertir ambos ante cualquier excepción.

La confirmación admite solicitudes, órdenes y facturas ordinarias de compra
y venta, recepciones de compra, notas de entrega y movimientos de entrada,
salida y traslado. No procesa solicitudes de aprobación pendientes, ajustes,
devoluciones, cobros, pagos, comprobantes manuales ni operaciones bancarias.
La contabilización automática asociada sigue a cargo del motor del core.

Al habilitar el motor de revisión desde la matriz de aprobaciones, se
renueva `approval_delegation_epoch_<compañía>` dentro de la misma transacción.
Los consumidores deben asociar la activación a esa versión y volver a
solicitarla si cambia. La versión no otorga permisos ni reemplaza la
verificación de elegibilidad. La persistencia usa la configuración existente.
