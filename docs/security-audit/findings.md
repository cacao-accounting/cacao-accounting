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

## Controles verificados sin hallazgos

- Hashing de contraseñas con Argon2 y comparación segura de tokens/huellas.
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
