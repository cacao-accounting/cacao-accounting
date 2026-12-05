# Verificación AP/AR en PostgreSQL — #2438

**Fecha:** 2026-12-05  
**Motor:** PostgreSQL 16 en contenedor Podman de auditoría.  
**Aislamiento:** esquema temporal dedicado, eliminado al terminar la prueba.

Se volvió a ejecutar `tests/test_ar_ap_application_concurrency.py` con
`CHECK_DATABASE=true` contra PostgreSQL. La batería creó datos sintéticos
mediante `create_all()` y cubrió asignaciones parciales y totales de AR/AP,
concurrencia, anticipos y reversiones interperíodo.

**Resultado: 13 passed en 55.64 s.** No se reprodujo un fallo específico de
PostgreSQL en esos escenarios. Esta ejecución no incluyó rutas HTTP completas
de los cinco flujos y no sustituye la comparación histórica conjunta de Aging
y subledger indicada como pendiente en la bitácora general.

Refs: #2438
