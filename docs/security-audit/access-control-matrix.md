# Matriz de control de acceso

Base: `Permisos` (`cacao_accounting/auth/permisos.py`), `RolesAccess`, `RolesUser`,
`UserCompanyAccess` y `Entity.enabled`. La autorización se evalúa en el backend en cada
petición; ocultar una opción en la interfaz no concede ni retira acceso.

## Modelo

- **Usuario → Roles → Permisos por módulo.** Un usuario puede tener varios roles activos;
  prevalece la concesión si cualquiera de sus roles activos otorga el permiso.
- **Clasificación del usuario:** `admin`, `system`, `customer`, `supplier`. La clasificación
  `admin` o el rol `admin` activo concede todos los permisos en Desktop; en Cloud el acceso a
  compañías se limita a `UserCompanyAccess`.
- **Compañía:** toda operación de negocio exige una compañía autorizada y habilitada. La
  compañía enviada por el cliente nunca se usa sin `tiene_acceso_compania()`.
- **Portal:** el usuario `customer`/`supplier` solo consulta sus propios documentos de su
  compañía y requiere el tercero y el vínculo `CompanyParty` activos.
- **Módulos:** `accounting`, `cash`, `purchases`, `inventory`, `sales`, `imports`, `admin`.
  Un módulo deshabilitado no expone sus rutas.

## Acciones disponibles

`access`, `view` (consultar/listar), `create`, `edit`, `update` (actualizar/corregir),
`delete`, `set_null` (anular), `approve` (autorizar), `close` (cerrar), `setup` (configurar),
`import_`, `report` (reportes), `request` (solicitar), `validate` (validar). Los alias
`validar_solicitud` y `corregir` mapean a `validate` y `update`.

## Roles predeterminados

Generado desde `cargar_permisos_predeterminados()`.

| Rol | Módulo | Rango aprobación | Permisos |
| --- | --- | --- | --- |
| `admin` | todos | - | Todos (código administrativo) |
| `purchasing_manager` | purchases | 3 | access, update, set_null, approve, bi, close, setup, view, create, edit, import_, report, request, validate |
| `purchasing_auxiliar` | purchases | 2 | access, update, bi, view, create, edit, report, request |
| `purchasing_user` | purchases | 1 | access, view, request |
| `accounting_manager` | accounting | 3 | access, update, set_null, approve, bi, close, setup, view, create, edit, import_, report, request, validate |
| `accounting_auxiliar` | accounting | 2 | access, update, bi, view, create, edit, report, request |
| `accounting_user` | accounting | 1 | access, view, request |
| `inventory_manager` | inventory | 3 | access, update, set_null, approve, bi, close, setup, view, create, edit, import_, report, request, validate |
| `inventory_auxiliar` | inventory | 2 | access, update, bi, view, create, edit, report, request |
| `inventory_user` | inventory | 1 | access, view, request |
| `head_of_treasury` | cash | 3 | access, update, set_null, approve, bi, close, setup, view, create, edit, import_, report, request, validate |
| `auxiliar_of_treasury` | cash | 2 | access, update, bi, view, create, edit, report, request |
| `user_of_treasury` | cash | 1 | access, view, request |
| `sales_manager` | sales | 3 | access, update, set_null, approve, bi, close, setup, view, create, edit, import_, report, request, validate |
| `sales_auxiliar` | sales | 2 | access, update, bi, view, create, edit, report, request |
| `sales_user` | sales | 1 | access, view, request |
| `comptroller` | accounting, cash, purchases, inventory, sales, imports | - | access, view, report |
| `business_analyst` | accounting, cash, purchases, inventory, sales, imports | - | access, view, bi, report |
| `customer` | portal | - | Consulta de sus documentos |
| `supplier` | portal | - | Consulta de sus documentos |

En todos los módulos el perfil *manager* (rango 3) puede aprobar, cerrar, configurar,
importar y validar; el *auxiliar* (rango 2) crea y edita sin aprobar ni cerrar; el *user*
(rango 1) solo consulta y solicita. Ningún rol predeterminado tiene `delete`.

## Restricciones por compañía

- Cloud: el acceso se deriva exclusivamente de `UserCompanyAccess` con `Entity.enabled`.
  La clasificación `admin` no concede compañías implícitas.
- Desktop: administrador con una única compañía; el resto de usuarios queda limitado a sus
  asignaciones.
- El módulo del documento y la compañía del documento se validan juntos
  (`exige_acceso_compania`, `exige_acceso_compania_cualquiera`).
- Los terceros son globales; su visibilidad exige un vínculo `CompanyParty` activo en una
  compañía autorizada.
- Las plantillas de impresión con `company_code` exigen concesión explícita en Cloud para crear,
  editar, duplicar, publicar, archivar, marcar predeterminada, ver versiones y previsualizar
  (SEC-017); las plantillas globales (`company_code=None`) son configuración del sistema y solo
  requieren administración de impresión. Esa administración sigue la política general de
  `/admin`: clasificación `admin` o rol `admin` activo, siempre con el usuario activo
  (SEC-023). El listado y los formularios filtran metadatos de compañías no concedidas.
- Excepción documentada: el listado de cierres fiscales conserva alcance global para el
  administrador (#1315), por ser una operación de cierre del sistema.

## Segregación de funciones

- `approval_rank` (1–3) por módulo: el motor de aprobaciones exige el rango de la política
  del documento y excluye al creador, al modificador y al solicitante de la aprobación
  (`approval_policy.build_policy`).
- El principio de cuatro ojos se aplica en los flujos con matriz de aprobación; no existe
  bypass por defecto.
- Los roles de compras y ventas no reciben ni despachan inventario; solo almacén opera
  recepciones y entregas.

## Evidencia de pruebas (positivas y negativas)

La suite incluye, entre otras: `test_accounting_action_permission.py`,
`test_admin_role_permission_concurrency.py`, `test_admin_user_roles_integrity.py`,
`test_cloud_admin_company_scope.py`, `test_disabled_company_access_guard.py`,
`test_document_flow_read_access.py`, `test_document_tree_node_permissions.py`,
`test_permissions_validate_request.py`, `test_portal_access_alignment.py`,
`test_purchase_sourcing_authorization.py`, `test_search_select_module_permission.py`,
`test_search_select_user_company_scope.py`, `test_task_status_authorization.py`,
`test_delivery_note_inventory_authorization.py` y
`test_sales_detail_cta_permissions.py`.

Estas pruebas ejercen los mecanismos reales de sesión y permisos, no sustitutos simulados,
y verifican tanto la operación legítima como el rechazo cuando falta compañía, módulo,
permiso o vínculo con el tercero.

## Configuración contable (cuarta revisión)

- `_accounting_company_scope` mantiene el bypass administrativo solo en Desktop.
  En Cloud, administradores y usuarios operan únicamente compañías concedidas;
  la excepción global del listado de cierres fiscales (#1315) es explícita y no
  se aplica a otros listados.
- Series de numeración y contadores externos se listan y editan solo en
  compañías autorizadas. Las series globales (`company=None`) siguen visibles,
  pero su escritura exige administración del sistema. Un contador no puede
  vincularse a una serie de otra compañía.
- Crear compañías y cambiar la compañía predeterminada global exige
  administración del sistema en Cloud. El detalle, la edición, la activación,
  la inactivación y la eliminación de una entidad validan la compañía del
  registro.
- Los listados de comprobantes y revalorizaciones aplican el alcance de la
  compañía y rechazan con 403 un filtro explícito no concedido.
- Evidencia: `tests/test_accounting_config_company_scope.py`.

## Redirecciones internas

- `safe_internal_redirect_path` (`cacao_accounting/redirects.py`) es el único
  saneador para parámetros `next`: exige una única barra inicial, rechaza
  esquema, autoridad, barras invertidas y controles C0/C1 en el valor y en su
  forma decodificada. Lo usan el cambio de compañía y el flujo de caja.
- Evidencia: `tests/test_auth_open_redirect.py`.
