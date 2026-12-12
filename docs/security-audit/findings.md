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
- **JWT en claro en la caché:** `User.token` publica el JWT vigente en la caché con TTL 8 h; la
  autoridad de validación sigue siendo la huella SHA-256 persistida (`token_matches` con
  `hmac.compare_digest`). Redis es infraestructura de confianza; la fuga requeriría compromiso del
  propio caché. Aceptado; mejora opcional: cachear la huella en lugar del token.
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
  403); unificación recomendada como hardening futuro.
- **CSP con CDN externo** (`cdn.jsdelivr.net` en `script-src`/`style-src`/`connect-src`): además de
  `unsafe-inline`/`unsafe-eval` (SEC-008), la lista blanca de CDN incorpora confianza en un tercero.
  Evaluado como endurecimiento pendiente junto a SEC-008.
- **`allow_unauthenticated=True` en tres guardas de pagos** (`bancos/services.py:3841,4141`,
  `document_flow/payment.py:2450`): hoy solo alcanzan rutas con `@login_required`/`verifica_permiso`,
  pero es una vía de escape futura; conservar la regla de que cualquier llamada nueva deba
  autenticarse por la ruta.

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
