# Progreso de la auditoría de seguridad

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

## Pendiente / fuera de esta sesión

- Configurar `CACAO_PUBLIC_BASE_URL` y `CACAO_TRUSTED_HOSTS` en despliegues Cloud
  (SEC-007/009).
- Rotar la credencial de la base detectada en el archivo local no versionado (SEC-012).
- Endurecimiento de CSP y fijado de dependencias Cloud (SEC-008/011).
- Verificación con PostgreSQL depende de que el servicio esté disponible en el entorno.
- La auditoría no revisó manualmente cada una de las 267 fuentes Python; se priorizaron
  las superficies de entrada, autorización, sesión, compañía, archivos y secretos.
