# Seguimiento de certificación OPA — #2838

Inventario de trabajo: los casos pendientes no constituyen certificación. Las referencias indican cobertura potencial o parcial; deben contrastarse con los resultados y el oráculo completo del issue. Los casos de comprobantes independientes se excluyeron por la decisión registrada en el issue.

Las abreviaturas `candidatos`, `revaluación`, `listado` y `concurrencia` corresponden a los archivos `tests/test_open_item_settlement_candidates_2838.py`, `tests/test_open_item_settlement_revaluation_2838.py`, `tests/test_open_item_settlement_list_2838.py` y `tests/test_ar_ap_application_concurrency.py`. La prueba JavaScript es `cacao_accounting/static/test/open-item-settlement-2838.test.js`.

Evidencia local: batería de candidatos, revaluación, listado y posting con 97 pruebas aprobadas en SQLite (`pytest -n 4`); las variantes OPA-03 y OPA-04 agregadas después pasaron por separado. Las dos pruebas JavaScript pasaron con `node cacao_accounting/static/test/open-item-settlement-2838.test.js`. Estas ejecuciones no certifican los casos marcados pendientes.

| Caso | Estado | Evidencia o tarea pendiente |
|---|---|---|
| OPA-01 | Ejecutado en SQLite | `test_conciliacion_uno_a_muchos_conserva_pendientes`: compensación total; falta PostgreSQL. |
| OPA-02 | Ejecutado en SQLite | `test_conciliacion_uno_a_muchos_conserva_pendientes`: compensación total; falta PostgreSQL. |
| OPA-03 | Ejecutado en SQLite | `test_conciliacion_uno_a_muchos_conserva_pendientes`: notas monetarias, pendientes y comparación GL/subledger por libro; falta PostgreSQL. |
| OPA-04 | Ejecutado en SQLite | `test_conciliacion_uno_a_muchos_conserva_pendientes`: notas monetarias, pendientes y comparación GL/subledger por libro; falta PostgreSQL. |
| OPA-05 | Pendiente | Verificar escenario y oráculo completo en el issue |
| OPA-06 | Pendiente | Verificar escenario y oráculo completo en el issue |
| OPA-07 | Pendiente | Verificar escenario y oráculo completo en el issue |
| OPA-08 | Pendiente | Verificar escenario y oráculo completo en el issue |
| OPA-09 | Fuera de alcance | Decisión de alcance en el issue |
| OPA-10 | Fuera de alcance | Decisión de alcance en el issue |
| OPA-11 | Fuera de alcance | Decisión de alcance en el issue |
| OPA-12 | Pendiente | candidatos: documento no contabilizado; falta integración física |
| OPA-13 | Ejecutado en SQLite | `test_conciliacion_uno_a_muchos_conserva_pendientes`: pendientes, pares, ausencia de GL adicional y comparación GL/subledger por libro; falta PostgreSQL. |
| OPA-14 | Ejecutado en SQLite | `test_conciliacion_uno_a_muchos_conserva_pendientes`: pendientes, pares, ausencia de GL adicional y comparación GL/subledger por libro; falta PostgreSQL. |
| OPA-15 | Ejecutado en SQLite | `test_conciliacion_uno_a_muchos_conserva_pendientes`: pendientes, pares, ausencia de GL adicional y comparación GL/subledger por libro; falta PostgreSQL. |
| OPA-16 | Ejecutado en SQLite | `test_plan_n_n_distribuye_importes_sin_modificar_saldos`: contabilización N:N, pendientes, pares y ausencia de asiento automático. Falta PostgreSQL. |
| OPA-17 | Ejecutado en SQLite | `test_conciliaciones_sucesivas_conservan_historial`: tres operaciones y sus saldos; falta PostgreSQL. |
| OPA-18 | Ejecutado en SQLite | `test_conciliacion_uno_a_muchos_conserva_pendientes`: aplicación parcial; falta PostgreSQL. |
| OPA-19 | Pendiente | Verificar escenario y oráculo completo en el issue |
| OPA-20 | Pendiente | Verificar escenario y oráculo completo en el issue |
| OPA-21 | Pendiente | candidatos: importes inválidos |
| OPA-22 | Pendiente | candidatos: selección no balanceada |
| OPA-23 | Pendiente | Verificar escenario y oráculo completo en el issue |
| OPA-24 | Pendiente | candidatos: selección duplicada |
| OPA-25 | Pendiente | Verificar escenario y oráculo completo en el issue |
| OPA-26 | Pendiente | Verificar escenario y oráculo completo en el issue |
| OPA-27 | Pendiente | Verificar escenario y oráculo completo en el issue |
| OPA-28 | Pendiente | candidatos: conversión parcial |
| OPA-29 | Pendiente | Verificar escenario y oráculo completo en el issue |
| OPA-30 | Pendiente | Verificar escenario y oráculo completo en el issue |
| OPA-31 | Pendiente | candidatos: tasa ausente |
| OPA-32 | Pendiente | Verificar escenario y oráculo completo en el issue |
| OPA-33 | Pendiente | prueba JavaScript: invalidación y respuesta tardía; falta valoración t1/t2 |
| OPA-34 | Pendiente | Verificar escenario y oráculo completo en el issue |
| OPA-35 | Pendiente | Verificar escenario y oráculo completo en el issue |
| OPA-36 | Fuera de alcance | Decisión de alcance en el issue |
| OPA-37 | Pendiente | Verificar escenario y oráculo completo en el issue |
| OPA-38 | Pendiente | candidatos: contabilización y reversión multicuentas |
| OPA-39 | Pendiente | Verificar escenario y oráculo completo en el issue |
| OPA-40 | Pendiente | Verificar escenario y oráculo completo en el issue |
| OPA-41 | Pendiente | Verificar escenario y oráculo completo en el issue |
| OPA-42 | Pendiente | Verificar escenario y oráculo completo en el issue |
| OPA-43 | Pendiente | Verificar escenario y oráculo completo en el issue |
| OPA-44 | Pendiente | Verificar escenario y oráculo completo en el issue |
| OPA-45 | Pendiente | revaluación: descargas sucesivas y reversión |
| OPA-46 | Pendiente | Verificar escenario y oráculo completo en el issue |
| OPA-47 | Pendiente | Verificar escenario y oráculo completo en el issue |
| OPA-48 | Pendiente | Verificar escenario y oráculo completo en el issue |
| OPA-49 | Pendiente | revaluación: reversión anterior, distinto de fecha anterior al documento |
| OPA-50 | Pendiente | Verificar escenario y oráculo completo en el issue |
| OPA-51 | Pendiente | Verificar escenario y oráculo completo en el issue |
| OPA-52 | Pendiente | Verificar escenario y oráculo completo en el issue |
| OPA-53 | Pendiente | candidatos: plan retroactivo |
| OPA-54 | Pendiente | candidatos: contabiliza y revierte |
| OPA-55 | Pendiente | Verificar escenario y oráculo completo en el issue |
| OPA-56 | Pendiente | Verificar escenario y oráculo completo en el issue |
| OPA-57 | Pendiente | Verificar escenario y oráculo completo en el issue |
| OPA-58 | Pendiente | Verificar escenario y oráculo completo en el issue |
| OPA-59 | Pendiente | Verificar escenario y oráculo completo en el issue |
| OPA-60 | Pendiente | Verificar escenario y oráculo completo en el issue |
| OPA-61 | Pendiente | listado: consulta y filtro de dos compañías comprobados; falta probar carga y posting con partidas ajenas |
| OPA-62 | Pendiente | candidatos: endpoint valida módulo y tercero |
| OPA-63 | Pendiente | candidatos: desaplicación con aprobación independiente |
| OPA-64 | Pendiente | prueba JavaScript: saldo, balance y limpieza; falta recorrido completo |
| OPA-65 | Pendiente | prueba JavaScript: respuesta obsoleta y limpieza; falta navegación completa |
| OPA-66 | Pendiente | Verificar escenario y oráculo completo en el issue |
| OPA-67 | Pendiente | candidatos: contabiliza y repite clave |
| OPA-68 | Pendiente | candidatos: clave reutilizada con otra selección |
| OPA-69 | Pendiente | concurrencia: dos sesiones; falta PostgreSQL actual |
| OPA-70 | Pendiente | concurrencia: orden inverso; falta PostgreSQL actual |
| OPA-71 | Pendiente | Verificar escenario y oráculo completo en el issue |
| OPA-72 | Pendiente | Verificar escenario y oráculo completo en el issue |
| OPA-73 | Pendiente | candidatos: importes y selecciones inválidas |
| OPA-74 | Pendiente | candidatos: contabilización y reversión; falta trazabilidad completa |
| OPA-75 | Pendiente | SQLite en pruebas; falta PostgreSQL |
| OPA-76 | Pendiente | Verificar escenario y oráculo completo en el issue |

PostgreSQL: 127.0.0.1:5432 no respondió durante esta sesión. Se requieren sesiones PostgreSQL reales para OPA-69/70; los resultados SQLite no las certifican.

La prueba JavaScript ejercita el componente con respuestas retrasadas y selección; no sustituye la validación visual de los cuatro accesos en navegador.
