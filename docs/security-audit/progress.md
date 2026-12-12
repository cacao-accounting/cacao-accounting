# Progreso de la auditoría de seguridad

## Auditoría independiente en curso — 2026-12-12

- **SHA inicial:** `3817318f65c890b58b8fcf0fafb4c24b8ad6da6a`.
- Durante la auditoría se incorporaron por fast-forward los commits remotos `3eb0a10a`,
  `1a8e9b73` y `9ca7c593`, sin incluir ni revertir el trabajo paralelo local.
- El CI de `9ca7c593` falló en cinco casos de conciliación/cancelación por claves
  foráneas del tercero vacío en GL. Se incorporó después `751af3aa` y los cinco casos
  pasaron localmente; el CI de ese commit seguía en curso al consultar sus resultados.
- Las revisiones previas se usan como referencia, no como evidencia de esta revisión.
- Se reprodujo la exposición del listado de cierres a administradores Cloud sin concesión
  sobre la compañía (SEC-029). Las pruebas negativas fallaron antes de aplicar el filtro.
- Se reprodujo la generación de enlaces de recuperación con un Host arbitrario cuando Cloud
  no tiene base pública ni hosts confiables (SEC-007, remediación adicional).
- El entrypoint invocaba `db migrate` al arrancar, sin el paso explícito exigido (SEC-030).
- Redis inaccesible producía HTTP 500 en una ruta limitada; se está verificando el respaldo
  local de Flask-Limiter (SEC-031).
- El Dockerfile reinstalaba versiones Cloud anteriores a los pins de `requirements.txt`
  (SEC-032). `npm audit --audit-level=moderate` informó cero vulnerabilidades; `pip-audit`
  no está instalado en este entorno. No se ha compilado la imagen.
- Se interrumpieron dos suites iniciadas antes de finalizar los cambios o integrar el
  remoto: no representaban un único árbol. Se inició otra sobre `751af3aa` y los cambios
  locales, con cuatro workers y temporales aislados; su resultado está pendiente.
- Tras integrar el remoto, las suites dirigidas a sus cambios dieron 56 passed, 10 skipped.
- Pylint predeterminado falla con observaciones preexistentes en los módulos editados. Se
  comparó `balance_confirmation_bp.py` con el SHA inicial y las mismas nueve observaciones
  ya estaban presentes. Pylint `--errors-only`, flake8, ruff, mypy, black, pydocstyle,
  complexipy y Bandit pasaron en los alcances verificados; no equivale a un pylint limpio.
- La suite JavaScript fuera del sandbox dio 237 passed y un fallo de formato de fecha: el
  locale Windows produce `p. m.` y la expresión de la prueba solo admite `PM` o formato de
  24 horas. La ejecución en sandbox además impedía crear un proceso Node.
- El trabajo paralelo en pruebas de inventario se conserva y queda fuera de esta auditoría.
- Commits de seguridad: `46427dae`, `d2b3817d`, `6be14db5`, `938be1a5` y
  `bcb3adb5`. La versión preliminar se actualizó en `bfd0fd14`.

- **SHA inicial:** `ff3c0661c53f543b10b7c3a6c44932e2279493d6`
- **HEAD durante la auditoría:** `0ebbd747` (trabajo paralelo de otra sesión sobre
  `AGENTS.md`, `SESSIONS.md` y la migración base; no se revirtió ni se alteró).
- **Rama:** `development`
- **Entorno:** SQLite en memoria/archivo para desarrollo y pruebas; PostgreSQL disponible
  solo si el entorno de CI lo provee.

## Superficies auditadas

| Superficie | Estado | Evidencia |
| --- | --- | --- |
| Fábrica de aplicación, cabeceras, cookies, CSRF, ProxyFix | Revisada | `cacao_accounting/__init__.py` |
| Autenticación, login/logout, OTP, recuperación, perfiles, credencial API | Revisada y corregida | `auth/*`, SEC-001/002/003 |
| Sesiones, revocación, usuarios deshabilitados | Revisada y corregida | `auth/*`, tests de sesión |
| Autorización por ruta (inventario de endpoints) | Revisada | 8 rutas sin guarda directa, todas justificadas |
| RBAC, roles, permisos por módulo y compañía | Revisada | `auth/permisos.py`, `access-control-matrix.md` |
| Aislamiento multiempresa en documentos, reportes, imports, adjuntos, impresión y consultas | Revisada por muestreo dirigido | Guardas centrales y suite de alcance |
| Aislamiento multiempresa: segunda revisión integral (admin, portal, reportes, impresión, confirmaciones de saldo) | Revisada y corregida | SEC-017 |
| API HTTP, credenciales JWT, adjuntos, flujos documentales | Revisada y re-auditoría completa | `api/__init__.py`, guards de flujo |
| Herramientas de consulta / MCP (solo lectura) | Revisada | `query_tools/*` |
| Portal de clientes y proveedores | Revisada y re-auditoría completa | `portal/__init__.py` |
| Impresión, PDF, validación pública por token | Revisada y re-auditoría completa | `printing/*`, SEC-017 |
| Cargas y descargas de archivos | Revisada y corregida | `attachment_service.py`, `imports/*`, SEC-004/005/018 |
| Inyección SQL, XSS, SSTI, SSRF, path traversal, deserialización, comandos | Re-auditoría con 4 exploraciones dirigidas | Sin riesgos reales; SEC-018 |
| Secretos en código, configuración y CI | Re-auditoría completa | SEC-019/020; SEC-012 vigente |
| Dependencias y cadena de suministro | Revisada parcialmente | SEC-011; sin herramienta de CVE disponible en el entorno |
| Desktop: permisos de archivos y exposición de red | Revisada y corregida | SEC-005/006 |
| Cloud: Host, proxy y enlaces externos | Revisada y mitigada | SEC-007/009, SEC-020 |
| Reportes financieros y operativos (alcance por compañía) | Re-auditoría completa y corregida | `reportes/*`, SEC-021 |
| Aprobaciones, revocación de credenciales, throttling, rate limiting | Re-auditoría completa | SEC-019; motor revalida por fila |

## Hallazgos

| ID | Severidad | Estado |
| --- | --- | --- |
| SEC-001 | Media | Corregido (`cdc63481`) |
| SEC-002 | Baja | Corregido (`10621af6`) |
| SEC-003 | Media | Corregido (`cdc63481`) |
| SEC-004 | Media | Corregido (`10621af6`) |
| SEC-005 | Media | Corregido (`fca15e2c`) |
| SEC-006 | Alta | Corregido (`85eaca6a`) |
| SEC-007 | Alta | Mitigado (`85eaca6a`), residual por configuración |
| SEC-008 | Media | Aceptado / residual documentado |
| SEC-009 | Media | Mitigado parcialmente |
| SEC-010 | Baja | Aceptado |
| SEC-011 | Baja | Residual |
| SEC-012 | Informativa | Acción operativa pendiente (rotar credencial) |
| SEC-013 | Baja | Aceptado |
| SEC-014 | Informativa | Documentado |
| SEC-015 | Baja | Residual (CI/CD) |
| SEC-016 | Alta | Corregido (`85a5bd6c`, `eda31d22`, `8d125a5d`) |
| SEC-017 | Alta | Corregido (segunda revisión independiente) |
| SEC-018 | Baja | Corregido (segunda revisión independiente) |
| SEC-019 | Media | Corregido (segunda revisión independiente) |
| SEC-020 | Media | Corregido (segunda revisión independiente) |
| SEC-021 | Baja | Corregido (segunda revisión independiente) |

`SEC-002` y `SEC-004` comparten el commit `10621af6` porque otro proceso del repositorio
tenía el índice de Git bloqueado y los cambios quedaron agrupados; el título del commit
menciona solo uno de los dos. El código y las pruebas de ambos sí están incluidos.

## Pruebas

- La primera ejecución de la suite completa (línea base) agotó el `tmpfs` de `/tmp` por los
  directorios temporales de pytest y un worker terminó sin resumen; no fue un fallo de código.
  La ejecución final se repitió sobre el árbol definitivo con `TMPDIR` en disco.
- Pruebas dirigidas de los hallazgos corregidos: 23 passed.
- Suites relacionadas: 62 + 12 + 76 (1 skipped) + 6 passed.
- Linters sobre los archivos modificados: sin errores (black, ruff, flake8, mypy, pydocstyle,
  complexipy ≤ 20).
- Primera suite completa sobre el árbol con las correcciones iniciales: 19 failed, 6041 passed,
  89 skipped, 1 xfailed. Los 19 fallos se analizaron y resolvieron (fixtures Cloud con concesión
  explícita, alcance de listas de precios independiente del módulo de ventas, búsqueda sin
  compañía con catálogo vacío y restauración del alcance global documentado del cierre fiscal
  #1315).
- Suite completa final: **6060 passed, 89 skipped, 1 xfailed** (`pytest -n auto`, SQLite,
  3940 s), sin fallos.

## Segunda revisión independiente

Tras la primera remediación se ejecutó una re-auditoría desde cero:

- **SHA de partida de la segunda revisión:** `aa7b53e9b92f01818784e4ecea76f2778d09d7d8`.

- Lectura manual de `auth/*`, `decorators.py`, `auth/permisos.py`, `company_context.py`,
  `admin/routes.py` (completo), `admin/services.py` (guardas, último admin, aprobaciones),
  `api/__init__.py` (inventario de 45 rutas y guardas de flujo documental), `portal/__init__.py`,
  `printing/routes.py`, `printing/admin_routes.py`, `imports/routes.py`, `reportes/routes.py`,
  `reportes/helpers.py`, `query_tools/permissions.py`, `bancos/routes.py` y `bancos/services.py`
  (pagos), `contabilidad/routes.py` (acciones de comprobantes), `device_verification.py` y
  `account_throttling.py`.
- Cuatro exploraciones paralelas de patrón de riesgo sobre `cacao_accounting/`: (1) inyección SQL,
  SSTI, ejecución de código, deserialización; (2) path traversal, SSRF, open redirect, servido de
  archivos, descompresión; (3) aislamiento multiempresa e IDOR en admin/portal/reportes/impresión/
  confirmaciones; (4) secretos, configuración, tokens, JWT, rate limiting, Docker.
- Inventario AST de todas las rutas de los blueprints operativos y sus decoradores de guardas.
- Resultado: SEC-017 a SEC-021 (ver `findings.md`), todos corregidos con pruebas de regresión;
  sin SQLi, SSTI, SSRF, traversal, ejecución de comandos ni secretos versionados.
- Controles de la segunda revisión: suites dirigidas de impresión/adjuntos/reportes/imports/
  alcance Cloud y catálogo (1321 passed, 9 skipped), prueba del XLSX (8 passed), reportes de
  compañía (11 passed) y limitación (23 passed). Linters sobre el paquete completo: flake8, ruff,
  pydocstyle, mypy (268 archivos), black, complexipy (≤ 20) y bandit sin errores.
- Suite completa de la segunda revisión (`pytest -n auto`, SQLite): 6069 passed, 89 skipped,
  1 xfailed. El único fallo fue un worker eliminado por el OOM killer del entorno
  (`Out of memory: Killed process`, `dmesg`); el archivo afectado pasa completo de forma aislada
  (8 passed), no es un defecto de código.

## Tercera sesión: auditoría independiente propia

A petición expresa de la persona responsable se ejecutó una auditoría de seguridad propia
desde cero, sin asumir como evidencia los hallazgos de las sesiones anteriores (se usan solo
como contexto). SHA inicial: `bf6dc12fa159a845d28d82387c8737e1bc637ced` (más el arreglo de
lint `2a09213f` ya commiteado).

- **Método:** inventario AST de rutas (521 rutas con sus decoradores) y clasificación de las
  15 sin guarda directa (públicas por token, login/OTP/recuperación con rate-limit,
  `ping`/`health`/`ready`/`sw.js`); patrones de riesgo sobre todo el árbol (SQL crudo: solo
  constantes/`PRAGMA` con enteros internos, sin interpolación de usuario; sin
  `eval`/`exec`/`pickle`/`yaml.load`/`subprocess`; sin clientes HTTP de servidor —sin SSRF—;
  `x-html` del flujo documental con `escHtml` en cada campo, comillas incluidas; relectura de
  la fábrica de aplicación: CSRF global, cookies `HttpOnly`/`SameSite=Lax`/`Secure`,
  cabeceras, sesión permanente de 30 min, `SECRET_KEY` efímera si no se configura).
- **Hallazgos propios:** SEC-022 (JWT en claro en caché, corregido en `ecd97f2a`),
  SEC-023 (`_is_print_admin` divergente, corregido en `ecd97f2a`), SEC-024 (endpoints
  públicos sin rate-limit, corregido en `ecd97f2a`), SEC-025 (npm: overrides
  `unzipper`/`cross-spawn`/`glob`/`minimatch` con `npm audit` en 0; Python: `black`
  26.10.1 y extras Cloud fijados exactos tras `pip-audit`),
  SEC-026 (lint rojo de la entrega anterior, corregido en `2a09213f`).
- **Evaluado y aceptado sin cambio:** opt-in `allow_unauthenticated` de llamantes internos
  de servicios de pago (no alcanzable sin ruta autenticada; retirarlo rompía la arquitectura
  de servicios internos), `public_token` de impresión en claro (se imprime en el documento),
  `ProxyFix` (SEC-009).
- **Pruebas:** `tests/test_own_security_audit_hardening.py` (3 regresiones) + suites de
  caché de token, plantillas de impresión, confirmación de saldos y pagos de flujo
  documental en verde en SQLite (69 passed en el subconjunto afectado); `npm ci` +
  `npm test` en verde (238 passing); flake8/ruff/pydocstyle/black/mypy/complexipy/bandit
  sobre los archivos editados sin errores.
- **PostgreSQL:** suite `-m database` contra PostgreSQL local con reset limpio (base creada
  desde cero), espejo del job `databases/engines` del CI: **321 passed, 7 skipped**.
- **CI de GitHub:** corrida `48989855645` sobre `b0cb8c4c` en **verde completo** (lint de
  Python y JavaScript, `databases/engines`, `cache-isolation`, y pytest en 3.13 completo,
  3.13 Desktop y 3.14 completo). Las corridas previas canceladas por concurrencia push/PR
  no se cuentan como evidencia; la sesión paralela que comparte el árbol siguió commiteando
  después (`0313a7f9`), con sus propias corridas.

## Pendiente / fuera de esta sesión

- Configurar `CACAO_PUBLIC_BASE_URL` y `CACAO_TRUSTED_HOSTS` en despliegues Cloud
  (SEC-007/009).
- Rotar la credencial de la base detectada en el archivo local no versionado (SEC-012).
- Endurecimiento de CSP y fijado de dependencias Cloud (SEC-008/011).
- Verificación con PostgreSQL depende de que el servicio esté disponible en el entorno.
- La auditoría no revisó manualmente cada una de las 267 fuentes Python; se priorizaron
  las superficies de entrada, autorización, sesión, compañía, archivos y secretos.

## Cuarta revisión independiente — configuración contable y S5146

- **SHA base:** `6def1e3da0b28c3926f4bc4f36086cf4ace8212e` (rama `development`).
- **Método:** inventario AST de rutas y guardas, revisión directa de
  `contabilidad/routes.py`, servicios de flujo documental y pagos, fábrica de
  aplicación, autenticación y flujos de caja; pruebas HTTP con dos compañías y
  usuarios con y sin concesión; `bandit` sobre todo el paquete sin hallazgos.
- **Hallazgo propio:** SEC-027 (configuración contable y entidades sin
  aislamiento por compañía en Cloud), corregido con
  `tests/test_accounting_config_company_scope.py` (23 escenarios).
- **Observación estática S5146:** verificada como falso positivo; se concentró
  el saneador de redirecciones en `cacao_accounting/redirects.py` y se amplió
  `tests/test_auth_open_redirect.py` a 81 casos (SEC-028).
- **Pruebas dirigidas:** 160 passed en las suites relacionadas
  (configuración contable, entidades, cierres fiscales, catálogo contable,
  guardas contables, redirecciones y acciones de escritura).
- **Linters:** black, ruff, flake8, mypy, pydocstyle y complexipy (≤ 20) sin
  errores en los archivos modificados.
- **Pendiente de decisión de producto:** las entidades bancarias (`Bank`) y los
  catálogos globales de moneda/UOM siguen siendo configuración compartida
  editable por cualquier perfil con permiso de edición del módulo; se evaluó
  como riesgo de configuración compartida, no como fuga entre inquilinos.
