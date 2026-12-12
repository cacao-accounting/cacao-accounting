# Hallazgos de la auditoría de seguridad

Registro por hallazgo. No contiene credenciales reales ni datos de clientes.
Severidades: Crítica, Alta, Media, Baja, Informativa.

---

## SEC-001 · Redirección abierta en el cambio de compañía

- **Categoría:** OWASP A01 / CWE-601 (Open Redirect)
- **Severidad:** Media
- **Componente:** `cacao_accounting/auth/__init__.py::_safe_redirect_target` (ruta `/auth/company`)
- **Causa raíz:** la validación solo comprobaba `startswith("/")` y no `startswith("//")`.
  Valores como `/\evil.example` o variantes codificadas (`/%5c...`, `/%2f%2f...`) pasaban.
  Los navegadores normalizan la barra invertida a `/` en esquemas especiales y el destino
  termina siendo un host externo.
- **Impacto:** phishing dirigido desde un enlace legítimo del dominio de la aplicación.
- **Reproducción controlada:** petición autenticada a `/auth/company?next=/\evil.example`
  responde `Location: /\evil.example`.
- **Corrección:** se rechazan barras invertidas, caracteres de control y variantes
  decodificadas que comiencen con `//`; se valida también el resultado de `unquote`.
- **Prueba de regresión:** `tests/test_auth_open_redirect.py`.
- **Commit:** `cdc63481` (ver `progress.md`).
- **Estado final:** Corregido.

---

## SEC-002 · Enumeración de usuarios por temporización en el login

- **Categoría:** OWASP A07 / CWE-208 (Observable Timing Discrepancy)
- **Severidad:** Baja
- **Componente:** `cacao_accounting/auth/helpers.py::autenticar_usuario`
- **Causa raíz:** un usuario inexistente o inactivo retornaba de inmediato, mientras un
  usuario existente ejecutaba Argon2 (decenas de milisegundos). La diferencia de tiempo
  permite distinguir qué nombres de usuario existen.
- **Impacto:** facilita fuerza bruta dirigida y credential stuffing.
- **Reproducción controlada:** medición comparativa de tiempos entre usuario válido con
  clave incorrecta y usuario inexistente.
- **Corrección:** se ejecuta siempre una verificación señuelo contra un hash Argon2 cuando
  el usuario no existe; el estado `active` se evalúa después de verificar el hash.
- **Prueba de regresión:** `tests/test_login_user_enumeration_timing.py`.
- **Commit:** `10621af6` (ver `progress.md`).
- **Estado final:** Corregido.

---

## SEC-003 · El cambio de contraseña propio no revocaba otras sesiones

- **Categoría:** OWASP A07 / CWE-613 (Insufficient Session Expiration)
- **Severidad:** Media
- **Componente:** `cacao_accounting/auth/__init__.py::_handle_password_change`
- **Causa raíz:** se actualizaba el hash y se hacía commit, pero no se incrementaba
  `auth_version` ni se limpiaba el token de API persistido. Una cookie robada o una
  credencial API anterior seguían siendo válidas.
- **Impacto:** persistencia de acceso tras una rotación de contraseña.
- **Reproducción controlada:** dos sesiones del mismo usuario; tras cambiar la clave en una,
  la otra continuaba autenticada.
- **Corrección:** se incrementa `auth_version`, se limpia `token`, se actualiza la versión
  en la sesión actual y se conserva únicamente la sesión que hizo el cambio.
- **Prueba de regresión:** `tests/test_self_password_change_revokes_sessions.py`.
- **Commit:** `cdc63481` (ver `progress.md`).
- **Estado final:** Corregido.

---

## SEC-004 · Expansión de entidades XML en la importación XLSX

- **Categoría:** OWASP A05 / CWE-776 (XML Entity Expansion, DoS)
- **Severidad:** Media
- **Componente:** `cacao_accounting/api/line_import.py::_xlsx_archive_is_safe`
- **Causa raíz:** las partes XML obligatorias del archivo subido se analizaban con
  `xml.etree.ElementTree`, vulnerable a *billion laughs* / expansión de entidades. Los
  límites de tamaño y compresión del ZIP no acotan la expansión posterior del parser.
- **Impacto:** denegación de servicio con un archivo pequeño enviado por un usuario
  autenticado.
- **Reproducción controlada:** ZIP OOXML con `[Content_Types].xml` que declara entidades
  anidadas.
- **Corrección:** se usa `defusedxml.ElementTree` y se tratan `DefusedXmlException` y
  `ParseError` como archivo inválido (400 accionable).
- **Prueba de regresión:** `tests/test_line_import_xlsx_archive_contract.py::test_endpoint_rechaza_xml_con_entidades`.
- **Commit:** `10621af6` (ver `progress.md`).
- **Estado final:** Corregido.

---

## SEC-005 · Archivos locales (SQLite y adjuntos) legibles por otras cuentas

- **Categoría:** OWASP A01 / CWE-732 (Incorrect Permission Assignment)
- **Severidad:** Media
- **Componente:** `cacao_accounting/database/__init__.py` (conexión SQLite),
  `cacao_accounting/attachment_service.py::_get_upload_folder`
- **Causa raíz:** SQLite crea el archivo con el umask del proceso (habitualmente 0644) y
  los adjuntos se guardaban con los permisos por defecto. En un equipo compartido otras
  cuentas locales podían leer la base contable completa, los hashes de credenciales y los
  documentos adjuntos.
- **Impacto:** exposición local de información financiera y credenciales.
- **Reproducción controlada:** archivo SQLite creado con modo 0644; tras abrir la conexión
  conservaba 0644.
- **Corrección:** al conectar se aplica `chmod 0600` al archivo principal de SQLite; el
  directorio de adjuntos se restringe a `0700` y cada archivo almacenado a `0600` (POSIX).
- **Prueba de regresión:** `tests/test_sqlite_file_permissions.py`.
- **Commit:** `fca15e2c` (ver `progress.md`).
- **Estado final:** Corregido.

---

## SEC-006 · El servidor WSGI de escritorio escuchaba en todas las interfaces

- **Categoría:** OWASP A05 / CWE-1327 (Binding to an Unrestricted IP Address)
- **Severidad:** Alta (perfil Desktop)
- **Componente:** `cacao_accounting/server.py`, `run.py`, `cacao_accounting/config.py`
- **Causa raíz:** `waitress.serve()` se invocaba sin `host`, por lo que tomaba `0.0.0.0`.
  En escritorio el servicio es local, pero quedaba accesible desde la red local sin TLS.
- **Impacto:** exposición de la aplicación (login, setup inicial, fuerza bruta) a la LAN.
- **Reproducción controlada:** arranque en modo escritorio y conexión desde otra interfaz.
- **Corrección:** `resolve_host()` usa `127.0.0.1` en escritorio y conserva `0.0.0.0` en la
  nube (contenedores/proxy); `CACAO_HOST` permite un valor explícito.
- **Prueba de regresión:** `tests/test_external_urls_and_host.py::test_escritorio_escucha_solo_en_loopback`.
- **Commit:** `85eaca6a` (ver `progress.md`).
- **Estado final:** Corregido.

---

## SEC-007 · Enlaces de correo construidos desde la cabecera Host

- **Categoría:** OWASP A04 / CWE-640 (Weak Password Recovery Mechanism / Host Header Injection)
- **Severidad:** Alta (perfil Cloud)
- **Componente:** `cacao_accounting/auth/device_verification.py::enviar_token_recuperacion_email`,
  `cacao_accounting/contabilidad/balance_confirmation_bp.py` (envío y reenvío)
- **Causa raíz:** `url_for(..., _external=True)` deriva el dominio de la cabecera `Host`
  (o `X-Forwarded-Host` tras `ProxyFix`), que controla el cliente. Un atacante podía
  solicitar recuperación para una víctima con un Host propio y el correo legítimo contenía
  un enlace a su dominio.
- **Impacto:** robo de tokens de recuperación y de confirmación de saldo; potencial toma de
  cuenta.
- **Reproducción controlada:** petición con `Host: evil.example`; el enlace generado usaba
  ese host.
- **Corrección:** `external_url()` usa `PUBLIC_BASE_URL` (`CACAO_PUBLIC_BASE_URL`) cuando está
  configurada; se admite `TRUSTED_HOSTS` (`CACAO_TRUSTED_HOSTS`) para que Flask rechace
  cabeceras Host ajenas. Sin configuración se conserva el comportamiento anterior.
- **Prueba de regresión:** `tests/test_external_urls_and_host.py`.
- **Commit:** `85eaca6a` (ver `progress.md`).
- **Estado final:** Mitigado; **riesgo residual** si el despliegue Cloud no configura
  `CACAO_PUBLIC_BASE_URL` ni `CACAO_TRUSTED_HOSTS`.

---

## SEC-008 · CSP con `unsafe-inline` y `unsafe-eval`

- **Categoría:** OWASP A05 / CWE-1021 (defensa en profundidad XSS)
- **Severidad:** Media (endurecimiento)
- **Componente:** `cacao_accounting/__init__.py::add_security_headers`
- **Causa raíz:** Alpine.js y los scripts en línea requieren `unsafe-eval`/`unsafe-inline`.
  La política reduce pero no anula el impacto de un XSS.
- **Impacto:** un XSS confirmado tendría mayor capacidad de ejecución.
- **Corrección:** no aplicada en esta sesión; requiere migrar a la build CSP de Alpine,
  extraer scripts en línea y usar nonces, con un cambio amplio de plantillas.
- **Estado final:** Aceptado como riesgo residual documentado. No se identificó un XSS
  explotable: Jinja autoescapa, las dos únicas salidas `|safe` son JSON/HTML generados por
  el servidor y `x-html` del árbol documental escapa cada campo con `escHtml`.

---

## SEC-009 · `ProxyFix` confía en cabeceras de reenvío sin condición

- **Categoría:** OWASP A05 / CWE-348 (Use of Less Trusted Source)
- **Severidad:** Media
- **Componente:** `cacao_accounting/__init__.py` (`ProxyFix(x_for=1, x_proto=1, x_host=1)`)
- **Causa raíz:** el middleware se aplica siempre. Si el proceso es alcanzable sin el proxy,
  un cliente puede falsear IP (limitar la tasa por IP), esquema y host.
- **Impacto:** elusión de límites y envenenamiento de enlaces (relacionado con SEC-007).
- **Corrección:** `TRUSTED_HOSTS` opcional cierra la falsificación de Host. La IP de origen
  sigue confiando en el proxy: el despliegue debe impedir el acceso directo al puerto interno
  (en el contenedor oficial solo se publica el puerto de Caddy).
- **Estado final:** Mitigado parcialmente; riesgo residual de despliegue documentado.

---

## SEC-010 · Bloqueo de cuenta dirigido por nombre de usuario

- **Categoría:** OWASP A07 / CWE-645 (Excessive Authentication Attempts)
- **Severidad:** Baja
- **Componente:** `cacao_accounting/auth/account_throttling.py`
- **Causa raíz:** el bloqueo temporal (1–30 min) se aplica por cuenta, por lo que un tercero
  que conozca el nombre de usuario puede impedir el acceso legítimo temporalmente.
- **Impacto:** denegación de servicio acotada.
- **Corrección:** no aplicada; el bloqueo exponencial es una decisión de producto y el
  desbloqueo administrativo existe. El límite por IP (10/min) acota la amplificación.
- **Estado final:** Aceptado como riesgo residual.

---

## SEC-011 · Dependencias Cloud con rangos sin fijar

- **Categoría:** OWASP A06 / cadena de suministro
- **Severidad:** Baja
- **Componente:** `requirements.txt` (extras Cloud: Flask-Limiter, flask-caching,
  python-magic, redis, psycopg) y `pyproject.toml`
- **Causa raíz:** el perfil Desktop está fijado, pero los extras Cloud usan rangos.
- **Impacto:** una resolución futura puede introducir una versión vulnerable.
- **Corrección:** no aplicada en esta sesión; se recomienda fijar versiones verificadas con
  Dependabot, según la política del proyecto.
- **Estado final:** Riesgo residual documentado.

---

## SEC-012 · Archivo local con URL de base de datos y credenciales

- **Categoría:** Gestión de secretos
- **Severidad:** Informativa (no versionado)
- **Componente:** archivo `env` en la raíz del espacio de trabajo (ignorado por `.gitignore`)
- **Causa raíz:** contiene una URL de conexión con usuario y contraseña reales.
- **Impacto:** compromiso de la base si el archivo o la credencial se filtran.
- **Corrección:** no se reproduce el valor ni se modifica el archivo local del usuario. Se
  recomienda **rotar la credencial** y usar variables de entorno del despliegue.
- **Estado final:** Requiere acción operativa externa.

---

## SEC-013 · Correo de alerta en cada intento fallido

- **Categoría:** OWASP A07 / abuso de recursos
- **Severidad:** Baja
- **Componente:** `cacao_accounting/auth/account_throttling.py::notificar_intento_fallido`
- **Causa raíz:** se envía un correo por cada intento fallido, no solo al alcanzar el bloqueo.
- **Impacto:** spam al buzón de la víctima por parte de un atacante.
- **Corrección:** no aplicada; el límite por IP acota el volumen y el aviso temprano también
  es una señal de seguridad. Se deja como decisión de producto.
- **Estado final:** Aceptado como riesgo residual.

---

## SEC-014 · Plugins y exención CSRF

- **Categoría:** Modelo de confianza
- **Severidad:** Informativa
- **Componente:** `cacao_accounting/plugin_support.py::eximir_csrf`
- **Descripción:** un plugin instalado es código de confianza y puede eximir su blueprint de
  CSRF. No hay plugins de terceros en el repositorio y la instalación es una acción administrativa.
- **Estado final:** Documentado; sin acción en el código del núcleo.

---

## SEC-015 · Permisos y fijado de GitHub Actions

- **Categoría:** Cadena de suministro / CI-CD
- **Severidad:** Baja
- **Componente:** `.github/workflows/*.yml`
- **Causa raíz:** la mayoría de los workflows no declara `permissions:` (heredan el
  valor por defecto del repositorio) y las acciones se referencian por etiqueta
  (`@v4`, `@v5`, `@v2`) en lugar de por SHA. `publish.yml` sí declara permisos y está
  condicionado a `main` con conclusión exitosa.
- **Impacto:** un token con más privilegios de los necesarios y exposición a una
  etiqueta de acción comprometida.
- **Corrección:** no aplicada: las instrucciones del proyecto prohíben modificar los
  archivos de workflow en esta tarea. Se recomienda `permissions: contents: read` por
  workflow y fijar acciones por SHA.
- **Estado final:** Riesgo residual documentado.

---

## SEC-016 · Bypass de aislamiento por compañía para administradores en Cloud

- **Categoría:** OWASP A01 / CWE-639 (Authorization Bypass Through User-Controlled Key)
- **Severidad:** Alta
- **Componente:** `api/dashboard.py`, `api/__init__.py`, `api/line_import.py`,
  `bancos/routes.py`, `bancos/services.py`, `compras/routes.py`, `compras/services.py`, `document_flow/tree.py`,
  `imports/routes.py`, `inventario/service.py`, `inventario/services.py`, `list_filters.py`,
  `ventas/services.py`, `admin/routes.py`
- **Causa raíz:** varios caminos cortocircuitaban con `permissions.administrador` antes de
  comprobar `tiene_acceso_compania()`. La política vigente (#1828/#2198) es que en Cloud la
  clasificación admin **no** concede compañías implícitas: el acceso debe estar en
  `UserCompanyAccess`; el bypass administrativo es exclusivo de Desktop.
- **Impacto:** un administrador sin concesión sobre una compañía podía leer su dashboard,
  listar sus documentos, buscar en sus catálogos, descargar adjuntos, importar líneas en
  ella y operar filtros de período. Es una fuga de aislamiento multiempresa de lectura y
  escritura.
- **Reproducción controlada:** en una app Cloud con dos compañías y un admin sin
  asignaciones, `GET /api/dashboard/data?company=beta` respondía 200 con datos de beta;
  `_search_select_company_scope("company")` devolvía ambas compañías.
- **Corrección:** se retira el bypass administrativo de los caminos de datos. Donde el
  comportamiento de Desktop debía conservarse se exige `is_desktop_mode()`
  explícitamente. `Permisos.tiene_acceso_compania()` ya resuelve el caso Desktop.
- **Prueba de regresión:** `tests/test_cloud_admin_company_scope.py` (dashboard API y
  alcance de smart select), además de las pruebas existentes de listados y proveedores.
- **Commit:** `85a5bd6c`, `eda31d22` y `8d125a5d` (ver `progress.md`).
- **Nota:** el listado de cierres fiscales conserva el alcance global del
  administrador documentado en #1315; es una excepción de producto explícita y no
  forma parte de este hallazgo.
- **Estado final:** Corregido.

---

---

# Segunda revisión independiente (re-auditoría)

Revisión desde cero de la superficie completa tras la primera remediación: lectura manual de los
mecanismos centrales, inventario de rutas con guardas y cuatro exploraciones de patrón de riesgo
(inyección/ejecución de código; SSRF/paths/redirects/archivos; aislamiento multiempresa e IDOR;
secretos/configuración/auth). Los hallazgos nuevos continúan la numeración SEC-0xx.

---

## SEC-017 · Escritura cross-tenant en plantillas de impresión

- **Categoría:** OWASP A01 / CWE-639 (BOLA) + CWE-284
- **Severidad:** Alta (perfil Cloud)
- **Componente:** `cacao_accounting/printing/admin_routes.py` (todos los endpoints de plantillas)
- **Causa raíz:** la única guarda era `_require_print_admin()` (rol `admin` activo). En Cloud, la
  política #1828/#2198 establece que la administración no concede compañías implícitas: el acceso
  debe estar en `UserCompanyAccess`. Un usuario administrador sin concesión sobre la compañía B
  podía crear, editar, duplicar, publicar, archivar y marcar como predeterminada una plantilla de B
  (`company_code` tomado del formulario), alterando cómo imprime B aunque no pueda verla. Además el
  listado y el formulario exponían metadatos de todos los tenants (códigos, nombres, números de
  cuenta bancaria de todas las compañías).
- **Impacto:** manipulación de la presentación de documentos de compañías ajenas (integridad de
  configuración); fuga de metadatos bancarios entre tenants. No hay lectura de datos documentales.
- **Reproducción controlada:** usuario con rol `admin` y concesión solo sobre `alfa`;
  `POST /admin/print-templates/new` con `company_code=beta` creaba la plantilla; el listado
  mostraba `BETA-INV`.
- **Corrección:** `_exige_alcance_compania_plantilla()` exige concesión explícita en Cloud para
  toda plantilla con `company_code`; las plantillas globales (`company_code=None`) permanecen como
  configuración del sistema. Se filtran listado, opciones de compañía del formulario, cuentas
  bancarias ofrecidas y la compañía de previsualización.
- **Prueba de regresión:** `tests/test_print_template_company_scope.py` (9 escenarios positivos y
  negativos). Los fixtures de plantillas existentes se ajustaron con la concesión de compañía que
  la política exige; no se debilitó ningún contrato.
- **Estado final:** Corregido.

---

## SEC-018 · Parte única del XLSX sin cota por entrada

- **Categoría:** CWE-409 / DoS por descompresión
- **Severidad:** Baja (endurecimiento)
- **Componente:** `cacao_accounting/api/line_import.py::_xlsx_archive_is_safe`
- **Causa raíz:** el límite de descompresión era solo global (64 MB declarados). Una entrada única
  podía concentrar toda la memoria de `archive.read()` antes de la cota global.
- **Corrección:** cota por entrada de 8 MB para las partes obligatorias leídas en el preflight.
- **Prueba de regresión:** `tests/test_line_import_xlsx_archive_contract.py::test_endpoint_rechaza_parte_unicamente_sobredimensionada`.
- **Estado final:** Corregido.

---

## SEC-019 · El limitador ignoraba el Redis configurado

- **Categoría:** OWASP A07 / configuración
- **Severidad:** Media (perfil Cloud)
- **Componente:** `cacao_accounting/limiter.py::_crear_limiter`
- **Causa raíz:** `Limiter(storage_uri="memory://")` fija el storage en el constructor y
  flask-limiter prioriza ese valor sobre `RATELIMIT_STORAGE_URI`; el `redis://cache:6379/0` de
  `docker-compose.yml` se ignoraba silenciosamente y el límite quedaba por proceso en memoria.
- **Impacto:** con varios procesos o reinicios, la defensa de fuerza bruta por IP se debilita.
- **Corrección:** `storage_uri=None` en el constructor para que la configuración de la app mande.
- **Prueba de regresión:** el comportamiento se verifica contra `_extension.py` de flask-limiter;
  los 23 tests existentes de limitación pasan.
- **Estado final:** Corregido.

---

## SEC-020 · `SECRET_KEY` opcional en el compose Cloud

- **Categoría:** Configuración de despliegue
- **Severidad:** Media
- **Componente:** `docker-compose.yml`
- **Causa raíz:** `SECRET_KEY=${SECRET_KEY:-}` con valor vacío por defecto. Sin clave estable, la
  verificación de dispositivos (OTP), la recuperación por correo y la credencial API se degradan a
  silencio (fallan cerradas) y las sesiones se invalidan en cada reinicio.
- **Corrección:** `SECRET_KEY=${SECRET_KEY:?SECRET_KEY must be set}` para fallar el despliegue
  temprano, igual que `DB_PASSWORD`.
- **Estado final:** Corregido.

---

## SEC-021 · Guarda de reportes abierta sin usuario autenticado

- **Categoría:** Defensa en profundidad
- **Severidad:** Baja
- **Componente:** `cacao_accounting/reportes/helpers.py::_exige_acceso_reporte_compania`
- **Causa raíz:** sin usuario autenticado la guarda retornaba sin validar. Hoy todas las rutas de
  reportes llevan `@login_required`, pero cualquier ruta futura que use `_resolve_company` sin ese
  decorador quedaría abierta.
- **Corrección:** `abort(403)` fail-closed.
- **Estado final:** Corregido.

---

## Observaciones aceptadas de la segunda revisión

- **Enumeración de solicitudes en `/me/pending-approvals`:** los mensajes flash distinguen
  "no existe/no está pendiente" de "sin autorización", lo que permite sondear identificadores. El
  motor revalida permisos e independencia en `approve`/`reject` (no es BOLA) y los identificadores
  son ULID no adivinables: aceptado como riesgo menor de información.
- **JWT en claro en la caché:** `User.token` publicaba el JWT vigente en la caché con TTL 8 h; la
  autoridad de validación es la huella SHA-256 persistida (`token_matches` con
  `hmac.compare_digest`). Durante esta auditoría la remediación SEC-022 eliminó el JWT en claro de
  la caché; el valor volátil vive solo en la instancia que lo emitió y la huella sigue siendo la
  autoridad. Resuelto por SEC-022 (ver abajo).
- **Token público de validación en claro** (`printing/validation.py`): `public_token` se almacena
  sin digest y se busca por igualdad. No se migra ahora: los códigos QR ya impresos dejarían de
  validar; requiere plan de coexistencia (digest nuevo + token legado) documentado para una
  migración futura. El token es `secrets.token_urlsafe(32)` y el endpoint solo expone metadatos
  de validación.
- **`docker-entry-point.sh` ejecuta `db init` y `db migrate` en cada arranque:** desvía la política
  de migraciones de `AGENTS.md` ("el servidor nunca migra al arrancar"). `db init` es idempotente y
  falla cerrado, pero aplicar migraciones al arrancar exige decisión de producto para no romper el
  flujo de actualización por contenedor. Pendiente de decisión; no se alteró el contrato de
  despliegue en esta auditoría.
- **`_is_print_admin` solo evalúa el rol `admin`** mientras el resto de `/admin` acepta
  clasificación `admin` O rol. Divergencia fail-closed (un admin por clasificación sin rol recibe
  403); unificación recomendada como hardening futuro. Resuelto por SEC-023 durante esta misma
  auditoría.
- **CSP con CDN externo** (`cdn.jsdelivr.net` en `script-src`/`style-src`/`connect-src`): además de
  `unsafe-inline`/`unsafe-eval` (SEC-008), la lista blanca de CDN incorpora confianza en un tercero.
  Evaluado como endurecimiento pendiente junto a SEC-008.
- **`allow_unauthenticated=True` en tres guardas de pagos** (`bancos/services.py:3841,4141`,
  `document_flow/payment.py:2450`): hoy solo alcanzan rutas con `@login_required`/`verifica_permiso`,
  pero es una vía de escape futura; conservar la regla de que cualquier llamada nueva deba
  autenticarse por la ruta.

---

# Auditoría independiente propia (tercera sesión)

Auditoría ejecutada desde cero sobre `bf6dc12` sin asumir los hallazgos previos: inventario
AST de 521 rutas y sus guardas, búsqueda de patrones (SQL crudo, `eval`/`exec`/`pickle`,
`subprocess`, SSRF, `|safe`/`x-html`, redirects, CORS, secretos) y lectura directa de la
fábrica de aplicación, `auth/*`, `api/*`, `portal/*`, `printing/*`, `query_tools/*`, `setup/*`
y los servicios de pago. Los hallazgos propios continúan la numeración.

---

## SEC-022 · JWT vigente persistido en claro en la caché

- **Categoría:** OWASP A07 / CWE-522 (insufficiently protected credentials)
- **Severidad:** Media (Cloud con caché compartida)
- **Componente:** `cacao_accounting/database/__init__.py::User.token`
- **Causa raíz:** el setter publicaba el JWT completo en `jwt_token:<id>` (Redis/SimpleCache,
  TTL 8 h) y el getter lo devolvía desde ahí. La autoridad real ya era la huella
  `api_token_hash` (SHA-256), así que el valor en claro en la caché era superficie innecesaria:
  quien lea la caché obtiene un JWT vigente por usuario. Ningún lector de producción usa el
  getter; solo la instancia emisora necesita el valor volátil.
- **Impacto:** divulgación de credenciales de API si la caché se expone o se comparte.
- **Corrección:** el getter solo devuelve el valor volátil de la instancia; el setter ya no
  escribe el JWT en la caché y, al revocar (`token=None`), borra la clave legada de forma
  best-effort. La huella persistida sigue siendo la única autoridad (`token_matches`).
- **Prueba de regresión:** `tests/test_own_security_audit_hardening.py::test_jwt_no_se_persiste_en_claro_en_la_cache`.
- **Commit:** `ecd97f2a`.
- **Estado final:** Corregido.

---

## SEC-023 · Administración de impresión divergente de la política general

- **Categoría:** OWASP A01 (control de acceso inconsistente)
- **Severidad:** Baja
- **Componente:** `cacao_accounting/printing/admin_routes.py::_is_print_admin`
- **Causa raíz:** solo aceptaba el rol `admin` activo, mientras el resto de `/admin`
  (`admin.services.is_system_admin_user`) acepta también la clasificación `admin` —y exige
  usuario activo, que impresión no verificaba—. Un administrador por clasificación recibía
  403 en plantillas pese a administrar el sistema.
- **Impacto:** denegación legítima inconsistente (fail-closed) y una guarda duplicada
  propensa a divergir de nuevo.
- **Corrección:** `_is_print_admin` exige usuario autenticado y activo, y acepta
  clasificación `admin` o rol `admin` activo, espejo de la política general.
- **Prueba de regresión:** `tests/test_own_security_audit_hardening.py::test_administrador_por_clasificacion_accede_a_plantillas`
  (la vía por rol la cubre `tests/test_print_template_company_scope.py`).
- **Commit:** `ecd97f2a`.
- **Estado final:** Corregido.

---

## SEC-024 · Endpoints públicos por token sin límite por IP

- **Categoría:** OWASP A07 / API4 (consumo descontrolado)
- **Severidad:** Baja (endurecimiento)
- **Componente:** `printing/routes.py::validate_document`,
  `contabilidad/balance_confirmation_bp.py` (`public_confirm_balance`, `_verify`, `_respond`)
- **Causa raíz:** las rutas públicas (validación de documentos por QR y confirmación de
  saldos de terceros) no declaraban `@limiter.limit`, a diferencia del login/OTP/recuperación.
  Los tokens tienen alta entropía y la verificación de saldos bloquea a los 5 intentos, pero
  nada acotaba el sondeo automatizado por IP/oráculo de validez.
- **Impacto:** enumeración y abuso sin cota de los únicos endpoints sin sesión.
- **Corrección:** `60 per minute` en lecturas públicas y `20 per minute` en `verify`/`respond`.
  El limitador está deshabilitado en Desktop/test por diseño (`limiter.py`), así que no
  penaliza el uso local ni la suite.
- **Prueba de regresión:** suites existentes de confirmación de saldos e impresión en verde
  (el límite es inerte con `RATELIMIT_ENABLED=False` en pruebas, igual que en login).
- **Commit:** `ecd97f2a`.
- **Estado final:** Corregido.

---

## SEC-025 · Dependencias npm vulnerables (Dependabot)

- **Categoría:** OWASP A06 / cadena de suministro
- **Severidad:** Alta en `unzipper` (runtime vía exceljs); media en el resto (dev/transitivas)
- **Componente:** `cacao_accounting/static/package.json` + `package-lock.json`
- **Causa raíz:** alertas abiertas de Dependabot: `unzipper <=0.12.4` (corregido en 0.12.5;
  exceljs lo usa para leer XLSX), `cross-spawn <7.1.1` (cadena dev de mocha),
  `glob <=14.0.5` y `minimatch` (ReDoS en transivas de exceljs/mocha).
- **Corrección:** overrides a `unzipper ^0.12.5` y `cross-spawn ^7.1.1` (`e0199d8d`), y
  después a `glob ^14.0.6` y `minimatch ^11.0.8`, con lockfile regenerado. Verificado con
  `npm ci --ignore-scripts`, `npm test` (238 passing), smoke Node de exceljs
  (writeBuffer + roundtrip a archivo) y `npm audit` en 0 vulnerabilidades. Las alertas se
  cierran en GitHub al mergear `development` a la rama por defecto, que es donde Dependabot
  las sigue reportando.
- **Estado final:** Corregido en `development`.

---

## SEC-026 · CI en rojo por lint de los propios arreglos de seguridad

- **Categoría:** Calidad de controles (bandit/pydocstyle sobre el árbol completo)
- **Severidad:** Media (entrega)
- **Componente:** `auth/__init__.py::_safe_redirect_target` (D301),
  `config.py::resolve_host` (bandit B104)
- **Causa raíz:** las correcciones SEC-001 y SEC-006 quedaron sin pasar la cadena completa
  de lint del workflow: el docstring con backslashes exigía `r"""` y el bind `0.0.0.0`
  de Cloud disparaba B104 en `bandit -ll`. Todas las suites de pruebas ya pasaban en CI;
  solo `lint / python-lint` estaba en rojo.
- **Corrección:** docstring raw y `# nosec B104` justificado (loopback en Desktop,
  `0.0.0.0` solo en Cloud/contenedor, `CACAO_HOST` explícito), mismo patrón que `cli.py`.
- **Commit:** `2a09213f`.
- **Estado final:** Corregido; la verificación es el CI de GitHub en verde.

---

## Observaciones de la auditoría propia sin cambio de código

- **`allow_unauthenticated=True` en tres guardas de servicios de pago**
  (`bancos/services.py`, `document_flow/payment.py`): evaluado retirar el opt-in; rompería
  a llamantes internos de confianza y a la arquitectura de pruebas de servicio sin aportar
  protección remota (todas las rutas que los alcanzan exigen sesión y permiso). Se conserva
  el opt-in explícito como mecanismo de llamante interno; por defecto la guarda deniega
  (403) sin sesión. Riesgo residual de defensa en profundidad, no explotable desde la red.
- **`public_token` de impresión en claro:** por diseño se imprime en el documento/QR; hashearlo
  impediría reconstruir la URL en reimpresiones sin invalidar QR ya emitidos. Aceptado.
- **`ProxyFix` incondicional:** residual de despliegue ya documentado en SEC-009; en Cloud el
  proceso no debe ser alcanzable sin el proxy inverso.
- **Inventario de rutas:** de 521 rutas AST, las únicas sin guarda directa son las públicas
  por token/tokenizado, login/OTP/recuperación (con rate-limit), `ping`/`health`/`ready`
  y `sw.js`; ninguna ruta operativa mutante carece de guardas de sesión/permiso/compañía.

---

## Controles verificados sin hallazgos- Hashing de contraseñas con Argon2 y comparación segura de tokens/huellas.
- JWT validado por firma, expiración, huella persistida y `auth_version`; sin algoritmos
  alternativos (`algorithms=["HS256"]`).
- CSRF global en todas las rutas que mutan estado, sin exenciones en el producto.
- Cookies de sesión `HttpOnly`, `SameSite=Lax`, `Secure` por defecto; HSTS, `X-Frame-Options`,
  `nosniff`, `Referrer-Policy` y `Permissions-Policy`.
- Autorización de compañía en documentos, reportes, importaciones, adjuntos, impresión y
  herramientas de consulta.
- Ledger append-only, bloqueo de períodos cerrados, aprobaciones con segregación de
  funciones y auditoría inmutable.
- Validación estricta de adjuntos por firma y estructura real, con límites anti-bomba.
- Protección de fórmulas en exportaciones CSV/XLSX.
- Sin inyección SQL: no se interpola entrada del usuario en SQL crudo.
- Sin `eval`/`exec`, `pickle`, `yaml.load` ni ejecución de comandos del sistema.
- Plantillas de impresión con `SandboxedEnvironment`, autoescape y recuperación de recursos
  restringida al propio origen.
- Sin secretos versionados en el repositorio.

---

# Cuarta revisión independiente (auditoría propia sobre HEAD `6def1e3d`)

Revisión desde cero de las superficies de configuración contable y de la
observación estática S5146 (redirección abierta). Los hallazgos continúan la
numeración.

---

## SEC-027 · Configuración contable y entidades sin aislamiento por compañía

- **Categoría:** OWASP A01 / CWE-639 (Authorization Bypass Through User-Controlled Key)
- **Severidad:** Alta (perfil Cloud)
- **Componentes:**
  `cacao_accounting/contabilidad/routes.py` — `entidades`, `entidad`,
  `editar_entidad`, `activar_entidad`, `inactivar_entidad`,
  `predeterminar_entidad`, `eliminar_entidad`, `nueva_entidad`,
  `naming_series_list`, `naming_series_new`, `naming_series_edit`,
  `naming_series_toggle_default`, `naming_series_toggle_active`,
  `naming_series_delete`, `external_counter_list`, `external_counter_new`,
  `external_counter_edit`, `external_counter_adjust`,
  `external_counter_toggle_active`, `external_counter_audit_log`,
  `revalorizaciones_cambiarias`, `listar_comprobantes`, `_accounting_company_scope`.
- **Causa raíz:** varias rutas contables solo exigían el permiso de módulo. El
  helper `_accounting_company_scope` cortocircuitaba con
  `permissions.administrador` antes de evaluar concesiones, de modo que también
  en Cloud un administrador sin `UserCompanyAccess` veía y operaba datos de
  otros inquilinos. Además:
  - el listado de entidades, el detalle y las transiciones de estado
    (`activar`, `inactivar`, `predeterminar`, `eliminar`) no validaban la
    compañía del registro;
  - crear una compañía no era una operación administrativa en Cloud;
  - las series de numeración y los contadores externos se listaban y editaban
    sin validar su compañía, incluyendo el cambio de compañía de una serie o el
    vínculo de un contador con la serie de otro inquilino;
  - el listado de revalorizaciones y el de comprobantes no aplicaban alcance de
    compañía cuando no se filtraba por período.
- **Impacto:** lectura de metadatos y documentos contables de otras compañías y
  escritura de su configuración de numeración fiscal, contadores, datos de
  entidad y revalorizaciones. En Cloud esto rompe el aislamiento multiempresa y
  la integridad de la numeración de otro inquilino.
- **Reproducción controlada:** con `MODO_ESCRITORIO=False`, dos compañías
  (`cacao` y `alpha`) y un administrador con concesión solo sobre `cacao`:
  `GET /accounting/naming-series/list` incluía series de `alpha`;
  `POST /accounting/naming-series/<id_ajena>/edit` modificaba su nombre;
  `GET /accounting/entity/<codigo_ajeno>` y
  `POST /accounting/entity/edit/<codigo_ajeno>` operaban la compañía ajena;
  `GET /accounting/journal/list` y `/accounting/exchange-revaluation` exponían
  documentos de `alpha`.
- **Corrección:**
  - `_accounting_company_scope` conserva el bypass administrativo solo en
    Desktop; la excepción global documentada del listado de cierres fiscales
    (#1315) se declara explícitamente con `allow_cloud_admin_global=True` y no
    se hereda a otros listados.
  - `_accounting_config_scope`, `_accounting_scoped_companies` y
    `_enforce_accounting_config_company` limitan series y contadores a las
    compañías concedidas; las series globales siguen visibles como
    configuración del sistema.
  - La escritura de series globales exige administración del sistema; una serie
    de compañía exige concesión explícita.
  - Crear compañías y cambiar la compañía predeterminada global se restringen
    al administrador del sistema en Cloud.
  - `entidades`, detalle, edición, activación, inactivación y eliminación
    validan la compañía del registro; los listados de revalorizaciones y
    comprobantes aplican alcance de compañía y rechazan un filtro explícito
    ajeno con 403.
  - Los selectores de compañía y de series de los formularios usan el mismo
    alcance; un contador no puede vincularse a una serie de otra compañía.
- **Prueba de regresión:** `tests/test_accounting_config_company_scope.py`
  (23 escenarios positivos y negativos: listados, detalle, edición, estados,
  borrado, creación de compañía, series globales/propias/ajenas y contadores).
- **Estado final:** Corregido.

---

## SEC-028 · S5146 en el cambio de compañía: falso positivo verificado y saneador único

- **Categoría:** OWASP A01 / CWE-601 (Open Redirect), observación estática
- **Severidad:** Informativa (no se confirmó una redirección abierta)
- **Componente:** `cacao_accounting/auth/__init__.py::cambiar_compania` y
  `_safe_redirect_target`; `cacao_accounting/bancos/cash_forecast.py::_safe_next_url`.
- **Observación:** Sonar S5146 marca `redirect(_safe_redirect_target(request.values.get("next")))`
  porque el analizador no reconoce el saneador propio.
- **Verificación:** se probaron barras invertidas, `//`, `///`, esquemas y hosts,
  tabulador, salto de línea, retorno de carro, NUL, C0/C1, DEL, variantes
  codificadas una y dos veces, y rutas con `..`. El helper rechaza todas las
  variantes que el navegador normaliza hacia otro host (`/\host`, `/<TAB>/host`,
  `%2F%2Fhost`, `%5C%5Chost`) y conserva solo rutas internas de una única barra
  inicial. La comprobación se hace sobre el valor recibido y sobre su forma
  decodificada; `urlsplit` aporta una segunda validación de esquema y autoridad.
- **Corrección de endurecimiento:** la lógica se concentró en
  `cacao_accounting/redirects.py::safe_internal_redirect_path`, con rechazo
  explícito de controles C0/C1 y barras invertidas. El login y el flujo de caja
  usan el mismo saneador, eliminando la copia que solo revisaba barras
  invertidas. No se detectó un bypass explotable antes del cambio.
- **Prueba de regresión:** `tests/test_auth_open_redirect.py` (81 casos:
  unitarios del saneador compartido, del login y del flujo de caja, más dos
  pruebas HTTP que verifican el encabezado `Location`).
- **Estado final:** Verificado como falso positivo; endurecido y cubierto por
  pruebas. La marca de Sonar puede persistir mientras el analizador no modele
  el saneador; no se añadió una supresión `NOSONAR` porque ocultaría la
  validación real.

## SEC-029 · Cierres fiscales de compañías no concedidas

- **Categoría y severidad:** aislamiento multiempresa, alta en Cloud.
- **Componente:** `fiscal_year_closing_list`, `contabilidad/routes.py`.
- **Causa e impacto:** excepción de alcance global para administradores; se exponen fechas,
  números, referencias, estados y montos de cierres de otras compañías.
- **Reproducción:** dos compañías y administrador con concesión solo en una; las pruebas
  negativas en `test_fiscal_year_closing_company_scope.py` fallaron antes del cambio.
- **Corrección:** aplicar el alcance contable por compañía también al listado de cierres;
  Desktop conserva el comportamiento de administrador para su compañía única.
- **Pruebas:** dos pruebas negativas y las pruebas existentes de lectura legítima y filtro.
- **Estado:** corrección `46427dae`; suite completa y CI final pendientes.

## SEC-030 · Migración automática al arrancar el contenedor

- **Categoría y severidad:** integridad y despliegue, alta.
- **Componente:** `docker-entry-point.sh`.
- **Causa e impacto:** `db migrate` se ejecutaba al iniciar, incluso con bases existentes,
  sin el proceso de aprobación y respaldo exigido por la política de esquema.
- **Reproducción:** inspección del entrypoint y prueba del contrato de arranque que falló
  antes de retirar el comando. No se ejecutó DDL ni se utilizó una base real.
- **Corrección:** retirar la migración implícita; el servidor verifica el esquema y el
  operador aplica migraciones por separado tras el procedimiento aprobado.
- **Prueba:** `tests/test_container_schema_startup_contract.py`.
- **Estado:** corrección `938be1a5`; verificación de imagen pendiente.

## SEC-031 · Redis indisponible interrumpe las rutas limitadas

- **Categoría y severidad:** disponibilidad, media.
- **Componente:** `limiter.py` y Compose.
- **Causa e impacto:** el almacenamiento remoto del limitador no tenía respaldo y Compose
  exigía el arranque de Redis. Una ruta con límite devolvió 500 con Redis inaccesible.
- **Corrección:** respaldo del limitador en memoria y eliminación de la dependencia de
  arranque de Redis. En una caída, los contadores de respaldo son por proceso.
- **Prueba:** `tests/test_limiter_redis_outage.py`, que verifica servicio y HTTP 429.
- **Estado:** corrección `6be14db5`; suite completa y CI final pendientes.

## SEC-007 · Remediación adicional en Cloud

- **Reproducción propia:** sin base pública ni hosts confiables se generaba un enlace de
  recuperación con el Host controlado por la petición.
- **Corrección local:** rechazar la construcción del enlace en Cloud si no existe base pública
  ni lista de hosts confiables; Desktop conserva su comportamiento local.
- **Prueba:** `tests/test_external_urls_and_host.py`; corrección `d2b3817d`.

## SEC-032 · Imagen instala versiones distintas de las declaradas

- **Categoría y severidad:** cadena de suministro, media (desviación de versión, sin CVE
  específico confirmado para esas versiones).
- **Componente:** `Dockerfile`.
- **Causa e impacto:** tras instalar `requirements.txt`, el build reinstalaba versiones
  anteriores de Flask-Limiter, Flask-Caching, Redis y psycopg, sin respetar el conjunto
  fijado y auditado por el proyecto.
- **Reproducción:** `tests/test_container_dependency_contract.py` falló al comparar el
  pin de psycopg y el Dockerfile antes del cambio.
- **Corrección:** instalar las dependencias Cloud desde `requirements.txt` y compilar
  `psycopg[c]` con el mismo pin. La compilación real de la imagen queda pendiente si
  Docker no está disponible.
- **Estado:** corrección `938be1a5`; compilación de imagen pendiente.

## SEC-009 · Defensa adicional en la imagen OCI

- El proxy y Waitress comparten contenedor, pero Waitress escuchaba por defecto en todas
  las interfaces de la red del contenedor. El Dockerfile ahora configura loopback por
  defecto; `CACAO_HOST` continúa permitiendo una configuración explícita del operador.
- La exposición directa del servidor en otras topologías sigue siendo un riesgo de
  despliegue: `ProxyFix` solo es seguro detrás de un proxy confiable que sanee cabeceras.
- **Prueba de configuración:** `tests/test_container_dependency_contract.py`. Corrección
  `938be1a5`; falta verificar la imagen construida.

## Alertas Sonar recibidas durante la auditoría

- **Open redirect en `cash_forecast_entry_add`, `entry_delete` y `entry_edit`:** las tres
  rutas pasan `next` por `_safe_next_url` y `safe_internal_redirect_path` antes de llamar
  `redirect`. Una prueba HTTP parametrizada ejerció cada ruta con `//evil.example`,
  barra invertida y tabulador, verificó el destino interno de respaldo y comprobó que
  una ruta interna legítima se conserva. **12 casos pasaron.** La alerta es un falso
  positivo en el código evaluado; no se suprimió la regla del analizador.
- **Posible `None` en `contabilidad/routes.py` (línea 250 del SHA inicial):**
  `_enforce_counter_series_scope` llama `abort(404)` si la serie no existe, antes de
  acceder a `serie.company`. Una prueba con base SQLite real confirmó que se lanza
  `NotFound`. La alerta es un falso positivo; no se modificó la guarda para silenciarla.

## SEC-033 · Cloud omite el limitador si falta la dependencia

- **Categoría y severidad:** autenticación y control de abuso, alta en Cloud.
- **Componente:** `limiter.init_limiter`.
- **Causa e impacto:** el fallback `DummyLimiter` permitía arrancar Cloud sin
  Flask-Limiter, por lo que las rutas protegidas perdían sus límites sin aviso.
- **Reproducción:** la prueba `test_cloud_does_not_start_without_the_rate_limiter`
  falló antes de la corrección simulando la ausencia del paquete.
- **Corrección:** Cloud rechaza el arranque sin Flask-Limiter; Desktop conserva su
  operación sin ese paquete. La falla de Redis con el paquete instalado se aborda en
  SEC-031 con límites locales.
- **Pruebas:** `tests/test_limiter_redis_outage.py`; corrección `6be14db5`.
