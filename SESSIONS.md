# Contexto de sesiones y decisiones técnicas

Este documento es la fuente de verdad para las decisiones técnicas pasadas del proyecto. No es una bitácora de QA
ni una especificación vigente: los estados, nombres y números de issue son históricos. El código es la autoridad
para el estado actual; las reglas de negocio y desarrollo están en `AGENTS.md`; la bitácora de cada tarea vive en
su issue.

Historial completo, con hallazgos, verificaciones y QA por issue:

```sh
git show fbef114431e603a89599c3c3c3de7e1a1cf5143e:SESSIONS.md
```

## Contabilidad y ledgers

- **Append-only**: no se borran filas de evidencia (GL, stock, AR/AP, subledger) ni se reescriben sus cifras; la
  corrección se hace con contraasientos. Sí pueden cambiar el estado lógico y los saldos derivados
  (`outstanding_amount`, `unallocated_amount`, `status`, `is_cancelled`). La anulación es monotónica.
- **Multilibro**: los módulos operativos publican en todos los libros activos; solo Contabilidad elige libros. Un
  documento no se duplica por libro.
- **Libros definidos en el setup inicial**: la persona implementadora es responsable de definir, antes de registrar la
  primera operación, todos los libros contables que usará la compañía. El sistema puede aceptar libros nuevos con la
  compañía ya en operación, pero no garantiza su integridad histórica —carecerán de las valoraciones GL, AR/AP e
  inventario de los movimientos anteriores y el cierre de período lo reportará como inconsistencia— ni existirá un
  proceso para sincronizarlos retroactivamente. Si se requiere la historia completa en el libro nuevo, la vía
  soportada es rehacer el setup desde cero solo en una base de desarrollo sin datos reales; en la base dogfooding
  congelada esa vía está prohibida y aplica el pipeline de migraciones aprobadas de `AGENTS.md`. Nunca se rellena
  evidencia histórica.
- **Multimoneda**: cada libro conserva su moneda funcional y conversión histórica; el importe base de la entidad no
  se reutiliza en otros libros. Si falta una tasa, se bloquea el registro completo.
- **Reportes operativos por libro principal**: los reportes operativos se leen y expresan en la moneda del libro
  principal (`primary_ledger_id`). Solo Bancos puede mostrar reportes en la moneda de la cuenta bancaria. La
  cobertura multilibro y multimoneda corresponde a Contabilidad y R2R.
- **AR/AP por documento**: el saldo del tercero es la suma de documentos no cerrados. Anular un pago devuelve el
  saldo de las facturas asociadas sin borrar el pago original ni su anulación.
- **Anulación vs reversión**: la anulación es del mismo período y fecha; la reversión es de otro período. Ambas se
  representan con contraasientos, nunca con borrado.
- **Cierre fiscal**: `is_closed` es la autoridad para bloquear movimientos y decidir elegibilidad; `enabled` solo
  controla consulta y reportes. Un período cerrado puede seguir disponible para lectura.
- **Aperturas de pago**: el GL de apertura se asocia solo cuando el pago no tiene `references`; con referencias, la
  apertura no apunta al GL.
- **Referencias documentales**: las notas de crédito/débito de compra resuelven `PurchaseInvoice`; las de venta,
  `SalesInvoice`. No se cruzan familias aunque compartan tabla física.
- **Líneas GL**: cada línea se resuelve a un solo lado en la moneda del libro. Si trae débito y crédito a la vez se
  registra por su neto (prevalece el lado mayor por la diferencia); nunca se persiste con ambos lados. Si el importe
  se cuantiza a cero, la línea no tiene representación contable: se descarta sin crear asiento de ajuste ni bloquear
  el posting.

## Impuestos, precios y costos

- **Impuestos incluidos**: se descomponen agrupando las tasas porcentuales por definición de base (`base_mode`,
  conceptos incluidos y excluidos), no por secuencia. Los cargos fijos y manuales se reconocen íntegros y se
  excluyen de la base porcentual. La secuencia solo ordena el procesamiento.
- **Casos límite fiscales**: una línea con importe cero es información válida y no equivale a ausencia de líneas;
  `grand_total` solo respalda documentos sin líneas. El motor rechaza bases de prorrateo no positivas cuando hay
  cargos distintos de cero; los cargos de valor cero son válidos.
- **Retenciones**: no pueden exceder la obligación liquidada; pueden reducir el efectivo a cero. Un pago con
  efectivo cero solo se admite con referencias aplicadas y cobertura por descuento, diferencia cambiaria o
  retención. La configuración del proveedor es la autoridad para sus retenciones; una regla ordinaria no se
  interpreta como retención.
- **Aplicación de pagos**: descuento más diferencia cambiaria no pueden consumir toda la asignación; debe quedar una
  porción de efectivo conciliable. Un documento extranjero exige tasa positiva antes de aplicar la referencia.
- **Transferencias internas**: la conversión cross-currency usa la tasa del sistema, no la tasa por defecto de la UI.
- **Landed cost**: el prorrateo exige base positiva por método; no se elige una línea arbitraria ni se aplica un
  método alternativo implícito.
- **Pronóstico de caja**: usa el saldo canónico (`compute_outstanding_amount`), no las columnas cacheadas. El
  respaldo por saldo persistido se limita a objetos no ORM o a la ausencia explícita de la tabla de relaciones.
- **Analítica**: la participación se calcula como importe dividido entre total, conservando el signo contable; un
  total cero se presenta como 0 %.

## Política aprobada de precisión monetaria y redondeo

La precisión monetaria final la determina `Currency.decimals`; no depende de los decimales del importe de origen ni de una precisión mínima global. NIO y USD se contabilizan con dos decimales cuando así estén configuradas. Los cálculos intermedios de conversión, impuestos, valoración, costos unitarios y prorrateos conservan alta precisión decimal. Al publicar, cada importe monetario se cuantiza según la moneda funcional del libro contable de destino.

Los residuos legítimos que permanezcan después de la cuantización final se contabilizan con `CompanyDefaultAccount.default_rounding_account_id`. No se crea asiento de ajuste por una diferencia menor a la unidad monetaria mínima que desaparezca al cuantizar correctamente. Se mantiene la validación estricta de balance exacto por libro; la cuenta de redondeo no se utiliza para ocultar errores de cálculo, diferencias materiales ni inconsistencias de contabilización.

La cuantización debe preservar la consistencia por documento entre GL, AR/AP Ledger, Stock Ledger y los importes documentales. La revisión cubre transversalmente O2C, S2P, R2R, I2F y CTM, incluidos libros múltiples y monedas con 0, 2, 3 y hasta 8 decimales, documentos multilínea, residuos positivos y negativos, cancelaciones y reversiones. Se reutilizan los mecanismos contables y la cuenta de redondeo existentes; no se agregan entidades ni migraciones para esta política.

Esta política fue aprobada por la persona responsable durante la investigación de #2534 (2026-12-05). Investigar y corregir `money_quantum()`, `_to_company_currency()` y la materialización final de asientos Multi-Ledger según este contrato.

## Inventario y valoración

- **Kardex inmutable**: solo `is_cancelled` puede mutar; el borrado físico y la reescritura de cifras están
  bloqueados. La anulación es recíproca, del mismo período habilitado y abierto, y crea contrapartidas append-only;
  no existe reversión de inventario en otro período.
- **Valoración por compañía**: el método (`moving_average`/`fifo`) no depende de la bodega y no puede cambiarse si la
  compañía ya tiene operación de inventario.
- **Devoluciones FIFO**: consumen capas fijadas a la recepción origen y crean una capa de salida con costo
  histórico. Si no hay capa o cantidad suficiente, el posting se bloquea; no se permiten capas de retorno con costo
  derivado de la tasa de la devolución ni saldo FIFO negativo.
- **Transferencias**: origen y destino deben ser bodegas distintas; el rechazo ocurre antes de consumir capas FIFO.
- **UOM, lotes y seriales**: la UOM base y los flags de control (lote/serie/vencimiento) quedan bloqueados tras el
  primer movimiento. Las salidas validan obligatoriedad, disponibilidad y vencimiento a la fecha de posteo.
- **Roles**: compras y ventas no reciben ni despachan inventario; solo el usuario de almacén opera recepciones y
  entregas. Compras y ventas conservan la vista de consulta.
- **Devoluciones de compra**: la devolución física no es un documento AP. No cancela el matching de la factura ni
  reduce por sí sola el saldo del proveedor; una nota de crédito explícita es la que reduce `outstanding_amount`.
- **Líneas de borrador**: se versionan con `is_superseded` en lugar de borrarse; los lectores usan solo la versión
  vigente y los eventos de aprobación son idempotentes por documento y ciclo.
- **Reconciliación de stock**: un ajuste mixto (cantidad positiva, valor negativo) se rechaza antes de mutar la
  línea, el bin o las capas, porque puede producir tasa unitaria negativa y separar GL de kardex.

## Caja chica y tesorería

- **Documentos append-only**: conciliaciones y reposiciones conservan saldos derivados del GL; el ajuste contable de
  una conciliación requiere acción explícita y cuenta de diferencia.
- **Reposición**: sigue borrador → solicitado → aprobado → reembolsado y crea una Nota de Débito bancaria (débito
  Caja Chica, crédito Banco). Admite monedas distintas cuando las tasas necesarias están disponibles; si falta una
  conversión requerida, bloquea la operación sin efectos parciales. El importe bancario se convierte con Currency
  Resolver y el posting valora cada línea por libro. Criterio aprobado en #1270 y confirmado por la persona responsable
  durante #2594.
- **Reserva por defecto**: no implementar reservas automáticas de gastos; criterio confirmado por la persona
  responsable durante #2594. El vínculo explícito del gasto con su reposición conserva la idempotencia existente.
- **Idempotencia**: una reposición genera a lo más una nota de débito y una
  conciliación un solo ajuste. Se resuelve con lock y transición condicional,
  no con claves idempotentes.

## Concurrencia e idempotencia

- **Patrón**: lock de fila (`SELECT ... FOR UPDATE`) más transición condicional, reutilizando
  `_lock_document_for_transition`. Se descartaron columnas `idempotency_key` y restricciones unique parciales; la
  decisión sigue abierta en #1653.
- **SQLAlchemy**: `FOR UPDATE` no refresca una instancia ya cargada en el identity map; se requiere
  `populate_existing` antes de reevaluar la guardia. Sin él se duplican efectos concurrentes.
- **SQLite**: ignora `FOR UPDATE`; en Desktop la protección es un solo usuario más guards de servicio.
- **Flujos cubiertos**: submit/cancel, pagos AR/AP, conciliación bancaria, subledgers, caja chica y revaluación
  cambiaria.
- **Revaluación**: `run` bloquea la fila del período (empresa + período) antes de leer corridas previas; `void` usa
  transición condicional y la reversión automática salta corridas ya anuladas.
- **Pendientes**: aplicaciones AR/AP y cierres/presupuestos/configuración.

## Auditoría y controles internos (Cloud)

- **Inmutabilidad de evidencia**: los guards impiden mutar `audit_trail`, `approval_action`, `audit_log`, el ledger
  y los datos financieros posteados; solo se admite estado derivado.
- **Cuatro ojos**: el aprobador debe ser distinto de todos los preparadores, estar activo y autorizado, y tener
  rango al menos igual al máximo de los preparadores. `approve` es la autoridad de aprobación; `approval_rank` es la
  jerarquía de independencia. Un admin solo puede ser aprobado por otro admin distinto. Sin autoaprobación ni
  preparadores/aprobadores sin clasificar; el bypass silencioso se rechaza (fail-closed).
- **Reglas de aprobación deterministas**: se ordenan por `approval_level DESC`, `min_amount DESC`, `id`; la
  selección prefiere mayor nivel, luego el rango más específico y finalmente `id`, independiente del orden de la
  base.
- **Configuración de matching**: `PurchaseMatchingConfig`/`SalesMatchingConfig` se actualizan solo por su servicio.
  Los cambios que debilitan controles se enrutan a revisión `config_change`; la conciliación previa conserva su
  snapshot histórico.
- **Cadena de auditoría**: SHA-256 sobre el contenido canónico de la fila (incluye timestamp UTC; v2 incluye `id`),
  encadenada en `before_flush`, idempotente ante rollback y verificable con `cacaoctl audit-verify`. Las filas
  legacy sin hash se excluyen como cola heredada.
- **Límites de la cadena**: un DBA con UPDATE directo puede rearmarla; la defensa real son los GRANT/REVOKE de
  despliegue. Escritores concurrentes en PostgreSQL requieren serialización/advisory lock; el patrón asume READ
  COMMITTED. Solo cubre `audit_trail`; `approval_action` y `audit_log` dependen de la inmutabilidad runtime.
- **`cacao_config`**: los UPDATE/DELETE Core directos están bloqueados; los prefijos sensibles se centralizan en una
  sola lista. El flush ORM queda exento.
- **Desktop**: las revisiones y los controles Cloud no aplican; el comportamiento es síncrono y sin flujo de
  aprobación.

## Acceso multiempresa y caché

- **Dos capas**: el rol define qué puede hacer un usuario; `UserCompanyAccess` define en qué compañías. Ambas se
  exigen antes de operar. Los libros contables ya no autorizan usuarios; el posting resuelve todos los libros
  activos de la compañía.
- **Aislamiento**: un usuario no debe conocer compañías que no tiene asignadas. Los administradores conservan acceso
  global. Los usuarios sin grant no reciben resultados que revelen compañías ajenas.
- **search-select**: cuando la solicitud no declara compañía, el backend aplica el conjunto de compañías
  autorizadas. Los artículos son globales; los terceros se restringen por `CompanyParty` activo y se deduplican con
  `DISTINCT`.
- **Jerarquías**: las APIs exigen permiso `accounting/consultar` sobre la entidad y rechazan árboles con vínculos
  padre/hijo entre compañías.
- **#1705 — Unit/Project**: cada padre y todos sus descendientes deben permanecer en la misma compañía. La validación
  también se ejecuta al quitar el padre propuesto para impedir que cambiar la compañía del nodo fracture el árbol;
  los selectores muestran solo padres de compañías autorizadas y, si se eligió una, de esa misma compañía.
- **Caché**: Redis es opcional y requiere `CACHE_REDIS_URL` explícita; Desktop no depende de caché. La llave incluye
  usuario y alcance de compañías, se reevalúa en cada solicitud y se invalida después del commit. TTL de datos
  maestros: 300 s. El rate limit usa `RATELIMIT_STORAGE_URI` y no hereda la URL de caché.

## Reportes y datos

- **EFE NIC 7**: configuración explícita obligatoria; el reporte se bloquea mientras existan cuentas con movimiento
  sin clasificar. La sugerencia por `account_type` es solo visual. Solo honra compañía/libro/período y excluye
  anulados, reversas y cierres fiscales.
- **Períodos**: el backend no confía en fechas del navegador. `as_of_date`, `date_from` y `date_to` deben coincidir
  con el período resuelto; se prefiere id sobre nombre para desambiguar períodos homónimos. `default_when_missing`
  es una bandera opcional para listados operativos.
- **Clasificación contable**: el aviso de cuenta desconocida se emite solo para valores vacíos o desconocidos; las
  cuentas de balance válidas no se marcan como desconocidas.
- **SQLAlchemy**: se aplica `selectinload` solo donde se midió un N+1; las importaciones usan un savepoint por fila
  para conservar las válidas; no se crean índices sin EXPLAIN y validación multi-motor.

## Internacionalización e impresión

- **i18n**: toda cadena visible se marca para traducción; español como base e inglés en `messages.po`. La guarda AST
  detecta f-strings incompatibles, incluidas variantes con contexto y pluralización.
- **Impresión**: en Desktop se oculta la exportación PDF porque WeasyPrint no está disponible; la vista
  previa/impresión se conserva.

## Entorno y calidad

- **Desktop** es la base operativa: una empresa, un usuario y SQLite. No asume Redis ni WeasyPrint. **Cloud** añade
  multiusuario, multiempresa y servicios opcionales; el sistema no debe fallar por falta de caché.
- **Importaciones masivas en Desktop**: por su uso de bajo volumen, Desktop no requiere un flujo de trabajo de
  importación masiva. El asistente de lotes no es criterio de aceptación para Desktop; los recorridos de ese modo
  deben usar las operaciones individuales disponibles y no afirmar que un adaptador de importación equivale a una
  ruta de captura manual.
- **Esquema (base congelada, 2026-12-12)**: la base dogfooding contiene datos reales de un emprendimiento
  familiar y queda congelada en los modelos de HEAD `ff3c0661` / Alembic `20260809_0001`, tras la actualización
  autorizada que la llevó a ese esquema (respaldo previo verificado en `/root/cacao-backups/dogfooding-20261212T031824Z/`,
  fuera del repo). A partir de ahora las migraciones Alembic explícitas son requeridas para cualquier cambio de
  esquema, y ninguna alteración a una base con datos se aplica sin anuncio, discusión, análisis y aprobación
  expresa previa; el pipeline completo y las prohibiciones están en `AGENTS.md`. Nunca se recrea, resetea ni
  fuerza el borrado de la base congelada como mecanismo de actualización. Las bases de desarrollo sin datos
  reales y las de prueba siguen creándose con `create_all()` y marcándose en `head`.
- **SQLite/FK (#1630)**: la advertencia histórica subsiste solo para bases locales de desarrollo sin datos
  reales previas a activar `PRAGMA foreign_keys`: esas pueden recrearse. Las bases con datos reales no se
  descartan ni se reparan automáticamente; cualquier reparación o migración sigue el pipeline de aprobación.
- **Calidad**: black a 127 caracteres, ruff, flake8, mypy, pydocstyle, complexipy ≤ 20 en código nuevo y pytest. El
  runner descubre `test_*.py` de forma recursiva; los utilitarios no son tests.
- **Reloj en las pruebas del pronóstico de caja (2026-12-15)**: `get_cash_forecast_matrix` resuelve «hoy» con
  `date.today()` cuando la vista no le pasa fecha, y la regla del módulo excluye del saldo proyectado las
  proyecciones manuales del período en curso con fecha ≤ hoy. Las pruebas HTTP que proyectan al 2026-12-15
  (`test_cash_forecast_compare_labels.py`, `test_cash_forecast_non_finite_amount.py`) dejaron de pasar al llegar esa
  fecha: el comparativo mostraba ceros y el detalle perdía el aviso «Matriz incompleta». Se corrigió la prueba, no la
  regla: el fixture `reloj_pronostico` (con `PRONOSTICO_HOY = 2026-11-30`) congela el reloj del servicio y deja intacta
  la ruta productiva. La fecha congelada debe quedar dentro de FY2026 y antes de las fechas de proyección. Pendiente
  de decidir (no se cambió el core): exponer un punto de inyección de «hoy» en las vistas del pronóstico para que la
  fecha de corte sea verificable desde HTTP y consultable en reportes.
- **mypy con PYTHONPATH inyectado**: puede requerir `env -u PYTHONPATH` para evitar un `pathspec` externo que
  sombrea el del `.venv`.

## Contexto de issues (caché local)

- **Fuente de contexto**: el trabajo de estabilización usa una caché local de issues en `.local/github/issues.db`
  (SQLite) en lugar de consultas en vivo a la API de GitHub. Se evita así el rate limit de GitHub y se trabaja sobre
  un conjunto congelado de issues, de modo que el análisis y los commits son reproducibles aunque el tablero cambie.
- **Contenido de la instantánea** (2026-11-09): 1.245 issues abiertos, 4.055 comentarios, 2.740 vínculos
  issue-etiqueta, 29 etiquetas, 578 sub-issues y 59 umbrellas `root` repartidos en 8 fases. Incluye búsqueda FTS5
  insensible a acentos y las vistas `v_issues`, `v_phases` y `v_umbrellas`.
- **Sincronización**: `python scripts/sync_github_issues.py` (stdlib + `gh`). La caché es una foto, no una fuente
  autoritativa: antes de citar un issue se confirma contra el código. `.local/` está fuera de Git.
- **Límites**: la caché no sustituye la verificación en el repositorio ni las pruebas; solo aporta el enunciado y la
  discusión histórica de cada issue.

## Decisiones abiertas

- **#1653**: unique parcial con clave de idempotencia frente a lock más transición condicional. Se eligió el lock;
  la alternativa queda needs-review. Faltan los flujos hijos enumerados arriba.
- **Cadena de auditoría**: concurrencia real en PostgreSQL, escenarios REPEATABLE READ, paginación de la verificación
  y cobertura de `approval_action`/`audit_log`.
- **Cuatro ojos**: excepciones explícitas por módulo y compañía (con motivo, autorizador y vigencia) si el negocio
  las requiere; hoy no hay bypass.
- **Despliegue ICFR**: las bases ya desplegadas no reciben por migración las columnas de rank/snapshot; requieren
  recreación o clasificación manual.

## Notas de mantenimiento

- El procedimiento `AUDIT_MATRIX.csv` / `AUDIT_PROMT.md` fue retirado; su contenido histórico queda en Git y no debe
  citarse como vigente.
- Los números de issue y los nombres de funciones citados son referencias históricas; verificar el código antes de
  asumir que la decisión sigue implementada igual.

## Referencias

- `AGENTS.md`: reglas de negocio y desarrollo vigentes.
- `docs/cloud/internal-controls.md`: controles internos, despliegue y GRANT/REVOKE.
- `docs/tax-cost-engines/`: motor fiscal, retenciones, landed cost y auditoría.
- `docs/redis_data_cache.md`: contrato de caché.
- `docs/precision_contract.md`: contrato de precisión decimal.

## Interfaz

- **Barra lateral en escritorio**: puede colapsarse a una columna de iconos desde 768 px; al pasar el mouse o
  enfocarla con teclado muestra las etiquetas temporalmente. El ajuste solo dura mientras la página está abierta.
  En móvil se conserva el menú colapsable existente.


## SonarCloud issues (2026-12-19)
- Consulta publica de SonarCloud devolvio 14 issues OPEN en el proyecto.
- Deduplicados en compras y ventas los literales de idempotencia y descuento; el auditor de indices se dividio para reducir complejidad y smart-select usa encadenamiento opcional.
- La ruta de serie contable retorna abort(404) explicitamente para cortar el acceso a la serie ausente.
- Las rutas de cash forecast ya usan safe_internal_redirect_path; los tests de seguridad lo verifican. El issue S930 apunta a una llamada que no existe en el codigo actual.
- Pruebas dirigidas: 143 pytest pasaron; 48 tests JavaScript pasaron. Black, Ruff, Flake8, mypy, pydocstyle, complexipy y Bandit pasaron. Pylint conserva hallazgos preexistentes en modulos grandes y en el bootstrap del script.


## Migración de dogfooding (2026-12-24)
- Dogfooding en Northflank quedó con el esquema desactualizado porque la plataforma no ejecuta la fase
  `release` del Procfile; el arranque del servidor solo verifica (`permitir_migrar=False`) y aborta.
- Diagnóstico de solo lectura: base `outdated` en `20260809_0001` con 9 revisiones pendientes; bootstrap completo.
- Respaldo verificado con `pg_dump` (SHA-256 + `pg_restore --list` OK) antes del DDL, fuera del repositorio.
- Se aplicaron las 9 revisiones sin tocar datos; el contrato estructural quedó en `partial` por 4 FK
  faltantes en `petty_cash_expense` y `petty_cash_expense_tax_line` (las migraciones 20261221_0002/0005
  crearon las columnas sin FK) y por 6 tablas `pos_*` del plugin externo `cacao-pos` nunca cargado en el
  servidor (solo presente en el venv local; no forma parte del contrato del despliegue).
- Nueva migración `20261224_0001` agrega las 4 FK (RESTRICT/CASCADE y SET NULL/CASCADE según modelo),
  idempotente y reversible, con prueba de round-trip, idempotencia y rechazo de huérfanos.
- Tras aplicar la cadena completa el estado de dogfooding es `current`; el deployment puede arrancar.
- Pendiente de plataforma: crear en Northflank el Job de migración (Custom process → `release`) y
  colocarlo en el workflow antes del despliegue, con backup previo; CD deshabilitado por el operador.

## Simplificacion del estado Alembic en Pre-Alpha (2026-12-23)
- Se conserva solo `20260809_0001_baseline.py`; la revision de la unica base en `env` se verifico como `20260809_0001` y no se ejecuto DDL.
- El estado de migracion depende del stamp Alembic. Se retiro la inspeccion completa de columnas, indices y restricciones; se conserva el estado de bootstrap para decidir si se muestra el setup inicial.
- Se retiraron las pruebas que dependian de la cadena eliminada o del estado de migraciones. La prueba estatica de traducciones paso (3 casos); el smoke de bootstrap SQLite reporto `bootstrap_incomplete` como esperado.
- La aplicacion inicio y fue accesible en el puerto 8080 con la base configurada en `env`.
- Ruff, Black, Flake8, mypy, pydocstyle, complexipy y Bandit pasaron. La suite pytest de bootstrap no se completo localmente por restricciones de acceso del directorio temporal de Windows; la CI de GitHub queda pendiente.
## Tests de reversa de stock (2026-12-23)
- Los tres fallos de CI usaban `_LEDGER_CANCELLATION_ACTIVE.set((voucher_type, voucher_id))`, que guarda dos strings en vez de un conjunto de pares autorizado.
- Las pruebas ahora usan `ledger_cancellation_scope()` junto con `authorized_posting()`; no se cambio el servicio productivo.
- Verificacion local: 13 pruebas de reversa pasaron; Ruff, Black, Flake8 y pydocstyle pasaron. GitHub CI queda pendiente del push autorizado por la tarea.

## Cierre administrativo de landed cost en la base real (2026-12-24)
- Se generó y verificó un respaldo lógico JSON desde `env` fuera del repositorio: 180 tablas, 4,563 filas, SHA-256 `9a33d0cedfb8c80d5beb6e89080da10fab3f9a835628c03fd990684da011e555`.
- Se aplicó `20261224_0001` a PostgreSQL. La tabla `import_landed_cost_administrative_closure` quedó creada con 31 columnas y sus índices.
- Se eliminó la migración del árbol de Git según la decisión Pre-Alpha; la base conserva la tabla y el stamp quedó en el único baseline publicado `20260809_0001`.
- `verificar_esquema_base_datos(permitir_migrar=False)` informó `current`; Waitress inició con `DATABASE_URL` cargada desde `env` y `/` respondió HTTP 200 en el puerto 8080.

## Canal de cancelación POS (2026-12-27)
- `cancel_document` acepta `authorization="pos"` para cancelar documentos de
  ventas POS, siguiendo el alcance explícito usado para el posting de cobros.
- La autorización exige usuario activo, permiso POS `anular`, acceso a la
  compañía y vínculo del documento con una factura POS; para pagos se verifica
  la clave de idempotencia POS de la referencia.
- El servicio no hace commit. POS coordina pagos, entrega y factura dentro de
  su transacción; no se alteran autorizaciones generales del core.
- Pruebas y CI quedan pendientes de ejecución para este cambio.

## Preparaci?n PR #2830 (2026-12-24)
- Se conserva CAPITALIZED_INVENTORY_REFERENCE al crear reversas GL para permitir la cancelaci?n de facturas con cargos capitalizados.
- El hallazgo de fecha de rendici?n ya estaba corregido en HEAD: la fecha persistida coincide con la usada para el diario; la prueba dirigida lo verifica.
- SonarCloud report? Quality Gate Passed y 8 issues de mantenibilidad abiertos. No se encontr? par?metro ledger_code sin uso en posting_service.py; todos los par?metros de ese nombre se usan en sus funciones.
- Verificaci?n dirigida: tests/test_cancel_purchase_invoice_own_landed_cost.py y tests/test_petty_cash_expense_draft_2825.py, 11 passed. Flake8, Ruff, pydocstyle, mypy, Black, complexipy y Bandit pasaron.

## Limpieza de deuda de analisis estatico en el core (2026-12-30)
- `77a9a063`: retirados parámetros muertos en `_consume_outgoing_layers`,
  `_flush_petty_cash_edit` y `_validate_currency_edit`; retornado único en
  `_persist_petty_cash_expense` (commit dentro del bloqueo de liquidación);
  mensaje de tasa en cadena simple. Pruebas focales: 62 caja chica + maestros,
  19 valuación; gates verdes.
- Reexports del servicio de cobro unificados: eliminados los shims de
  reenvío puro de `create_payment`, `submit_payment` y
  `create_customer_collection` en `bancos/services.py` (nacieron sin
  llamadores en f1001a60 y se actualizaban a mano en cada feature, riesgo de
  deriva). `bancos/services.py` los reexporta vía `__getattr__` perezoso
  (PEP 562) desde `collection_service` como fuente única; la ruta de import
  documentada se conserva. Verificado: identidad de símbolos, 11 passed en
  `test_customer_collection_service.py`; black, ruff, flake8, mypy,
  pydocstyle y complexipy verdes.
- Deuda de parámetros (>13) cerrada en esta sesión:
  `bancos/services.py` 561916db reduce caja chica 22/19/18 a 9 mediante
  `PettyCashExpensePostingData`; `collection_service.py` b1aea66a pasa a
  `create_customer_collection(CollectionRequest)` (POS adaptado en su
  repositorio, commit fbfa05d); `mapper.py` y `document_flow/payment.py`
  7f25fb0f agrupan `_LineFx` y `exchange_difference_account_ids`.
  Suites: 64 caja chica + 11 cobranzas + 64 motor + 100 anticipos/neteo +
  16 flujo anticipo cloud, todos verdes; linters y complexipy sin hallazgos.
