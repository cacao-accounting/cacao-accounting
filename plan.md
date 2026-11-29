# Plan accionable de estabilización

**Repositorio:** [cacao-accounting/cacao-accounting](https://github.com/cacao-accounting/cacao-accounting)

**Tracker maestro:** [#2248](https://github.com/cacao-accounting/cacao-accounting/issues/2248)

**Rama de trabajo:** `estabilizacion`, con seguimiento de la rama remota `origin/estabilizacion`.

**Corte de estado:** 2026-11-28. Consulta del API de GitHub sin PR. El plan referencia **261 issues abiertos únicos** y retira **295 referencias a issues cerrados**. Estado de los referenciados: {'OPEN': 261}. Flujo: 21 `fix-proposed`, 217 `needs-work`, 23 `sin flujo`.

**Estado de commits al corte:** `HEAD` local `9a169812`; `origin/estabilizacion` `7fc2b18b`. Los hashes históricos citados en los issues deben verificarse contra la rama antes de considerarse integrados.

## Alcance de ejecución

- El plan contiene únicamente issues abiertos con trabajo accionable o coordinación pendiente. Los issues cerrados no se incluyen como tareas.
- `needs-work` significa implementación pendiente; `fix-proposed` significa entrega disponible para QA1; `fix-confirmed` significa QA2 aprobado y falta aceptación final; `needs-review` requiere triage antes de implementar.
- Antes de intervenir y de entregar un lote, leer `feedback.md` y `review.md` si existen. Resolver las observaciones aplicables de QA1 y QA2 como parte del criterio de salida.
- Antes de atender un issue, leer su descripción y todos sus comentarios, incluidos los del paraguas cuando establezcan el contrato compartido. No volver a decidir reglas ya aprobadas ni implementar a partir del título aislado.
- El producto está en **pre-alpha**: cualquier soporte legacy es carga. No se conservan esquemas, datos, parámetros ni rutas de versiones anteriores; se retiran cuando se identifica su consumidor, sin migraciones de datos antiguos ni shims de compatibilidad. Los invariantes del core siguen siendo obligatorios.

## Core funcional esperado

El core implementa los procesos empresariales estándar O2C, S2P, R2R, I2F y CTM de punta a punta, con comportamiento robusto, predecible, comprensible y auditable. Se espera que ventas y compras conserven sus documentos y relaciones de origen, que cobros y pagos apliquen y restituyan saldos por documento correctamente, que inventario mantenga cantidades y valoración por artículo, bodega y UOM —incluidos lote y serie cuando correspondan—, y que caja, bancos y conciliaciones reflejen los mismos hechos económicos que GL. El ledger financiero es la fuente única de verdad; AR/AP e inventario son extensiones reconciliables con él. Toda operación debe conservar atomicidad, evidencia append-only, cancelación monotónica, balance por libro y conversión explícita a la moneda de cada libro activo, bloqueando el registro cuando falte una tasa. Las anulaciones neutralizan el registro en su misma fecha y período; las reversiones conservan el efecto histórico y registran su corrección en otro período. R2R debe reportar esas operaciones con cortes y saldos reproducibles. Se aplican los procesos estándar de la industria y las decisiones documentadas del proyecto: no se reinventa su semántica ni se toman decisiones de negocio por iniciativa del implementador. Desktop, con SQLite y sin Redis, debe completar estos recorridos; Cloud agrega aislamiento multiempresa, roles y las capacidades adicionales definidas. Se conserva el monolito modular y el alcance contable; manufactura, nómina y activos fijos quedan fuera del core de este proyecto.

## Convención de lotes

Cada lote por agrupador corresponde a un cambio pequeño solo si sus hijos comparten consumidor y contrato. Si aparecen cambios independientes, dividir el lote en varios commits y dejar la lista exacta de issues cubierta por cada commit. Las referencias a un paraguas organizan el trabajo: no sustituyen el criterio de aceptación individual de sus hijos.

Antes de iniciar cada lote, leer todos los comentarios de sus issues, comprobar que continúen abiertos y que el comportamiento descrito siga presente en el código. Para cada fix, escribir o ampliar las pruebas funcionales y negativas mínimas necesarias, ejecutar los linters previos al commit y validar los motores afectados según la cadencia siguiente. Mantener el cambio por consumidor; usar `Refs: #n` en commits y no cerrar issues como consecuencia automática de un commit.

## Ritmo de desarrollo y controles

La prioridad operativa es avanzar rápido con fixes pequeños y verificables. **No es necesario ejecutar toda la suite para cada commit.** Seleccionar la menor cantidad de pruebas que demuestre el comportamiento corregido, los fallos realistas y las invariantes afectadas: empezar por casos o archivos concretos y agregar consumidores relacionados solo si el cambio o un fallo lo justifican. Conservar pruebas sustanciales y la cobertura exigida por AGENTS.md; evitar pruebas redundantes y repeticiones de controles ya aprobados sobre código que no cambió. Ejecutar desde `.venv` o `venv`; usar `pytest -n auto` cuando la selección tenga suficiente trabajo para aprovechar el paralelismo.

- **Antes de cada commit de código:** ejecutar las pruebas dirigidas del cambio y los linters exigidos por AGENTS.md, incluidos black, ruff, flake8, mypy, pylint y pydocstyle; comprobar complexipy en los archivos productivos editados. Aplicar los controles de seguridad, JavaScript e i18n pertinentes al cambio. Si el commit solo modifica Markdown, verificar el documento y su diff; no ejecutar tests ni linters de Python por ese cambio documental.
- **Cada 50 commits locales acumulados desde la última ronda completa satisfactoria:** detener la acumulación y ejecutar todos los controles de integración definidos en `.github/workflows/ci.yml` y los workflows que invoca. El umbral cuenta commits, no issues: un issue puede requerir varios commits y un fix puede cubrir varios issues. Registrar en la bitácora del issue o tracker el SHA validado y los resultados; contar desde ese SHA con `git rev-list --count <SHA-validado>..HEAD`. Reiniciar el contador únicamente cuando la ronda completa termine satisfactoriamente. Los commits de corrección también cuentan.
- **Pylint en cada ronda completa:** revisar todos los mensajes de error (`E`) y fatales (`F`), priorizando `E0602`, `E0601`, `E0606`, `E1101`, `E1102`, `E1120`, `E1121`, `E1123`, `E1131`, `E1136`, `E1111`, `E0401`, `E0611`, `E0702` y `E4702`; comparar con la línea base también `W0101`, `W0406`, `W0612` y `W1404`, corregir los defectos reales y documentar los falsos positivos, incluidos los de inferencia de ORM y frameworks.
- **Ronda completa:** reproducir la matriz vigente de `.github/workflows/python.yml`, `.github/workflows/lint.yml` y `.github/workflows/databases.yml`: suite Cloud en Python 3.12, 3.13 y 3.14, suite Desktop en Python 3.13, traducciones compiladas, cobertura, linters y Bandit, pruebas JavaScript, pruebas de base de datos SQLite/MySQL/PostgreSQL —PostgreSQL con psycopg2 y pg8000— y aislamiento de caché. Usar los comandos, variables, dependencias y preparación de bases indicados en esos workflows; ejecutarlos en entornos de prueba aislados. Los workflows son la fuente de la matriz vigente y no se modifican para eludir fallos.
- **Antes de un push autorizado a `origin/estabilizacion`:** exigir una ronda completa satisfactoria sobre el HEAD exacto que se enviará, aunque todavía no se hayan acumulado 50 commits. Reutilizar la ronda anterior si validó ese mismo SHA; si cambió el código, completar la validación del nuevo HEAD. Resolver las regresiones antes del push y revisar después el CI del PR asociado a `estabilizacion`: la configuración vigente de `ci.yml` ejecuta CI en los PR y en pushes a `main`/`development`, por lo que el push a `estabilizacion` por sí solo no garantiza un run. El objetivo de la ronda local es llegar al CI de GitHub en verde; confirmar el resultado remoto antes de considerar validada la integración.

SQLite y PostgreSQL son Tier 1: sus errores son bloqueantes. MySQL es Tier 2 y **también se prueba** en la ronda completa, además de las pruebas dirigidas cuando el fix afecta su compatibilidad; sus fallos se registran y corrigen según su impacto, sin convertirlo en un requisito de lanzamiento Tier 1. Si falta un motor, versión de Python o herramienta para reproducir la matriz, registrar el control pendiente y habilitar el entorno necesario; no declarar la ronda completa en verde con comprobaciones omitidas.

## Orden de ejecución

Avanzar por las fases y dependencias siguientes, por flujo consumidor. #1658 se divide entre esos flujos; nunca se implementa como un cambio combinado. No se espera al cierre de una fase completa cuando el lote tenga sus propios prerrequisitos satisfechos.

Para elegir el siguiente lote, aplicar en orden: dependencia explícita del issue y sus comentarios; contrato productor de la tabla siguiente; riesgo confirmado de exposición entre compañías, pérdida de evidencia, atomicidad o desbalance; resto del flujo consumidor. Si varios issues describen el mismo defecto, usar la reproducción y el consumidor compartidos para un solo fix y validar por separado el criterio de cada issue. El número de issue no establece prioridad.

| Fase consumidora | Entrada exigida para el lote | Salida verificable antes de continuar un consumidor dependiente |
|---|---|---|
| 1 — Acceso | Actor, acción y alcance aprobados para la ruta afectada. | Matriz de acceso permitido/denegado por compañía, IDs ajenos y rutas alternativas; revocación efectiva cuando aplique. |
| 2 — Persistencia | Alcance de Fase 1 definido si la operación es multiempresa; identificar todos los escritores y el límite de transacción. | Commit/rollback completos, repetición y carrera realista sin evidencia duplicada, reactivada o perdida; semántica comprobada en SQLite y PostgreSQL. |
| 3 — Entrada | Guards de acceso de Fase 1 y unidad transaccional de Fase 2 disponibles para ese escritor. | La ruta y el servicio rechazan entradas inválidas sin mutación parcial; los formatos de importación conservan el mismo contrato. |
| 4 — Contabilidad | Acceso, persistencia y validación del escritor resueltos; identificar libro, moneda, período y estado documental. | GL balanceado por libro, tasa obligatoria, corte y anulación/reversión conforme a los contratos; fallo atómico si falta configuración. |
| 5 — Operación | Contratos de Fases 2–4 que use el recorrido satisfechos. | Recorrido origen → posteo → aplicación/movimiento → corrección; AR/AP e inventario reconciliables con GL por sus dimensiones pertinentes. |
| 6 — Reportes/UI | Fuente, corte y contrato de servidor estabilizados para ese consumidor. Seguridad y pantallas que bloquean el recorrido pueden adelantarse. | Reporte reconciliado, permisos y errores visibles correctos, filtros persistentes, precisión e i18n; solicitudes async obsoletas sin efecto. |

Cada entrega de implementación sigue este flujo: leer issue y todos sus comentarios → identificar consumidor y criterio propio → agregar regresión representativa → fix mínimo → pruebas dirigidas y linters previos al commit → commit acotado con `Refs: #n` y sign-off → QA1 → QA2. Aplicar la ronda completa cada 50 commits y antes del push según la cadencia definida arriba. QA1 y QA2 son revisiones estáticas independientes; si rechazan, corregir y reiniciar el ciclo. Registrar evidencia y decisiones en GitHub. El trabajo del lote termina en `fix-confirmed`; QA3 autorizado o el administrador decide `fixed` y cierre, o retorno a `needs-work`.

## Cola vigente por fase

### Fase 1 — Acceso, aislamiento y seguridad

| Issue | Título | Flujo |
|---|---|---|
| [#1777](https://github.com/cacao-accounting/cacao-accounting/issues/1777) | [MEDIUM][R2R] El formulario de confirmación expone contactos de terceros sin alcance de compañía | needs-work |
| [#2131](https://github.com/cacao-accounting/cacao-accounting/issues/2131) | [AUDIT][PRINTING] Seguridad de plantillas y consistencia de validación | needs-work |

### Fase 2 — Persistencia y garantías transversales

| Issue | Título | Flujo |
|---|---|---|
| [#923](https://github.com/cacao-accounting/cacao-accounting/issues/923) | [HIGH][S2P][O2C][Append-only] DocumentRelation y conciliaciones permiten reescritura sin auditoría | needs-work |
| [#1318](https://github.com/cacao-accounting/cacao-accounting/issues/1318) | Integra o backfill bancario o elimina | needs-work |
| [#1680](https://github.com/cacao-accounting/cacao-accounting/issues/1680) | [Database] Detecta ediciones concurrentes obsoletas | needs-work |
| [#1898](https://github.com/cacao-accounting/cacao-accounting/issues/1898) | [AUDIT][DB] Define el contrato de upgrades para bases existentes | needs-work |

### Fase 3 — Entradas, maestros y contratos de API

| Issue | Título | Flujo |
|---|---|---|
| [#1059](https://github.com/cacao-accounting/cacao-accounting/issues/1059) | Importación de órdenes: definir tratamiento de impuesto | fix-proposed |
| [#1062](https://github.com/cacao-accounting/cacao-accounting/issues/1062) | Importación: lotes fallidos quedan sin recuperación | fix-proposed |
| [#1199](https://github.com/cacao-accounting/cacao-accounting/issues/1199) | Eliminar adaptador de órdenes de compra sin uso productivo | fix-proposed |
| [#1300](https://github.com/cacao-accounting/cacao-accounting/issues/1300) | Rechaza cuentas AR/AP no contabilizables | needs-work |
| [#1302](https://github.com/cacao-accounting/cacao-accounting/issues/1302) | Valida proveedor activo al aprobar factura de compra | needs-work |
| [#1339](https://github.com/cacao-accounting/cacao-accounting/issues/1339) | Impide agregar valores a dimensiones inactivas | needs-work |
| [#1340](https://github.com/cacao-accounting/cacao-accounting/issues/1340) | Define unicidad y precedencia de valores dimensionales | needs-work |
| [#1342](https://github.com/cacao-accounting/cacao-accounting/issues/1342) | Valida cuenta bancaria al elegir plantilla de cheque | needs-work |
| [#1383](https://github.com/cacao-accounting/cacao-accounting/issues/1383) | fix: conserva grupo al importar terceros | needs-work |
| [#1389](https://github.com/cacao-accounting/cacao-accounting/issues/1389) | Evita insertar dos veces líneas importadas | fix-proposed |
| [#1390](https://github.com/cacao-accounting/cacao-accounting/issues/1390) | Calcula la fecha predeterminada en la zona local | needs-work |
| [#1393](https://github.com/cacao-accounting/cacao-accounting/issues/1393) | Permite corregir lotes con errores desde la interfaz | needs-work |
| [#1395](https://github.com/cacao-accounting/cacao-accounting/issues/1395) | Limita la cancelación de lotes al estado procesando | needs-work |
| [#1396](https://github.com/cacao-accounting/cacao-accounting/issues/1396) | Importación ODS omite filas repetidas | fix-proposed |
| [#1397](https://github.com/cacao-accounting/cacao-accounting/issues/1397) | Valida líneas importadas junto al comprobante existente | fix-proposed |
| [#1398](https://github.com/cacao-accounting/cacao-accounting/issues/1398) | Valida acumulados de pagos en importación de conciliaciones | needs-work |
| [#1403](https://github.com/cacao-accounting/cacao-accounting/issues/1403) | Rechaza ajustes de cambio negativos al conciliar pagos | fix-proposed |
| [#1435](https://github.com/cacao-accounting/cacao-accounting/issues/1435) | Importar artículos de landed cost pierde las líneas | fix-proposed |
| [#1439](https://github.com/cacao-accounting/cacao-accounting/issues/1439) | Importación de conciliaciones no acumula aplicaciones | needs-work |
| [#1472](https://github.com/cacao-accounting/cacao-accounting/issues/1472) | [Imports] XLSX rechaza fecha final del período abierto | needs-work |
| [#1475](https://github.com/cacao-accounting/cacao-accounting/issues/1475) | ODS: celdas combinadas desplazan datos de columna | needs-work |
| [#1477](https://github.com/cacao-accounting/cacao-accounting/issues/1477) | Importación transaccional acepta tercero de rol incorrecto | needs-work |
| [#1478](https://github.com/cacao-accounting/cacao-accounting/issues/1478) | Importación ignora encabezados distintos dentro del documento | needs-work |
| [#1479](https://github.com/cacao-accounting/cacao-accounting/issues/1479) | Importación de líneas pierde valores con encabezados duplicados | needs-work |
| [#1506](https://github.com/cacao-accounting/cacao-accounting/issues/1506) | Evita interpretar fechas ambiguas del extracto | fix-proposed |
| [#1512](https://github.com/cacao-accounting/cacao-accounting/issues/1512) | Preservar decimales al serializar pagos en Alpine | needs-work |
| [#1514](https://github.com/cacao-accounting/cacao-accounting/issues/1514) | Evitar desfases UTC en fechas contables predeterminadas | needs-work |
| [#1681](https://github.com/cacao-accounting/cacao-accounting/issues/1681) | [Database] Verifica el alcance único de códigos | needs-work |
| [#2132](https://github.com/cacao-accounting/cacao-accounting/issues/2132) | [AUDIT][CORE] Utilidades: num2words, permisos fail-open y propuestas concurrentes | needs-work |

### Fase 4 — Invariantes contables y ciclo documental

| Issue | Título | Flujo |
|---|---|---|
| [#444](https://github.com/cacao-accounting/cacao-accounting/issues/444) | INV-ALPHA-01 [HIGH] — Anular una salida serializada no restaura el estado del serial | needs-work |
| [#546](https://github.com/cacao-accounting/cacao-accounting/issues/546) | [AUDIT][R2R][Multimoneda] Las tasas de cambio históricas pueden editarse después de ser usadas | needs-work |
| [#1091](https://github.com/cacao-accounting/cacao-accounting/issues/1091) | Reconstruir vales y gastos pendientes al corte histórico | needs-work |
| [#1105](https://github.com/cacao-accounting/cacao-accounting/issues/1105) | Define contabilización de recepciones sin cuenta puente | needs-work |
| [#1118](https://github.com/cacao-accounting/cacao-accounting/issues/1118) | fix: excluye traslados sin contabilizar del reporte | needs-work |
| [#1124](https://github.com/cacao-accounting/cacao-accounting/issues/1124) | fix: conserva facturas en reportes históricos | needs-work |
| [#1132](https://github.com/cacao-accounting/cacao-accounting/issues/1132) | fix: define saldo acumulado en detalle del mayor | needs-work |
| [#1134](https://github.com/cacao-accounting/cacao-accounting/issues/1134) | fix: reconstruye GRNI con asignaciones vigentes al corte | needs-work |
| [#1149](https://github.com/cacao-accounting/cacao-accounting/issues/1149) | fix: aplica la frecuencia de diarios recurrentes | needs-work |
| [#1211](https://github.com/cacao-accounting/cacao-accounting/issues/1211) | Valida costo de inventario consumido al cancelar landed cost | needs-work |
| [#1232](https://github.com/cacao-accounting/cacao-accounting/issues/1232) | Libera gastos de reposiciones canceladas | needs-work |
| [#1237](https://github.com/cacao-accounting/cacao-accounting/issues/1237) | Aplica el rango de cuentas al presupuesto comparado | fix-proposed |
| [#1242](https://github.com/cacao-accounting/cacao-accounting/issues/1242) | Conserva reversiones de stock en su fecha efectiva | needs-work |
| [#1244](https://github.com/cacao-accounting/cacao-accounting/issues/1244) | Define valoración de inventario por libro en conciliación | needs-work |
| [#1249](https://github.com/cacao-accounting/cacao-accounting/issues/1249) | Evita mapeos EFE sin efecto en cuentas P&L | needs-work |
| [#1250](https://github.com/cacao-accounting/cacao-accounting/issues/1250) | Detecta cuentas de efectivo sin clasificar en el EFE | needs-work |
| [#1251](https://github.com/cacao-accounting/cacao-accounting/issues/1251) | Alinea moneda del saldo bancario reportado | needs-work |
| [#1252](https://github.com/cacao-accounting/cacao-accounting/issues/1252) | Separa conciliaciones bancarias de AR/AP en el reporte | needs-work |
| [#1259](https://github.com/cacao-accounting/cacao-accounting/issues/1259) | Valida fechas de entradas del pronostico | needs-work |
| [#1270](https://github.com/cacao-accounting/cacao-accounting/issues/1270) | Soporta reposición multimoneda de caja chica | needs-work |
| [#1274](https://github.com/cacao-accounting/cacao-accounting/issues/1274) | Resta las reglas fiscales configuradas como descuento | needs-work |
| [#1275](https://github.com/cacao-accounting/cacao-accounting/issues/1275) | Conecta affects_settlement al cálculo de pago y cobro | needs-work |
| [#1276](https://github.com/cacao-accounting/cacao-accounting/issues/1276) | Alinea los flags de inventario de reglas fiscales | needs-work |
| [#1281](https://github.com/cacao-accounting/cacao-accounting/issues/1281) | Respeta la moneda de la lista al validar precios de venta | needs-work |
| [#1293](https://github.com/cacao-accounting/cacao-accounting/issues/1293) | Evita reutilizar números al retroceder la fecha de posting | needs-work |
| [#1297](https://github.com/cacao-accounting/cacao-accounting/issues/1297) | Aplica la plantilla fiscal configurada para el tercero | needs-work |
| [#1311](https://github.com/cacao-accounting/cacao-accounting/issues/1311) | Respeta la fecha de corte al calcular saldo FX | needs-work |
| [#1315](https://github.com/cacao-accounting/cacao-accounting/issues/1315) | Lista cierres fiscales desde el modelo equivocado | needs-work |
| [#1337](https://github.com/cacao-accounting/cacao-accounting/issues/1337) | Conecta las dimensiones analíticas con el ledger GL | needs-work |
| [#1341](https://github.com/cacao-accounting/cacao-accounting/issues/1341) | Incluye saldo inicial en balanza de query tools | needs-work |
| [#1348](https://github.com/cacao-accounting/cacao-accounting/issues/1348) | El saldo acumulado bancario omite el saldo anterior al rango | needs-work |
| [#1359](https://github.com/cacao-accounting/cacao-accounting/issues/1359) | [Auditoría] Conecta las dimensiones analíticas adicionales con el GL | needs-work |
| [#1364](https://github.com/cacao-accounting/cacao-accounting/issues/1364) | [Auditoría] Restringe adjudicación a la ronda activa | needs-work |
| [#1365](https://github.com/cacao-accounting/cacao-accounting/issues/1365) | [Auditoría] Invalida comparativos al cancelar oferta seleccionada | needs-work |
| [#1367](https://github.com/cacao-accounting/cacao-accounting/issues/1367) | [Auditoría] Registra y valida excepción de abastecimiento | needs-work |
| [#1368](https://github.com/cacao-accounting/cacao-accounting/issues/1368) | Seguimiento: conectar dimensiones analíticas con el ledger GL | needs-work |
| [#1372](https://github.com/cacao-accounting/cacao-accounting/issues/1372) | Preserva el inicio fiscal cuando solo se recibe una fecha | needs-work |
| [#1375](https://github.com/cacao-accounting/cacao-accounting/issues/1375) | Valida prerrequisitos de notas al aprobar documentos | needs-work |
| [#1377](https://github.com/cacao-accounting/cacao-accounting/issues/1377) | fix: incluye créditos abiertos en saldo por pagar | needs-work |
| [#1378](https://github.com/cacao-accounting/cacao-accounting/issues/1378) | fix: muestra la moneda correcta al relacionar pagos | needs-work |
| [#1380](https://github.com/cacao-accounting/cacao-accounting/issues/1380) | fix: actualiza tasas al cambiar la cuenta bancaria | needs-work |
| [#1381](https://github.com/cacao-accounting/cacao-accounting/issues/1381) | fix: bloquea imports en pronósticos aprobados | needs-work |
| [#1382](https://github.com/cacao-accounting/cacao-accounting/issues/1382) | fix: rechaza tasas cero numéricas al importar | needs-work |
| [#1386](https://github.com/cacao-accounting/cacao-accounting/issues/1386) | fix: respeta selección de libros en asientos | needs-work |
| [#1423](https://github.com/cacao-accounting/cacao-accounting/issues/1423) | No cierres solicitudes con ofertas canceladas | needs-work |
| [#1430](https://github.com/cacao-accounting/cacao-accounting/issues/1430) | Rechaza adjudicaciones sin líneas válidas | needs-work |
| [#1434](https://github.com/cacao-accounting/cacao-accounting/issues/1434) | Excluye órdenes completadas del dashboard | needs-work |
| [#1437](https://github.com/cacao-accounting/cacao-accounting/issues/1437) | Notas de crédito muestran preview fiscal de factura | needs-work |
| [#1438](https://github.com/cacao-accounting/cacao-accounting/issues/1438) | Preview de factura de compra usa NIO en vez de su moneda | needs-work |
| [#1440](https://github.com/cacao-accounting/cacao-accounting/issues/1440) | Saldo de pagos previos se duplica al prorratear | needs-work |
| [#1441](https://github.com/cacao-accounting/cacao-accounting/issues/1441) | Asiento fiscal omite impuestos sin cuenta configurada | needs-work |
| [#1460](https://github.com/cacao-accounting/cacao-accounting/issues/1460) | Prorratea mal el valor de anticipos multimoneda | needs-work |
| [#1490](https://github.com/cacao-accounting/cacao-accounting/issues/1490) | Guarda cambios de libro y año fiscal del presupuesto | needs-work |
| [#1499](https://github.com/cacao-accounting/cacao-accounting/issues/1499) | Incluye reversas de GL en el pronóstico real de caja | needs-work |
| [#1501](https://github.com/cacao-accounting/cacao-accounting/issues/1501) | Valida fechas de proyecciones dentro del año fiscal | needs-work |
| [#1502](https://github.com/cacao-accounting/cacao-accounting/issues/1502) | Permite conciliar reversas contabilizadas de otro período | needs-work |
| [#1503](https://github.com/cacao-accounting/cacao-accounting/issues/1503) | Reporta auto conciliación antes de aprobación requerida | fix-proposed |
| [#1513](https://github.com/cacao-accounting/cacao-accounting/issues/1513) | Descartar vistas previas fiscales obsoletas en pagos | needs-work |
| [#1523](https://github.com/cacao-accounting/cacao-accounting/issues/1523) | fix: respeta el corte histórico de conciliación | needs-work |
| [#1539](https://github.com/cacao-accounting/cacao-accounting/issues/1539) | Revertir recepción bloquea recibir de nuevo el serial | needs-work |
| [#1565](https://github.com/cacao-accounting/cacao-accounting/issues/1565) | Un rango solapado permite aprobar con un nivel inferior | needs-work |
| [#1566](https://github.com/cacao-accounting/cacao-accounting/issues/1566) | El rechazo registra una regla ajena al monto | needs-work |
| [#1569](https://github.com/cacao-accounting/cacao-accounting/issues/1569) | El neteo de anticipos sobreestima el importe en otras monedas | needs-work |
| [#1577](https://github.com/cacao-accounting/cacao-accounting/issues/1577) | Evita reiniciar secuencias al volver a un periodo previo | needs-work |
| [#1589](https://github.com/cacao-accounting/cacao-accounting/issues/1589) | Calcula saldo inicial en detalle bancario | fix-proposed |
| [#1592](https://github.com/cacao-accounting/cacao-accounting/issues/1592) | Revisa estado de órdenes de servicio facturadas | needs-work |
| [#1596](https://github.com/cacao-accounting/cacao-accounting/issues/1596) | La conciliación de caja chica no reconstruye el estado al corte | needs-work |
| [#1604](https://github.com/cacao-accounting/cacao-accounting/issues/1604) | Corrige pagos con moneda distinta a la factura | needs-work |
| [#1634](https://github.com/cacao-accounting/cacao-accounting/issues/1634) | El motor fiscal aplica reglas de otros países | fix-proposed |
| [#1686](https://github.com/cacao-accounting/cacao-accounting/issues/1686) | [Audit][Fiscal] Consolida impuestos en un solo motor | needs-work |
| [#1812](https://github.com/cacao-accounting/cacao-accounting/issues/1812) | [HIGH][O2C] La nota de entrega auto-generada puede cancelarse con la factura activa | fix-proposed |
| [#1830](https://github.com/cacao-accounting/cacao-accounting/issues/1830) | [MEDIUM][CTM] El saldo histórico de vales abiertos usa el estado actual del vale | needs-work |
| [#1930](https://github.com/cacao-accounting/cacao-accounting/issues/1930) | [AUDIT][PRINT] Define uso de tamaño y orientación PDF | needs-work |
| [#1955](https://github.com/cacao-accounting/cacao-accounting/issues/1955) | [AUDIT][R2R] Decide el alcance de fechas en Kardex y bancos | needs-work |
| [#2058](https://github.com/cacao-accounting/cacao-accounting/issues/2058) | [AUDIT][FISCAL] `affects_inventory` no gobierna la salida fiscal | needs-work |

### Fase 5 — Subledgers y flujos operativos

| Issue | Título | Flujo |
|---|---|---|
| [#651](https://github.com/cacao-accounting/cacao-accounting/issues/651) | [MEDIO][INV] Reconstrucción de capas de valuación destructiva | needs-work |
| [#841](https://github.com/cacao-accounting/cacao-accounting/issues/841) | Las líneas de conciliación de inventario con UOM no base mezclan qty en unidades base con uom incorrecta | needs-work |
| [#947](https://github.com/cacao-accounting/cacao-accounting/issues/947) | Document Flow: cantidades pendientes mezclan UOM | needs-work |
| [#966](https://github.com/cacao-accounting/cacao-accounting/issues/966) | Document status: unificar cantidades base | needs-work |
| [#975](https://github.com/cacao-accounting/cacao-accounting/issues/975) | Document Flow: alinear resumen de pagos al saldo canónico | needs-work |
| [#999](https://github.com/cacao-accounting/cacao-accounting/issues/999) | Conciliación: rechazar referencias con subtipo documental falso | needs-work |
| [#1036](https://github.com/cacao-accounting/cacao-accounting/issues/1036) | Caja chica: expected_cash duplica los gastos posteados y reporta faltante fantasma en cajas físicamente cuadradas | needs-work |
| [#1037](https://github.com/cacao-accounting/cacao-accounting/issues/1037) | Reportes por item: get_purchases_by_item/get_sales_by_item suman cantidades en UOMs transaccionales distintas | needs-work |
| [#1038](https://github.com/cacao-accounting/cacao-accounting/issues/1038) | Reportes de transferencias: la fila reporta qty_in_base_uom etiquetada con la UOM de transacción | needs-work |
| [#1040](https://github.com/cacao-accounting/cacao-accounting/issues/1040) | Ventas: cancelar factura con nota de entrega asociada omite revertir relaciones y refrescar caches derivados | needs-work |
| [#1068](https://github.com/cacao-accounting/cacao-accounting/issues/1068) | Conciliación automática ignora saldo bancario pendiente | needs-work |
| [#1069](https://github.com/cacao-accounting/cacao-accounting/issues/1069) | Anticipos permiten aplicación entre AR y AP | needs-work |
| [#1073](https://github.com/cacao-accounting/cacao-accounting/issues/1073) | Reconstrucción deja bins sin ledger sin corregir | needs-work |
| [#1074](https://github.com/cacao-accounting/cacao-accounting/issues/1074) | Eliminar compatibilidad GR/IR sin consumidores | needs-work |
| [#1077](https://github.com/cacao-accounting/cacao-accounting/issues/1077) | Emparejar ofertas con su línea origen de RFQ | needs-work |
| [#1080](https://github.com/cacao-accounting/cacao-accounting/issues/1080) | Asociar la regla automática al candidato elegido | needs-work |
| [#1081](https://github.com/cacao-accounting/cacao-accounting/issues/1081) | Aplicar filtro de referencia en auto conciliación | needs-work |
| [#1089](https://github.com/cacao-accounting/cacao-accounting/issues/1089) | Proteger el historial al cambiar cuenta de caja chica | needs-work |
| [#1102](https://github.com/cacao-accounting/cacao-accounting/issues/1102) | No reduz saldo AR/AP por pagos en borrador | needs-work |
| [#1126](https://github.com/cacao-accounting/cacao-accounting/issues/1126) | fix: excluye borradores de pagos sin aplicar | needs-work |
| [#1128](https://github.com/cacao-accounting/cacao-accounting/issues/1128) | fix: alinea alerta de reorden con umbral mostrado | needs-work |
| [#1129](https://github.com/cacao-accounting/cacao-accounting/issues/1129) | fix: incluye existencias sin movimientos en rotación | needs-work |
| [#1133](https://github.com/cacao-accounting/cacao-accounting/issues/1133) | fix: valida existencia de la capa en devoluciones S2P | needs-work |
| [#1135](https://github.com/cacao-accounting/cacao-accounting/issues/1135) | fix: compara cantidades de órdenes en UOM base | needs-work |
| [#1136](https://github.com/cacao-accounting/cacao-accounting/issues/1136) | fix: normaliza UOM omitida en conciliación S2P | needs-work |
| [#1137](https://github.com/cacao-accounting/cacao-accounting/issues/1137) | fix: permite devolver líneas repetidas de recepción | needs-work |
| [#1138](https://github.com/cacao-accounting/cacao-accounting/issues/1138) | fix: limita crédito físico a cantidad devuelta | needs-work |
| [#1152](https://github.com/cacao-accounting/cacao-accounting/issues/1152) | fix: muestra aplicaciones recurrentes pendientes en cierre | needs-work |
| [#1179](https://github.com/cacao-accounting/cacao-accounting/issues/1179) | Test suite falla | needs-work |
| [#1180](https://github.com/cacao-accounting/cacao-accounting/issues/1180) | Congela conversiones UOM de documentos abiertos | needs-work |
| [#1188](https://github.com/cacao-accounting/cacao-accounting/issues/1188) | Valida fondos antes de registrar gastos de caja chica | needs-work |
| [#1194](https://github.com/cacao-accounting/cacao-accounting/issues/1194) | Autoconciliación bancaria registra conciliaciones pendientes como aplicadas | needs-work |
| [#1207](https://github.com/cacao-accounting/cacao-accounting/issues/1207) | Confirmación de saldos muestra notas de crédito ya aplicadas | needs-work |
| [#1214](https://github.com/cacao-accounting/cacao-accounting/issues/1214) | Impide consumir capas de inventario con fecha futura | needs-work |
| [#1215](https://github.com/cacao-accounting/cacao-accounting/issues/1215) | Permite conciliar inventario controlado por lote o serial | needs-work |
| [#1216](https://github.com/cacao-accounting/cacao-accounting/issues/1216) | Incluye costos capitalizados de factura en devolución física | needs-work |
| [#1217](https://github.com/cacao-accounting/cacao-accounting/issues/1217) | Excluye landed costs anulados del costo de devolución | needs-work |
| [#1218](https://github.com/cacao-accounting/cacao-accounting/issues/1218) | Prorratea landed cost entre recibos parciales en devoluciones | needs-work |
| [#1219](https://github.com/cacao-accounting/cacao-accounting/issues/1219) | Evita duplicar costo capitalizado del recibo en devolución | needs-work |
| [#1220](https://github.com/cacao-accounting/cacao-accounting/issues/1220) | Limita crédito físico al valor de la cantidad devuelta | needs-work |
| [#1227](https://github.com/cacao-accounting/cacao-accounting/issues/1227) | Valida dirección del pago contra sus facturas | needs-work |
| [#1239](https://github.com/cacao-accounting/cacao-accounting/issues/1239) | Integra el análisis semántico de stock negativo | needs-work |
| [#1246](https://github.com/cacao-accounting/cacao-accounting/issues/1246) | Define promedio temporal para rotación de inventario | needs-work |
| [#1264](https://github.com/cacao-accounting/cacao-accounting/issues/1264) | Protege cuenta GL de caja chica con historial | needs-work |
| [#1304](https://github.com/cacao-accounting/cacao-accounting/issues/1304) | Elimina el fallback a referencias de pago sin relación | fix-proposed |
| [#1307](https://github.com/cacao-accounting/cacao-accounting/issues/1307) | Evalúa cambio de UOM base tras movimientos anulados | needs-work |
| [#1316](https://github.com/cacao-accounting/cacao-accounting/issues/1316) | Revierte la conciliación al anular su asiento GL | fix-proposed |
| [#1333](https://github.com/cacao-accounting/cacao-accounting/issues/1333) | Revalida cantidades al duplicar órdenes de compra | needs-work |
| [#1334](https://github.com/cacao-accounting/cacao-accounting/issues/1334) | Bloquea cambio de UOM si hay cotizaciones históricas | needs-work |
| [#1335](https://github.com/cacao-accounting/cacao-accounting/issues/1335) | Reconstruye también bins sin movimientos de ledger | needs-work |
| [#1336](https://github.com/cacao-accounting/cacao-accounting/issues/1336) | Conserva la composición FIFO al reconstruir capas | needs-work |
| [#1349](https://github.com/cacao-accounting/cacao-accounting/issues/1349) | Define el umbral mostrado por alertas de reposición | needs-work |
| [#1351](https://github.com/cacao-accounting/cacao-accounting/issues/1351) | Conserva liquidaciones válidas en cortes previos a cancelar el pago | needs-work |
| [#1363](https://github.com/cacao-accounting/cacao-accounting/issues/1363) | [Auditoría] Normaliza eventos al reconstruir conciliación | needs-work |
| [#1379](https://github.com/cacao-accounting/cacao-accounting/issues/1379) | fix: limpia referencias al cambiar el tercero del pago | needs-work |
| [#1387](https://github.com/cacao-accounting/cacao-accounting/issues/1387) | Invalida los documentos fuente al cambiar el tercero | needs-work |
| [#1391](https://github.com/cacao-accounting/cacao-accounting/issues/1391) | Revalida capacidad fuente al aprobar documentos O2C | needs-work |
| [#1402](https://github.com/cacao-accounting/cacao-accounting/issues/1402) | Limpia conciliación al cambiar sus filtros | needs-work |
| [#1413](https://github.com/cacao-accounting/cacao-accounting/issues/1413) | Valida lotes con saldo posterior a la fecha del movimiento | fix-proposed |
| [#1414](https://github.com/cacao-accounting/cacao-accounting/issues/1414) | La reconstrucción deja bins sin movimientos intactos | needs-work |
| [#1415](https://github.com/cacao-accounting/cacao-accounting/issues/1415) | Rebuild de capas rompe referencias de costo capitalizable | needs-work |
| [#1420](https://github.com/cacao-accounting/cacao-accounting/issues/1420) | Limpiar un artículo conserva y reenvía la selección anterior | needs-work |
| [#1425](https://github.com/cacao-accounting/cacao-accounting/issues/1425) | Calcula tarifas solo con líneas pendientes | needs-work |
| [#1426](https://github.com/cacao-accounting/cacao-accounting/issues/1426) | Respeta la línea origen al asignar facturas | needs-work |
| [#1429](https://github.com/cacao-accounting/cacao-accounting/issues/1429) | Normaliza UOM al adjudicar ofertas | needs-work |
| [#1431](https://github.com/cacao-accounting/cacao-accounting/issues/1431) | Usa relaciones para alinear líneas de ofertas | needs-work |
| [#1458](https://github.com/cacao-accounting/cacao-accounting/issues/1458) | Pago destino: borrador reduce saldo cacheado de factura | needs-work |
| [#1459](https://github.com/cacao-accounting/cacao-accounting/issues/1459) | Cuenta en cero el remanente de reembolsos AR/AP | needs-work |
| [#1464](https://github.com/cacao-accounting/cacao-accounting/issues/1464) | La búsqueda documental omite resultados tras deduplicar GL | needs-work |
| [#1470](https://github.com/cacao-accounting/cacao-accounting/issues/1470) | [Cash] La conciliación automática ignora ambigüedad entre reglas | needs-work |
| [#1481](https://github.com/cacao-accounting/cacao-accounting/issues/1481) | Adjudicación mezcla cantidad y precio entre unidades | needs-work |
| [#1482](https://github.com/cacao-accounting/cacao-accounting/issues/1482) | Comparativo asigna cotización a línea RFQ equivocada | needs-work |
| [#1496](https://github.com/cacao-accounting/cacao-accounting/issues/1496) | Valida el tercero en relaciones documentales | needs-work |
| [#1497](https://github.com/cacao-accounting/cacao-accounting/issues/1497) | Rechaza tipos de pago no admitidos | fix-proposed |
| [#1504](https://github.com/cacao-accounting/cacao-accounting/issues/1504) | Asocia la regla incorrecta al resultado de auto conciliación | fix-proposed |
| [#1508](https://github.com/cacao-accounting/cacao-accounting/issues/1508) | Detiene auto conciliación ante candidatos ambiguos entre reglas | needs-work |
| [#1516](https://github.com/cacao-accounting/cacao-accounting/issues/1516) | El flujo documental falla con 500 al apuntar a journal_entry | needs-work |
| [#1521](https://github.com/cacao-accounting/cacao-accounting/issues/1521) | fix: soporta devoluciones con artículos repetidos | needs-work |
| [#1522](https://github.com/cacao-accounting/cacao-accounting/issues/1522) | fix: limita crédito acumulado a la devolución física | needs-work |
| [#1545](https://github.com/cacao-accounting/cacao-accounting/issues/1545) | Revisar tasa histórica en aplicaciones posteriores AR/AP | fix-proposed |
| [#1550](https://github.com/cacao-accounting/cacao-accounting/issues/1550) | Prorratea reclasificaciones por cuenta compartida | needs-work |
| [#1551](https://github.com/cacao-accounting/cacao-accounting/issues/1551) | Desactiva contactos y direcciones compartidos | needs-work |
| [#1552](https://github.com/cacao-accounting/cacao-accounting/issues/1552) | Valida el origen al cerrar saldos de flujo | fix-proposed |
| [#1559](https://github.com/cacao-accounting/cacao-accounting/issues/1559) | El dashboard cuenta órdenes de compra cerradas como abiertas | needs-work |
| [#1570](https://github.com/cacao-accounting/cacao-accounting/issues/1570) | La nota de débito de ventas queda como abierta sin cobrar | needs-work |
| [#1578](https://github.com/cacao-accounting/cacao-accounting/issues/1578) | Evita recursión ilimitada al actualizar jerarquías | needs-work |
| [#1585](https://github.com/cacao-accounting/cacao-accounting/issues/1585) | Incluye devoluciones en reportes de CxP | needs-work |
| [#1618](https://github.com/cacao-accounting/cacao-accounting/issues/1618) | Factura duplicada pierde descuentos por línea | needs-work |
| [#1802](https://github.com/cacao-accounting/cacao-accounting/issues/1802) | [AUDIT][O2C][Integridad] Retorno desde entrega ligada a orden no aprueba | needs-work |
| [#1847](https://github.com/cacao-accounting/cacao-accounting/issues/1847) | [MEDIUM][I2F/S2P/O2C] Protege snapshots UOM base | fix-proposed |
| [#1858](https://github.com/cacao-accounting/cacao-accounting/issues/1858) | [MEDIUM][I2F] La reversa no conserva capas FIFO | needs-work |

### Fase 6 — Reportes y experiencia de usuario

| Issue | Título | Flujo |
|---|---|---|
| [#1071](https://github.com/cacao-accounting/cacao-accounting/issues/1071) | Eliminar la ruta legacy del árbol documental | needs-work |
| [#1092](https://github.com/cacao-accounting/cacao-accounting/issues/1092) | Completar rutas enlazadas en lista de reposiciones | needs-work |
| [#1111](https://github.com/cacao-accounting/cacao-accounting/issues/1111) | fix: permite agregar correos en confirmación | needs-work |
| [#1112](https://github.com/cacao-accounting/cacao-accounting/issues/1112) | fix: muestra historial de confirmaciones por tercero | needs-work |
| [#1119](https://github.com/cacao-accounting/cacao-accounting/issues/1119) | refactor: elimina fallbacks gettext muertos y recursivos | needs-work |
| [#1131](https://github.com/cacao-accounting/cacao-accounting/issues/1131) | refactor: elimina fechas inertes en consultas de lotes | fix-proposed |
| [#1213](https://github.com/cacao-accounting/cacao-accounting/issues/1213) | Descarta snapshots tardíos en conciliación de inventario | needs-work |
| [#1285](https://github.com/cacao-accounting/cacao-accounting/issues/1285) | Elimina o conecta la ruta de carga de adjuntos sin uso | needs-work |
| [#1331](https://github.com/cacao-accounting/cacao-accounting/issues/1331) | Elimina o integra el flujo de adjuntos sin uso | needs-work |
| [#1453](https://github.com/cacao-accounting/cacao-accounting/issues/1453) | Diario: aceptar validación obsoleta al importar líneas | needs-work |
| [#1454](https://github.com/cacao-accounting/cacao-accounting/issues/1454) | Diario: respuesta XLSX reemplaza líneas pegadas después | needs-work |
| [#1455](https://github.com/cacao-accounting/cacao-accounting/issues/1455) | Conciliación: importación XLSX pisa líneas editadas | needs-work |
| [#1457](https://github.com/cacao-accounting/cacao-accounting/issues/1457) | Conciliación: mostrar candidatos de filtros anteriores | needs-work |
| [#1463](https://github.com/cacao-accounting/cacao-accounting/issues/1463) | Limpia selectores dependientes al editar una selección | needs-work |
| [#1480](https://github.com/cacao-accounting/cacao-accounting/issues/1480) | Validación tardía reemplaza filas nuevas del comprobante | needs-work |
| [#1485](https://github.com/cacao-accounting/cacao-accounting/issues/1485) | Corrige acciones rotas en listas de Caja Chica | needs-work |
| [#1487](https://github.com/cacao-accounting/cacao-accounting/issues/1487) | Registra el filtro de moneda de presupuestos | needs-work |
| [#1567](https://github.com/cacao-accounting/cacao-accounting/issues/1567) | La configuración de anticipos se aplica fuera de la aprobación | needs-work |
| [#1574](https://github.com/cacao-accounting/cacao-accounting/issues/1574) | Traduce las etiquetas del esquema de importación | needs-work |
| [#1647](https://github.com/cacao-accounting/cacao-accounting/issues/1647) | Listas de caja chica usan endpoints inexistentes | needs-work |
| [#1814](https://github.com/cacao-accounting/cacao-accounting/issues/1814) | [AUDIT][R2R] Localiza los estados del asistente de cierre mensual | needs-work |

### Issues standalone

| Issue | Título | Flujo |
|---|---|---|
| [#647](https://github.com/cacao-accounting/cacao-accounting/issues/647) | [MEDIO][R2R] Validación de balance permite discrepancias de /nix/store/rdd4pnr4x9rqc9wgbibhngv217w2xvxl-bash-interactive-5.2p26/bin/bash.01 | needs-work |
| [#1041](https://github.com/cacao-accounting/cacao-accounting/issues/1041) | O2C: el descuento de la línea del pedido de venta no se hereda al convertir a cotización/orden | needs-work |
| [#1042](https://github.com/cacao-accounting/cacao-accounting/issues/1042) | Comprobantes: una nota con texto 'Diferencia cambiaria' elude la validación de balance por moneda en el GL | needs-work |
| [#1067](https://github.com/cacao-accounting/cacao-accounting/issues/1067) | Importación bancaria: conservar actor en conciliación asíncrona | needs-work |
| [#1079](https://github.com/cacao-accounting/cacao-accounting/issues/1079) | Evitar cotizaciones huérfanas de rondas cerradas | needs-work |
| [#1151](https://github.com/cacao-accounting/cacao-accounting/issues/1151) | fix: controla la reaplicación de diarios revertidos | needs-work |
| [#1226](https://github.com/cacao-accounting/cacao-accounting/issues/1226) | Omite servicios al generar entrega desde factura | needs-work |
| [#1303](https://github.com/cacao-accounting/cacao-accounting/issues/1303) | Aísla por cuenta las piernas de transferencia al conciliar | needs-work |
| [#1370](https://github.com/cacao-accounting/cacao-accounting/issues/1370) | fix: inicializa DB_CONN en verifica_coneccion_db | needs-work |
| [#1748](https://github.com/cacao-accounting/cacao-accounting/issues/1748) | Paginar la bandeja de aprobaciones y evitar consultas por solicitud | fix-proposed |
| [#1837](https://github.com/cacao-accounting/cacao-accounting/issues/1837) | [AUDIT][R2R] La conciliación AR/AP-vs-GL omite filas GL sin party o sin libro en la matriz | needs-work |

### Issues de coordinación y contratos

| Issue | Título | Flujo |
|---|---|---|
| [#1649](https://github.com/cacao-accounting/cacao-accounting/issues/1649) | Consolidación causa-raíz: alcance de compañía/ACL por endpoint y payload | needs-work |
| [#1650](https://github.com/cacao-accounting/cacao-accounting/issues/1650) | Consolidación causa-raíz: coerción de Decimals en la frontera de entrada | sin flujo |
| [#1651](https://github.com/cacao-accounting/cacao-accounting/issues/1651) | Consolidación causa-raíz: canonización de UOM y cantidad base entre flujos | sin flujo |
| [#1653](https://github.com/cacao-accounting/cacao-accounting/issues/1653) | Consolidación causa-raíz: atomicidad/idempotencia en read-then-post | needs-work |
| [#1656](https://github.com/cacao-accounting/cacao-accounting/issues/1656) | Consolidación causa-raíz: invariantes del ciclo fiscal (año/período/cierre) | sin flujo |
| [#1657](https://github.com/cacao-accounting/cacao-accounting/issues/1657) | Consolidación causa-raíz: saldos derivados desincronizados en transiciones de documento | needs-work |
| [#1658](https://github.com/cacao-accounting/cacao-accounting/issues/1658) | Consolidación causa-raíz: features a medias (integrar o retirar en una pasada) | sin flujo |
| [#1707](https://github.com/cacao-accounting/cacao-accounting/issues/1707) | [ROOT CAUSE][FISCAL] Contrato canónico del motor fiscal: una sola base para preview, persistencia y posteo | sin flujo |
| [#1708](https://github.com/cacao-accounting/cacao-accounting/issues/1708) | [ROOT CAUSE][TRANSVERSAL] Unificar máquina de estados documental: aprobaciones, anulaciones y transiciones | sin flujo |
| [#1709](https://github.com/cacao-accounting/cacao-accounting/issues/1709) | [ROOT CAUSE][R2R] Contrato de cortes históricos: fecha efectiva as-of, reversas y saldo de apertura | needs-work |
| [#1711](https://github.com/cacao-accounting/cacao-accounting/issues/1711) | [ROOT CAUSE][FRONTEND] Contratos de interfaz: i18n, Alpine, endpoints y CSRF | sin flujo |
| [#1713](https://github.com/cacao-accounting/cacao-accounting/issues/1713) | [ROOT CAUSE][TRANSVERSAL] Identidad de línea: DocumentRelation y consumo pendiente como única fuente de matching | sin flujo |
| [#1714](https://github.com/cacao-accounting/cacao-accounting/issues/1714) | [ROOT CAUSE][AR/AP] Contrato canónico de open items: subtipo, línea, dirección y corte | sin flujo |
| [#1715](https://github.com/cacao-accounting/cacao-accounting/issues/1715) | [ROOT CAUSE][INVENTARIO] Contrato de valoración: rebuild no destructivo, costos capitalizados y capas en fecha | sin flujo |
| [#1719](https://github.com/cacao-accounting/cacao-accounting/issues/1719) | [ROOT CAUSE][DOCUMENT FLOW] Contrato del árbol documental: tipos de nodo, límites, búsqueda y cierre | sin flujo |
| [#2206](https://github.com/cacao-accounting/cacao-accounting/issues/2206) | Consolidación causa-raíz: Contrato de autoconciliación bancaria (reglas, filtros y ejecución) | sin flujo |
| [#2209](https://github.com/cacao-accounting/cacao-accounting/issues/2209) | Consolidación causa-raíz: Sanitización/validación de salidas y recursos (XSS, SSRF, redirect) | needs-work |
| [#2213](https://github.com/cacao-accounting/cacao-accounting/issues/2213) | Consolidación causa-raíz: Contratos de unicidad de negocio (scope, dimensiones, defaults) | sin flujo |
| [#2215](https://github.com/cacao-accounting/cacao-accounting/issues/2215) | Consolidación causa-raíz: Contrato de alertas de reposición (umbral, predicado y faltante) | sin flujo |
| [#2217](https://github.com/cacao-accounting/cacao-accounting/issues/2217) | Consolidación causa-raíz: Resolución canónica de fechas/hora en UTC | sin flujo |
| [#2218](https://github.com/cacao-accounting/cacao-accounting/issues/2218) | Consolidación causa-raíz: Semántica de duplicación/copia de documentos | sin flujo |
| [#2223](https://github.com/cacao-accounting/cacao-accounting/issues/2223) | Consolidación causa-raíz: Posteo sin guard de evidencia mínima (conjunto vacío o config faltante) | sin flujo |
| [#2224](https://github.com/cacao-accounting/cacao-accounting/issues/2224) | Consolidación causa-raíz: Método de observación de rotación de inventario | sin flujo |
| [#2225](https://github.com/cacao-accounting/cacao-accounting/issues/2225) | Consolidación causa-raíz: Vinculación física de crédito/devoluciones y facturas | sin flujo |
| [#2227](https://github.com/cacao-accounting/cacao-accounting/issues/2227) | Consolidación causa-raíz: Contrato de relaciones N:M documentadas (estado por vínculo, scalar_one) | sin flujo |
| [#2230](https://github.com/cacao-accounting/cacao-accounting/issues/2230) | Consolidación causa-raíz: Invariantes de consistencia con origen/configuración validadas solo aguas abajo | sin flujo |
| [#2234](https://github.com/cacao-accounting/cacao-accounting/issues/2234) | Consolidación causa-raíz: Contrato de migraciones de esquema sobre bases con datos | sin flujo |
| [#2248](https://github.com/cacao-accounting/cacao-accounting/issues/2248) | Plan de estabilización del backlog — tracker maestro (2026-11-07) | sin flujo |

## Validación y cierre progresivo

- Para cada fix: pruebas reales orientadas a comportamiento; rollback, repetición, concurrencia, aislamiento de compañías, multilibro/moneda y reversión cuando correspondan.
- Tier 1 se valida en SQLite y PostgreSQL; MySQL Tier 2 también se prueba según la cadencia de integración. Desktop debe operar sin Redis. R2R consume fuentes conciliadas, no agregados sin grano definido.
- Antes de cada commit de código, ejecutar las pruebas mínimas pertinentes y los linters; cada 50 commits acumulados y antes del push, completar la ronda de workflows definida en «Ritmo de desarrollo y controles». Registrar comandos, SHA validado, resultados y bloqueos en GitHub. QA1 y QA2 revisan independientemente; conservar `needs-work` si falta cobertura o una observación sigue abierta. Solo QA3 expresamente autorizado o el administrador puede establecer `fixed`; no cerrar ni hacer push sin autorización expresa.
- La puerta Alpha de #2248 requiere recorridos O2C/S2P/I2F/CTM y R2R, migración de bases limpia/existente según modo, y limitaciones diferidas aceptadas con justificación e impacto.
