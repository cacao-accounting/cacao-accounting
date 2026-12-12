# Informe final de la auditoría de seguridad

> **Auditoría independiente posterior en curso:** el informe histórico que sigue no es el
> dictamen del árbol actual. La revisión iniciada en `3817318f` identificó SEC-029 a
> SEC-033 y remediaciones adicionales de SEC-007/009; sus resultados y limitaciones se
> registran en `progress.md` y `findings.md`. Se integró el remoto hasta `751af3aa`.
> La suite completa del candidato, las verificaciones del contenedor y PostgreSQL y el CI
> del candidato final aún no se han confirmado. No se ha aprobado la liberación.

## Alcance efectivo

Auditoría integral de seguridad del código fuente de Cacao Accounting (Flask, SQLite/PostgreSQL,
Desktop/Cloud), con remediación directa de los hallazgos confirmados durante la sesión. No se
crearon issues en GitHub. Se preservó el trabajo paralelo de otras sesiones en el repositorio.

## Metodología

1. Lectura de `AGENTS.md`, de las decisiones registradas en `SESSIONS.md` y del estado del repositorio.
2. Inventario de puntos de entrada: rutas Flask, blueprints, API HTTP, portal, impresión pública,
   confirmación de saldos, herramientas de consulta/MCP y CLI.
3. Revisión del flujo de autenticación, sesión, revocación, permisos, roles y aislamiento por compañía.
4. Búsqueda dirigida de patrones de riesgo: SQL crudo interpolado, `|safe`/`x-html`, carga de archivos,
     rutas de sistema, deserialización, SSRF, ejecución de comandos, secretos y configuración.
5. Prueba dinámica de hipótesis con la suite existente y con pruebas de regresión nuevas.
6. Corrección en el código, verificación de la prueba reproductora y ejecución de controles.

## SHAs

- **Inicial:** `ff3c0661c53f543b10b7c3a6c44932e2279493d6`
- **Final:** `8d125a5d` (HEAD de código al validar, rama `development`) más el commit de
  documentación de esta auditoría. Incluye la remediación `cdc63481`, `10621af6`, `fca15e2c`,
  `85eaca6a`, `85a5bd6c`, `eda31d22` y `8d125a5d`.

## Superficies revisadas

Autenticación y sesiones, recuperación de contraseña, OTP y dispositivos, credencial API/JWT,
autorización por ruta, RBAC, aislamiento multiempresa, API HTTP, adjuntos, importaciones,
impresión/PDF y validación pública, portal de terceros, herramientas de consulta (MCP),
controles contables append-only, períodos cerrados, aprobaciones, secretos, configuración y
despliegue Desktop/Cloud. El detalle está en `progress.md`.

## Resumen de hallazgos por severidad

| Severidad | Cantidad | IDs |
| --- | --- | --- |
| Alta | 4 | SEC-006, SEC-007, SEC-016, SEC-017 |
| Media | 8 | SEC-001, SEC-003, SEC-004, SEC-005, SEC-008, SEC-009, SEC-019, SEC-020 |
| Baja | 7 | SEC-002, SEC-010, SEC-011, SEC-013, SEC-015, SEC-018, SEC-021 |
| Informativa | 2 | SEC-012, SEC-014 |

SEC-017 a SEC-021 provienen de la segunda revisión independiente ejecutada tras la primera
remediación; su detalle está en `findings.md`.

## Correcciones implementadas

- **SEC-001:** validación estricta del destino de retorno en `/auth/company`.
- **SEC-002:** verificación Argon2 señuelo para no revelar usuarios por tiempo.
- **SEC-003:** el cambio de contraseña propio revoca las demás sesiones y credenciales API.
- **SEC-004:** el lector XLSX usa `defusedxml` y rechaza entidades XML.
- **SEC-005:** la base SQLite y los adjuntos quedan restringidos al usuario del proceso.
- **SEC-006:** Waitress escucha solo en loopback en modo escritorio.
- **SEC-007:** enlaces de correo con base pública configurable y soporte de `TRUSTED_HOSTS`.
- **SEC-016:** el administrador en Cloud queda limitado a sus compañías asignadas en
  dashboards, búsquedas, adjuntos, importaciones, listados, filtros de período, ventas y precios.
- **SEC-017:** las plantillas de impresión en Cloud exigen concesión explícita de compañía;
  el listado y el formulario dejan de exponer metadatos de otros tenants.
- **SEC-018:** cota por entrada en el preflight XLSX de importación de líneas.
- **SEC-019:** el limitador honra `RATELIMIT_STORAGE_URI` (Redis del compose Cloud).
- **SEC-020:** `SECRET_KEY` obligatoria en el despliegue Cloud por compose.
- **SEC-021:** la guarda de alcance de reportes falla cerrada sin usuario autenticado.

Cada hallazgo incluye su prueba de regresión en `findings.md`.

## Controles fortalecidos y verificados

- Revocación de sesiones por versión de credencial y huella de token.
- Autorización de compañía centralizada y consistente entre módulos.
- Defensa en profundidad contra XXE en la importación XLSX.
- Permisos de archivos locales y superficie de red mínima en Desktop.
- Base pública/TRUSTED_HOSTS para cortar el envenenamiento de enlaces en Cloud.

Se verificaron además: Argon2, CSRF global, cookies `HttpOnly`/`SameSite=Lax`/`Secure`,
cabeceras HSTS/anti-clickjacking/nosniff, JWT con algoritmo fijo, validación estricta de adjuntos,
protección de fórmulas en exportaciones, plantillas de impresión en sandbox, ausencia de SQL
interpolado, de `eval`/`exec`/`pickle`/`yaml.load` y de comandos de sistema, y ausencia de secretos
versionados.

## Resultados de pruebas

- Pruebas dirigidas de los hallazgos corregidos: 23 passed.
- Suites de regresión relacionadas: 62 passed (seguridad de sesión, CSRF, búsqueda, flujo documental,
  impresión); 12 passed (dashboard, período de entregas, alcance admin Cloud); 76 passed y 1 skipped
  (caché, adjuntos, imágenes, importaciones, listados de inventario, búsqueda, bancos y catálogo
  contable); 6 passed (`test_cloud_admin_company_scope.py` final).
- Linters sobre los archivos modificados: black, ruff, flake8, mypy, pydocstyle y complexipy
  (≤ 20) sin errores.
- Suite completa final (`pytest -n auto`, SQLite): **6060 passed, 89 skipped, 1 xfailed**, sin fallos.
  La primera ejecución de línea base abortó porque los directorios temporales de pytest agotaron
  el `tmpfs` de `/tmp` (2 GB) y un worker terminó; se repitió con `TMPDIR` en disco, sin cambiar
  código por ese incidente. Una ejecución completa intermedia con las correcciones iniciales dio
  19 fallos, todos analizados y resueltos antes de la ejecución final.

## Riesgos residuales

- **SEC-007/SEC-009:** si un despliegue Cloud no define `CACAO_PUBLIC_BASE_URL` ni
  `CACAO_TRUSTED_HOSTS`, los enlaces de correo siguen dependiendo del Host de la petición y la
  IP de origen se toma de `X-Forwarded-For`. Debe impedirse el acceso directo al puerto interno.
- **SEC-008:** la CSP admite `unsafe-inline`/`unsafe-eval` por dependencia de Alpine.js.
- **SEC-010/SEC-013:** el bloqueo por cuenta permite una denegación de servicio temporal y cada
  intento fallido envía correo.
- **SEC-011/SEC-015:** extras Cloud sin fijar y actions de CI por etiqueta, con permisos por defecto.
- **SEC-012:** credencial en un archivo local no versionado; debe rotarse.

## Limitaciones

- No se revisaron manualmente las 267 fuentes Python ni los 1000 archivos de prueba; se
  priorizaron las superficies de entrada y los controles de autorización, sesión, compañía,
  archivos y secretos.
- Las pruebas con PostgreSQL dependen de que el servicio esté disponible en el entorno; el
  resultado multi-motor se toma de la suite ejecutada.
- El servidor MCP y los conectores externos no forman parte de este repositorio; se validó el
  contrato de solo lectura y el alcance por compañía de `query_tools`, asumiendo que el
  adaptador externo firma los scopes y no permite `allow_all_companies` a un principal no global.
- No se realizó pentesting de infraestructura, red o sistema operativo.
- El análisis de dependencias se hizo por inspección de versiones; no había una herramienta de
  CVEs instalada en el entorno.

## Auditoría independiente propia (tercera sesión)

A petición expresa se ejecutó una auditoría de seguridad propia desde cero sobre `bf6dc12`
(inventario AST de rutas, patrones de riesgo y lectura directa de los mecanismos centrales;
ver `progress.md` y SEC-022 a SEC-026 en `findings.md`). Hallazgos corregidos en esta sesión:
SEC-022 (JWT fuera de la caché en claro, `ecd97f2a`), SEC-023 (administración de impresión
según la política general de `/admin`, `ecd97f2a`), SEC-024 (rate-limit por IP en endpoints
públicos por token, `ecd97f2a`), SEC-025 (overrides npm `unzipper`/`cross-spawn`) y SEC-026
(lint de la entrega anterior, `2a09213f`). Riesgos aceptados sin cambio, con justificación en
`findings.md`: opt-in de llamantes internos en servicios de pago, `public_token` impreso en
el documento y `glob`/`minimatch` hasta que exceljs/mocha admitan los majors corregidos.

Evidencia de cierre de esta sesión (2026-12-12): suite `-m database` contra PostgreSQL local
con reset limpio, **321 passed y 7 skipped**; y corrida de CI de GitHub `48989855645` sobre
`b0cb8c4c` en éxito completo (lint de Python y JavaScript, `databases/engines`,
`cache-isolation`, pytest 3.13 completo, 3.13 Desktop y 3.14 completo). Las corridas
canceladas por concurrencia entre push y PR no se cuentan como evidencia. Con posterioridad
a esa corrida, la sesión paralela que comparte el repositorio siguió incorporando commits
(entre ellos el aislamiento de configuración contable por compañía, `0313a7f9`), cuyas
propias corridas de CI les corresponden.

## Conclusión

El producto queda materialmente más seguro: se corrigieron tres hallazgos de severidad Alta y
cuatro de severidad Media con pruebas de regresión, y se documentaron con mitigación o
aceptación explícita los riesgos restantes. No se identificaron inyecciones SQL, XSS explotables,
SSTI, SSRF, traversal ni secretos versionados. Los riesgos residuales son de configuración de
despliegue, endurecimiento de CSP y cadena de suministro, no defectos abiertos del núcleo.

## Cuarta revisión independiente (HEAD `6def1e3d`)

Se reejecutó una auditoría propia sobre la superficie de configuración
contable, el motor documental y el saneador de redirecciones. Resultado:

- **SEC-027 (Alta, Cloud):** listados y escrituras de series de numeración,
  contadores externos, entidades, revalorizaciones y comprobantes carecían de
  aislamiento por compañía; el bypass administrativo de `_accounting_company_scope`
  también aplicaba en Cloud. Corregido con 23 escenarios en
  `tests/test_accounting_config_company_scope.py`.
- **SEC-028 (Informativa, S5146):** la redirección del cambio de compañía es
  segura; se verificaron vectores de barra invertida, tabulador, controles,
  NUL, C1 y codificaciones múltiples. Se concentró el saneador en
  `cacao_accounting/redirects.py` y se amplió la cobertura a 81 casos. La marca
  de Sonar es un falso positivo por no modelar el saneador; no se suprimió.
- **Pruebas dirigidas:** 160 passed en las suites relacionadas; 104 passed en
  las dos suites nuevas/ampliadas de esta revisión.
- **Linters:** black, ruff, flake8, mypy, pydocstyle y complexipy (≤ 20) sin
  errores en los archivos modificados.
- **Riesgo compartido aceptado:** bancos (`Bank`), monedas y UOM son catálogos
  globales editables por perfiles con permiso de edición del módulo; no son
  datos de una compañía, pero su edición afecta a todos los inquilinos. Se deja
  documentado como decisión de configuración compartida.
