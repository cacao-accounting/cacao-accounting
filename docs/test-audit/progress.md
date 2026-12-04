# Progreso de auditoría de pruebas

## Línea base

- Commit local de referencia: `832344a0d98d692050ff7483e9df20d08c7fc961` (`development`).
- CI en GitHub: sin ejecución asociada a ese SHA. El tip remoto `6b5792c64b9a1f4e17d0add9e24ec94be749a193` tiene `CI: success`; difiere únicamente en `cacao_accounting/version/__init__.py`.
- Suite local: `.venv/bin/python -m pytest -n auto` — 5.677 passed, 63 skipped, 195 warnings, 20:35; 5.740 casos recogidos, 4 workers.
- Coverage inicial: no medido en esta corrida; el workflow usa `--full --cov=cacao_accounting`.
- Inventario: 962 archivos `test_*.py`, `tests/conftest.py` (fixtures comunes); 5.740 casos recogidos.
- Checkout inicial: untracked preexistente `cacao_accounting/migrations/script.py.mako`, preservado.

## Validaciones globales intermedias

- Tras auditar archivos de importación hasta `tests/test_import_template_locale_isolation.py` (HEAD `a0d9e622`): `.venv/bin/python -m pytest -n auto` recogió 5.615 casos con 4 workers y reportó 5.554 passed, 61 skipped, 208 warnings en 22:01. No se reportaron tests fallidos. Al cierre pytest emitió `PytestUnraisableExceptionWarning` desde un callback GC débil de SQLAlchemy con `KeyboardInterrupt`; el resumen final quedó en 100%, pero el estado de salida no se conservó en la transcripción. Registrar y revisar esta anomalía en la siguiente corrida global.
- Tras incorporar localmente el commit upstream `0080d714` como `28d2c6f7` (`fix: desbloquea caches operativos`, Refs: 2438), suite completa `.venv/bin/python -m pytest -n auto`: 5.573 passed, 61 skipped, 211 warnings, 20:58. No fallaron pruebas; la corrida usó cuatro workers. El cambio permite actualizar caches operativos de cantidad, estados de reservas autorizados y el vínculo factura-entrega respaldado por relación activa. El CI de GitHub para `28d2c6f7` no se ha verificado y no se hizo push.
- Tras el hallazgo fiscal #2018: `pytest -n auto` — 5.658 passed, 61 skipped, 5.719 casos, 20:22; CI GitHub final de esa corrección aún no se consultó.
- Tras el hallazgo de acceso de libros Cloud: `.venv/bin/python -m pytest -n auto` — 5.627 passed, 61 skipped, 213 warnings, 18:36; 4 workers. El conteo menor refleja eliminaciones/consolidaciones de pruebas en la auditoría ya realizada; no se midió coverage.
- Tras la auditoría del grupo de revaluación (HEAD `53381ce5`, fix de caché incorporado): `.venv/bin/python -m pytest -n auto` — 5.566 passed, 61 skipped, 207 warnings, 22:01; 5.627 casos, 4 workers, exit 0. Sin fallos. CI remoto para este HEAD y una corrida final con worker-count alternativo siguen pendientes.
- Repetición completa durante esta etapa (HEAD `b2c6fdc2`, tras incorporar localmente `0080d714` y las auditorías de importaciones/Incoterms): `.venv/bin/python -m pytest -n auto -q` — 5.554 passed, 61 skipped, 208 warnings en 24:05; 5.615 casos, código de salida 0. La advertencia de `PytestUnraisableExceptionWarning`/`KeyboardInterrupt` mencionada en la corrida previa no se reprodujo. CI de GitHub para este HEAD sigue sin verificarse; no se hizo push.
- Tras la auditoría del alcance del reporte de traslados (HEAD `4151f109`, con `0080d714` en su historia): `.venv/bin/python -m pytest -n auto -q` — 5.557 passed, 61 skipped, 208 warnings, 23:37; 5.618 casos, exit 0. La corrida incluyó el test de alcance en edición antes de un cambio solo de formato; el archivo y sus tres relacionados volvieron a pasar después del formato. CI remoto y una corrida global con cantidad alternativa de workers siguen pendientes.
- En HEAD `e55865a7` (`0080d714` es ancestro): `.venv/bin/python -m pytest -n auto -q` — 5.557 passed, 61 skipped, 208 warnings, 20:25; exit 0. Al terminar se emitió `PytestUnraisableExceptionWarning` desde el callback de garbage collection de SQLAlchemy con `KeyboardInterrupt`, aunque la corrida cerró con código 0. La suite no reportó fallos. CI remoto y una corrida global con cantidad alternativa de workers siguen pendientes.

## Archivos auditados

| Archivo | Módulo | Inicial | KEEP | REFACTOR | MERGE | REMOVE | REPLACE | ADD | Final | Estado | Evidencia/nota |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| `tests/test_3way_delivery_requirement.py` | O2C: orden, entrega y factura | 9 | 9 | 0 | 0 | 0 | 0 | 0 | 9 | audited | #1813; baseline y post: 9 passed; sin cambios requeridos. |
| `tests/test_account_movement_export_complete.py` | R2R: detalle y exportación de movimientos | 3 | 1 | 1 | 0 | 0 | 1 | 0 | 3 | audited | Baseline 3 passed; final 3 passed; relacionados 14 passed; black/ruff/flake8 OK; commit `0be41cae`. |
| `tests/imports/test_bank_statement_reference_grouping.py` | S2P/CTM: importación de extracto bancario | 1 | 0 | 0 | 1 | 0 | 0 | 0 | 0 | audited | Consolidada en importación CSV real de `test_bank_transaction_identity_uniqueness.py`; 7 passed, 1 skipped; commit `62c0ffeb`. |
| `tests/imports/test_import_structure.py` | Importaciones: estructura, validación y atomicidad | 18 | 15 | 1 | 2 | 0 | 0 | 0 | 16 | audited | 18 passed antes; 16 después; black/ruff/flake8 OK; mutación de rollback detectada; commit `cfbf0cc8`. |
| `tests/imports/test_reader_resource_limits.py` | Importaciones: límites CSV/XLS/XLSX/ODS | 46 | 37 | 8 | 1 | 0 | 0 | 0 | 45 | audited | 46 passed antes; 45 después; black/ruff/flake8 OK; mutación de límite detectada; commit `03fcc508`. |
| `tests/imports/test_readers_contract.py` | Importaciones: contrato común de lectores | 5 | 5 | 0 | 0 | 0 | 0 | 0 | 5 | audited | 5 passed en 7.80 s; sin cambios. |
| `tests/imports/test_xls_reader_datemode.py` | Importaciones: seriales de fecha XLS | 12 | 4 | 8 | 0 | 0 | 0 | 0 | 12 | audited | 12 passed antes/después; fechas esperadas independientes; mutación de epoch detectada; commit `26c453af`. |
| `tests/imports/test_xlsx_reader_date_serials.py` | Importaciones: seriales de fecha XLSX | 7 | 3 | 4 | 0 | 0 | 0 | 0 | 7 | audited | 7 passed antes/después; seriales independientes; mutación de epoch detectada; commit `3dab7593`. |
| `tests/test_account_group_demotion_guard.py` | R2R: jerarquía del catálogo contable | 4 | 1 | 1 | 0 | 0 | 1 | 0 | 3 | audited | Final 3 passed; relacionados 4 passed, 6 omitidos por requerir backend externo; black/ruff/flake8 OK. Eliminado helper privado redundante y sustituido conteo de locks por comportamiento observable; commit `b5859f5f`. |
| `tests/test_account_hierarchy_entrypoint_snapshot.py` | R2R: concurrencia de jerarquía contable | 4 | 4 | 0 | 0 | 0 | 0 | 0 | 4 | audited | Los 4 casos se omiten localmente con SQLite. La corrida inicial de GitHub Actions incluyó la suite `-m database` y pasó en MySQL (280 passed) y PostgreSQL (305 passed); archivo sin cambios. |
| `tests/test_account_hierarchy_snapshot_reads.py` (eliminado) | R2R: concurrencia de jerarquía contable | 2 | 0 | 0 | 0 | 2 | 0 | 0 | 0 | audited | Ambos casos llamaban helpers privados; sus invariantes quedan verificadas por rutas y adapter reales en `test_account_hierarchy_entrypoint_snapshot.py`. Casos supervivientes relacionados: 4 passed, 4 omitidos localmente. Commit `d4e128ca`. |
| `tests/test_account_type_choices_contract.py` | R2R: edición de tipo de cuenta | 1 | 0 | 1 | 0 | 0 | 0 | 0 | 1 | audited | 1 pasó antes/después; relacionado con guardas de edición: 3 passed; black/ruff/flake8 OK; retirada temporal de la opción detectada por el test; commit `283ee9f8`. |
| `tests/test_accounting_action_permission.py` | RBAC: permiso de alta de monedas | 3 | 3 | 0 | 0 | 0 | 0 | 0 | 3 | audited | 3 passed antes/después; black/ruff/flake8 OK; mutación que quitó `crear` detectada; sin cambios al archivo. |
| `tests/test_accounting_catalog_company_scope.py` | RBAC: aislamiento de catálogos por compañía | 16 | 14 | 1 | 0 | 1 | 0 | 0 | 15 | audited | Baseline 16 passed; final 26 passed junto con la suite compartida de 404; black/ruff/flake8 OK. Eliminada prueba de 404 duplicada y assertion equivalente; commit `001906fc`. |
| `tests/test_accounting_catalog_missing_404.py` | API/UI: 404 de catálogos inexistentes | 11 | 11 | 0 | 0 | 0 | 0 | 0 | 11 | audited | 11 passed en selección y validación conjunta; parametriza 8 GET de detalle/edición y 3 POST de borrado; black/ruff/flake8 OK; sin cambios. |
| `tests/test_accounting_company_guard.py` | RBAC: aislamiento de cierres, recurrentes y revaluación | 7 | 5 | 1 | 0 | 1 | 0 | 0 | 6 | audited | Baseline 7 passed; final 6 passed; black/ruff/flake8 OK; mutación que exigía `autorizar` detectada; commit `143f5386`. |
| `tests/test_accounting_engine_dedicated.py` | R2R: settlement, snapshots y posteo del motor | 13 | 9 | 4 | 0 | 0 | 0 | 0 | 13 | audited | Baseline 13 passed; final 13 passed; black/ruff/flake8 OK. Expectativas FX ahora declaran la tasa de origen; fingerprint independiente y GL valida cuenta/debe/haber por libro; commit `63d04edf`. |
| `tests/test_accounting_master_form_validation.py` | R2R: formularios de unidades y proyectos | 16 | 12 | 0 | 0 | 4 | 0 | 0 | 12 | audited | Baseline 16 passed; archivo + `test_unit_project_company_immutable.py`: 14 passed; black/ruff/flake8 OK. Removidos cuatro casos parametrizados que probaban directamente un helper privado; altas/ediciones reales ya verifican errores específicos y ausencia/preservación de persistencia. Sin cálculos monetarios. |
| `tests/test_accounting_period_closed_edit.py` | R2R: edición y reapertura de períodos | 3 | 3 | 0 | 0 | 0 | 0 | 0 | 3 | audited | Baseline 3 passed; con contratos de cierre y año fiscal relacionados: 12 passed; sin cambios requeridos. Verifica rechazo y conservación persistida, controles observables de UI y edición tras reapertura. |
| `tests/test_accounting_period_disabled_close.py` | R2R: habilitación y cierre mensual | 5 | 5 | 0 | 0 | 0 | 0 | 0 | 5 | audited | Baseline 5 passed; archivo + contratos de edición/año fiscal: 12 passed; conserva el filtro cloud con skip explícito en Desktop. Protege exclusión/rechazo/persistencia de corridas y reapertura sin alterar `enabled`. |
| `tests/test_accounting_period_fiscal_year_contract.py` | R2R: período y año fiscal de posteo | 4 | 4 | 0 | 0 | 0 | 0 | 0 | 4 | audited | Baseline 4 passed; sin cambios requeridos. Cubre referencia nula, año extranjero, año insuficiente y período válido; el posteo inválido permanece draft y sin GL. |
| `tests/test_accounting_period_overlap.py` | R2R: rangos de períodos contables | 7 | 5 | 2 | 0 | 0 | 0 | 0 | 7 | audited | Baseline 7 passed; final 7 passed; con año fiscal/edición relacionada 14 passed; black/ruff/flake8 OK. Formularios completos y mensaje específico en los rechazos por rango invertido; commit `55765456`. |
| `tests/test_accounting_unit_detail_404.py` | R2R: detalle de unidad de negocio | 2 | 1 | 1 | 0 | 0 | 0 | 0 | 2 | audited | Baseline 2 passed; final con el contrato común de catálogos 13 passed; black/ruff/flake8 OK. Conserva el 404 de identificador inválido y detalle positivo; elimina assertions de body redundantes; commit `448df7c4`. |
| `tests/test_accounting_write_actions_required.py` | RBAC: permisos de escritura en rutas contables | 46 | 23 | 23 | 0 | 0 | 0 | 0 | 46 | audited | Baseline 46 passed; final con permisos de acción 49 passed; black/ruff/flake8 OK. Mantiene 23 denegaciones y exige que las respuestas autorizadas no sean 5xx; commit `19ca785c`. |
| `tests/test_admin_badge_keyword_contract.py` | Admin: badge de permisos en configuración | 3 | 2 | 0 | 0 | 1 | 0 | 0 | 2 | audited | Baseline 3 passed; final 2 passed; black/ruff/flake8 OK. Retirada inspección de texto fuente; el render de Cloud y Desktop falla ante keyword incompatible; mutación detectada; commit `fe8f2b72`. |
| `tests/test_admin_checkbox_state.py` | Admin: estado de impuestos y plantillas fiscales | 4 | 4 | 0 | 0 | 0 | 0 | 0 | 4 | audited | Baseline 4 passed; final relacionado 18 passed; black/ruff/flake8 OK. Cleanup ahora corre en teardown garantizado; una mutación que activaba el impuesto omitido fue detectada; commit `6af9af1a`. |
| `tests/test_admin_company_access_recovery_2321.py` | RBAC Cloud: recuperación de acceso por compañía | 7 | 2 | 3 | 0 | 2 | 0 | 1 | 6 | audited | Baseline 6 passed, 1 skipped; final 5 passed, 1 skipped; relacionados 16 passed, 1 skipped; black/ruff/flake8 OK. Se verifica no-admin autenticado, mensajes HTTP es/en, cleanup y carreras reales; commit `2e6ed2b0` (`Refs: 2321`). |
| `tests/test_admin_csrf_forms.py` | Admin: protección CSRF en configuración | 6 | 0 | 3 | 0 | 3 | 0 | 0 | 3 | audited | Baseline 6 passed; final junto con CSRF de listas/precios 25 passed; black/ruff/flake8 OK. Consolidó GET de token con POST, comprobó cero efectos sin token y estado persistido con token; commit `ec2cfebe` (`Refs: 1950`). |

### Revisión individual: `tests/test_3way_delivery_requirement.py`

- Servicios/componentes: validador de vínculo comercial de factura; persistencia SQLite mediante fixture aislada; configuración de matching.
- Dependencias/fixtures: `entorno_contable_aislado`; modelos `SalesMatchingConfig`, `SalesOrder`, `DeliveryNote`, `SalesInvoice`, líneas y `DocumentRelation`.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_3way_delivery_requirement.py -q` — 9 passed en 12.95 s. Resultado posterior: mismo comando — 9 passed en 12.95 s; archivo sin cambios.
- Contrato contrastado con issue cerrado #1813: 3-way exige orden y entrega enlazadas y aprobadas, independientemente de `require_sales_order`; 2-way conserva el comportamiento de su flag. No se verifican importes; no aplica recálculo matemático.
- Clasificación por caso:
  - KEEP `test_2way_conserva_semantica_sin_delivery`: conserva el camino 2-way con orden y flag activo.
  - KEEP `test_2way_sin_flag_permite_factura_sin_vinculos`: protege la factura sin vínculo cuando el flag está desactivado.
  - KEEP `test_3way_exige_nota_de_entrega`: fallo con orden directa pero sin entrega; reproduce el defecto reportado.
  - KEEP `test_3way_exige_ambos_vinculos_con_flag_apagado`: el modo estricto prevalece sobre el flag.
  - KEEP `test_3way_rechaza_entrega_sin_orden`: una entrega sin orden no satisface el flujo.
  - KEEP `test_3way_rechaza_orden_derivada_no_aprobada`: estado de orden derivada no aprobada se rechaza.
  - KEEP `test_3way_acepta_entrega_ligada_a_orden`: camino válido con vínculo directo.
  - KEEP `test_3way_acepta_flujo_derivado_con_lineas`: camino válido mediante relaciones de líneas.
  - KEEP `test_3way_rechaza_orden_derivada_invalida_con_lineas`: una orden derivada no aprobada se rechaza en el flujo por líneas.
- Evaluación: los casos diferencian reglas y estados significativos; no son redundantes. Los imports privados exponen acoplamiento al punto de validación, pero el issue #1813 documenta explícitamente ese validador como punto de reproducción, y los casos prueban la regla que se pretende proteger. No se justifica reemplazo en esta etapa.
- Aislamiento/xdist: datos y configuración aislados por `entorno_contable_aislado`; identificadores únicos por caso y base de prueba independiente. La corrida completa paralela pasó.
- Mutation check: no ejecutado en este archivo; el caso sin entrega falla explícitamente ante `ValueError` y los casos positivos ejercitan la aceptación. Pendiente seleccionar mutaciones representativas en contratos críticos.
- Linters: sin cambios de código ni linter ejecutado específicamente para el archivo.
- Commit: ninguno (no se requirieron cambios).

### Revisión individual: `tests/test_account_movement_export_complete.py`

- Módulo: R2R, reporte de detalle de movimiento; componentes `get_account_movement_detail`, ruta HTTP `/reports/account-movement` y conversión de filas a PDF.
- Dependencias/fixtures: `app`, `entorno_contable`, `authenticated_client`; el caso PDF aísla solo el renderer externo y verifica las filas que recibe.
- Resultado previo: 3 passed en 9.81 s. Resultado final: `.venv/bin/python -m pytest -n auto tests/test_account_movement_export_complete.py -q` — 3 passed en 11.68 s. Archivo relacionado `tests/test_trial_balance_opening_balance.py`: 14 passed en 13.10 s.
- KEEP `test_export_all_devuelve_todas_las_filas`: datos de 102 movimientos comprueban página de 100 vs exportación completa; el total derivado es número de filas, no un cálculo financiero.
- REFACTOR `test_agrupacion_por_tercero_conserva_identidades_distintas`: sustituyó llamadas directas a un helper privado por GET autenticado del reporte y afirma los dos códigos de tercero homónimos en la salida observable.
- REPLACE `test_ruta_account_movement_usa_export_all_para_pdf`: se eliminó la inspección de código fuente y se reemplazó por GET PDF real con filtro único y `page_size=1`; un renderer externo controlado captura la matriz para demostrar las 102 filas y los extremos. Se verifican status y MIME PDF.
- Contratos/cálculos: exportación completa respeta filtro y no pagina el conjunto PDF; dos terceros con nombre repetido conservan identidad en agrupación. No hay cálculos monetarios en los casos.
- Aislamiento: datos de entrada identificados con UUID; PDF filtra un marcador único, no depende de resultados de otras pruebas. La corrida xdist del archivo pasa.
- Mutation check: no ejecutado; la exportación truncada a `page_size=1` haría fallar `len(rows) == 102`; omitir una identidad hace fallar la salida agrupada.
- Linters: black, ruff y flake8 sobre el archivo pasan; `git diff --check` pasa.
- Commit: `0be41cae` (`test: audit account movement report exports`).

### Revisión individual: `tests/imports/test_bank_statement_reference_grouping.py` (eliminado)

- Módulo: importación de extractos bancarios; servicio de importación y `BankStatementAdapter`.
- Dependencias: ninguna fixture; crea dos filas en memoria con misma cuenta/fecha/referencia y depósitos `10` y `5`.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/imports/test_bank_statement_reference_grouping.py -q` — 1 passed en 8.52 s.
- Contrato: la referencia bancaria es informativa; movimientos distintos con referencia común se conservan como transacciones separadas y mantienen su referencia. Cálculo independiente: los importes `10.00` y `5.00` producen dos movimientos por separado (total 15.00), no una fila agrupada.
- MERGE: el caso se consolida con `test_csv_import_keeps_distinct_movements_with_the_same_reference` en `tests/test_bank_transaction_identity_uniqueness.py`. La prueba integrada usa CSV, ejecuta `ImportService.validate/execute` y verifica estado del lote, contadores, dos filas persistidas, referencias e importes `Decimal("10.00")`/`Decimal("5.00")`. El caso enfocado pasó (1 passed); el archivo relacionado completo pasó (7 passed, 1 skipped en 10.39 s).
- Justificación: la prueba eliminada invocaba `_group_by_reference` directamente y duplicaba el mismo contrato sin verificar procesamiento, persistencia ni resultado de importación. El caso integrado detecta además fallos en esas garantías.
- Aislamiento: el caso relacionado usa app SQLite aislada y CSV en `tmp_path`; ejecución paralela compatible.
- Mutación: no ejecutada; el caso integrado falla si se agrupan filas con importes distintos, se pierde la referencia o se altera cualquier importe.
- Linters: solo se eliminó el archivo; no quedan imports/helpers nuevos.
- Commit: `62c0ffeb` (`test: consolidate bank statement grouping coverage`).

### Revisión individual: `tests/imports/test_import_structure.py`

- Módulo: importaciones de clientes, proveedores, plan contable y comprobantes; readers CSV/ODS; reclamación concurrente de lotes.
- Dependencias/fixtures: archivos temporales ODS/CSV en `tmp_path`; DB de pruebas del worker; una prueba crea SQLite dedicado y dos threads sincronizados por `Barrier`.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/imports/test_import_structure.py -q` — 18 passed en 9.85 s. Resultado final: mismo comando — 16 passed en 9.13 s; no cambia `conftest.py` ni productivo.
- Clasificación individual: MERGE `test_ods_reader_preserves_data_under_blank_header` hacia la validación integral ODS; REFACTOR `test_ods_validation_rejects_data_under_blank_header_and_can_recover` para incluir también una celda fuera del esquema y conservar los errores históricos; KEEP `test_ods_without_header_row_fails_required_column_validation`; KEEP `test_normalization_pads_short_rows_and_keeps_named_cells`; KEEP `test_validation_rejects_populated_cells_after_header_without_importing`; KEEP `test_validation_reader_failure_releases_batch_for_retry`; KEEP `test_execution_rechecks_file_structure_before_persisting`; KEEP `test_execution_reader_failure_releases_active_marker`; KEEP `test_unexpected_adapter_failure_rolls_back_pending_rows`; KEEP `test_execution_revalidates_business_rules_for_changed_content`; KEEP `test_master_import_rejects_grouping_reference_column` (tres escenarios parametrizados); KEEP `test_english_journal_template_keeps_document_and_reference_headers_distinct`; KEEP `test_journal_legacy_header_aliases_remain_available`; KEEP `test_journal_batch_with_invalid_date_fails_validation_before_import`; MERGE `test_structural_error_detection_reports_unnamed_and_overflow_cells` hacia la validación ODS; KEEP `test_batch_claim_is_atomic_for_concurrent_callers`.
- Contratos: headers ODS vacíos/sin fila, filas cortas y desbordadas; validación/preview y recuperación de errores; contenido alterado entre validate/execute; cero persistencia parcial ante fallo de adapter; aliases estables del diario; master imports rechazan `document_ref`; lote solo puede ser reclamado por un worker.
- Cálculos: el diario inválido contiene débitos y créditos de `10`, iguales entre sí; no se contabiliza porque ambas fechas son inválidas. No hay cálculo financiero objeto de estos casos.
- Mutación selectiva: se omitió temporalmente el `rollback` de `_handle_execution_error`; `test_unexpected_adapter_failure_rolls_back_pending_rows` falló porque encontró la fila pendiente en DB. Código restaurado inmediatamente; `git diff --quiet` confirma que el archivo productivo no tiene cambios.
- Paralelismo: carrera usa dos threads, barrera, base SQLite exclusiva en `tmp_path`; el archivo completo pasó con xdist.
- Linters: black, ruff y flake8 sobre el archivo pasan; `git diff --check` pasa.
- Commit: `cfbf0cc8` (`test: consolidate import structure validation cases`).

### Revisión individual: `tests/imports/test_reader_resource_limits.py`

- Módulo: límites de recursos y lectura segura CSV, XLS, XLSX y ODS; además clasificación RESOURCE_LIMIT en preview/validate/execute.
- Dependencias/fixtures: `tmp_path`, archivos tabulares creados localmente, `monkeypatch`; no hay estado global sin restauración. XLS concurrency no se ejecuta aquí; no usa configuración compartida.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/imports/test_reader_resource_limits.py -q` — 46 passed en 8.83 s. Final: 45 passed en 8.11 s, xdist.
- Clasificación: KEEP `test_read_budget_rejects_rows_columns_and_cells`; REFACTOR `test_csv_reader_rejects_oversized_file_before_reading` para probar que no abre el archivo; KEEP `test_csv_reader_stops_when_data_rows_exceed_limit`; KEEP `test_csv_reader_classifies_parser_field_limit_as_resource_limit`; KEEP `test_csv_reader_reads_valid_and_empty_files`; REFACTOR `test_csv_shape_preflight_counts_delimiters_outside_quoted_fields` a lectura pública de CSV con contenido y límite; KEEP `test_xlsx_reader_checks_dimensions_before_streaming_rows`; REFACTOR `test_xlsx_reader_checks_uncompressed_archive_size_before_openpyxl` para prohibir la carga prematura; KEEP `test_archive_preflight_measures_actual_deflate_output`; KEEP `test_archive_preflight_counts_stored_members_toward_shared_budget`; KEEP `test_archive_preflight_rejects_missing_end_directory_record`; KEEP `test_archive_preflight_rejects_invalid_central_directory_header`; KEEP `test_archive_preflight_rejects_unsupported_compression`; REFACTOR `test_xlsx_reader_streams_valid_rows_and_closes_workbook` para observar cierre real; KEEP `test_xlsx_reader_ignores_understated_worksheet_dimension`; REFACTOR `test_xlsx_reader_returns_empty_workbook_and_closes_it` para observar el cierre en retorno vacío; KEEP `test_xls_reader_checks_sheet_dimensions_before_copying_rows`; KEEP `test_xls_biff_preflight_rejects_large_coordinates_before_sheet_load`; REFACTOR `test_xls_biff_preflight_fails_closed_without_sheet_metadata` a la entrada pública del lector y confirma liberación; KEEP `test_xls_legacy_biff_preflight_runs_before_xlrd_opens_sheet`; KEEP `test_xls_biff4w_preflight_checks_eager_sheet_substreams`; KEEP `test_xls_biff4w_preflight_limits_rows_across_eager_sheets`; KEEP `test_xls_biff4w_preflight_limits_header_only_sheets`; MERGE `test_xls_legacy_preflight_skips_modern_biff` en `test_xls_reader_reads_rows_incrementally_and_releases_workbook` usando una cabecera BIFF8 real; KEEP `test_xls_workbook_stream_uses_ole_workbook_entry`; KEEP `test_xls_workbook_stream_reports_missing_ole_entry`; KEEP `test_xls_preflight_rejects_truncated_biff_stream`; KEEP `test_xls_biff_preflight_limits_formatted_blank_cells` (dos registros); KEEP `test_xls_biff_preflight_accounts_for_ranges_and_skips_embedded_streams`; KEEP `test_xls_reader_reads_rows_incrementally_and_releases_workbook`; KEEP `test_ods_rejects_repeated_cells_before_expanding_them`; KEEP `test_ods_rejects_nonpositive_cell_repetitions` (dos límites inválidos); KEEP `test_ods_rejects_nonpositive_row_repetitions` (dos límites inválidos); KEEP `test_ods_does_not_import_whitespace_between_cells`; KEEP `test_ods_rejects_space_expansion_before_allocating_text`; KEEP `test_preview_reports_resource_limit_without_failing_detail_view`; KEEP `test_validation_records_resource_limit_separately_from_system_error`; KEEP `test_execution_records_resource_limit_separately_from_fatal_error`; KEEP `test_ods_rejects_repeated_rows_before_expanding_them`; REFACTOR `test_ods_repeated_rows_have_independent_storage` para afirmar solo filas repetidas observables, no identidad/mutabilidad de listas; KEEP `test_ods_reads_typed_values_and_empty_sheet`; KEEP `test_ods_rejects_a_repeated_header_row`; REFACTOR `test_archive_reader_rejects_too_many_zip_entries` sustituyó un mock aplicado al módulo equivocado por una guarda que verifica que openpyxl no se invoca antes de rechazar.
- Contratos y cálculos: límites inclusivos/exclusivos se recalcularon con filas 1/2, columnas 2/3, celdas 3/4, payload descomprimido 200 con declarado 1 y límites 300/100, miembros almacenados 8+8 frente a 10, repeticiones 100.000 frente a 8 columnas o 2 filas, texto repetido 5 frente a 4 caracteres. Los importes/valores ODS son cadenas canónicas (`12.5`, `25.00`, `0.25`), no cálculos monetarios.
- Justificación: los casos protegen archivos malformados, expansión ZIP/ODS, dimensionalidad, límites por hoja/lote, cierre de recursos y clasificación de errores recuperables. La única consolidación retiró un test que solo llamaba un preflight moderno sin comprobar resultado funcional; la lectura válida XLS con ruta pública incorpora esa firma moderna y verifica filas/release.
- Mutation check: se quitó temporalmente el límite `MAX_IMPORT_ROWS`; `test_csv_reader_stops_when_data_rows_exceed_limit` falló porque no lanzó `ImportReadLimitError`. Código restaurado y `git diff --quiet` confirma sin cambios productivos.
- Aislamiento/xdist: archivos temporales por test, límites restaurados por `monkeypatch`, lectura repetida con workers. Linters: black, ruff, flake8, diff-check OK.
- Commit: `03fcc508` (`test: verify import reader resource boundaries`).

### Revisión individual: `tests/imports/test_readers_contract.py`

- Módulo: contrato común de lectura CSV, XLS BIFF2, XLSX y ODS; normalización de `TabularBook`.
- Dependencias/fixtures: archivos reales escritos bajo `tmp_path`; parametrización por formato, sin estado compartido ni mocks.
- Resultado previo y final: `.venv/bin/python -m pytest -n auto tests/imports/test_readers_contract.py -q` — 5 passed en 7.80 s; no hubo cambios, por lo que la línea base también valida el estado final.
- KEEP `test_readers_return_the_same_canonical_tabular_book`: cuatro casos (CSV, XLS, XLSX y ODS) verifican nombres canónicos, BOM, valores tipados y normalización común. Valores esperados proceden de los mismos datos de origen escritos independientemente por cada formato: cantidad `2`, importe textual `12.5`, booleano `true`, fecha `2026-05-15`.
- KEEP `test_tabular_book_preserves_text_and_normalizes_empty_and_nonfinite_values`: conserva espacios de texto, normaliza `None` a vacío y `inf` a su token canónico.
- Cálculos: ninguno; `12.5` es un valor de importación, no resultado de una operación financiera.
- Evaluación: contrato cross-format observable con archivos reales; detecta pérdida/cambio de datos en uno de los readers. No es prueba de existencia/importación de clases.
- Aislamiento/xdist: un archivo temporal por caso; todos los formatos pasan con `pytest -n auto`.
- Linters/commit: sin cambios en pruebas, sin linter específico ni commit de código; el registro de progreso se mantiene en Git.

### Revisión individual: `tests/imports/test_xls_reader_datemode.py`

- Módulo: lector XLS y conversión de fechas según `datemode` (sistemas 1900 y 1904).
- Dependencias/fixtures: libros y hojas falsos con interfaz mínima de `xlrd`; `monkeypatch` a la apertura para probar la salida de `XLSReader.read`; sin archivos compartidos.
- Resultado previo: 12 passed en 8.51 s. Resultado final: `.venv/bin/python -m pytest -n auto tests/imports/test_xls_reader_datemode.py -q` — 12 passed en 7.77 s.
- REFACTOR (8 casos): `test_celda_de_fecha_usa_el_epoch_del_libro` (2 modos), `test_lector_aplica_datemode_al_leer_filas` (2 modos) y `test_lector_normaliza_serial_numerico_en_columna_fecha` (2 modos × 2 encabezados). Se sustituyó `xlrd.xldate_from_date_tuple` como generador de inputs por aritmética estándar independiente.
- KEEP (4 casos): `test_celda_numerica_conserva_su_valor`; `test_serial_xls_invalido_se_conserva_para_rechazo` (0, -1, 999999999). Valores negativos/no convertibles siguen sin reinterpretarse como fechas válidas.
- Recalculo independiente: para 2026-05-15, desde 1899-12-30 = 46.157 días (datemode 1900); desde 1904-01-01 = 44.695 días (datemode 1904); diferencia = 1.462 días. `FECHA_ESPERADA` sigue fijada a `datetime(2026, 5, 15)`, independiente del código bajo prueba.
- Mutation check: sustitución temporal de `workbook.datemode` por `0`; el caso de 1904 falló con 2022-05-14 frente al esperado 2026-05-15 (1.462 días de diferencia); el caso 1900 pasó. Código restaurado y diff productivo vacío.
- Paralelismo/calidad: xdist con los 12 casos pasa; black, ruff, flake8 y diff-check pasan.
- Commit: `26c453af` (`test: derive XLS date serials independently`).

### Revisión individual: `tests/imports/test_xlsx_reader_date_serials.py`

- Módulo: lector XLSX; conversión de seriales numéricos cuando el encabezado representa una fecha.
- Dependencias/fixtures: `tmp_path`; archivos XLSX reales creados con `openpyxl`; los seriales de entrada son literales calculados independientemente.
- Resultado previo: 7 passed en 9.65 s. Resultado final: `.venv/bin/python -m pytest -n auto tests/imports/test_xlsx_reader_date_serials.py -q` — 7 passed en 8.21 s.
- REFACTOR (4 casos): `test_xlsx_numeric_date_serial_uses_workbook_epoch` combina dos epochs y dos nombres de columna. Elimina `to_excel()` del cálculo de entrada/expected y usa seriales calculados con diferencia de fechas estándar.
- KEEP (3 casos): `test_xlsx_invalid_date_serial_remains_invalid` mantiene seriales 0, -1 y 999999999 no parseables como fechas válidas.
- Recalculo independiente: 2026-05-15 menos 1899-12-30 = 46.157 días en sistema 1900; menos 1904-01-01 = 44.695 días en sistema 1904; diferencia = 1.462 días. El valor esperado sigue siendo la fecha fija `date(2026, 5, 15)`. La columna no-fecha conserva el serial como texto.
- Mutation check: al forzar temporalmente el epoch Windows/1900 para todos los libros, los dos escenarios 1904 fallaron con `2022-05-14` en vez de `2026-05-15`; los escenarios 1900 pasaron. Fuente productiva restaurada y sin diff.
- Aislamiento/xdist y calidad: cada archivo usa `tmp_path`; 7 casos pasan paralelamente; black, ruff, flake8 y diff-check pasan.
- Commit: `3dab7593` (`test: derive XLSX date serials independently`).

### Revisión individual: `tests/test_account_group_demotion_guard.py`

- Módulo: R2R/catálogo contable; baja lógica del indicador de grupo cuando existen cuentas hijas.
- Dependencias/fixtures: `app`, cliente autenticado y fixture SQLite `catalogo_qa`, con grupo con hija, grupo hoja y códigos únicos por prueba. La nueva alta usa un código exclusivo del fixture y su cleanup elimina primero la hija.
- Resultado previo: `.venv/bin/pytest -n auto tests/test_account_group_demotion_guard.py` — 4 passed en 8.50 s. Resultado posterior: el archivo, junto con `test_account_hierarchy_entrypoint_snapshot.py`, `test_import_account_hierarchy_concurrency.py` y `test_account_hierarchy_snapshot_reads.py`, pasó con 4 passed y 6 skipped en 10.39 s; los 6 casos relacionados se omiten porque el entorno usa SQLite y estos escenarios requieren PostgreSQL/MySQL.
- Clasificación: REMOVE `test_descendientes_sustentan_la_guardia`, que invocaba `_account_descendant_codes` privado; el contrato de descendientes ya se observa en las operaciones de edición reales. REFACTOR `test_no_se_desmarca_grupo_con_cuentas_hijas` captura el error de dominio mediante el puerto `flash_error` y exige el mensaje exacto; también confirma que grupo y nombre persisten sin cambios. KEEP `test_grupo_sin_hijas_puede_desmarcarse`, que exige redirect y persiste `group=False` y nombre nuevo. REPLACE `test_alta_y_edicion_toman_el_lock_de_jerarquia`, que contaba llamadas privadas sin probar concurrencia, por un flujo público de alta de hija seguido de democión rechazada, error de dominio exacto, grupo aún activo y relación padre-hija persistida.
- Contratos/cálculos: no hay cálculos monetarios. Se protegen la imposibilidad de convertir en cuenta de detalle a un grupo que tiene hijas y el camino válido de democión de un grupo hoja. La respuesta HTTP 200 por sí sola no se trata como éxito; se verifican el error y el estado persistido.
- Hallazgo de assertion: el error se registra mediante `flash_error` y no se incluye en el HTML renderizado. La expectativa anterior solo buscaba palabras genéricas en la página. Una captura exacta en el punto de salida del error evita atribuir a la página un contrato que no expone.
- Concurrencia: revisados los casos de `test_account_hierarchy_entrypoint_snapshot.py`, `test_import_account_hierarchy_concurrency.py` y `test_account_hierarchy_snapshot_reads.py`; contienen sincronización entre transacciones y verifican carreras reales en PostgreSQL/MySQL. Los escenarios no se ejecutaron localmente debido al backend SQLite; permanecen como cobertura de backend dedicada y el archivo individual no cambia configuración ni serialización.
- Linters: black (longitud 127), ruff y flake8 pasan.
- Commit: `b5859f5f` (`test: audit account group demotion guards`).

### Revisión individual: `tests/test_account_hierarchy_entrypoint_snapshot.py`

- Módulo: R2R, invariantes concurrentes de parent/group para edición HTTP, alta HTTP e importación del plan contable.
- Dependencias: aplicación Flask aislada sobre el URI externo de CI, usuarios/roles por compañía, dos conexiones simultáneas y `Event` para ordenar snapshots y commits rivales. UUID evita colisiones entre ejecuciones. `monkeypatch` introduce una barrera en los puntos de entrada para forzar el orden de carrera; los servicios/adapter y el backend son reales.
- Resultado de selección: `.venv/bin/pytest -n auto tests/test_account_hierarchy_entrypoint_snapshot.py` — 4 skipped en 8.11 s porque la configuración local es SQLite y la prueba pide PostgreSQL/MySQL. Revisé la evidencia del CI de referencia `46979502548`: el job `databases / engines` ejecutó `pytest -m database --full --slow=True`; SQLite pasó 263 casos, MySQL 280 y PostgreSQL 305. La suite del archivo pertenece a esa selección `database`, y los cuatro escenarios no se omiten en los motores externos. El archivo no cambió, así que no requiere una segunda línea base modificada.
- KEEP `test_edicion_ve_hija_confirmada_durante_su_snapshot`: el GET/POST real de edición observa una hija que se confirmó después del snapshot inicial; valida status y que no se pierde ni la hija ni el grupo/nombre original.
- KEEP `test_alta_ve_democion_confirmada_durante_su_snapshot`: la ruta de alta no persiste una hija cuando el padre se demueve durante la ventana de snapshot; valida que el padre sigue demovido y que la hija no existe.
- KEEP `test_importacion_ve_democion_confirmada_durante_su_snapshot`: el adapter real rechaza persistir una hija tras la democión concurrente; valida excepción de dominio y ausencia de hija.
- KEEP `test_edicion_recarga_padre_promovido_con_hija_durante_su_snapshot`: la edición no puede demover un padre promovido en paralelo cuando también se confirma una hija; comprueba estado padre/hija y que no se aplica el nombre de edición.
- Evaluación de redundancia: son cuatro órdenes distintos y entrypoints distintos: edición con hija concurrente, alta con democión concurrente, importación con democión concurrente y edición con promoción/hija concurrentes. No duplican los tests de helpers en `test_account_hierarchy_snapshot_reads.py`; verifican cableado de rutas/adaptador.
- Cálculos: no aplica. No se alteró código productivo. No ejecuté mutación porque la fuerza de los casos ya reside en alternar el resultado frente al commit confirmado y verificar estados observables; no se introdujo cambio que necesite validación de mutación.
- Limitación de validación: los casos requieren PostgreSQL/MySQL ausentes del entorno local. El workflow de bases de datos es la validación real autorizada para estos escenarios; se conservará esta limitación visible y el CI final deberá repetir ambos motores. Sin cambios en el archivo, no hubo linter específico ni commit de pruebas.

### Revisión individual: `tests/test_account_hierarchy_snapshot_reads.py` (eliminado)

- Módulo: R2R, lecturas de jerarquía bajo aislamiento snapshot (`REPEATABLE READ`).
- Dependencias: SQLite lo omite intencionalmente; usa PostgreSQL/MySQL, dos threads con `Event`, y funciones privadas `_account_descendant_codes(..., for_update=True)` / `_validate_account_parent(..., for_update=True)`.
- Resultado previo: `.venv/bin/pytest -n auto tests/test_account_hierarchy_snapshot_reads.py` — 2 skipped en 7.25 s por backend SQLite. CI de referencia `46979502548` ejecutó el selector `-m database` en SQLite, MySQL y PostgreSQL con éxito; MySQL tuvo 280 passed y PostgreSQL 305 passed.
- REMOVE `test_hija_confirmada_durante_el_lock_se_ve_con_for_update`: verificaba el retorno del helper privado tras insertar una hija en otro thread. La garantía funcional equivalente permanece probada por `test_edicion_ve_hija_confirmada_durante_su_snapshot`, que ejecuta edición HTTP y verifica que no se demueve el grupo ni se altera su nombre, preservando la hija.
- REMOVE `test_democion_confirmada_durante_el_lock_se_ve_con_for_update`: invocaba el helper privado de validación de padre y esperaba `ValueError`. La garantía queda protegida por `test_alta_ve_democion_confirmada_durante_su_snapshot` (ruta real) y `test_importacion_ve_democion_confirmada_durante_su_snapshot` (adapter real), con ausencia de persistencia de la hija y estado confirmado del padre.
- Justificación: ambos tests codificaban la técnica `FOR UPDATE` y duplicaban resultados de negocio que los casos de entrypoint cubren con los componentes y backend reales. No se consolidaron solo por compartir funciones: cada caso superviviente examina un punto de entrada y un estado final observable que los tests eliminados no cubrían por sí solos.
- Validación posterior: `.venv/bin/pytest -n auto tests/test_account_group_demotion_guard.py tests/test_account_hierarchy_entrypoint_snapshot.py tests/test_import_account_hierarchy_concurrency.py` — 4 passed, 4 skipped en 9.88 s. Los omitidos son los cuatro casos externos de entrypoint; el flujo import concurrente ejecutó en SQLite y pasó. No se cambió productivo ni configuración, y no hizo falta linter tras una eliminación pura.
- Mutation testing: no ejecutado; al retirar duplicados internos no se debilitó el contrato de regresión, y la validación de rutas correspondiente se ejecuta en los tres motores del workflow.
- Commit: `d4e128ca` (`test: remove duplicate hierarchy snapshot checks`).

### Revisión individual: `tests/test_account_type_choices_contract.py`

- Módulo: R2R, selector de tipo de cuenta del catálogo contable.
- Dependencias/fixtures: `app`, cliente autenticado y fila `Accounts` con código UUID; teardown borra la cuenta creada. La ruta Flask, formulario WTForms y SQLite de pruebas son reales.
- Resultado previo: `.venv/bin/pytest -n auto tests/test_account_type_choices_contract.py` — 1 passed en 7.26 s. Resultado posterior: mismo archivo, 1 passed en 7.39 s; junto al archivo relacionado de democión de grupos: 4 passed en 10.11 s.
- REFACTOR `test_variance_de_liquidacion_de_compra_se_conserva_al_editar`: reemplaza el probe aislado de campo/choices por POST autenticado a edición real. Exige redirección y comprueba en persistencia que se cambió el nombre y se conserva `purchase_settlement_variance`; el mensaje/issue #1914 explica la regresión de WTForms que esta prueba ahora reproduce mejor.
- Contrato: los tipos ya soportados por el catálogo deben seguir siendo seleccionables en edición; no se trata de la existencia de una constante interna. No hay cálculo monetario.
- Mutation check: retiré temporalmente la opción `purchase_settlement_variance` del selector del código productivo; el test falló con HTTP 200 en vez del redirect esperado. Restauré inmediatamente la línea y confirmé `git diff --quiet -- cacao_accounting`; el test volvió a pasar.
- Paralelismo y calidad: UUID y cleanup evitan colisiones/residuos; `pytest -n auto`, black (127), ruff y flake8 pasan.
- Commit: `283ee9f8` (`test: audit account type edit contract`).

### Revisión individual: `tests/test_accounting_action_permission.py`

- Módulo: RBAC de configuración contable, creación de moneda por POST.
- Dependencias/fixtures: una aplicación en SQLite `:memory:` por fixture y xdist worker; usuarios, compañía, roles y permisos reales, tres `RolesAccess`; cliente de Flask autenticado. Al acabar elimina la sesión y dispone el engine.
- Resultado previo y posterior: `.venv/bin/pytest -n auto tests/test_accounting_action_permission.py` — 3 passed en 9.31 s antes; 3 passed en 9.49 s después. No se modificó el archivo.
- KEEP `test_currency_creation_requires_create_permission`: rol con `access=True`, sin `view` ni `create`; HTTP 403 y ausencia de fila `Currency`.
- KEEP `test_currency_creation_rejects_read_only_role`: rol con acceso y `view=True`, pero sin `create`; distingue que el permiso de consulta no autoriza alta, también sin persistencia.
- KEEP `test_currency_creation_works_with_create_permission`: rol autorizado `access/view/create` crea moneda; HTTP 302 y fila persistida. Protege el camino legítimo y evita un control que bloqueara todos los roles.
- Contrato/cálculos: autorización efectiva a nivel acción, rechazo antes de efectos persistidos y aceptación positiva. No hay cálculo monetario ni mock del control de permisos.
- Mutation check: reemplacé temporalmente el decorador `verifica_acceso("accounting", "crear")` por `verifica_acceso("accounting")`; el primer caso falló al recibir 302 (y la operación se habría guardado) en vez de 403. Restauré el código y confirmé que no hay diff productivo; los 3 casos volvieron a pasar.
- Aislamiento/calidad: DB por aplicación efímera, códigos y usuarios con sufijo UUID; no comparte estado entre pruebas. Black (127), ruff, flake8 y diff-check pasan.
- Evaluación: aunque los dos negativos prueban la misma ruta, las diferencias de roles detectan regresiones distintas (crear por mero acceso y crear por permiso de solo lectura); conservar separados ayuda al diagnóstico. No hubo commit de pruebas porque el archivo no requirió cambios; esta evaluación queda registrada en Git.

### Revisión individual: `tests/test_accounting_catalog_company_scope.py`

- Módulo: RBAC/aislamiento multiempresa para proyectos, unidades de negocio, cuentas y centros de costo.
- Dependencias/fixtures: app y SQLite `:memory:` independientes por test; compañías local (`cacao`) y extranjera (`alpha`), nombres/códigos señuelo distinguibles, usuarios con grants distintos y rol de borrado. Clientes Flask reales. Cost centers duplican `code` entre compañías para comprobar resolución por ULID. El fixture cierra sesión y engine tras cada caso.
- Resultado previo: `.venv/bin/pytest -n auto tests/test_accounting_catalog_company_scope.py` — 16 passed en 22.11 s. Resultado final: archivo junto con `tests/test_accounting_catalog_missing_404.py` — 26 passed en 25.28 s.
- KEEP `test_project_list_hides_foreign_company_data_and_selector_option`: identidad local visible, compañía y proyecto ajenos ocultos, link local correcto.
- KEEP `test_project_list_uses_authorized_company_instead_of_foreign_default`: grant exclusivo a `alpha` no expone el default `cacao`.
- KEEP `test_project_list_rejects_forced_foreign_company`: query string forzada recibe 403 sin contenido ajeno.
- KEEP `test_project_list_accepts_own_company_and_requires_any_grant`: selección autorizada responde y un usuario sin grants recibe 403.
- KEEP `test_project_detail_requires_company_access`: detalle propio funciona y el extranjero responde 403 sin revelar nombre/empresa.
- KEEP `test_project_edit_form_requires_company_access`: formulario propio funciona; GET/POST extranjero se rechazan y el registro conserva sus valores/propietario.
- KEEP `test_company_selector_is_empty_without_company_grants`: el selector de compañías no vuelve a listar todas las entidades ante un usuario sin grants.
- KEEP `test_project_delete_requires_company_access`: operación ajena denegada e intacta, eliminación permitida local.
- KEEP `test_unit_list_and_detail_require_company_access`: lista, filtro forzado y detalle muestran solo datos autorizados.
- KEEP `test_unit_list_uses_authorized_company_instead_of_foreign_default`: lista de unidades sigue el grant alpha aunque cacao sea default.
- KEEP `test_unit_edit_and_delete_require_company_access`: GET local permitido, foreign denegado, POST forjado no altera unidad ajena, intento de mover una local a compañía ajena conserva su owner, y delete respeta ownership.
- REFACTOR `test_account_list_detail_and_edit_require_company_access`: conservé sus pruebas funcionales de lista, ocultamiento, filtro, grants, detalles y formularios; retiré solo la assertion 404 repetida, ya cubierta para el endpoint por `test_accounting_catalog_missing_404.py`.
- KEEP `test_cost_center_list_detail_and_edit_require_company_access`: lista, filtro, ausencia de grants, detalle y formularios separan acceso propio/ajeno.
- KEEP `test_cost_center_duplicate_code_resolves_inside_authorized_company`: el código repetido se resuelve por id de registro y no filtra la fila homónima ajena.
- KEEP `test_cost_center_edit_and_delete_reject_foreign_company`: no permite cambio de compañía ni borrado extranjero; el registro local autorizado sí se elimina.
- REMOVE `test_project_detail_unknown_code_returns_404`: mismo método/ruta y contrato de respuesta que el caso de proyecto de `test_accounting_catalog_missing_404.py`; consolidado allí para una batería común de IDs ausentes.
- Revisión de resultados: los nombres y códigos distintos permiten distinguir fugas; cada operación negada que podía mutar verifica además que la fila mantiene nombre/compañía o continúa existiendo. No hay cálculos financieros.
- Aislamiento: no comparte registros ni base entre tests/workers; datos fijos viven únicamente en el SQLite de la instancia, y variantes mutables son verificadas dentro de su caso.
- Mutation testing: no ejecutado en este archivo; se mantuvieron múltiples pruebas HTTP independientes de las cuatro superficies de catálogo, y la mutation selectiva de permiso ejecutada en el archivo RBAC anterior valida la detección de bypass de acción, no sustituye la cobertura de compañía.
- Calidad: black (127), ruff, flake8 y diff-check pasan. No cambia productivo, workflow ni exclusiones.
- Commit: `001906fc` (`test: remove redundant catalog 404 assertion`).

### Revisión individual: `tests/test_accounting_catalog_missing_404.py`

- Módulo: contratos HTTP de consulta, edición y borrado de registros inexistentes en cuatro catálogos.
- Dependencias: cliente autenticado común; 8 URLs GET (cuenta, unidad, centro de costo, proyecto; detalle y edición) y 3 URLs POST de borrado (unidad, centro de costo, proyecto), todos con un ULID sintácticamente válido pero ausente.
- Resultado previo: el archivo pasó como parte de la validación conjunta con company-scope (11 de 26 casos); selección individual `.venv/bin/pytest -n auto tests/test_accounting_catalog_missing_404.py` — 11 passed en 9.94 s. Validación posterior conjunta final: 26 passed en 25.28 s, después de la eliminación/consolidación.
- KEEP `test_missing_catalog_record_returns_404`: los 8 escenarios rechazan el registro inexistente con 404 y sin cabecera `Location`; cubre también detalle/edición de cuenta, que no se duplica en la suite de aislamiento multiempresa.
- KEEP `test_missing_catalog_delete_returns_404`: los 3 borrados de unidad, centro y proyecto ausentes responden 404, no éxito o redirección.
- Contrato: inexistencia no debe tratarse como éxito silencioso ni redirigir; no se inspeccionan tablas, código fuente o helpers. No hay datos numéricos.
- Evaluación: los casos están correctamente parametrizados porque verifican la misma semántica HTTP a través de recursos y métodos distintos. El ID fijo inexistente es determinista y no requiere siembra ni cleanup; no crea dependencias entre workers.
- Mutation check: no ejecutado; los assertions verifican directamente el status observable y no hubo cambios al código del endpoint.
- Linters: black (127), ruff, flake8 y diff-check pasan. No se modificaron pruebas/productivo y no hay commit de código.

### Revisión individual: `tests/test_accounting_company_guard.py`

- Módulo: RBAC/R2R, aislamiento de cierres, plantillas recurrentes y revaluaciones cambiarias por compañía.
- Dependencias: aplicaciones SQLite `:memory:`, usuarios y roles con grants de compañía, recursos Alpha/Beta y endpoints Flask; los escenarios autorizados y no autorizados separan grants de compañía de permisos de acción.
- Resultado previo: `.venv/bin/pytest -n auto tests/test_accounting_company_guard.py` — 7 passed en 12.96 s (5 warnings de longitud de clave JWT configurada en test). Resultado posterior: 6 passed en 11.60 s con las mismas 5 advertencias.
- REMOVE `test_el_guard_de_compania_vive_en_el_blueprint_registrado`: inspeccionaba `app.blueprints[..].before_request_funcs`, un detalle de registro; los casos HTTP validan el efecto observable del guard.
- KEEP `test_recursos_contables_de_otra_compania_no_se_exponen` (3 escenarios): detalle GET de cierre, plantilla recurrente y revaluación extranjeros responden 403 sin exponer `Beta SA`.
- KEEP `test_post_de_cierre_de_otra_compania_no_escribe_checks`: el actor con permiso de acceso/consulta y grant Alpha no puede aplicar recurrentes al cierre Beta; confirma 403, run abierto y ausencia de `PeriodCloseCheck`.
- KEEP `test_revalorizacion_de_compania_autorizada_sigue_disponible`: un recurso de Alpha se consulta con grant Alpha y responde correctamente.
- REFACTOR `test_post_de_accion_propia_se_ejecuta_sin_permiso_autorizar`: eliminó `test_request_context` y la llamada manual al hook. Ahora ejecuta POST real de capitalización con rol explícito `access/view/edit=True`, `approve=False`, grant Alpha y libro principal; verifica redirect, `run_status=in_progress` y un check de capitalización `passed`.
- Contrato/cálculos: sin cálculos financieros. Para la operación cross-company, el cierre no cambia y no queda evidencia parcial; para la acción autorizada se completa el flujo sin exigir aprobación no relacionada.
- Mutation check: cambié temporalmente la acción del guard del cierre de `consultar` a `autorizar`. El POST permitido por `editar` devolvió 403 y el test falló; restauré el código productivo y confirmé la suite de 6 casos pasando.
- Aislamiento/xdist: bases efímeras por test; el POST integra libro, período, run y check; el test dispone sesión/engine en `finally`. No comparte estado.
- Linters: black (127), ruff, flake8 y diff-check pasan. Sin cambios productivos ni de workflow.
- Commit: `143f5386` (`test: audit accounting company guard contracts`).

### Revisión individual: `tests/test_accounting_engine_dedicated.py`

- Módulo: R2R/accounting engine, settlement, snapshots JSON/hash y escritura de proformas a GL multi-libro. Issue dedicado contrastado: #1840.
- Dependencias/fixtures: casos de motor puro usan `Decimal`; snapshot fija `datetime.now`; posteo usa `entorno_contable_aislado` con SQLite/Party/Invoice/Accounts/Books reales; solo el caso de error de recálculo alterno sustituye `BusinessEventOrchestrator.handle_event` para inyectar un resultado de fallo.
- Resultado previo: `.venv/bin/pytest -n auto tests/test_accounting_engine_dedicated.py` — 13 passed en 10.12 s. Resultado posterior: mismo comando — 13 passed en 9.54 s.
- KEEP `test_settlement_rechaza_un_monto_no_positivo`: importe cero retorna error de dominio y efectivo cero.
- KEEP `test_settlement_parcial_combina_retencion_descuento_y_efectivo`: con total/saldo 1,000 y liquidación 400, 10% produce retención 40; efectivo 340 + descuento elegible 20 + retención 40 = 400; saldo 600. Revisa conceptos/line IDs de la traza.
- KEEP `test_settlement_rechaza_retencion_mayor_que_la_liquidacion`: 150% de 400 = 600, que excede la liquidación y debe rechazarse; efectivo cero.
- REFACTOR `test_settlement_moneda_extranjera_calculo_diferencia_realizada_y_pendiente` (sales/purchase): ahora declara explícitamente el tipo de cambio histórico USD/NIO 1.00 y tasa de settlement 1.10. Recalculo: 400×(1.10−1.00)=40 realizado; saldo de USD 600 revaluado 600×(1.10−1.00)=60 no realizado; las ventas reportan positivos y compras signo inverso.
- KEEP `test_settlement_pago_en_moneda_distinta_no_inventa_diferencia` (sales/purchase): NIO 3,600 / 36 NIO por USD = USD 100; el efectivo declarado extingue todo el saldo y la diferencia es cero.
- REFACTOR `test_snapshot_registra_version_resultados_y_huella_del_contenido`: deriva SHA sobre JSON canónico con su propia huella retirada, pero convierte `Decimal` y fechas mediante una función de prueba independiente, no `EngineJSONEncoder`; cambia impuesto de 15 a 20 y exige huellas distintas.
- KEEP `test_snapshotcodifica_decimales_fechas_y_datos_y_hace_roundtrip`: fecha ISO 2026-05-15, moneda USD e importe decimal como texto exacto sobreviven al round-trip.
- REFACTOR `test_post_proforma_to_gl_registra_lineas_correctas_en_todos_los_libros`: espera por libro AR 1105 debe 100 y ventas 4101 haber 100; el conteo deriva dos movimientos por cada libro activo. También verifica origen, misma colección de libros e `is_cancelled=False`; balance por sí solo no bastaría para detectar cuentas/sentidos invertidos.
- KEEP `test_post_proforma_to_gl_rechaza_asiento_descuadrado_sin_escribir_gl`: diferencia 100 vs 99 produce `PostingError` y cero filas GL.
- KEEP `test_post_proforma_to_gl_aborta_si_recalculo_secundario_reporta_error` (fiscal/settlement): el error del recálculo alterno aborta la operación antes de insertar cualquier fila GL.
- No hay resultados erróneos detectados ni cambios al producto. Para el settlement, cada expectativa se explica con multiplicación/suma de importes; para GL se recalcula por documento y libro. Sin método de costeo ni cálculo fiscal compuesto en alcance de estos casos.
- Aislamiento/xdist: DB aislada por test; códigos de factura UUID, reloj fijado con monkeypatch restaurado, y resultados variables en casos parametrizados. No se depende del número fijo de libros: cada libro se verifica por separado.
- Mutation testing: no ejecutado; los cambios hacen explícita la expectativa independiente y robustecen la comprobación funcional, pero no alteran el alcance de los motores ni sus controles.
- Linters: black (127), ruff, flake8 y diff-check pasan.
- Commit: `63d04edf` (`test: audit accounting engine result contracts`).

### Revisión individual: `tests/test_accounting_master_form_validation.py`

- Módulo: R2R/catálogos contables; formularios de alta y edición de unidades de negocio y proyectos.
- Dependencias: rutas Flask autenticadas, SQLite de pruebas y registros con códigos UUID; `accounting_catalog_cleanup` elimina filas propias y `padres_otra_compania` prepara padres extranjeros para aislamiento de jerarquías.
- Resultado previo: `.venv/bin/pytest -n auto tests/test_accounting_master_form_validation.py` — 16 passed en 9.90 s. Resultado posterior: archivo individual, 12 passed en 9.32 s; junto con `tests/test_unit_project_company_immutable.py`, 14 passed en 10.88 s.
- KEEP (12): POST de unidad con campos requeridos ausentes no crea fila; alta válida persiste nombre y compañía; altas/ediciones rechazan padres inexistentes y ajenos con error de dominio y sin perder el padre válido; proyectos rechazan padre inválido y presupuesto no numérico; presupuesto válido persiste `123.45` como `Decimal` en NIO. La parametrización de edición de proyecto conserva dos situaciones distintas: referencia inexistente y padre de otra compañía.
- REMOVE (4): los dos casos parametrizados de `check_hierarchy_cycle` llamaban directamente al helper para unidad/proyecto y padre inexistente/ajeno. Las mismas cuatro combinaciones están cubiertas en operaciones HTTP reales de alta/edición, comprobando mensajes específicos, ausencia de nuevas filas o conservación de la relación existente; el helper privado no define el contrato observable.
- Recalculo independiente: no hay fórmula contable/fiscal. El único importe es presupuesto de `123.45`, un valor introducido literalmente y recuperado como Decimal; su moneda de compañía predeterminada es NIO. Se compara igualdad exacta, sin tolerancia ni cálculo circular.
- Aislamiento y validación: UUID para códigos de catálogo, fixture de limpieza acotada; cuatro workers ejecutaron los 12 casos y los 14 casos relacionados sin contaminación. Black (127), ruff, flake8 y `git diff --check` pasan. Sin cambios productivos.
- Commit: `338810d9` (`test: simplify master form validation contracts`).

### Revisión individual: `tests/test_accounting_period_closed_edit.py`

- Módulo: R2R, definición de período contable cerrado y reapertura.
- Dependencias: rutas Flask autenticadas, `app`, fixture de compañía/año/período con UUID y grant explícito de compañía al administrador. Limpieza retira acceso, período, año fiscal y entidad en orden relacional.
- Resultado previo: `.venv/bin/pytest -n auto tests/test_accounting_period_closed_edit.py` — 3 passed en 8.59 s. Validación relacionada final: este archivo junto con `tests/test_accounting_period_disabled_close.py` y `tests/test_accounting_period_fiscal_year_contract.py` — 12 passed en 13.55 s.
- KEEP (3): el POST sobre período cerrado devuelve el error de dominio y conserva nombre, fechas, cierre y habilitación; el GET impide editar fechas/año y ofrece reapertura; después de reabrir, el POST actualiza definición y conserva estado abierto. El caso UI observa el contrato de uso (campos deshabilitados y acción de reapertura), no el árbol privado de una plantilla.
- Cálculos: no aplica. No hay importes ni reglas fiscales/contables aritméticas en estos escenarios.
- Aislamiento: filas y códigos UUID por prueba; cuatro workers completaron conjunto relacionado sin estado residual. Sin cambios al archivo/producto, así que no se ejecutaron linters ni hubo commit de pruebas.
- Commit: ninguno; no se requirieron modificaciones.

### Revisión individual: `tests/test_accounting_period_fiscal_year_contract.py`

- Módulo: R2R, resolución del período de posteo y asociación con el año fiscal de la compañía.
- Dependencias: fixture `entorno_contable_aislado` (app/DB independientes), servicios públicos de resolución y diario; persistencia real de período, año y compañía. El administrador se resuelve desde la DB, no se simula.
- Resultado previo: `.venv/bin/pytest -n auto tests/test_accounting_period_fiscal_year_contract.py` — 4 passed en 9.88 s. Sin cambios; esa misma corrida es la validación final.
- KEEP (4): sin año fiscal, con año de otra compañía y con año que termina antes del período, la resolución falla con configuración inválida; en el primer caso, un diario balanceado 100/100 no se publica y permanece `draft` sin filas GL. Un año de la compañía que cubre el período sí resuelve a la fila correcta. Los datos de períodos disjuntos evitan colisiones y aíslan cada rama.
- Recalculo contable: el diario negativo tiene débito 100 y crédito 100 en NIO, por lo que satisface partida doble; el resultado esperado es cero movimientos GL debido al bloqueo de configuración antes de publicar, no una diferencia de balance. No se esperan cálculos fiscales ni de conversión.
- Contrato y acoplamiento: las fallas se observan mediante excepción de configuración en el resolvedor expuesto y validación de publicación del servicio de diarios; se comprueba estado persistido y ausencia de evidencia GL. Sin mock del cálculo o persistencia.
- Aislamiento/xdist: base aislada por escenario; cuatro workers pasan. Sin cambios al archivo/producto, por lo que no se ejecutaron linters ni hubo commit de pruebas.
- Commit: ninguno; no se requirieron modificaciones.

### Revisión individual: `tests/test_accounting_period_disabled_close.py`

- Módulo: R2R, selector, creación y reapertura de cierres mensuales.
- Dependencias: la fixture `periodos_cierre` crea una compañía con un período habilitado y otro deshabilitado, y concede acceso explícito al usuario admin; elimina checks, corridas, períodos, año, acceso y entidad en orden. La prueba de reapertura crea aplicaciones Desktop SQLite efímeras por parámetro, persiste una corrida cerrada y dispone sesión/engine al terminar.
- Resultado previo: `.venv/bin/pytest -n auto tests/test_accounting_period_disabled_close.py` — 5 passed en 9.72 s. Resultado conjunto posterior con los archivos relacionados de edición cerrada y año fiscal: 12 passed en 13.55 s.
- KEEP (5): el asistente cloud lista el período habilitado y omite el deshabilitado (skip explícito cuando Desktop no admite compañía extra); el POST de cierre del deshabilitado comunica rechazo y no genera `PeriodCloseRun`; control positivo crea una corrida abierta para el habilitado; reapertura parametrizada para enabled=False/True cambia el cierre a abierto y conserva tanto el booleano como el estado coherente.
- Contrato de reapertura: se invoca el servicio público `reopen_accounting_period`, cubriendo su resultado persistido y no una función privada. No se simulan transacciones ni se depende de la hora de cierre: el timestamp se escribe pero no forma parte del resultado esperado.
- Cálculos: no hay cálculos contables o financieros. No se identificaron expectativas aritméticas.
- Aislamiento/xdist: UUID por compañía y corrida; app SQLite efímera por caso de servicio; cuatro workers pasan. Sin cambios de archivo o producto; no se requieren linters ni commit de pruebas.
- Commit: ninguno; no se requirieron modificaciones.

### Revisión individual: `tests/test_accounting_period_overlap.py`

- Módulo: R2R, validación de fechas de períodos contables por compañía.
- Dependencias: rutas Flask autenticadas y SQLite por worker; fixture crea dos compañías/años con grants de admin explícitos, y borra períodos, años, grants y entidades. Los ids/nombres de caso usan UUID para evitar colisiones en xdist.
- Resultado previo: `.venv/bin/pytest -n auto tests/test_accounting_period_overlap.py` — 7 passed en 10.46 s. Resultado final: 7 passed en 11.76 s; relacionado con casos de año fiscal y edición de período: 14 passed en 13.38 s.
- KEEP (5): alta rechaza solapamiento; rango adyacente se permite; edición rechaza solapamiento sin reescribir fechas; edición de rango libre actualiza ambas fechas; fechas coincidentes son válidas entre compañías diferentes.
- REFACTOR (2): los casos de alta/edición con rango invertido omitían `id` obligatorio y solo observaban status 200 y ausencia/preservación de filas, permitiendo falso positivo por validación de formulario distinta. Ahora envían todos los campos mediante `_formulario`, usan nombres UUID y exigen el mensaje específico “La fecha final no puede ser anterior a la fecha de inicio.”; mantienen la verificación persistida de rechazo.
- Recalculo independiente: los rangos de fecha son inclusivos. Marzo 1–31 seguido por abril 1–30 es adyacente sin día compartido; un rango que cubre 15 de marzo–15 de abril sí se cruza con marzo 1–31; fechas iguales entre Beta y Gamma no se solapan bajo el contrato por compañía. El período invertido (31-dic a 1-ene) se rechaza antes de persistir.
- Aislamiento/calidad: no hay cálculos monetarios. El fixture es propio, los nombres nuevos no se comparten y se ejecutó con cuatro workers. Black (127), ruff, flake8 y diff-check pasan. Sin cambios productivos.
- Commit: `55765456` (`test: assert inverted period range errors`).

### Revisión individual: `tests/test_accounting_unit_detail_404.py`

- Módulo: R2R/catálogo, ficha HTTP de unidad de negocio.
- Dependencias: cliente Flask autenticado, SQLite por worker y unidad sembrada con código UUID; cleanup elimina exclusivamente esa unidad. El caso negativo usa un identificador textual que no puede coincidir con un ULID persistido.
- Resultado previo: `.venv/bin/pytest -n auto tests/test_accounting_unit_detail_404.py` — 2 passed en 8.54 s. Resultado posterior con `tests/test_accounting_catalog_missing_404.py`: 13 passed en 9.75 s.
- KEEP (2 contratos): identificador inválido para unidad devuelve 404; unidad existente devuelve detalle 200 con su código y nombre persistidos. El caso inválido complementa el 404 genérico de catálogo, que ya usa ULID válido pero ausente; cubren entradas distintas.
- REFACTOR (1 prueba): reducidas tres assertions del negativo a status HTTP 404. “No es Internal Server Error” se deriva del status esperado; exigir que el identificador no aparezca en HTML no es contrato documentado y ataba la prueba al cuerpo de una plantilla.
- Datos/cálculos: no aplica. La prueba no verifica estructuras ORM ni nombres de plantilla.
- Aislamiento/calidad: el GET no produce efectos; el UUID evita colisiones; cuatro workers pasaron junto al conjunto compartido de 404. Black (127), ruff, flake8 y diff-check pasan. Sin cambios productivos.
- Commit: `448df7c4` (`test: trim unit missing detail assertions`).

### Revisión individual: `tests/test_accounting_write_actions_required.py`

- Módulo: RBAC de rutas de configuración y operaciones administrativas de Contabilidad.
- Dependencias: fixture por caso crea una app Cloud SQLite efímera, moneda y módulo accounting, dos usuarios con roles reales (access/view frente a todas las acciones) y autentica Flask clients mediante sesión. UUID separa usuarios/roles; DB y engine se limpian por prueba.
- Resultado previo: `.venv/bin/pytest -n auto tests/test_accounting_write_actions_required.py` — 46 passed en 17.01 s. Resultado posterior con `tests/test_accounting_action_permission.py`: 49 passed en 17.20 s.
- KEEP (23): cada una de 23 rutas de escritura/listado restringido devuelve 403 al rol que solo tiene acceso/consulta. Los endpoints comprenden POST y GET de alta, edición, aprobación, cierre, importación, anulación y configuración, con paths que faltan intencionalmente para probar autorización antes del procesamiento del recurso.
- REFACTOR (23): el control positivo comprobaba solamente `status_code != 403`, por lo que una ruta autorizada que fallara con 500 también pasaría. Se añade el límite `status_code < 500`, manteniendo 200/302 válidos porque varios paths usan registros ausentes o reglas que redirigen. En una corrida diagnóstica temporal sin xdist, las 23 rutas terminaron en 200 o 302; instrumentación retirada antes de los cambios/commit.
- Contrato y efectos: el negativo certifica denegación del guard de acción antes de alcanzar la operación; para el control positivo se valida que la ruta no termine en error interno. No se usan mocks de permisos. Las acciones con datos inexistentes no se presentan como validaciones de persistencia; la creación de moneda con roles reales y ausencia de fila está cubierta por `test_accounting_action_permission.py`.
- Cálculos: no aplica. No hay importes ni reglas contables numéricas.
- Aislamiento/calidad: app y SQLite efímeras por caso, UUID por usuario/rol; xdist con cuatro workers pasó. Black (127), ruff, flake8 y diff-check pasan. Sin cambios productivos.
- Commit: `19ca785c` (`test: reject 500s in permission route checks`).

### Revisión individual: `tests/test_admin_badge_keyword_contract.py`

- Módulo: administración, render del índice de Configuración y badge de permisos.
- Dependencias: Cloud usa el app SQLite por worker y el usuario admin autenticado; fixture habilita módulo admin y restaura su valor anterior. Desktop usa app SQLite efímera, UUID para compañía/usuario y módulos requeridos; cleanup dispone sesión y engine.
- Resultado previo: `.venv/bin/pytest -n auto tests/test_admin_badge_keyword_contract.py` — 3 passed en 8.60 s. Resultado final tras refactor/formato: 2 passed en 9.36 s.
- REMOVE (1): `test_plantilla_admin_usa_required` leía el archivo de plantilla y buscaba cadenas; el render HTTP real en ambas modalidades ya protege el keyword mediante respuesta 200 y badge visible.
- KEEP (2): `/settings` en Cloud y Desktop completa el render y contiene el badge con estado `ok`. Son contratos de pantalla ejecutados por Jinja, no verificaciones estáticas del texto de implementación.
- Mutation check: cambié temporalmente el keyword `required` a `required_permission` en la plantilla. El test Cloud falló en el render por `TypeError: module_badge() got an unexpected keyword argument 'required_permission'`; restauré el template enseguida y `git diff --quiet -- cacao_accounting` confirmó ausencia de cambios productivos. Después las dos pruebas pasaron con cuatro workers.
- Datos/cálculos: no aplica. El resultado esperado es render HTTP exitoso en Cloud/Desktop y badge funcional.
- Calidad: black (127), ruff, flake8 y diff-check pasan. La suite fue reformateada según black; sin dependencias entre estados globales ni cambios productivos.
- Commit: `fe8f2b72` (`test: drop static badge keyword check`).

### Revisión individual: `tests/test_admin_checkbox_state.py`

- Módulo: Admin/engine fiscal, semántica de presencia de casillas al crear impuestos y plantillas.
- Dependencias: app SQLite por worker, módulo admin temporal y cliente admin autenticado. Nombres UUID aíslan las filas. `admin_tax_cleanup` registra antes del POST los nombres propios y elimina Tax/TaxTemplate en teardown, incluso si falla una assertion; luego `admin_modulo` restaura su estado previo.
- Resultado previo: `.venv/bin/pytest -n auto tests/test_admin_checkbox_state.py` — 4 passed en 9.89 s. Resultado final tras cleanup: 4 passed en 8.61 s; con `tests/test_admin_tax_enums_translation.py` y `tests/test_admin_tax_type_validation.py`: 18 passed en 11.91 s.
- KEEP (4): para cada recurso (impuesto/plantilla), ausencia de `is_active` persiste `False` y presencia de checkbox `on` persiste `True`. Son efectos visibles en filas creadas por la ruta real; no se comprueba solo el status de redirect.
- REFACTOR de fixture: el cleanup manual ocurría después de las assertions y no se ejecutaba ante fallos. Teardown ahora hace cleanup bajo contexto de app para cada nombre UUID registrado antes del POST, sin ampliar el scope mutable.
- Cálculos: la tasa `10` solo valida datos del formulario, no se calcula impuesto ni se afirma un total; no hay expectativa financiera.
- Mutation check: reemplacé temporalmente el lector del checkbox del alta de Tax por `is_active=True`. El caso `[None-False]` falló al observar `True`, mientras `[on-True]` pasó. Restauré el código productivo; diff de `cacao_accounting` vacío y los cuatro casos pasaron con xdist.
- Calidad: black (127), ruff, flake8 y diff-check pasan. No hay cambios productivos.
- Commit: `6af9af1a` (`test: guarantee checkbox fixture cleanup`).

### Revisión individual: `tests/test_admin_company_access_recovery_2321.py`

- Módulo: RBAC Cloud, impedir perder la última vía autorizada de recuperación de una compañía.
- Dependencias: rutas HTTP autenticadas, usuarios/roles/grants reales y tablas SQLite por worker; `cloud_admin_access_app` restaura tanto modo como módulos. `company_access_cleanup` borra los grants de la compañía, asignaciones de roles, usuarios y entidades creados por cada caso. UUID separa entidades y actores.
- Resultado previo: `.venv/bin/pytest -n auto tests/test_admin_company_access_recovery_2321.py` — 6 passed, 1 skipped en 10.39 s. Resultado final: 5 passed, 1 skipped en 11.33 s; con `tests/test_user_company_access_admin.py` y `tests/test_admin_user_errors_i18n.py`: 16 passed, 1 skipped en 12.06 s. El skip local exige MySQL/PostgreSQL y `CHECK_DATABASE=true`; `databases.yml` ejecuta ambos motores con ese entorno.
- KEEP (2): un admin con grant puede retirar y reasignar acceso a un admin recuperable (verifica cada estado persistido); dos revocaciones simultáneas conservan exactamente un admin con acceso. El test externo fuerza snapshots bajo transacción y permanece para Tier 1.
- REFACTOR (3): (a) el no-admin prueba credenciales con el campo real `acceso`, verifica sesión y exige 403 exacto; la versión anterior mandaba `clave` y aceptaba un redirect, así que podía pasar sin autenticarse; (b) la recuperación del último admin exige el mensaje completo localizado y la asignación persiste, en lugar de cualquier mención a “administrador”; (c) la carrera SQLite conserva barrera de arranque y operaciones reales, pero elimina otra barrera con timeout de 0.2 s y monkeypatch del helper de política, no necesaria para observar el resultado serializado.
- REMOVE (2): `test_revalidacion_tras_el_lock_usa_lecturas_actuales` inspeccionaba orden de llamadas privadas y SQL `FOR UPDATE`, duplicando el contrato de la carrera `REPEATABLE READ` real en el motor CI; `test_mensaje_de_revocacion_tiene_traduccion_inglesa` buscaba strings directamente en `.po`.
- ADD (1): escenario HTTP inglés parametrizado sobre la misma denegación real del último admin; sustituye la inspección estática del catálogo y verifica la traducción renderizada.
- Atomicidad/concurrencia: la revocación permitida y no permitida observa DB persistida; la carrera de dos conexiones SQLite comprueba exactamente un rechazo y una revocación. El caso `REPEATABLE READ` usa dos apps/hilos, `Barrier` para fijar snapshots y limpieza `finally`; queda omitido aquí por backend ausente. No se debilitó el escenario MySQL/PostgreSQL ni se cambió configuración de CI.
- Cálculos: no aplica. No hay importes ni reglas contables aritméticas.
- Calidad/scope: black (127), ruff, flake8 y diff-check pasan; sin diff productivo ni alteración de workflow. Se identificó y corrigió una prueba que no había autenticado realmente al actor, no un defecto del producto.
- Commit: `2e6ed2b0` (`test: audit admin recovery contracts`, `Refs: 2321`). El issue #2321 ya estaba cerrado/fixed; no se cambiaron sus etiquetas ni estado.

### Revisión individual: `tests/test_admin_csrf_forms.py`

- Módulo: Admin, validación de documento externo y edición/alta de plantillas fiscales bajo CSRF global.
- Dependencias: cada test crea una app SQLite en memoria con CSRF activo, usuario admin y catálogos mínimos; app/engine se disponen al cerrar fixture. `_token` obtiene un token de la ruta y campo reales para el POST autenticado.
- Resultado previo: `.venv/bin/pytest -n auto tests/test_admin_csrf_forms.py` — 6 passed en 12.16 s. Resultado final con `tests/test_admin_price_forms_csrf.py`: 25 passed en 15.13 s.
- REMOVE (3): tres GET que únicamente confirmaban que el token existía duplicaban el GET/extracción requerido por cada POST válido correspondiente. Se elimina la cantidad, no los contratos por ruta.
- REFACTOR (3): los casos de cada formulario ahora confirman que POST sin token devuelve 400 y no persiste la plantilla/línea ni cambia la configuración externa; con token, redirect y valores de compañía/tipo, tax_id/secuencia/base/comportamiento y settings quedan persistidos exactamente.
- Recalculo/negocio: no aplica cálculo fiscal. `rate=15` solo forma parte del tax preexistente, no se calcula porcentaje ni total.
- Aislamiento/seguridad: cada caso usa DB efímera con CSRF real y token firmado de Flask-WTF. Se evita que el control negativo solo pruebe status; compara los efectos antes y después. No se cambió producto ni configuración.
- Calidad: black (127), ruff, flake8 y diff-check pasan. Issue #1950 (`fixed`) ya estaba cerrado; no se tocaron etiquetas/estado.
- Commit: `ec2cfebe` (`test: consolidate admin CSRF contracts`, `Refs: 1950`).

## Inventario pendiente

| Archivo | Casos recogidos | Estado |
|---|---:|---|
| `tests/test_admin_deactivation_revokes_session.py` | 1 | audited | Ruta administrativa real; final 1 passed, relacionados 13 passed; lint OK; test commit `c2f8f5f7`.
| `tests/test_admin_email_settings_validation.py` | 6 | audited | 6 KEEP; baseline/post 6 passed; relacionados 17 passed; Black/Ruff/Flake8 OK; no changes.
| `tests/test_admin_label_tables_render.py` | 4 | audited | 4 KEEP; baseline/post 4 passed; relacionados 37 passed; Black/Ruff/Flake8 OK; no changes.
| `tests/test_admin_password_revokes_credentials.py` | 1 | audited | 1 REFACTOR; baseline/post 1 passed; related revocation/API tests 10 passed; Black/Ruff/Flake8 OK; test commit `38803442`.
| `tests/test_admin_price_forms_csrf.py` | 22 | audited | 22 KEEP; baseline/post 22 passed; relacionados 70 passed; Black/Ruff/Flake8 OK; no changes.
| `tests/test_admin_reference_validation_2324.py` | 7 | audited | 7 KEEP; baseline/post 7 passed; relacionados 61 passed, 1 skipped; Black/Ruff/Flake8 OK; no changes.
| `tests/test_admin_role_form_i18n.py` | 4 | audited | 4 KEEP; baseline/post 4 passed; relacionados 16 passed; Black/Ruff/Flake8 OK; no changes.
| `tests/test_admin_role_list_active_only.py` | 3 | audited | 1 KEEP, 1 REFACTOR, 1 MERGE; final 2; baseline 3 passed, final 2 passed; relacionados 12 passed; lint OK; commit `4ea4e3fb`.
| `tests/test_admin_role_permission_concurrency.py` | 1 | audited | 1 KEEP; baseline/post 1 passed; repeat xdist n=2 1 passed; related 8 passed; lint OK; no changes.
| `tests/test_admin_tax_enums_translation.py` | 4 | audited | 4 REFACTOR; baseline/post 4 passed; relacionados 21 passed; Black/Ruff/Flake8 OK; commit `0d42299e`.
| `tests/test_admin_tax_rule_form.py` | 40 | audited | 42→40; defecto real de cuenta fiscal multiempresa corregido. `test: audit fiscal rule posting contracts` `f22c6e51`; fix efectivo en HEAD `64dc3213`. Suite completa posterior: 5,658 passed, 61 skipped. Linters y 116 pruebas fiscales relacionadas pasan; ver `production-code-changes.md`.
| `tests/test_admin_tax_type_validation.py` | 9 | audited | 10→9; baseline 10 passed, final 9 passed, relacionados 21 passed. `test: audit tax type validation contracts` `ed7693ef`; Black/Ruff/Flake8/pydocstyle/mypy OK; comentarios en #1685 y #2387.
| `tests/test_admin_user_errors_i18n.py` | 8 | audited | 8→8; baseline/final 8 passed, relacionados 31 passed. `test: strengthen user error locale contract` `6b17c438`; Black/Ruff/Flake8 OK; nota en #1740.
| `tests/test_admin_user_roles_integrity.py` | 5 | audited | 5→5; baseline/final 5 passed, relacionados 12 passed; reforzada supervivencia del vínculo tras duplicado rechazado. Commit `b5ca458e`; checks completos OK; comentarios #1682/#2006.
| `tests/test_advance_allocation_direction.py` | 10 | audited | 8→10; ocho contratos movidos a flujo público y dos brechas añadidas (company y tercero exacto). Baseline 8 passed; final 10 passed; relacionados 14 passed; checks completos OK; mutación de guard de tercero detectada. Commit `319cc592`; comentario #1495.
| `tests/test_advance_settlement_currency_1569.py` | 3 | audited | 2→3; 1 fallback KEEP, mocked forwarding REPLACE, 2 ADD (persisted GL per active book; missing-rate atomic rejection). Baseline 2 passed; final 3 passed; related 15 passed; mutation detected; checks OK; commit `0bf55040`; issues #1569/#2406.
| `tests/test_analytics_reversal_scope.py` | 3 | audited | 3→3 KEEP; helper lost unused fixture arg. Baseline 3 passed; final + reversed-range related 7 passed; independent KPI math checked; exclusion mutation detected; checks OK; commit `adcf255a`; #1582.
| `tests/test_analytics_reversed_range.py` | 4 | audited | 4→4 REFACTOR (explicit parameter ids); baseline/final 4 passed, related 7 passed; all four detected validation mutation; checks OK; commit `ef0e6177`; #1969.
| `tests/test_api_credential_issue_2285.py` | 8 | audited | 8→8 REFACTOR; baseline/final 8 passed, related 19 passed; rejection mutation detected; checks OK; commit `b5a46895`; #2285.
| `tests/test_approval_approve_reject_concurrency.py` | 1 | audited | 1 KEEP; local execution skipped (requires PostgreSQL + CHECK_DATABASE); workflow PostgreSQL job executes `-m database --full`; test Black/Ruff/Flake8 OK; no changes.
| `tests/test_approval_cancel_fail_closed_1728.py` | 4 | audited | 4→4 REFACTOR; baseline 4 passed, final + related 11 passed; no-rule mutation detected; checks OK; commit `84d690ef`; #1728.
| `tests/test_approval_cancel_posted_dispatch.py` | 1 | audited | 3→1; remove 2 structural/mock checks; replace sales debit note dispatch spy with real approval + GL/AR evidence. Baseline 3 passed; final 1 passed; related 6 passed; dispatch mutation detected; checks OK; commit `67fa4cfe`; #1642.
| `tests/test_approval_cancel_purchase_notes_1642.py` | 2 | audited |
| `tests/test_approval_count_scope.py` | 9 | audited |
| `tests/test_approval_engine_doctypes.py` | 2 | audited |
| `tests/test_approval_invalid_action_review.py` | 1 | audited |
| `tests/test_approval_matrix_any_rule_1701.py` | 2 | audited |
| `tests/test_approval_matrix_reference_validation.py` | 9 | audited |
| `tests/test_approval_matrix_render_state.py` | 1 | audited |
| `tests/test_approval_notes_prerequisites_1375.py` | 4 | audited |
| `tests/test_approval_reject_disabled.py` | 1 | audited |
| `tests/test_approval_reject_lock.py` | 2 | audited |
| `tests/test_approval_request_identity.py` | 5 | audited |
| `tests/test_approval_rule_precedence_2399.py` | 7 | audited |
| `tests/test_approval_workflow_preflight.py` | 16 | audited |
| `tests/test_ar_ap_application_concurrency.py` | 13 | audited |
| `tests/test_arap_aging_signed_credits_1585.py` | 18 | audited |
| `tests/test_arap_allocation_idempotency.py` | 5 | audited |
| `tests/test_arap_allocation_persisted_fingerprint.py` | 10 | audited |
| `tests/test_arap_credit_balance_and_subledger.py` | 9 | audited |
| `tests/test_arap_exchange_rate_guard.py` | 2 | audited |
| `tests/test_arap_gl_orphan_rows_1837.py` | 3 | audited |
| `tests/test_arap_historical_fx_1545.py` | 7 | audited | 7→7 REFACTOR; refuerza importes exactos de FX realizado, idempotencia y estado tras rechazos; recálculo AR/AP; checks OK; commit `85367856` (`Refs: 1545`). |
| `tests/test_arap_ledger_contract.py` | 2 | audited | 2→1; elimina prueba estructural de aliases privados; mantiene persistencia/recarga de importe firmado y moneda; checks OK; commit `bbd3609b` (`Refs: 1684`). |
| `tests/test_arap_open_item_identity.py` | 13 | audited | 13→12; conserva identidad elegida, fallback ledger por línea y rechazos sin mutar hermanos; elimina helper test redundante; mutation de filtro detectada; checks OK; commit `d36283d4` (`Refs: 1147`). |
| `tests/test_arap_open_items_document_no.py` | 3 | audited | 3→5: REPLACE helper privado por borrador real de diario (acepta ID/número y rechaza inexistente sin fila); conserva DTO y número nulo; mutación detectada; checks OK; commit `64ed911f` (`Refs: 1146`). |
| `tests/test_arap_reconciliation_enabled_validation.py` | 6 | audited | 6→6 REFACTOR a app por test: rechazos no persisten política parcial y `false` se verifica en respuesta y DB; mutation de coerción detectada; checks OK; commit `481edbdf` (`Refs: 2070`). |
| `tests/test_arap_synthetic_opening_books.py` | 14 | audited | 14→14; conserva GL/tasa del libro/tasa del documento y espejos AR/AP; fortalece ausencia de filas tras tres rechazos; cálculo independiente y mutation detectados; checks OK; commit `054f655a` (`Refs: 2118`). |
| `tests/test_article_account_company_filter.py` | 2 | audited | 2→0 REMOVE: ambas inspeccionaban texto/regex del template. El widget dinámico pasa en `npm test` (224) y 17 casos de edición protegen aislamiento de cuentas por compañía; commit `2876eb86` (`Refs: 1887`). |
| `tests/test_attachment_service.py` | 34 | audited | 34→33; REMOVE llamada-count test de helpers internos; conserva flujos de carga, integridad, autorización, auditoría y rollback; mutación de integridad detectada; relacionado 38 passed; lint disponible OK; commit `fd18e354`. |
| `tests/test_attachment_storage_cleanup.py` | 5 | audited | 5→5 KEEP; cinco fallos/recuperaciones distintos de storage; mutation de eventos resueltos detectada; pytest y lint disponible OK; sin cambios de prueba ni producto. |
| `tests/test_audit_action_labels_contract.py` | 2 | audited | 2→0 REMOVE: ambas assertions duplican el render traducido de cada acción en los dos locales que ya hace `test_audit_timeline_collapse.py`; mutation del label detectada por la prueba de timeline; checks relacionados OK; commit `ababb302` (`Refs: 1968`). |
| `tests/test_audit_chain_fail_closed.py` | 4 | audited | 4→4 KEEP; cubre ciclo con puntero viejo/ausente por escrituras ORM/Core y verifica rollback; mutación de raíz ausente detectada; relacionadas 8 passed; lint disponible OK, sin cambios. |
| `tests/test_audit_chain_hash_versions.py` | 4 | audited | 4→4 REFACTOR; agrega vectores SHA-256 canónicos independientes para v1/v2 y corrige referencia de issue errónea; mutación de omitir identidad v2 detectada; relacionadas 8 passed; lint disponible OK. |
| `tests/test_audit_query_date_validation.py` | 13 | audited | 13→13 REFACTOR; spy verifica cuatro fechas parseadas en compare-periods solapado; conserva rechazos ISO/rangos en handlers audit y query tools; mutation ValueError detectada; relacionadas 17 passed; checks OK; commit `fdde037a` (`Refs: 1969`). |
| `tests/test_audit_timeline_collapse.py` | 3 | audited | 3→2 MERGE: integra en el test de estado la ausencia de onclick que duplicaba el caso estructural; mantiene label-show/hide, aria y callbacks; mutation de asignación detectada; checks OK; commit `5680c433` (`Refs: 2154`). |
| `tests/test_auth_email_validation_dependency.py` | 12 | audited | 12→12 REFACTOR; conserva invalid/valid/opcional en 3 formularios + requerido/invalid recuperación; endpoint ahora exige formulario 200 y error visible; mutation Email detectada; relacionadas 15 passed; checks OK; `2546e6ce` (`Refs: 1948`). |
| `tests/test_auth_secret_storage.py` | 5 | audited | 5→5 REFACTOR: elimina checks de prefijo/longitud del digest; conserva ausencia del secreto raw, validación one-use y no-log; fallo de clave inestable ahora comprueba no persistencia; mutation raw reset detectada; relacionadas 10 pass/1 skip; checks OK; `2d7ce817` (`Refs: 1695`). |
| `tests/test_balance_confirmation_add_email_controls_1111.py` | 1 | audited | 1→1 REPLACE: sustituye inspección `toLowerCase()` por POST real de destinatario, captura llamada delegada al servicio real y comprueba normalización + snapshot persistido; mutation de normalización detectada; relacionadas 13 passed; checks OK; `751b069d` (`Refs: 1111`). |
| `tests/test_balance_confirmation_append_only.py` | 16 | audited | 16→16 KEEP; DB y servicio protegen snapshot/respuesta en ORM/Core/raw y modos desktop/cloud; mutation de rewrite de snapshot detectada; relacionadas 56 passed; checks OK, sin cambios (`Refs: 759`). |
| `tests/test_balance_confirmation_applied_notes_1547.py` | 7 | audited | 7→7 REFACTOR: usa API pública de cutoff en vez de helper privado; agrega saldo factura 800 en fallback legacy; recálculos independientes; mutation de relación omitida detectada; relacionadas 17 passed; checks OK (`Refs: 1547`). Cobertura de débito pendiente de criterio. |
| `tests/test_balance_confirmation_attempts.py` | 28 | audited | 28→28 REFACTOR: endpoints assert exact redirects, five-attempt rejection leaves invitation pending/unverified, long names exact 100-char prefixes, terminal concurrent responses require exactly one 200 + one 302; removed redundant direct private-claim assertion from expiry case; mutation cap 5→4 detected; related set 56 passed, 2 skipped; checks OK; `cb988251` (`Refs: 2186, 1839`). |
| `tests/test_balance_confirmation_attempts_postgresql.py` | 2 | audited | 2→2 KEEP; separate PostgreSQL schema isolation and MySQL scoped unique rows each assert exactly 5/10 concurrent claims plus public rejection after exhaustion; local baseline 2 skipped (SQLite, external DBs unavailable); database CI config explicitly runs PostgreSQL/MySQL markers; Black/Ruff/Flake8/mypy/pydocstyle OK; no test changes. |
| `tests/test_balance_confirmation_contact_scope.py` | 7 | audited | 7→7 REFACTOR: fija fecha de corte; rechazos de edición/alta verifican que no cambien contacto ni vínculo y no creen huérfanos; mutation quitando filtro de compañía filtró correo Beta y fue detectada; relacionadas 14 passed; checks OK; `56ea9327` (`Refs: 1777, 1998, 2128`). |
| `tests/test_balance_confirmation_delivery_concurrency.py` | 4 | audited | 4→2: REMOVE dos SQLite casos que duplicaban manualmente el UPDATE de respuesta; REPLACE dos casos PostgreSQL para ejecutar POST público `/respond` frente a expiración real, con barreras/eventos y assertions de estado/invitación; local final 2 skipped por SQLite; 44 relacionadas passed, 2 skipped; checks OK; `6a989492` (`Refs: 1702`). PostgreSQL CI requerido para ejecutar los dos casos. |
| `tests/test_balance_confirmation_delivery_failures.py` | 12 | audited | 12→12 REPLACE: el check directo del helper de claim ahora simula una respuesta terminal en el endpoint resend y exige que no haya correo ni rotación de invitaciones; mutation de ignorar claim detectada; relacionadas 44 passed, 2 skipped; checks OK; `f73d5c03` (`Refs: 1702`). |
| `tests/test_balance_confirmation_document_no.py` | 2 | audited | 2→1 MERGE/REPLACE: elimina llamada al helper privado e incorpora colisión controlada de IDs con prefijo ULID común en dos creaciones reales; verifica `CONF-{ID}` completo y no colisión; mutation de truncado de ID detectada; relacionadas 10 passed; checks OK; `49d0d02d` (`Refs: 1703`). |
| `tests/test_balance_confirmation_empty_snapshot.py` | 2 | audited | 2→2 REPLACE: helper privado y source inspection sustituidos por rutas de detalle reales para snapshot ausente y shape items/totals no confiable; mutation sin normalización causó UndefinedError y fue detectada; relacionadas 14 passed; checks OK; `5bd544c5` (`Refs: 2109`). |
| `tests/test_balance_confirmation_party_history_1112.py` | 1 | audited | 1→1 REFACTOR: el mismo tercero real (cliente/proveedor) tiene historiales separados; verifica ausencia del documento cruzado y href al detalle correcto; mutation quitando filtro party_type expuso el registro ajeno y falló; relacionadas 13 passed; checks OK; `c230840f` (`Refs: 1112`). |
| `tests/test_balance_confirmation_party_scope.py` | 5 | audited | 5→5; REFACTOR: cutoff fijo y comprobación de que el POST sin permiso de creación no persiste confirmaciones; los otros cuatro escenarios mantienen denegación RBAC, separación consulta/creación, aislamiento de PII extranjera/no asociada y acceso autorizado. Baseline 5 passed; final 5 passed; grupo relacionado 13 passed; mutación de permisos detectada; checks OK; `25b265c0`. |
| `tests/test_balance_confirmation_terminal_not_expired.py` | 4 | audited | 4→4 REFACTOR: establece confirmed/disputed mediante POST público con snapshot válido; comprueba respuesta, respondiente e invitación intactos tras abrir el enlace vencido; la expiración activa cierra también la invitación. Baseline 4 passed; final 4 passed; relacionadas 16 passed, 2 skips PostgreSQL; mutation de expiración terminal detectada; checks OK; `baab2d74`. |
| `tests/test_bank_account_company_ownership.py` | 13 | audited | 13→13 REFACTOR: pago destino e importación pasan por servicios/validador de fila; journal draft y posting de comprobante persistido ejercitan límites funcionales y verifican ausencia de borrador/GL. Baseline 13 passed; final 13 passed; relacionadas 37 passed; cuatro mutaciones de propiedad detectadas; checks OK; `06f2ebef`. |
| `tests/test_bank_account_currency_validation.py` | 2 | audited | 2→2 REFACTOR: prueba el formulario real; control determinístico desactiva la moneda después de cargar choices y exige rechazo sin cuenta persistida, mientras la moneda activa se guarda. Baseline 2 passed; final 2 passed; mutation de revalidación detectada; checks OK; `e18200b2`. |
| `tests/test_bank_account_duplicate_http.py` | 1 | audited | 1→1 KEEP, sin cambios: primera alta redirige; el duplicado devuelve error controlado y deja exactamente una fila de esa compañía/número. Baseline 1 passed; final 1 passed; mutation sin restricción única detectada; checks OK; sin commit de prueba. |
| `tests/test_bank_account_form_validation.py` | 13 | audited | 13→13 REFACTOR: elimina marcadores HTML exclusivos de TESTING, exige mensaje GL para cuenta de compañía ajena, y verifica valores exactos guardados en los controles positivos. Baseline 13 passed; final 13 passed; grupo de cuatro archivos bancarios 29 passed; mutación del máximo 150→151 detectada; checks OK; `27aebfd7`. |
| `tests/test_bank_account_list_company_pagination.py` | 1 | audited | 1→1 REFACTOR: busca por término compartido entre Cacao/Alpha, sigue enlace de página 2 y comprueba query params company/search y todos los resultados Cacao sin filas Alpha ni resultado ajeno al término. Baseline 1 passed; final 1 passed; mutation de filtro explícito detectada; checks OK; `d015ae2d`. |
| `tests/test_bank_account_reference_validation.py` | 15 | audited | 17→15: REFACTOR el rechazo por desactivación concurrente y dos discrepancias de moneda mediante el POST real; REFACTOR el submit para dos casos GL no contabilizables, con estado draft y cero GL. REMOVE los tres casos que llamaban directamente al validador privado de pago; la aceptación de GL hoja queda respaldada por flujos de pago existentes. 10 casos KEEP. Baseline 17 passed/16.28 s; final 15 passed/12.89 s; grupo de referencias/numeración/GL relacionado 19 passed. Tres mutaciones detectadas; checks OK; `5ecd587e`.
| `tests/test_bank_account_search_currency.py` | 1 | audited | 2→1: REFACTOR el caso HTTP `/api/search-select` para verificar `value`, etiqueta exacta y `currency` de la opción bancaria; REMOVE la prueba que solo buscaba cadenas en dos plantillas. Baseline 2 passed/7.59 s; final 1 passed/6.81 s; mutación que omite `currency` del JSON detectada; checks OK; `9cc81a37`.
| `tests/test_bank_auto_reconcile_cross_rule_ambiguity.py` | 3 | audited | 3→3 REFACTOR: alinea scores simulados con la regla (+60 importe dentro de tolerancia, +25 fecha exacta, +15 referencia coincidente), modela candidato asignable de 100 aunque el saldo objetivo sea 105, y no fija qué regla gana un empate. Baseline 3 passed/8.29 s; final 3 passed/10.66 s; relacionados 11 passed; mutaciones de ambigüedad, score y deduplicación detectadas; checks OK; `c2b51935`.
| `tests/test_bank_auto_reconcile_lock_concurrency.py` | 1 | audited | 1→1 REFACTOR: sincroniza explícitamente el inicio del worker y exige que la búsqueda no arranque antes de liberar el lock; el doble de conciliación acepta `actor_id` y candidato asignable es 100. Baseline 1 passed/8.45 s; final 1 passed/9.29 s; relacionados 13 passed; mutación de omisión del lock detectada por la assertion de carrera; checks OK; `f0c0f526`.
| `tests/test_bank_auto_reconcile_pending_approval_1503.py` | 1 | audited | 1→1 REFACTOR: valida el payload único enviado a revisión (compañía, fecha, fuente, destino e importe 100), mantiene transacción sin conciliar y cero registros aplicados; score simulado corregido a 85. Baseline 1 passed/8.16 s; final 1 passed/8.20 s; grupo de cuatro archivos 14 passed; mutación que reporta aprobación pendiente como aplicada detectada; checks OK; `a7ec0727`.
| `tests/test_bank_auto_reference_contains.py` | 9 | audited | 9→9: KEEP los 6 casos de ausencia/no coincidencia, casing válido y comodín literal; REFACTOR reglas global/sin filtro para afirmar resultado, asignación e item persistido; REFACTOR caso manual/automático para comparar candidato, estado exacto e importe; REFACTOR comodín para confirmar que no reconcilia ni escribe partidas. Baseline 9 passed/11.06 s; final 9 passed/13.00 s; relacionados 13 passed; mutaciones de casing, `%` y filtro manual detectadas; checks OK; `a127c2f4`.
| `tests/test_bank_balance_currency_1560.py` | 2 | audited | 2→2 KEEP sin cambios: ambas APIs conservan el saldo USD de cuenta separado del total KPI NIO. Baseline 2 passed/9.11 s; final 2 passed/8.73 s; dashboard/query relacionados 18 passed; mutar ambas lecturas para usar el débito base (360 como USD) fue detectado en cada prueba; checks OK; sin commit de test.
| `tests/test_bank_balance_summary_currency.py` | 1 | audited | 1→1 KEEP: compara el saldo final del resumen USD con importes de cuenta USD, incluida una revaluación que no mueve USD. Baseline 1 passed/7.74 s; final 1 passed/8.19 s; relacionados 7 passed; mutación que fuerza conversión de los importes base produjo 99.6164 USD y fue detectada; checks OK; sin commit de test.
| `tests/test_bank_difference_reconciliation_transition.py` | 1 | audited | 1→1 REFACTOR; elimina el conteo de llamada a helper y conserva el contrato de autorización de transición bajo `INTERNAL_CONTROLS_ENFORCE`, comprobando estado persistido. Baseline 1 passed/8.42 s; final 1 passed/8.49 s; mutación que elimina el contexto autorizado detectada; Black/Ruff/Flake8/mypy/pydocstyle OK; Pylint no instalado; commit `d8e2248a`. |
| `tests/test_bank_import_actor_1067.py` | 4 | audited | 5→4: MERGE los dos tamaños del test del adaptador, pues el adaptador no ejecuta el umbral del worker; conserva 100/101 en el test de propagación sync/async. REFACTOR el rechazo revocado para exigir mensaje de autorización exacto y cero partidas de conciliación de la transacción. Baseline 5 passed/11.01 s; final 4 passed/11.40 s; relacionados 24 passed, 1 skipped; mutaciones de actor omitido en adaptador y worker detectadas; Black/Ruff/Flake8/mypy/pydocstyle OK; Pylint no instalado; commit `3f5d2761`. |
| `tests/test_bank_internal_transfer_batch_reconcile_1303.py` | 3 | audited | 2→3: REFACTOR la conciliación bilateral en un lote para comprobar cuenta/leg, importe, moneda, dirección y vínculo al mismo pago; REFACTOR el rechazo por sobreasignación para comprobar error de dominio, rollback de la conciliación y transacciones abiertas; ADD conciliaciones consecutivas que verifican que el saldo previo de una pierna no consume el de la otra. Baseline 2 passed/9.01 s; final 3 passed/9.78 s; relacionados 7 passed; mutación que omite el filtro de asignaciones previas por cuenta detectada; Black/Ruff/Flake8/mypy/pydocstyle OK; Pylint no instalado; commit `69407375`. |
| `tests/test_bank_list_empty_state.py` | 1 | audited | 1→1 REFACTOR: retira fixture `app` no usada y comprueba HTTP 200 junto al mensaje de no coincidencias y ausencia de “Página 1 de 0”. Baseline 1 passed/8.30 s; final 1 passed/8.72 s; mutación que muestra paginación con total cero detectada; Black/Ruff/Flake8/mypy/pydocstyle OK; Pylint no instalado; commit `27bbbe92`. |
| `tests/test_bank_matching_real_candidates.py` | 10 | audited | 11→10: MERGE la prueba sintética de `_accumulate_exact_candidate` en el flujo de candidato real con cambio de saldo entre reglas; REFACTOR ese flujo para comprobar `ambiguous` y ningún efecto; REFACTOR los 3 casos de alcance para actualizar solo las reglas del escenario y comprobar cero partidas/vínculos; refuerza estados sin efecto en candidatos ambiguos/obsoletos. Baseline 11 passed/13.56 s; final 10 passed/12.92 s; grupo de matching 38 passed; mutaciones de importe discrepante y destino ambiguo detectadas; Black/Ruff/Flake8/mypy/pydocstyle OK; Pylint no instalado; commit `7fac2db8`. |
| `tests/test_bank_matching_rule_account_scope.py` | 6 | audited | 6→6 REFACTOR: agrega movimientos/pagos reales y afirma que la regla ligada a cuenta y la regla de compañía devuelven el candidato exacto esperado por cuenta; fortalece errores de dominio para cuenta incorrecta y compañía ajena. KEEP POST manual de cuenta fuera de scope e invalidación de cada fecha. Baseline 6 passed/9.92 s; final 6 passed/11.37 s; relacionados 35 passed; mutación que omite el límite de cuenta detectada; Black/Ruff/Flake8/mypy/pydocstyle OK; Pylint no instalado; commit `4ff6abf7`. |
| `tests/test_bank_matching_rule_days_tolerance_1832.py` | 4 | audited | 4→4 REFACTOR: reemplaza las cuatro llamadas a `_resolve_rule_tolerances` por búsquedas reales sin tolerancias explícitas; protege regla de 1 día, fallback de 7 inclusive, máximos entre reglas y exclusión de reglas inactivas/de otra cuenta/compañía. Baseline 4 passed/10.38 s; final 4 passed/9.85 s; relacionados 35 passed; mutación que inicializa siempre en 7 días detectada; Black/Ruff/Flake8/mypy/pydocstyle OK; Pylint no instalado; commit `53f6c276`. |
| `tests/test_bank_matching_rule_tolerances.py` | 15 | audited | 15→15 REFACTOR: cambia validaciones privadas por creación HTTP y búsqueda pública de candidatos; exige mensaje y ausencia de persistencia en entradas inválidas, errores de dominio en reglas/argumentos inválidos y candidato real para límites válidos. Baseline 15 passed/9.66 s; final 15 passed/11.49 s; grupo relacionado 35 passed; mutación que permite días negativos detectada; Black/Ruff/Flake8/mypy/pydocstyle OK; Pylint no instalado; commit `e374e4d0`. |
| `tests/test_bank_movement_opening_balance.py` | 5 | audited | 5→5 KEEP: reporte real con depósitos bancarios importados; aperturas por moneda, fecha inclusiva, rango anterior y cruce de monedas tienen importes exactos independientes. Baseline 5 passed/10.10 s; final 5 passed; reportes bancarios relacionados 8 passed; mutación que incluye la fecha inicial en la apertura detectada; Black/Ruff/Flake8/mypy/pydocstyle OK; Pylint no instalado; sin cambios de prueba ni producto. |
| `tests/test_bank_note_gl_account_validation.py` | 6 | audited | 6→6: KEEP rechazos de cuenta GL inactiva, deshabilitada y agrupadora con ausencia de pagos/GL; borrador válido sin asiento; revalidación de cuenta que se inactiva; fallback de gasto por defecto no operativo con rollback. REFACTOR el último para exigir su mensaje de dominio exacto, distinto al de una cuenta explícita. Baseline 6 passed/12.79 s; final con validaciones de cuentas y referencias bancarias 26 passed; mutación que omite condición de cuenta hoja detectada; Black/Ruff/Flake8/mypy/pydocstyle OK; Pylint no instalado; commit `e9d7d5db`. |
| `tests/test_bank_numbering_conflict_feedback.py` | 12 | audited | 12→12 KEEP: ejercita la ruta 409 y su JSON, el template seguro de recuperación, 8 respuestas adversas (409/400/500/HTML/JSON malformado/mensaje hostil/red), éxito y recarga explícita; preserva edición, CSRF y datos locales. Baseline 12 passed/12 JWT warnings/16.23 s; final 12 passed/12 warnings/18.55 s; grupo de numbering 35 passed/21 warnings; mutación que elimina estado 409 detectada en 4 escenarios; Black/Ruff/Flake8/mypy/pydocstyle OK; Pylint no instalado; sin cambios de prueba/producto. |
| `tests/test_bank_numbering_csrf.py` | CTM/RBAC: configuración de numeración bancaria, CSRF y unicidad | 11 | 5 | 6 | 0 | 0 | 0 | 0 | 11 | audited | 11 passed antes y después; 24 relacionados passed; atomicidad detectó mutación de commit parcial (4 fallos), CSRF detectó omisión del header; Black/Ruff/Flake8/mypy/pydocstyle OK; commit `a8989dd2`. |
| `tests/test_bank_numbering_inactive_references.py` | CTM: chequera predeterminada en alta de cuenta bancaria | 3 | 0 | 3 | 0 | 0 | 0 | 0 | 3 | audited | 3 passed antes y después; grupo de referencias y formularios bancarios 51 passed; mutaciones de vigencia y compañía detectadas; Black/Ruff/Flake8/mypy/pydocstyle OK; commit `6982de51`. |
| `tests/test_bank_payment_naming_series_1808.py` | CTM: series de numeración por tipo de pago y selectores UI | 9 | 4 | 5 | 0 | 0 | 0 | 0 | 9 | audited | 9 passed antes y después; cinco tipos prueban el identificador final frente a una serie alternativa; grupo de formularios/numeración 51 passed; mutación que acepta el default legado produjo cinco fallos; checks OK; commit `369031b7`. |
| `tests/test_bank_reconciliation_company.py` | CTM/RBAC: conciliación bancaria y alcance por compañía | 5 | 4 | 1 | 0 | 0 | 0 | 2 | 7 | audited | Baseline 5 passed; final 7 passed; relacionados 27 passed; mutaciones de filtro GET y guarda POST detectadas; Black/Ruff/Flake8/mypy/pydocstyle OK; commit `2704b980`. |
| `tests/test_bank_reconciliation_internal_transfer_multicurrency.py` | CTM/multimoneda: conciliación de ambas piernas USD→EUR | 3 | 1 | 2 | 0 | 0 | 0 | 0 | 3 | audited | 3 passed antes y después; relacionados 23 passed; mutaciones de moneda EUR destino y monto USD origen detectadas; Black/Ruff/Flake8/mypy/pydocstyle OK; commit `67782b94`. |
| `tests/test_bank_reconciliation_interperiod_reversal_1502.py` | CTM/R2R: elegibilidad de reversas en conciliación bancaria | 1 | 0 | 1 | 0 | 0 | 0 | 0 | 1 | audited | Baseline/final 1 passed; relacionados 23 passed; mutación que permite candidatas anuladas detectada; Black/Ruff/Flake8/mypy/pydocstyle OK; commit `c1a864ec`. |
| `tests/test_bank_reconciliation_report_type_1252.py` | R2R/CTM: reporte de conciliaciones por tipo | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 1 | audited | Baseline/final 1 passed; reporte multiempresa relacionado 2 passed; mutación sin filtro `recon_type` detectada; Black/Ruff/Flake8/mypy/pydocstyle OK; sin cambios, sin commit. |
| `tests/test_bank_selector_clear_sync.py` | CTM/UI: limpieza de selectores bancarios y campos derivados | 7 | 6 | 0 | 0 | 1 | 0 | 0 | 6 | audited | Baseline 7 passed; final 6 passed (9.18 s); relacionados 11 passed; mutación desconectando `onClear` detectada; Black/Ruff/Flake8/mypy/pydocstyle OK; commit `35aafc57`. |
| `tests/test_bank_statement_adapter_fingerprint.py` | Importaciones/CTM: huella y persistencia idempotente de extractos | 4 | 0 | 4 | 0 | 0 | 0 | 0 | 4 | audited | Baseline 4 passed; final 4 passed; relacionados 14 passed, 1 omitido; mutaciones de requisito de huella y discriminadores detectadas; Black/Ruff/Flake8/mypy/pydocstyle OK; commit `75c913b0`. |
| `tests/test_bank_statement_ambiguous_dates_1471.py` (eliminado) | Importaciones/CTM: rechazo de fechas ambiguas de extractos | 4 | 0 | 0 | 0 | 4 | 0 | 0 | 0 | audited | Baseline 4 passed; reemplazo/contratos relacionados 28 passed; mutación que elimina rechazo de ambigüedad detectada en #1506; duplicidad funcional; commit `2a7cdcea`. |
| `tests/test_bank_statement_ambiguous_dates_1506.py` | Importaciones: ambigüedad DD/MM-MM/DD y error de fila | 7 | 6 | 1 | 0 | 0 | 0 | 0 | 7 | audited | Baseline/final 7 passed; relacionados 40 passed; mutaciones de parser ambiguo y error de adaptador detectadas; Black/Ruff/Flake8/mypy/pydocstyle OK; commit `3344d422`. |
| `tests/test_bank_statement_amount_normalization.py` | Importaciones/CTM: normalización y rechazo de importes bancarios ambiguos | 17 | 0 | 16 | 0 | 1 | 0 | 0 | 16 | audited | Baseline 17 passed; final 16 passed; relacionados 45 passed; mutaciones de importe europeo y agrupación irregular detectadas; Black/Ruff/Flake8/mypy/pydocstyle OK; commit `6998b3f4`. |
| `tests/test_bank_statement_batch_dedup_1507.py` | Importaciones/CTM: duplicado con referencia y escala Decimal equivalente | 2 | 0 | 1 | 0 | 1 | 0 | 0 | 1 | audited | Baseline 2 passed; final 1 passed; relacionados 9 passed, 1 omitido; mutación de aceptación de duplicados detectada; Black/Ruff/Flake8/mypy/pydocstyle OK; commit `c080101a`. |
| `tests/test_bank_statement_error_i18n.py` | Importaciones/CTM: traducción de errores visibles de extracto | 12 | 11 | 1 | 0 | 0 | 0 | 0 | 12 | audited | Baseline 12 passed; final 12 passed; relacionados 52 passed; mutación de traducción del detalle detectada; Black/Ruff/Flake8/mypy/pydocstyle OK; commit `eda124c3`. |
| `tests/test_bank_statement_import_concurrency.py` | Importaciones/CTM: duplicado concurrente de movimiento bancario | 1 | 0 | 1 | 0 | 0 | 0 | 0 | 1 | audited | Baseline/final local 1 omitido por SQLite; relacionado 7 passed, 2 omitidos; sincronización confirma segundo worker iniciado y verifica rechazo/una fila; CI base run `46979502548` pasó engines SQLite/MySQL/PostgreSQL; mutación local no disponible; Black/Ruff/Flake8/mypy/pydocstyle OK; commit `aaa93a07`. |
| `tests/test_bank_statement_import_legacy_redirect.py` | CTM/Importaciones: tablero y asistente compartido de importación | 3 | 0 | 1 | 0 | 2 | 0 | 0 | 1 | audited | Baseline 3 passed; final/grupo 16 passed; mutaciones de enlace y opción del asistente detectadas; Black/Ruff/Flake8/mypy/pydocstyle OK; commit `638feebc`. |
| `tests/test_bank_statement_inactive_account_1538.py` | Importaciones/CTM: rechazo y revalidación de cuenta bancaria inactiva | 2 | 1 | 1 | 0 | 0 | 0 | 0 | 2 | audited | Baseline 2 passed; final 2 passed; relacionados 19 passed; mutaciones de validación/persistencia detectadas; Black/Ruff/Flake8/mypy/pydocstyle OK; commit `22af87e5`. |
| `tests/test_bank_statement_negative_amounts_1505.py` | Importaciones/CTM: rechazo atómico de montos bancarios negativos | 4 | 2 | 1 | 0 | 0 | 1 | 0 | 4 | audited | Baseline 4 passed; final 4 passed; archivos relacionados 53 passed, 1 omitido; mutación de la validación negativa detectada; Black/Ruff/Flake8/mypy/pydocstyle OK; commit `e006e891`. |
| `tests/test_bank_statement_no_ref_dedup_1510.py` (eliminado) | Importaciones/CTM: permitir movimientos iguales sin referencia | 1 | 0 | 0 | 0 | 1 | 0 | 0 | 0 | audited | Baseline 1 passed; su contrato se consolidó en las pruebas de huella e identidad; mutación que quitó la procedencia detectada por `test_bank_statement_adapter_fingerprint.py`; commit `c9f6704f`. |
| `tests/test_bank_statement_precision_validation.py` | Importaciones/CTM: escala y rango monetario portable | 9 | 6 | 3 | 0 | 0 | 0 | 0 | 9 | audited | Baseline 9 passed; final 9 passed; relacionados 49 passed; mutaciones de límite inclusivo y máximo excedido detectadas; Black/Ruff/Flake8/mypy/pydocstyle OK; commit `f775f3b8`. |
| `tests/test_bank_transaction_cancellation_state.py` | CTM/R2R: cancelar pagos y recalcular conciliación bancaria | 4 | 0 | 4 | 0 | 0 | 0 | 0 | 4 | audited | Baseline 4 passed; final 4 passed; cancelación relacionada 5 passed; mutación de partidas no canceladas detectada; Black/Ruff/Flake8/mypy/pydocstyle OK; commit `231be1e5`. |
| `tests/test_bank_transaction_empty_state.py` | CTM/UI: estado vacío accesible del listado bancario | 2 | 1 | 1 | 0 | 0 | 0 | 0 | 2 | audited | Baseline 2 passed; final 2 passed; mutación de `role="status"` detectada; Black/Ruff/Flake8/mypy/pydocstyle OK; commit `7f68c657`. |
| `tests/test_bank_transaction_identity_uniqueness.py` | CTM/Importaciones: unicidad y traducción de conflictos de movimientos | 8 | 6 | 2 | 0 | 0 | 0 | 0 | 8 | audited | Baseline 7 passed, 1 omitido; final relacionado 16 passed, 2 omitidos; mutaciones de unicidad y clasificación de errores detectadas; Black/Ruff/Flake8/mypy/pydocstyle OK; commit `3c9c7b42`. |
| `tests/test_bank_transaction_no_reference_identity.py` (eliminado) | Importaciones/CTM: identidad de movimientos sin referencia | 4 | 0 | 0 | 4 | 0 | 0 | 0 | 0 | audited | Baseline 4 passed; consolidado en los contratos de huella e identidad única; mutación de procedencia detectada por la prueba superviviente; relacionados 21 passed, 1 omitido; commit `1300eb3f`. |
| `tests/test_bank_transaction_positive_side.py` | CTM: seleccionar el retiro positivo en conciliación | 2 | 1 | 1 | 0 | 0 | 0 | 0 | 2 | audited | Baseline 2 passed; final 2 passed; relacionados 13 passed; mutaciones de selección de retiro y valor de formulario detectadas; Black/Ruff/Flake8/mypy/pydocstyle OK; commit `ff861fd8`. |
| `tests/test_base_en_catalog_translation.py` | 2 | 1 | 1 | 0 | 0 | 0 | 0 | 2 | audited | Baseline 2 passed; final 2 passed; junto con clasificación de reportes 23 passed; mutación española detectada; Black/Ruff/Flake8/mypy/pydocstyle OK; commit `41822973`. |
| `tests/test_batch_item_ownership_1754.py` | 2 | 1 | 1 | 0 | 0 | 0 | 0 | 2 | audited | Baseline 2 passed; final 2 passed; relacionados 11 passed; mutación de propiedad detectada en validador y writer con origen válido; Black/Ruff/Flake8/mypy/pydocstyle OK; commit `46062456`. |
| `tests/test_book_detail_missing.py` | 2 | 2 | 0 | 0 | 0 | 0 | 2 | 4 | audited | Baseline 2 passed; 2 regresiones nuevas reprodujeron exposición Cloud antes del fix; final y relacionados 11 passed; suite global tras fix: 5.627 passed, 61 skipped; Black/Ruff/Flake8/mypy/pydocstyle/complexipy OK; commits `46c658a1` (test), `f8dee9ed` (fix). |
| `tests/test_book_edit_mapping_guard_1775.py` | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 1 | audited | Baseline/final 1 passed; mutación al omitir reglas activas hizo fallar la edición (302 en vez de rechazo con mensaje); Black/Ruff/Flake8/mypy/pydocstyle OK; sin cambios ni commit. Refs: 1775. |
| `tests/test_bootstrap_incomplete_contract.py` | 5 | 3 | 2 | 0 | 0 | 0 | 0 | 5 | audited | Baseline 5 passed; final con contrato de esquema 16 passed; mutación de usuario-completitud falla 4 casos; Black/Ruff/Flake8/mypy/pydocstyle OK; commit `aadf1d16`. Refs: 1848. |
| `tests/test_breadcrumb_accessible_name.py` | UI/accesibilidad: nombre del landmark breadcrumb bancario | 1 | 0 | 1 | 0 | 0 | 0 | 0 | 1 | audited | Baseline 1 passed; final 1 passed; parser HTML verifica el nombre accesible en la navegación que contiene la lista breadcrumb sin depender del formato de atributos; mutación a `breadcrumb` detectada; Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado en `.venv`; sin cambios al producto. Refs: 2027. |
| `tests/test_budget_action_permissions.py` | R2R/RBAC: acciones segregadas del ciclo de vida de presupuestos | 13 | 7 | 6 | 0 | 0 | 0 | 0 | 13 | audited | Baseline/final 13 passed; rechazo del lector ahora confirma presupuesto y líneas intactos; importación autorizada verifica cuenta, centro, período y NIO 250.00 del CSV (cálculo directo: una línea de 250.00); eliminada aserción redundante `!= 403`; mutación del mapeo `importar`→`crear` detectada por el importador sin `crear`; Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado en `.venv`; producto sin cambios. Refs: 1781. |
| `tests/test_budget_control_i18n.py` | R2R/i18n: traducción de la acción por compañía | 1 | 0 | 1 | 0 | 0 | 0 | 0 | 1 | audited | Baseline/final 1 passed; ahora lee la acción en la fila de la compañía, sin depender de clases HTML ni aceptar una traducción encontrada en otro componente; mutación `Bloquear`→`block` detectada; Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado en `.venv`; helpers restauran módulo y configuración previos; producto sin cambios. Refs: 1963. |
| `tests/test_budget_fiscal_year_doctype.py` | R2R/API: contrato do selector de año fiscal y alcance por compañía | 4 | 1 | 2 | 0 | 1 | 0 | 0 | 3 | audited | Baseline 4 passed; final 3 passed; HTML parser asocia el nombre de campo `fiscal_year_id` con su doctype público, API afirma `doctype` y años por compañía en resultados estructurados; quitada comprobación redundante de “tipo registrado” que el test de aislamiento ya prueba con resultados reales; removidos checks de placeholder/Jinja ajenos al contrato; mutación de doctype detectada; Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado; año Beta con UUID y cleanup aislado; producto sin cambios. Refs: 1977. |
| `tests/test_budget_header_update_1490.py` | R2R: edición del encabezado estructural de presupuesto | 2 | 1 | 1 | 0 | 0 | 0 | 2 | 4 | audited | Baseline 2 passed; final parametrizado 4 passed; compañía, libro y año fiscal se cambian por separado con valores válidos y cada rechazo confirma encabezado íntegro; mutación que quitó la guarda de `ledger_id` detectada; sin cálculos; Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado; producto sin cambios. Refs: 1490. |
| `tests/test_budget_import_empty_and_bom.py` | R2R/importaciones: rechazo atómico de CSV y normalización BOM | 6 | 1 | 4 | 0 | 1 | 0 | 0 | 5 | audited | Baseline 6 passed; final 5 passed; quitado test del parser privado redundante con importación validada; aceptación BOM verifica staging cuenta/centro/período e importe Decimal 10.00; rechazos consultan lotes por presupuesto y el archivo sin encabezado exige columna desconocida (el fixture previo era solo una línea y realmente significaba encabezado sin filas); mutación UTF-8 sin `-sig` detectada; Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado; cleanup por IDs del escenario, sin cambios de producto. Refs: 1626/1627/1489. |
| `tests/test_budget_report_approved_only.py` | R2R/reportes: Real vs Presupuesto, filtros y aprobación | 11 | 7 | 4 | 0 | 0 | 0 | 0 | 11 | audited | Baseline/final 11 passed; assertions de servicio y HTML ahora verifican filas/totales concretos. Recalculo independiente: draft sin filas; aprobado presupuesto 1.200, actual 0, variación -1.200 y -100%; cuenta 4101: presupuesto/crédito real 100, variación 0; períodos: desde mayo 1.200+200=1.400, hasta mayo 100+1.200=1.300. Límites inexistente/otra compañía/otro FY/rango invertido se mantienen. Mutación que elimina filtro de estado hace fallar draft; Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado; producto sin cambios. Refs: 1785. |
| `tests/test_budget_variance_dimensions_1783.py` | R2R/reportes: variación presupuestaria, saldo normal y dimensiones | 5 | 3 | 2 | 0 | 0 | 0 | 0 | 5 | audited | Baseline/final 5 passed; ejecución real ahora se vincula a la línea de presupuesto por importe, variación y utilización; sin dimensión suma ambas unidades/proyectos. Recalculo: unidad A 100/200=50%, var=-100; B 900/800=112,5%, var=100; totales real/presupuesto 1.000 y var=0. Ingreso con crédito 80 sobre presupuesto 100: saldo normal +80, variación -20 y utilización 80%. Mutaciones que omiten filtro de unidad y tratan ingresos como debit-positive detectadas; Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado; GL fixture restaurada por worker; producto sin cambios. Refs: 1783. |
| `tests/test_cache_user_isolation.py` | Cloud/RBAC: aislamiento de resultados Redis por usuario | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 1 | audited | Baseline y validación local 1 skipped por `CACHE_TYPE` no Redis/URL ausente; skip condicionado al entorno y documentado por marker. El workflow `databases.yml` crea Redis y ejecuta `pytest -m cache`; test conserva wrapper real, usa backend de búsqueda controlado y verifica miss por usuario + hit repetido del mismo usuario. No fue posible ejecutar localmente la mutación por falta de Redis; no se altera test, código, configuración ni xdist. Cálculos: no aplica. Sin commit de prueba. |
| `tests/test_cancel_closed_sales_order.py` | O2C/I2F: rechazo de cancelación HTTP de orden cerrada | 3 | 0 | 1 | 2 | 0 | 0 | 0 | 1 | audited | Baseline 3 passed; final 1 passed por cliente HTTP; estado persisted permanece `(docstatus=1, status=closed)`; mutación que quitó la guarda `status == closed` respondió 302 y la prueba falló. Dos pruebas que invocaban helpers privados se consolidaron con las protecciones de idempotencia y concurrencia más completas de `test_sales_order_closed_cancel_reservation.py`; relacionados 5 passed. Sin cálculos; Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado; producto sin cambios. Refs: 1820. |
| `tests/test_cancel_purchase_invoice_own_landed_cost.py` | S2P/I2F/R2R: anular factura con su propio impuesto capitalizado | 1 | 0 | 1 | 0 | 0 | 0 | 0 | 1 | audited | Baseline/final 1 passed; quitada consulta redundante a dependencias internas: `cancel_document` exitoso más evidencia de reversión cubren la no-autodependencia. Cálculo independiente NIO: base 100 × 10%=10, total110; allocation/capa +10, bin 1.000→1.010→1.000, capa original y allocation append-only, una contracapa -10. Mutación que invirtió el signo de reversión detectada; Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado; producto sin cambios. Refs: 1210/1739. |
| `tests/test_cancellation_blocks_bank_reconciled_gl.py` | CTM/R2R: bloqueo de anulación GL conciliado y conciliación cancelada | 3 | 1 | 1 | 0 | 1 | 0 | 0 | 2 | audited | Baseline 3 passed; final 2 passed; partida activa bloquea cancelación y conserva item/banco/GL sin reversos; partida cancelada permite el flujo público `cancel_submitted_journal`, mantiene saldo bancario pendiente 100 y produce reversas append-only balanceadas (1101 crédito 100, 4101 débito 100). El helper ya no se prueba por separado. Setup relaciona depósito 100 con el débito de caja 100, no con una línea GL arbitraria. Mutación que cuenta estado `cancelled` como activo detectada; Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado; sin modificaciones de producto. Refs: 1316. |
| `tests/test_cancellation_reverted_stock_consumption.py` | O2C/I2F: guardas de cancelación frente a consumos activos o no resolubles | 2 | 0 | 1 | 0 | 0 | 1 | 0 | 2 | audited | Baseline 2 passed; final 2 passed; relacionados `test_stock_entry_cancel_batch_negative_1876.py` + archivo: 12 passed. Se sustituyó la inspección de dependencias privadas por intentos de cancelación públicos: consumo activo bloquea sin efectos; al anularlo se permite cancelar el origen; una capa consumida con voucher desconocido/inexistente también bloquea. Recalculo: ingreso 5×NIO 10=NIO 50; salida 2×10=NIO 20; reversas append-only exactas de cantidades ±2 y ±5, saldo restaurado. Mutación que ignora consumidores no resolubles detectada. Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado; sin cambios productivos. |
| `tests/test_carrying_value_cancelled_payment.py` | O2C/R2R: valor en libros de facturas tras pagos parciales y cancelación | 4 | 0 | 2 | 0 | 2 | 0 | 0 | 2 | audited | Baseline 4 passed; final 2 passed. Se conservaron el cálculo con pago parcial y el ciclo real factura/pago/cancelación; se retiraron dos setups manuales que duplicaban el estado final del flujo real y mutaban la relación directamente. El flujo ahora comprueba saldos AR y valor en libros (100−40=60; tras cancelar, 100), relación revertida, referencia persistida y reversas GL emparejadas por cuenta con debe/haber intercambiados. La mutación de quitar el filtro GL `is_reversal` sobrevivió al caso real porque el contrato ya excluye el pago cancelado por su relación revertida/estado; no se presenta como detectada. Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado; sin cambio productivo. Refs: 1310. |
| `tests/test_cash_action_visibility.py` | CTM/RBAC: acciones visibles según permisos efectivos del rol | 2 | 1 | 1 | 0 | 0 | 0 | 0 | 2 | audited | Baseline/final 2 passed; junto con `test_cash_action_visibility_company_scope.py`: 11 passed. El caso de lector ahora confirma que banco, fondo, vale y gasto sembrados siguen visibles antes de afirmar que faltan los controles de escritura; el caso administrador conserva acciones. Mutación que quitó el permiso `anular` del guard de gasto hizo fallar la prueba de lector. Sin cálculos; datos en SQLite en memoria, fixture por caso, xdist. Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado; producto sin cambios. Refs: 1981. |
| `tests/test_cash_action_visibility_company_scope.py` | CTM/RBAC: aislamiento de registros y acciones de caja por compañía/modo | 9 | 9 | 0 | 0 | 0 | 0 | 0 | 9 | audited | Baseline/final 9 passed; en grupo con `test_cash_action_visibility.py`: 11 passed. Se mantienen los nueve contratos distintos: usuario sin UCA, usuario solo Alfa, admin Cloud con UCA parcial, admin Cloud sin UCA, rechazos de acciones Beta sin mutación, admin Desktop global, anónimo, alta Beta rechazada en GET/POST sin persistencia y alta Alfa positiva. Mutación que dio alcance global a administradores Cloud filtró vale Beta y falló. Datos identificadores por UUID y DB en memoria por fixture; sin cálculos. Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado; archivo sin cambios de prueba ni commit propio. Refs: 2303. |
| `tests/test_cash_bank_company_scope.py` | CTM/RBAC: alta de bancos, listado de movimientos, compañía y conciliación | 9 | 8 | 1 | 0 | 0 | 0 | 0 | 9 | audited | Baseline/final 9 passed; grupo con aislamientos/visibilidad de caja: 20 passed. Se conserva rechazo/alta de bancos, filtrado por cuenta propietaria, permiso de consulta, scope Cloud admin y aislamiento del endpoint de conciliación. El filtro positivo ahora concede UCA de Alfa y Beta, confirma ambas en el listado base y comprueba que `?company=Alfa` devuelve solo Alfa; antes el caso autorizaba únicamente Alfa y pasaba aunque se ignorara el filtro. Rechazos de conciliación ahora verifican que Alpha sigue sin conciliar y Beta mantiene su estado previo. Mutación que omitía el filtro explícito de cuenta hizo fallar el caso positivo. Sin cálculos; DB en memoria por fixture, xdist. Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado; producto sin cambios. Refs: 1526/1527/1320/2303. |
| `tests/test_cash_decimal_boundary_routes.py` | CTM: rechazo de importes inválidos en conciliación bancaria y alta de caja | 6 | 0 | 6 | 0 | 0 | 0 | 0 | 6 | audited | Baseline/final 6 passed; con `test_cash_decimal_validation_cluster.py`: 13 passed. Los POST de conciliación ahora verifican redirect a conciliación, mensaje esperado (“número válido” para `abc`, “número finito” para `NaN`/`Infinity`) y que la transacción siga sin conciliar; la limpieza de filas de escenario ocurre en `finally`. El alta exige además el mensaje de campo correcto y que no persista el fondo. Recalculo: no se realizan operaciones monetarias con entradas inválidas. Mutación retirando el rechazo de no-finitos hizo fallar ambos endpoints para NaN (`InvalidOperation`/500 y ausencia del error controlado). Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado; sin cambios productivos. Refs: 1972/1984. |
| `tests/test_cash_decimal_validation_cluster.py` (eliminado) | CTM: coerción de campo y altas inválidas de caja chica | 7 | 0 | 0 | 0 | 7 | 0 | 0 | 0 | audited | Baseline 7 passed; eliminado tras confirmar equivalencia con `test_decimal_input_coercion.py` (rechazo de entradas no numéricas/no finitas y precisión) y rutas de `test_cash_decimal_boundary_routes.py` (alta real `abc`/NaN/Infinity con error visible y sin persistencia). La conversión finita del wrapper era un passthrough de `request.form` cubierto por validaciones equivalentes en formularios de compras/ventas y precisión bancaria. Sustitutos relacionados: 81 passed; mutación del rechazo de no-finitos falla en ambas rutas. Se retiran 7 casos sin reducir protección funcional independiente. Black/Ruff/Flake8/mypy/pydocstyle OK en cinco archivos relacionados; pylint no instalado; sin cambio de producto. Refs: 1972/1984. |
| `tests/test_cash_flow_config_permission.py` | R2R/RBAC: permisos de configuración y edición de clasificación NIC 7 | 6 | 5 | 1 | 0 | 0 | 0 | 0 | 6 | audited | Baseline/final 6 passed; junto con `test_cash_flow_mapping_permission.py`: 12 passed. Los seis contratos distinguen configurar/consultar de editar, control positivo, falta de configurar, lector, POST vacío y payload incompleto. Se reemplazó la assertion permisiva del overview (`operating` o vacío, primera fila) por búsqueda de la cuenta del escenario, sección exacta `operating` y `mapped_count == 1`. Mutación que autorizaba POST con solo `consultar` dio 302 en vez de 403 y fue detectada. Sin cálculos contables; mapping NIC 7 de cuentas. Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado; sin cambios de producto. Refs: 1852/1789. |
| `tests/test_cash_flow_mapping_permission.py` | R2R: persistencia parcial y aislamiento del mapeo de flujo de efectivo | 6 | 2 | 2 | 0 | 2 | 0 | 0 | 4 | audited | Baseline 6 passed; final 4 passed; con `test_cash_flow_config_permission.py`: 10 passed. Se retiraron el caso de lector sin configuración (cubierto por el caso más fuerte configurar+consultar sin editar) y POST vacío duplicado. El alta positiva ahora verifica ambas cuentas (operating/financing); el POST parcial exige mensaje de rechazo y conserva el mapeo anterior; se eliminó de la fixture el usuario lector que ya no tenía uso. Se conservan el contrato de servicio que actualiza solo overrides y el rechazo de cuenta extranjera, ahora con error de compañía específico. Mutación que omitió la validación del conjunto completo no produjo flash esperado y fue detectada. Sin cálculos financieros. Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado; sin cambios de producto. Refs: 1789. |
| `tests/test_cash_flow_opening_unmapped_1250.py` | R2R/reportes: cuentas con saldos de apertura sin mapear en EFE | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 2 | audited | Baseline/final 2 passed; con pruebas NIC 7 relacionadas: 7 passed. KEEP ambos casos: (1) apertura debe 100 NIO en abril, cero actividad en mayo, cuenta bancaria sin mapeo continúa pendiente; (2) apertura +100 y crédito de ventana −100 producen saldo de cierre 0, pero la cuenta sigue pendiente porque sí tuvo movimiento en la ventana (#2413). Cuenta de caja mapeada permite `has_cash_accounts=True`. Mutación que omite filas de apertura hizo fallar el primer caso. Recalculo independiente: 100−100=0 para el segundo escenario; no se cambian los importes de GL. Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado; archivo no requiere cambios ni commit propio. Refs: 1250/2413. |
| `tests/test_cash_flow_pl_mapping_1249.py` | R2R/reportes: cuentas de resultados, mapeo EFE y utilidad NIC 7 | 5 | 2 | 2 | 0 | 1 | 0 | 0 | 4 | audited | Baseline 5 passed; final 4 passed; grupo de configuración/mapeo/apertura EFE: 16 passed. Se eliminó la prueba aislada redundante de `suggest_section`; el overview comprueba sugerencia nula para ingreso y gasto. La utilidad ahora se verifica por `get_cash_flow_statement` (API de reporte), con cash account explícitamente mapeada; no se inspecciona el helper privado. Recalculo independiente NIO: ingreso crédito 150 − gasto débito 40 = utilidad 110; efectivo débito 110, cambio neto 110 y diferencia del EFE 0. Mutación que invirtió el signo del ingreso dio net_profit −190 y fue detectada. Se mantienen rechazo de mapeos P&L no efectivos, filtro de mapeo legacy y clasificación de balance. Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado; sin cambios de producto. Refs: 1249. |
| `tests/test_cash_forecast_canonical_invoice_balance.py` | CTM/O2C/S2P: saldos AR/AP canónicos y fechas de vencimiento en pronóstico | 3 | 2 | 1 | 0 | 0 | 0 | 0 | 3 | audited | Baseline/final 3 passed; grupo completo de pronósticos (`test_cash_forecast_*.py` + import CTM): 44 passed. El caso de saldo dejó de mockear `compute_outstanding_amount`: crea factura con cache 900 y evento AR `opening` de 25, y verifica que el helper derive 25/25 en NIO. Cálculo independiente: ledger de apertura 25 es fuente del saldo; moneda transaccional=funcional, tasa 1, base25. Se mantiene propagación de OperationalError al faltar la fuente relacional canónica y el caso de vencimientos de términos: factura AR 100 con NET-60 desde 01-jul vence 30-ago; AP80 NET-30 desde 05-jul vence 04-ago; julio proyecta0/0, agosto100/80. Mutación que sustituyó el ledger por cache 900 fue detectada. Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado; sin cambios productivos. |
| `tests/test_cash_forecast_company_years.py` | CTM/RBAC: opciones de año fiscal filtradas por compañía en el alta | 1 | 0 | 1 | 0 | 0 | 0 | 0 | 1 | audited | Baseline/final 1 passed; conjunto completo de pronóstico (14 archivos): 44 passed. Se sustituyeron búsquedas de texto HTML genéricas por extracción de opciones del selector `fiscal_year_id`. Además, el fixture ahora borra la UCA Alpha solo si fue creada por este test; si ya existía, conserva el estado compartido del worker. Verifica que FY2026 solo aparece en cacao y el año Alpha generado solo en Alpha. Mutación que omitió `entity=company` expuso el año Alpha en el selector de cacao y fue detectada. Sin cálculos; año fiscal 2027. Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado; sin cambios de producto. Refs: 2016. |
| `tests/test_cash_forecast_compare_labels.py` | CTM/UI: etiquetas traducidas y valores del comparativo de pronósticos | 1 | 0 | 1 | 0 | 0 | 0 | 0 | 1 | audited | Baseline/final 1 passed; grupo completo de pronósticos: 44 passed. Se reemplazaron regex acopladas a orden/clases CSS por parser HTML que inspecciona texto visible y filas/celdas de la tabla. El test verifica etiquetas de estados en resumen y opciones, zonas traducidas en primera celda, ausencia de códigos internos y montos en NIO. Recalculo independiente: base100, comparado50, variación −50. Mutación que mostró `row.zone` crudo hizo fallar el test al renderizar “Current”. Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado; sin cambios de producto. Refs: 2037. |
| `tests/test_cash_forecast_comparison_calendar.py` | CTM: compatibilidad de calendarios al comparar pronósticos | 5 | 4 | 1 | 0 | 0 | 0 | 0 | 5 | audited | Baseline/final 5 passed; grupo de pronósticos: 44 passed. Se reemplazó regex sobre el `<select>` por parser HTML que extrae opciones del selector `compare_id`; conserva cuatro casos de calendario: mismo año/frecuencia requerido en servicio, período equivalente obligatorio, filtrado de opciones y rechazo de ID manipulado. Mutación que omitía periodicidad en opciones expuso pronóstico semanal al selector mensual y falló. Sin cálculo financiero material; los calendarios se comparan por año fiscal y frecuencia. Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado; sin cambios de producto. Refs: 1084/1257. |
| `tests/test_cash_forecast_fiscal_year_scope.py` | CTM: alcance de fechas de entradas manuales al año fiscal | 2 | 0 | 2 | 0 | 0 | 0 | 0 | 2 | audited | Baseline 2 passed; archivo final 2 passed; conjunto de pronósticos e importación CTM: 44 passed en xdist. Se conserva el rechazo al alta/edición fuera del año y la advertencia histórica; se verifica que el rechazo no persiste ni modifica la fecha original. Los escenarios limpian solo las filas del pronóstico propio en `finally`, evitando residuos compartidos entre casos/workers. Mutación que omitió el guard de rango detectada. Sin cálculos monetarios; fechas límite 2026-12-31 y 2027-01-01. Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado; sin cambios productivos. Refs: 2185. |
| `tests/test_cash_forecast_form_preserved.py` | CTM/UI: conservar datos del formulario al rechazar versión duplicada | 1 | 0 | 1 | 0 | 0 | 0 | 0 | 1 | audited | Baseline/final 1 passed; grupo de pronósticos e importación CTM: 44 passed. El rechazo ahora comprueba el mensaje de dominio, campos semánticos enviados (compañía, versión, año fiscal, periodicidad y descripción) y que solo permanece la versión anterior. HTMLParser reemplaza assertions dependientes de atributos/markup exactos. Cleanup por compañía/año/versión elimina también cualquier duplicado que deje una mutación. Mutación que suprimió el guard fue detectada; la restricción única evitó persistencia y produjo IntegrityError en vez del rechazo esperado. Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado; sin cambios productivos. Refs: 1951. |
| `tests/test_cash_forecast_functional_currency.py` | CTM/multimoneda: moneda funcional para el pronóstico de caja | 4 | 0 | 1 | 1 | 0 | 2 | 0 | 3 | audited | Baseline 4 passed; final 3 passed; grupo completo de pronósticos e importación CTM: 43 passed. Se reemplazó la verificación privada de resolución por matriz real con moneda funcional no-NIO: monto 125 en la misma moneda debe producir entrada y saldo proyectado 125, sin incompletitud. Los rechazos por moneda ausente/inactiva se verifican desde el servicio público; el test duplicado de moneda ausente se consolidó. Recalculo independiente 125 × tasa identidad 1 = 125. Mutación que forzó NIO produjo flujo 0 en vez de 125 y falló. Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado; sin cambios productivos. Refs: 1324. |
| `tests/test_cash_forecast_import_amount.py` | S2P/CTM: importación de proyecciones con montos positivos y rechazo atómico del lote | 13 | 0 | 12 | 0 | 1 | 0 | 0 | 12 | audited | Baseline 13 passed; final 12 passed; pruebas de importación de pronósticos relacionadas: 16 passed. Se retiró el segundo negativo textual `-100`, redundante con `-0.01`; quedan cero, decimal negativo, negativos numéricos int/float y signo con espacio. Assertions exigen mensaje de monto positivo en validación, construcción, persistencia y errores de fila; el lote inválido conserva cero entradas. Mutación de `_finite_amount(positive=True)` produjo 11 fallos; retirar guard de persistencia hizo fallar el caso dedicado. No hay cálculo de conversión; regla validada: importe estrictamente mayor que cero. Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado; sin cambios productivos. Refs: 1050. |
| `tests/test_cash_forecast_import_status.py` | CTM/importaciones: validación de estado del pronóstico y transición antes de persistir | 3 | 0 | 3 | 0 | 0 | 0 | 0 | 3 | audited | Baseline/final 3 passed; grupo de importación de pronósticos y CTM: 16 passed. El escenario TOCTOU construye la fila mientras el pronóstico está Draft, cambia su estado a Approved antes de persistir y confirma el error de dominio y ausencia total de entradas; se conserva el rechazo por estado en validación y por fecha fuera del año fiscal. Mutación eliminando el guard de persistencia hizo fallar el escenario de transición. Sin cálculo de saldo; NIO150 solo es evidencia de la fila que se bloquea. Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado; sin cambios productivos. Refs: 1049/2185. |
| `tests/test_cash_forecast_incomplete_metadata.py` | CTM/multimoneda: metadatos y exclusión de proyecciones sin tasa de cambio | 3 | 0 | 3 | 0 | 0 | 0 | 0 | 3 | audited | Baseline/final 3 passed; suite completa de pronóstico e importación CTM relacionada: 42 passed. Se conserva error legible para factura sin FX (importe/moneda/fecha), conversión completa con tasa y reporte detallado de entrada manual EUR incompleta. Fixture alinea base de factura: 100 USD × 36 NIO/USD = 3.600 NIO; si falta tasa, base ausente. Entrada manual 50 EUR sin tasa se excluye y reporta íntegramente. Mutación que invirtió multiplicación por división generó 2.777… en vez de 3.600 y falló. Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado; sin cambios productivos. Refs: 1325. |
| `tests/test_cash_forecast_interperiod_reversals.py` | CTM/R2R: impacto mensual de anulaciones y reversiones en caja | 1 | 0 | 1 | 0 | 0 | 0 | 0 | 1 | audited | Baseline/final 1 passed; grupo de pronóstico, GL y conciliación de reversas: 47 passed. Se reemplazaron llamadas a helpers privados por filas mensuales del servicio público. Fixture corregida a partida doble: originales de ambos asientos cancelados, cada reversa ligada a la línea de su misma cuenta y reversa con voucher propio. Independiente: débito caja100 en mayo; reversa crédito100 en junio; pareja de cancelación y reversa en mayo por40 tiene efecto cero. Resultado mensual: mayo +100 y balance acumulado junio 0. Mutación que excluyó originales con reversa posterior hizo fallar el saldo de mayo. Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado; sin cambios productivos. |
| `tests/test_cash_forecast_link_permission.py` | CTM/RBAC/UI: enlaces y rutas de pronóstico requieren consulta | 2 | 0 | 2 | 0 | 0 | 0 | 0 | 2 | audited | Baseline/final 2 passed; junto con visibilidad de acciones de caja: 13 passed. Un parser HTML extrae rutas semánticas en vez de comparar fragmentos `href`/`span`; comprueba las tres rutas (listado, comparación, entradas) denegadas con permiso de reportes pero sin consulta (403) y habilitadas con consultar (200 + contenido de cada página). Mutación que omitió autorización en comparación dio 200 y fue detectada. Sin cálculos. Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado; sin cambios productivos. Refs: 2025. |
| `tests/test_cash_forecast_non_finite_amount.py` | CTM: rechazo y exclusión de importes no finitos en proyecciones manuales | 4 | 2 | 2 | 0 | 0 | 0 | 0 | 4 | audited | Baseline/final 4 passed; grupo combinado de pronósticos, coerción decimal e importación no finita: 78 passed. Rechazos HTTP de Infinity ahora comprueban mensaje y estado persistido intacto. El detalle se prueba contra DB sin tasa real: se quitan cotizaciones directa e inversa sembradas, sin mock del resolver. Se conservan el control de Infinity legacy junto a 25 finitos y el manejo de USD50 sin tasa con NIO20 válido. Mutación que quitó `is_finite` persistió Infinity y falló ausencia de entrada. Cálculos exactos 25, 0/20 y preservación 125.50 NIO. Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado; sin cambios productivos. Refs: 1500. |
| `tests/test_cash_payment_source_company_scope.py` | CTM/RBAC: aislamiento de documentos fuente de pagos | 21 | 20 | 1 | 0 | 0 | 0 | 0 | 21 | audited | 21 passed antes/después; referencias de pago relacionadas 26 passed. No acceso ni filtración de fuentes Beta/no asignadas; POST rechazado sin PaymentEntry, PaymentReference, DocumentRelation ni GLEntry parcial. Mutación de la guarda multiempresa dio 200 y fue detectada. Black/Ruff/Flake8/mypy/pydocstyle/complexipy/Bandit OK; Pylint no instalado. Sin cambios productivos. Commit `f974877a`. |
| `tests/test_cash_reports_visibility.py` | CTM/RBAC: visibilidad de enlaces de reportes bancarios | 2 | 0 | 2 | 0 | 0 | 0 | 0 | 2 | audited | 2 passed antes/después; junto con permisos de navegación relacionados: 6 passed. Casos positivos verifican HTTP 200 y ambos reportes con permiso `reportes`; caso negativo verifica HTTP 200 y que no aparece ninguno. Mutación temporal de la condición mostró enlaces sin permiso y el test falló. Black/Ruff/Flake8/mypy/pydocstyle/complexipy/Bandit OK; Pylint no instalado. Sin cambios productivos. Commit `b4ec2283`. |
| `tests/test_cash_transfer_form.py` | CTM: formularios de transferencia y notas bancarias | 9 | 5 | 4 | 0 | 0 | 0 | 0 | 9 | audited | 9 passed antes/después; grupo de transferencias/notas y conciliación relacionada: 33 passed. Los rechazos ahora comparan pagos, referencias, relaciones documentales y asientos GL. Mutación quitando rollback dejó un PaymentEntry huérfano y el test falló; rollback restaurado. Cálculo de referencia: 100 NIO a tasa 1 mantiene 100 NIO. Black/Ruff/Flake8/mypy/pydocstyle/complexipy/Bandit OK; Pylint no instalado. Sin cambios productivos. Commit `01997442`. |
| `tests/test_cash_transfer_list_currency.py` | CTM: lista de transferencias en monedas y precisión respectivas | 2 | 0 | 2 | 0 | 0 | 0 | 0 | 2 | audited | 2 passed antes/después; cinco archivos relacionados: 18 passed. Se extraen celdas visibles y se verifica la fila propia, evitando búsquedas amplias sobre todo el HTML. Cálculos independientes: 100 USD × 36.5 = 3,650 NIO; USD 100.5000 se muestra 100.50, moneda destino escala 0 con 12,345. Mutación que usó moneda origen para la pierna destino detectada. Black/Ruff/Flake8/mypy/pydocstyle/complexipy/Bandit OK; Pylint no instalado. Sin cambios productivos. Commit `430f1c8c`. |
| `tests/test_cash_validation_cluster.py` | CTM: periodicidades de pronóstico semanal/mensual | 10 | 10 | 0 | 0 | 0 | 0 | 0 | 10 | audited | Baseline 10 passed; final tras restaurar mutación 10 passed. 3 formatos inválidos rechazados, 2 válidos cubren el año en 53 semanas/12 meses contiguos, endpoint rechaza sin crear y acepta ambos modos. Mutación que rechazó `weekly` y `monthly` falló en ambos casos válidos. Cálculo independiente de límites FY2026. Sin cambios al archivo ni producto; Pylint no instalado. Registro en commit docs. |
| `tests/test_catalog_inactive_creation.py` | Administración: estado activo de catálogos al crear | 6 | 6 | 0 | 0 | 0 | 0 | 0 | 6 | audited | Baseline 6 passed; final tras restaurar mutación 6 passed. Cada uno de Tax, TaxTemplate y PriceList se verifica con checkbox ausente y presente; el estado guardado es respectivamente False/True. Mutación de valor predeterminado en Taxes fue detectada. Sin cambios al archivo o producto; no se creó commit de prueba. |
| `tests/test_catalog_loading_transaction.py` | Administración/contabilidad: transacción de alta y catálogo de cuentas | 3 | 2 | 1 | 0 | 0 | 0 | 0 | 3 | audited | Baseline 3 passed; final 3 passed tras restaurar mutación. REFACTOR caso del loader: exige cuentas Caja 1101 y Bancos 1102 antes del rollback y ausencia después. Se mantienen alta CSV y reversión completa ante fallo de mapeo (39 relacionados passed). Mutación que añadió commit al loader fue detectada. Sin cambios a producto; Pylint no instalado. |
| `tests/test_catalog_onboarding_without_entities.py` | Contabilidad: onboarding de catálogos sin entidades | 3 | 2 | 0 | 0 | 1 | 0 | 0 | 2 | audited | 3 passed antes; 2 después; grupo con validación de formulario y aislamiento de catálogo: 29 passed. Eliminada prueba que inspeccionaba templates con regex; dos rutas reales verifican onboarding y ausencia de CTA inalcanzable. Mutación con función truthy hizo reaparecer CTA y fue detectada. Sin cambios productivos; commit `6ad45bf1`. |
| `tests/test_check_template_account_scope_1342.py` | CTM/impresión: plantilla de cheque limitada a cuenta bancaria | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 2 | audited | Baseline/final 2 passed. El servicio real rechaza plantilla de cuenta distinta y permite la cuenta propia y la plantilla genérica de compañía. Mutación que retiró la guarda permitió selección cruzada y fue detectada. Sin cambios al archivo ni al producto; Pylint no instalado; registrado en commit docs. |
| `tests/test_cli_redis_status.py` | CLI: reporte de configuración y conectividad Redis | 3 | 0 | 3 | 0 | 0 | 0 | 0 | 3 | audited | Baseline 3 passed; final 3 passed; suite CLI relacionada 9 passed. Refactorizados de helper privado a salida del comando público `cacaoctl status`, manteniendo mocks solo para Redis y DB externas. Estados No configurado/Conectado/No disponible y no contacto si no está configurado. Mutación de configuración detectada. Sin cambios productivos; commit `155ce109`. |
| `tests/test_cli_seed_idempotent.py` | CLI/setup: idempotencia y estado completo de seed demo | 6 | 6 | 0 | 0 | 0 | 0 | 0 | 6 | audited | Baseline/final 6 passed; suite CLI conjunta 9 passed antes de la mutación. Contratos de seed aplicado, entidad preexistente ambigua, error, --force, señal única y orden de etapas conservados. Mutación que omitió guarda de seed completo invocó dev_data y fue detectada. Sin cambios de archivo/producto; registrado en commit docs. |
| `tests/test_close_recurring_status_i18n_1814.py` | Contabilidad: etiquetas localizadas de cierre y recurrentes | 24 | 2 | 21 | 0 | 1 | 0 | 0 | 23 | audited | Baseline 24 passed; final 23 passed; relacionadas de cierre/recurrentes 29 passed. 21 lecturas estáticas de messages.po reemplazadas por gettext activo con force_locale; eliminada muestra gettext de tres etiquetas duplicada. Mutación del MO produjo traducción incorrecta y falló el caso. Sin cambios al catálogo permanente; commit `4e1d0c4f`. |
| `tests/test_cloud_admin_company_scope.py` | RBAC: alcance Cloud de compras | 3 | 1 | 2 | 0 | 0 | 0 | 0 | 3 | audited | Baseline 3 passed; final 3 passed; relacionados 61 passed. Las dos listas ahora requieren HTTP 200 antes de verificar inclusión/exclusión. Mutación del filtro Cloud dejó visibles ambas órdenes y falló el caso sin asignaciones. Sin cambios de producto; commit `c04a41b8`. |
| `tests/test_collaboration_task_company_revocation.py` | RBAC/colaboración: tareas y acceso vigente | 8 | 5 | 2 | 0 | 1 | 0 | 0 | 7 | audited | Baseline 8 passed; final 7 passed; archivo relacionado de destinatarios incluido: 11 passed. Eliminada prueba que solo prohibía llamar un helper interno y duplicaba el conteo funcional; corregidos docstring y asserts HTTP en dos casos. Mutación del scope devolvió tarea revocada y fue detectada. Sin cambios de producto; commit `4aafd523`. |
| `tests/test_collaboration_task_recipients_scope.py` | RBAC/colaboración: destinatarios por compañía y módulo | 4 | 0 | 4 | 0 | 0 | 0 | 0 | 4 | audited | Baseline 4 passed; final 4 passed; grupo con revocación de tareas: 11 passed. Se agregó candidato Beta con el mismo módulo y se separaron rechazos por compañía/módulo; esto volvió no vacua la cobertura. Mutación de filtro expuso Beta y falló. Sin cambios productivos; commit `f27cf446`. |
| `tests/test_commercial_lists_currency.py` | O2C/S2P: moneda transaccional en listados | 11 | 0 | 11 | 0 | 0 | 0 | 0 | 11 | audited | Baseline 11 passed; final 11 passed. Las 11 variantes comprueban moneda/importe dentro de la fila de su documento concreto. Mutación de la orden a NIO detectada. Cálculo verificado: 100 en USD/EUR, 2 decimales, sin conversión. Sin cambios de producto; commit `dccfd8d6`. |
| `tests/test_company_party_preferences_cleanup.py` | Compras/ventas: preferencias por tercero y moneda | 5 | 3 | 0 | 0 | 2 | 0 | 0 | 3 | audited | Baseline 5 passed; final 3 passed; relacionados 96 passed. Eliminadas dos comprobaciones estructurales sobre atributos ORM y existencia de helper. Se conservan rechazo de preferencia retirada, persistencia de configuración comercial y prelación de moneda. Mutación que ignoró la moneda fuente detectada. Sin cambios de producto; commit `8bdb5518`. |
| `tests/test_compose_postgres_stack.py` | Deploy: stack PostgreSQL real | 1 | 0 | 1 | 0 | 0 | 0 | 0 | 1 | audited | REFACTOR de la prueba de integración opt-in: puerto host aislado por ejecución, verificación del formulario/login, conteo positivo del esquema y timeout/cleanup no enmascaran fallos ni exponen secretos. Default: 1 skipped; Podman Compose real: 1 passed en 122.66 s con PostgreSQL 16/Redis. Lints del archivo pasan salvo Pylint, ausente. Sin cambios de producto/workflow. Commit `1546dcc7`. |
| `tests/test_concurrency_seed_contract.py` | Pruebas de concurrencia: contrato de semilla | 3 | 3 | 0 | 0 | 0 | 0 | 0 | 3 | audited | Baseline 3 passed; final 3 passed. Valida seed histórico, cuentas/enlaces y aislamiento de dos compañías en SQLite. Mutación del default de gasto a ingreso detectada. No se cambió el archivo/producto; commit `e8c8fcec`. |
| `tests/test_config_env_bool.py` | Configuración: parseo de booleanos de entorno | 14 | 13 | 0 | 0 | 1 | 0 | 0 | 13 | audited | Baseline 14 passed; final 13 passed; conjunto de flags/configuración 21 passed. Conservados valores verdaderos/falsos y default; eliminada lectura estática de flag SQLAlchemy. Mutación que aceptó `no` como true detectada. Sin cambios de producto; commit `140bb06d`. |
| `tests/test_config_key_legacy_schema_1697.py` | Configuración: esquema antiguo sin unicidad | 3 | 0 | 0 | 0 | 3 | 0 | 0 | 0 | audited | Baseline 3 passed; retirados por probar una tabla histórica reconstruida manualmente, prohibida por la política Pre-Alpha de AGENTS.md. Contrato de unicidad en esquema actual sigue cubierto: grupo relacionado 11 passed. Código productivo sin cambios; commit `713def17`. |
| `tests/test_config_key_uniqueness.py` | Configuración: unicidad e idempotencia de claves | 3 | 3 | 0 | 0 | 0 | 0 | 0 | 3 | audited | Baseline 3 passed; final 3 passed; grupo relacionado de unicidad/setup 11 passed. Conservados constraint real, actualización por clave y escritor de setup. Mutación que quitó unique fue detectada. Sin cambios de código; registro en commit `f8f13f5b`. |
| `tests/test_config_test_flags.py` | Configuración: flags del entorno de pruebas | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 2 | audited | Baseline 2 passed; final 2 passed; junto a parser booleano 15 passed. Ambos subprocessos aíslan import-time config y prueban activación/desactivación de DEBUG/auto-reload. Mutación de typo DEGUG detectada. Sin cambios de archivo/producto; registro en commit `d1e0a7a1`. |
| `tests/test_config_value_get_or_create_1697.py` | Configuración/email: creación atómica de sal SMTP | 3 | 3 | 0 | 0 | 0 | 0 | 0 | 3 | audited | Baseline 3 passed; final 3 passed. Conservados valor existente, relectura del ganador y carrera real con dos threads/sesiones. Mutación sin ON CONFLICT produjo IntegrityError y fue detectada. Código sin cambios; commit `32f128a5`. |
| `tests/test_contabilidad_facade_compat.py` | R2R: facade pública de compatibilidad Python | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 2 | audited | Baseline 2 passed; final 2 passed. Conserva import nombrado y wildcard de símbolo público histórico. Mutación que quitó `log_submit` de `__all__` detectada. Sin cambios de producto/test; registro en commit `4ae82f6a`. |
| `tests/test_contable_default_dates_1390.py` (eliminado) | UI/contabilidad: fecha predeterminada local en formularios | 8 | 0 | 0 | 0 | 8 | 0 | 0 | 0 | audited | Baseline: 8 passed. Eliminadas las 8 verificaciones parametrizadas que solo leían plantillas/JS y buscaban nombres de helper o ausencia de una cadena UTC. Contrato de cálculo de fecha sigue cubierto por `static/test/timezone-default.test.js` (5 escenarios: zonas al oeste/este, límites de mes/año, zona inválida/ausente), por `transaction-form.test.js` (fecha UTC 2026-11-01T00:30Z en America/Managua -> 2026-10-31) y por `test_timezone_context_1514.py` (resolución usuario → compañía → sistema). Validación relacionada posterior: Python 7 passed; Node 6 passed. Mutación temporal del fallback a `toISOString().slice(0, 10)` hizo fallar la regresión Node con 2026-11-01 frente a 2026-10-31; fuente productiva restaurada y diff vacío. Riesgo residual: se deja de comprobar la conexión de cada plantilla con el helper; esa prueba anterior protegía presencia textual, no interacción observable. Sin cambios productivos. Black/Ruff/Flake8/mypy/pydocstyle/complexipy/Bandit pasaron; Pylint no está instalado. Commit `c83d488c`. |
| `tests/test_container_entrypoint_contract.py` (eliminado; prueba de despliegue, no unitaria) | OCI/infraestructura: empaquetado e inicio del contenedor | 5 | 0 | 0 | 0 | 5 | 0 | 0 | 0 | audited | Baseline: 5 passed; las pruebas leían texto de Dockerfile, entrypoint, Caddyfile y .dockerignore, sin ejecutar artefacto. Evidencia posterior: `podman build` completó; inspección dentro de imagen confirmó Python 3.12 ejecutable, psycopg backend C, HOME/XDG escribibles como `appuser` y Caddyfile válido; smoke OCI inició Caddy, creó esquema en PostgreSQL efímero, aplicó migración dummy e inició WSGI/Waitress en 8080. Se retiraron por estar fuera de la suite unitaria y ser assertions literales, sin reducir cobertura contable. Riesgo residual: workflows GitHub no construyen ni arrancan la imagen OCI; la verificación local no es gate remoto repetible. `test_compose_postgres_stack.py` sigue blocked localmente por falta de proveedor Compose. Sin cambios productivos ni workflows. Ruff/Flake8/mypy/pydocstyle/complexipy/Bandit pasaron; Black del árbol `tests/` reportó 4 archivos ajenos al cambio (`test_gl_interperiod_reversal_scope.py`, `test_o2c_invoice_notification_delivery.py`, `test_o2c_invoice_notification_retry.py`, `test_schema_contract_i18n.py`); Black de `cacao_accounting/` pasó; Pylint no está instalado. Commit `aac78c68`. |
| `tests/test_cost_center_default_invariant_2323.py` | R2R/catálogos: centro de costo predeterminado por compañía | 9 | 6 | 2 | 0 | 1 | 0 | 0 | 8 | audited | Baseline 9 passed; final 8 passed, relacionados (`test_cost_center_delete_hierarchy.py`, `test_cost_center_resolver_database.py`) 10 passed, 2 omitidos por backend. KEEP setup, selección vía ruta, rechazos de anulación/eliminación, aislamiento entre compañías, normalización de MAIN histórico y concurrencia persistida. REFACTOR rechazo al desmarcar: comprueba que el mismo centro siga siendo default. REFACTOR cambio de default: fija un MAIN previo, confirma que el nuevo centro nace no-default y que reemplaza al anterior. Mutación inicial que ignoraba `preferred_id` sobrevivió porque no había un default competidor; tras fijar ese preestado, la misma mutación falló al conservar MAIN. Fuente productiva restaurada y diff vacío. REMOVE prueba de orden exacto de llamadas a helpers privados de locks; eliminado helper `_find_default` sin usos. Black/Ruff/Flake8/mypy/pydocstyle/complexipy/Bandit pasaron; Pylint no está instalado. Sin cálculos monetarios; sin cambios productivos. Commit `d7937cd1`. |
| `tests/test_cost_center_delete_hierarchy.py` | R2R/catálogos: integridad al borrar centros de costo | 2 | 1 | 0 | 1 | 0 | 0 | 0 | 1 | audited | Baseline 2 passed; final 1 passed; grupo relacionado de jerarquía/default/resolución: 11 passed, 3 omitidos por backend. KEEP borrado de centro hoja sin dependencias y persistencia del padre. MERGE caso de borrar padre con hijo: era equivalente al contrato de `tests/test_r2r_cost_center_hierarchy.py::test_cost_center_with_children_cannot_be_deleted`, que además verifica que el hijo conserva referencia. La mutación temporal de la guarda hizo fallar ese test superviviente; fuente restaurada y diff vacío. Eliminado `group_code` del diccionario de salida del fixture, ya no utilizado tras consolidación. Black/Ruff/Flake8/mypy/pydocstyle/complexipy/Bandit pasaron; Pylint no está instalado. Sin cambios productivos. Commit `1778773c`. |
| `tests/test_cost_center_resolver_database.py` | R2R/S2P: resolución de centros por contrato en motores externos | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 2 | audited | Baseline/final PostgreSQL con `CHECK_DATABASE=true` y esquema reiniciado por el mismo paso de CI: 2 passed; en SQLite ambos se omiten por diseño. KEEP el caso donde MAIN posteable sin default gana sobre default legacy/agrupador y el caso donde MAIN agrupador se excluye y gana el menor default posteable (AA9999; candidatos insertados ZZ, MM, AA), excluyendo agrupador e inactivo. Contrato confirmado en decisión aprobada de #2169: MAIN canónico y fallback legacy estable por código. Cálculos monetarios: no aplica. La mutación que quita `order_by(CostCenter.code)` sobrevivió en PostgreSQL porque el plan/índice devuelve naturalmente ese orden; no atribuyo detección a este archivo. La prueba SQLite relacionada `test_demo_default_cost_center.py::test_resolver_legacy_es_determinista_por_codigo` inserta el menor código al final y sí distingue esa mutación. Sin cambios de archivo ni producto; `create_all()` concurrente en base completamente vacía dio carrera durante una prueba local fuera del flujo de CI, pero al ejecutar `cacaoctl db reset --force` antes (como el workflow) los dos tests pasaron paralelos. Linters: Black/Ruff/Flake8/mypy/pydocstyle/complexipy/Bandit pasaron; Pylint no está instalado. Commit `da8c8db5`. |
| `tests/test_counter_multiple_mapping_sync.py` | Contabilidad/CTM: cambio de serie de contador con mapeos por condición | 1 | 0 | 1 | 0 | 0 | 0 | 0 | 1 | audited | Baseline 1 passed; posterior 1 passed; grupo con `test_external_counter_edit_audit.py`: 3 passed bajo xdist. REFACTOR: dejó de invocar `_sync_counter_naming_series_map` directamente y ahora edita por POST la ruta pública del contador. Aserta que ambos mapeos cambian a la serie nueva conservando prioridad y condiciones, y que quitar la serie elimina todos los mapeos y limpia la asociación del contador. Contrato y causa documentados en #1734. Mutación que actualizó solo la primera fila falló: la segunda conservó la serie anterior; código productivo restaurado y diff vacío. Sin cálculos numéricos. Black/Ruff/Flake8/mypy/pydocstyle/complexipy/Bandit pasaron; Pylint no está instalado. Commit `0411eef1`. |
| `tests/test_ctm_cash_forecast_import.py` | CTM/importaciones: integridad de moneda en entradas del pronóstico de caja | 1 | 0 | 1 | 0 | 0 | 0 | 0 | 1 | audited | Baseline 1 passed; final 1 passed; grupo `test_cash_forecast_*.py` + esta integración: 42 passed bajo xdist. KEEP la importación de fila válida (1250.00 se persiste como Decimal 1250.0000 a escala 4) y el rechazo de moneda inexistente por FK sin afectar la fila ya confirmada. REFACTOR la expectativa de `DBAPIError` genérico a `IntegrityError` específico; agregada limpieza explícita en orden de dependencias para que PostgreSQL/MySQL no acumulen Entity, Currency, FY, Forecast ni filas de entrada. SQLite verifica foreign_keys en conexiones separadas y `foreign_key_check` vacío. No hay cálculo financiero derivado. Black/Ruff/Flake8/mypy/pydocstyle/complexipy/Bandit pasaron; Pylint no está instalado. Commit `f34ce439`. |
| `tests/test_currency_contract_complete.py` | Contabilidad/Document Flow: moneda transaccional y conversión multi-libro | 53 | 48 | 5 | 0 | 0 | 0 | 0 | 53 | audited | Baseline/final 53 passed; relacionado con preferencias de moneda: 56 passed. KEEP contratos de prelación user/company/source, homogeneidad Document Flow, snapshots base, barreras de posting, referencias multi-libro y no-inferencia; REFACTOR comentario de prelación para no afirmar preferencia de tercero no ejercida, elimina una doble llamada equivalente en tasa cero (deja `InvalidExchangeRateError`) y fortalece casos de tasas faltantes/contexts por libro con resultados exactos. Recalculo independiente del escenario: tasas registradas USD→NIO 36.5 y USD→EUR 0.92 para 2026-05-04; contextos esperan moneda destino NIO/EUR con esas tasas exactas. Las listas de rechazo son una tasa ausente (NIO disponible) y dos ausentes, en sus libros correctos. No se convirtieron importes monetarios en estos casos. Mutación temporal que devolvía 1 para USD→EUR falló al esperar 0.92; fuente restaurada y diff de producto vacío. La rama de cierre fiscal conserva tasa 1, coherente con payload de cierre cuyos importes por libro ya están en moneda del ledger. Black/Ruff/Flake8/mypy/pydocstyle/complexipy/Bandit pasaron; Pylint no está instalado. Commit `3f9f0a37`. |
| `tests/test_currency_default_uniqueness.py` | Contabilidad/configuración: única moneda default en alta, edición y desactivación | 6 | 5 | 1 | 0 | 0 | 0 | 0 | 6 | audited | Baseline/final SQLite xdist: 6 passed; repetición PostgreSQL 16 aislado con `CHECK_DATABASE=true`, reset según workflow: 6 passed. KEEP las cinco transiciones HTTP de alta activa/default, alta normal, rechazo inactiva, edición y no desactivación de default. REFACTOR concurrencia: el fixture establece y comprueba exactamente un default previo incluso en esquema externo; retiradas assertions de cantidades exactas de llamadas internas, conservada sincronización de dos POST reales y resultado final único/activo. La liberación de la primera operación ocurre en `finally` dentro del executor. Mutación temporal que quitó el lock de alta hizo fallar la espera de la segunda transición; código productivo restaurado y diff vacío. No hay cálculos monetarios. Black/Ruff/Flake8/mypy/pydocstyle/complexipy/Bandit pasaron; Pylint no está instalado. Commit `a1a7006d`. |
| `tests/test_currency_precision_formatting.py` | Contabilidad/UI: formato visible según precisión de moneda | 3 | 2 | 1 | 0 | 0 | 0 | 0 | 3 | audited | Baseline/final 3 passed. KEEP precisión configurable de 4 decimales, fallback histórico de 2 decimales sin código y código desconocido sin excepción. REFACTOR elimina `endswith("1.0040")`, redundante tras igualdad exacta al texto completo. Expectativas independientes: `Decimal("1.004")` a cuatro lugares se representa `1.0040`; a dos, `1.00` por formato decimal; no hay conversión ni cálculo contable. Mutación temporal que fijó el formateador a dos decimales falló con `D… 1.00` vs `D… 1.0040`; fuente restaurada y diff productivo vacío. Black/Ruff/Flake8/mypy/pydocstyle/complexipy/Bandit pasaron; Pylint no está instalado. Commit `3bd01f18`. |
| `tests/test_dashboard_aggregation_identity.py` | Dashboard: agregaciones por identidad y existencias | 3 | 1 | 2 | 0 | 0 | 0 | 0 | 3 | audited | Baseline/final 3 passed; con los archivos relacionados de moneda y agrupación anual: 19 passed. Totales esperados independientes: facturas NIO 100, 50 y 50; dos clientes visibles homónimos conservan 100/50 y el registro legacy por nombre conserva 50 separado. Existencias: un único código con cantidad distinta de cero (3+2 en dos bodegas), por tanto KPI=1; se retiró una assertion de cantidad sin relación con ese KPI. Mutación que eliminó ambos prefijos `id:`/`name:` falló al fusionar identidad moderna y legacy (2 filas en vez de 3); producto restaurado y diff limpio. Black/Ruff/Flake8/mypy/pydocstyle pasan; Bandit global reporta 38 hallazgos bajos preexistentes, sin medios/altos; Pylint no instalado. Commit `c1956480`. |
| `tests/test_dashboard_bank_account_currency.py` | Dashboard/CTM: saldos por moneda, cuenta y libro | 13 | 13 | 0 | 0 | 0 | 0 | 0 | 13 | audited | Baseline y posterior a mutación: 13 passed bajo xdist. KEEP los 13 contratos: saldo en moneda de cuenta vs KPI base, identidades por cuenta incluso con GL compartido, exclusión de legacy ambiguo, inclusión cuando una sola cuenta puede recibir legacy, saldo neto de transferencia, inactiva que mantiene ambigüedad, moneda del libro primario, cancelación/libro activo, moneda desconocida e importes de origen incompletos. Recalculo independiente de cada importe NIO/USD/EUR y signo débito-crédito; las cifras del KPI concuerdan con GL activo sin duplicar partidas de banco. Mutación que dejó de excluir cancelados falla: cuenta 150 en vez de 100. Sin cambios en tests ni producto; linters no requeridos. Commit `6f7579f0` (registro). |
| `tests/test_dashboard_chart_year_grouping_1561.py` | Dashboard/R2R/O2C: agrupación anual de series mensuales | 3 | 0 | 3 | 0 | 0 | 0 | 0 | 3 | audited | Baseline 3 passed; final 3 passed; junto a identidad y saldo bancario 19 passed. REFACTOR los tres escenarios para consumir `get_accounting_data`/`get_sales_data` y sus charts públicos, no helpers privados. NIO 100 en enero 2025 y 200 en enero 2026 aparecen separados en resultado contable y tendencia de ventas; filtro enero 2026 devuelve solo 200. Mutación temporal que agrupó el campo `year` por mes fusionó ambas filas en `(1,1)` y falló en ambos charts; fuente productiva restaurada. Black/Ruff/Flake8/mypy/pydocstyle pasan; Pylint no instalado. Commit `90617765`. |
| `tests/test_dashboard_consult_permission.py` | Cloud/RBAC/dashboard: acceso y visibilidad de secciones | 2 | 1 | 1 | 0 | 0 | 0 | 0 | 2 | audited | Baseline 2 passed, final 2 passed; grupo con permiso de vouchers 4 passed. KEEP rechazo HTTP 403 a usuario con acceso de módulo pero sin consultar. REFACTOR aserciones del usuario lector para exigir que las secciones sin permiso tengan visibilidad falsa y KPIs/charts/tablas vacíos. Mutación temporal eliminando el gate de sección falló al mostrar Bancos sin autorización; fuente restaurada. Black/Ruff/Flake8/mypy/pydocstyle pasan; Pylint no instalado. Commit `15ee4b9b`. |
| `tests/test_dashboard_open_purchase_orders.py` | S2P/dashboard: órdenes abiertas según flujo y líneas | 5 | 5 | 0 | 0 | 0 | 0 | 0 | 5 | audited | Baseline y final: 5 passed bajo xdist. KEEP los cinco contratos: completa por relaciones de recepción+factura, completa por acumulados de línea, recepción sin factura, recepción parcial y orden mixta con servicio pendiente. Recalculo cantidades/importe de líneas (10×10=100, 5×10=50; mixto 5×10=50 por línea) y los KPIs cuentan documentos aún abiertos, no importes. Mutación que contó un documento `completed` como abierto hizo que el KPI pasara de 1 a 2. Producto restaurado, sin cambios en el archivo; linters no requeridos. Commit `26bd379e` (registro). |
| `tests/test_dashboard_payables_credit_note_1377.py` | S2P/AP: neteo de nota de crédito en dashboard | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 1 | audited | Baseline/final: 1 passed bajo xdist. KEEP factura pendiente NIO 100 menos nota de crédito pendiente NIO 20 = KPI AP NIO 80, con tasa 1 y sin impuestos/pagos; cifra esperada independiente. Mutación que excluyó devoluciones/notas de crédito del agregado dio 100 y falló. Producto restaurado; sin cambios del archivo, linters no requeridos. Commit `a33302d8` (registro). |
| `tests/test_dashboard_pending_vouchers_permission.py` | Cloud/RBAC/CTM: KPI de borradores sujeto a permiso de Caja | 2 | 1 | 1 | 0 | 0 | 0 | 0 | 2 | audited | Baseline 2 passed; final con permiso dashboard relacionado 4 passed. REFACTOR conteo autorizado de `>=2` a igualdad con cantidad independiente previa + 2 inserciones; helper ahora devuelve `None`, pues los IDs no se usaban. KEEP omisión del KPI para usuario con consulta contable pero sin consulta de Caja. Mutación que forzó `include_pending_vouchers=True` hizo visible el KPI de 1 al usuario y falló. Black/Ruff/Flake8/mypy/pydocstyle pasan; Pylint no instalado. Commit `6d0f259f`. |
| `tests/test_database_canonical_surface.py` | Esquema: superficie canónica sin columnas ni aliases retirados | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 2 | audited | Baseline/final 2 passed bajo xdist; grupo funcional AR/AP + reversión + controles internos 23 passed. KEEP: los issues cerrados #1683/#1684 documentan expresamente que no deben volver columnas de estado muerto ni aliases de compatibilidad/synonyms pre-Alpha. Aunque estructural, protege una decisión arquitectónica aprobada y evita reintroducir superficie sin consumidores. Sin cambios de test/producto. Linters globales revelan fallos preexistentes en otros archivos aún pendientes: Black 4 archivos y Ruff 2 archivos/7 diagnósticos; Flake8/mypy/pydocstyle pasan; Pylint no instalado. Sin commit de código. |
| `tests/test_database_engine_smoke.py` | Persistencia: motor SQLAlchemy configurado | 1 | 0 | 1 | 0 | 0 | 0 | 0 | 1 | audited | Baseline 1 passed; posterior 1 passed. REFACTOR código aleatorio de moneda a 64 bits y lectura tras `database.session.remove()`, verificando visibilidad desde sesión nueva. Mutación sustituye commit por flush; al cerrar sesión, la fila no persiste y la prueba falla. Black/Ruff/Flake8/mypy/pydocstyle pasan; Pylint no instalado. Localmente configurado SQLite; matriz CI controla MySQL/PostgreSQL por separado. Commit `0540a2c7`. |
| `tests/test_database_uri_logging.py` | Configuración/seguridad: diagnóstico de motor no expone URI | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 2 | audited | Baseline/final: 2 passed bajo xdist; configuración local SQLite. KEEP test unitario con URI sintética y prueba database que ejecuta versión real del motor configurado. No se registran usuario, contraseña, SSL ni token; ambas conservan dialecto/versión. Mutación que registró URI falló por revelar secretos. Sin cambios de tests/producto. |
| `tests/test_database_url_parts.py` | Configuración/deploy: composición segura de URL PostgreSQL | 3 | 1 | 1 | 0 | 0 | 1 | 0 | 3 | audited | Baseline 3 passed; final tras refactor y restaurar mutación: 3 passed. KEEP contrato de caracteres reservados codificados y parseables. REFACTOR comprobación Compose para inspeccionar YAML parseado, no cadenas en source. REPLACE prueba directa del helper privado por importación aislada de la configuración pública, con CACAO_DB_* y asserts del URL resultante. Mutación que interpoló password cruda falló al parsear puerto; código restaurado. Black/Ruff/Flake8/mypy/pydocstyle pasan; Pylint no instalado. Commit `41971849`. |
| `tests/test_db_version_postgres_uri.py` | Persistencia: query de versión según dialecto real | 3 | 2 | 1 | 0 | 0 | 0 | 0 | 3 | audited | Baseline 3 passed; final con database URI logging 5 passed. KEEP dos casos PostgreSQL (dialectos `postgresql`/`postgres`) que seleccionan VERSION() sin consultar SQLite. REFACTOR fixture SQLite para devolver una versión SQLite y no el falso valor PostgreSQL que hacía la prueba sintética. Mutación que seleccionó dialecto desde URI PostgreSQL ambigua falló al no ejecutar sqlite_version. Producto restaurado; Black/Ruff/Flake8/mypy/pydocstyle pasan; Pylint no instalado. Commit `8fa801c2`. |
| `tests/test_dead_code_contract.py` | 88 | audited |
| `tests/test_dead_gettext_fallbacks_1119.py` | 7 | audited |
| `tests/test_debit_note_pagination_endpoint.py` | 1 | audited |
| `tests/test_decimal_input_coercion.py` | 22 | audited |
| `tests/test_default_accounts_configured_count.py` | 1 | audited |
| `tests/test_default_accounts_delete_guard.py` | 14 | audited |
| `tests/test_default_permissions_idempotent.py` | 1 | audited |
| `tests/test_delivery_customer_validation.py` | 7 | audited |
| `tests/test_delivery_note_inventory_authorization.py` | 6 | audited |
| `tests/test_delivery_note_period_picker_scope.py` | 3 | audited |
| `tests/test_delivery_note_return_source_1802.py` | O2C/I2F/R2R: origen de devoluciones, inventario y GL (#1802) | 4 | 0 | 3 | 0 | 1 | 0 | 0 | 3 | audited | Baseline 4 passed/13.69 s; final 3 passed/11.66 s; `test_delivery_note_source_access.py` 2 passed/8.50 s. Eliminada llamada redundante a helpers privados; HTTP valida la capacidad contra la entrega origen. Aserta por cada uno de dos libros cuenta e importe exactos en debe/haber, y ausencia de SLE/SVL/GL/book entries al rechazar. Mutación de cuentas invertidas detectada; Black/Ruff/Flake8/mypy/pydocstyle pasan; producto restaurado. Commit `c9b5391a` (#1802). |
| `tests/test_delivery_note_source_access.py` (eliminado) | O2C/I2F: ACL de origen en alta de remisión | 2 | 0 | 0 | 0 | 2 | 0 | 0 | 0 | audited | Baseline 2 passed/8.50 s. Ambas pruebas llamaban helper privado: negativa de usuario sin permisos (cubierta también por guardas HTTP), y positiva `order is not None` (reemplazada por GET real de Inventario que exige 200 y oculta datos). La ruta HTTP de origen ajeno falló bajo mutación del guard (200 en vez de 403); recuperada y el producto quedó limpio. Relacionadas: 2 passed/9.82 s + GET autorizado 1 passed/9.62 s. Commit `0cb1c14b` (#2104). |
| `tests/test_demo_default_cost_center.py` | R2R/S2P: centro MAIN del seed demo y resolvedor de presupuesto (#2169) | 9 | 8 | 1 | 0 | 0 | 0 | 0 | 9 | audited | Baseline 8 passed/1 skipped; posterior conjunto de centro de costo 17 passed/3 skipped. KEEP contratos aprobados de seed no-default, MAIN sobre legado, candidatos no posteables, aislamiento por compañía, fallback inverso por código y seed real SQLite/PostgreSQL. REFACTOR una doble llamada al resolvedor, compara resultado con `None` antes de `.code` y elimina parámetro no usado. La mutación que quitó el orden devolvió Z99999 en vez de A99999 y falló. Black/Ruff/Flake8/mypy/pydocstyle pasan. PostgreSQL/MySQL locales no configurados; el test externo quedó omitido. Commit `40a8a10c`. |
| `tests/test_demo_exchange_rates_consistency.py` | CTM/multimoneda: tasas triangulares del seed demo (#2170) | 2 | 0 | 1 | 1 | 0 | 0 | 0 | 1 | audited | Baseline 2 passed/13.12 s; final 1 passed, lote de tasa demo + contrato multimoneda 54 passed/19.78 s. Consolida consistencia directa/triangular y fecha común; reemplaza llamada a factory privada por carga pública persistida en SQLite aislada. Cálculo independiente USD/NIO 36.6243 ÷ EUR/NIO 40.1234 = USD/EUR 0.912791538; error triangular 0.0000000042108 NIO. Mutación de división por multiplicación produjo 1469.491438620 y falló. Checks OK; commit `5c7248d8`. |
| `tests/test_deploy_postgres_driver.py` | Despliegue/DB Tier 1: URI psycopg, credenciales y healthcheck Compose (#1851) | 3 | 0 | 2 | 0 | 1 | 0 | 0 | 2 | audited | Baseline 3 passed/8.17 s; final 2 passed/11.69 s; grupo driver + URL + buildpack 13 passed/13.29 s. REFACTOR salida de configuración en subprocess y YAML parseado; KEEP dialecto psycopg, password seguro, credencial requerida y healthcheck con variables/resolución service_healthy. REMOVE lectura textual de requirements, cubierta por contrato buildpack y conexión del job PostgreSQL. Mutaciones de driver y healthcheck fueron detectadas. Checks OK; commit `dbcf4839`. |
| `tests/test_desktop_smoke_company_scope_routes.py` | 2 | audited |
| `tests/test_detail_email_modal_once.py` | 1 | audited |
| `tests/test_dev_info_admin_role.py` | 6 | audited |
| `tests/test_dev_page_active_role_required.py` | 3 | audited |
| `tests/test_dimension_type_inactive_creation.py` | 2 | audited |
| `tests/test_dimension_value_resolution_1340.py` | 6 | audited |
| `tests/test_dimension_value_uniqueness_1340.py` | 18 | audited | 8 KEEP, 6 REFACTOR, 4 REMOVE; final 13 passed/1 skip. Commit `e6326d68`. |
| `tests/test_dimension_values_inactive_type_1339.py` | 4 | audited |
| `tests/test_disabled_company_access_guard.py` | 2 | audited |
| `tests/test_docs_home_links.py` | 3 | audited | 2 REFACTOR, 1 REMOVE; final 2 passed. Commit `dac28a8a`. |
| `tests/test_document_alias_subtype_access.py` | 23 | audited |
| `tests/test_document_flow_alternative_uom.py` | O2C: conversión UOM y flujo documental | 4 | 0 | 4 | 0 | 0 | 0 | 0 | 4 | audited | Baseline 4 passed; final 4 passed, relacionados 5 passed; importes, UOM y línea real de entrega reforzados; mutación de cantidades base detectada; black/ruff/flake8/mypy/pydocstyle OK. |
| `tests/test_document_flow_close_line_scope.py` | O2C: autorización y cierre de saldo documental | 9 | 9 | 0 | 0 | 0 | 0 | 0 | 9 | audited | Baseline 9 passed; final con persistencia relacionada 11 passed; mutación que omitió guardia de pertenencia detectada; black/ruff/flake8/mypy/pydocstyle OK. Sin cambios necesarios. |
| `tests/test_document_flow_close_persistence.py` | O2C: persistencia de cierre documental | 2 | 0 | 2 | 0 | 0 | 0 | 0 | 2 | audited | Baseline 2 passed; final con alcance/persistencia relacionados 11 passed; dos líneas verifican cierre puntual versus masivo; mutación de commit detectada; black/ruff/flake8/mypy/pydocstyle OK. Commit `9db2bb7a` (`Refs: 1466`). |
| `tests/test_document_flow_delivery_note_lines.py` | O2C/RBAC: lectura de líneas de entrega | 3 | 0 | 3 | 0 | 0 | 0 | 0 | 3 | audited | Baseline 3 passed; final 3 passed, relacionados 47 passed; asserts confirman línea real/cantidad y 403; mutación de autorización detectada; black/ruff/flake8/mypy/pydocstyle OK. |
| `tests/test_document_flow_journal_entry_rejected_1516.py` | O2C/R2R: exclusión del destino contable genérico | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 2 | audited | Baseline/final 2 passed; mutación de guardia detecta cabecera parcial; black/ruff/flake8/mypy/pydocstyle OK. Sin cambios; verificación vinculada a #1516. |
| `tests/test_document_flow_read_access.py` | O2C/RBAC: lectura de fuentes y autorización de destinos | 39 | 33 | 6 | 0 | 0 | 0 | 0 | 39 | audited | Baseline 39 passed; final relacionado 47 passed; positivos verifican fila exacta, filtro de fuentes evita resultado vacío y proyección prueba campos de precio presentes/ocultos; mutación de ACL de selector detectada; black/ruff/flake8/mypy/pydocstyle OK. |
| `tests/test_document_flow_related_zero_total.py` | UI/R2R: representación de total cero frente a ausente | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 2 | audited | Baseline 2 passed; final 2 passed; mutación Decimal(0)→valor falsy oculto detectada; black/ruff/flake8/mypy/pydocstyle OK. Sin cambios necesarios. |
| `tests/test_document_flow_target_base_qty.py` (eliminado) | O2C: cantidad base al crear destino | 1 | 0 | 0 | 1 | 0 | 0 | 0 | 0 | audited | Baseline 1 passed; contrato consolidado en `test_document_flow_alternative_uom.py`, que valida 2 cajas→24 UND en línea y relación; mutación de conversión cruda detectada y 4 casos relacionados pasan. Commit `840d4135` (`Refs: 1639, 2274`). |
| `tests/test_document_flow_target_payment_date_1461.py` | CTM/O2C: fecha de pago creado desde flujo | 1 | 0 | 1 | 0 | 0 | 0 | 0 | 1 | audited | Baseline 1 passed; final 1 passed, relacionados 13 passed; `posting_date` compara con `date` exacta; mutación de fecha equivocada detectada; black/ruff/flake8/mypy/pydocstyle OK. |
| `tests/test_document_lang_locale.py` | UI/I18N: atributo de idioma efectivo del documento | 2 | 0 | 2 | 0 | 0 | 0 | 0 | 2 | audited | Baseline/final 2 passed; parser HTML verifica `lang` semántico sin formato literal; mutación de locale del perfil detectada; black/ruff/flake8/mypy/pydocstyle OK. |
| `tests/test_document_line_description_import_2351.py` | O2C/S2P: persistencia de descripción de línea | 7 | 7 | 0 | 0 | 0 | 0 | 0 | 7 | audited | Baseline 7 passed; final 7 passed; mutación que descartó descripción en Sales Order detectada; black/ruff/flake8/mypy/pydocstyle OK. Commit `bea6e86e` (`Refs: 2351`). |
| `tests/test_document_relation_concurrency.py` | O2C: concurrencia de consumo de relación documental | 2 | 1 | 0 | 0 | 1 | 0 | 0 | 1 | audited | Baseline 2 passed; final 1 passed; carrera tiene señal de inicio y espera bloqueada explícitas; eliminada prueba de llamadas a helper privado; mutación de ambos locks detectada; black/ruff/flake8/mypy/pydocstyle OK. |
| `tests/test_document_relation_party_scope_1496.py` | S2P/document flow: aislamiento de proveedor en relaciones y respuestas RFQ (#1496) | 3 | 2 | 1 | 0 | 0 | 0 | 0 | 3 | audited | Baseline 3 passed/8.85 s; final 3 passed/10.26 s; lote de relaciones, concurrency, scope O2C y devoluciones S2P 22 passed/16.07 s. Reemplaza invocación de helper privado por alta real de Supplier Quotation desde RFQ: proveedor diferente no persiste, proveedor correcto crea y se consulta. Mutación de la validación permitió el POST y fue detectada. Black/Ruff/Flake8/mypy/pydocstyle OK; Pylint no instalado; test commit `6be7963d`. |
| `tests/test_document_status_multiple_approvals.py` | Document flow/RBAC: solicitudes de aprobación vigentes frente a historial rechazado (#1613/#1593) | 2 | 0 | 2 | 0 | 0 | 0 | 0 | 2 | audited | Baseline 2 passed/8.91 s; final 2 passed/10.18 s; junto con estados de anulación pendiente 4 passed/12.87 s. Parametriza facturas de venta y órdenes de compra, ahora persistidas; confirma code/label/tone. La mutación que incluye el historial rechazado cambió la etiqueta y ambas variantes fallaron. Checks Black/Ruff/Flake8/mypy/pydocstyle OK; Pylint no instalado; commit `6ff0a5e8`. |
| `tests/test_document_status_pending_cancellation.py` | Ventas/document flow: estado de anulación pendiente | 2 | 0 | 2 | 0 | 0 | 0 | 0 | 2 | audited | Baseline 2 passed/10.22 s; final 2 passed/9.74 s; grupo de estados de aprobación 4 passed/11.97 s. Mantiene badge `pending_cancellation`, payload del estado y ausencia de acción de anular; elimina DELETE manual redundante porque el fixture restaura snapshot SQLite por prueba. Mutación que volvió a mostrar la acción falló en HTML. Checks Black/Ruff/Flake8/mypy/pydocstyle OK; Pylint no instalado; commit `7fe123ca`. |
| `tests/test_document_subtype_creation_and_lists.py` | O2C/document flow: preservar subtipos lógicos en creación, lista y colaboración (#2254/#2255) | 4 | 0 | 4 | 0 | 0 | 0 | 0 | 4 | audited | Baseline 4 passed/11.85 s; final 4 passed/9.91 s; combinado con alias access y legacy rows 29 passed/16.95 s. Creación vía `create_target_document`, lista HTTP frente a relación de tipo incorrecto, y tareas vía `create_document_task`; 4 escenarios conservados. Mutación que aceptó cualquier `document_type` falló en lista y colaboración. Black/Ruff/Flake8/mypy/pydocstyle OK; Pylint no instalado. |
| `tests/test_document_tree_limits_1517.py` | Document Flow: límites de profundidad, tamaño y truncamiento de árbol (#1517) | 4 | 4 | 0 | 0 | 0 | 0 | 0 | 4 | audited | Baseline 4 passed/14.18 s; archivo conservado dentro del grupo de permisos, subtipos y referencias de pago, 15 passed/17.20 s. Los cuatro límites prueban cadenas largas, tope de nodos, referencias de pago y profundidad cero con/sin relaciones. Al retirar clamp, el caso de profundidad falló (5000 solicitado frente a 200 permitido). Black/Ruff/Flake8/mypy/pydocstyle OK; Pylint no instalado. Sin cambios de pruebas. |
| `tests/test_document_tree_node_permissions.py` | Seguridad/Document Flow: permisos de lectura por nodo relacionado (#1407) | 4 | 2 | 2 | 0 | 0 | 0 | 0 | 4 | audited | Baseline 4 passed/10.17 s; final 4 passed/12.47 s; con límites y subtipo del árbol 12 passed/17.50 s. Valida ocultar datos sensibles de factura y asiento sin módulo, presencia con permiso y total permitido exacto Decimal 12345.67. Mutación que autorizó todos los nodos filtró id/tercero/total y fue detectada. Black/Ruff/Flake8/mypy/pydocstyle OK; Pylint no instalado; test commit `d660ea80`. |
| `tests/test_document_tree_payment_currency_1378.py` | 2 | audited | KEEP 2; baseline 2 passed/11.11 s y post 2 passed/9.60 s con xdist. Contratos: el nodo de pago muestra `PaymentReference.payment_amount` en la moneda del pago (3.70 USD, aunque la asignación del documento sea 370 NIO); para un cobro sin `paid_amount`, `received_amount=100` se muestra como total y saldo no aplicado. Dos mutaciones selectivas (usar `allocated_amount` para el nodo; omitir `received_amount` del total disponible) fueron detectadas por assertions exactas y restauradas; diff productivo limpio. Black, Ruff, Flake8, mypy y pydocstyle pasan; sin cambios al archivo.
| `tests/test_document_tree_payment_reference_types.py` | 1 | audited | KEEP 1 parametrización lógica que comprueba seis referencias: cinco subtipos modernos y una referencia histórica que usa el tipo físico; baseline 1 passed/10.38 s, final 1 passed/9.95 s. Mutation que ignoró `flow_source_type` hizo fallar la aserción exacta de `sales_credit_note` frente a `sales_invoice`; fuente restaurada. Black/Ruff/Flake8/mypy/pydocstyle pasan; archivo sin cambios.
| `tests/test_document_tree_subtype_scope.py` | 4 | audited | 4→4: KEEP los dos casos de subtipo y el truncamiento del árbol; REFACTOR la inspección literal del template para ejecutar `renderTree` y comprobar el marcador visible. Baseline 4 passed/10.59 s; final 4 passed/9.85 s; grupo del árbol 15 passed/25.70 s. Mutaciones de aceptación de subtipo y de omisión del render del marcador, ambas detectadas. Black/Ruff/Flake8/mypy/pydocstyle pasan; pylint no está instalado. Commit `e1e81b66`.
| `tests/test_document_type_legacy_rows.py` (eliminado) | Document Flow: subtipo heredado ausente | 2 | 0 | 0 | 0 | 2 | 0 | 0 | 0 | audited | REMOVE 2: ambas pruebas fabricaban `document_type=None` con `SimpleNamespace` y llamaban al helper directamente para simular compatibilidad de filas históricas. `SalesInvoice` y `PurchaseInvoice` declaran la columna `nullable=False`; los esquemas históricos no se soportan y su compatibilidad está expresamente prohibida por política Pre-Alpha. Las variantes de subtipo en datos persistidos reales siguen protegidas por pruebas de alcance, alias, lista y permisos; 32 relacionadas pasaron tras la eliminación. No se modificó producto.
| `tests/test_document_versioning.py` | R2R/O2C/I2F/CTM: rechazo de ediciones con versión obsoleta | 6 | 2 | 4 | 0 | 0 | 0 | 0 | 6 | audited | Baseline 6 passed/8.16 s; final 6 passed/9.53 s; `test_optimistic_locking_docbase.py` relacionado: 12 passed/9.84 s. Se conserva el guard de versión y la conservación del ganador concurrente; se refuerza la colisión y tres handlers de dominio con el flash específico de conflicto, pues un 302 también podía representar éxito. Mutación que acepta cualquier versión detectada. Black/Ruff/Flake8/mypy/pydocstyle pasan; pylint no está instalado; commit `409e4022`.
| `tests/test_drilldown_period_http.py` | R2R/reportes: conservar el rango entre resumen y detalle de movimientos | 1 | 0 | 1 | 0 | 0 | 0 | 0 | 1 | audited | Baseline 1 passed/9.37 s; final 1 passed/8.81 s. Se equilibraron los tres pares de GL (10 débito Caja / 10 crédito Ventas) y se quitó el DELETE manual del teardown; el snapshot autouse aísla workers. Dos períodos (enero/febrero) incluyen sus 2 vouchers y excluyen marzo. Mutación que omitió `accounting_period_to` detectada. Black/Ruff/Flake8/mypy/pydocstyle pasan; pylint no instalado; commit `4f45c289`.
| `tests/test_document_type_legacy_rows.py` (eliminado) | 2 | audited | REMOVE 2 pruebas de compatibilidad con filas históricas, escenario no soportado y contrario a la política Pre-Alpha; los subtipos vigentes permanecen cubiertos. Validación relacionada: 32 passed con xdist. Sin cambios de producto.
| `tests/test_document_versioning.py` | 6 | audited | KEEP 2; REFACTOR 4 assertions de rechazo para verificar flash de conflicto además de la redirección; una edición obsoleta no puede pasar solo por devolver 302. Baseline 6 passed, final 6 passed/9.53 s; mutación del guard detectada; grupo con optimistic locking DocBase 12 passed; checks OK. Commit `409e4022`.
| `tests/test_drilldown_period_http.py` | 1 | audited | REFACTOR fixture de GL a pares balanceados y elimina borrado manual de evidencia append-only, usando el snapshot autouse. Baseline 1 passed/9.37 s; final 1 passed/8.81 s; mutación al límite final detectada; checks OK. Commit `4f45c289`.
| `tests/test_drilldown_period_scope.py` (eliminado) | 2 | audited | REMOVE 2 verificaciones directas del helper privado `_build_drill_down_url`: el rango ya queda cubierto en HTML/HTTP y el período individual se valida en rutas funcionales. Baseline 2 passed/8.05 s; relacionados tras eliminar: 10 passed/11.75 s; checks lint/tipos OK salvo pylint no instalado; sin cambios de producto.
| `tests/test_duplicate_line_metadata.py` | O2C/S2P: duplicación de solicitudes y cotizaciones | 4 | 0 | 4 | 0 | 0 | 0 | 0 | 4 | audited | Baseline 4 passed/10.20 s; archivo más pruebas de roles relacionadas 24 passed/21.73 s. Refuerza identidad/destino de copia, estado del origen y descripción/bodega. Mutación que omitió descripción detectada y revertida; diff productivo limpio. Black/Ruff/Flake8/mypy/pydocstyle pasan; pylint no instalado.
| `tests/test_duplicate_payment_transfer.py` | CTM: alertas de cobro duplicado frente a transferencias internas | 1 | 0 | 1 | 0 | 0 | 0 | 0 | 1 | audited | Baseline 1 passed/7.76 s; final con 2 suites de transferencias relacionadas: 7 passed/11.88 s. Se comprueba que un cobro similar real emite warning y que transferencia no añade otro. Mutación quitando el guard detectada; restauración verificada. Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado.
| `tests/test_ecommerce_catalog.py` | eCommerce/O2C/I2F: catálogo, grupos, precios y disponibilidad por compañía | 11 | 8 | 3 | 0 | 0 | 0 | 0 | 11 | audited | Baseline 11 passed/9.85 s; final 11 passed/9.04 s tras restaurar mutación. Elimina solapamiento de setup entre escenarios de grupos, verifica membresía del mismo SKU por tenant y tasa cambiaria ausente. Cálculos: 100/36,50→2,7397 USD; 24−6=18 UND; factor 12→1,5 cajas disponibles. Mutación de sentido de tasa detectada. Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado.
| `tests/test_email_queue_durability.py` | CTM/API: persistencia e entrega parcial de cola de correos | 4 | 2 | 2 | 0 | 0 | 0 | 0 | 4 | audited | Baseline 4 passed/8.99 s; tras cambios y restaurar mutación, el archivo con dos suites de retry O2C: 11 passed/12.27 s. Aserciones de fallo SMTP identifican destinatario en el resultado; commits/estado observados desde sesión nueva. Mutación quitando commit previo a SMTP detectada. Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado.
| `tests/test_email_queue_identifier_validation.py` | Seguridad/API: prevenir inyección de líneas con ID de cola hostil | 6 | 0 | 6 | 0 | 0 | 0 | 0 | 6 | audited | Baseline 6 passed/9.88 s; final 6 passed/10.87 s. Conserva LF, CRLF, NUL, traversal, vacío y longitud excesiva; elimina assertion genérica de ausencia de cualquier newline en logs, mantiene rechazo explícito del marcador malicioso. Mutación que quitó el guard falla por mensaje de validación distinto. Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado.
| `tests/test_entity_crud_validation.py` | R2R/admin: identidad y lifecycle HTTP de entidades en Desktop/Cloud | 11 | 11 | 0 | 0 | 0 | 0 | 0 | 11 | audited | Baseline 11 passed/12.44 s; tras mutaciones restauradas y con validación de desactivación relacionada: 16 passed/13.80 s (4 advertencias de longitud JWT preexistentes). KEEP 11; prueba identidad, atomicidad visible del rechazo y bloqueo Cloud. Mutación de persistencia correcta detectada; bypass interno fue absorbido por fallback de integridad manteniendo contrato. Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado; sin cambios al archivo/producto y sin commit.
| `tests/test_entity_edit_deactivation.py` | R2R/admin: impedir quedar sin entidad activa en Desktop | 5 | 1 | 4 | 0 | 0 | 0 | 0 | 5 | audited | Baseline 5 passed/11.49 s con 4 advertencias por SECRET_KEY de 19 bytes; final 5 passed/12.05 s sin advertencias tras aumentar la clave del fixture. Grupo con edición/identidad 16 passed/13.85 s. Mutación de límite `<= 1` detectada. Mensajes EN del catálogo compilado conservados. Black/Ruff/Flake8/mypy/pydocstyle OK; pylint no instalado.
| `tests/test_entity_set_default_missing.py` | R2R/admin: entidad predeterminada | 3 | 1 | 1 | 0 | 1 | 0 | 0 | 2 | audited | Baseline 3 passed; posterior y relacionadas 13 passed. Se elimina un 404 duplicado frente a rutas CRUD y se verifica que un 404 no altere `(id, default, status)`. Mutación de transición de estado detectada. Black/Ruff/Flake8/mypy/pydocstyle pasan; Pylint no se ejecutó para esta fila. Commit `44f7b23f`; Refs: #1787/#1770. |
| `tests/test_exchange_rate_duplicate_edit.py` | CTM/multimoneda: unicidad y protección de tasas históricas | 10 | 9 | 1 | 0 | 0 | 0 | 0 | 10 | audited | Baseline 9 passed/1 skip en SQLite; final 10 passed con PostgreSQL real, relacionado de formularios 11 passed/1 skip en xdist. Mantiene 9 contratos de altas/ediciones, conflicto, historial GL/revaluación y éxito; REFACTOR concurrencia para observar bloqueo funcional mediante `pg_stat_activity`, no inspeccionar texto SQL. Fixtures GL balanceadas: 1 USD × 37 NIO/USD = 37 NIO por cada lado. Mutación quitando lock detectada: la actualización tras esperar devolvió 302 de éxito en vez de rechazar la tasa ya usada; fuente restaurada. Black/Ruff/Flake8/mypy/pydocstyle pasan; Pylint ejecutado con 6 hallazgos preexistentes del archivo (resultado base 9.73/10 y actual 9.79/10); commit `4e0585d5`; Refs #1763/#546. |
| `tests/test_exchange_rate_form_preserved.py` | CTM/API: conservar valores tras rechazo de formulario de tasa | 2 | 0 | 2 | 0 | 0 | 0 | 0 | 2 | audited | Baseline 2 passed/10.67 s; posterior 2 passed/9.40 s; junto al archivo de altas/edición 11 passed/1 skip. Añade error de dominio, snapshot exacto sin persistencia en alta, tasa/fecha en GET y POST, y persistencia completa sin borrado manual (snapshot SQLite por worker). Mutación que omitió el valor del campo detectada. Black/Ruff/Flake8/mypy/pydocstyle/Pylint pasan. Commit `6efe681a`; Refs #1956. |
| `tests/test_exchange_rate_import_errors.py` | CTM/importaciones: errores de decodificación CSV | 2 | 1 | 1 | 0 | 0 | 0 | 0 | 2 | audited | Baseline 2 passed/10.09 s; final con formulario relacionado 4 passed/11.54 s. Mantiene error de dominio del parser y refuerza la ruta con snapshot exacto de filas (count ya era débil ante mutaciones in-place); usa `usefixtures` para evitar argumento-fixture sin usar. Mutación del handler Unicode hizo fallar ambos casos. Black/Ruff/Flake8/mypy/pydocstyle/Pylint pasan (10/10). Commit `a9de811e`; Refs #1765. |
| `tests/test_exchange_rate_list_precision.py` | CTM/multimoneda: precisión visible de tasa de cambio | 1 | 0 | 1 | 0 | 0 | 0 | 0 | 1 | audited | Baseline 1 passed/7.42 s; final 1 passed/9.74 s. Sustituye fecha aleatoria por 2099-01-01 y exige equivalencia+fecha de la fila, además de rechazar la visualización redondeada. Cálculo independiente: 37.123456789 a 4 decimales = 37.1235; no se admite perder los 5 decimales restantes. Mutación de formato a cuatro decimales falla. Black/Ruff/Flake8/mypy/pydocstyle/Pylint pasan (10/10). Commit `cd0efb97`; Refs #2163. |
| `tests/test_exchange_revaluation_cancellation_contract.py` | R2R/multimoneda: motivo de rechazo de anulación genérica de revaluación | 2 | 1 | 0 | 0 | 1 | 0 | 0 | 1 | audited | Baseline 2 passed/8.21 s; final junto con ruta de acción y controles de anulación: 11 passed/13.95 s. KEEP el rechazo del servicio genérico y la ausencia de cambios de journal/GL; REMOVE la mutación ORM directa de metadatos de void, cubierta por el flujo real de `ExchangeRevaluationService.void` con controles activos y reversas en `test_exchange_revaluation_internal_controls.py`. Mutación que quitó el guard perdió el mensaje de derivación al flujo dedicado y falló. Black/Ruff/Flake8/mypy/pydocstyle/Pylint pasan, 10/10. Commit pendiente; Refs #1313. |
| `tests/test_exchange_revaluation_historical_balance.py` | R2R/multimoneda: valor en libros al corte histórico de revaluación | 1 | 0 | 1 | 0 | 0 | 0 | 0 | 1 | audited | Baseline 1 passed; final 1 passed. Escenario balanceado: factura 100 USD × 36 NIO/USD = 3.600 NIO, ajuste previo +100 y corrida futura +100; saldo al 31-octubre = 3.700 NIO. Mutación del filtro de fecha dio 3.800 y falló; producto restaurado byte por byte. Black/Ruff/Flake8/mypy/pydocstyle/Pylint pasan. Sin cambio productivo; commit `02a54412`. |
| `tests/test_exchange_revaluation_historical_payments.py` | R2R/multimoneda: saldo de AR histórico ante pago posterior al corte | 3 | 0 | 3 | 0 | 0 | 0 | 0 | 3 | audited | Baseline 3 passed/12.13 s; con el archivo adicional de casos AP/multilibro: 8 passed/11.05 s y 8 passed/11.58 s en validación final. GL balanceado: factura Dr AR/Cr ventas 1.000; cobro Dr caja/Cr AR 400; saldo 600 al incluirlo. Relación existe desde antes del corte pero PaymentEntry y su GL se contabilizan el 15-junio; saldo al 31-mayo permanece 1.000. Quitar solo uno de los dos filtros temporales sobrevive por el otro guard; retirar ambos produce 600 y hace fallar dos pruebas. Código productivo restaurado byte por byte. Linters pasan (Pylint 10/10); sin cambio productivo. Commit `5c76e1c9`. |
| `tests/test_exchange_revaluation_historical_payments_extra.py` | R2R/multimoneda: AP, saldos por libro y estados cancelados/revertidos al corte | 5 | 0 | 5 | 0 | 0 | 0 | 0 | 5 | audited | Baseline 5 passed/11.21 s; final con archivo AR relacionado 8 passed/10.73 s. Fixtures ahora registran vouchers balanceados en transacción única, pago AP con ID real y ambas representaciones del cobro: 400 NIO y 80 USD a 5 NIO/USD. Balances al corte: AP 1.000→600, NIO 1.000→600, USD 200→120. Anulación intraperíodo y reversión interperíodo preservan 1.000 antes del evento y quedan sin saldo abierto después, con tombstone y contraasientos append-only. Mutación que mezcló libros devuelve 1.200 en vez de 1.000. Linters pasan (Pylint 10/10); sin cambio productivo. Commit `23a2a198`. |
| `tests/test_exchange_revaluation_internal_controls.py` | R2R/multimoneda: controles de inmutabilidad y lifecycle de revaluación | 7 | 0 | 7 | 0 | 0 | 0 | 0 | 7 | audited | Baseline 7 passed/12.15 s; final con cancelación genérica y acción de diario: 11 passed/14.35 s. El GL inicial ahora balancea Dr banco 3.600 NIO / Cr apertura 3.600. Se exige cuenta/lado exacto del ajuste: 100 USD × 36.60 − 3.600 = ganancia 60 NIO. El void debe tombstonear originales y enlazar contras exactos y balanceados; la reejecución deja 1 corrida nueva activa y 1 previa anulada. Rechazos de origen ajeno/doble reversa verifican ausencia de filas parciales. Mutaciones de rollback omitido y aceptación de reversa ajena detectadas. Linters pasan, Pylint 10/10; sin cambios productivos. Commit `3ccfb526`. |
| `tests/test_exchange_revaluation_journal_cancel_action_2390.py` | R2R/UI: acciones de journal genérico frente a revaluación | 3 | 1 | 2 | 0 | 0 | 0 | 0 | 3 | audited | Baseline 3 passed/10.78 s; final 3 passed/12.92 s; junto con controles internos y contrato de cancelación genérica 11 passed/15.44 s. Fixture ahora enlaza journal a corrida `ExchangeRevaluation` persistida. El POST verifica estado de ambos documentos y mensaje de rechazo dedicado. Mutación del guard de journal hizo fallar el test por mensaje secundario de “sin entradas GL”; fuente restaurada byte a byte. Black/Ruff/Flake8/mypy/pydocstyle/Pylint pasan (10/10). Sin cálculos monetarios ni cambios productivos. Commit: test: protege cancelación de revaluación; Refs #2390. |
| `tests/test_exchange_revaluation_missing_rate.py` | R2R/multimoneda: falta de tasa y corte mensual segmentado | 7 | 0 | 6 | 0 | 1 | 0 | 0 | 6 | audited | Baseline 7 passed/11.32 s; final 6 passed/12.12 s; con UI y controles internos 16 passed/15.87 s. Fixture GL inicial ahora balancea Dr banco 90 EUR / Cr patrimonio 90 EUR. Se eliminó un test que solo probaba el helper de fechas local; sobreviven las rutas reales de falta de tasa, conversión, estado de cierre y dos segmentos contables. Cálculos: 100 USD × 1,10 = 110 EUR; menos carrying value 90 = 20 EUR; ×40 = 800 NIO. En el mes dividido: 15 EUR ×40 = 600 y 5 EUR ×40 = 200. Mutation que sustituye la falta de tasa por tasa 1 hizo fallar el contrato; restauración byte a byte. Black/Ruff/Flake8/mypy/pydocstyle/Pylint pasan (10/10). Commit: test: balancea escenario de revaluación; Refs #2121 #1157. |
| `tests/test_exchange_revaluation_related_notes.py` | R2R/AR-AP: notas relacionadas en valor contable histórico | 6 | 0 | 6 | 0 | 0 | 0 | 0 | 6 | audited | Baseline 6 passed/10.64 s; final 6 passed/13.70 s; con tasas faltantes y revaluación histórica 17 passed/16.92 s. Fixture de notas y facturas ahora registra contrapartidas GL: ventas con 4101 y compras con 5201, preservando el neto en AR/AP. Recalculo independiente: factura 100 USD ×36=3.600 NIO; nota 25×36=900; neto 2.700. Si nota cancelada/aplicada después del corte, el histórico queda 3.600. Mutation para omitir GL de notas hizo fallar 2.700 esperado (retornó 3.600). Black/Ruff/Flake8/mypy/pydocstyle/Pylint pasan (10/10). Commit: test: balancea GL de notas relacionadas; Refs #1161 #2391. |
| `tests/test_exchange_revaluation_ui.py` | R2R/UI/i18n: filtros, etiquetas, monedas y traducciones de revaluación | 3 | 0 | 3 | 0 | 0 | 0 | 0 | 3 | audited | Baseline 3 passed/9.36 s; final 3 passed; con tasas faltantes 9 passed/13.32 s. Se mantienen contratos de filtrado real `posted`/`voided`, traducción de estado/moneda y catálogos .mo español-inglés; importes del fixture usan Decimal. Mutación que deshabilitó filtro común hizo fallar prueba al devolver ambas corridas en ambos estados. Black/Ruff/Flake8/mypy/pydocstyle/Pylint pasan (10/10). Commit: test: audita filtros de UI de revaluación; Refs #2134. |
| `tests/test_external_counter_company_scope.py` | CTM/numeración: aislamiento de contadores por compañía | 6 | 2 | 2 | 0 | 2 | 0 | 0 | 4 | audited | Baseline 6 passed/10.88 s; final 4 passed/9.74 s; con auditoría y monotonicidad del contador 7 passed/11.13 s. Dos llamadas redundantes al resolver privado se eliminaron; casos de contador propio de mayor especificidad y sin contador elegible ahora usan asignación pública completa. Fixture construye secuencia explícitamente y no llama helper privado. Limpieza manual de logs eliminada porque DB aislada se destruye. Mutación omitiendo filtro company detectada; fuente restaurada byte a byte. Linters completos pasan; Pylint 10/10. Commit: test: aisla contadores por compañía; Refs #2331. |
| `tests/test_external_counter_edit_audit.py` | CTM/auditoría: edición y ajuste de contador externo | 2 | 0 | 2 | 0 | 0 | 0 | 0 | 2 | audited | Baseline 2 passed/9.21 s; final 2 passed/9.26 s; con pruebas de compañía y monotonicidad 7 passed/13.30 s. Migradas a `entorno_contable_aislado`; se eliminó borrado explícito de contador/evidencia auditada. El ajuste valida actor junto a anterior/nuevo/motivo; edición general conserva 10 y no genera auditoría pese a POST de 999. Mutación omitiendo insert audit_log detectada. Black/Ruff/Flake8/mypy/pydocstyle/Pylint pasan (10/10). Commit: test: preserva auditoría de contadores; Refs #1733. |
| `tests/test_external_counter_monotonic_2371.py` | CTM/numeración: last_used monotónico bajo escritura concurrente | 1 | 0 | 1 | 0 | 0 | 0 | 0 | 1 | audited | Baseline 1 passed/8.30 s; final 1 passed/7.55 s; junto a company-scope y audit 7 passed/12.74 s. Se conserva carrera controlada con Barrier/Event y dos sesiones reales sobre SQLite local; exactitud de 2 usos persistidos afirmada. Mutation quitando predicado monotónico dejó `last_used=12` tras confirmar 15 y luego 12; test falló; fuente restaurada byte a byte. Black/Ruff/Flake8/mypy/pydocstyle/Pylint pasan (10/10). No se probó PostgreSQL en esta corrida local. Commit: test: conserva máximo monotónico de contador; Refs #2371. |
| `tests/test_external_number_atomicity.py` | CTM/numeración: atomicidad de folio interno y externo | 4 | 0 | 4 | 0 | 0 | 0 | 0 | 4 | audited | Baseline 4 passed/12.11 s; final 4 passed/10.63 s; con validación de prefijos y aislamiento de compañía 10 passed/12.37 s. Fixture dejó de llamar helper privado y ahora declara Sequence/SeriesSequenceMap como datos; se conserva validación pública, duplicado conocido, colisión única concurrente simulada y éxito con folios independientes. Mutation cambió el manejo de `IntegrityError`; el duplicado que llega tras validación causó error SQL no traducido y falló el contrato. Código restaurado byte a byte. Black/Ruff/Flake8/mypy/pydocstyle/Pylint pasan (10/10). Commit: test: protege atomicidad de numeración; Refs #2332. |
| `tests/test_external_number_prefix_validation.py` (eliminado) | CTM/numeración: validación de prefijo | 2 | 0 | 0 | 0 | 2 | 0 | 0 | 0 | audited | Baseline 2 passed/7.94 s. REMOVE 2: ambos llamaban helper privado sin validar asignación integral y duplicaban contratos de `test_external_number_atomicity.py` (prefijo inválido sin consumir/reintento; prefijo válido actualiza uso y sugerencia). Tras eliminarlo, atomicidad + aislamiento de compañía: 8 passed/12.05 s. Sin pérdida de contrato; el caso que queda verifica además folio interno, logs, colisión de constraint y sesión recuperable. Commit: test: consolida validación de prefijos; Refs #1580 #2332. |
| `tests/test_external_validation_base_url.py` | Seguridad/configuración/impresión: URL pública de validación | 13 | 0 | 13 | 0 | 0 | 0 | 0 | 13 | audited | Baseline 13 passed/10.93 s; final + formulario admin relacionado 14 passed/11.10 s. Se conservan los escenarios; agrega docstrings y elimina args de fixtures no utilizados en prueba de msgid. Mocks solo aíslan persistencia; validación URL es real, inválidas no guardan valores ni hacen commit. Casos cubren JS/FTP, credenciales, query/fragment delimitadores vacíos y fallback de config guardada. Mutation quitando control query/fragment hizo fallar cinco entradas. Black/Ruff/Flake8/mypy/pydocstyle/Pylint pasan; Pylint 10/10. Commit: test: audita URL base de validación externa; Refs #2131. |
| `tests/test_financial_report_export_validation.py` | R2R/API: formatos de descarga de reportes financieros | 21 | 12 | 9 | 0 | 0 | 0 | 0 | 21 | audited | Baseline 21 passed/11.25 s; final 21 passed/11.61 s; con agrupación y período 34 passed/15.07 s. CSV confirma MIME, adjunto y contenido no vacío; XLSX además firma ZIP; vistas sin export verifican título de negocio. Doce valores inválidos siguen rechazados para las tres rutas. Mutación permitiendo formatos desconocidos hizo devolver HTTP 200 en los 3 reportes y falló. Black/Ruff/Flake8/mypy/pydocstyle/Pylint pasan (10/10). Commit: test: valida descargas de reportes financieros; Refs #2192. |
| `tests/test_financial_report_grouping.py` | R2R: agrupación del detalle de movimientos GL | 4 | 2 | 2 | 0 | 0 | 0 | 0 | 4 | audited | A/B/A conserva 2 bloques, orden y subtotales; esperado 10+5=15.00, B=7.00; continuación redondea subtotal completo 2.0098 NIO a 2.01. Baseline 4 passed/10.00 s; final 4 passed/9.32 s; relacionados (grouping, export y saldos iniciales) 39 passed/13.43 s. Mutación de agrupación consecutiva detectada por 2 pruebas. Black/Ruff/Flake8/mypy/pydocstyle/Pylint pasan; commit: `test: verifica subtotales de agrupacion GL` (`Refs: #2189`). |
| `tests/test_financial_report_hierarchy_template.py` | R2R: árbol y drilldown de reportes | 2 | 1 | 1 | 0 | 0 | 0 | 0 | 2 | audited | Baseline 2 passed/7.85 s; final 2 passed/8.23 s; junto con agrupación GL 6 passed/9.64 s. Quitada assertion superficial de ruta del script; se conserva sección/enlace y aislamiento de árbol entre grupos. Mutación que asigna ambos grupos a `group-0` hizo fallar conteo de scopes. Linters black/ruff/flake8/mypy/pydocstyle/pylint pasan; commit: `test: protege scopes del arbol financiero` (`Refs: #2195 #2196`). |
| `tests/test_financial_report_ledger_validation.py` | R2R/RBAC: alcance y selección del ledger en reportes | 15 | 9 | 6 | 0 | 0 | 0 | 0 | 15 | audited | Baseline 15 passed/11.35 s; final 15 passed/11.72 s; con validación de período 24 passed/11.51 s. Rechazo 400 y selección por código/ID/default con moneda observada. Mutación omitiendo validación de entrada: los 3 casos multiempresa detectaron HTTP 200. Una mutación de un predicado aislado sobrevivió por otra defensa del servicio. Black/Ruff/Flake8/mypy/pydocstyle/Pylint pasan 10/10; commit `test: valida alcance de ledger en reportes` (`Refs: #2194`). |
| `tests/test_financial_report_period_validation.py` | R2R: período contable para reportes GL | 9 | 9 | 0 | 0 | 0 | 0 | 0 | 9 | audited | 9 passed en línea base/13.29 s; junto con validación ledger 24 passed/11.51 s. Inexistente y ajeno rechazados en tres rutas; período válido por ID/nombre aceptado. Al omitir temporalmente `_validate_requested_period`, los seis rechazos devolvieron 200 y fallaron. Sin cambios de prueba/producto; se registra auditoría en commit docs `docs: registra auditoria de periodos` (`Refs: #1248`). |
| `tests/test_financial_report_section_labels.py` | R2R: etiquetas del estado de flujo de efectivo | 4 | 0 | 3 | 1 | 0 | 0 | 0 | 3 | audited | Se consolidó el caso separado y duplicado de `operating`; 3 labels exactas (Operación, ACTIVIDADES DE INVERSIÓN, ACTIVIDADES DE FINANCIAMIENTO). Baseline 4 passed/8.75 s; final 3 passed/8.15 s; con estado de flujo 5 passed/9.61 s. Mutación de etiqueta operating detectada. Linters pasan 10/10; commit `test: verifica etiquetas del flujo de efectivo` (`Refs: #2193`). |
| `tests/test_fiscal_closing_cancel_permission.py` | R2R/RBAC: autorización de anulación de cierre fiscal | 4 | 1 | 3 | 0 | 0 | 0 | 0 | 4 | audited | Baseline 4 passed/11.27 s; final 4 passed/12.11 s; grupo relacionado 10 passed/11.59 s. Rechazo confirma status/fecha/actor/motivo intactos y cero GL; UI verifica acción real solo para admin; traducción en catálogo. Mutación del guard dio 302 y fue detectada. Linters pasan 10/10; commit `test: protege permiso de cierre fiscal` (`Refs: #1786`). |
| `tests/test_fiscal_engine_country_filter.py` | Fiscal: alcance de reglas por país | 5 | 4 | 0 | 1 | 0 | 0 | 0 | 4 | audited | Se retiró el caso NI con solo regla HN, duplicado por NI con reglas general + HN. Base 100 NIO: 10% = 10; NI/None total 10, HN agrega 15 y totaliza 25. Preview NI excluye HN y conserva total 100. Baseline 5 passed/9.22 s; final 4 passed/9.52 s; relacionados 20 passed/12.88 s. Mutación de país aplicada indiscriminadamente falló NI/None. Linters pasan 10/10; commit `test: simplifica filtro de país fiscal` (`Refs: #1634`). |
| `tests/test_fiscal_item_category_condition.py` | Fiscal: restricción de impuestos por categoría y snapshot | 16 | 13 | 2 | 0 | 1 | 0 | 0 | 15 | audited | Se retiró test estructural de persistencia que duplicaba el round-trip de snapshot; la normalización de entrada permanece sin inyectar datos legacy. Snapshot ahora discrimina categoría gravada/no gravada: subtotal150, base100, 15%=15, total165. Baseline 16 passed/10.03 s; final15 passed/9.08 s; relacionados45 passed/14.09 s. Mutación que omite categoría dio base150 y falló. Linters 10/10; commit `test: audita categoría fiscal y snapshot` (`Refs: #1353`). |
| `tests/test_fiscal_manual_rule_duplicates.py` | Fiscal: unicidad de identificadores para líneas manuales en preview, cálculo, snapshot y motor | 6 | 6 | 0 | 0 | 0 | 0 | 0 | 6 | audited | Baseline/final: 6 passed en 10.06 s con xdist. Se conservan los rechazos de duplicados en cuatro entradas (preview, total, persistencia y motor), ausencia de evidencia persistida en rechazo y controles positivos para líneas distintas. Recalculo: 100 + 10 + 20 = 130 NIO. Sin defecto ni cambios de pruebas/producto; commit de registro `5e2a158d`; Refs: #1008. |
| `tests/test_fiscal_merge_strategy_1634.py` | Fiscal: precedencia/acumulación de reglas y flag de capitalización de inventario | 15 | 14 | 1 | 0 | 0 | 0 | 1 | 16 | audited | Baseline 15 passed/8.97 s; final 16 passed/10.18 s; grupo relacionado 44 passed/13.35 s. REFACTOR elimina oráculos privados para snapshot y usa preview/persistencia/reconstrucción; ADD separa el round-trip manual. Cálculos: 100×15%=15; 100×8%=8; append=23; conceptos independientes=20; prevalencia item=5; exclusión=0; categoría+global=23; preview override=8/108. Mutación que fuerza flag de inventario falso al persistir falló en ambos round-trips. Black/Ruff/Flake8/mypy/pydocstyle pasan; Pylint informa R0913 preexistente en builder `_rule` (11 argumentos), puntuación 9.93/10. Commit `e6857205`; Refs: #1634. |
| `tests/test_fiscal_missing_account_1549.py` | R2R/fiscal: impedir asientos sin cuenta para impuestos con importe | 4 | 2 | 2 | 0 | 0 | 0 | 0 | 4 | audited | Baseline 4 passed/9.81 s; final 4 passed/8.62 s. Resultado positivo verifica impuesto crédito 10 y AR débito 10, ambos exactos y balanceados. Exento cero afirma salida vacía. El fixture capitalizable ahora mantiene coherentes affects_inventory y subtotales fiscal/capitalizable. Mutación que omitió el error detectada por los dos rechazos. Black/Ruff/Flake8/mypy/pydocstyle/Pylint pasan (10/10); commit `f3d71ddb`; Refs: #1549/#2410. |
| `tests/test_fiscal_non_finite_validation.py` | Fiscal: rechazar NaN/sNaN/Infinity en cálculo, preview, creación de reglas y snapshot | 23 | 3 | 20 | 0 | 0 | 0 | 10 | 33 | audited | Baseline 23 passed/11.07 s; final 33 passed/19.39 s; 70 pruebas relacionadas pasan juntas. Los tests directos de conversores privados se sustituyeron por fronteras funcionales y se ampliaron campos realmente aceptados; preview de concepto duplicado ahora comprueba total110. NaN/sNaN/±Infinity no contaminan el engine y dejan error único. Mutación quitando finitud del preview causó InvalidOperation no controlada en las tres entradas y fue detectada. Linters 10/10; commit `e3a88389`. |
| `tests/test_fiscal_payload_rule_applicability.py` | Fiscal: impedir payloads que incluyan u omitan reglas no aplicables | 8 | 7 | 1 | 0 | 0 | 0 | 0 | 8 | audited | Baseline 8 passed/12.26 s; final 8 passed/11.48 s; grupo con filtros de país, merge y duplicados: 34 passed/15.29 s. El snapshot de regla extranjera ahora comprueba cero resumen/líneas parciales. Cálculo positivo: base100 NIO + 15%=115. Mutación que ignoró el filtro de país falló en los dos caminos HN→NI. Linters 10/10; commit `5cfc8461`. |
| `tests/test_fiscal_payment_resolution_2431.py` | CTM/fiscal/AP: reglas de pago, retención y snapshot histórico hasta GL | 11 | 1 | 10 | 0 | 0 | 0 | 0 | 11 | audited | Baseline 11 passed/15.81 s; final 11 passed/15.50 s; con settlement flag, motor y base de retención: 28 passed/18.55 s. Añade importes de cobro4→104 y moneda USD omitida7→107; los 7 casos de override inválido conservan la retención general válida. El GL usa pasivo de retención: Dr AP100/Cr banco90/Cr impuesto retenido10. Mutation de ignorar snapshot produce posting desbalanceado. Black/Ruff/Flake8/mypy/pydocstyle pasan; Pylint deja R0913/R0914 preexistentes, 9.90/10. Commit `d5b6ea5a`. |
| `tests/test_fiscal_persistence_single_engine_2432.py` | Fiscal: snapshot único para cálculo, replay, copia y rechazo atómico | 7 | 4 | 2 | 0 | 1 | 0 | 0 | 6 | audited | Baseline 7 passed/11.60 s; final 6 passed/13.28 s; relacionado con categorías/merge 45 passed/14.73 s. Eliminado un test que inspeccionaba texto fuente y prohibía helpers privados; los contratos de resultado permanecen en persistencia/cálculo reales. Test de rechazo ahora confirma mismo ID/valores de resumen y líneas antes y después del rollback. Aritmética: fixed12; settlement10%×100=10/0; snapshot histórico10%×100=10; IVA10+retención20%×(100+10)=22, total88. Mutation de borrar snapshot antes de validar falló. Linters pasan salvo R0913 preexistente de `_rule`, 9.93/10. Commit `023042df`. |
| `tests/test_fiscal_preview_company_scope.py` | RBAC: alcance de compañía en preview fiscal | 7 | 6 | 1 | 0 | 0 | 0 | 0 | 7 | audited | Línea base 7 passed; final 7 passed. El payload ahora usa `qty`/`rate` y el acceso autorizado comprueba subtotal/total100; mutación de guardia detectada por los cuatro casos extranjeros. Black, mypy, Ruff, Flake8 y pydocstyle OK; Pylint 9.38/10 por advertencias pytest fixture naming ya presentes. Commit pendiente. |
| `tests/test_fiscal_preview_document_type_1437.py` | Fiscal: perfiles y payload de nota de crédito | 8 | 8 | 0 | 0 | 0 | 0 | 0 | 8 | audited | 8 passed baseline en 11.50 s; sin cambios. Tres formularios exponen tipo documental real; tres perfiles confirman evento fiscal; preview5% sobre100=105 y descuento10% total90. Black, mypy, Ruff, Flake8 y pydocstyle OK; Pylint9.72 con dos fixture naming warnings. |
| `tests/test_fiscal_preview_error_contract.py` | API: errores funcionales de preview fiscal | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 1 | audited | Baseline 1 passed en 8.61 s; sin cambios. Aísla salida del motor para comprobar HTTP422 y preservación exacta del error. Black, mypy, Ruff, Flake8, Pylint10/10 y pydocstyle OK. |
| `tests/test_fiscal_settlement_flag_1275.py` | Settlement: impuesto fiscal que afecta el pago | 4 | 1 | 1 | 0 | 2 | 0 | 0 | 2 | audited | Final2 passed; junto con persistencia fiscal y motor contable relacionados,19 passed. Se añadió efectivo neto90 al escenario completo y se retiraron caso falso que no pasaba regla al motor y prueba privada de `_to_context` cubierta por E2E. Todos los linters pasan; Pylint10/10. |
| `tests/test_fiscal_single_engine_1686.py` | Fiscal: cálculo y snapshot de plantillas | 8 | 6 | 1 | 0 | 1 | 0 | 0 | 7 | audited | Baseline8 passed en13.33 s; final7 passed en13.15 s; relacionados con snapshots, posting de plantillas y mixed taxes16 passed. Quitada inspección de source y spy de engine; se comprueban resultados públicos exactos. Linters limpios, Pylint10/10. |
| `tests/test_fiscal_year_closing_classification_case.py` | R2R: clasificaciones de cuentas de cierre fiscal | 1 | 0 | 1 | 0 | 0 | 0 | 0 | 1 | audited | 1 passed antes y después (final11.90 s). Se refuerza de presencia de códigos a saldo exacto−10 por cuenta; SQLite real. Black/mypy/Ruff/Flake8/pydocstyle y Pylint10/10 pasan. |
| `tests/test_fiscal_year_closing_company_scope.py` | R2R/RBAC: listado de comprobantes de cierre por compañía | 5 | 5 | 0 | 0 | 0 | 0 | 0 | 5 | audited | Baseline5 passed en13.37 s; final5 passed en12.13 s. Cinco contratos de alcance, filtro403, administración, voucher vs ejercicio, link ID e importe/fecha permanecen significativos. Se corrigió docstring que afirmaba paginación no probada. Linters pasan salvo Pylint9.45 por cinco `W0621` de argumentos fixture pytest. |
| `tests/test_fiscal_year_duration.py` | R2R: límite de doce períodos y años fiscales cortos | 11 | 9 | 1 | 0 | 1 | 0 | 0 | 10 | audited | Baseline11 passed en11.65 s; final10 passed en13.73 s. Se prueba continuidad en 12 períodos y persistencia para años de3/6 meses; se retira test exclusivo del helper de limpieza. Relacionados aún pendientes de auditoría individual. Black/mypy/Ruff/Flake8/pydocstyle y Pylint10/10. |
| `tests/test_fiscal_year_period_validation.py` | R2R: año fiscal sellado y excepciones de cierre | 6 | 4 | 2 | 0 | 0 | 0 | 0 | 6 | audited | Baseline6 passed en9.74 s; final6 passed en12.37 s. Años fijos2025/2026; control positivo confirma numeración en año abierto antes de probar bloqueo de manual en año sellado. Black/mypy/Ruff/Flake8/pydocstyle/Pylint10/10. |
| `tests/test_fiscal_year_range_concurrency.py` | R2R: concurrencia de rangos fiscales por compañía | 4 | 2 | 2 | 0 | 0 | 0 | 0 | 4 | audited | Baseline4 passed en9.24 s; final4 passed en12.49 s con SQLite/xdist. Se afirman rangos persistidos para compañías diferentes y para el ganador de ediciones solapadas. Mutation que elimina el lock dejó crear ambos años y el caso falló. Todos los linters pasan; Pylint10/10. |
| `tests/test_fiscal_year_reversed_range.py` | R2R: rechazos de rangos fiscales inválidos y solapados | 5 | 3 | 2 | 0 | 0 | 0 | 0 | 5 | audited | Baseline5 passed en10.55 s; final5 passed en14.22 s. Dos pruebas de alta/edición invertidas ahora usan IDs únicos y cleanup `finally`, evitando contaminación si falla una assertion. Todos los linters pasan; Pylint10/10. |
| `tests/test_flow_evidence_append_only.py` | Document Flow/R2R: inmutabilidad de evidencia y transiciones operativas | 40 | 36 | 4 | 0 | 0 | 0 | 0 | 40 | audited | Baseline40 passed en20.44 s; final40 passed en30.48 s; relacionados `test_structural_integrity_guards.py` + archivo:130 passed. Los36 casos de matriz mantienen protección ORM/Core/SQL textual × update/delete × 3 tablas × Desktop/Cloud. Cuatro escenarios parametrizados fortalecen caches derivados (recepción2/factura5, entrega2/factura1) y transiciones autorizadas, verificando persistencia tras rechazo. Se recalculó el significado 2-way: received_qty=ordenada5; no se detectó discrepancia. Black/mypy/Ruff/Flake8/pydocstyle/Pylint10/10 pasan. Cambios de prueba sin core. |
| `tests/test_flow_evidence_postgresql_runtime_role.py` | PostgreSQL Cloud: privilegios mínimos del rol runtime | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 1 | audited | Baseline: 1 skipped en7.94 s; faltan las URLs `CACAO_TEST_PG_OWNER_URL` y `CACAO_TEST_PG_RUNTIME_URL`. Contrato y SQL contrastados con `docs/cloud/internal-controls.md`; Black/mypy/Ruff/Flake8/Pylint10/10/pydocstyle pasan. La limitación del entorno PostgreSQL se registra sin bloquear avance, pero el probe requiere ejecución en CI PostgreSQL con roles aislados. Sin cambio ni commit de prueba. |
| `tests/test_form_line_indexes.py` | Formularios: extracción de índices y líneas en grillas con huecos | 3 | 2 | 1 | 0 | 0 | 0 | 0 | 3 | audited | Baseline3 passed en10.13 s; final3 passed en10.69 s. Conserva Request.form real, ausencia de familia y el resultado funcional de `form_line_items` para un hueco; se elimina assertion duplicada de `form_line_indexes` en el caso explícito. Contrato de índices numéricos, aliases únicos y filas vacías. Linters completos OK; commit `a4330eeb`. |
| `tests/test_generated_identifier_scope.py` | Numeración: unicidad de folios por compañía, tipo y claves globales | 6 | 6 | 0 | 0 | 0 | 0 | 0 | 6 | audited | Baseline6 passed en10.07 s; final6 passed en12.17 s. Cubre folios iguales entre compañías, rechazo dentro de compañía/tipo aunque cambie la serie, separación por tipo, unicidad global interna y generación concurrente por compañías. El caso sin índice parcial conserva el fallback de unicidad del servicio; es simulación en SQLite y no sustituye backend MySQL real. Renombres Pylint (unicode local y convenciones pytest); checks completos OK. Commit `cf98459e`. |
| `tests/test_gl_bank_candidate_lock_concurrency.py` | CTM/R2R: posteo GL espera lock de conciliación bancaria | 1 | 0 | 1 | 0 | 0 | 0 | 0 | 1 | audited | Baseline SQLite: 1 skipped (requiere DB externa); baseline PostgreSQL real: 1 passed, aunque el test ocultaba excepción de datos inválidos. Tras refactor, PostgreSQL1 passed en18.98 s y checks completos pasan. Se reemplazó sleep con señal SQL de intento de lock, ahora propaga errores del worker, incluye fecha obligatoria y confirma dos líneas GL persistidas con debe/haber1. Commit `75f0bc5c`. |
| `tests/test_gl_interperiod_reversal_scope.py` | R2R: alcance de anulaciones y reversiones GL en reportes | 4 | 0 | 4 | 0 | 0 | 0 | 0 | 4 | audited | Baseline4 passed en12.05 s; final4 passed en10.32 s; grupo con analytics, conciliación bancaria y forecast9 passed en16.42 s. Todas las fixtures de ledger ahora son contrapartida doble; inversión de la reversa de gasto corregida de débito10/+10 a crédito10/−10 y presupuesto público lo confirma. Se reemplazaron accesos a queries privados por reportes públicos y se afirma diferencia de balanza0 en mayo/junio. Black/mypy/Ruff/Flake8/Pylint10/10/pydocstyle OK; sin cambios al producto. Commit `f6c00f57`. |
| `tests/test_gl_legacy_removed.py` | GL manual: retiro de rutas legacy y comprobantes HTTP canónicos | 5 | 2 | 2 | 0 | 1 | 0 | 0 | 4 | audited | Línea base 5 passed; final 4 passed. Eliminada comprobación redundante de 200; el formulario expone su payload y el comprobante publicado aparece en la lista. Black/mypy/Ruff/Flake8/Pylint10/pydocstyle pasan; commit `382d13f3`. |
| `tests/test_heroku_buildpack_contract.py` | Despliegue Heroku: artefactos de buildpack y configuración | 8 | 6 | 2 | 0 | 0 | 0 | 1 | 9 | audited | Baseline 8 passed; final 9 passed, también 11 junto con el contrato PostgreSQL/Compose. Hook `post_compile` ahora se ejecuta con `pip` de prueba y compila los catálogos en `tmp_path`; se comprueba abortar al fallar pip. TOML leído semánticamente; checks completos pasan; commit `10830758`. |
| `tests/test_hierarchy_attribute_refresh.py` | R2R: recálculo observable de atributos de jerarquía | 3 | 0 | 3 | 0 | 0 | 0 | 0 | 3 | audited | Baseline 3 passed/16.76 s; final 3 passed/23.72 s. Quitada aserción sobre `_for_update_arg`; el caso fuerza relación `children` cacheada y verifica nivel/ruta tras agregar un hijo; casos profundos Unit/Project verifican path completo de 1.050 nodos. Checks completos pasan; commit `d424c560`. |
| `tests/test_home_company_periods_scope.py` | Cloud/RBAC: aislamiento de períodos contables en portada | 2 | 0 | 2 | 0 | 0 | 0 | 0 | 2 | audited | Baseline 2 passed/10.78 s; final 2 passed/10.45 s. El período de compañía no autorizada usa fechas exclusivas; HTML del lector excluye ID, nombre y ambas fechas, mientras el admin con grants observa el conjunto autorizado. Checks completos pasan; commit `14f5f820`. |
| `tests/test_i2f_uom_editing.py` | I2F: conversión UOM y conservación de borradores de inventario | 8 | 3 | 5 | 0 | 0 | 0 | 0 | 8 | audited | Baseline 8 passed/11.33 s; final 8 passed/13.82 s. Factores se comparan como Decimal y unidades sin depender del orden; asserts de conciliación más completos y `remarks` se relee tras commit. Cálculo 2 BX×12=24 EA, importe 10; el posteo deriva tasa desde importe/cantidad base pese a escala4 en tasa guardada. Checks completos pasan; commit `78a42f65`. |
| `tests/test_import_account_hierarchy_concurrency.py` | Importaciones/R2R: serialización del importador contra jerarquía contable | 1 | 0 | 1 | 0 | 0 | 0 | 0 | 1 | audited | Baseline 1 passed/11.10 s; final 1 passed/13.19 s; importación/validación de jerarquía relacionada 17 passed/12.71 s. Sustituida señal prematura de hilo por evento SQL del intento de lock (SQLite/PostgreSQL/MySQL); datos de empresa/cuenta/moneda únicos y cleanup. Checks completos pasan; commit `174d990e`. |
| `tests/test_import_bank_period_end_date_1472.py` | Importaciones/CTM: límites inclusivos del período en extractos | 7 | 1 | 6 | 0 | 0 | 0 | 0 | 7 | audited | Baseline 7 passed/11.33 s; final 7 passed/16.90 s. La fecha abierta de inicio/final ahora requiere cero errores de validación y un período cerrado se rechaza desde el adapter además del helper. Fechas: 1-oct y 31-oct incluidas; 1-nov excluida. Black, mypy, Ruff, Flake8, Pylint10/10 y pydocstyle pasan; commit `0d206011`. |
| `tests/test_import_batch_resumable_checkpoints_1062.py` | Importaciones: recuperación durable e identidad de fuente del lote | 2 | 0 | 2 | 0 | 0 | 0 | 0 | 2 | audited | Baseline 2 passed/10.05 s; final 2 passed/11.17 s. La fuente modificada ahora conserva el esquema del CSV para alcanzar el rechazo por fingerprint; se verifica error de dominio, evidencia checkpoint intacta, fuente sin reemplazar y ausencia del nuevo tercero. Reanudación confirma dos checkpoints únicos con fingerprint original y sin duplicar el primer tercero. Black, mypy, Ruff, Flake8, Pylint10/10 y pydocstyle pasan; commit `35925a9f`. |
| `tests/test_import_batch_revalidation_1393.py` | Importaciones: revalidación, reemplazo y carrera entre upload/validación | 5 | 3 | 1 | 1 | 0 | 0 | 0 | 4 | audited | Baseline 5 passed/11.27 s; final archivo + CSRF 12 passed/18.39 s. Retirada inspección de cadenas del template y el GET real verifica acciones upload/validate en estados2 y7; conserva carreras determinísticas en ambas órdenes; upload confirma reset del lote y archivo de error anterior no-current. Linters completos pasan; Pylint10/10; commit `28470590`. |
| `tests/test_import_batch_started_at_lifecycle.py` | Importaciones: ciclo de vida de started_at en validar, ejecutar y recovery | 4 | 0 | 3 | 0 | 1 | 0 | 0 | 3 | audited | Baseline 4 passed/10.88 s; final 3 passed/11.06 s; relacionados recovery/checkpoints 7 passed/17.76 s. Happy path confirma tercero solo tras execute; validar conserva éxito en cero y no persiste. Error de validación se archiva al revalidar; lote vencido hace recovery→revalidación conservando SYSTEM_TIMEOUT histórico. Retirado test que solo comprobaba aislamiento del factory SQLite. Linters completos, Pylint10/10; commit `36ecf20e`. |
| `tests/test_import_blank_batch_optional.py` | S2P/I2F: lote opcional en blanco y enlace de lotes existentes al importar recepciones | 3 | 0 | 1 | 0 | 1 | 1 | 1 | 2 | audited | Baseline 3 passed/13.00 s; final archivo + vencimiento de lotes 6 passed/20.86 s. Eliminadas llamadas directas al helper privado; el import real comprueba `batch_id=None` con campo vacío y referencia al Batch correcto con espacios. Cantidad2×NIO10=NIO20 confirmado en línea y cabecera. Checks completos, Pylint10/10; commit `3876f495`. |
| `tests/test_import_chart_account_parent.py` | Importaciones/R2R: referencias, ciclos y persistencia del árbol de cuentas | 13 | 3 | 6 | 3 | 1 | 0 | 0 | 9 | audited | Baseline 13 passed/9.79 s; final archivo + validación de dominios 13 passed/16.42 s (9 de este archivo). Se consolidaron normalización, padre fuera de orden y raíz vacía en CSV E2E; se retiró test vacío; se reforzó padre existente deshabilitado y error/persistencia exactos en rechazo. Sin cálculos financieros. Linters completos, Pylint10/10; commit `b2244f65`. |
| `tests/test_import_chart_accounts_currency.py` | R2R/importación de catálogo: normalización y persistencia de moneda de cuenta | 5 | 5 | 0 | 0 | 0 | 0 | 0 | 5 | audited | Baseline 5 passed/11.09 s; final junto con `test_import_chart_accounts_currency_validation.py`: 17 passed/16.74 s (5 del archivo auditado). Conserva `None`/vacío/espacios→None, moneda activa trim y persistencia SQL NULL; no hay redundancia: las pruebas de validación relacionadas no verifican el valor normalizado al construir ni persistir. Sin cambio de tests/producto. Linters completos, Pylint10/10; commit de progreso `0008f443`. |
| `tests/test_import_chart_accounts_currency_validation.py` | 12 | audited |
| `tests/test_import_chart_accounts_domains.py` | 4 | audited |
| `tests/test_import_corrupt_reader_recovery.py` | 4 | audited |
| `tests/test_import_csv_fallback_delimiters.py` | 22 | audited |
| `tests/test_import_date_normalization.py` | 21 | audited |
| `tests/test_import_document_row_validation.py` | 4 | audited |
| `tests/test_import_duplicate_headers_1479.py` | 2 | audited |
| `tests/test_import_empty_cells_normalized.py` | 2 | audited |
| `tests/test_import_empty_file_rejected.py` | 3 | audited |
| `tests/test_import_excel_native_dates_consumer.py` | 2 | audited |
| `tests/test_import_expired_batch_receipt.py` | 3 | audited |
| `tests/test_import_finalize_respects_recovery.py` | 11 | audited |
| `tests/test_import_form_csrf.py` | 8 | audited |
| `tests/test_import_header_consistency.py` | 18 | audited |
| `tests/test_import_header_consistency_mixed_rows.py` | 2 | audited |
| `tests/test_import_item_eligibility.py` | 17 | audited |
| `tests/test_import_journal_error_i18n.py` | 6 | audited |
| `tests/test_import_journal_invalid_accounts.py` | 3 | audited |
| `tests/test_import_journal_line_currency_headers.py` | 5 | audited |
| `tests/test_import_journal_line_rates_balance.py` | 5 | audited |
| `tests/test_import_journal_multibook_publication.py` | 4 | audited |
| `tests/test_import_journal_unknown_accounts.py` | 6 | audited |
| `tests/test_import_landed_cost_creation_event.py` | 2 | audited |
| `tests/test_import_landed_cost_server_validation_1791.py` | 12 | audited |
| `tests/test_import_negative_rates.py` | 6 | audited |
| `tests/test_import_non_finite_validation.py` | 14 | audited |
| `tests/test_import_party_consistency_1535.py` | 2 | audited |
| `tests/test_import_recovery_atomic_claim.py` | 3 | audited |
| `tests/test_import_recovery_missing_started_at.py` | 2 | audited |
| `tests/test_import_recovery_utc_cutoff.py` | 1 | audited |
| `tests/test_import_required_whitespace.py` | 3 | audited |
| `tests/test_import_serial_validation.py` | 9 | audited |
| `tests/test_import_smart_select_invalidation.py` | 3 | audited |
| `tests/test_import_source_line_relations.py` | 16 | audited |
| `tests/test_import_supplier_validation.py` | 6 | audited |
| `tests/test_import_template_locale_isolation.py` | 8 | audited |
| `tests/test_import_template_serial_column.py` | 5 | audited |
| `tests/test_import_unsupported_record_type.py` | 7 | audited |
| `tests/test_import_validation_translations.py` | 1 | audited |
| `tests/test_import_worker_commit_lease.py` | 2 | audited |
| `tests/test_import_zero_exchange_rate_1382.py` | 4 | audited |
| `tests/test_incoterm_catalog_policy.py` | 3 | audited |
| `tests/test_incoterm_form_render.py` | 1 | audited |
| `tests/test_initial_credentials.py` | 17 | audited |
| `tests/test_inline_translation_tojson_1859.py` | 3 | audited |
| `tests/test_internal_control_sql_detection.py` | 13 | audited |
| `tests/test_inventory_batch_company_scope.py` | 2 | audited |
| `tests/test_inventory_batch_creation_race.py` | 1 | audited |
| `tests/test_inventory_batch_posted_date_1413.py` | 2 | audited |
| `tests/test_inventory_delivery_permissions.py` | 5 | audited; KEEP 1, REFACTOR 4; 5→5; archivo 5 passed, relacionados 14 passed; mutación temporal del guard detectada; commit `62966505` |
| `tests/test_inventory_item_category_list.py` | 1 | audited; KEEP 1; archivo 1 passed; mutación de presentación detectada; sin cambios de prueba |
| `tests/test_inventory_master_duplicate_codes.py` | 6 | audited; KEEP 4, REFACTOR 2, ADD 2 casos de campo ausente; 6→8; archivo 8 passed; mutación de DataRequired detectada; commit `88c57d18` |
| `tests/test_inventory_pending_deliveries.py` | 2 | audited; REFACTOR 2; 2→2; archivo 2 passed, relacionados 14 passed; mutación de proyección comercial detectada; commit `f82d068a` |
| `tests/test_inventory_stock_entry_company_scope.py` | 10 | audited; KEEP 7, REFACTOR 3; 10→10; archivo 10 passed, relacionados 17 passed; mutación de alcance HTTP detectada con ambos guards retirados; commit `2f3d354f` |
| `tests/test_inventory_transfers_base_uom_1038.py` | 1 | audited; REFACTOR 1; 1→1; archivo 1 passed, reportes relacionados 5 passed; mutación de cantidad detectada; commit `10a3e662` |
| `tests/test_inventory_transfers_effective_warehouse.py` | 2 | audited; REFACTOR 2; 2→2; archivo 2 passed, grupo de reportes 5 passed; mutación de prioridad detectada; commit `814651f3` |
| `tests/test_inventory_transfers_report_scope.py` | 2 | audited; KEEP 1, REMOVE 1 redundante; 2→1; final 1 passed, grupo relacionado 4 passed; mutation de alcance detectada; commit `be30580a` |
| `tests/test_inventory_turnover_idle_stock_1129.py` | 3 | audited; KEEP 2, REFACTOR 1; 3→3; archivo 3 passed, histórico relacionado 4 passed; mutación de ratio detectada; commit `02a72bad` |
| `tests/test_inventory_uom_factor_validation.py` | 19 | audited; KEEP 19; 19→19; final 19 passed; doble mutación de guardas detectada; Black/Ruff/Flake8/mypy/pydocstyle/Pylint OK; commit `6a8fec52` |
| `tests/test_inventory_uom_read_permissions.py` | 3 | audited; KEEP 1, REFACTOR 2 denegaciones; 3→3; archivo 3 passed; ambas rutas detectan guard mutation; linters OK; commit `84e11a7a` |
| `tests/test_inventory_valuation_invalid_company.py` | 3 | audited; REFACTOR 3; 3→3; final 3 passed, relacionados 5 passed/1 skipped; validación de compañía mutada y detectada; linters OK; commit `1ca566ae` |
| `tests/test_item_category_search_value.py` | 1 | audited; REFACTOR 1; 1→1; final 1 passed; mutación name-for-ID detectada; linters OK; commit `18ec3400` |
| `tests/test_item_default_uom_request_lines_1847.py` | 3 | audited; REFACTOR 3; 3→3; final 3 passed, relacionado 5 passed; mutation de guardas de servicio y ORM detectada; linters OK; commit `5ee9c35b` |
| `tests/test_item_delete_award_usage.py` | 2 | audited; KEEP 1, REFACTOR 1; 2→2; final 2 passed, related restrictive-delete 1 passed; behavioral mutation detected; linters OK; commit `98690eb8` |
| `tests/test_item_detail_company_scope.py` | 6 | audited; KEEP 5, REFACTOR 1; 6→6; final 6 passed, relacionado de edición 17 passed; mutaciones de cuenta ajena y proveedor extranjero detectadas; linters OK; commit `99168dda` |
| `tests/test_item_edit_company_scope.py` | 17 | audited; KEEP 14, REFACTOR 3; 17→17; final 17 passed; mutation de feedback de factor inválido detectada; linters OK; commit `ac0977ec` |
| `tests/test_item_form_commercial_uoms.py` | 1 | pending |
| `tests/test_item_image_permission.py` | 5 | pending |
| `tests/test_item_operational_uom_conversion.py` | 8 | pending |
| `tests/test_item_price_duplicate_criteria.py` | 2 | pending |
| `tests/test_item_price_nonnegative.py` | 16 | pending |
| `tests/test_item_price_quick_edit_concurrency.py` | 8 | pending |
| `tests/test_item_price_uom_precedence.py` | 2 | pending |
| `tests/test_item_uom_base_frozen_1334.py` | 5 | pending |
| `tests/test_item_uom_inactive_policy.py` | 3 | pending |
| `tests/test_journal_account_status.py` | 11 | pending |
| `tests/test_journal_advance_import_functional.py` | 6 | pending |
| `tests/test_journal_approval_missing_matrix.py` | 2 | pending |
| `tests/test_journal_boolean_advance_import.py` | 17 | pending |
| `tests/test_journal_edit_currency_snapshot.py` | 7 | pending |
| `tests/test_journal_historical_line_rates.py` | 3 | pending |
| `tests/test_journal_import_existing_lines_1397.py` | 3 | pending |
| `tests/test_journal_line_currency_active.py` | 2 | pending |
| `tests/test_journal_line_order_validation.py` | 9 | pending |
| `tests/test_journal_multibook_line_rates_1164.py` | 2 | pending |
| `tests/test_journal_posting_without_gl_entries.py` | 2 | pending |
| `tests/test_journal_reversal_inactive_account.py` | 3 | pending |
| `tests/test_journal_reversal_period_guidance.py` | 1 | pending |
| `tests/test_kardex_opening_balance.py` | 4 | pending |
| `tests/test_kpi_snapshot_ledger_scope.py` | 6 | pending |
| `tests/test_landed_cost_cancel_approval_2386.py` | 1 | pending |
| `tests/test_landed_cost_cancel_layer_origin_1211.py` | 3 | pending |
| `tests/test_landed_cost_draft_edit.py` | 6 | pending |
| `tests/test_landed_cost_forward_attribution_2317.py` | 4 | pending |
| `tests/test_landed_cost_functional_valuation.py` | 1 | pending |
| `tests/test_landed_cost_import_items_form_1435.py` | 2 | pending |
| `tests/test_landed_cost_list_link.py` | 1 | pending |
| `tests/test_landed_cost_proforma_balance.py` | 7 | pending |
| `tests/test_landed_cost_rounding_nonnegative_1759.py` | 2 | pending |
| `tests/test_landed_cost_stock_ledger_1726.py` | 2 | pending |
| `tests/test_landed_cost_weight_volume.py` | 13 | pending |
| `tests/test_last_admin_concurrency.py` | 3 | pending |
| `tests/test_last_admin_invariant.py` | 9 | pending |
| `tests/test_late_receipt_reclassification.py` | 9 | pending |
| `tests/test_ledger_cancellation_monotonic.py` | 31 | pending |
| `tests/test_ledger_mapping_rule_concurrency.py` | 4 | pending |
| `tests/test_line_import_company_scalar.py` | 4 | pending |
| `tests/test_line_import_description_destination_1670.py` | 5 | pending |
| `tests/test_line_import_item_uom_compatibility.py` | 2 | pending |
| `tests/test_line_import_schema_localization.py` | 1 | pending |
| `tests/test_line_import_schema_localization_1574.py` | 1 | pending |
| `tests/test_line_import_xlsx_archive_contract.py` | 10 | pending |
| `tests/test_line_import_xlsx_incremental.py` | 8 | pending |
| `tests/test_line_import_xlsx_workbook_close.py` | 2 | pending |
| `tests/test_list_empty_states.py` | 13 | pending |
| `tests/test_lockout_timezone_comparison.py` | 5 | pending |
| `tests/test_login_flash_categories.py` | 1 | pending |
| `tests/test_login_invalid_hash.py` | 3 | pending |
| `tests/test_logout_csrf.py` | 1 | pending |
| `tests/test_manual_journal_reversal_atomicity.py` | 4 | pending |
| `tests/test_manual_journal_reversal_concurrency.py` | 1 | pending |
| `tests/test_manual_journal_reversal_gl.py` | 2 | pending |
| `tests/test_manual_journal_selected_books.py` | 3 | pending |
| `tests/test_matching_config_enum_validation.py` | 31 | pending |
| `tests/test_matching_config_hydration.py` | 23 | pending |
| `tests/test_matching_config_legacy_invalid.py` | 2 | pending |
| `tests/test_migration_chain_roundtrip.py` | 1 | pending |
| `tests/test_module_entrypoint_credentials.py` | 2 | pending |
| `tests/test_monthly_close_pending_recurring_link_2414.py` | 1 | pending |
| `tests/test_monthly_close_recurring_replay_1816.py` | 5 | pending |
| `tests/test_multicurrency_proforma_corrector.py` | 3 | pending |
| `tests/test_naming_series_edit_labels.py` | 2 | pending |
| `tests/test_naming_series_idempotency.py` | 3 | pending |
| `tests/test_naming_series_monthly_prefix.py` | 8 | pending |
| `tests/test_naming_series_pagination_company.py` | 1 | pending |
| `tests/test_naming_series_retroactive_period_1577.py` | 1 | pending |
| `tests/test_naming_series_sequence_condition.py` | 3 | pending |
| `tests/test_non_finite_http_1544.py` | 3 | pending |
| `tests/test_non_finite_totals_1544.py` | 2 | pending |
| `tests/test_note_list_pagination_status_1792.py` | 5 | pending |
| `tests/test_num2words_apocope.py` | 26 | pending |
| `tests/test_numeric_configuration_boundaries.py` | 13 | pending |
| `tests/test_o2c_credit_sale.py` | 3 | pending |
| `tests/test_o2c_edit_error_handling.py` | 9 | pending |
| `tests/test_o2c_invoice_notification_delivery.py` | 2 | pending |
| `tests/test_o2c_invoice_notification_retry.py` | 5 | pending |
| `tests/test_o2c_line_relation_party_scope.py` | 3 | pending |
| `tests/test_o2c_quotation_source_access.py` | 6 | pending |
| `tests/test_ods_import_parsers.py` | 14 | pending |
| `tests/test_ods_reader_covered_cells_1475.py` | 1 | pending |
| `tests/test_ods_reader_repeated_rows_1396.py` | 1 | pending |
| `tests/test_operational_report_headers_i18n.py` | 2 | pending |
| `tests/test_operational_report_http_i18n.py` | 2 | pending |
| `tests/test_operational_report_period_selector.py` | 5 | pending |
| `tests/test_optimistic_locking_docbase.py` | 12 | pending |
| `tests/test_otp_atomic_verification.py` | 2 | pending |
| `tests/test_otp_attempts_persistence.py` | 3 | pending |
| `tests/test_outstanding_historical_cutoff.py` | 2 | pending |
| `tests/test_paginated_result_validation.py` | 13 | pending |
| `tests/test_party_attachment_company_scope.py` | 9 | pending |
| `tests/test_party_company_settings_dependent_filters.py` | 1 | pending |
| `tests/test_party_company_settings_validation.py` | 11 | pending |
| `tests/test_party_contact_email_validation.py` | 5 | pending |
| `tests/test_party_control_account_1300.py` | 29 | pending |
| `tests/test_party_detail_anchor_contract.py` | 2 | pending |
| `tests/test_party_dual_role_preserves_customer_preferences.py` | 4 | pending |
| `tests/test_party_group_type_change_guard.py` | 5 | pending |
| `tests/test_party_group_type_concurrency_2271.py` | 4 | pending |
| `tests/test_party_group_type_validation.py` | 6 | pending |
| `tests/test_party_import_group_classification.py` | 23 | pending |
| `tests/test_party_management_company_scope.py` | 21 | pending |
| `tests/test_party_management_dead_code.py` | 2 | pending |
| `tests/test_party_name_required_regression.py` | 4 | pending |
| `tests/test_party_read_company_scope.py` | 27 | pending |
| `tests/test_party_role_audit.py` | 1 | pending |
| `tests/test_party_shared_contact_deactivate_1551.py` | 2 | pending |
| `tests/test_party_supplier_price_list_retired.py` | 3 | pending |
| `tests/test_party_tax_id_uniqueness.py` | 6 | pending |
| `tests/test_party_tax_id_validation.py` | 1 | pending |
| `tests/test_party_tax_template_1297.py` | 2 | pending |
| `tests/test_password_reset_email_failure.py` | 3 | pending |
| `tests/test_password_reset_revokes_sessions.py` | 1 | pending |
| `tests/test_password_reset_token_concurrency.py` | 2 | pending |
| `tests/test_payment_advance_cloud_flow.py` | 2 | pending |
| `tests/test_payment_advance_flag.py` | 2 | pending |
| `tests/test_payment_cancellation_historical_cutoff.py` | 1 | pending |
| `tests/test_payment_draft_outstanding_1102.py` | 2 | pending |
| `tests/test_payment_exchange_rate_date_bind.py` | 4 | pending |
| `tests/test_payment_gl_account_validation.py` | 5 | pending |
| `tests/test_payment_list_amount_by_type.py` | 1 | pending |
| `tests/test_payment_list_empty_state.py` | 1 | pending |
| `tests/test_payment_list_pagination.py` | 3 | pending |
| `tests/test_payment_numbering_config_empty_fields.py` | 3 | pending |
| `tests/test_payment_pending_cancellation_1638.py` | 2 | pending |
| `tests/test_payment_pending_reference_relation.py` | 4 | pending |
| `tests/test_payment_posting_lock_concurrency.py` | 1 | pending |
| `tests/test_payment_posting_revalidates_outstanding.py` | 9 | pending |
| `tests/test_payment_preload_company_scope.py` | 3 | pending |
| `tests/test_payment_reconciliation_candidates_scope.py` | 3 | pending |
| `tests/test_payment_reconciliation_http_replay_2365.py` | 2 | pending |
| `tests/test_payment_reconciliation_import_accumulated.py` | 9 | pending |
| `tests/test_payment_reconciliation_import_party_scope.py` | 3 | pending |
| `tests/test_payment_reconciliation_import_rate.py` | 5 | pending |
| `tests/test_payment_reconciliation_negative_gain_loss_1403.py` | 3 | pending |
| `tests/test_payment_reconciliation_non_finite_http_1469.py` | 4 | pending |
| `tests/test_payment_reconciliation_rate_availability.py` | 6 | pending |
| `tests/test_payment_reconciliation_reference_id_1456.py` | 2 | pending |
| `tests/test_payment_reconciliation_replay_2347.py` | 3 | pending |
| `tests/test_payment_reconciliation_subtype.py` | 2 | pending |
| `tests/test_payment_reconciliation_type_validation.py` | 1 | pending |
| `tests/test_payment_reference_decimal_validation.py` | 5 | pending |
| `tests/test_payment_reference_direction_1227.py` | 2 | pending |
| `tests/test_payment_reference_requires_relation.py` | 5 | pending |
| `tests/test_payment_refund_unallocated_sign.py` | 7 | pending |
| `tests/test_payment_target_allocation_contract.py` | 3 | pending |
| `tests/test_payment_target_http.py` | 9 | pending |
| `tests/test_payment_tax_preview_stale_response_1513.py` | 1 | pending |
| `tests/test_payment_to_currency_string_precision_1512.py` | 11 | pending |
| `tests/test_payment_type_validation_1497.py` | 18 | pending |
| `tests/test_payment_withholding_cancellation_1807.py` | 1 | pending |
| `tests/test_payment_withholding_server_base_1637.py` | 5 | pending |
| `tests/test_period_close_closed_run_guard.py` | 3 | pending |
| `tests/test_period_filter_preserves_search.py` | 3 | pending |
| `tests/test_permissions_module_label.py` | 1 | pending |
| `tests/test_permissions_validate_request.py` | 3 | pending |
| `tests/test_petty_cash_account_change_history_1264.py` | 3 | pending |
| `tests/test_petty_cash_custodian_alpine_escape.py` | 1 | pending |
| `tests/test_petty_cash_default_account_activity.py` | 7 | pending |
| `tests/test_petty_cash_detail_permissions.py` | 9 | pending |
| `tests/test_petty_cash_edit_name_conflict.py` | 8 | pending |
| `tests/test_petty_cash_empty_state_colspan.py` | 1 | pending |
| `tests/test_petty_cash_expense_amount_precision.py` | 27 | pending |
| `tests/test_petty_cash_expense_identity.py` | 1 | pending |
| `tests/test_petty_cash_expense_invalid_amount.py` | 5 | pending |
| `tests/test_petty_cash_expense_required_fields.py` | 3 | pending |
| `tests/test_petty_cash_fund_scope.py` | 10 | pending |
| `tests/test_petty_cash_identity_1883.py` | 3 | pending |
| `tests/test_petty_cash_inactive_voucher_delivery_2388.py` | 4 | pending |
| `tests/test_petty_cash_no_active_book_2314.py` | 5 | pending |
| `tests/test_petty_cash_open_vouchers_history_1830.py` | 5 | pending |
| `tests/test_petty_cash_overdraft_1188.py` | 4 | pending |
| `tests/test_petty_cash_reconciliation_confirm_recalculates.py` | 2 | pending |
| `tests/test_petty_cash_reconciliation_currency.py` | 6 | pending |
| `tests/test_petty_cash_reconciliation_currency_selector.py` | 4 | pending |
| `tests/test_petty_cash_reconciliation_form_state.py` | 2 | pending |
| `tests/test_petty_cash_reconciliation_identity.py` | 3 | pending |
| `tests/test_petty_cash_reconciliation_race.py` | 4 | pending |
| `tests/test_petty_cash_replenish_concurrency.py` | 3 | pending |
| `tests/test_petty_cash_replenish_multicurrency_1270.py` | 2 | pending |
| `tests/test_petty_cash_replenish_selector.py` | 2 | pending |
| `tests/test_petty_cash_replenishment_append_only_link.py` | 25 | pending |
| `tests/test_petty_cash_replenishment_approval.py` | 23 | pending |
| `tests/test_petty_cash_replenishment_hydration.py` | 3 | pending |
| `tests/test_petty_cash_replenishment_labels.py` | 3 | pending |
| `tests/test_petty_cash_status_i18n.py` | 3 | pending |
| `tests/test_petty_cash_toggle_open_voucher_1498.py` | 4 | pending |
| `tests/test_petty_cash_voucher_dimensions.py` | 16 | pending |
| `tests/test_petty_cash_voucher_form_state.py` | 9 | pending |
| `tests/test_petty_cash_voucher_naming_series.py` | 5 | pending |
| `tests/test_portal_access_alignment.py` | 6 | pending |
| `tests/test_portal_batch_serial_display.py` | 1 | pending |
| `tests/test_portal_dashboard_truncation.py` | 3 | pending |
| `tests/test_portal_party_revocation.py` | 15 | pending |
| `tests/test_portal_print_scope.py` | 10 | pending |
| `tests/test_portal_supplier_pagination.py` | 3 | pending |
| `tests/test_posted_document_append_only.py` | 38 | pending |
| `tests/test_posting_currency_balance_memo_1042.py` | 6 | pending |
| `tests/test_price_list_checkbox_flags.py` | 3 | pending |
| `tests/test_price_list_lookup_contract.py` | 3 | pending |
| `tests/test_price_list_reference_validation.py` | 3 | pending |
| `tests/test_price_list_revoked_role.py` | 8 | pending |
| `tests/test_print_admin_fail_closed.py` | 5 | pending |
| `tests/test_print_admin_views_render.py` | 3 | pending |
| `tests/test_print_button_company_contract.py` | 1 | pending |
| `tests/test_print_context_stable_order.py` | 4 | pending |
| `tests/test_print_continuous_paper_2402.py` | 11 | pending |
| `tests/test_print_decimal_canonicalization.py` | 20 | pending |
| `tests/test_print_document_type_validation.py` | 11 | pending |
| `tests/test_print_i18n_contract.py` | 6 | pending |
| `tests/test_print_link_company.py` | 2 | pending |
| `tests/test_print_payment_document_types.py` | 3 | pending |
| `tests/test_print_pdf_page_settings.py` | 19 | pending |
| `tests/test_print_pdf_resource_security.py` | 4 | pending |
| `tests/test_print_purchase_sample_context_1844.py` | 9 | pending |
| `tests/test_print_return_url.py` | 9 | pending |
| `tests/test_print_template_css_security.py` | 15 | pending |
| `tests/test_print_template_duplication.py` | 2 | pending |
| `tests/test_print_template_global_uniqueness.py` | 9 | pending |
| `tests/test_print_template_security_probe.py` | 2 | pending |
| `tests/test_print_template_versions_ui.py` | 3 | pending |
| `tests/test_print_validation_uniqueness.py` | 4 | pending |
| `tests/test_prior_payment_net_1440.py` | 1 | pending |
| `tests/test_profile_length_validation.py` | 20 | pending |
| `tests/test_project_capitalization_atomicity.py` | 1 | pending |
| `tests/test_project_capitalization_reversal_1774.py` | 3 | pending |
| `tests/test_purchase_audit_snapshot.py` | 10 | pending |
| `tests/test_purchase_award_base_currency_recommendation.py` | 5 | pending |
| `tests/test_purchase_award_concurrency.py` | 1 | pending |
| `tests/test_purchase_award_supplier_validity_concurrency_2367.py` | 2 | pending |
| `tests/test_purchase_award_supplier_vigencia_2319.py` | 4 | pending |
| `tests/test_purchase_award_valid_lines_1430.py` | 3 | pending |
| `tests/test_purchase_base_amounts.py` | 4 | pending |
| `tests/test_purchase_comparison_close_concurrency.py` | 2 | pending |
| `tests/test_purchase_comparison_draft_place_orders.py` | 4 | pending |
| `tests/test_purchase_comparison_error_vs_empty.py` | 5 | pending |
| `tests/test_purchase_comparison_line_identity.py` | 3 | pending |
| `tests/test_purchase_comparison_list_multiple.py` | 8 | pending |
| `tests/test_purchase_comparison_order_lock.py` | 2 | pending |
| `tests/test_purchase_comparison_posts_concurrency.py` | 1 | pending |
| `tests/test_purchase_comparison_request_currency_1942.py` | 3 | pending |
| `tests/test_purchase_credit_note_cancellation.py` | 1 | pending |
| `tests/test_purchase_credit_note_edit_type.py` | 2 | pending |
| `tests/test_purchase_credit_note_physical_return_http.py` | 4 | pending |
| `tests/test_purchase_credit_note_physical_return_lock.py` | 1 | pending |
| `tests/test_purchase_credit_note_physical_return_post_concurrency.py` | 1 | pending |
| `tests/test_purchase_credit_note_source_line.py` | 5 | pending |
| `tests/test_purchase_credit_note_source_links.py` | 9 | pending |
| `tests/test_purchase_draft_pending_approval_1804.py` | 12 | pending |
| `tests/test_purchase_foreign_contact_link.py` | 4 | pending |
| `tests/test_purchase_form_decimal_validation.py` | 27 | pending |
| `tests/test_purchase_invoice_duplicate_scope.py` | 4 | pending |
| `tests/test_purchase_invoice_duplicate_taxes.py` | 1 | pending |
| `tests/test_purchase_invoice_edit_base_currency.py` | 5 | pending |
| `tests/test_purchase_invoice_receipt_allocation.py` | 4 | pending |
| `tests/test_purchase_invoice_receipt_line_link_1426.py` | 2 | pending |
| `tests/test_purchase_invoice_supplier_active_1302.py` | 4 | pending |
| `tests/test_purchase_line_zero_amount.py` | 5 | pending |
| `tests/test_purchase_matching_pending_lines_1425.py` | 3 | pending |
| `tests/test_purchase_note_duplicate_capacity_1821.py` | 2 | pending |
| `tests/test_purchase_note_source_selector_1795.py` | 5 | pending |
| `tests/test_purchase_order_approval_supplier.py` | 15 | pending |
| `tests/test_purchase_order_award_validation.py` | 40 | pending |
| `tests/test_purchase_order_import_tax_1059.py` | 6 | pending |
| `tests/test_purchase_order_line_description.py` | 1 | pending |
| `tests/test_purchase_order_service_status.py` | 3 | pending |
| `tests/test_purchase_order_source_capacity_1333.py` | 1 | pending |
| `tests/test_purchase_order_status_uom_1135.py` | 1 | pending |
| `tests/test_purchase_quotation_award_unique.py` | 1 | pending |
| `tests/test_purchase_receipt_document_no_detail.py` | 3 | pending |
| `tests/test_purchase_receipt_edit_currency.py` | 4 | pending |
| `tests/test_purchase_receipt_return_approval.py` | 8 | pending |
| `tests/test_purchase_receipt_return_cancel_postgresql.py` | 2 | pending |
| `tests/test_purchase_receipt_return_concurrency_database.py` | 1 | pending |
| `tests/test_purchase_receipt_return_posting.py` | 7 | pending |
| `tests/test_purchase_receipt_return_repeated_items_1521.py` | 2 | pending |
| `tests/test_purchase_receipt_submit_lock.py` | 4 | pending |
| `tests/test_purchase_receipt_warehouse_required.py` | 2 | pending |
| `tests/test_purchase_reconciliation_advance_approval_1567.py` | 2 | pending |
| `tests/test_purchase_reconciliation_currency.py` | 1 | pending |
| `tests/test_purchase_reconciliation_idempotency_scope.py` | 4 | pending |
| `tests/test_purchase_reconciliation_matched_qty.py` | 8 | pending |
| `tests/test_purchase_reconciliation_pending_cutoff.py` | 3 | pending |
| `tests/test_purchase_reconciliation_replay_1363.py` | 1 | pending |
| `tests/test_purchase_request_cancelled_offer_close_1423.py` | 2 | pending |
| `tests/test_purchase_request_partial_order_close.py` | 23 | pending |
| `tests/test_purchase_return_cancelled_landed_cost_1727.py` | 2 | pending |
| `tests/test_purchase_return_exhausted_layer_1133.py` | 2 | pending |
| `tests/test_purchase_return_invoice_landed_cost_1216.py` | 2 | pending |
| `tests/test_purchase_return_partial_landed_cost_1218.py` | 2 | pending |
| `tests/test_purchase_return_receipt_landed_cost_once_1219.py` | 1 | pending |
| `tests/test_purchase_rfq_supplier_role.py` | 14 | pending |
| `tests/test_purchase_sourcing_authorization.py` | 26 | pending |
| `tests/test_purchase_sourcing_config_i18n.py` | 2 | pending |
| `tests/test_purchase_sourcing_cta_permissions.py` | 16 | pending |
| `tests/test_purchase_sourcing_offer_line_1482.py` | 3 | pending |
| `tests/test_purchase_sourcing_rate_precision.py` | 1 | pending |
| `tests/test_purchase_sourcing_unit_rate_1481.py` | 2 | pending |
| `tests/test_purchases_supplier_group_link.py` | 1 | pending |
| `tests/test_qa3_missing_msgids.py` | 8 | pending |
| `tests/test_query_inventory_inert_dates_1131.py` | 4 | pending |
| `tests/test_query_tool_audit_redaction.py` | 1 | pending |
| `tests/test_query_tool_redaction_nested_lists.py` | 2 | pending |
| `tests/test_query_tool_schema_isolation.py` | 4 | pending |
| `tests/test_query_tools_audit_module.py` | 1 | pending |
| `tests/test_query_tools_banking_purchase_scope.py` | 5 | pending |
| `tests/test_query_tools_company_enabled.py` | 4 | pending |
| `tests/test_query_tools_document_acl.py` | 13 | pending |
| `tests/test_query_tools_documents_module.py` | 1 | pending |
| `tests/test_query_tools_open_documents_balance.py` | 5 | pending |
| `tests/test_query_tools_trial_balance_opening_1341.py` | 2 | pending |
| `tests/test_query_unapplied_excludes_draft_1126.py` | 1 | pending |
| `tests/test_r2r17_ledger_balance_exact_647.py` | 3 | pending |
| `tests/test_r2r_budget_import_owner_scope.py` | 3 | pending |
| `tests/test_r2r_budget_line_integrity.py` | 3 | pending |
| `tests/test_r2r_cash_flow_statement.py` | 2 | pending |
| `tests/test_r2r_cost_center_hierarchy.py` | 4 | pending |
| `tests/test_r2r_exchange_revaluation.py` | 13 | pending |
| `tests/test_r2r_hierarchy_company_scope.py` | 14 | pending |
| `tests/test_r2r_income_statement_cost_classification.py` | 21 | pending |
| `tests/test_r2r_monthly_close_uniqueness.py` | 17 | pending |
| `tests/test_r2r_unit_hierarchy_concurrency.py` | 4 | pending |
| `tests/test_receipt_quantities_against_po.py` | 1 | pending |
| `tests/test_reconciliation_item_legacy_context.py` | 7 | pending |
| `tests/test_reconciliation_matrix_selected_book.py` | 4 | pending |
| `tests/test_recurring_journal_form_submit.py` | 2 | pending |
| `tests/test_recurring_journal_partial_failure_recovery.py` | 2 | pending |
| `tests/test_recurring_journal_retry_check_1776.py` | 2 | pending |
| `tests/test_recurring_modal_xif_template.py` | 1 | pending |
| `tests/test_recurring_partial_retry.py` | 1 | pending |
| `tests/test_recurring_period_identity_idempotency.py` | 4 | pending |
| `tests/test_recurring_template_account_validation_1150.py` | 5 | pending |
| `tests/test_recurring_template_company_filters.py` | 1 | pending |
| `tests/test_recurring_template_frequency_and_balance.py` | 9 | pending |
| `tests/test_recurring_template_list_render.py` | 6 | pending |
| `tests/test_recurring_template_negative_amounts.py` | 7 | pending |
| `tests/test_recurring_template_project_scope.py` | 3 | pending |
| `tests/test_recurring_template_select_clearing.py` | 1 | pending |
| `tests/test_reorder_alerts_threshold.py` | 4 | pending |
| `tests/test_report_batch_company_evidence.py` | 3 | pending |
| `tests/test_report_company_required.py` | 11 | pending |
| `tests/test_report_item_qty_base_uom_1037.py` | 3 | pending |
| `tests/test_report_ledger_validation.py` | 3 | pending |
| `tests/test_report_operational_headers_i18n.py` | 4 | pending |
| `tests/test_report_reconciliation_company_scope.py` | 1 | pending |
| `tests/test_restrictive_delete_guards.py` | 1 | pending |
| `tests/test_return_serial_source_1754.py` | 6 | pending |
| `tests/test_role_permission_labels_i18n.py` | 2 | pending |
| `tests/test_s2p_awarded_supplier_display.py` | 1 | pending |
| `tests/test_s2p_dual_role_supplier_invoice.py` | 1 | pending |
| `tests/test_s2p_import_landed_cost_form.py` | 8 | pending |
| `tests/test_s2p_purchase_order_period_scope.py` | 10 | pending |
| `tests/test_s2p_purchase_receipt_return_cross_uom.py` | 1 | pending |
| `tests/test_s2p_purchase_receipt_return_supplier_1755.py` | 4 | pending |
| `tests/test_s2p_purchase_receipt_source_scope.py` | 24 | pending |
| `tests/test_sale_item_eligibility.py` | 21 | pending |
| `tests/test_sales_audit_update_inventory.py` | 1 | pending |
| `tests/test_sales_cancel_error_message_1801.py` | 3 | pending |
| `tests/test_sales_cancellation_lock.py` | 3 | pending |
| `tests/test_sales_catalog_price_currency.py` | 7 | pending |
| `tests/test_sales_catalog_price_quantity.py` | 6 | pending |
| `tests/test_sales_credit_limit_concurrency.py` | 2 | pending |
| `tests/test_sales_credit_note_source_links.py` | 8 | pending |
| `tests/test_sales_customer_role_writers.py` | 17 | pending |
| `tests/test_sales_debit_note_without_source_credit.py` | 5 | pending |
| `tests/test_sales_delivery_service_lines_1226.py` | 2 | pending |
| `tests/test_sales_detail_cta_permissions.py` | 4 | pending |
| `tests/test_sales_duplicate_source_relations.py` | 2 | pending |
| `tests/test_sales_form_decimal_validation.py` | 15 | pending |
| `tests/test_sales_invoice_customer_name_1805.py` | 1 | pending |
| `tests/test_sales_invoice_delivery_ownership_1812.py` | 5 | pending |
| `tests/test_sales_invoice_detail_type_label.py` | 4 | pending |
| `tests/test_sales_invoice_document_type_validation.py` | 6 | pending |
| `tests/test_sales_invoice_duplicate_discounts.py` | 1 | pending |
| `tests/test_sales_invoice_duplicate_fiscal_inventory.py` | 17 | pending |
| `tests/test_sales_invoice_edit_discounts.py` | 2 | pending |
| `tests/test_sales_invoice_item_category_tax_flow.py` | 3 | pending |
| `tests/test_sales_line_indexes.py` | 3 | pending |
| `tests/test_sales_lists_zero_total.py` | 6 | pending |
| `tests/test_sales_note_sibling_delivery_flows_2360.py` | 4 | pending |
| `tests/test_sales_notes_payment_status_1570.py` | 12 | pending |
| `tests/test_sales_order_closed_cancel_reservation.py` | 5 | pending |
| `tests/test_sales_order_duplicate_discount_warehouse_1798.py` | 1 | pending |
| `tests/test_sales_order_exposure_line_relations.py` | 12 | pending |
| `tests/test_sales_order_exposure_real_flow_2300.py` | 1 | pending |
| `tests/test_sales_order_return_closure.py` | 1 | pending |
| `tests/test_sales_order_service_status_1592.py` | 7 | pending |
| `tests/test_sales_order_status_i18n.py` | 4 | pending |
| `tests/test_sales_order_stock_reservation_api_2435.py` | 5 | pending |
| `tests/test_sales_order_structured_creation.py` | 4 | pending |
| `tests/test_sales_order_uom_catalog_1624.py` | 1 | pending |
| `tests/test_sales_price_editor_active_role.py` | 3 | pending |
| `tests/test_sales_quotation_discount_import_1448.py` | 2 | pending |
| `tests/test_sales_quotation_edit_pending_approval_1799.py` | 3 | pending |
| `tests/test_sales_quotation_expiry.py` | 3 | pending |
| `tests/test_sales_request_customer_role.py` | 3 | pending |
| `tests/test_sales_request_direct_order_status.py` | 1 | pending |
| `tests/test_sales_request_discount_inheritance_1041.py` | 1 | pending |
| `tests/test_sales_request_flow_status_1621.py` | 4 | pending |
| `tests/test_sales_request_list_currency.py` | 1 | pending |
| `tests/test_sales_request_qty_validation.py` | 6 | pending |
| `tests/test_sales_source_capacity_1391.py` | 2 | pending |
| `tests/test_saved_report_views.py` | 15 | pending |
| `tests/test_schema_contract_i18n.py` | 3 | pending |
| `tests/test_schema_upgrade_contract.py` | 8 | pending |
| `tests/test_search_select_batch_company_scope.py` | 1 | pending |
| `tests/test_search_select_company_filter.py` | 5 | pending |
| `tests/test_search_select_document_no_dedup_1464.py` | 3 | pending |
| `tests/test_search_select_inventory_delivery.py` | 1 | pending |
| `tests/test_search_select_module_permission.py` | 6 | pending |
| `tests/test_search_select_party_relevance.py` | 2 | pending |
| `tests/test_search_select_user_company_scope.py` | 8 | pending |
| `tests/test_sensitive_forms_csrf.py` | 8 | pending |
| `tests/test_sensitive_master_delete.py` | 9 | pending |
| `tests/test_sequence_period_counters.py` | 6 | pending |
| `tests/test_serial_cancel_lifecycle.py` | 19 | pending |
| `tests/test_serial_outgoing_concurrency_database.py` | 1 | pending |
| `tests/test_serial_posting_concurrency_database.py` | 1 | pending |
| `tests/test_server_bind_failure.py` | 1 | pending |
| `tests/test_server_entrypoint_credentials.py` | 5 | pending |
| `tests/test_session_security_disable_without_smtp.py` | 1 | pending |
| `tests/test_session_security_fail_closed.py` | 5 | pending |
| `tests/test_session_security_lockout_minutes.py` | 11 | pending |
| `tests/test_setup_catalog_language_selection.py` | 15 | pending |
| `tests/test_setup_claim_existing_false.py` | 1 | pending |
| `tests/test_setup_company_country.py` | 1 | pending |
| `tests/test_setup_company_errors.py` | 7 | pending |
| `tests/test_setup_config_guard.py` | 6 | pending |
| `tests/test_setup_finalize_once.py` | 6 | pending |
| `tests/test_setup_petty_cash_currency.py` | 1 | pending |
| `tests/test_smart_select_accessibility_2336.py` | 8 | pending |
| `tests/test_smart_select_markup.py` | 2 | pending |
| `tests/test_spreadsheet_export_sanitization.py` | 11 | pending |
| `tests/test_statement_service_contract.py` | 3 | pending |
| `tests/test_stock_adjustment_contract.py` | 6 | pending |
| `tests/test_stock_batch_value_adjustment_1878.py` | 4 | pending |
| `tests/test_stock_bin_insert_race.py` | 4 | pending |
| `tests/test_stock_bin_upsert_refresh.py` | 1 | pending |
| `tests/test_stock_cancellation_historical_cutoff.py` | 1 | pending |
| `tests/test_stock_entry_approval_cancel_flow_1872.py` | 1 | pending |
| `tests/test_stock_entry_cancel_batch_flow_2364.py` | 4 | pending |
| `tests/test_stock_entry_cancel_batch_negative_1876.py` | 10 | pending |
| `tests/test_stock_entry_decimal_boundary.py` | 13 | pending |
| `tests/test_stock_entry_detail_traceability.py` | 2 | pending |
| `tests/test_stock_entry_dimensions.py` | 22 | pending |
| `tests/test_stock_entry_duplicate_audit.py` | 4 | pending |
| `tests/test_stock_entry_duplicate_pending_cancellation_1897.py` | 3 | pending |
| `tests/test_stock_entry_edit_audit_snapshot.py` | 3 | pending |
| `tests/test_stock_entry_edit_decimal_rollback.py` | 6 | pending |
| `tests/test_stock_entry_edit_relation_append_only.py` | 11 | pending |
| `tests/test_stock_entry_inactive_uom.py` | 3 | pending |
| `tests/test_stock_entry_infinite_rate_submit_validation.py` | 3 | pending |
| `tests/test_stock_entry_inventory_account_purpose_1827.py` | 2 | pending |
| `tests/test_stock_entry_item_name_detail_1810.py` | 2 | pending |
| `tests/test_stock_entry_line_indexes.py` | 4 | pending |
| `tests/test_stock_entry_line_warehouses_1450.py` | 3 | pending |
| `tests/test_stock_entry_linked_edit.py` | 3 | pending |
| `tests/test_stock_entry_linked_edit_render.py` | 4 | pending |
| `tests/test_stock_entry_list_currency.py` | 1 | pending |
| `tests/test_stock_entry_outflow_functional_gl.py` | 2 | pending |
| `tests/test_stock_entry_posting_line_updates.py` | 4 | pending |
| `tests/test_stock_entry_purpose_i18n.py` | 2 | pending |
| `tests/test_stock_entry_purpose_titles.py` | 21 | pending |
| `tests/test_stock_entry_reuse_form_traceability_2340.py` | 1 | pending |
| `tests/test_stock_entry_reuse_pending_qty_1894.py` | 1 | pending |
| `tests/test_stock_entry_reuse_traceability_1895.py` | 1 | pending |
| `tests/test_stock_entry_source_header_hydration.py` | 7 | pending |
| `tests/test_stock_entry_source_xss_1867.py` | 4 | pending |
| `tests/test_stock_entry_warehouse_by_purpose.py` | 8 | pending |
| `tests/test_stock_entry_zero_functional_value.py` | 2 | pending |
| `tests/test_stock_ledger_book_entry_append_only.py` | 36 | pending |
| `tests/test_stock_ledger_book_entry_database_matrix.py` | 8 | pending |
| `tests/test_stock_negative_adjustment_zero_value.py` | 1 | pending |
| `tests/test_stock_reconciliation_cloud_controls_2342.py` | 2 | pending |
| `tests/test_stock_reconciliation_duplicate_lines.py` | 7 | pending |
| `tests/test_stock_reconciliation_edit_header_1835.py` | 6 | pending |
| `tests/test_stock_reconciliation_lot_serial_1215.py` | 3 | pending |
| `tests/test_stock_reconciliation_uom_841.py` | 2 | pending |
| `tests/test_stock_reconciliation_zero_cost_2290.py` | 3 | pending |
| `tests/test_stock_reversal_bin_sle_integration.py` | 4 | pending |
| `tests/test_stock_reversal_cancel_flow_1857.py` | 2 | pending |
| `tests/test_stock_reversal_capacity.py` | 2 | pending |
| `tests/test_stock_reversal_multilayer_1858.py` | 2 | pending |
| `tests/test_stock_valuation_future_layers_1214.py` | 3 | pending |
| `tests/test_stock_valuation_historical_2425.py` | 2 | pending |
| `tests/test_stock_valuation_layer_append_only.py` | 107 | pending |
| `tests/test_stock_valuation_layer_database_matrix.py` | 8 | pending |
| `tests/test_stock_zero_value_regularization.py` | 10 | pending |
| `tests/test_structural_integrity_guards.py` | 90 | pending |
| `tests/test_supplier_create_inactive.py` | 2 | pending |
| `tests/test_supplier_quotation_round_1079.py` | 1 | pending |
| `tests/test_task_labels_i18n.py` | 1 | pending |
| `tests/test_task_status_authorization.py` | 4 | pending |
| `tests/test_tax_pricing_inclusive_mixed.py` | 8 | pending |
| `tests/test_tax_rule_item_categories.py` | 8 | pending |
| `tests/test_tax_template_applicability.py` | 15 | pending |
| `tests/test_tax_template_item_behavior_validation.py` | 5 | pending |
| `tests/test_tax_template_metadata_alignment.py` | 2 | pending |
| `tests/test_tax_template_posting_integration.py` | 2 | pending |
| `tests/test_tax_template_sequence_validation.py` | 3 | pending |
| `tests/test_timezone_context_1514.py` | 4 | pending |
| `tests/test_token_requerido.py` | 9 | pending |
| `tests/test_tooling_config_contract.py` | 2 | pending |
| `tests/test_transaction_form_import_1448_1449_1450.py` | 4 | pending |
| `tests/test_transaction_form_import_description_1451.py` | 1 | pending |
| `tests/test_transaction_form_import_double_insert_1389.py` | 1 | pending |
| `tests/test_transaction_form_import_warehouse_1452.py` | 4 | pending |
| `tests/test_transaction_form_item_tracking.py` | 3 | pending |
| `tests/test_transaction_form_macros_consumers.py` | 2 | pending |
| `tests/test_transaction_grid_contract.py` | 7 | pending |
| `tests/test_transaction_import_currency_source_1533.py` | 2 | pending |
| `tests/test_transaction_import_party_role_1532.py` | 5 | pending |
| `tests/test_tree_macros_cycle_orphan_1860.py` | 7 | pending |
| `tests/test_trial_balance_opening_balance.py` | 14 | pending |
| `tests/test_ui_navigation_labels.py` | 2 | pending |
| `tests/test_unit_project_company_immutable.py` | 2 | pending |
| `tests/test_user_companies_form_errors.py` | 2 | pending |
| `tests/test_user_company_access_admin.py` | 3 | pending |
| `tests/test_user_email_identity.py` | 18 | pending |
| `tests/test_user_form_action_labels.py` | 5 | pending |
| `tests/test_user_token_cache_unavailable.py` | 7 | pending |
| `tests/test_utility_hardening_2132.py` | 8 | pending |
| `tests/test_valuation_method_change.py` | 2 | pending |
| `tests/test_valuation_method_concurrency.py` | 1 | pending |
| `tests/test_valuation_method_translation.py` | 2 | pending |
| `tests/test_ventas_orden_nuevo_from_order.py` | 1 | pending |
| `tests/test_warehouse_account_validation.py` | 4 | pending |
| `tests/test_warehouse_inventory_account_validation.py` | 5 | pending |
| `tests/test_warehouse_required_inventory_account_1739.py` | 3 | pending |
| `tests/test_withholding_certificate_cancelled_reissue.py` | 4 | pending |
| `tests/test_withholding_month_filter_validation.py` | 12 | pending |
| `tests/test_withholding_report_multicurrency_totals.py` | 1 | pending |
| `tests/test_xlsx_formula_reader_rejection.py` | 2 | pending |
| `tests/conftest.py` | — | pending |

## Notas de continuidad

- Continuar con el primer archivo pendiente del inventario; antes de tocar cada archivo ejecutar su línea base con `pytest -n auto <archivo>` y revisar todos sus casos.
- No iniciar refactor global de fixtures. `tests/conftest.py` se audita de forma dedicada y cualquier cambio allí requiere correr la suite completa inmediatamente.
- La suite contiene 5.740 casos recogidos, de los cuales 63 están omitidos por skip en la línea base; revisar la legitimidad de skips al auditar sus archivos.


### Revisión individual: `tests/test_admin_deactivation_revokes_session.py`

- Módulo: RBAC/autenticación; revocación de sesiones tras desactivar una cuenta.
- Dependencias: app SQLite compartida por worker, usuario de referencia admin y usuario de prueba UUID; módulo Cloud `admin` y `accounting` habilitados temporalmente. Limpieza explícita del usuario creado.
- Resultado previo: `.venv/bin/pytest -n auto tests/test_admin_deactivation_revokes_session.py` — 1 passed. Resultado final: mismo archivo 1 passed; junto con `test_admin_password_revokes_credentials.py`, `test_admin_role_list_active_only.py` y `test_admin_user_errors_i18n.py`: 13 passed.
- Clasificación: REPLACE de la verificación directa de `cargar_sesion` por operación observable: sesión autorizada, desactivación mediante POST administrativo, persistencia de `active=False` y `auth_version=1`, y redirección de la sesión anterior a login. El estado `_login_user` se limpia entre clientes porque el fixture autouse conserva un app context durante la prueba.
- Recalculo: no hay cálculo monetario; la versión esperada es 0 inicial + 1 por revocación.
- Contrato protegido: una sesión emitida no permite seguir usando `/app` luego de desactivar a su titular. La aserción de versión detecta además omisiones de revocación de credenciales.
- Linters: Black, Ruff y Flake8 pasaron. No se modificó código productivo.
- Commit: `c2f8f5f7` (`test: audit session revocation contract`; Refs: 1732).


### Revisión individual: `tests/test_admin_email_settings_validation.py`

- Módulo: administración cloud y configuración SMTP.
- Dependencias: fixture de app y usuario admin autenticado; claves SMTP persistidas en SQLite y restauradas por fixture; marcado skip explícito si el entorno está en modo Desktop.
- Resultado previo/posterior: 6 passed; con `test_admin_csrf_forms.py` y `test_admin_user_errors_i18n.py`: 17 passed.
- Clasificación: KEEP para los cinco rechazos de remitente vacío/mal formado, puerto no entero/fuera de rango y servidor vacío; KEEP para persistencia exitosa de servidor, puerto y remitente. Las cinco entradas invalidas parametrizan invariantes iguales y preservan cada error de dominio distinto.
- Evaluación independiente: el puerto aceptable se limita a enteros del rango inclusivo 1..65535; el caso `70000` prueba el límite superior excluyente y `nope` el rechazo sintáctico. El caso positivo usa puerto 587 y un remitente válido. No hay cálculos monetarios.
- Assertions comprueban error específico, ausencia de flash de éxito y snapshot persistido intacto en fallos; el caso válido verifica flash y valores guardados. No detecté expectativa falsa ni cambios requeridos.
- Linters: Black check, Ruff y Flake8 pasaron. No se ejecutó mutación; los checks anteriores detectarían omitir cada validación individual por la pérdida del mensaje y/o escritura de valores.
- Commit: ninguno; sin cambios de test.


### Revisión individual: `tests/test_admin_label_tables_render.py`

- Módulo: contratos de presentación administrativa para catálogo multilibro, listas de precios y conciliaciones de compras/ventas.
- Dependencias: render real de cuatro plantillas con objetos ORM transitorios; no persiste ni muta datos compartidos.
- Resultado previo/posterior: 4 passed; con `test_matching_config_enum_validation.py` y `test_accounting_unit_detail_404.py`: 37 passed.
- Clasificación: KEEP en los cuatro casos. Protegen estado localizado/acción disponible según estado, indicadores Sí/No de lista compra/venta/default, y traducción de tipos/tolerancias de compra y venta. Las verificaciones no cubren el mismo comportamiento.
- Evaluación independiente: valores monetarios de tolerancia son escalares mostrados tal cual (5 y 7); no se calculan importes ni se especifica que sean porcentajes sobre bases monetarias. Evita inferir fórmula financiera aquí.
- Assertion audit: celdas/filas asocian el texto a los objetos de entrada y rechazan literales técnicos (`True`/`False`, `percentage`/`absolute`). La estructura HTML se inspecciona solo para asociar el valor a la fila y columna visible del componente; no hay prueba repetida de backend. Las señales de `Desactivar` siguen el estado activo.
- Linters: Black check, Ruff y Flake8 pasaron. No ejecuté mutación manual; aserciones de ausencia de texto crudo y estado fallarían ante sustitución deliberada de labels.
- Commit: ninguno; no se encontró cambio que mejorara la protección del contrato.


### Revisión individual: `tests/test_admin_password_revokes_credentials.py`

- Módulo: autenticación y administración de usuarios; cambio de contraseña con revocación de credenciales.
- Dependencias: app SQLite, usuario objetivo UUID, administrador autenticado y módulo admin; fixture restaura el módulo y el test elimina al usuario aun ante fallo.
- Resultado previo: 1 passed. Resultado posterior: 1 passed; junto con `test_admin_deactivation_revokes_session.py` y `test_api_credential_issue_2285.py`: 10 passed.
- Clasificación: REFACTOR (un caso conservado). Se amplió el resultado observable para comprobar que la clave previa funciona antes, la clave nueva funciona después y la anterior deja de autenticar, junto con token nulo, `auth_version=1` y redirect a la lista.
- Contrato: el cambio administrativo invalida credenciales previas, guarda la nueva contraseña y conserva el acceso legítimo con la nueva. No hay cálculos monetarios.
- Resultado independiente: la autenticación llama a la lógica de negocio con pares usuario/clave esperados; no se comparan hashes ni se usan detalles criptográficos como expectativa.
- Linters: Black, Ruff y Flake8 pasaron.
- Commit: `38803442` (`test: verify admin password credential revocation`; Refs: 1355). No se modificó código productivo.


### Revisión individual: `tests/test_admin_price_forms_csrf.py`

- Módulo: administración de listas de precios y tarifas; CSRF, validación y edición concurrente.
- Dependencias: fixture crea artículo/lista/tarifa SQLite únicos por prueba, habilita CSRF real, guarda/restaura módulo admin y elimina filas; cliente admin con sesión Flask. La prueba de fallo de setup fuerza error al construir cliente para asegurar que el teardown del fixture revierte configuración y filas.
- Resultado previo/posterior: 22 passed. Selección relacionada (CSRF de admin, tarifas, duplicados, límites, precedencia UOM y catálogos de precio): 70 passed.
- Clasificación individual: KEEP para el teardown tras fallo de setup; token propio y rechazo sin token en alta de listas; tokens de formularios de alta/edición de tarifa; seis errores de alta (precio y cantidad no numéricos/no finitos, fechas inválidas) sin alta parcial; dos errores de edición sin mutación; criterios omitidos preservados; campos ocultos obsoletos ignorados; conflicto de versión de precio no sobrescribe cambio previo; alta completa conserva cantidad/vigencias; seis entradas inválidas de versión fallan cerrado sin mutar.
- Cálculos independientes: precios 10.00, 12.50, 18.75, 20.00 y 30.00 se verifican como valores Decimal exactos; `min_qty` 0/2/5/7 y fechas se comprueban como datos de contrato, sin convertirlos en cálculos de inventario o valoración. No se atribuye fórmula de costo/precio.
- Assertions: los rechazos verifican error específico y persistencia inalterada; actualizaciones verifican precio y criterios guardados; la segunda edición con `expected_price=10` no reemplaza `18.75`. La comprobación de fixture protege aislamiento de la infraestructura, no se presenta como contrato del producto. La prueba de versión acepta dos mensajes de rechazo para valores ausentes/no finitos, pero en todos los casos verifica respuesta fallida y snapshot idéntico.
- Linters: Black check, Ruff y Flake8 pasaron. No ejecuté mutación; las rutas feliz y fallidas comprueban token/valores persistidos y las mutaciones críticas (omitir guard CSRF, aceptar valor inválido o saltar control de versión) contradicen assertions explícitas.
- Commit: ninguno; no se encontraron cambios justificables a las pruebas.


### Revisión individual: `tests/test_admin_reference_validation_2324.py`

- Módulo: administración; referencias de impuestos, plantillas, dimensiones y compañías activas.
- Dependencias: cliente admin, módulo admin temporal, filas transitorias en SQLite con nombres/códigos UUID y configuración de idioma restaurada en `finally`. El autouse restaura datos por worker tras cada test.
- Resultado previo/posterior: 7 passed. Selección relacionada con validación de tipos fiscales, dimensiones inactivas/duplicadas y plantillas fiscales: 61 passed, 1 skip legítimo del entorno.
- Clasificación: KEEP de los siete tests. Protegen cuenta tributaria inexistente; compañía/currency de plantilla; tax ausente/inactivo en línea de plantilla; tipo/company de dimensión; company deshabilitada para plantilla y dimensión; y mensaje de company inválida en inglés. Casos de la misma ruta mantienen entradas inválidas distintas y fallos esperados diferentes.
- Assertions: se comprueba mensaje de dominio y ausencia de persistencia de la fila inválida; las líneas de plantilla comprueban colección vacía; la localización cambia el usuario a inglés y se restaura aun si falla. No se verifican detalles internos o números de llamadas.
- Cálculos: sin cálculos fiscales. El `rate=10` solo construye un Tax inactivo para comprobar una referencia rechazada; no afirma tasa ni contabilización.
- Linters: Black check, Ruff y Flake8 pasaron. No ejecuté mutación; las validaciones seleccionadas se prueban directamente y las assertions verifican ausencia persistida.
- Commit: ninguno; sin cambios.


### Revisión individual: `tests/test_admin_role_form_i18n.py`

- Módulo: RBAC/admin, traducciones de formularios de roles.
- Dependencias: fixture de admin inglés con módulos y usuario únicos; cleanup de roles por nota, usuario y estado del módulo; sesión autenticada directa.
- Resultado previo/posterior: 4 passed. Selección relacionada con listado de roles, enums fiscales y etiquetas de formularios de usuarios: 16 passed.
- Clasificación: KEEP de los cuatro escenarios: botón traducido en alta, botón traducido en edición, nombre duplicado rechazado en alta y nombre duplicado rechazado en edición conservando el nombre anterior. Son estados observables distintos, no redundantes.
- Assertions: UI real vía endpoints HTTP; mensajes ingleses exactos y ausencia del español para evitar falso positivo por fallback; duplicados no insertan otra fila y edición inválida no cambia la fila.
- Cálculos: no aplica.
- Linters: Black check, Ruff y Flake8 pasaron; sin cambios productivos. No ejecuté mutación; fallar traducciones o permitir duplicados contradice directamente las verificaciones.
- Commit: ninguno; sin cambios necesarios.


### Revisión individual: `tests/test_admin_role_list_active_only.py`

- Módulo: RBAC/admin, roles asignables activos y revocados.
- Dependencias: usuario único, un rol activo, uno revocado, módulo admin temporal y cliente admin; fixture elimina asignaciones, usuario y roles aun después de cada caso.
- Resultado previo: 3 passed. Resultado posterior: 2 passed; con formularios i18n, integridad y concurrencia de roles: 12 passed.
- Clasificación: KEEP para que la tabla de usuarios muestre solamente el rol activo; REFACTOR del formulario para localizar ambos checkboxes y comprobar activo marcado y revocado disponible/desmarcado; MERGE del antiguo caso separado de disponibilidad revocada hacia esa misma prueba de formulario.
- Justificación: los dos casos del formulario comprobaban conjuntamente el estado de una asignación revocada en una misma respuesta y contrato. La assertion anterior solo requería cualquier opción sin marcar y no demostraba que fuera precisamente la opción revocada. La nueva prueba identifica ambos IDs y verifica el estado exacto.
- Cálculos: no aplica. No se depende del orden de ejecución ni de filas residuales.
- Linters: Black, Ruff y Flake8 pasaron. No ejecuté mutación; invertir disponibilidad o selección de los roles hace fallar sus assertions de checkbox.
- Commit: `4ea4e3fb` (`test: consolidate revoked role form contract`; Refs: 2064). Sin cambios de producto.


### Revisión individual: `tests/test_admin_role_permission_concurrency.py`

- Módulo: RBAC y concurrencia al reemplazar una matriz de permisos de rol.
- Dependencias: app SQLite dedicada en `tmp_path` o backend externo opt-in, módulo admin preexistente en motores remotos, usuario/rol/módulo únicos y barrera determinística de dos POST simultáneos; cleanup de filas y motor. Timeout explícito evita cuelgues.
- Resultado previo/posterior: 1 passed. Repetición aislada `pytest -n 2`: 1 passed; con pruebas relacionadas de integridad de asignaciones/listado: 8 passed.
- Clasificación: KEEP. Assertion exacta de dos respuestas aceptadas y una sola fila final para rol/módulo que contiene una de las dos matrices completas enviadas. Detecta la unión corrupta y filas parciales, sin fijar cuál solicitud gana una carrera legítima.
- Cálculos: no aplica. La ejecución concurrente usa dos workers internos sincronizados dentro del test; pytest-xdist también se conserva.
- Revisé skip del backend externo: exige `CHECK_DATABASE=true`, y no modifica el módulo admin si la base remota no está preconfigurada.
- Linters: Black check, Ruff y Flake8 pasaron. La repetición con distinto número de workers es validación de determinismo, no mutación manual.
- Commit: ninguno; no se requieren cambios. Issue #2000 ya tiene commits de cobertura y estado separado; esta auditoría no cambia etiquetas.


### Revisión individual: `tests/test_admin_tax_enums_translation.py`

- Módulo: administración fiscal; traducción de tipos de impuesto, aplicación, plantilla, base y comportamiento de líneas.
- Dependencias: usuario admin de referencia, módulo admin temporal, filas únicas por UUID. Fixtures restauran el estado del módulo y eliminan líneas, plantilla e impuesto al terminar; se retiró lista global mutable `FONDOS`.
- Resultado previo: 4 passed. Resultado final: 4 passed; selección relacionada de validación y metadatos fiscales: 21 passed.
- Clasificación: REFACTOR de las cuatro assertions de presentación para extraer texto visible e ignorar atributos/orden de celdas; REFACTOR de limpieza hacia fixture de datos autónomo. Contratos y número de casos se conservan.
- Contratos: `percentage`/`both` se muestran como Porcentaje/Compra y venta; `fixed` se muestra como Fixed amount en inglés; `buying`, `net_document`, `additive` se muestran Compra, Documento neto, Aditivo; un impuesto inactivo conserva su nombre histórico en la pantalla y no expone su ID en texto.
- Cálculos independientes: no hay cálculo fiscal. Tasa 10 solo integra una fila de impuesto de ejemplo y no se afirma resultado impositivo.
- Linters: Black, Ruff y Flake8 pasaron. La primera validación reveló `InvalidRequestError` al abrir una transacción anidada durante cleanup luego de una solicitud HTTP; se corrigió la fixture para limpiar/confirmar en la sesión ya abierta y el archivo volvió a pasar. Sin cambios al producto.
- Commit: `0d42299e` (`test: decouple fiscal labels from markup`; Refs: 1911).


### Revisión individual: `tests/test_admin_tax_rule_form.py`

- Módulo: administración fiscal; validación de formularios y publicación de documentos con impuestos.
- Dependencias: fixtures de compañía, usuarios, impuestos y cuentas; escenarios cubren formulario, validación, cálculo y publicación en libros activos.
- Resultado previo: 42 passed. Resultado final: 40 passed; fiscal/accounting selection: 116 passed. Suite completa post-fix: 5,658 passed, 61 skipped, 5,719 collected, 20:22 con `pytest -n auto`.
- Clasificación: KEEP 37; REFACTOR 2 para validar el método fiscal mediante resultado público del motor y resolver reglas de retención mediante `build_calculation_context`; REPLACE 1 helper privado de asientos por publicación completa con cuenta fiscal ajena persistida; REMOVE 2 checks duplicados del helper privado de referencias. Los casos de alta/edición con cuentas no utilizables siguen protegidos por pruebas de rutas que verifican rechazo y ausencia de mutación.
- Contratos: formularios y referencias fiscales válidas; cálculo por tasa; contexto de retención ignora una regla por defecto de proveedor de otra compañía y conserva una regla genérica válida; publicación rechaza cuenta contable de otra compañía antes de persistir GL y mantiene el documento en borrador.
- Cálculo independiente del defecto: factura NIO 100.00 × 10% = impuesto 10.00; total 110.00. Antes del fix el posting aceptaba cuenta fiscal de compañía ajena y persistía seis líneas (tres por cada libro activo), balanceadas pero con violación de aislamiento. La prueba primero falló con `DID NOT RAISE PostingError`; tras la corrección verificó rechazo, `docstatus == 0` y cero GL.
- Corrección excepcional mínima de producto: `posting_service._create_gl_entry` ahora comprueba que la cuenta del asiento pertenece a la compañía del contexto, antes de crear la fila. Detalle reproducible en `production-code-changes.md`.
- Linters y checks: Black, Ruff, Flake8, pydocstyle y mypy completos; complexipy del archivo productivo dentro del máximo 20; `git diff --check` pasó. Sin workflows modificados. Mutación real previa a la corrección: el test de regresión falla contra el código anterior.
- Commits: `64dc3213` (`fix: validate company scope for GL accounts`; Refs: 2018) y `f22c6e51` (`test: audit fiscal rule posting contracts`; Refs: 2018). Registro de producción: `production-code-changes.md`.


### Revisión individual: `tests/test_admin_tax_type_validation.py`

- Módulo: configuración fiscal; tipos de impuesto permitidos, entrada HTTP de tasas y aplicación por plantilla.
- Dependencias: app SQLite por worker, cliente admin autenticado, fixture que habilita/restaura módulo admin; nombres únicos. Filas temporales se eliminan en `finally` o rollback.
- Resultado previo: 10 passed. Final: 9 passed; selección de cálculo fiscal, posting e integración de plantillas: 21 passed.
- Clasificación por casos: KEEP 3 (persistencia de `percentage`/`fixed` y rechazo del modelo); REFACTOR 4 (rechazo HTTP de tipo manipulado ya no repite el POST; las tres tasas inválidas prueban recuperación de sesión y limpieza aun al fallar); REPLACE 3 casos del adaptador privado por 2 recorridos públicos de plantilla (impuesto fijo y tipo heredado corrupto). Un POST repetido y no una prueba completa fue eliminado.
- Assertions y cálculos: tasa inválida produce feedback HTTP, no deja Tax y permite una alta válida. Tipos válidos persisten su valor exacto. Regla independiente para el fijo: importe fijo 25.00 añadido a subtotal neto 100.00 = 125.00. Una tax_type legado no soportado hace fallar `calculate_document_total_with_taxes` en lugar de convertirse silenciosamente a porcentaje.
- Mutación/defecto de producto: no se detectó defecto de producto. El caso corrupto fuerza de forma controlada un dato inválido mediante `UPDATE` para validar la frontera pública; rollback asegura aislamiento. No se hicieron cambios al código productivo.
- Linters: Black, Ruff, Flake8 del archivo y los cinco checks CI completos del producto (Flake8, Ruff, pydocstyle, mypy en 262 archivos y Black en 262 archivos) pasaron; `git diff --check` pasó. Sin cambios a workflows.
- Commit: `ed7693ef` (`test: audit tax type validation contracts`; Refs: 1685, 2387). Comentarios de auditoría publicados en ambos issues; sin cambios de estado ni etiquetas.


### Revisión individual: `tests/test_admin_user_errors_i18n.py`

- Módulo: i18n de errores de administración de usuarios.
- Dependencias: app SQLite por worker, usuario admin de referencia autenticado, locale de usuario cambiado temporalmente a `en` y módulo admin habilitado/restaurado en `finally`.
- Resultado previo: 8 passed. Final: 8 passed; selección de formulario i18n de roles, revocación de credenciales e identidad de correo: 31 passed.
- Clasificación: KEEP 7 comprobaciones parametrizadas del contrato de traducción del catálogo (cada msgid tiene msgstr inglés exacto); REFACTOR 1 flujo HTTP de contraseña débil, ahora verifica el texto inglés completo y que la contraseña anterior sigue autenticando, así detecta un cambio parcial indebido.
- Contratos: errores de portal, usuario/correo duplicados, conversión de usuario con roles y contraseña débil cuentan con traducciones configuradas; un rechazo de contraseña débil se muestra en inglés al usuario con locale inglés y deja vigente la credencial anterior.
- Cálculos: no aplica. Assertions de mensaje visible, rechazo HTTP y autenticación funcional anterior; sin mocks ni mutación persistida deliberada.
- Riesgo residual: las seis traducciones distintas de contraseña se verifican en catálogo y uso con gettext; este archivo no envía los POST específicos de portal/duplicados/retiro de roles en locale inglés. Las rutas y sus contratos funcionales están cubiertos en archivos relacionados; el gap de integración en inglés ya estaba documentado en #1740 y no se consideró bloqueante para esta auditoría.
- Linters: Black (127), Ruff, Flake8 y `git diff --check` pasaron. Sin cambios de producto o workflows.
- Commit: `6b17c438` (`test: strengthen user error locale contract`; Refs: 1740). Comentario de auditoría añadido al issue sin cambiar estado ni etiquetas.


### Revisión individual: `tests/test_admin_user_roles_integrity.py`

- Módulo: RBAC; unicidad, persistencia de asignaciones revocadas, reactivación, reemplazo HTTP y concurrencia.
- Dependencias: fixture crea app Cloud con archivo SQLite único en `tmp_path`; crea administrador, objetivo y tres roles reales; el cliente de Flask autentica al admin; cada worker/thread usa sesión propia y el engine se dispone al cerrar fixture.
- Resultado previo: 5 passed. Final: 5 passed; selección relacionada de lista, concurrencia de permisos y formulario de roles: 12 passed con xdist.
- Clasificación: KEEP los cinco contratos. REFACTOR de la prueba de unicidad para confirmar primero la asignación activa, luego rechazar el duplicado inactivo y comprobar tras rollback que permanece exactamente una fila activa. Las pruebas de reemplazo cubren revocar manteniendo la fila, reactivar en sitio, transiciones por endpoint y carrera con estado final correspondiente a una solicitud completa.
- Assertions/cálculos: las dos matrices rivales no tienen ganador preseleccionado; el estado final debe ser exactamente una de las dos matrices, sin unión parcial, y las filas del par de vínculos persisten. No hay cálculos monetarios.
- Paralelismo: carrera interna con `Barrier` y dos threads sobre SQLite de archivo con timeout, cleanup de sesión por thread; xdist externo n=4 pasó.
- Linters: Black/Ruff/Flake8 del test; Flake8, Ruff, pydocstyle, mypy y Black completos del producto pasaron; `git diff --check` OK. Sin cambio productivo ni workflow.
- Commit: `b5ca458e` (`test: assert role duplicate rollback integrity`; Refs: 1682, 2006). Comentarios agregados en ambos issues, sin cambio de estado o etiquetas.


### Revisión individual: `tests/test_advance_allocation_direction.py`

- Módulo: O2C/S2P y Document Flow; aplicar anticipos a facturas AR/AP de dirección, tercero y compañía correspondientes.
- Dependencias: app y SQLite `StaticPool` exclusivos por caso vía `entorno_contable_aislado`, Parties de referencia, facturas/pagos sintéticos con importes y monedas explícitos; para compañía cruzada se crea `alpha` con datos válidos. El segundo cliente de la prueba de identidad tiene código UUID.
- Resultado previo: 8 passed. Final: 10 passed; con flujo Cloud completo y settlement en moneda: 14 passed. La suite conserva ejecución `pytest -n auto`.
- Clasificación: REFACTOR los ocho escenarios del validador privado hacia `apply_advance_to_invoice`; verifican efectos observables. ADD dos rechazos críticos no encontrados en pruebas existentes: compañía distinta y otro cliente de la misma clase. No se eliminan escenarios.
- Contratos/assertions: `pay` no se aplica a venta; `receive` no se aplica a compra; party type y party ID deben corresponder; compañía debe coincidir; la factura debe ser estándar; la relación activa reduce remanente y una fila huérfana no lo reduce; los pares válidos generan `PaymentReference` con tipo, tercero, importes, saldos anterior/posterior correctos y `DocumentRelation` activa. Rechazos verifican ausencia de referencia, relación, líneas AP/AR y GL; el caso con vínculo previo conserva su evidencia existente.
- Cálculos independientes: factura y anticipo 100 NIO, asignación 25 NIO, tasa efectiva 1 por moneda idéntica; saldo 100 − 25 = 75. Referencia activa previa 80 deja 20 de anticipo, por lo que 25 se rechaza. La huérfana no participa en la suma de aplicaciones enlazadas; se apunta a una factura distinta para no colisionar con unicidad pago/factura.
- Mutación: omitir temporalmente la condición de tercero exacto hizo fallar el test por recibir `ValueError` tardío de AP/AR en lugar del `DocumentFlowError` esperado; se restauró `payment.py` inmediatamente, se verificó diff productivo vacío y el archivo volvió a pasar 10/10. Esto confirma discriminación del guard contractual; la segunda barrera AP/AR también rechaza la discrepancia tardía.
- Linters: Black/Ruff/Flake8 del archivo y Flake8/Ruff/pydocstyle/mypy (262 archivos)/Black (262 archivos) completos pasaron; `git diff --check` OK. Sin cambios de producto o workflow.
- Commit: `319cc592` (`test: audit public advance allocation contracts`; Refs: 1495). Comentario añadido al issue sin modificar estado/etiquetas.


### Revisión individual: `tests/test_advance_settlement_currency_1569.py`

- Módulo: O2C, aplicación de anticipo multimoneda y contabilización del neteo en multi-ledger.
- Dependencias: app SQLite aislada, factura USD y anticipo NIO con documentos fuente publicados y GL balanceado por libro activo; autorización real de actor en el flujo público; tasa de asignación explícita para el caso exitoso.
- Resultado previo: 2 passed. Final: 3 passed; junto con asignación direccional y flujo Cloud: 15 passed con xdist de cuatro workers.
- Clasificación: conservar el cálculo fallback sin GL (10 USD × 36 = 360 NIO); reemplazar la prueba que solo verificaba forwarding a un helper privado por el recorrido público con GL persistido; agregar rechazo sin tasa y ausencia de toda nueva evidencia. Final 3 pruebas.
- Contratos: USD 100 × 36.5 = NIO 3,650 para la factura; el anticipo NIO 3,650 se netea debitando anticipos y acreditando AR por 3,650 en cada libro activo. Se comprueba igualdad contable por libro, dos líneas por libro y cantidad mínima de dos libros. El rechazo por tasa faltante conserva exactamente PaymentReference, DocumentRelation, AR/AP y GL anteriores.
- Mutación: sustituir temporalmente el importe NIO de pago por el importe USD asignado hizo fallar el flujo porque producía una diferencia cambiaria sin cuenta configurada; se restauró `payment.py`, se confirmó diff productivo vacío y las tres pruebas volvieron a pasar.
- Defecto de producto: no se detectó en este archivo; no hubo modificaciones productivas.
- Linters: Black, Ruff, Flake8 del test; Flake8, Ruff, pydocstyle, mypy y Black completos del producto pasaron; `git diff --check` OK.
- Commit: `0bf55040` (`test: audit FX advance settlement postings`; Refs: 1569, 2406). Se comentarán los issues; #2406 tenía el seguimiento transferido a certificación y no se alteró su estado ni etiquetas.


### Revisión individual: `tests/test_analytics_reversal_scope.py`

- Módulo: R2R/analytics, alcance de anulaciones y reversiones GL por fecha y período.
- Dependencias: app SQLite aislada por caso, un libro principal, cuentas de ingreso/costo/gasto y líneas GL persistidas en dos períodos contables.
- Resultado previo: 3 passed. Final: 3 passed; junto con `test_analytics_reversed_range.py`, 7 passed mediante xdist.
- Clasificación: KEEP los tres escenarios funcionales; REFACTOR del helper para quitar un argumento de fixture que no se usaba. Sin pruebas eliminadas.
- Contratos: reversa interperíodo efectiva en el periodo de posting; pareja de anulación intraperíodo de efecto cero; KPI y dashboard reflejan reversas activas de ingreso/costo/gasto. El set confirma métricas por fecha, clasificación y vista.
- Cálculos independientes: crédito original de ingreso 100 → reversa débito 100, ingreso −100; reversa de costo de 30 y gasto de 40 → gross margin −100 − (−30) = −70; net income −100 − (−30) − (−40) = −30. El dashboard agrupa costo+gasto: −30 + −40 = −70; utilidad −100 − (−70) = −30.
- Mutación: forzar la condición `is_reversal=False` hizo fallar dos escenarios (income real 0 en vez de −100); restauré inmediatamente `cancellation_scope.py`, comprobé diff productivo vacío y 7 pruebas relacionadas exitosas.
- Defectos productivos: no detectados. Linters Black, Ruff y Flake8 del test pasaron; no se modificaron producto ni workflows.
- Commit: `adcf255a` (`test: simplify analytics reversal fixtures`; Refs: 1582). Comentario de auditoría publicado sin cambios de estado ni etiquetas.


### Revisión individual: `tests/test_analytics_reversed_range.py`

- Módulo: R2R/analytics; validación de rangos de fechas expuesta por cuatro servicios públicos.
- Dependencias: fixture Flask con app context; los servicios de consulta son read-only y el caso no requiere datos de negocio.
- Resultado previo: 4 passed. Final: 4 passed; junto con `test_analytics_reversal_scope.py`, 7 passed mediante xdist.
- Clasificación: KEEP los cuatro contratos parametrizados; REFACTOR con IDs `metric_value`, `kpi_snapshot`, `trend` y `concentration` para que el diagnóstico no dependa del índice anónimo de lambda. No se eliminaron casos.
- Contrato/assertions: cada servicio rechaza el rango `2026-12-31` a `2026-01-01` con ValueError cuyo mensaje indica fecha inicial. El resultado no debe ser una lista vacía ni un KPI sin datos.
- Mutación: hacer que `_validate_period` acepte silenciosamente el rango invertido hizo fallar los cuatro casos con `DID NOT RAISE`; se restauró `analytics.py`, diff productivo vacío, y se revalidó el archivo 4/4.
- Cálculos/defectos: no aplica; no se detectaron defectos productivos. Black, Ruff, Flake8 y `git diff --check` pasaron; sin cambios productivos ni workflows.
- Commit: `ef0e6177` (`test: name analytics range validation cases`; Refs: 1969). Comentario agregado al issue sin cambiar estado ni etiquetas.


### Revisión individual: `tests/test_api_credential_issue_2285.py`

- Módulo: API/auth Cloud; entrega, autenticación, rotación, revocación, alcance de compañías y disponibilidad según modo.
- Dependencias: Flask app Cloud y SQLite en memoria por test; login/password reales; cliente API nuevo para no reutilizar sesión web; usuarios activos/inactivos con concesiones explícitas; no mocks de autenticación.
- Resultado previo: 8 passed. Final: 8 passed; con validación JWT, revocación de contraseña/sesiones y endpoint de administración: 19 passed con xdist.
- Clasificación: KEEP ocho escenarios; REFACTOR autenticación helper para usar POST real a `/login` en lugar de escribir claves internas de Flask-Login, extracción del token desde el campo de entrega, status exacto HTTP en el helper API; fortalecidas las vistas `no-store` y los efectos de acción desconocida. Sin eliminación ni alta de tests.
- Contratos/assertions: credencial entregada solo en respuesta de emisión y no repetida en GET; hash SHA-256 persistido; Authorization real permite el endpoint; rotar/revocar/desactivar usuario devuelve 401 para credenciales inválidas; login web conserva credencial API, y revocación API conserva sesión/token web; `no-store`; usuario sin concesiones es 403; las compañías visibles no se amplían; interfaz no expuesta en Desktop; acción desconocida 400 no altera huella/hash/versión ni JWT web.
- Mutación: cambiar temporalmente respuesta estándar de rechazo de token de 401 a 500 hizo fallar cuatro asserts de rotación, revocación y usuario inactivo; se restauró `api/__init__.py`, se confirmó diff productivo vacío y archivo/relacionados 19 passed.
- Cálculos/defectos: no aplica; no se identificaron defectos productivos. Black, Ruff, Flake8 del test y `git diff --check` pasaron; sin workflows ni producto modificados.
- Commit: `b5a46895` (`test: assert API credential response contracts`; Refs: 2285). Comentario publicado; sin cambio de estado ni etiquetas.


### Revisión individual: `tests/test_approval_approve_reject_concurrency.py`

- Módulo: aprobaciones; serialización de rechazo y aprobación concurrentes para una solicitud.
- Dependencias: PostgreSQL real, `CHECK_DATABASE=true`, `pg_stat_activity`, dos conexiones transaccionales y dos threads sincronizados por Events/Lock; xdist corre el caso en worker separado. Reglas y finalización de documento se sustituyen para aislar la serialización; lectura `FOR UPDATE`, estados, acciones y persistencia son reales.
- Resultado previo y posterior: skipped en este entorno porque configuración local es SQLite, `CHECK_DATABASE` no está habilitado y no existe `pg_isready`. No hubo cambios en el archivo. La workflow `.github/workflows/databases.yml` configura PostgreSQL 16, activa `CHECK_DATABASE=true` y ejecuta `pytest -m database --full`; el caso debe ejecutarse allí al validar el branch publicado.
- Clasificación: KEEP el único caso de concurrencia. La barrera prueba que rechazo ya obtuvo el lock antes de que aprobación intente tomarlo; `pg_stat_activity` confirma espera real por lock; tras confirmar rechazo, el segundo actor ve solicitud no pendiente. El estado final exige una solicitud `Rejected` y exactamente una acción `reject`.
- Atomicidad/aislamiento: las operaciones usan sesiones/thread contexts independientes y commits reales. El cleanup libera eventos, elimina acciones/solicitud/usuario/grants/entidad/moneda y dispone el engine.
- Lint: Black, Ruff y Flake8 del archivo pasaron. Sin cambios de test, producto o workflows; no se creó commit vacío. Comentario en #2076 detalla la limitación local y ejecución esperada en CI, sin cambiar estado ni etiquetas.


### Revisión individual: `tests/test_approval_cancel_fail_closed_1728.py`

- Módulo: aprobación de anulaciones; fallo cerrado ante regla ausente o fallo al crear solicitud, con cancelación directa solo cuando el motor está deshabilitado.
- Dependencias: app SQLite Cloud aislada por test; `StockEntry` y `PurchaseOrder` reales; cliente autenticado por login HTTP; una prueba sustituye únicamente `request_cancellation` para inyectar error de política.
- Resultado previo: 4 passed. Final: 4 passed; con despacho de cancelación aprobado y notas de compra: 11 passed con xdist.
- Clasificación: KEEP los cuatro escenarios. REFACTOR `_cliente` para usar `/login` real en lugar de escribir claves privadas de sesión; los tests de excepción y motor deshabilitado ahora afirman respuesta 200 y ausencia de solicitud persistida.
- Contratos/assertions: regla inexistente no informa pendiente ni cancela stock entry/orden; estado permanece `docstatus=1` y sin solicitudes; excepción del motor tampoco cambia estado ni deja solicitud; motor deshabilitado sí cancela la orden (`docstatus=2`) sin solicitud. Los caminos exitoso y rechazado se distinguen por estado y evidencia persistida.
- Mutación: cambiar temporalmente `request_cancellation_or_fail` para retornar `None` ante ausencia de regla hizo fallar los dos escenarios sin regla, al detectar ausencia del error que bloquea el falso estado pendiente. Restauré `approval_engine.py`, diff productivo vacío, y corrí 11 pruebas relacionadas exitosamente.
- Defectos/producto: no hubo defectos detectados ni cambios productivos o de workflows. Black, Ruff y Flake8 del test pasaron.
- Commit: `84d690ef` (`test: audit approval cancellation fail-closed`; Refs: 1728). Comentario añadido sin cambiar estado ni etiquetas.


### Revisión individual: `tests/test_approval_cancel_posted_dispatch.py`

- Módulo: aprobación de anulación de documentos posteados; despacho hacia cancelación contable real.
- Dependencias: SQLite aislada por caso, nota de débito con Party/Item/UOM y ApprovalMatrix reales; la nota se envía mediante `ApprovalEngine.handle_submission`, la petición de cancelación se persiste y se aprueba mediante `ApprovalEngine.approve`. GL y subledger reales; sin mock de la ruta de contabilización.
- Resultado previo: 3 passed. Final: 1 passed; junto con cancelación de notas de compra y landed cost: 6 passed bajo xdist.
- Clasificación: `import_landed_cost` de la prueba parametrizada privada se REMOVE por redundante con `test_landed_cost_cancel_approval_2386.py`, que cubre petición/aprobación y GL/SVL/relaciones end-to-end. `sales_debit_note` de esa parametrización se REPLACE por el caso público de abajo. Se REMOVE la prueba que solo inspeccionaba `_POSTED_CANCEL_DOCTYPES`. Resultado 3→1, con mejor protección observable.
- Contrato: la aprobación real de la cancelación termina `docstatus=2`, solicitud de `cancel_sales_debit_note` Approved y una acción approve. La publicación fuente produce NIO 100 de débito AR y crédito ingreso por libro activo; la cancelación conserva originales cancelados y crea reversos no cancelados con misma cuenta/libro e importes exactos intercambiados. AR/AP conserva evidencia +100 y −100 enlazada con `reversal_of`; suma documental cero.
- Mutación: retirar temporalmente `sales_debit_note` del dispatch de cancelación dejó el documento en `docstatus=1` y falló la nueva prueba en la aserción del estado. Restauré `approval_engine.py`, diff productivo vacío, y reejecuté 6 pruebas relacionadas exitosamente.
- Hallazgos: los mocks anteriores demostraban llamada interna pero no efecto; el caso de landed cost sí tiene cobertura real en #2386. No hubo defectos de producto ni cambios a workflows. Black, Ruff, Flake8, pydocstyle y `git diff --check` pasaron.
- Commit: `67fa4cfe` (`test: verify approved sales note cancellation`; Refs: 1642). Comentario en #1642 publicado sin cambios de estado ni etiquetas.

| `tests/test_approval_cancel_purchase_notes_1642.py` | 2 | audited | 4→2; remove 2 structural checks, replace 2 private executor calls with approved credit/debit note cancellation flows. Baseline 4 passed; final + related 5 passed; exact GL/AP and relation/allocation evidence; dispatch mutation detected; checks OK; commit `b55dfb8f`; #1642.

### Revisión individual: `tests/test_approval_cancel_purchase_notes_1642.py`

- Módulo: aprobación de anulación de notas de crédito y débito de compra.
- Dependencias: SQLite aislada por caso; factura proveedor, nota, aprobación, GL, subledger AP y relaciones persistidas mediante servicios reales. Se habilita explícitamente la configuración de factura directa del proveedor para el escenario.
- Resultado previo: 4 passed. Final: 2 passed; con dispatch de ventas, landed cost y cancelación de nota de crédito: 5 passed bajo xdist.
- Clasificación: REMOVE las dos assertions de membresía de constantes; REPLACE los dos llamados directos a `_execute_cancel` con cancelación aprobada por los servicios públicos para ambos tipos documentales. Cuatro pruebas iniciales se convierten en dos escenarios funcionales completos.
- Cálculo independiente: para nota de crédito NIO 100 (retorno), gasto crédito 100 y AP débito 100; el documento AP aporta −100. Su anulación intercambia debe/haber y agrega +100. Para nota de débito NIO 100, gasto débito 100 y AP crédito 100; el documento aporta +100 y su reverso −100. En ambos casos el subledger neto queda en cero; por cada libro activo hay evidencia original y reverso con mismo libro/cuenta y cifras intercambiadas.
- Contratos/assertions: solicitud de cancelación aprobada, estado terminal cancelado, acción de aprobación, GL original bajo lápida y reverso append-only enlazado, saldos AP opuestos enlazados, relación de factura revertida y asignaciones de nota de crédito canceladas.
- Mutación: retirar temporalmente `purchase_credit_note` del dispatch dejó el documento en `docstatus=1` y la prueba falló. Mutación restaurada; no queda diff productivo.
- Checks: archivo y tres grupos relacionados, 5 passed con xdist; Black, Ruff, Flake8, pydocstyle y `git diff --check` pasaron.
- Hallazgos/producto: no se identificaron defectos ni se modificó producto o workflow.
- Commit: `b55dfb8f` (`test: audit approved purchase note cancellations`; Refs: 1642).

| `tests/test_approval_count_scope.py` | 9 | audited | 10→9; remove SQL table/query-count test tied to ORM query shape; authenticate HTTP cases through login; fix pagination dates. Baseline 10 passed; final + related 13 passed; authorization mutation detected; checks OK; commit `381477bb`; #2059.

### Revisión individual: `tests/test_approval_count_scope.py`

- Módulo: alcance Cloud de insignia y bandeja de aprobaciones, revocación de acceso, cambios de regla y paginación.
- Dependencias: SQLite en memoria por fixture; dos compañías, usuarios/roles, reglas y solicitudes reales. Los casos HTTP ahora pasan por `/login`; `_contar` usa el servicio en request context para el contrato de insignia.
- Resultado previo: 10 passed. Final: 9 passed; con `test_approval_invalid_action_review.py` y `test_document_status_multiple_approvals.py`, 13 passed con xdist.
- Clasificación: KEEP los nueve comportamientos de acceso, persistencia de toggle y páginas visibles. REFACTOR autenticación de cliente, que ya no escribe `_user_id`/`_fresh` privados de Flask-Login; fechas de orden ahora parten de `datetime(2099, 1, 1)` fijo. REMOVE una prueba que contaba SELECT por nombres de tablas; ese detalle acoplaba el test a la forma SQL/ORM y solapaba la verificación funcional 20+5 filas con navegación siguiente/anterior. La eliminación no retira un contrato de negocio.
- Contratos/assertions: insignia y bandeja solo exponen las compañías y módulos autorizados; reglas de importe fuera de rango excluidas; administrador Cloud limitado a concesiones aun después de revocar acceso; POST directo no crea acción ni cambia estado; toggle conserva regla y cambia estado persistido; paginación muestra 20 y 5 documentos distintos.
- Mutación: quitar temporalmente la evaluación final de `ApprovalEngine.can_approve` hizo que `test_aprobador_solo_cuenta_su_compania` contara 3 en vez de 2; el caso del administrador restringido también corrió y pasó. Restauré el servicio y no hay diff productivo. Una mutación separada que amplió solo los candidatos de compañía sobrevivió: ese prefiltrado es optimización defensiva, y la autorización final sigue protegiendo el resultado funcional.
- Checks: archivo más dos grupos relacionados, 13 passed con xdist; Black, Ruff, Flake8, pydocstyle y `git diff --check` pasaron. La primera corrida pos-edición detectó un import `timedelta` faltante y luego lint encontró import redundante; ambos se corrigieron antes de la corrida final.
- Defectos/producto: ninguno; sin cambios productivos o de workflow.
- Commit: `381477bb` (`test: audit pending approval scope`; Refs: 2059).

| `tests/test_approval_engine_doctypes.py` | 2 | audited | 3→2; remove duplicate successful debit-note dispatch (covered more fully in approved cancellation flow) and redundant private `_execute_submit` assertion; strengthen persisted bank transaction check after rejected request. Baseline 3 passed; final + related 3 passed; unsupported-type mutation detected; checks OK; commit `6a9b967b`; #1022.

### Revisión individual: `tests/test_approval_engine_doctypes.py`

- Módulo: rechazo seguro de tipos documentales sin flujo de aprobación.
- Dependencias: fixture SQLite contable; movimientos bancarios, reglas, solicitudes y acciones persistidos. Los dos casos de tipo no soportado ejercitan `request_approval` y `approve` públicos.
- Resultado previo: 3 passed. Final: 2 passed; junto con `test_approval_cancel_posted_dispatch.py`, 3 passed bajo xdist.
- Clasificación: REMOVE prueba de nota de débito de venta aprobada y posteada, duplicada por flujo real de aprobación y cancelación, que además verifica importes GL exactos por libro. REMOVE llamada directa redundante a `_execute_submit`; el fallo de `approve` público protege despacho y estado/acciones. REFACTOR comprobación de movimiento bancario, recargando tras `expire_all` y comprobando retiro NIO 5 intacto.
- Contratos/assertions: un tipo no soportado no genera solicitud; un movimiento ya persistido no cambia; la aprobación directa de solicitud heredada falla y conserva `Pending Approval` sin crear acción.
- Mutación: agregar temporalmente `bank_transaction` a los tipos habilitados para envío hizo fallar la prueba de rechazo antes de persistir (el dispatcher no dispone de modelo de documento para ese tipo). Código productivo restaurado, diff vacío.
- Checks: archivo y flujo relacionado, 3 passed con xdist; Black, Ruff, Flake8, pydocstyle y `git diff --check` pasaron.
- Hallazgos/producto: ninguno; sin cambios productivos o de workflow.
- Commit: `6a9b967b` (`test: simplify unsupported approval type checks`; Refs: 1022).

| `tests/test_approval_invalid_action_review.py` | 1 | audited | 2→1; remove helper-level invalid-action test and turn endpoint case into an authorized config-change review with real login; assert no status, action or audit mutation. Baseline 2 passed; final + related 10 passed; invalid-action mutation detected; checks OK; commit `7aca64e7`; #2063/#1017.

### Revisión individual: `tests/test_approval_invalid_action_review.py`

- Módulo: cuatro-ojos/revisión independiente y validación de acción en bandeja Cloud.
- Dependencias: fixture SQLite Cloud con usuario admin real, proposal `config_change` persistida y policy snapshot válida para revisión independiente; login HTTP.
- Resultado previo: 2 passed. Final: 1 passed; con alcance de aprobaciones, 10 passed bajo xdist.
- Clasificación: REMOVE la llamada unitaria al helper privado que simulaba `bank_reconciliation` sin documento/policy válido y duplicaba el rechazo. REFACTOR el endpoint test para usar una propuesta revisable `config_change`, un usuario autenticado por `/login`, y comprobar estado `Pending Approval`, cero `ApprovalAction` y cero `AuditTrail`.
- Contrato: un payload de acción desconocida sobre propuesta revisable no debe caer en la rama default de rechazo ni generar evidencia de revisión.
- Mutación: permitir que una acción desconocida llegara a `reject_review` cambió el estado a `Rejected`; la nueva prueba falló en el estado persistido. Restauré `admin/services.py`; diff productivo vacío.
- Checks: archivo y `test_approval_count_scope.py`, 10 passed con xdist; Black, Ruff, Flake8, pydocstyle y `git diff --check` pasaron.
- Hallazgos/producto: ningún defecto; sin cambios productivos o workflows.
- Commit: `7aca64e7` (`test: verify invalid review action stays pending`; Refs: 2063, 1017).

| `tests/test_approval_matrix_any_rule_1701.py` | 2 | audited | 2→2; replace private rule-list assertions with public `can_approve` behavior, modeled ordinary user permissions, and required-level precedence scenario. Baseline/final 2 passed; ANY fallback mutation detected; checks OK; commit `e7034c37`; #1701.

### Revisión individual: `tests/test_approval_matrix_any_rule_1701.py`

- Módulo: RBAC de aprobaciones y precedencia entre regla global «Cualquiera» y regla de rol.
- Dependencias: SQLite aislada; usuario ordinary con rol sales `approve`, nivel explícito 1 y acceso a cacao; factura, matriz y, para precedencia, solicitud pendiente reales.
- Resultado previo: 2 passed. Final: 2 passed con xdist.
- Clasificación: REFACTOR ambas pruebas que inspeccionaban `_get_user_rules`/`_find_applicable_rule` directamente hacia `ApprovalEngine.can_approve`. La prueba ANY confirma aprobación posible sin regla de usuario/rol. La prueba de precedencia usa regla de rol nivel 1, ANY nivel 3 y solicitud nivel requerido 2; debe rechazar al usuario porque la regla global no puede suplir la regla de rol elegida.
- Contratos: una regla global habilitada permite a un aprobador ordinario autorizado aprobar; una regla de rol específica tiene precedencia y no se mezcla con «Cualquiera» para satisfacer el nivel requerido.
- Mutación: quitar temporalmente el fallback a reglas ANY hizo fallar el caso de elegibilidad pública. Código de `approval_engine.py` restaurado, diff productivo vacío.
- Checks: 2 passed en validación previa y posterior con xdist; Black, Ruff, Flake8, pydocstyle y `git diff --check` pasaron.
- Hallazgos/producto: ninguno; sin cambios productivos o workflows.
- Commit: `e7034c37` (`test: verify approval matrix rule outcomes`; Refs: 1701).

| `tests/test_approval_matrix_reference_validation.py` | 9 | audited | 9→9; remove unused fixture user; parse rendered option values semantically instead of looping over internal doctype constant; strengthen persisted valid-rule fields. Baseline 9 passed; final + ANY matrix tests 11 passed; unsupported-type mutation detected; checks OK; commit `b93ba47a`; #1995.

### Revisión individual: `tests/test_approval_matrix_reference_validation.py`

- Módulo: configuración de matriz de aprobación; referencias de compañía/receptor/tipo, persistencia y opciones de formulario.
- Dependencias: app SQLite; rol único por prueba y módulo admin habilitado temporalmente con restauración al teardown; POST por cliente autenticado.
- Resultado previo: 9 passed. Final: 9 passed; junto con pruebas de regla ANY/rol, 11 passed bajo xdist.
- Clasificación: KEEP las cinco entradas inválidas parametrizadas, creación válida, rechazo de tipo registrado sin dispatcher, selección de tipos y tratamiento de regla histórica. REFACTOR fixture para quitar usuario sin uso; UI test parsea valores de opciones como HTML y protege opciones conocidas soportadas más exclusión de tipo futuro no enviable, sin afirmar que el catálogo privado es contrato completo. ADD assertions al persistir la regla válida (receptor, nivel, límites y estado exactos).
- Contratos: referencias inválidas no crean filas y devuelven error controlado; regla válida persiste configuración exacta; tipo registrado pero no enviable no se guarda ni ofrece como opción; una regla histórica deshabilitada no puede reactivarse, pero sí permanecer deshabilitada.
- Mutación: quitar temporalmente la validación de tipo enviable permitió insertar `bank_transaction`; el caso falló en el número de reglas persistidas. `admin/services.py` restaurado, diff productivo vacío.
- Checks: archivo y ANY/precedencia, 11 passed con xdist; Black, Ruff, Flake8, pydocstyle y `git diff --check` pasaron.
- Hallazgos/producto: ninguno; sin cambios productivos o workflows.
- Commit: `b93ba47a` (`test: audit approval matrix reference forms`; Refs: 1995).

| `tests/test_approval_matrix_render_state.py` | 1 | audited | 1→1; select fixed supported doctype; parse rendered table rows and verify each active/inactive state maps to its accessible inverse action. Baseline 1 passed; final + reference validation 10 passed; swapped-label mutation detected; checks OK; commit `86c89b36`; #2002/#2004.

### Revisión individual: `tests/test_approval_matrix_render_state.py`

- Módulo: UI Cloud de reglas de aprobación, estado visible y accesibilidad de la acción inversa.
- Dependencias: fixture SQLite, matriz activa/inactiva persistida y cliente admin autenticado; prueba observa formulario renderizado.
- Resultado previo: 1 passed. Final: 1 passed; con validación de referencias de matriz, 10 passed bajo xdist.
- Clasificación: KEEP caso. REFACTOR tipo de documento de `next(iter(DOCUMENT_TYPES))` a `purchase_order` conocido y análisis de HTML por fila para no acoplarse a strings/espacios de markup. Ahora vincula cada fila: Activa→Deshabilitar, Inactiva→Habilitar, tanto en `aria-label` como en `title`.
- Contrato: etiquetas accesibles nombran la acción posible de cada regla, alineadas con su estado persistido/visible.
- Mutación: invertí temporalmente la expresión Jinja de la acción y el test falló al asociar Activa con Habilitar. Template restaurado; diff de producto vacío.
- Checks: test + validación de referencias, 10 passed con xdist; Black, Ruff, Flake8, pydocstyle y `git diff --check` pasaron.
- Hallazgos/producto: ninguno; sin cambios productivos o workflows.
- Commit: `86c89b36` (`test: verify approval matrix action labels`; Refs: 2002, 2004).

| `tests/test_approval_notes_prerequisites_1375.py` | 4 | audited | 4→4; replace direct private validator calls with final public approval for four note doctypes; assert rollback leaves request pending, document draft, no actions and no GL. Baseline 4 passed; final + purchase cancellation 6 passed; missing-lines mutation detected; checks OK; commit `82684bdd`; #1375.

### Revisión individual: `tests/test_approval_notes_prerequisites_1375.py`

- Módulo: S2P/O2C; validación final de notas de crédito y débito ante aprobación.
- Dependencias: fixture de compañía y parties, notas de venta/compra sin líneas, solicitud pendiente y usuario admin; ejecución por `ApprovalEngine.approve` en Cloud.
- Resultado previo: 4 passed. Final: 4 passed; junto con cancelación de notas de compra, 6 passed bajo xdist.
- Clasificación: KEEP los cuatro escenarios distintos (nota crédito/débito por flujo ventas/compras). REFACTOR llamada al validador privado hacia el punto de entrada de aprobación. La expectativa del error se limita a ausencia de líneas de detalle. Se verifica rollback de forma observable: solicitud sigue pendiente, documento `docstatus=0`, sin acciones y sin GLEntry.
- Contrato: ninguna nota sin detalle puede aprobarse/postearse aunque llegue al paso de aprobación; el rechazo no deja efectos contables parciales.
- Mutación: retirar temporalmente el guard de líneas hizo fallar los cuatro casos por no producir el error de requisito esperado (la publicación posterior llegó a otra validación). Restauré `document_flow/validation.py`; diff productivo vacío.
- Checks: archivo y cancelación de notas de compra, 6 passed con xdist; Black, Ruff, Flake8, pydocstyle y `git diff --check` pasaron.
- Cálculos: no se evaluaron importes; todos los escenarios son entradas sin líneas y no generan GL.
- Hallazgos/producto: ninguno; sin cambios productivos o workflows.
- Commit: `82684bdd` (`test: audit note approval prerequisites`; Refs: 1375).

| `tests/test_approval_reject_disabled.py` | 1 | audited | 1→1; retain HTTP rejection of an existing request while engine disabled; remove explicit deletion/restoration of evidence rows and rely on worker DB snapshot isolation. Baseline 1 passed; final + invalid-action test 2 passed; disabled-reject mutation detected; checks OK; commit `187ccb69`; #2008.

### Revisión individual: `tests/test_approval_reject_disabled.py`

- Módulo: aprobación Cloud; rechazo de solicitud pendiente después de deshabilitar el motor.
- Dependencias: app de prueba compartida del worker, base restaurada por fixture autouse; factura borrador, solicitud pendiente, config off y cliente admin autenticado.
- Resultado previo: 1 passed. Final: 1 passed; junto con acción inválida, 2 passed bajo xdist.
- Clasificación: KEEP el flujo HTTP y sus assertions. REFACTOR el helper a deshabilitar configuración sin capturar valor de retorno y quité teardown que borraba ApprovalAction/ApprovalRequest/factura; la fixture restaura la base SQLite del worker a su snapshot inicial.
- Contrato: una solicitud pendiente puede rechazarse aun con motor apagado; estado Rejected y acción/comment permanecen; factura de origen queda en borrador con NIO 10 y sin GL.
- Mutación: hacer `ApprovalEngine.reject` no-op cuando el motor está apagado dejó la solicitud Pending Approval y fue detectado. Backend restaurado, diff productivo vacío.
- Checks: test + acción inválida, 2 passed con xdist; Black, Ruff, Flake8, pydocstyle y `git diff --check` pasaron.
- Hallazgos/producto: ninguno; sin cambios productivos o workflows.
- Commit: `187ccb69` (`test: preserve pending rejection with engine off`; Refs: 2008).

| `tests/test_approval_reject_lock.py` | 2 | audited | 2→2; replace SimpleNamespace/fake rules/finalizer mocks with persisted draft invoices, real admin/config and actual rejection/late-approval flows; assert no GL/publication. Baseline 2 passed; final + disabled rejection and empty-note approval 7 passed; terminal-state mutation detected; checks OK; commit `40f2a252`; #2076.

### Revisión individual: `tests/test_approval_reject_lock.py`

- Módulo: Approval Engine; terminalidad de rechazo, rechazo duplicado y prevención de aprobación tardía.
- Dependencias: app SQLite del worker, factura de venta borrador y solicitud persistidas, party/admin reales, motor Cloud habilitado.
- Resultado previo: 2 passed. Final: 2 passed; junto con rechazo con motor deshabilitado y prerrequisitos de nota, 7 passed bajo xdist.
- Clasificación: KEEP los dos estados distintos. REFACTOR para quitar `SimpleNamespace` y mocks de `is_enabled`, `can_approve`, reglas, locks y finalizador. Ahora se ejecuta rechazo real, un segundo rechazo no añade acción, y la aprobación posterior a rechazo eleva ValueError conservando una única solicitud Rejected, una acción reject, factura borrador y cero GLEntry.
- Contratos: rechazo no puede repetirse ni una decisión posterior puede reabrir/publicar la factura.
- Mutación: omitir temporalmente el control que identifica una solicitud previamente Rejected hizo que la aprobación tardía no lanzara ValueError; el test falló. Restauré `approval_engine.py`, diff productivo vacío.
- Alcance de concurrencia: este archivo prueba transiciones secuenciales SQLite, no dos workers bloqueándose a la vez. La concurrencia real PostgreSQL vive en `test_approval_approve_reject_concurrency.py`; su límite de ejecución local está registrado en esa revisión y el workflow CI la ejecuta en backend PostgreSQL.
- Checks: archivo + rechazo deshabilitado + requisitos de nota, 7 passed con xdist; Black, Ruff, Flake8, pydocstyle y `git diff --check` pasaron.
- Hallazgos/producto: ninguno; sin cambios productivos o workflows.
- Commit: `40f2a252` (`test: verify rejected approval stays terminal`; Refs: 2076).

| `tests/test_approval_request_identity.py` | 5 | audited | 5→5; HTTP cases authenticate by login; assertions distinguish action types; cross-document request test now attempts a real reject at sufficient approval level and verifies no state/action effects; name RBAC role accurately. Baseline/final 4 passed, 1 PostgreSQL case skipped locally; related terminal-state tests 6 passed, 1 skipped; identity mutation detected; checks OK; commit `e79509ca`; #2281.

### Revisión individual: `tests/test_approval_request_identity.py`

- Módulo: identidad de solicitud/doc y decisión en bandeja; rechazo de cruces entre documentos; carrera entre aprobación y rechazo.
- Dependencias: cuatro casos funcionales usan una app Cloud SQLite en memoria por fixture, dos solicitudes de documento compartido, login y persistencia reales. El quinto requiere PostgreSQL real, dos conexiones y sincronización por eventos; instrumenta el SELECT FOR UPDATE real y observa espera en `pg_stat_activity`.
- Resultado previo: 4 passed, 1 skipped (PostgreSQL/CHECK_DATABASE). Final: 4 passed, 1 skipped; con pruebas de terminalidad, 6 passed, 1 skipped. El workflow PostgreSQL habilita CHECK_DATABASE y ejecuta suite `-m database --full`.
- Clasificación: KEEP los cinco contratos. REFACTOR autenticación de sesión privada a `/login`, assertions de conteo de acciones a tipo exacto (`approve`), rol nombrado para compras, y cruce de documento: ahora intenta un rechazo válido por nivel suficiente sobre otra solicitud/doc, conserva ambas solicitudes y cero acciones.
- Contratos: post de una aprobación terminal no consume una nueva solicitud; una solicitud rechazada no hereda éxito histórico; la solicitud pendiente seleccionada sí aprueba/cancela el documento; request ID ajeno a documento no puede cambiar estado; bajo PostgreSQL, decisiones simultáneas se serializan y dejan una sola acción terminal.
- Mutación: quitar temporalmente la condición de identidad `ApprovalRequest.document_id == document.id` permitió el rechazo de la solicitud ajena y evitó el ValueError; la prueba falló. Código restaurado, diff productivo vacío.
- Alcance/límite: el caso de lock real se omite localmente por SQLite; no se sustituye por simulación y se ejecuta únicamente en job PostgreSQL con `CHECK_DATABASE=true`.
- Checks: archivo y terminalidad de rechazo, 6 passed/1 skipped con xdist; Black, Ruff, Flake8, pydocstyle y `git diff --check` pasaron.
- Hallazgos/producto: ninguno; sin cambios productivos o workflows.
- Commit: `e79509ca` (`test: verify approval request identity`; Refs: 2281).

| `tests/test_approval_rule_precedence_2399.py` | 7 | audited | 7→7; remove private rule-list/applicability assertions in favor of `can_approve`; create highest-level request via public request_approval; retain exact rejection evidence. Baseline/final 7 passed; precedence mutation detected; checks OK; commit `d0b0c521`; #2399.

### Revisión individual: `tests/test_approval_rule_precedence_2399.py`

- Módulo: RBAC de Approval Matrix; precedencia de usuario/rol/ANY, cobertura monetaria y nivel requerido.
- Dependencias: SQLite aislada, usuario ordinary con permiso de ventas y acceso a compañía; matrices y solicitudes persistidas. Una solicitud se crea mediante `ApprovalEngine.request_approval` para verificar nivel asignado.
- Resultado previo: 7 passed. Final: 7 passed; junto con matriz ANY, 9 passed bajo xdist.
- Clasificación: KEEP los siete escenarios. REFACTOR cinco casos que inspeccionaban `_get_user_rules` y `_find_applicable_rule` para comprobar `can_approve`; en el escenario de rangos superpuestos, la solicitud y su nivel se derivan por el camino público. El rechazo conserva aserciones específicas sobre acción, importe, nivel y límite aplicable.
- Verificación independiente: NIO 150 supera el límite específico 100 pero cabe en global 1000; una regla personal fuera de rango también prevalece sobre rol/global y debe denegar. Para importe 2000, regla personal nivel1 cubre hasta 5000 y global nivel3 hasta10000, por lo que el nivel requerido correcto es max(1,3)=3; el aprobador con solo regla personal nivel1 no puede completar la aprobación. Para el rechazo NIO 10, el rango personal con límite 99.99 es el seleccionado y persistido.
- Mutación: mezclar temporalmente reglas globales con una regla de rol específica permitió autorizar NIO 150 fuera del límite 100; `can_approve` devolvió True y el test falló. Restauré `approval_engine.py`, diff productivo vacío.
- Checks: archivo + ANY matrix, 9 passed con xdist; Black, Ruff, Flake8, pydocstyle y `git diff --check` pasaron.
- Hallazgos/producto: ninguno; sin cambios productivos o workflows.
- Commit: `d0b0c521` (`test: verify approval rule precedence outcomes`; Refs: 2399).

| `tests/test_approval_workflow_preflight.py` | 16 | audited | 16→16; sharpen fiscal-close and manual-journal GL assertions to exact account/debit/credit/company/book outcomes; all other scenarios retained. Baseline/final 13 passed, 3 skipped (backend-specific); mutation of close-side sign detected; checks OK; test commit `b2b2e757`.

### Revisión individual: `tests/test_approval_workflow_preflight.py`

- Módulo: R2R/GL, aprobación independiente, preflight de flujos no compatibles, reintentos y atomicidad del cierre fiscal; concurrencia entre solicitudes, reversión y cierre.
- Dependencias: app Cloud por test sobre SQLite temporal único local o backend externo dedicado; usuarios y accesos de compañía, libros, ejercicio/período, cuentas y GLEntry reales. Concurrencia usa dos conexiones, `ThreadPoolExecutor`, `Barrier`/`Event` y escucha SQL para observar bloqueos reales; no sustituye el comportamiento de la base con mocks.
- Resultado previo y posterior: 13 passed, 3 skipped, 16 recogidos. Las omisiones locales requieren PostgreSQL/MySQL para row locks, y MySQL `REPEATABLE READ` para carrera de snapshot; se conservan para la matriz de backend y no se reinterpretan como validación SQLite.
- Clasificación individual: KEEP `test_independent_approval_rejects_unsupported_postings_before_draft` (bloquea antes de crear asiento, gasto o GL); REFACTOR `test_fiscal_year_close_waits_for_independent_approval_and_posts_once` para validar cuenta y naturaleza de los dos movimientos; KEEP `test_pending_manual_journal_posts_only_after_independent_approval` con desglose contable exacto; KEEP `test_rejected_pending_manual_journal_returns_to_editable_draft`; KEEP `test_concurrent_fiscal_year_close_submissions_share_one_approval_request` (lock y una solicitud); KEEP `test_reversal_submission_waits_for_fiscal_year_close_lock` (espera de reversión al lock real del año); KEEP `test_mysql_repeatable_read_close_sees_reversal_committed_after_snapshot` (snapshot MySQL); KEEP `test_late_cross_year_reversal_rolls_back_fiscal_close_approval`; KEEP `test_rejected_fiscal_close_can_be_resubmitted_without_duplicate_draft`; KEEP `test_rejected_fiscal_close_with_edited_amount_is_not_resubmitted`; KEEP `test_rejected_fiscal_close_with_edited_bank_account_is_not_resubmitted`; KEEP `test_rejected_fiscal_close_with_edited_naming_series_is_not_resubmitted`; KEEP `test_fiscal_year_close_posts_directly_when_approval_engine_is_disabled`; KEEP `test_missing_independent_approval_rule_rolls_back_new_closing_draft`; KEEP `test_approval_request_failure_rolls_back_closing_draft`; KEEP `test_petty_cash_only_uses_preflight_when_independent_review_is_enabled` (ruta directa conserva validación funcional y no genera asiento).
- Cálculos: saldo origen de ingresos = débito 0 − crédito 100 = −100; el asiento de cierre correcto debita ingresos 100 y acredita utilidades retenidas 100. La prueba ahora comprueba ambas cuentas e importes exactos `Decimal` y el libro/compañía del GL. El asiento manual contrasta independientemente sus líneas: débito retenidas 100 y crédito ingresos 100, igualdad por libro. Sin tasa ni conversión cambiaria en estos escenarios.
- Mutación: invertí temporalmente el signo del lado debitado para saldos negativos en `_closing_entry_amounts`; el flujo público falló durante la creación del asiento al detectar que no balanceaba. Restauré inmediatamente el servicio y `git diff --exit-code` confirmó fuente productiva sin cambios.
- Atomicidad y determinismo: se comprueba ausencia de GL/documentos/solicitudes tras rechazo, regla ausente, fallo de escritura y reversa tardía; SQLite usa un archivo UUID temporal por test y xdist mantiene el aislamiento. Las carreras son intencionales, sincronizadas y exclusivas del backend compatible.
- Checks: archivo final 13 passed/3 skips bajo xdist; junto con `test_fiscal_year_closing_classification_case.py`, 14 passed/3 skips. Black, Ruff, Flake8, pydocstyle y diff-check pasan. Sin cambio productivo ni workflow. Sin eliminaciones, consolidaciones o cambio en cantidad de pruebas; el refuerzo reduce falsos positivos de “GL existe/balancea” sin probar la cuenta contable.
- Commit: `b2b2e757` (`test: verify fiscal close postings`; Refs: 1170).

| `tests/test_ar_ap_application_concurrency.py` | 13 | audited | 13→13; no tests removed or changed. Retained functional AR/AP allocation, reversal, append-only and deterministic concurrency contracts. Baseline/final 13 passed; reversal-sign mutation detected; checks OK; no test commit.

### Revisión individual: `tests/test_ar_ap_application_concurrency.py`

- Módulo: AR/AP por documento; reconciliación con GL, pagos/aplicaciones, créditos manuales, cancelación, reversiones de período posterior, caches derivados y carreras concurrentes.
- Dependencias: archivo SQLite único bajo `tmp_path` en ejecución local/xdist; escenario de empresa, tercero, moneda, libro, período y cuentas por test. Usa dos conexiones reales con `ThreadPoolExecutor` y eventos/barreras para forzar carreras. Los monkeypatch temporales rodean puntos de lock/writer reales para sincronizar, no reemplazan la operación de negocio. Incluye pruebas de ledger y API reales.
- Resultado previo y posterior: `.venv/bin/pytest -n auto tests/test_ar_ap_application_concurrency.py` — 13 passed (4 workers), en 17.39 s al inicio y 14.52 s después de la revisión; no hubo skips en SQLite.
- Clasificación individual: KEEP `test_posted_customer_balance_reconciles_and_appears_in_journal_selector` (API de reconciliación y selector); KEEP `test_payment_applications_cannot_consume_shared_balance_twice` (customer y supplier); KEEP `test_concurrent_manual_credits_never_overapply_one_receivable` (dos referencias en orden inverso y excedentes abiertos); KEEP `test_manual_reversal_restores_closed_or_partial_arap_reference` (customer/supplier × parcial/total); KEEP `test_cancellation_waits_for_manual_allocation_and_reverses_its_movement`; KEEP `test_cancel_manual_allocation_closes_its_own_open_item`; KEEP `test_payment_cancellation_waits_for_application_and_reverses_both_ledgers`; KEEP `test_cancelled_payment_without_open_item_cannot_be_applied` (instancia ORM obsoleta); KEEP `test_cancel_partially_paid_invoice_closes_its_open_item_cache`.
- Cálculos independientes: apertura AP/AR 100; pago compartido 100 ante dos facturas de 60: una aplicación de 60 deja saldo de pago −40 y facturas 0/60; balance neto receivable resultante 20. Créditos manuales de 70 × 2 por cada una de dos facturas de 100 aplican máximo 100 por factura y mantienen 40 sin asignar por cada journal (exceso total 80; neto AR −80). Reversión parcial/total restaura saldo objetivo 100; al cancelar aplicación el original permanece inalterado, se agrega contrapartida exacta en ambos libros y el saldo derivado se reabre. Igualdad entre moneda documento/libro y tasa 1 en estos casos; la prueba no pretende validar conversión multimoneda.
- Contratos y assertions: KEEP snapshots de movimiento/book para proteger append-only, relaciones `reversal_of`, inversión de débitos/créditos y de signo; sus claves vinculan la fila original al reversal en lugar de comparar datos consigo mismos. Los conteos de movimientos se usan junto con relaciones, importes y saldos observables para detectar evidencia parcial/duplicada. El selector y API verifican significado, party, saldo y reconciliación, no solo status HTTP.
- Mutation check: cambié temporalmente el signo de `document_amount` en `_reverse_arap_movement` de negativo a positivo. `test_cancel_manual_allocation_closes_its_own_open_item` falló: saldo de documento −40 en lugar del saldo restaurado esperado 100. Restauré el servicio; `git diff --exit-code -- cacao_accounting/contabilidad/arap_ledger_service.py` confirmó cero cambios productivos.
- Aislamiento/calidad: base temporal por test, identificadores UUID y waits finitos; eventos ordenan las carreras en lugar de sleeps. Sin dependencias de orden entre pruebas. Black, Ruff, Flake8, pydocstyle y `git diff --check` pasan. No hubo ajustes de lógica productiva, test, workflow o coverage.
- Issues vinculados a los contratos auditados: #1140 para no sobreaplicar pagos compartidos y #1657 para reversas/caches derivados. Sin commit de pruebas porque el archivo ya verificaba estos contratos después de la revisión; su registro queda en este commit de progreso.

| `tests/test_arap_aging_signed_credits_1585.py` | 18 | audited | 18→18; reemplazar dos escenarios que fabricaban relaciones llamando helpers privados por aprobación pública de notas de crédito AP/AR; endurecer la verificación de la fila HTML y simplificar opciones de datos. Final y base: 18 passed; pruebas relacionadas: 45 passed; mutaciones de signo y vínculo detectadas; checks OK; commit `0d782eff` (`test: strengthen signed aging contracts`; Refs: 1585).

### Revisión individual: `tests/test_arap_aging_signed_credits_1585.py`

- Módulo: R2R/AP-AR, antigüedad por documento y presentación HTTP de créditos con importes firmados, moneda transaccional y base, compañía y fecha de corte.
- Dependencias: base SQLite aislada, documentos AP/AR persistidos, relaciones `DocumentRelation`, `AgingQuery`, servicio de subledger y rutas HTTP autenticadas. La prueba de nota vinculada ejecuta el Approval Engine con factura, líneas de artículo, matriz y solicitud reales; no crea la relación mediante helper privado.
- Resultado previo y final: `.venv/bin/pytest -n auto tests/test_arap_aging_signed_credits_1585.py` — 18 passed al inicio y 18 passed tras el cambio (33.91 s final). Con aplicaciones concurrentes, balance/subledger, venta a crédito y capacidad de notas: 45 passed (34.05 s).
- Clasificación: KEEP los 16 escenarios de firma neta, bandas por fecha propia, saldo de crédito negativo, aplicación total/parcial, cortes históricos, moneda/base, separación entre compañías y ruta HTTP. REPLACE los dos casos AP/AR que invocaban `_persist_*_reversal_relation` directamente: ahora crean nota de crédito con artículo y la publican mediante el flujo real de aprobación, verificando solicitud aprobada, documento publicado, vínculo activo por 20 y factura neta 80. REFACTOR las opciones del helper a un dataclass y la aserción HTTP para exigir que el ID y `(20.00)` aparezcan en la misma fila de reporte. No se agregaron ni eliminaron pruebas; conteo 18→18.
- Cálculos independientes: factura 100 con términos 30 días, fecha 17-mar y corte 30-jun vence 16-abr y pertenece al bucket 61–90 (75 días vencida). Nota −20 del 20-jun pertenece a 0–30 (10 días) y el neto es 80. Crédito −150 contra factura 100 deja −50; no se trunca a cero. Aplicar −20 a 100 deja 80; aplicar −10 deja factura 90 y nota abierta −10, neto 80. Un crédito de 20 aprobado contra factura 100 deja 80 una sola vez. La aplicación posterior a un corte no reescribe el saldo histórico: 100 antes, 80 después. Conversión independiente: nota USD −10 × 36 = −360 NIO base; contra factura NIO 100 el neto base es −260, mientras que el saldo documental conserva −10 USD. Documento de compañía `alpha` por 999 se excluye del filtro `cacao`.
- Mutaciones: eliminar las dos llamadas de persistencia de relación en `approval_engine.py` hizo fallar ambos parámetros: no existía el vínculo activo. Cambiar el signo de créditos en `_document_sign` hizo fallar ambos parámetros del saldo negativo (esperado −50, producido +250). Restauré el servicio en ambos experimentos y confirmé diff productivo vacío.
- Calidad/aislamiento: fechas del escenario fijas; el caso de aprobación usa corte 2099 para incluir la relación registrada con timestamp de base de datos. El reporte HTTP se inspecciona con `HTMLParser`, sin depender de espacios ni de estructura de celdas. Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 (Pylint instalado en venv temporal externo al repo) y `git diff --check` pasan. Sin cambios a producto, workflows, coverage o exclusiones.
- Issue #1585 actualizado con el alcance y resultados de la auditoría. Commit de prueba separado: `0d782eff` (`test: strengthen signed aging contracts`; Refs: 1585). El commit de progreso se registrará después.

| `tests/test_arap_allocation_idempotency.py` | 5 | audited | 5→5; conservar los cinco contratos; reforzar la salida `replayed_lines` usada por el consumidor de pagos y la no mutación del open item al rechazar duplicado; lint OK; commit `fffb2410` (`test: verify allocation idempotency results`; Refs: 1144, 1836).

### Revisión individual: `tests/test_arap_allocation_idempotency.py`

- Módulo: asignaciones AR/AP; rechazo de claves duplicadas dentro de un plan, asignaciones con claves distintas y replay idempotente cuya huella debe coincidir con el contenido.
- Dependencias: `AllocationPlanner`/`OpenItemResolver` en un open item de NIO 100 y contexto Flask para errores traducidos. Sin DB poblada ni mocks; el archivo complementario `test_arap_allocation_persisted_fingerprint.py` cubre por separado la lectura desde `PaymentReference`, sesión nueva, Desktop/Cloud y aislamiento por pago.
- Resultado previo/final: `.venv/bin/pytest -n auto tests/test_arap_allocation_idempotency.py` — 5 passed al inicio y 5 passed tras cambios (9.19 s). En conjunto con persistencia de huella: 15 passed (13.34 s).
- Clasificación individual: KEEP `test_duplicate_idempotency_keys_are_rejected` (misma clave en dos líneas rechazada); KEEP `test_distinct_keys_plan_the_full_amount` (50+50 con claves diferentes consume 100 y deja cero); REFACTOR `test_repeated_key_already_applied_is_an_idempotent_replay` para confirmar además que el plan devuelve una línea en `replayed_lines` con clave e importe exactos, campo utilizado por el adaptador de pago; KEEP `test_existing_key_without_content_is_rejected` (fallo cerrado); KEEP `test_existing_key_with_different_amount_is_a_conflict` (conflicto controlado). La prueba de clave duplicada también confirma que el resolver conserva saldo 100 tras rechazo. Cantidad sin cambios, 5→5.
- Cálculo independiente: dos asignaciones válidas de 50 consumen 100 de efectivo y no superan open item 100; dos líneas de 50 con la misma clave deben rechazarse antes de declarar un consumo que el ejecutor no podría persistir. Un replay confirmado no añade líneas nuevas ni consume efectivo de nuevo; una clave con contenido ausente o importe previo 80 frente a solicitud 100 no puede considerarse replay.
- Mutaciones: eliminar el guard de clave repetida hizo fallar su prueba (no se lanzó el error de dominio). Omitir validación de contenido hizo fallar las pruebas de huella faltante e importe distinto; el replay idéntico siguió siendo un replay. Omitir `replayed_lines.append` hizo fallar el test de replay (el adaptador ya no recibiría la línea necesaria para devolver el resultado idempotente). Código productivo restaurado tras cada experimento y diff productivo vacío.
- Aislamiento/calidad: fixture por prueba, una app/contexto aislados y sin datos compartidos; la planificación solo lee el resolver y el rechazo conserva su saldo. Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. Sin producto, workflow, coverage o exclusiones modificadas.
- Referencias históricas: #1144 documenta rechazo de claves repetidas en lote; #1836 documenta comparación de contenido persistido. Commit de prueba separado: `fffb2410` (`test: verify allocation idempotency results`; Refs: 1144, 1836). El commit de progreso se registrará después.

| `tests/test_arap_allocation_persisted_fingerprint.py` | 10 | audited | 10→10; comparar carga de nueva sesión con la huella realmente persistida, renombrar aislamiento de compañía a pago y eliminar assertion redundante; lint OK; commit `bcfa8fc6` (`test: verify persisted allocation fingerprints`; Refs: 1836).

### Revisión individual: `tests/test_arap_allocation_persisted_fingerprint.py`

- Módulo: persistencia y relectura de idempotencia de asignaciones AR/AP; la misma suite se ejecuta en configuración de modo desktop y cloud, usando SQLite en ambos casos.
- Dependencias: app aislada por caso, `create_all`, empresa/moneda/proveedor/pago y `PaymentReference` reales, commit y consulta de huella tras la persistencia. Luego se retira la sesión scoped antes de recargar y planear. No valida PostgreSQL ni asume cobertura del backend Cloud real.
- Resultado previo/final: `.venv/bin/pytest -n auto tests/test_arap_allocation_persisted_fingerprint.py` — 10 passed al inicio y 10 passed final (22.82 s). En conjunto con planificador/idempotencia en memoria: 15 passed (24.34 s).
- Clasificación individual: KEEP `test_la_huella_se_carga_en_otra_sesion` y REFACTOR su expectativa para comparar el loader con la huella leída del registro persistido, sin recalcular lo esperado llamando al mismo helper; KEEP replay idéntico sin nueva línea; KEEP conflicto por reutilizar importe diferente; KEEP fila sin huella falla cerrado (renombrada para no insinuar compatibilidad con un esquema histórico); KEEP aislamiento por identificador de pago (renombrada porque no configuraba ni probaba otra compañía). Quité una segunda assertion que se deducía de comprobar el mapping vacío. Los cinco escenarios permanecen en dos configuraciones, 10→10.
- Cálculos/contratos: referencia persistida y reintento idéntico conservan documento `INV`, divisa NIO, importe documental/fuente 80 y tasa 1; efectivo fuente 100 deja 20 disponible y no crea un segundo movimiento de planificación. Con la misma clave y monto solicitado 100 frente al monto persistido 80 se requiere conflicto, no replay vacío ni aceptación del contenido distinto. Una clave sin huella no demuestra identidad y se rechaza. Otro `payment_id` no debe leer la referencia de este pago.
- Mutaciones: quitar el filtro `PaymentReference.payment_id == payment_id` hizo fallar los dos parámetros del test de aislamiento. Forzar temporalmente la huella a una constante hizo fallar ambos parámetros del conflicto por importe (80 persistido frente a 100 solicitado). Producto restaurado después de cada experimento y diff productivo vacío.
- Aislamiento/calidad: bases in-memory y app por fixture parametrizado; UUID por datos, sin recursos compartidos ni orden requerido. Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. Sin cambio en producto, workflow, coverage o exclusiones.
- Issue histórico #1836 actualizado con los resultados de esta ruta persistida. Commit de prueba: `bcfa8fc6` (`test: verify persisted allocation fingerprints`; Refs: 1836). El commit de progreso se registrará después.

| `tests/test_arap_credit_balance_and_subledger.py` | 9 | audited | 9→6; mover aserciones de helpers privados a resultados de balance confirmation/subledger; eliminar 3 duplicados ya protegidos con escenarios más informativos en `test_balance_confirmation_applied_notes_1547.py`; 6 final pasan; checks OK; commit `ad8fc1eb` (`test: audit ARAP credit report contracts`; Refs: 1113, 1116).

### Revisión individual: `tests/test_arap_credit_balance_and_subledger.py`

- Módulos: confirmación de saldos AR por nota de crédito y subledger AR/AP de devoluciones. Los contratos quedan verificados en `get_open_documents_at_cutoff` y `get_ar_ap_subledger`, ambos con documentos y filas del ledger persistidos.
- Dependencias: fixture de compañía/tercero SQLite, nota o devolución publicada, movimientos AR/AP de apertura y aplicación, corte fijo 1-jun-2026. No hay mocks ni consultas al backend remoto.
- Resultado previo/final: baseline `.venv/bin/pytest -n auto tests/test_arap_credit_balance_and_subledger.py` — 9 passed (12.38 s); final — 6 passed (10.80 s). El archivo relacionado `test_balance_confirmation_applied_notes_1547.py` también se ejecutó tras los cambios: conjunto 13 passed (18.24 s).
- Clasificación: REFACTOR seis escenarios conservados para usar resultados de servicios públicos en vez de `_invoice_open_items` y `_subledger_document_amounts`; la salida del subledger ahora se comprueba con signos de presentación. KEEP la nota no canónica ni aplicada (saldo abierto −500), KEEP la nota canónica totalmente aplicada (−500+500=0, no abierta), KEEP devolución AR sin aplicación, KEEP devolución AR aplicada parcialmente, KEEP espejo AP sin aplicación y KEEP espejo AP parcialmente aplicado. REMOVE tres duplicados: parcial canónico −500+200=−300, parcial legacy 500−200=−300 y cierre legacy 500−500=0 ya quedan cubiertos por escenarios más informativos de `test_balance_confirmation_applied_notes_1547.py`; ese archivo conserva sus verificaciones de factura neta además de nota y vínculo. Archivo reducido 9→6, sin eliminar los únicos protectores de un contrato.
- Cálculos independientes: NIO, tasa/base 1. Una nota sin ledger ni aplicación mantiene −500; nota canónica totalmente aplicada combina apertura −500 y aplicación +500 para saldo 0. Una devolución original 20 sin consumo conserva saldo firmado −20 y paid 0; al aplicar 5, resta 15 y la presentación contable es paid −5 y outstanding −15. Las mismas magnitudes se verifican por separado en AR y AP.
- Mutación: retirar la orientación `document_sign` del cálculo canónico de pago hizo fallar los escenarios parciales de AR y AP: reportaron paid −35 en vez de −5 para saldo restante −15. El servicio fue restaurado; diff productivo vacío. No se repitió mutación de doble descuento porque el escenario canónico parcial equivalente continúa en el archivo relacionado ejecutado.
- Aislamiento/calidad: datos por fixture, corte fijo, sin dependencia de orden; Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. Sin cambios en producto, workflow, coverage, ni exclusiones.
- Issues relacionados: #1113 (doble descuento) y #1116 (signo del pago en devoluciones); #1547 conserva el caso más completo que reemplaza las tres redundancias. Entrega registrada en los issues #1113 y #1116 tras el commit `ad8fc1eb` (`test: audit ARAP credit report contracts`).

| `tests/test_arap_exchange_rate_guard.py` | 2 | audited | 2→2; conservar conversiones directa/inversa/fallback/identidad y rechazo cuando falta una tasa usable; agregar cotizaciones anterior/futura al mismo escenario para proteger corte histórico; checks OK; commit `7fad8eac` (`test: guard historical ARAP exchange rates`; Refs: 961).

### Revisión individual: `tests/test_arap_exchange_rate_guard.py`

- Módulo: multimoneda del ledger AR/AP, resolución de tasa por fecha y bloqueo de conversiones entre divisas sin tasa válida.
- Dependencias: app Flask, SQLite temporal y catálogo `Currency`, moneda funcional de compañía NIO y `ExchangeRate` persistidas. El helper de resolución devuelve valores financieros o error de posting; no se sustituye con mocks.
- Resultado previo/final: baseline `.venv/bin/pytest -n auto tests/test_arap_exchange_rate_guard.py` — 2 passed (8.92 s); final — 2 passed (8.35 s). Relacionado con aperturas sintéticas por libro: 16 passed en conjunto (15.26 s).
- Clasificación: KEEP el caso de tasa directa, inversa, fallback funcional y moneda idéntica; sus expectativas representan conversión económica. KEEP el rechazo de conversión sin tasa disponible. REFACTOR fixture con alias para evitar falso positivo de pylint por nombre de fixture. ADD evidencia temporal dentro del escenario existente, sin aumentar tests: tasa USD/NIO anterior 35, vigente 36 y futura 99; GBP/EUR solo tiene una cotización futura y debe bloquearse al corte.
- Cálculo independiente al 2-ago-2026: 1 USD × 36 NIO/USD = 36 NIO; tasa EUR→NIO 40 implica NIO→EUR = 1/40 = 0.025 EUR por NIO; el fallback documentado de 5 se usa solo para convertir hacia la moneda funcional NIO; una misma moneda produce tasa 1 sin conversión. El valor 35 es anterior y 99 futuro, así que no pueden prevalecer sobre la tasa 36 vigente al corte. GBP→EUR no tiene tasa directa ni inversa utilizable y su fallback 0 no autoriza valoración 1:1.
- Mutación: quitar temporalmente el filtro `ExchangeRate.date <= posting_date` seleccionó USD/NIO 99 en vez de 36 y permitió GBP/EUR usando la cotización futura; fallaron ambas pruebas. Código productivo restaurado y diff vacío.
- Aislamiento/calidad: fecha fija; catálogo y motor SQLite por fixture, no hay orden ni estado compartido. Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. Sin cambio de producto, workflow, coverage o exclusiones.
- Issue histórico #961 (fallback unitario AR/AP) actualizado con la validación de corte temporal. Commit de prueba: `7fad8eac` (`test: guard historical ARAP exchange rates`; Refs: 961). El commit de progreso se registrará después.

| `tests/test_arap_gl_orphan_rows_1837.py` | 3 | audited | 3→3; verificar reconciliación por dimensiones exactas de una línea huérfana, filtro de tercero y moneda funcional sin libro; eliminar assertion estructural de existencia de libro; checks OK; commit `05ecee8a` (`test: assert orphan ARAP reconciliation rows`; Refs: 1837).

### Revisión individual: `tests/test_arap_gl_orphan_rows_1837.py`

- Módulo: R2R, conciliación AR/AP contra GL; evidencia de cuenta de control sin tercero y/o libro, filtros de tercero/divisa y diagnóstico de diferencias.
- Dependencias: fixtures aisladas de compañía, cuenta AP y tercero en SQLite; inserción GL real y `reconcile_arap_to_gl` público en modo log. No hay mocks. La fixture contable también provee la app y el catálogo; se quitó el parámetro redundante `app` y `del entorno_contable` para expresar esta relación explícitamente.
- Resultado previo/final: `.venv/bin/pytest -n auto tests/test_arap_gl_orphan_rows_1837.py` — 3 passed (8.85 s baseline), 3 passed (10.34 s final).
- Clasificación individual: KEEP `test_la_conciliacion_expone_gl_sin_tercero_ni_libro`; REFACTOR exige una sola dimensión AP sin tercero/libro y comprueba en la misma línea subledger 0, GL 50 y diferencia −50. KEEP el filtro por tercero y comprueba que la conciliación filtrada permanece balanceada y solo contiene el proveedor solicitado; elimina `assert libro.id`, que no verificaba el contrato y consultaba un libro irrelevante. KEEP el filtro NIO para GL sin libro y verifica toda la línea AP con moneda NIO, saldo/diferencia exactos. Cantidad 3→3.
- Cálculo independiente: cuenta de control AP se presenta con signo crédito positivo; crédito GL 50 y subledger 0 dan diferencia 0−50=−50, fuera de tolerancia 0.01. Sin libro, `company_currency=NIO` debe conservar la fila en filtro NIO. La fila sin tercero no debe entrar a la conciliación filtrada por el ID de un proveedor.
- Mutaciones: eliminar el filtro GL por `party_id` hizo fallar el escenario filtrado; sustituir `coalesce(Book.currency, GLEntry.company_currency)` por la moneda del libro hizo fallar el filtro NIO sin libro; cambiar `outerjoin(Book, ...)` a join interno hizo desaparecer la fila huérfana y falló el test principal. Producto restaurado tras cada mutación, sin diff productivo.
- Aislamiento/calidad: fixture contable restaurada por test y por worker, identificadores voucher exclusivos; no comparte efectos entre pruebas. Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. Sin cambios de producto, workflow, coverage o exclusiones.
- Issue histórico #1837 actualizado con los resultados y mutaciones. Commit de prueba: `05ecee8a` (`test: assert orphan ARAP reconciliation rows`; Refs: 1837). El commit de progreso se registrará después.

### Revisión individual: `tests/test_arap_historical_fx_1545.py`

- Módulo: valoración histórica y diferencia cambiaria realizada en AR/AP.
- Dependencias: fixture contable aislada, SQLite, GL/ARAP y conciliación reales; sin mocks del cálculo. Helpers exclusivos de tests agrupan dimensiones y valoración de apertura.
- Resultado previo: 7 passed en 12.08 s. Resultado posterior: 7 passed; junto con aperturas sintéticas por libro: 21 passed en 14.13 s, ambos con xdist.
- Clasificación: los siete contratos se conservan (KEEP); se refuerzan assertions exactas de débitos/créditos, ambos lados de la asignación idempotente y los efectos nulos de rechazos. El antiguo caso que prometía probar cancelación inspeccionaba un helper privado y no ejecutaba cancelación; REFACTOR a verificar la asociación observable del FX con el voucher de pago.
- Recálculo independiente: factura de 100 USD a 36 NIO/USD = 3,600 NIO; pago a 37 = 3,700 NIO; ganancia realizada AR = 100 NIO. Aplicación de 40 USD: 1,440 y 1,480 NIO, diferencia 40, remanentes 60 USD/2,160 y 2,220 NIO (diferencia pendiente 60). En espejo AP, liquidar pasivo de 3,600 con 3,700 produce pérdida 100. Signos GL: AR débito control/crédito ganancia; AP crédito control/débito pérdida. Todos balancean y reconcilian. Los casos de tasa/cuenta faltante deben conservar ítems y no crear asignaciones ni GL tras rollback.
- Mutation testing: anular solo la valoración cacheada no fue detectado porque existe fallback al snapshot de apertura; la observación confirma que ambas fuentes cumplen el mismo contrato. Al anular ambas fuentes, los casos total/parcial fallaron (3,800 en lugar de 3,600 en asignación de factura). Código productivo restaurado y diff vacío.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. Sin cambios de producto/workflows/cobertura. Commit de prueba `85367856` (`test: strengthen historical ARAP FX`; `Refs: 1545`).

### Revisión individual: `tests/test_arap_ledger_contract.py`

- Módulo: evidencia persistida del subledger AR/AP.
- Dependencias: fixture `entorno_contable` para compañía/tercero, SQLite y ORM real; no usa mocks.
- Resultado previo: 2 passed en 8.63 s. Resultado posterior: 1 passed en 7.92 s; junto con identidad de open items y aperturas sintéticas: 28 passed en 14.63 s bajo xdist.
- Clasificación: REMOVE `test_arap_ledger_no_expone_sinonimos`; solo inspeccionaba las propiedades del mapper para afirmar ausencia de aliases internos. El issue #1684 acredita que se retiraron aliases sin consumidores; su ausencia no es un contrato funcional que deba bloquear refactorizaciones. REFACTOR el caso restante para conservar únicamente el requisito de que `document_amount=125.5000` y `currency=NIO` sobrevivan a commit y recarga; se quitó `hasattr` de alias. Cantidad 2→1.
- Contrato/datos: la evidencia histórica AR/AP se expresa en importe firmado en moneda documental; el caso guarda 125.5000 NIO y vuelve a cargar exactamente ambos valores. Casos reales de posteo, asignación y conciliación también protegen el ledger en las suites vecinas; no hay cálculo fiscal ni conversión en este test.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. Sin cambios a código productivo/workflows/política de coverage. Commit `bbd3609b` (`test: remove structural ARAP alias check`; `Refs: 1684`).

### Revisión individual: `tests/test_arap_open_item_identity.py`

- Módulo: identidad de partidas abiertas AR/AP durante asignación, posteo de diario e importación.
- Dependencias: asignador público `plan_allocation/apply_allocation`, `create_journal_draft/submit_journal`, validación de referencia de importación, fixture SQLite aislada y ledger/open items persistidos. Los escenarios del posting de diario e importación mantienen evidencia por persistencia; no se usan mocks.
- Resultado previo: 13 passed en 10.71 s. Resultado posterior: 12 passed en 10.13 s; con dos suites de importación relacionadas: 19 passed en 11.58 s.
- Clasificación individual: KEEP `test_ejecutor_consume_la_linea_elegida_no_el_documento` protege el saldo de la línea elegida y de su hermana; KEEP `test_huella_de_idempotencia_distingue_lineas_del_mismo_documento` conserva identidad distinta para mismo documento/importe; KEEP `test_posting_de_diario_usa_el_open_item_elegido` verifica el posteo real y los saldos 50/20; KEEP `test_plan_de_open_a_no_consume_open_b_si_la_identidad_desaparecio` falla cerrado sin sustitución; KEEP las dos variantes de `test_resolver_rechaza_identidad_explicita_fuera_de_ambito` para compañía y cuenta; KEEP `test_procesar_referencia_explicita_inexistente_no_usa_el_hermano`; KEEP las tres variantes de rechazo de `test_procesar_referencia_explicita_ajena_no_muta_open_items` para compañía, cuenta y tipo documental; KEEP `test_validacion_de_importacion_usa_reference_line_sin_cache`; KEEP `test_validacion_de_importacion_reporta_ambiguedad_sin_linea`. REMOVE `test_fallback_del_ledger_respeta_la_linea_indicada`, que duplicaba conteo, selección y resolución mediante helpers privados frente a los dos resultados funcionales de validación sin caché. Se quitó también la assertion sobre ausencia de `reference_open_item_id`, que fijaba la representación interna de la fila validada.
- Contrato/cálculos: dos líneas de 50 NIO del mismo documento; aplicar 30 a la segunda deja 50 y 20. La línea explícita debe coincidir con identidad, compañía, cuenta y tipo; si falta o se altera, se rechaza y ninguna línea hermana cambia. Sin snapshot, `reference_line=line-1147-b` resuelve por economic line; sin línea, las dos partidas siguen ambiguas y la validación lo reporta. No hay cálculo fiscal ni conversión monetaria.
- Mutation testing: hice que `_ledger_item_matches_line` aceptara cualquier línea; el caso sin snapshot falló porque la validación reportó ambigüedad, lo que demuestra que el selector importa en el resultado. Restauré inmediatamente productivo y `git diff --exit-code -- cacao_accounting` confirmó diff vacío.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. Sin cambios productivos, workflow o exclusiones. Commit `d36283d4` (`test: simplify ARAP open item identity`; `Refs: 1147`).

### Revisión individual: `tests/test_arap_open_items_document_no.py`

- Módulo: reconstrucción AR/AP desde ledger y resolución de referencia en borrador de diario.
- Dependencias: fixture de SQLite aislada, ledger real, reconstrucción `list_open_items` y flujo público `create_journal_draft`; sin mocks.
- Resultado previo: 3 passed en 8.53 s. Resultado posterior: 5 passed en 11.79 s; con identidad de open item y contrato de ledger: 18 passed en 13.71 s, xdist.
- Clasificación: KEEP `test_list_open_items_conserva_el_numero_documental` verifica número visible y saldo; REPLACE la consulta privada `_find_ar_ap_reference_targets` por `test_borrador_de_diario_acepta_referencia_resuelta_desde_el_ledger`, que usa el flujo público y conserva los dos formatos de referencia (ID y número) como parámetros, confirma persistencia del borrador con estado draft; ADD `test_borrador_rechaza_referencia_ausente_sin_persistir`, que exige error de dominio y ausencia de borrador; KEEP `test_list_open_items_tolera_documento_sin_numero`, no se inventa un número documental. El conteo pasa de 3 a 5 por dos variantes positivas más la negativa, sin perder escenarios.
- Cálculo independiente: ledger de apertura en NIO por 100 conserva saldo 100 al reconstruirse; no hay conversión ni impuesto. El diario exitoso debita caja 100 NIO y acredita cuentas por cobrar 100 NIO: débitos=créditos; la referencia apunta al documento de apertura abierto. La referencia ausente no crea el comprobante.
- Mutation testing: sustituir en la reconstrucción `document_no=row.document_no` por `None` hizo fallar la expectativa del DTO y el borrador por número visible; el caso por ID continuó pasando. Restauré inmediatamente el código y confirmé diff productivo vacío.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. Sin cambios de producto/workflow/cobertura. Commit `64ed911f` (`test: verify ARAP document reference flow`; `Refs: 1146`).

### Revisión individual: `tests/test_arap_reconciliation_enabled_validation.py`

- Módulo: contrato API para configuración de política de conciliación AR/AP↔GL.
- Dependencias: endpoint Flask real, autenticación admin, SQLite y consulta de la política; ahora cada caso usa `entorno_contable_aislado`, sin contaminar el estado por worker.
- Resultado previo: 6 passed en 8.02 s. Resultado final: 6 passed en 11.15 s; archivo junto con conciliación de filas huérfanas: 9 passed en 11.14 s. La primera iteración con la nueva fixture falló por leer `admin_user.id` de un objeto detached; se corrigió consultando el ID dentro de app context. No fue fallo de producto.
- Clasificación: REFACTOR cinco valores inválidos (`"false"`, `"true"`, `1`, `0`, `None`) para comprobar 400, mensaje de dominio y ausencia de política desde sesión nueva; el valor JSON `false` se conserva y se comprueba tanto en respuesta como persistido en la fila. Los seis escenarios funcionales permanecen.
- Validación de efectos: la política inválida aparece temporalmente en la sesión de test antes de cerrar la unidad de trabajo, pero desaparece al eliminar la sesión y consultar de nuevo; no hay evidencia de escritura comprometida, por lo que no se modificó el producto. Cada caso corre en app propia y evita persistencia compartida.
- Mutation testing: sustituir `isinstance(enabled, bool)` por igualdad con `(True, False)` permitió que JSON `1` pasara con HTTP 200; el caso parametrizado lo detectó (esperaba 400). Código productivo restaurado; diff productivo vacío.
- Sin cálculos monetarios. Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. Sin cambios de producto, workflow o coverage. Commit `481edbdf` (`test: isolate ARAP policy validation`; `Refs: 2070`).

### Revisión individual: `tests/test_arap_synthetic_opening_books.py`

- Módulo: aperturas sintéticas del subledger AR/AP y valuación en libros NIO/USD.
- Dependencias: aplicación SQLite creada y destruida por prueba, documentos AR/AP, GL, libros y tasas reales; no usa mocks. Los resolvers internos disparan escritura real de ledger/open-item books y las assertions inspeccionan esos resultados persistidos.
- Resultado previo: 14 passed en 11.96 s. Resultado final: 14 passed en 13.97 s; junto con FX histórico y guardas de tasa: 23 passed en 17.40 s. Ejecución aislada xdist por caso, sin contaminación de worker.
- Clasificación: KEEP los 14 escenarios: apertura AR invoice y pago con GL por libro; NIO sin GL y tasa vigente hacia USD; rechazo sin tasa; USD sin GL con tasa histórica del documento/pago; sus rechazos por falta de tasa; los mismos orígenes/rechazos para AP invoice y pago. REFACTOR tres rechazos para comprobar ausencia de filas de ledger y valuaciones después de rollback; no se cambió la cantidad de casos. La fixture genera 22 nombres locales por mantener un escenario aislado completo AR/AP y multilibro; se documentó el disable acotado de Pylint para esa sola función.
- Recálculo independiente: las líneas GL de apertura aportan 100 NIO y 28 USD para factura AR y AP; pagos con GL producen −80 NIO y −20 USD. Para 200 NIO con tasa NIO→USD 0.0357, USD book=200×0.0357=7.14. Para documentos/pagos USD por 200 a 35 NIO/USD, NIO book=200×35=7,000 y USD book=200; los pagos se firman negativos (−7,000/−200). En AP la factura conserva el signo positivo del saldo por pagar y el pago es negativo. Sin tasa válida hacia un libro se bloquea la apertura; tras rollback no debe quedar evidencia de AR/AP ni por libro. No hay redondeo ambiguo más allá de 4 decimales en la valoración persistida.
- Mutation testing: omití temporalmente la creación de valoraciones por libro en aperturas sintéticas; `test_la_apertura_sintetica_valora_todos_los_libros` falló porque faltó el libro esperado. Restauré el código inmediatamente y comprobé que el diff productivo está vacío.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. Sin cambios de producto/workflow/cobertura. Commit `054f655a` (`test: assert synthetic ARAP rollback state`; `Refs: 2118`).

### Revisión individual: `tests/test_article_account_company_filter.py` (eliminado)

- Módulo: selector UI de cuentas por compañía para filas de artículo.
- Dependencias: las dos pruebas solo leían el archivo Jinja como texto, extraían bloques con regex y contaban ocurrencias de una expresión JavaScript; no ejecutaban Flask, Alpine ni el widget.
- Resultado previo: 2 passed en 8.67 s. Tras eliminar el archivo, las protecciones relacionadas pasan: `tests/test_item_edit_company_scope.py` 17 passed en 16.47 s y suite JavaScript `npm test` 224 passing (Mocha instalado mediante `npm ci --ignore-scripts`, igual al workflow).
- Clasificación: REMOVE ambos casos estructurales. El comportamiento reusable del widget (filtro de compañía dinámico, invalidación y limpieza del valor anterior) ya se ejerce en `cacao_accounting/static/test/smart-select.test.js`; el servidor mantiene además las garantías de compañía de las cuentas de artículo comprobadas por `test_item_edit_company_scope.py`. La aserción sobre selector de centro de costo no protegía el contrato de cuentas y repetía la misma inspección textual.
- Contrato: cambios de compañía no deben conservar una cuenta de la compañía previa ni permitir asociar cuentas extranjeras. La prueba removida no verificaba un navegador, la petición efectiva ni persistencia. No hay cálculos financieros.
- Determinismo/calidad: el archivo no creaba fixtures ni estado. `npm test` pasó completo; `npm ci` usó lockfile y scripts deshabilitados. Se reportaron warnings de dependencias deprecated/vulnerabilities del lockfile, sin cambios a dependencias. No hubo cambios de producto/workflow ni exclusiones. Commit `2876eb86` (`test: remove structural article account checks`; `Refs: 1887`).

### Revisión individual: `tests/test_attachment_service.py`

- Módulo: carga y ciclo de vida de adjuntos (validación de formato/tamaño, SHA-256, descarga auditada, autorización, compatibilidad con archivos históricos, eliminación y limpieza transaccional).
- Dependencias: fixture de aplicación y SQLite aislados por prueba, carpeta temporal por app, filesystem real y sesión de usuario autenticada; los mocks puntuales solo simulan fallos de lectura/eliminación y no reemplazan la lógica de adjuntos.
- Resultado previo: 34 passed en 16.16 s con `pytest -n auto`. Resultado posterior: 33 en este archivo; junto con `tests/test_attachment_storage_cleanup.py`, 38 passed en 22.29 s con cuatro workers.
- Clasificación: REMOVE `test_flujo_de_carga_usa_validacion_y_persistencia_unicas`, que espiaba `validate_upload` y `store_attachment` para afirmar una cantidad de invocaciones internas, sin comprobar un resultado observable. Se conservan los contratos de aceptación/rechazo por contenido y tamaño, hash y descarga, rechazo por falta de permiso, trazabilidad de auditoría, compatibilidad histórica, reemplazo de imagen, borrado y ausencia de archivos/filas parciales ante errores.
- Capacidad de detección: mutación temporal que hacía `_verify_file_integrity` un no-op fue detectada por `test_descarga_detecta_alteracion_del_archivo` y `test_imagen_alterada_no_se_sirve` (la respuesta dejó de ser 409). Código productivo restaurado; no hay diff productivo. No hay cálculos monetarios en esta suite.
- Aislamiento: las pruebas usan app/SQLite y directorio temporal por caso; no comparten rutas ni dependen del orden. No se modificaron fixtures compartidas, configuración de pytest, cobertura ni workflows.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan. Pylint no está instalado/disponible en `.venv` ni en PATH en esta sesión; no se añadió una dependencia. Se incluyó supresión acotada para falsos positivos de `redefined-outer-name` (fixtures pytest) y `protected-access` (monkeypatch de límites privados al simular fallos); no se pudo validar Pylint localmente.
- Commit de prueba `fd18e354` (`test: simplify attachment service contracts`); no se modificó código productivo.

### Revisión individual: `tests/test_attachment_storage_cleanup.py`

- Módulo: compensación de fallos de escritura/commit y reconciliación de archivos huérfanos, asociado a #1967.
- Dependencias: app Flask, SQLite real en memoria y carpeta de uploads bajo `tmp_path` por prueba; filesystem real. `monkeypatch` fuerza de manera localizada errores de commit y unlink para reproducir fallos externos; no sustituye el flujo que se valida.
- Resultado previo: 5 passed en 9.75 s con xdist. Resultado posterior: 5 passed en 10.13 s; en conjunto con `tests/test_attachment_service.py`, 38 passed en 22.29 s.
- Clasificación individual: KEEP `test_fallo_de_confirmacion_elimina_el_archivo` (compensación física tras fallo al confirmar); KEEP `test_reconciliacion_avanza_mas_alla_de_eventos_resueltos` (eventos históricos ya resueltos no bloquean otro pendiente bajo límite); KEEP `test_unlink_fallido_reporta_pendiente_y_reconciliacion_resuelve` (borrado lógico y evidencia recuperable sin exponer rutas en salida); KEEP `test_upload_parcial_con_unlink_fallido_audita_y_reconcilia` (temporal parcial fallido queda recuperable); KEEP `test_compensacion_con_unlink_fallido_audita_y_reconcilia` (fallo simultáneo de commit y limpieza conserva evidencia para reintento). No se identificaron casos redundantes ni pruebas de estructura sin resultado observable; no hubo cambios al archivo.
- Capacidad de detección: mutación temporal para que `_cleanup_event_already_resolved` siempre devolviera falso. La prueba del lote con eventos históricos falló porque el límite procesó un identificador antiguo en vez del evento pendiente reciente. Mutación restaurada inmediatamente y `git diff --exit-code -- cacao_accounting` confirmó producto limpio.
- Determinismo: cada caso construye su propia aplicación, BD aislada y carpeta `tmp_path`; no comparte estado entre workers ni depende del orden. No hay cálculos monetarios.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, `git diff --check` y pruebas pasan. Pylint no está disponible en `.venv` ni en PATH; no se agregó dependencia. Sin cambios a producto, fixtures compartidas, workflows ni cobertura. Sin commit de prueba porque no hubo modificación.

### Revisión individual: `tests/test_audit_action_labels_contract.py` (eliminado)

- Módulo: presentación traducida de acciones de auditoría, relacionado con #1968.
- Dependencias/contrato: las dos pruebas originales invocaban `audit_action_label` para todas las acciones permitidas y comprobaban que no quedara el identificador crudo, y además buscaban cada etiqueta como texto literal en `messages.po`. No renderizaban el historial ni cargaban las traducciones compiladas.
- Resultado previo: 2 passed en 7.29 s. Resultado posterior del archivo relacionado `tests/test_audit_timeline_collapse.py`: 3 passed en 7.46 s; también pasó previo a la eliminación con 3 casos en 7.89 s.
- Clasificación: REMOVE ambos casos como redundantes y en parte estructurales. `test_timeline_traduce_todas_las_acciones_en_ambos_idiomas` prepara un evento para cada acción permitida, renderiza el macro de timeline con locales es/en y comprueba que la etiqueta de cada evento se traduce y aparece en el HTML, además de excluir el fallback para las acciones del servicio. Esto detecta fallos de traducción/render que la búsqueda literal en PO no detecta.
- Capacidad de detección: reemplacé temporalmente el mapa por el fallback «acción registrada»; la prueba de render falló para `cleanup_failed`. Código restaurado y diff productivo vacío. No hay cálculos financieros.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan para el archivo relacionado; Pylint no está disponible en el entorno. Sin cambios de producto, workflows ni política de coverage.
- Commit de prueba `ababb302` (`test: remove duplicate audit label checks`; `Refs: 1968`).

### Revisión individual: `tests/test_audit_chain_fail_closed.py`

- Módulo: integridad append-only de AuditTrail; las nuevas escrituras deben fallar cerradas ante ciclo de cadena, tanto por ORM como por inserción Core.
- Dependencias: cada parámetro construye una app con SQLite en memoria y genera IDs ULID únicos; los dos registros de evidencia se crean y sellan por ORM real, y solo después se corrompen `prev_hash` mediante SQL directo para simular daño histórico. No hay estado compartido entre workers.
- Resultado previo: 4 passed en 8.89 s con xdist. Resultado posterior: 4 passed; junto con `tests/test_audit_chain_hash_versions.py`, 8 passed en 11.12 s.
- Clasificación individual: KEEP los cuatro parámetros (ORM/Core × cabeza persistida/cabeza nula). Cada escenario crea un ciclo de dos filas, intenta un nuevo append, exige rechazo de cadena/cabeza, revierte la sesión y comprueba que sobreviven las dos filas originales, que no se insertó una tercera y que el puntero queda intacto. Cada combinación protege una ruta de escritura o recuperación de cabecera diferente.
- Capacidad de detección: muté temporalmente el control de raíz de `_legacy_chain_head` para no rechazar un conjunto sin raíz. En el escenario ORM con puntero ausente la mutación provocó `IndexError`, que no satisface la excepción de dominio `RuntimeError` esperada; el caso falló. Restauré el producto y `git diff --exit-code -- cacao_accounting` quedó limpio.
- Cálculos: no hay importes contables; el contrato es integridad de evidencia append-only. La corrupción se limita deliberadamente a enlaces y se hace luego de sellar filas válidas, por lo que no simula una cadena válida.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, ejecución relacionada y `git diff --check` pasan. Pylint no está disponible en el entorno; no se añadió dependencia. No se requirieron cambios al archivo y no hay commit de prueba.

### Revisión individual: `tests/test_audit_chain_hash_versions.py`

- Módulo: formato versionado del SHA-256 canónico de filas AuditTrail, con compatibilidad para registros heredados v1 y registros actuales v2.
- Dependencias: función `compute_payload_hash` aislada con objeto simple y mapeo; no usa BD ni mocks. La fixture contiene valores fijos para todos los campos del payload y fecha determinista.
- Resultado previo: 4 passed en 8.59 s. Resultado posterior: 4 passed en 8.98 s; junto con los rechazos de escritura ante cadena rota, 8 passed en 11.17 s.
- Clasificación: REFACTOR `test_hash_v1_ignora_identidad_y_v2_la_incluye` y mantener los cuatro casos como protección diferenciada: identidad excluida/incluida según versión, versión resuelta desde la fila o compatibilidad heredada sin columna, detección de cambio de contenido y equivalencia entre mapping/atributos. Agregué asserts con vectores dorados independientes porque las comparaciones originales usaban exclusivamente salidas del mismo algoritmo y no fijaban el hash contractual. Se corrigió la cabecera `#2079`, cuyo issue enlazado trata otro asunto.
- Cálculo independiente: para los campos fijos de `_fila(id="AUD-A")`, timestamp canónico `2026-05-12T15:30:00`, JSON ordenado por claves, UTF-8, `ensure_ascii=False` y SHA-256, v1=`0ddffa33fb55283579351833d62cb3485e541f122069494c705ccf41777bd9d5`; v2, al incluir `id`, =`5b48d7cface98784d4f088f4c9334fbf49e73e08e27e23f07ff5744179b6ed3f`. Las expectativas son literales, no se obtienen del código bajo prueba.
- Capacidad de detección: mutar `_hash_fields` para usar V1_FIELDS en ambas versiones hace fallar el vector v2; fuente productiva restaurada y diff productivo vacío.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, pruebas y `git diff --check` pasan. Pylint no está disponible en el entorno; no se añadió dependencia. Sin modificación productiva, workflow ni cobertura.
- Commit de prueba `abe514d7` (`test: pin audit chain hash vectors`); no hay issue aplicable (la referencia original apuntaba a un issue distinto).

### Revisión individual: `tests/test_audit_query_date_validation.py`

- Módulo: validación defensiva de filtros de fecha de los query tools de auditoría, analytics, bancos, pagos, AR/AP y tesorería.
- Dependencias: handlers registrados llamados directamente bajo app context; se reemplaza únicamente el gate de permisos para aislar la validación de entrada. El resto del handler corre de verdad. El caso de `compare_periods` espía la dependencia de cálculo (ajena al contrato de validación) para verificar parámetros parseados.
- Resultado previo: 13 passed en 9.12 s. Resultado posterior: 13 passed en 9.50 s; junto con `tests/test_analytics_reversed_range.py`, 17 passed en 9.28 s.
- Clasificación: KEEP fecha calendario imposible (`2026-02-31`) como `INVALID_PARAMETER` en el resumen de auditoría y en seis familias de handlers; KEEP rango invertido en resumen y cuatro herramientas analytics; KEEP compare-periods válido con intervalos parcialmente solapados y las cuatro fechas originales en `provenance.filters`. REFACTOR este último caso para capturar y comprobar que se entregan exactamente `2026-01-01`–`2026-03-31` y `2026-03-01`–`2026-04-30` como objetos `date`; la superposición de marzo se permite por el contrato aprobado. Se conserva respuesta completa del cálculo stub para aislar el wrapper.
- Capacidad de detección: la prueba del resumen rechaza un mutation que deja escapar `date.fromisoformat()` como `ValueError` en vez de `QueryToolError(INVALID_PARAMETER)`. Mutación restaurada inmediatamente y diff productivo limpio.
- Aritmética/fechas: los rangos pasan por validación individual; el primero abarca enero-marzo y el segundo marzo-abril, con solapamiento deliberado de todo marzo. No se verifica un importe calculado ni se presentan valores del mock como resultado de analytics real.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, suites relacionadas y `git diff --check` pasan. Pylint no está disponible en el entorno; no se añadió dependencia. Sin cambios al producto, workflows ni cobertura. Issue #1969 estaba `fixed`; no cambié su estado ni etiquetas.
- Commit de prueba `fdde037a` (`test: assert parsed query date ranges`; `Refs: 1969`).

### Revisión individual: `tests/test_audit_timeline_collapse.py`

- Módulo: control de «eventos anteriores» en la línea de tiempo de auditoría y etiquetas para las acciones auditables.
- Dependencias: render del macro Jinja con Flask request context y filas simples; no hay DB ni estado compartido. No se ejecuta navegador en el job de pytest.
- Resultado previo: 3 passed en 8.85 s. Resultado posterior: 2 passed en 8.26 s; el tercer caso continúa verificando todas las 39 acciones permitidas en ambos locales.
- Clasificación: MERGE `test_colapso_de_eventos_anteriores_actualiza_etiqueta_tras_el_toggle` (assertions solo de ausencia de `onclick` y presencia de listeners/atributos) con `test_la_etiqueta_resultante_sigue_el_estado_del_panel`, que ya valida etiquetas para ambos estados, `aria-expanded`, atributos y asociación de eventos con textos. Se agregó a este último la garantía de que el control no depende de `onclick` inline. KEEP la comprobación de render localizado para las 39 acciones, que ejecuta el template en español e inglés y exige etiquetas no fallback visibles en HTML.
- Capacidad de detección: al quitar temporalmente la asignación de texto tras `shown.bs.collapse`, el caso de estado falló porque ya no encontró el callback esperado. Restauré el template y `git diff --exit-code -- cacao_accounting` confirmó cero cambios productivos.
- Contrato y límite: issue #2154 define que el texto refleje el estado posterior a abrir/cerrar. El caso protege los textos y su asociación al evento en el JavaScript renderizado, pero no ejecuta realmente Bootstrap ni navegador; hoy es una verificación de salida de template, acoplada al script inline. El job Python no instala Node/DOM/navegador y el repo no ofrece un harness de browser para este template. Riesgo residual documentado; no se introdujo una dependencia cruzada del entorno para resolverlo.
- Cálculos: no aplica. Sin cambios a workflows, fixtures compartidas o cobertura.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, pytest y `git diff --check` pasan. Pylint no está instalado en el entorno; no se agregó dependencia.
- Commit de prueba `5680c433` (`test: merge audit timeline toggle checks`; `Refs: 2154`).

### Revisión individual: `tests/test_auth_email_validation_dependency.py`

- Módulo: validación de correo en formularios de perfil/creación/edición de usuario y recuperación de contraseña; relacionado con la dependencia email-validator en #1948.
- Dependencias: Flask-WTF/WTForms y `email-validator` declarados por el proyecto, usando forms reales bajo request context. La ruta pública de recuperación se llama por el cliente Flask; no se mockea el validador.
- Resultado previo: 12 passed en 9.41 s. Resultado posterior: 12 passed en 10.42 s; junto con la suite de fallo de entrega de recovery, 15 passed en 12.63 s.
- Clasificación: KEEP las tres variantes por formulario para correo sintácticamente inválido, válido y opcional vacío en ProfileForm/UserCreateForm/UserEditForm; KEEP correo vacío requerido y correo inválido en ForgotPasswordForm; REFACTOR `test_ruta_recuperacion_no_devuelve_500_con_correo_invalido`, reemplazando `status_code < 500` por `200`, permanencia del campo email y presencia del bloque visible de error. Así se diferencia rechazo de formato de redirección/aceptación técnica.
- Capacidad de detección: muté temporalmente ForgotPasswordForm para omitir `Email()`; el caso de correo inválido falló porque el formulario pasó validación. Restauré el código y `git diff --exit-code -- cacao_accounting` confirmó cero cambios productivos.
- Contabilidad: no hay cálculos monetarios. Los casos protegen política del formulario, no existencia ni entrega de correos reales; el test de endpoint evita tratar un 500 o redirección como validación correcta.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, pruebas relacionadas y `git diff --check` pasan. Pylint no está disponible; no se agregó dependencia. Sin cambios de producto, workflows o coverage.
- Commit de prueba `2546e6ce` (`test: assert recovery email validation`; `Refs: 1948`).

### Revisión individual: `tests/test_auth_secret_storage.py`

- Módulo: no persistir tokens de reset, OTP ni credenciales de dispositivo en claro; validación de un solo uso y fail-closed sin clave estable. Relacionado con #1695.
- Dependencias: fixture con app y SQLite en memoria por caso, usuario aislado mediante sufijo UUID; operaciones reales de emisión/validación y lectura de filas, sin mocks. Logs se capturan con caplog.
- Resultado previo: 5 passed en 10.84 s. Resultado posterior: 5 passed en 10.12 s; junto con suites de concurrencia, revocación de sesiones y entrega de reset: 10 passed, 1 skipped en 12.27 s; el skip documentado de `test_password_reset_token_concurrency.py:80` requiere PostgreSQL para reproducir competencia de emisión.
- Clasificación: KEEP emisión/validación one-use del reset con ausencia del valor raw en fila y logs; KEEP OTP correcto una sola vez y sin secretos en tabla/log; KEEP OTP incorrecto incrementa intentos y no bloquea el código correcto inmediatamente; KEEP cookie de dispositivo solo verifica con el token emitido y rechaza uno diferente; REFACTOR fallo sin `AUTH_TOKEN_KEY_STABLE` para comprobar también que no se insertó OTP. Eliminé assertions de prefijo `$` y longitudes exactas del digest (representación/almacenamiento privado, no contrato de seguridad).
- Capacidad de detección: reemplazar temporalmente el digest de token reset por el valor raw hizo fallar `registro.token != token`; restauré inmediatamente y `git diff --exit-code -- cacao_accounting` quedó limpio.
- Seguridad/contabilidad: no hay cálculo contable. La suite demuestra que los secretos raw no se almacenan/loguean y que validación/consumo funcionan; no demuestra resistencia criptográfica por análisis de entropía ni manejo de rotación en despliegue.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, pruebas relacionadas y `git diff --check` pasan. Pylint no está disponible; no se agregó dependencia. Sin cambio productivo, workflow ni cobertura.
- Commit de prueba `2d7ce817` (`test: assert auth secret behavior contracts`; `Refs: 1695`).

### Revisión individual: `tests/test_balance_confirmation_add_email_controls_1111.py`

- Módulo: nuevo destinatario de correo en una solicitud de confirmación de saldos; asociado a #1111.
- Dependencias: app Flask/SQLite aisladas, formulario autenticado con permisos reales y POST público al endpoint; no requiere JavaScript, correo saliente ni proveedor externo. La prueba envía `emails` como llega al POST y usa un spy delegante sobre `create_balance_confirmation` para observar el límite del handler sin sustituir la creación/persistencia real.
- Resultado previo: 1 passed en 8.26 s. Resultado posterior: 1 passed; junto con control de contacto/party scope, 13 passed en 12.00 s.
- Clasificación: REPLACE `test_formulario_usa_tolowercase_en_ambos_controles`, que hacía GET y buscaba literalmente `toLowerCase()`/ausencia de `.lower()` en el HTML, sin ejecutar el botón ni Enter. El nuevo caso publica `  NueVO@Example.Test  `, exige redirección de éxito, verifica que el handler entrega `nuevo@example.test` al servicio y recarga el snapshot persistido para confirmar empresa, tercero y destinatario. La expectativa del email es un literal de dominio, no una llamada a otro cálculo.
- Capacidad de detección: retirar temporalmente `.lower()` del handler dejó `NueVO@Example.Test` en la llamada al servicio y la regresión falló. Aunque el servicio downstream vuelve a normalizar el snapshot, el spy en el límite evita ese fallback de ocultar el defecto del handler. Código productivo restaurado y diff limpio.
- Contrato y límite residual: queda protegido el envío del email manual a través del POST y su persistencia normalizada. Este test Python no simula pulsar Enter o Agregar en el navegador; la vieja assertion de markup tampoco lo hacía. No se introduce dependencia browser/Node en la suite Python. No hay cálculo contable.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, suites relacionadas y `git diff --check` pasan. Pylint no disponible en el entorno; no se añadió dependencia. Sin cambio productivo/workflow/cobertura.
- Commit de prueba `751b069d` (`test: verify balance confirmation recipients`; `Refs: 1111`).

### Revisión individual: `tests/test_balance_confirmation_append_only.py`

- Módulo: evidencia append-only de confirmación de saldo: snapshot emitido, primera respuesta externa y transiciones terminales autorizadas. Refs: #759.
- Dependencias: SQLite in-memory por aplicación, filas de invitación/token con hash, snapshots fijos; cada fixture parametriza modo Desktop/Cloud. En Cloud se comprueba respuesta por rutas públicas; en Desktop el flujo usa el scope autorizado balance_confirmation_response_transition. Los ataques se prueban por ORM, SQLAlchemy Core y SQL textual para cubrir límites distintos.
- Resultado previo: 16 passed en 10.59 s. Resultado posterior: 16 en este archivo; junto con test_balance_confirmation_attempts.py y test_balance_confirmation_delivery_failures.py, 56 passed en 22.91 s (8 warnings ya presentes de claves JWT de test por debajo del tamaño recomendado).
- Clasificación: KEEP las seis combinaciones de edición/eliminación del snapshot y las seis de reescritura de respuesta (3 canales × 2 modos); KEEP los dos casos de estado terminal sin evidencia de respuesta completa y los dos updates Core sin scope autorizado. Las variantes mantienen diferencias de ruta de escritura y modo; no son duplicadas.
- Contratos y datos: después de una respuesta válida, snapshot y campos de respuesta conservan sus valores exactos; la fila continúa presente. Una actualización no puede fijar confirmed sin response_type/responded_at ni escribir la primera respuesta por Core fuera de scope. No hay importes de negocio que recalcular: el snapshot de fixture está vacío de movimientos y el total NIO es 0, usado solo para estado.
- Capacidad de detección: mutation temporal en el guard ORM que dejó reescribir snapshot_json hizo fallar el caso desktop/ORM con DID NOT RAISE. Producto restaurado y diff productivo vacío.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, suites relacionadas y git diff --check pasan. Pylint no está disponible; no se instaló dependencia. No se modificaron pruebas, producto, workflows ni cobertura; por ello no hay commit de prueba.

### Revisión individual: tests/test_balance_confirmation_applied_notes_1547.py

- Módulo: saldos abiertos de facturas y notas a una fecha de corte, reconciliables con AR/AP y relaciones documentales. Refs: #1547; el caso de aplicación ya registrada también protege #1113.
- Dependencias: fixture contable SQLite aislada, ventas/AP persistidas y salida observable de get_open_documents_at_cutoff; sin mocks. Reemplacé la llamada al helper privado _invoice_open_items por la operación pública de dominio.
- Resultado previo: 7 passed en 10.99 s. Resultado posterior: 7 passed en 12.62 s; junto con crédito AR/AP, número documental y snapshot vacío, 17 passed en 15.53 s.
- Clasificación individual: KEEP factura con nota total (invoice 100−30=70, nota cerrada); KEEP parcial (invoice 100−10=90, nota −(30−10)=−20); KEEP relación cancelada antes del corte (invoice 100, nota −30); KEEP relación revertida después del corte (aplicación histórica sigue efectiva al corte); KEEP aplicación ya reflejada en el ledger (nota −500+200=−300, no doble descuento); REFACTOR fallback sin filas canónicas para verificar invoice 800 y nota −300; KEEP espejo de compra (AP invoice 100−30=70, nota cerrada). Los escenarios conservan diferencias de saldo, estado y fuente de evidencia.
- Recálculo independiente, NIO a la fecha 2026-06-01, sin impuestos, pagos ni FX: venta 100−30=70; parcial 100−10=90 y saldo disponible de nota −(30−10)=−20; cancelación previa aplica 0; reversión 2026-07-01 es posterior al corte, así que los saldos siguen 70/0; nota ledger −500+allocation 200=−300; legacy factura 1000−relación 200=800 y nota −(500−200)=−300 (neto 800−300=500, igual a 1000−500); compra 100−30=70. Expectativas literales Decimal independientes del resultado del sistema.
- Capacidad de detección: muté temporalmente _compute_allocated_notes_amount para ignorar relaciones. El caso total falló porque la factura pasó de 70 a 100; fuente restaurada, diff productivo vacío. Quitar únicamente el helper de aplicación de la nota no altera este flujo porque el saldo documental ya refleja la relación y el fallback evita doble descuento; esa mutación aislada no revela defecto observable.
- Riesgo/ambigüedad: el cuerpo histórico de #1547 menciona cubrir notas de débito, pero la implementación y entrega/QA final describen solo notas de crédito. El tratamiento de una relación invoice_reversal sobre una nota de débito no está especificado; no inventé la regla ni cambié producto. Pedí criterio al usuario y registraré su decisión. Los siete casos actuales son sobre créditos/devoluciones y no demuestran contratos de nota de débito.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, suites relacionadas y git diff --check pasan. Pylint no está disponible; no se añadió dependencia. Sin cambios a código productivo, workflows ni coverage.
- Commit de prueba `b54394cf` (`test: audit applied credit balance contracts`; `Refs: 1547, 1113`).

### Revisión individual: `tests/test_balance_confirmation_attempts.py`

- Módulo: verificación pública de confirmaciones externas, vencimientos, límites de intento y concurrencia de respuestas; `Refs: 2186, 1839`.
- Dependencias: fixtures Flask/SQLite aisladas por `tmp_path`, tokens UUID, test clients y barreras explícitas para las carreras. Los casos `@pytest.mark.database` cubren reclamos/transiciones concurrentes; la fixture usa el backend de CI cuando `CHECK_DATABASE` está configurado. El archivo `test_balance_confirmation_attempts_postgresql.py` conserva cobertura PostgreSQL independiente.
- Resultado previo: 28 passed en 14.22 s. Resultado final del grupo (`attempts.py`, PostgreSQL companion, append-only y delivery failures): 56 passed, 2 skipped en 23.59 s. Los skips corresponden a casos condicionados al backend configurado.
- Clasificación: KEEP invitación expirada/vigente, sesión vencida, revalidaciones de fecha al responder/verificar, rotación de token, confirmación terminal, límite de cinco intentos y su concurrencia, reinicio del contador, correo Unicode coincidente, límite de nombres, `no-store`, fallback de fecha ausente, borrador no respondible, estado terminal sin mutación, carreras terminales en dos órdenes, sesión del mismo cliente y respuesta concurrente con una sola auditoría terminal. Las parametrizaciones preservan diferencias de transición y orden. REFACTOR asserts de redirects exactos, estado pending/no verificado al agotar intentos, nombre truncado exacto a 100 caracteres y resultado concurrente exacto de un HTTP 200 ganador + un HTTP 302 rechazado. REMOVE una llamada redundante a `_claim_verification_attempt` dentro del test de invitación expirada; la ruta pública ya demuestra rechazo y ausencia de incremento.
- Capacidad de detección: mutación temporal del límite atómico de cinco a cuatro produjo cuatro reclamos y falló la assertion que espera cinco; restauré el producto, repetí el caso (1 passed) y `git diff --exit-code -- cacao_accounting` confirmó que no hay cambios productivos.
- Cálculos: no verifica importes, cantidades ni reglas fiscales; no aplica.
- Calidad/limitaciones: Black, Ruff, Flake8, mypy, pydocstyle y el conjunto relacionado pasan. Pylint no está instalado en `.venv`; no añadí dependencia. Los controles PostgreSQL se informan por separado y pueden saltarse si el backend no está configurado. Sin cambios de workflow, cobertura ni producto.
- Commit de prueba `cb988251` (`test: tighten balance confirmation race contracts`; `Refs: 2186, 1839`). No se detectó defecto de producto.

### Revisión individual: `tests/test_balance_confirmation_attempts_postgresql.py`

- Módulo: garantía de reclamo concurrente del límite OTP en PostgreSQL y MySQL; relacionado con #2186.
- Dependencias: PostgreSQL crea schema aislado UUID con `search_path` dedicado y lo elimina al final; MySQL usa filas con sufijo UUID y limpia solo sus propios datos. Ambos lanzan diez conexiones/threads con `Barrier`, reclaman cinco cupos y luego verifican que el endpoint rechaza el código correcto tras agotarlos.
- Resultado previo/final local: 2 skipped en 8.06 s, porque el entorno está configurado con SQLite y no tiene servicios PostgreSQL/MySQL; el skip es explícito por backend y `CHECK_DATABASE`. No modifiqué el archivo. `.github/workflows/databases.yml` configura `CHECK_DATABASE=true` y ejecuta `pytest -m database` por separado contra MySQL y PostgreSQL, por lo que esos contratos se ejercitan en los jobs de backend.
- Clasificación: KEEP el caso PostgreSQL de schema aislado, reclamo 5/10 y rechazo funcional final; KEEP el caso MySQL de reclamo 5/10, contador persistido y rechazo final. Son garantías específicas de motores Tier 1/2 y no se sustituyen con SQLite.
- Aritmética/contabilidad: no hay cálculos financieros; el invariant es cardinalidad de cupos: máximo 5 grants entre 10 intentos y contador final 5.
- Calidad: Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint no está instalado. No hay cambios de prueba, producto, workflows ni coverage. El estado local es skip, no pass; la ejecución final debe apoyarse en el CI PostgreSQL/MySQL.
- Sin commit de prueba por archivo sin cambios. Registro de progreso en commit pendiente.

### Revisión individual: `tests/test_balance_confirmation_contact_scope.py`

- Módulo: sugerencia y mantenimiento de destinatarios de confirmación con `Party` compartido entre compañías; #1777, con controles de permiso #1998 y manejo de error #2128.
- Dependencias: Flask/SQLite in-memory por escenario, usuarios y roles autenticados, vínculos `CompanyParty`/`PartyContact` reales y servicios reales de alta/edición. No usa mocks salvo el servicio de creación sustituido en el caso que fuerza el rollback tras escritura parcial.
- Resultado previo: 7 passed en 11.82 s. Resultado final: 7 passed en 10.45 s; junto con creación de destinatario, scope de terceros y party history: 14 passed en 13.68 s.
- Clasificación individual: KEEP email sugerido solo para Alpha y no primary_email ni Beta; KEEP ausencia de sugerencias sin company; KEEP rol de lectura que consulta pero no crea (403 y cero confirmaciones); KEEP company Beta ajena bloqueada en GET/POST; KEEP fallo de creación que no expone detalle ni deja escritura parcial; REFACTOR contacto compartido para comprobar también que sus campos y vínculo Beta permanecen intactos tras rechazo de edición; REFACTOR alta para comprobar que el rechazo de compañía no vinculada no crea un Contact huérfano; fecha dinámica `date.today()` sustituida por cutoff fijo `2026-05-15` en los POST.
- Capacidad de detección: quité temporalmente el filtro `PartyContact.company == company`; `test_company_autorizada_solo_sugiere_sus_contactos` falló porque el correo Beta quedó expuesto en Alpha. Restauré el producto, ejecuté el archivo completo (7 passed) y `git diff --exit-code -- cacao_accounting` confirmó que no quedó cambio productivo.
- Datos: no hay cálculos financieros. El cutoff solo valida estabilidad de entrada y no altera resultado contable.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, pruebas relacionadas y `git diff --check` pasan. Pylint no instalado; no agregué dependencia. Sin cambios a workflows, producto o coverage.
- Commit de prueba `56ea9327` (`test: assert balance contact isolation outcomes`; `Refs: 1777, 1998, 2128`).

### Revisión individual: `tests/test_balance_confirmation_delivery_concurrency.py`

- Módulo: carrera entre expiración y respuesta pública; relacionado con #1702.
- Dependencias: los casos de backend usan PostgreSQL Tier 1, schema efímero por UUID y dos threads coordinados mediante `Event`. Los documentos ahora tienen un snapshot válido; el test client envía la respuesta a `/confirm-balance/<token>/respond` con sesión verificada. `_mark_expired` es la transición de expiración del producto; el reloj controlado se restringe al thread que ejecuta esa transición.
- Resultado previo: 2 passed y 2 skipped en 10.19 s (los dos casos PostgreSQL se omitieron bajo SQLite). Resultado final/relacionado: 44 passed, 2 skipped en 24.77 s; los dos skips pertenecen a este archivo y requieren PostgreSQL.
- Clasificación: REMOVE los dos tests SQLite que simulaban la respuesta con un `UPDATE` SQL escrito dentro del test (duplicaban el predicado productivo y podían pasar ante un defecto en la ruta pública); REPLACE los dos casos de carrera PostgreSQL para que compitan el endpoint real de respuesta y la expiración real. En un orden, la respuesta pública ya validada gana el lock y expiración no sobrescribe confirmed; en el otro, la expiración escribe bajo lock y el POST público obtiene redirect, conservando expired, invitation expired y ausencia de response_type/responded_at. La suite queda de 4 a 2 casos, manteniendo las dos ordenaciones y usando el backend real que da esa garantía.
- Cálculos: no hay importes financieros; el contrato es la exclusión mutua entre estados terminales.
- Capacidad de detección: no ejecuté una mutación porque el cuerpo de ambos tests requiere PostgreSQL y ese servicio no está disponible localmente. El archivo conserva explícitos los skips. La workflow `databases.yml` ejecuta `-m database` con PostgreSQL y `CHECK_DATABASE=true`; esos dos casos requieren pasar allí antes de dar por cerrado el comportamiento en CI.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle y grupo relacionado pasan; Pylint no está instalado. Sin cambios productivos, workflow ni coverage.
- Commit de prueba `6a989492` (`test: exercise public response expiry races`; `Refs: 1702`). El resultado local del archivo es skip, no pass; la validación final del branch deberá confirmar su job PostgreSQL.

### Revisión individual: `tests/test_balance_confirmation_delivery_failures.py`

- Módulo: envío/reenvío a varios destinatarios, fallos de correo, vencimiento y renderizado fail-closed del snapshot. El claim concurrente se relaciona con #1702.
- Dependencias: aplicación Cloud con SQLite in-memory/StaticPool, autenticación real de administrador con acceso a compañía, dos invitaciones persistidas y `send_email` sustituido para simular aceptación/fallo SMTP. Las lecturas de detalle y cambios de estado usan rutas públicas; el fallo parcial inyectado hace flush antes de lanzar.
- Resultado previo: 12 passed en 15.25 s. Resultado final: 12 passed en 14.87 s; con `delivery_concurrency`, `attempts` y `terminal_not_expired`: 44 passed, 2 skipped en 23.00 s (los dos skips requieren PostgreSQL).
- Clasificación individual: KEEP envío y reenvío mixto, cada uno conserva credenciales/estado/contador del destinatario fallido y rota solo las del correo aceptado; KEEP vínculo/código extraído del mensaje corresponde exactamente a los hashes guardados; KEEP rechazar envío y reenvío expirados conserva hashes, expira invitaciones y añade una sola evidencia audit trail; KEEP confirmed/disputed/cancelled no se sustituyen por expired; REPLACE el test que llamaba directamente `_claim_confirmation_delivery` y solo probaba el helper por una ruta resend que inyecta una transición concurrente terminal antes del claim, verifica redirect, estado confirmed, invitaciones/contadores intactos y que no se llame el mailer; KEEP snapshot válido visible, JSON alterado no confiable, JSON malformado fail-closed y raíz lista rechazada aun con digest coherente.
- Capacidad de detección: muté temporalmente la ruta para omitir el claim del resend. La prueba de carrera falló al detectar el intento de enviar correo después de la respuesta terminal. Restauré producto, repetí el test (1 passed) y `git diff --exit-code -- cacao_accounting` confirmó que no queda cambio productivo.
- Cálculos independientes: el snapshot de lectura contiene una única factura NIO 125.00 y total NIO 125.00; suma independiente: 125.00. No hay motor fiscal, prorrateo ni asientos probados en este archivo.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle y pruebas relacionadas pasan. Pylint no está instalado; no añadí dependencia. Sin cambio de workflows, producto o cobertura.
- Commit de prueba `f73d5c03` (`test: verify delivery claim through resend route`; `Refs: 1702`). No se detectó defecto de producto.

### Revisión individual: `tests/test_balance_confirmation_document_no.py`

- Módulo: identificador visible de confirmación y colisión de números consecutivos; #1703.
- Dependencias: servicio real `create_balance_confirmation`, compañía/tercero persistidos en SQLite in-memory y generador ULID determinista para provocar dos IDs con el mismo prefijo y distintos últimos caracteres.
- Resultado previo: 2 passed en 9.29 s. Resultado final: 1 passed en 8.72 s; con snapshot vacío y notas aplicadas, 10 passed en 15.83 s.
- Clasificación: REMOVE/MERGE el primer test que llamaba `_balance_confirmation_document_no` directamente y solo probaba un helper privado; su escenario de IDs que comparten prefijo se integra en el caso de creación real. El caso de servicio conserva los dos documentos y comprueba que cada `document_no` expone el ID completo y ambos números son distintos.
- Capacidad de detección: truncar temporalmente el ID en `_balance_confirmation_document_no` hizo fallar la assertion pública del número (`CONF-{id}` completo). Restauré el producto, repetí la suite relacionada y `git diff --exit-code -- cacao_accounting` confirmó cero cambios productivos.
- Cálculos: no aplica; no verifica importes.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle y pruebas relacionadas pasan. Pylint no está instalado. Sin cambios productivos, workflows o coverage.
- Commit de prueba `49d0d02d` (`test: cover confirmation number collisions`; `Refs: 1703`).

### Revisión individual: `tests/test_balance_confirmation_empty_snapshot.py`

- Módulo: lectura del snapshot desde el detalle interno de confirmación; #2109.
- Dependencias: app Flask/SQLite de archivo por `tmp_path`, usuario administrador Cloud con acceso explícito a compañía, login y GET real al detalle. Un caso presenta snapshot ausente; el otro persiste JSON con hash válido pero `items` y `totals` con tipos no soportados.
- Resultado previo: 2 passed en 9.95 s. Resultado final: 2 passed en 9.36 s; junto con los cuatro casos de detalle del archivo de delivery failures, 14 passed en 17.24 s.
- Clasificación: REPLACE `test_snapshot_ausente_devuelve_dict_vacio`, que invocaba helper privado, por GET que exige 200 y mensaje visible de integridad fallida; REPLACE `test_ruta_normaliza_items_y_totals_antes_de_renderizar`, que inspeccionaba `inspect.getsource`, por GET a un snapshot de hash válido con forma inesperada que debe reportarse como vacío con integridad verificada. El fixture ahora crea los datos necesarios para autenticación y acceso real en Cloud.
- Capacidad de detección: desactivé temporalmente las normalizaciones de `items`/`totals`; el GET falló al renderizar (Jinja `UndefinedError`, string usado como partida). Restauré el producto y la suite relacionada pasó; `git diff --exit-code -- cacao_accounting` confirmó que no quedaron cambios.
- Cálculos: sin importes monetarios; no aplica.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle y pruebas relacionadas pasan. Pylint no está instalado. No se tocaron workflows, cobertura ni producto.
- Commit de prueba `5bd544c5` (`test: verify empty snapshot detail rendering`; `Refs: 2109`).

### Revisión individual: `tests/test_balance_confirmation_party_history_1112.py`

- Módulo: historial de solicitudes de confirmación visible desde las fichas AR/AP de cliente y proveedor; #1112.
- Dependencias: fixture contable integrada, autenticación real y GET a las rutas de ficha de cliente/proveedor. El escenario usa un tercero que está clasificado como ambos tipos y registros diferentes para cada flujo en la misma compañía.
- Resultado previo: 1 passed en 11.58 s. Resultado final: 1 passed en 16.05 s; junto con party scope y contact scope: 13 passed en 14.57 s.
- Clasificación: REFACTOR assertions del mismo caso para comprobar en cada ficha el documento propio, ausencia del documento del otro tipo y href al detalle de la confirmación correspondiente. El escenario doblemente clasificado evita que un filtro solo por `party_id` dé un falso positivo.
- Capacidad de detección: eliminé temporalmente el filtro `BalanceConfirmation.party_type == party_type` del helper del template. El test falló al encontrar el documento proveedor en el historial del cliente. Restauré el producto, repetí el grupo relacionado y `git diff --exit-code -- cacao_accounting` confirmó cero cambios.
- Cálculos: no aplica; solo muestra evidencia de documentos.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle y pruebas relacionadas pasan. Pylint no disponible. Sin cambios de workflow, producto o coverage.
- Commit de prueba `c230840f` (`test: isolate customer and supplier histories`; `Refs: 1112`).


### Revisión individual: `tests/test_balance_confirmation_party_scope.py`

- Módulo: RBAC y alcance de compañía para el formulario de confirmación; #1998, relacionado con la privacidad de contactos #1777.
- Dependencias: fixture SQLite aislada, usuario autenticado con permiso de solicitud pero sin permiso de creación, entidades Alpha/Beta, tercero activo propio, tercero enlazado a Beta y tercero sin vínculo activo en Alpha. La ruta GET/POST y los vínculos persistidos son reales.
- Resultado previo: 5 passed en 10.35 s. Resultado final: 5 passed en 10.75 s; con party history y contact scope: 13 passed en 12.48 s.
- Clasificación individual: KEEP `test_confirmation_form_requires_rbac_before_party_lookup` (403 sin revelar correo); REFACTOR `test_confirmation_form_separa_consulta_y_creacion` (GET de consulta permitido, POST sin permiso de crear denegado, fecha fija y cero `BalanceConfirmation` persistidas); KEEP el caso parametrizado de tercero de otra compañía o sin vínculo activo (403 y ausencia del correo/datos de contacto); KEEP el GET de tercero activo autorizado (formulario muestra el nombre y correo permitido). Total de cinco casos parametrizados/individuales, sin redundancia funcional observada.
- Contrato contrastado con la ruta y plantilla: GET consulta los contactos tras validar acceso de compañía y vínculo activo; POST requiere permiso de creación; solo se exponen los contactos vinculados explícitamente al tercero y a la compañía autorizada. No se evalúan montos, asientos ni cálculos financieros.
- Capacidad de detección: muté temporalmente ambos controles de creación para tratar `crear` como `consultar`; el POST devolvió 302 en vez del 403 esperado y la prueba falló. Restauré el código productivo, repetí la suite relacionada y confirmé que no hay diff productivo.
- Calidad: Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint no está instalado en `.venv`. No se modificaron fixtures compartidas, workflows, coverage ni código productivo.
- Commit de prueba: `25b265c0` (`test: guard confirmation create permissions`). No se detectó defecto de producto.


### Revisión individual: `tests/test_balance_confirmation_terminal_not_expired.py`

- Módulo: transición de estado y acceso público a confirmaciones de saldo; #1702.
- Dependencias: SQLite in-memory aislada con `StaticPool`, snapshot JSON/hash válidos, invitación real y sesión externa verificada. Los estados terminales se producen ahora por el POST público `/confirm-balance/<token>/respond`; el caso activo vence por GET público.
- Resultado previo: 4 passed en 12.15 s. Resultado final: 4 passed en 11.40 s; junto con `delivery_concurrency` y `delivery_failures`: 16 passed, 2 skipped en 19.87 s. Los dos skips son los casos PostgreSQL de la suite relacionada y requieren el job Tier 1.
- Clasificación individual: REFACTOR los dos parámetros confirmed/disputed para usar la transición externa real y verificar que el GET vencido conserva status, tipo, timestamp y contenido de la respuesta, respondiente e invitación `responded`; REFACTOR el caso de solicitud activa para verificar que el GET sí marca confirmación e invitación `expired` y registra expiración en la invitación posterior a su deadline original; REFACTOR el caso inglés para establecer la respuesta por ruta pública y seguir afirmando el mensaje traducido. Se conservan los cuatro casos efectivos (dos parámetros más dos casos individuales).
- Cálculos: no hay montos, saldos o reglas fiscales; el contrato evaluado es la precedencia entre estados terminales y expiración.
- Capacidad de detección: amplié temporalmente los estados que `_mark_expired` puede actualizar para incluir `confirmed` y `disputed`; ambos parámetros fallaron al no mostrar el mensaje de respuesta terminal. Restauré el código productivo, la suite final pasó y `git diff --exit-code -- cacao_accounting` confirmó que no quedó cambio de producto.
- Calidad: Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint no está instalado. Sin cambios a workflows o fixtures compartidas.
- Commit de prueba: `baab2d74` (`test: preserve terminal confirmation response state`). Sin defectos de producto identificados.


### Revisión individual: `tests/test_bank_account_company_ownership.py`

- Módulo: dimensiones bancarias y analíticas en pagos, diarios manuales, importación y publicación GL; aislamiento multiempresa.
- Dependencias: fixture contable por worker, compañía secundaria identificada por `alpha`, cuentas/unidades/proyectos/cuentas bancarias persistidas. Los caminos de creación y posting usan servicios reales; importación valida la fila completa.
- Resultado previo: 13 passed en 10.90 s. Resultado final: 13 passed en 11.09 s; junto con `test_manual_journal_reversal_gl.py`, `test_import_item_eligibility.py` y `test_payment_gl_account_validation.py`: 37 passed en 17.69 s.
- Clasificación: REFACTOR los 2 casos de pago para ejecutar `create_target_document`, incluir una línea y comprobar que el rechazo por cuenta extranjera o compañía ausente no persiste PaymentEntry; REFACTOR los 3 casos de diario para ejecutar `create_journal_draft` y comprobar que el borrador inválido no queda persistido; REFACTOR los 3 casos de importación para usar `_validate_import_row` con el esquema real de `journal_entry`, fila fuente, campo afectado y mensaje; REFACTOR los 3 casos de posting para persistir comprobante balanceado con una dimensión ajena, llamar `post_comprobante_contable` y verificar que no se genera GL. KEEP los 2 casos de posting de PaymentEntry, que protegen tanto cuenta bancaria origen como destino y la ausencia de GL.
- Validación independiente: los dos renglones de comprobante usan débito 10 y crédito 10, suma independiente balanceada a cero; la prueba espera rechazo previo al posting por dimensión ajena, no altera importes ni política contable. No hay impuestos o moneda distinta calculados.
- Capacidad de detección: cuatro mutaciones temporales fueron detectadas y restauradas: omitir la validación de dimensiones en `create_journal_draft` (3 fallos), omitir la validación de proyecto en el importador (1 fallo), omitir el guard en el posting contable (3 fallos) y aceptar una cuenta bancaria extranjera en el servicio de pago (1 fallo; el caso de compañía ausente sigue rechazado). `git diff --exit-code -- cacao_accounting` y la prueba final confirmaron restauración.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, grupo relacionado y `git diff --check` pasan; Pylint no está instalado en `.venv`. Sin cambios en workflows, fixtures compartidas, coverage ni código productivo.
- Commit de prueba: `06f2ebef` (`test: guard bank account company ownership`). No se detectó defecto de producto.


### Revisión individual: `tests/test_bank_account_currency_validation.py`

- Módulo: CTM, vigencia de moneda en el alta de una cuenta bancaria; #1979.
- Dependencias: fixture de app/authentication con SQLite del worker, banco y monedas persistidos, POST real a `/cash_management/bank-account/new`. En el rechazo, una sustitución controlada del lector de opciones devuelve la moneda activa observada y luego la desactiva antes de que corra la validación del formulario/servicio; no se sustituye la guarda de negocio.
- Resultado previo: 2 passed en 8.28 s. Resultado final: 2 passed en 10.58 s.
- KEEP/REFACTOR: se conservan los dos escenarios. El caso inactivo ahora reproduce el cambio entre carga de opciones y POST, requiere el error específico de moneda y cero cuentas persistidas; el caso positivo ejecuta el mismo formulario con moneda activa y verifica que la cuenta quedó asociada a compañía, banco y moneda correctos. Se eliminó la dependencia de invocar directamente `_validate_bank_account_references`.
- Cálculos: no hay conversión ni importe financiero; la regla es vigencia de una Currency seleccionada en el alta. No se presume que todas las cuentas deban usar NIO; los códigos son datos de escenario.
- Capacidad de detección: omití temporalmente `Currency.active` en la validación del servicio. El POST creó la cuenta y la prueba de carrera falló. Restauré productivo, repetí ambos casos y confirmé que no queda diff en `cacao_accounting`.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado en `.venv`. Sin cambios a workflow, factories compartidas, coverage ni producto.
- Commit de prueba: `e18200b2` (`test: validate bank account currency at submit`). Sin defecto de producto identificado.


### Revisión individual: `tests/test_bank_account_duplicate_http.py`

- Módulo: CTM, unicidad de cuenta bancaria por compañía y manejo HTTP de colisiones; #1980.
- Dependencias: app SQLite aislada por worker, usuario administrador autenticado, banco activo, moneda y formulario real con CSRF obtenido por GET. La fixture elimina únicamente la cuenta bancaria maestra temporal y el banco creados por el caso; no elimina evidencia contable.
- Resultado previo: 1 passed en 10.14 s. Resultado final: 1 passed en 9.15 s.
- Clasificación individual: KEEP `test_cuenta_duplicada_no_produce_500`; crea la cuenta por primera vez, repite exactamente la misma operación HTTP y verifica redirect inicial, rechazo controlado y cardinalidad exacta de una cuenta con el par company/number solicitado. El caso protege tanto la garantía de unicidad como la respuesta controlada al usuario. Sin duplicación identificada ni cambio necesario.
- Cálculos: no aplica; no hay importes ni conversión de monedas.
- Capacidad de detección: eliminé temporalmente de los metadatos del modelo la restricción única `(company, account_no)`. La solicitud repetida produjo persistencia duplicada y el test falló. Restauré el código, repetí el caso y `git diff --exit-code -- cacao_accounting` confirmó que no quedó mutación.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado en `.venv`. Sin cambios a workflow, producto, fixtures compartidas o coverage.
- Sin commit de prueba: no se requirieron cambios.


### Revisión individual: `tests/test_bank_account_form_validation.py`

- Módulo: CTM, alta de cuentas bancarias y bancos; #2086, #2087, #2088, #2028, #2029.
- Dependencias: app y login real de administrador, catálogo contable/bancos/monedas persistidos y POST a los formularios. Fixture contable aporta el escenario base; cada variación se identifica con UUID y los conteos de rechazo se comparan antes/después.
- Resultado previo: 13 passed en 12.80 s. Resultado final: 13 passed en 12.81 s; con `test_bank_account_currency_validation.py`, `test_bank_account_duplicate_http.py` y `test_bank_account_company_ownership.py`: 29 passed en 13.97 s.
- Clasificación individual: REFACTOR las denegaciones por GL inactivo y agrupador para verificar que no se persistan cuentas y eliminar el marcador HTML de prueba; REFACTOR la denegación de GL de otra compañía para requerir su mensaje de dominio y cero filas nuevas; REFACTOR los controles positivos GL/banco para verificar compañía, vínculo, moneda y referencia persistidos; KEEP el rechazo/aceptación de banco inactivo/activo (el selector no ofrece el inactivo); KEEP los tres casos de textos sobre longitud y el rechazo de SWIFT de 21, que comprueban error y ausencia de persistencia; REFACTOR los límites exactos 150/50/50 y SWIFT 20 para comparar valores íntegros guardados, no solo longitud; KEEP nombre de banco vacío con error de campo y cero filas. Se eliminaron assertions del marcador `data-test_info`, que solo certificaba una plantilla de testing.
- Cálculos: no aplica; se auditan longitud de texto y referencias. No hay importes contables ni tasas.
- Capacidad de detección: cambié temporalmente el máximo del nombre de cuenta de 150 a 151; el caso de 151 caracteres dejó de ser rechazado y la prueba falló. Restauré el producto, la corrida de los cuatro archivos pasó, y no quedó diff productivo.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, grupo relacionado y `git diff --check` pasan; Pylint no está instalado en `.venv`. Sin cambios a workflows o fixtures compartidas.
- Commit de prueba: `27aebfd7` (`test: verify bank form boundaries`). Sin defectos de producto identificados.


### Revisión individual: `tests/test_bank_account_list_company_pagination.py`

- Módulo: CTM, búsqueda y paginación del listado de cuentas bancarias con compañía explícita; #2085.
- Dependencias: app/usuario admin del fixture, 12 cuentas de Cacao y dos de Alpha con el mismo marcador de búsqueda, más una cuenta Cacao que no coincide con el término. Los resultados se solicitan por la ruta HTTP real.
- Resultado previo: 1 passed en 8.41 s. Resultado final: 1 passed en 15.00 s.
- Clasificación: REFACTOR el único caso. Ahora ejecuta la búsqueda, extrae el enlace real a página 2, comprueba que conserva `company=cacao` y `search=<término>`, sigue ese enlace y verifica que las 12 cuentas Cacao aparecen entre ambas páginas, sin cuenta Alpha ni el registro ajeno al término. La assertion del marcador `page=2` del HTML inicial fue reemplazada por navegación efectiva y resultados.
- Contrato funcional: el filtro explícito limita las cuentas del listado a la compañía autorizada, y búsqueda/paginación conservan esos filtros en enlaces. No hay cálculos monetarios; las monedas son solo valores de fila.
- Capacidad de detección: omití temporalmente el filtro `model.company == company` en la consulta de listado. Las cuentas Alpha con el mismo término aparecieron y el caso falló. Restauré productivo, repetí el archivo y `git diff --exit-code -- cacao_accounting` confirmó que no quedó cambio.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado en `.venv`. Sin cambios de workflow, producto, fixtures compartidas o coverage.
- Commit de prueba: `d015ae2d` (`test: verify bank account list scope`). Sin defecto de producto identificado.


### Revisión individual: `tests/test_bank_account_reference_validation.py`

- Módulo: CTM, cuentas bancarias, referencias de numeración y cuentas GL de pagos; #1716, #1979, #1982, #1983, #1980, #2087, #2086, #2088, #2180.
- Dependencias: aplicación Flask aislada por caso con SQLite en memoria/StaticPool, catálogo mínimo de bancos, monedas, entidad, usuario y cuentas GL; envía solicitudes a los endpoints HTTP de alta, configuración de numeración y submit de pago. No modifica fixtures compartidas.
- Resultado previo: 17 passed en 16.28 s. Resultado final: 15 passed en 12.89 s. Validación relacionada: `test_bank_numbering_inactive_references.py`, `test_bank_numbering_csrf.py` y `test_payment_gl_account_validation.py`: 19 passed.
- Clasificación individual: KEEP los tres rechazos de referencias inactivas, alta con referencias activas, serie inactiva, chequera inactiva, duplicado, límite de nombre, serie de tipo incorrecto y contador que no es chequera (10 casos). REFACTOR la desactivación concurrente para desactivar la referencia después de validar el formulario pero antes de la guardia del servidor, mediante la ruta HTTP; REFACTOR las dos diferencias de moneda para enviar `USD` o vacío y verificar mensaje y ausencia de persistencia; REFACTOR el submit para probar por ruta pública una cuenta GL inactiva y una agrupadora, confirmando que el pago permanece en borrador y no genera GL. REMOVE los tres casos unitarios que llamaban directamente al validador privado de pago; la aceptación de GL hoja no se conserva como assertion de un helper privado y los flujos de pago válidos existentes ejercitan esa ruta. El caso previo de submit con GL inactivo se amplió a ambos rechazos. Resultado neto: 17→15 casos; no se redujeron los escenarios de rechazo observables por HTTP.
- Cálculos: no aplica cálculo monetario. Se verificó la igualdad exacta de moneda configurada en la cuenta bancaria y en su cuenta GL; no hay conversión ni tasas.
- Capacidad de detección: tres mutaciones temporales se detectaron: omitir la vigencia del banco, omitir la igualdad de moneda, y aceptar cuentas GL inactivas/agrupadoras al contabilizar. Restauré `services.py` byte por byte después de cada mutación y `git diff --exit-code -- cacao_accounting` pasó.
- Calidad: Black, Ruff, Flake8, mypy y pydocstyle pasan sobre el archivo; Pylint no está instalado en `.venv`. Suite de archivos relacionados pasa. `git diff --check` pasa. Sin defectos productivos, cambios a workflows, coverage o fixtures compartidas.
- Commit de prueba: `5ecd587e` (`test: route bank reference checks`).


### Revisión individual: `tests/test_bank_account_search_currency.py`

- Módulo: CTM, contrato de respuesta del Smart Select para cuentas bancarias; #2040.
- Dependencias: fixture de app y usuario autenticado, entidad bancaria temporal y una cuenta bancaria Cacao en USD; consume `/api/search-select` por HTTP y limpia las filas creadas al terminar.
- Resultado previo: 2 passed en 7.59 s. Resultado final: 1 passed en 6.81 s.
- Clasificación: REFACTOR `test_search_select_de_banco_expone_currency_en_la_opcion`: verifica que la búsqueda HTTP devuelve la cuenta identificada, la etiqueta de negocio exacta y la moneda transaccional en el objeto de opción que consumen los selectores. Se eliminó la comprobación de `extra` como detalle de payload no necesario. REMOVE `test_plantillas_de_ctm_consumen_la_moneda_del_evento`: únicamente leía archivos de plantilla y buscaba substrings (`event.detail.currency`/`extra.currency`), sin renderizar ni ejecutar el flujo de usuario; no existe en esta suite una integración de navegador para convertirla en una prueba funcional del evento. La reducción 2→1 elimina una comprobación estructural, no una regla contable crítica.
- Contrato protegido: el resultado de búsqueda incluye la moneda de la cuenta bancaria junto con su valor y etiqueta. No hay cálculos monetarios; USD identifica la moneda de la cuenta, no se realiza conversión.
- Capacidad de detección: omití temporalmente el campo `currency` del serializador del Smart Select; el test falló por ausencia del campo. Restauré el producto byte por byte y `git diff --exit-code -- cacao_accounting` pasó.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado en `.venv`. No se alteraron producto, workflows, fixtures compartidas ni política de coverage.
- Commit de prueba: `9cc81a37` (`test: verify bank search currency contract`).


### Revisión individual: `tests/test_bank_auto_reconcile_cross_rule_ambiguity.py`

- Módulo: CTM, arbitraje de conciliación automática entre reglas de matching; #1721.
- Dependencias: app aislada con SQLite en memoria, una transacción bancaria y dos reglas persistidas; se aísla el generador de candidatos y la escritura final de conciliación, que son colaboradores del servicio cuyo arbitraje se evalúa. Captura la solicitud de conciliación y los eventos de auditoría.
- Resultado previo: 3 passed en 8.29 s. Resultado final: 3 passed en 10.66 s. Validación relacionada de concurrencia, aprobación pendiente y filtro de referencia: 11 passed.
- Clasificación: REFACTOR los tres casos sin aumentar ni reducir cantidad. El caso de destinos distintos prueba que dos candidatos exactos de reglas separadas impiden conciliar; el caso de destino repetido con score mayor selecciona la atribución correcta y deja evidencia de auditoría; el caso repetido verifica una sola conciliación y evita fijar una regla específica cuando los scores empatan. Se agregaron assertions de asignación por 100 y se amplió el helper para devolver ambos IDs válidos de regla.
- Recalculo independiente: transacción bancaria = débito de 100. La primera regla tolera diferencia 0 y la segunda diferencia 5; el escenario de destino con saldo pendiente 105 puede ser exacto bajo tolerancia 5, pero el máximo asignable es `min(105, 100) = 100`. Sin referencia bancaria coincidente, score con importe dentro de tolerancia y fecha exacta = 60 + 25 = 85. En la selección por score, el candidato bajo tiene importe exacto (60), fecha un día anterior dentro de la tolerancia de la regla (0 puntos por fecha exacta) y ninguna referencia coincidente; score = 60. El alto tiene importe exacto y fecha exacta, sin referencia coincidente: 85. No se aplican tipos de cambio ni otros cálculos.
- Capacidad de detección: muté temporalmente (1) la detección de destinos distintos, (2) la preferencia por el score mayor y (3) la clave de deduplicación entre reglas; cada alteración fue detectada por su escenario. Restauré `statement_service.py` byte por byte y `git diff --exit-code -- cacao_accounting` pasó.
- Calidad: Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint no está instalado en `.venv`. Los relacionados pasan y `git diff --check` pasa. Sin cambio de producto, fixtures compartidas, workflows o coverage.
- Commit de prueba: `c2b51935` (`test: clarify bank rule arbitration`).


### Revisión individual: `tests/test_bank_auto_reconcile_lock_concurrency.py`

- Módulo: CTM, bloqueo transaccional de reglas de conciliación automática durante una ejecución concurrente; #2306.
- Dependencias: SQLite en archivo aislado bajo `tmp_path` (o backend configurado cuando `CHECK_DATABASE=true`), dos sesiones en un `ThreadPoolExecutor`, eventos de sincronización y dobles solo para generación de candidatos y persistencia final. La regla concurrente se guarda dentro del lock real de alcance.
- Resultado previo: 1 passed en 8.45 s. Resultado final: 1 passed en 9.29 s. Validación de archivos relacionados de ambigüedad, aprobación pendiente y matching de referencia: 13 passed.
- Clasificación: REFACTOR el único caso. Añadí un evento que confirma que el worker automático arrancó y ahora guardo/verifico que la búsqueda de candidatos no se active antes de que se libere el lock del escritor. La señal del generador de candidatos sirve para observar el orden real, no para controlar el flujo. Alineé el doble de `reconcile_bank_items` con su interfaz aceptando los kwargs, incluido `actor_id`; la mutación detectó que antes habría fallado artificialmente por `TypeError` al llegar prematuramente a conciliación.
- Recalculo independiente: la transacción del extracto es 100. La regla existente tiene tolerancia de importe 0 y la segunda, 5; un saldo pendiente destino de 105 puede ser candidato exacto por diferencia inclusiva de 5, pero `min(105, 100)` limita la asignación a 100. Las fechas son iguales. Los candidatos no prueban conversión ni scores; el score simulado 85 corresponde a importe dentro de tolerancia (+60), fecha exacta (+25) y referencia sin coincidencia (+0).
- Capacidad de detección: omití temporalmente la llamada al lock en `auto_reconcile_bank_transaction`. La prueba falló porque candidate search comenzó antes de liberar el lock (`search_started_before_release` verdadero), que demuestra la regresión concurrente. Una primera ejecución de mutación había fallado solo por la firma incompleta del doble; corregí la interfaz, restauré el producto byte por byte y repetí el experimento con la causa funcional esperada. `git diff --exit-code -- cacao_accounting` pasó.
- Calidad: Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint no está instalado en `.venv`. Los 13 tests relacionados pasan y `git diff --check` pasa. Sin cambios de producto, workflows, fixtures compartidas o coverage.
- Commit de prueba: `f0c0f526` (`test: make bank lock race observable`).


### Revisión individual: `tests/test_bank_auto_reconcile_pending_approval_1503.py`

- Módulo: CTM, resultado de conciliación automática bajo aprobación independiente; #1503.
- Dependencias: fixture de aplicación aislada SQLite en memoria, transacción bancaria y regla persistidas, candidato suministrado por el colaborador de búsqueda, mock de `reconcile_bank_items` devolviendo un `ApprovalRequest`, y captura de auditoría. La prueba aísla el manejo del resultado pendiente en `statement_service`.
- Resultado previo: 1 passed en 8.16 s. Resultado final: 1 passed en 8.20 s. Validación relacionada conjunta con ambigüedad cross-rule, concurrencia y reference matching: 14 passed.
- Clasificación: REFACTOR el único caso sin cambiar su cantidad. Ahora captura y verifica que el servicio remite una solicitud de conciliación única para la compañía, fecha, transacción, destino y asignación esperados. También comprueba `allocated_amount`, el resultado pending, actor de auditoría, ausencia de conciliación/items y transacción aún abierta.
- Recalculo independiente: el extracto registra 100 NIO; el candidato tiene saldo y asignación 100 NIO, por lo que el solicitado es `min(100, 100) = 100`. La regla tiene tolerancia de importe cero y la fecha coincide. La referencia del candidato no coincide con una referencia bancaria (la transacción no define una), así que el score consistente es 60 por importe + 25 por fecha + 0 por referencia = 85. No hay conversión.
- Capacidad de detección: desactivé temporalmente la rama `isinstance(reconciliation, ApprovalRequest)`. El resultado se reportó como `reconciled=True` en lugar de pending y la prueba falló en ese contrato. Restauré `statement_service.py` byte por byte y `git diff --exit-code -- cacao_accounting` pasó.
- Calidad: Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint no está instalado en `.venv`. La corrida relacionada y `git diff --check` pasan. Sin cambio de producto, fixtures compartidas, workflows o coverage.
- Commit de prueba: `a7ec0727` (`test: verify pending bank approval contract`).


### Revisión individual: `tests/test_bank_auto_reference_contains.py`

- Módulo: CTM, matching manual y automático por substring literal de la referencia bancaria; #1509.
- Dependencias: fixture de compañía/administrador aislada, transacción bancaria y PaymentEntry persistidos en NIO; servicios reales de búsqueda de candidatos, matching manual, auto-reconciliación y creación de partidas. Los casos exitosos ejecutan una conciliación real en SQLite.
- Resultado previo: 9 passed en 11.06 s. Resultado final: 9 passed en 13.00 s. Validación de candidatos reales y del sentido positivo del movimiento bancario: 13 passed.
- Clasificación individual: KEEP los tres valores de referencia ausente/vacía/no coincidente y los dos casos de casing que sí deben casar. REFACTOR la regla global y la regla sin filtro para afirmar reconciliación, regla, candidato, asignación de 100 y la partida persistida; REFACTOR el caso llamado “manual y automático”, que antes solo llamaba al modo manual, para verificar el único candidato exacto en ambos modos con el mismo target/importe; REFACTOR el caso `%` para comprobar además que no cambia estado ni crea partidas. No se agregan ni eliminan casos.
- Recalculo independiente: el extracto es 100 NIO y el pago recibido/pendiente también 100 NIO, misma fecha y misma cuenta bancaria; la asignación completa es `min(100, 100) = 100`. La tolerancia de importe y fecha son cero y coinciden exactamente; la referencia de documento es distinta de la referencia bancaria en los casos con filtro, por lo que el score de candidato verificable es 60 (importe) + 25 (fecha) + 0 (referencia) = 85. No hay conversión de moneda. El filtro `INV-%` no coincide literalmente con `INV-100`; `%` no se expande como wildcard SQL.
- Capacidad de detección: tres mutaciones temporales fueron detectadas: comparar casing literalmente, tratar `%` como wildcard y omitir la condición de referencia en matching manual. Los casos de moneda/alcance global y los rechazos verifican sus efectos persistidos. Restauré `statement_service.py` byte por byte y `git diff --exit-code -- cacao_accounting` pasó.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado en `.venv`. Los archivos relacionados pasan. Sin cambio de producto, fixtures compartidas, workflows o coverage.
- Commit de prueba: `a127c2f4` (`test: verify bank reference filter behavior`).


### Revisión individual: `tests/test_bank_balance_currency_1560.py`

- Módulo: CTM/R2R, presentación del saldo de cuenta bancaria en su propia moneda y del KPI en moneda base; #1560.
- Dependencias: fixture contable aislada, libro primario, cuenta GL bancaria existente, BankAccount USD y una GLEntry con importes explícitos en USD y NIO; consulta el dashboard `get_banks_data` y el handler `banking.get_accounts`. No hay estado compartido entre los dos casos.
- Resultado previo: 2 passed en 9.11 s. Resultado final, tras restaurar las mutaciones: 2 passed en 8.73 s. Validación relacionada del dashboard y alcance de consultas bancarias: 18 passed.
- Clasificación: KEEP ambas pruebas sin modificaciones. La primera protege simultáneamente el saldo por cuenta en USD y el KPI consolidado en NIO; la segunda protege la moneda e importe de la respuesta del handler. Las assertions verifican importes y etiquetas de moneda observables, no detalles del ORM ni estructura interna de columnas.
- Recalculo independiente: el GL registra débito por 360 NIO en moneda base y débito equivalente por 10 USD en moneda de cuenta; la relación de los valores es `360 / 10 = 36 NIO/USD`. Por ello, la fila de la cuenta debe informar 10 USD, mientras el total del libro/KPI permanece 360 NIO. El handler también devuelve 10 USD. El código reportado lee el importe en moneda de cuenta ya persistido; no realiza conversión en estas consultas.
- Capacidad de detección: reemplacé temporalmente en cada lectura la expresión de importe de cuenta por débito menos crédito en moneda base. Dashboard y handler devolvieron 360 bajo etiqueta USD y cada prueba falló esperando 10. Restauré ambos archivos productivos byte por byte; `git diff --exit-code -- cacao_accounting` pasó.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, `git diff --check` y los relacionados pasan; Pylint no está instalado en `.venv`. Sin cambios a pruebas, producto, fixtures, workflows o coverage.
- Sin commit de prueba: el archivo estaba correctamente diseñado y se conservó.


### Revisión individual: `tests/test_bank_balance_summary_currency.py`

- Módulo: R2R/CTM, saldo final del reporte bancario en moneda de la cuenta; #1560.
- Dependencias: fixture contable aislada, libro primario, una cuenta bancaria USD y dos GLEntry persistidas; consulta real a `get_bank_balance_summary`.
- Resultado previo: 1 passed en 7.74 s. Resultado final, tras mutación restaurada: 1 passed en 8.19 s. Validación relacionada del saldo dashboard y saldo inicial de movimientos bancarios: 7 passed.
- Clasificación: KEEP sin cambios. El test no asume que el saldo bancario USD sea el saldo base NIO: comprueba la fila USD y su total de reporte mediante las cantidades ya persistidas en moneda de cuenta. La línea de revaluación con 0 USD no altera el nominal bancario.
- Recalculo independiente: depósitos/ajustes en moneda de cuenta suman 100 USD + 0 USD = 100 USD. En moneda base, las líneas son 3,600 NIO + 36 NIO; esa suma no se presenta como si fueran USD. Con el tipo disponible de 36.50 NIO/USD, forzar la conversión de los 3,636 NIO produciría aproximadamente 99.6164 USD, que no representa el saldo nominal de la cuenta y es el resultado que la mutación provocó. El escenario valida presentación del saldo en moneda de cuenta, no la contabilización del asiento de revaluación.
- Capacidad de detección: desactivé temporalmente la rama que usa los importes GL en moneda de cuenta y obligué a procesar solo débitos/créditos base con conversión; el test falló al recibir 99.61643736 USD en lugar de 100. Restauré `reportes/services.py` byte por byte y `git diff --exit-code -- cacao_accounting` pasó.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, `git diff --check` y los 7 tests relacionados pasan; Pylint no está instalado en `.venv`. Sin cambios de test, producto, fixtures compartidas, workflows o coverage.
- Sin commit de prueba: el contrato estaba correctamente protegido.


### Revisión individual: `tests/test_bank_difference_reconciliation_transition.py`

- Módulo: CTM, transición autorizada de `BankTransaction.is_reconciled` al ajustar una diferencia bancaria con controles internos activos.
- Dependencias: fixture SQLite contable aislada; persiste banco, cuenta, transacción y conciliación. Los colaboradores de diario, línea GL y partida se aíslan porque esta prueba se limita al permiso de transición; el estado de la transacción se verifica después de commit y recarga.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_bank_difference_reconciliation_transition.py -q` — 1 passed en 8.42 s. Resultado final: 1 passed en 8.49 s.
- Clasificación: REFACTOR el único caso. Retira el conteo de invocación a `_append_bank_difference_item`, que no demostraba la persistencia ni un resultado funcional. Conserva `INTERNAL_CONTROLS_ENFORCE=True`, la llamada al servicio de transición y la comprobación del estado reconciliado antes y después de persistir.
- Cálculos: no aplica al contrato de autorización; el importe de diferencia se mantiene en 2 para recorrer el servicio. La contabilización y asignación de la diferencia no son el objeto de esta prueba.
- Capacidad de detección: eliminé temporalmente el establecimiento del contexto autorizado en `bank_reconciliation_transition`; el `flush` falló con el error de dominio esperado y la prueba detectó la mutación. Código restaurado byte por byte; `git diff --exit-code -- cacao_accounting` pasó.
- Aislamiento y calidad: identificadores UUID y fixture aislada; el archivo pasa bajo xdist. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado en `.venv`.
- Sin cambios productivos, de fixtures compartidas, workflows o coverage. Commit de prueba: `d8e2248a` (`test: verify bank difference transition guard`).


### Revisión individual: `tests/test_bank_import_actor_1067.py`

- Módulo: CTM/importación bancaria, conservación del actor que originó el lote y autorización de conciliación automática.
- Dependencias: las pruebas de transferencia usan un reader controlado y capturan el contexto entregado al procesador; el caso de rechazo persiste cuenta, lote, regla y movimiento con SQLite aislado y ejecuta la conciliación automática real.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_bank_import_actor_1067.py -q` — 5 passed en 11.01 s. Resultado final: 4 passed en 11.40 s. Archivo relacionado con importación e identidad bancaria: 24 passed, 1 skipped en 13.60 s.
- Clasificación: MERGE los dos tamaños del test `build_document`, reducidos a dos filas en un escenario; esa operación no pasa por el umbral de worker. KEEP los tamaños 100 y 101 del test `ImportService.execute`, que sí prueban las rutas síncrona y asíncrona y verifican que cada una transmite el actor y el lote al procesador. REFACTOR el rechazo por actor revocado: ahora exige el mensaje exacto de falta de autorización y ausencia de `ReconciliationItem` para el movimiento; elimina el conteo global de conciliaciones y el mensaje meramente no vacío.
- Cálculos: el monto `1` de cada fila del adaptador es dato transportado, no cálculo. En el caso de rechazo, el depósito y candidato tienen 100 NIO; no se produce asignación porque la autorización del actor revocado falla antes de aplicar la conciliación. No hay conversión ni asiento.
- Capacidad de detección: al quitar el actor del documento generado, la prueba del adaptador falló con `KeyError`; al sustituir por `None` el `created_by` del contexto del worker, fallaron los dos escenarios 100/101. Ambas mutaciones se restauraron byte por byte y `git diff --exit-code -- cacao_accounting` pasó.
- Aislamiento y calidad: identificador de usuario de la fixture; base aislada; el worker se inicia en un thread real y se une con timeout determinista. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. No se modificó producto, fixture compartida, workflow o coverage.
- Commit de prueba: `3f5d2761` (`test: audit bank import actor contracts`).


### Revisión individual: `tests/test_bank_internal_transfer_batch_reconcile_1303.py`

- Módulo: CTM, conciliación de las piernas bancaria origen y destino de una transferencia interna contra el mismo pago.
- Dependencias: fixture contable aislada; inserta pago confirmado, cuentas NIO y movimientos bancarios reales; ejecuta `reconcile_bank_items` y consulta partidas persistidas. El actor se autentica en el contexto de solicitud.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_bank_internal_transfer_batch_reconcile_1303.py -q` — 2 passed en 9.01 s. Resultado final: 3 passed en 9.78 s. Grupo de conciliación multimoneda y duplicación de transferencias: 7 passed en 11.84 s.
- Clasificación: REFACTOR el caso de dos piernas en una solicitud para comprobar exactamente dos partidas, sus cuentas, fuentes, destino común, montos, moneda y dirección, además del estado conciliado y vínculo al pago de cada transacción. REFACTOR el sobrelímite para demostrar que dos retiros de 150 no se pueden asignar contra el saldo de 250 de una sola pierna; tras el rechazo y rollback, no aparece conciliación/partida y ambas transacciones siguen abiertas. ADD una conciliación de retiro por 250 seguida de conciliación de depósito por 250 en una solicitud distinta; ambas partidas persisten con cuenta/moneda/dirección correctas y referencias a conciliaciones distintas.
- Recalculo independiente: el pago interno registra 250 NIO de salida y 250 NIO de entrada, cada uno asociado a su propia cuenta bancaria; los dos importes no se suman como un único saldo asignable porque son piernas distintas. El límite del retiro es 250 NIO; las asignaciones 150+150=300 NIO lo exceden en 50 NIO y deben rechazarse. La secuencia válida asigna 250 NIO al retiro y 250 NIO al depósito, sin conversión (tasa 1 y moneda NIO en ambos lados).
- Capacidad de detección: omití temporalmente el `bank_account_id` del cálculo de asignaciones previas al destino; el segundo request falló al encontrar saldo de destino agotado, y el test detectó la mezcla de piernas. Restauré `reconciliation_service.py` byte por byte; `git diff --exit-code -- cacao_accounting` pasó.
- Aislamiento y calidad: UUID para cuentas y claves de movimiento; transacciones independientes por fixture; xdist pasa. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. No se modificó producto, fixture compartida, workflow o coverage.
- Commit de prueba: `69407375` (`test: verify transfer reconciliation legs`).


### Revisión individual: `tests/test_bank_list_empty_state.py`

- Módulo: CTM/UI, lista de bancos filtrada sin coincidencias.
- Dependencias: cliente HTTP autenticado; consulta real a `/cash_management/bank/list?search=no-existe`, servicio de paginación y template reales. Se retiró la fixture `app` redundante porque `authenticated_client` ya depende de ella.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_bank_list_empty_state.py -q` — 1 passed en 8.30 s. Resultado final: 1 passed en 8.72 s.
- Clasificación: REFACTOR el único caso: exige HTTP 200 y conserva las assertions sobre el mensaje localizado de lista vacía y la ausencia de “Página 1 de 0”.
- Cálculos: no aplica.
- Capacidad de detección: cambié temporalmente la condición de template que oculta el número de página cuando el total es cero; la prueba detectó “Página 1 de 0”. Restauré `macros.html` byte por byte y `git diff --exit-code -- cacao_accounting` pasó.
- Paralelismo y calidad: request aislado con identidad de usuario fixture; xdist pasa. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. No hubo cambios de producto, fixtures compartidas, workflows o coverage.
- Commit de prueba: `27bbbe92` (`test: verify empty bank list contract`).


### Revisión individual: `tests/test_bank_matching_real_candidates.py`

- Módulo: CTM, candidatos reales de conciliación automática por tolerancia, saldo pendiente y alcance de reglas; #1644/#1721.
- Dependencias: `entorno_contable_aislado`, contexto de solicitud y usuario autenticado; crea transacciones, pagos, reglas y partidas reales en SQLite. Solo el caso de cambio del monto entre evaluaciones intercepta el buscador para ejecutar primero el buscador real y modificar de forma determinista el saldo del pago antes de la siguiente regla.
- Resultado previo: 11 passed en 13.56 s. Resultado final: `.venv/bin/python -m pytest -n auto tests/test_bank_matching_real_candidates.py -q` — 10 passed en 12.92 s. Archivos relacionados de matching, cuenta, tolerancia y ambigüedad: 38 passed en 19.65 s.
- Clasificación individual: KEEP `test_reglas_reales_obtienen_mismo_importe_y_concilian` (dos reglas reales evalúan el mismo pago con monto 100; gana la prioridad declarada y se observa la partida/auditoría); MERGE `test_importes_distintos_para_mismo_destino_son_ambiguos` (construía un segundo candidato sintético y llamaba el acumulador privado), absorbida por el flujo real integrado descrito abajo; KEEP `test_destinos_reales_distintos_quedan_ambiguos` (dos pagos elegibles reales); KEEP `test_saldo_cambiado_rechaza_candidato_obsoleto` (el destino se consume antes de aplicar el candidato obsoleto); KEEP `test_reglas_reales_con_exactos_disjuntos_quedan_ambiguos` (las dos reglas reales encuentran pagos exactos distintos); KEEP `test_asignacion_real_no_crea_segundo_exacto_para_mismo_destino` (consumo parcial y remanente real); REFACTOR `test_cambio_de_importe_entre_reglas_no_concilia_mismo_destino` para ejercitar el servicio con lecturas reales del mismo pago antes/después del cambio; REFACTOR los tres parámetros de `test_reglas_fuera_de_alcance_no_habilitan_matching_automatico` para modificar únicamente las reglas sembradas por el caso y verificar ausencia de partidas/vínculos; KEEP `test_movimiento_parcialmente_conciliado_limita_el_candidato_al_saldo`.
- Cálculos independientes: con depósito 100 NIO y pago recibido por 102 NIO, el monto candidateable es `min(100, 102) = 100`; diferencia 2 es exacta solo para tolerancia inclusiva ≥2. En el flujo de dos reglas, el pago cambia de 102 a 98 entre lecturas, por lo que los montos candidateables reales son `min(100,102)=100` y `min(100,98)=98`; ambas diferencias son 2 y caben en tolerancia 2, pero no son el mismo importe y el movimiento queda ambiguo/sin partidas. Para reglas disjuntas, regla de día exacto/tolerancia 5 selecciona el pago 102 del 15-may (diferencia 2); regla de ventana 5/tolerancia 0 selecciona el pago 100 del 18-may (tres días, diferencia 0); son destinos distintos y no debe elegirse uno por score. Si una asignación previa consume 40 de 102, el pendiente destino es 62 y un candidato anterior de 100 excede el saldo actual; la búsqueda posterior ofrece `min(100,62)=62`, estado partial. Con 60 ya conciliados de una transacción bancaria de 100, el saldo de origen es 40 y el candidato queda limitado a 40 frente al pago de 102.
- Capacidad de detección: al quitar el rechazo cuando el mismo destino presenta importes distintos, el servicio intentó aplicar 100 contra un pendiente actualizado de 98 y el test falló. Al omitir la guarda `len(seen_candidates) > 1`, la conciliación eligió un pago arbitrario con `reconciled=True` y la prueba de destinos disjuntos falló. Restauré `statement_service.py` byte por byte y `git diff --exit-code -- cacao_accounting` pasó.
- Aislamiento y calidad: ids UUID para datos financieros; reglas fuera de alcance se alteran con filtros de compañía/cuenta y cada rechazo afirma que no se registran partidas ni vínculos; xdist pasa. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. Sin cambios productivos, fixtures compartidas, workflows o coverage.
- Commit de prueba: `7fac2db8` (`test: audit real bank matching candidates`).


### Revisión individual: `tests/test_bank_matching_rule_account_scope.py`

- Módulo: CTM, ejecución manual y de servicio de reglas de matching limitadas a una cuenta bancaria o a toda la compañía (#1261).
- Dependencias: fixture propia con SQLite `:memory:` por caso; compañías Alpha/Beta, tres cuentas y dos reglas; ahora agrega transacción y pago recibido por 50 NIO en cada cuenta Alpha. El teardown elimina la sesión y dispone el engine; el endpoint manual usa un cliente autenticado aislado.
- Resultado previo: 6 passed en 9.92 s. Resultado final: 6 passed en 11.37 s. Con candidatos reales, tolerancias y scope relacionados: 35 passed en 17.22 s.
- Clasificación: REFACTOR `test_service_rejects_rule_scoped_to_another_account` para comprobar el mensaje de dominio específico; REFACTOR `test_service_allows_rule_scope_and_company_wide_rule` para exigir los candidatos exactos, el movimiento correcto y su saldo/estado, no solo el ID de regla; KEEP `test_manual_execution_rejects_another_account`, que comprueba el error visible y que la ruta no informa movimientos evaluados; KEEP los dos parámetros de `test_manual_execution_rejects_invalid_dates`; REFACTOR `test_service_rejects_account_from_another_company` para exigir el error de compañía específico.
- Recalculo independiente: dos depósitos de 50 NIO, cada uno en fecha 2026-05-15, tienen un pago aprobado por 50 NIO de recepción asociado a la misma cuenta; fecha y moneda coinciden y tolerancia monetaria es cero, por lo que el candidato esperado en cada cuenta es exactamente 50 NIO con estado exact. La regla ligada a Cuenta A no devuelve el movimiento de Cuenta B; la regla sin cuenta sí evalúa el movimiento de B dentro de Alpha. Beta no pertenece a Alpha.
- Capacidad de detección: omití temporalmente la guarda de coincidencia entre `rule.bank_account_id` y la cuenta solicitada; el servicio no lanzó el error y la prueba falló. Restauré `statement_service.py` byte por byte y `git diff --exit-code -- cacao_accounting` pasó.
- Aislamiento y calidad: base en memoria recreada por fixture; códigos fiscales, usuario y claves de IDs con sufijo único; el test usa pytest-xdist. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. Sin cambios de producto, fixtures compartidas, workflows o coverage.
- Commit de prueba: `4ff6abf7` (`test: verify bank matching account scope`).


### Revisión individual: `tests/test_bank_matching_rule_days_tolerance_1832.py`

- Módulo: CTM, tolerancias de matching usadas para producir candidatos bancarios (#1832).
- Dependencias: fixture contable SQLite aislada; crea cuenta y transacción bancaria, pagos confirmados y reglas persistidas; llama `find_bank_reconciliation_candidates` sin valores explícitos. El comportamiento cubierto es la sugerencia observada por los consumidores, no la tupla de un resolvedor privado.
- Resultado previo: 4 passed en 10.38 s. Resultado final: `.venv/bin/python -m pytest -n auto tests/test_bank_matching_rule_days_tolerance_1832.py -q` — 4 passed en 9.85 s. Con account scope, validaciones de tolerancia y candidatos reales: 35 passed en 17.41 s.
- Clasificación: REFACTOR los cuatro casos. `test_la_regla_de_un_dia_goberna_la_ventana` ahora demuestra que un pago a dos días no aparece bajo una regla de un día; `test_sin_reglas_se_conserva_el_fallback_de_siete_dias` demuestra candidato exacto al séptimo día; `test_varias_reglas_toman_la_ventana_mayor_entre_ellas` demuestra candidato a dos días con máximo de 3 días/4 NIO; `test_las_reglas_inactivas_o_de_otra_cuenta_no_aplican` confirma que la regla inactiva de la cuenta, activa de otra cuenta y activa de otra compañía no sustituyen el fallback.
- Recalculo independiente: movimientos de 100 NIO y pagos de 100, 104 o 105 NIO en moneda NIO. Con pago de 105, la diferencia `105−100=5` cabe en tolerancia 5 pero la fecha `17−15=2 días` rebasa una ventana de 1, por tanto no hay candidato. Sin regla, el pago de 100 del 22-may está exactamente a 7 días del movimiento del 15-may e inclusivamente dentro del fallback; importe y fecha coinciden, por lo que el candidato es 100 exacto. Para múltiples reglas, máximos independientes son 3 días y 4 NIO; el pago de 104 del 17-may tiene diferencia 4 y distancia 2 días, resultando candidato de `min(100,104)=100` exacto. En el último caso, las reglas activas fuera de cuenta/compañía y la inactiva no aplican; el fallback de 7 días incluye el pago de 100 a cinco días.
- Capacidad de detección: forcé temporalmente el valor inicial de la ventana a 7; el caso de regla de un día encontró el pago a dos días y falló. Restauré `reconciliation_service.py` byte por byte y `git diff --exit-code -- cacao_accounting` pasó.
- Paralelismo y calidad: fixture recreada por caso; entidades, cuentas y movimientos con IDs/sufijos únicos; xdist pasa. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. Sin cambios de producto, fixture compartida, workflows o coverage.
- Commit de prueba: `53f6c276` (`test: verify bank matching date windows`).


### Revisión individual: `tests/test_bank_matching_rule_tolerances.py`

- Módulo: CTM, validación de tolerancias de reglas de matching al crearlas y al buscar candidatos (#1688).
- Dependencias: fixture cloud SQLite en memoria con compañía/administrador autenticado, cuenta NIO y transacción de depósito 100 NIO. Las reglas persistidas y el servicio público `find_bank_reconciliation_candidates` son reales; el teardown elimina sesión y engine.
- Resultado previo: 15 passed en 9.66 s. Resultado final: 15 passed en 11.49 s. Con reglas de ventana, account scope y candidatos reales: 35 passed en 18.10 s.
- Clasificación: REFACTOR los cinco parámetros HTTP de creación para exigir respuesta de validación exacta y ausencia de regla persistida; los tres casos de regla heredada inválida y los seis argumentos explícitos inválidos/de fuera de rango ahora atraviesan la búsqueda pública y la comprobación de dominio; el control positivo sustituye la llamada al validador privado por un candidato real cuyo importe/fecha caen en los límites aceptados. Se conservan 15 casos (5 entradas de formulario, 3 reglas persistidas inválidas, 3 argumentos explícitos inválidos, 3 rangos no representables y 1 caso válido).
- Cálculo independiente: el movimiento es 100 NIO; el pago confirmado es 110.5000 NIO, con fecha exactamente 30 días después. Con tolerancia monetaria 10.5000 y ventana 30, la diferencia `110.5000−100=10.5000` y el día 30 están en el límite inclusivo; el candidato ofrecido es `min(100,110.5000)=100` NIO con estado exact. Los valores fuera de rango exceden el límite documentado `days≤3660` o `amount≤9999999999999999.9999`; valores negativos/no finitos no definen tolerancias válidas.
- Capacidad de detección: desactivé temporalmente la guarda de días negativos en `_candidate_tolerances`; el test público con `days_tolerance=-1` dejó de lanzar el error esperado y falló. Restauré `reconciliation_service.py` byte por byte y `git diff --exit-code -- cacao_accounting` pasó.
- Aislamiento y calidad: app/base SQLite en memoria por caso; IDs y nombres únicos; las búsquedas no persisten asignaciones. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. Sin cambios de producto, fixtures compartidas, workflows o coverage.
- Commit de prueba: `e374e4d0` (`test: verify bank matching tolerance boundaries`).


### Revisión individual: `tests/test_bank_movement_opening_balance.py`

- Módulo: R2R/CTM, detalle de movimientos bancarios y saldo de apertura previo al período (#1589).
- Dependencias: fixture SQLite `StaticPool` aislada por prueba; crea compañías y cuentas NIO/USD, importa depósitos mediante `BankStatementAdapter` real y consulta `get_bank_movement_detail` con filtros de período. No comparte archivos ni servicios externos.
- Resultado previo: 5 passed en 10.10 s. Resultado final: 5 passed; con pruebas de saldo de cuenta bancaria y resumen: 8 passed en 10.47 s.
- Clasificación: KEEP los cinco escenarios sin cambios. `test_saldo_inicial_incluye_movimientos_anteriores` verifica el movimiento previo de diciembre y el ingreso de enero; `test_saldo_inicial_es_cero_si_no_hay_movimientos_previos` asegura cero antes del primer asiento; `test_saldo_inicial_multimoneda_por_cuenta` protege aperturas y corrientes separadas NIO/USD; `test_saldo_inicial_excluye_el_mismo_dia_del_corte` conserva el límite inclusivo de inicio; `test_apertura_de_una_moneda_se_conserva_con_movimientos_multimoneda` asegura que la apertura NIO no se convierta ni se desplace al saldo USD.
- Recalculo independiente: escenario NIO: apertura 100 del 31-dic + depósito 20 del 2-ene = saldo 120 NIO. Antes del primer movimiento, apertura/saldo 0. Si el rango empieza el 31-dic, el depósito 100 pertenece al rango y no a apertura; saldos acumulados 100 y 120. Escenario multimoneda: aperturas NIO 100 y USD 50, movimientos NIO +20 y USD +10; finales NIO 120 y USD 60. En el caso de cruce, apertura NIO 100/NIO final120 y USD sin movimiento previo: apertura USD0 y depósito en período USD10; no se compensa ni convierte entre monedas.
- Capacidad de detección: cambié temporalmente el límite previo a `date_from` inclusive; el reporte duplicó el depósito de 100 (saldo 200 en vez de 100) en la fila del día inicial y falló. Restauré `reportes/services.py` byte por byte y `git diff --exit-code -- cacao_accounting` pasó.
- Aislamiento y calidad: nueva aplicación SQLite por fixture; IDs distintos por instancia, el teardown remueve sesión y dispone engine; xdist pasa. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. Sin cambios de prueba, producto, fixture compartida, workflow o coverage. No se crea commit de prueba porque no hubo cambios al archivo.


### Revisión individual: `tests/test_bank_note_gl_account_validation.py`

- Módulo: CTM/contabilidad, creación y envío de notas de débito bancarias usando cuentas GL operativas (#2180).
- Dependencias: `entorno_contable` aislado y usuario admin; rutas HTTP reales de alta y envío; cuentas GL, cuenta bancaria, borrador PaymentEntry y registros GL persistidos. El caso de fallback restaura el default de compañía en `finally`, incluso si una assertion falla.
- Resultado previo: 6 passed en 12.79 s. Resultado final en el grupo de notas/pagos y validación de cuenta bancaria: 26 passed en 16.45 s.
- Clasificación: KEEP los tres parámetros de cuenta explícita inactiva, deshabilitada y agrupadora (mensaje exacto, sin nuevo PaymentEntry ni GLEntry); KEEP el alta positiva (nota guardada como borrador y sin asiento); KEEP el envío de borrador cuya cuenta se inactiva después de crearlo (error, docstatus permanece draft y no se agrega GL); REFACTOR el rechazo al default de gasto agrupador para comprobar el mensaje de dominio exacto de fallback, `La cuenta contable debe estar activa, habilitada y ser una cuenta hoja.`, en lugar de un fragmento común con validación explícita. El borrador permanece draft, no se genera GL y se restaura el default original.
- Cálculos: no hay cálculo financiero probado; las notas usan 10 NIO como dato de persistencia y los casos de rechazo/draft no contabilizan importe.
- Capacidad de detección: desactivé temporalmente la guarda de cuentas no operativas en `_validate_payment_gl_accounts`; el POST de una cuenta agrupadora aceptó el borrador (HTTP 302 en vez del rechazo) y el test falló. Restauré `services.py` byte por byte y `git diff --exit-code -- cacao_accounting` pasó.
- Aislamiento y calidad: sufijos UUID para cuenta bancaria/GL; `entorno_contable` por caso; cleanup del default protegido por `finally`; xdist pasa. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. Sin cambios de producto, fixtures compartidas, workflows o coverage.
- Commit de prueba: `e9d7d5db` (`test: verify fallback bank account validation`).


### Revisión individual: `tests/test_bank_numbering_conflict_feedback.py`

- Módulo: CTM/UI, conflicto de concurrencia al guardar numeración bancaria y manejo seguro de respuestas (#2282; relacionado con #2084).
- Dependencias: app SQLite en memoria por caso, autenticación y CSRF reales; el test de ruta sustituye únicamente el guardado para reproducir `IntegrityError`. Para el comportamiento de navegador, extrae el componente Alpine del HTML renderizado y lo ejecuta con Node y un `fetch` controlado; `tmp_path` separa script/controlador/datos por caso.
- Resultado previo: 12 passed, 12 advertencias JWT de clave HMAC corta, en 16.23 s. Resultado final individual: 12 passed y las mismas 12 advertencias en 18.55 s. Archivos de CSRF, referencias inactivas y serie de pagos relacionados: 35 passed, 21 advertencias.
- Clasificación: KEEP `test_conflicto_409_incluye_instruccion_traducible` (respuesta HTTP 409 y esquema/mensaje exactos); KEEP `test_plantilla_muestra_mensaje_como_texto_y_ofrece_recuperacion` (x-text, estado de conflicto, recargar/reintentar, protección CSRF y ausencia de inserción HTML/alert); KEEP los ocho parámetros de respuestas adversas (conflicto JSON, 400, 500, HTML, payload potencialmente hostil, JSON inválido, mensaje ausente y red caída), que mantienen edición/dato local, muestran mensaje esperado y solo envían POST con token; KEEP éxito (cierra edición con confirmación) y recarga explícita (solo la acción solicitada llama reload y no envía fetch).
- Cálculos: no aplica.
- Capacidad de detección: forcé temporalmente `conflict=false` aun para HTTP 409; cuatro variantes 409 dejaron de mostrar el mensaje/estado esperado y fallaron. Restauré `banco_cuenta.html` byte por byte; `git diff --exit-code -- cacao_accounting` pasó. La selección de mutación inicial no encontró IDs por `-k` y no ejecutó pruebas; no se cuenta como evidencia.
- Determinismo/paralelismo: cada test crea su app/DB, `tmp_path` es único, `setTimeout` se controla sin sleeps y `fetch` usa respuestas declaradas por caso; xdist pasa. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. Las 12 advertencias JWT ya se producen en la línea base de este archivo. Sin cambios de prueba/producto/fixture compartida/workflow/coverage; no se crea commit de prueba.


### Revisión individual: `tests/test_bank_numbering_csrf.py`

- Módulo: CTM/RBAC, persistencia de configuración de numeración bancaria, protección CSRF, validación de referencias, atomicidad, permisos de edición y unicidad por cuenta/tipo.
- Dependencias: cada caso crea aplicación y SQLite `:memory:` aisladas; autenticación/CSRF y rutas HTTP reales, referencias de numeración persistidas, `assign_document_identifier` para verificar que una referencia que se desactiva no consume secuencia ni altera el pago. El conflicto concurrente inyecta `IntegrityError` en el guardado para verificar el contrato HTTP 409; el caso marcado `database` prueba la unicidad real del motor configurado.
- Resultado previo: 11 passed, 9 advertencias JWT de clave HMAC corta, en 17.22 s. Resultado final: 11 passed, 9 advertencias, en 15.88 s. Grupo de conflicto, referencias inactivas y numeración de pagos: 24 passed, 12 advertencias.
- Clasificación: REFACTOR el caso positivo para nombrar con precisión que el cliente envía el token renderizado; REFACTOR los cuatro casos de referencia inactiva/incompatible para exigir el JSON y mensaje de error del endpoint; REFACTOR el orden de ambos lotes para que la entrada válida preceda a la inválida y se pruebe rollback real de una potencial persistencia parcial; REFACTOR el test de unicidad para comprobar `IntegrityError` y que queda una sola fila, sin acoplarse al nombre físico de la restricción. KEEP el rechazo sin CSRF, las dos referencias desactivadas durante asignación (incluyen ausencia de numeración parcial, consumo de secuencia y log), el conflicto HTTP 409 y el acceso de solo lectura (UI sin edición, POST 403 y ninguna configuración).
- Cálculos: no hay cálculo contable/financiero. El pago borrador usa 1 NIO y exchange rate 1 solo como documento elegible; las dos pruebas de referencia inactiva comprueban que el número interno/externo, secuencia, `last_used` y logs no cambian.
- Capacidad de detección: una mutación temporal que guardaba y confirmaba cada configuración válida antes de validar la siguiente hizo fallar los cuatro parámetros de atomicidad por dejar una fila guardada. Otra mutación que quitó el encabezado `X-CSRFToken` hizo fallar el caso positivo al no encontrar el token renderizado. Ambas restauradas; `git diff --exit-code -- cacao_accounting` confirmó que no queda modificación productiva.
- Determinismo/paralelismo: apps y DB en memoria se crean por caso; el caso de restricción genera IDs/nombres UUID y limpia registros en `finally`. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. Advertencias JWT presentes también antes del cambio. Sin cambios en fixtures compartidas, workflows o política de coverage.
- Commit de prueba: `a8989dd2` (`test: audit bank numbering CSRF contracts`).


### Revisión individual: `tests/test_bank_numbering_inactive_references.py`

- Módulo: CTM, chequera predeterminada seleccionada al crear una cuenta bancaria; revalidación de vigencia y compañía frente a cambios entre la validación del formulario y el guardado.
- Dependencias: `app`, `entorno_contable` y `authenticated_client`; POST real de `/cash_management/bank-account/new`; fixture crea banco activo, chequera vigente y, para alcance de compañía, una entidad extranjera. `monkeypatch` solo inserta la transición concurrente inmediatamente después de validar el formulario. La DB SQLite aislada del worker se restaura por prueba.
- Resultado previo: 3 passed en 10.82 s (prueba anterior, llamada directa al helper). Resultado final: 3 passed en 10.65 s. Con validación de referencias de cuenta, formulario, CSRF, y serie de pago: 51 passed, 9 advertencias JWT.
- Clasificación: REFACTOR los tres casos que llamaban directamente `_validate_checkbook_default`. Dos recorren el alta de cuenta y simulan que una chequera seleccionable se desactiva o cambia a otra compañía tras la validación WTForms; cada POST debe mostrar el error de dominio y dejar cero `BankAccount`. El positivo crea la cuenta y verifica el `default_external_counter_id` persistido.
- Cálculos: no aplica.
- Capacidad de detección: retirar temporalmente la validación de `is_active` hizo que el POST creara la cuenta y devolviera 302, fallando el caso de inactivación. Retirar la validación de compañía produjo el mismo fallo en el caso de aislamiento. Las dos mutaciones se restauraron; `git diff --exit-code -- cacao_accounting` pasó.
- Determinismo y calidad: datos con sufijo UUID; cambios mutados quedan dentro de la base restaurada del caso. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. Sin cambios en producto, factories/fixtures compartidas, workflows ni coverage.
- Commit de prueba: `6982de51` (`test: verify bank checkbook defaults end to end`).


### Revisión individual: `tests/test_bank_payment_naming_series_1808.py`

- Módulo: CTM, numeración bancaria diferenciada para pagos, cobros, transferencias y notas; asociación de configuración por cuenta/tipo y filtros de secuencia en los formularios.
- Dependencias: app/base SQLite aislada por test; `BankAccount`, series, secuencias y mapas reales; resolución bancaria seguida de `assign_document_identifier`; GET autenticados de formularios. No hay mocks ni datos compartidos.
- Resultado previo: 9 passed en 13.90 s. Resultado final individual: 9 passed en 13.62 s. Grupo con configuración CSRF, referencias y formularios de cuentas bancarias: 51 passed en 28.54 s.
- Clasificación: REFACTOR los cinco parámetros (pay, receive, internal_transfer, debit_note, credit_note) para verificar el documento numerado completo ante un default legado incompatible, ante una configuración que también apunta al legado y ante una configuración específica válida. Se agrega una serie competidora compatible, una secuencia fallback explícita y la selección se contrasta contra el ID persistido y el identificador exacto `BANK_<TYPE>-00001`; la salida no depende de una única serie elegible por defecto. KEEP los tres filtros de los formularios de notas/transferencia y el selector pago/cobro dinámico: comprueban el filtro `entity_type` que comunica la UI con el contrato de búsqueda de series.
- Cálculos: no hay importes ni cálculos financieros; el número esperado es prefijo configurado más consecutivo inicial 1 con padding 5 (`00001`).
- Capacidad de detección: retiré temporalmente la guarda que descarta defaults `payment_entry` para un tipo bancario; los cinco flujos fallaron al intentar asignar una serie de tipo de documento incompatible. Restauré `services.py`; `git diff --exit-code -- cacao_accounting` pasó.
- Determinismo y calidad: datos con sufijo UUID; secuencias separadas para la serie explícita y el fallback; fixture de app/base aislada y paralelismo xdist. Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint no está instalado. Sin cambios al producto, fixtures compartidas, workflows o coverage.
- Commit de prueba: `369031b7` (`test: verify bank payment series selection`).


### Revisión individual: `tests/test_bank_reconciliation_company.py`

- Módulo: CTM/RBAC, selector multiempresa de conciliación, flujo bancario de asignación y aislamiento entre compañías.
- Dependencias: `app` SQLite aislada por worker, `authenticated_client`, entidad Alpha, libro y acceso admin temporal asegurados por fixture; rutas GET/POST reales, transacciones bancarias y pagos persistidos. El teardown retira items/reconciliación y dependencias en orden FK; la fixture restaura acceso/libro si fueron añadidos por el test.
- Resultado previo: 5 passed en 10.09 s. Resultado final individual: 7 passed en 9.83 s. Grupo con conciliación multimoneda, reversión interperíodo, tipo de reporte, movimiento positivo y ownership de cuenta: 27 passed en 12.82 s.
- Clasificación: KEEP los dos casos de UI del selector multiempresa (sin compañía seleccionada no se habilita el POST; con cacao elegido se conserva el campo y se habilita la acción), KEEP el acceso GET denegado a usuario de otra compañía, REFACTOR el flujo positivo para verificar compañía/fecha del encabezado persistido además del target, importe, redirección y estado reconciliado. ADD: el panel de cacao omite el ID del movimiento bancario alpha; y un POST para conciliar un movimiento/pago real de alpha declarando cacao es rechazado con HTTP 403, conserva transacción sin conciliar ni vínculo al pago y no crea item/reconciliación.
- Recalculo independiente: el flujo positivo usa depósito bancario 100 NIO, pago recibido aprobado 100 NIO, asignación 100 NIO y diferencia 0; el asiento de conciliación queda en cacao con fecha 2026-05-15. El caso transfronterizo usa importe 25 NIO en el movimiento y pago alpha, pero solicita cacao; la empresa asociada al origen no coincide con la solicitada, por lo que la operación debe rechazarse y los saldos/estados permanecen sin cambios.
- Capacidad de detección: quité temporalmente el filtro `BankAccount.company == company` del listado; el ID alpha apareció al seleccionar cacao y el test falló. Quité la guarda de comparación compañía/transacción en la ruta POST; el endpoint devolvió 400 en lugar del 403 contractual y el test falló; la protección de compañía de `reconcile_bank_items` aún evitó la mutación persistente. Restauré `routes.py` byte por byte y `git diff --exit-code -- cacao_accounting` pasó.
- Determinismo y calidad: sufijos UUID, fechas/importes fijos, xdist con base restaurada por worker y fixture temporal para acceso/libro adicional. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. Sin cambios al producto, fixtures compartidas, workflows ni coverage.
- Commit de prueba: `2704b980` (`test: verify bank reconciliation company scope`).


### Revisión individual: `tests/test_bank_reconciliation_internal_transfer_multicurrency.py`

- Módulo: CTM/multimoneda, selección y conciliación de las piernas bancaria de origen USD y destino EUR de una transferencia interna.
- Dependencias: `entorno_contable_aislado`, cuentas USD/EUR, transacción bancaria de extracto, transferencia aprobada y servicio de candidatos/conciliación real. El helper de test autentica al usuario de seed en un request context y aplica el `BankReconciliationRequest` público; no mockea cálculos.
- Resultado previo: 3 passed en 8.48 s. Resultado final: 3 passed en 9.49 s. Grupo con transferencia bilateral, aislamiento de compañía y matching real: 23 passed en 14.52 s.
- Clasificación: KEEP la búsqueda pública de candidato para la pata receptora (91.50). REFACTOR la validación manual que antes llamaba `_target_payment_amount` y `_candidate_payment_amount`: ahora concilia de verdad la pata EUR y comprueba item persistido, moneda EUR, dirección deposit y estado. REFACTOR la prueba de origen: elimina el helper privado y valida candidato USD100 y una conciliación persistida USD/withdrawal por 100.
- Recalculo independiente: la transferencia suministra 100 USD en la pierna origen y 91.50 EUR en la pierna destino. Son importes de extracto/leg distintos y cada uno se asigna contra su valor en la moneda de su cuenta; no se suman ni comparan entre sí. `exchange_rate=36` expresa 100×36=3,600 NIO para la base de la pierna USD, pero esta suite no valida el total funcional; la pierna receptora tiene `base_received_amount=None` y no incluye una tasa EUR/NIO, por lo que no se infiere ni afirma una conversión EUR a NIO.
- Capacidad de detección: mutar la moneda de la pierna destino a la moneda de encabezado USD hizo que la conciliación manual EUR fallara por incompatibilidad. Cambiar la lectura de la pierna origen de `paid_amount` a `received_amount` produjo un candidato de 91.50 en vez de 100 USD y falló. Restauré `reconciliation_service.py` byte por byte; `git diff --exit-code -- cacao_accounting` pasó.
- Aislamiento y calidad: cada escenario crea app/base aislada, usa fecha fija y valores exactos Decimal; sin archivos ni puertos compartidos. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. Sin cambios en producto, fixtures compartidas, workflows o coverage.
- Commit de prueba: `67782b94` (`test: verify transfer reconciliation currency legs`).


### Revisión individual: `tests/test_bank_reconciliation_interperiod_reversal_1502.py`

- Módulo: CTM/R2R, candidatas de conciliación para contrapartidas de reversión interperíodo y anulaciones del mismo período.
- Dependencias: fixture `entorno_contable_aislado`; período, banco, cuenta, movimiento y asientos GL reales en SQLite aislada; búsqueda pública `find_bank_reconciliation_candidates`. IDs únicos y fechas fijas; xdist usa el aislamiento existente.
- Resultado previo: 1 passed (9.04 s). Resultado final individual: 1 passed (10.15 s); grupo relacionado con reversión GL, tipo de reporte, aislamiento de compañía y matching real: 23 passed (16.78 s).
- Clasificación: REFACTOR el único caso: eliminó llamadas directas al helper privado de elegibilidad y ahora verifica la salida observable del buscador de candidatas. Mantiene el contraste de reversa interperíodo incluida, asiento original excluido por dirección y anulación del mismo período excluida.
- Recalculo independiente: movimiento de retiro y reversa acreditada son ambos 100 NIO en fecha 2026-10-20; deben empatar en importe/dirección/fecha exactos. La reversa interperíodo afecta el período vigente y puede conciliarse. La reversa del mismo período también coincide en fecha, importe y dirección, pero representa la contrapartida técnica de efecto cero de la anulación y debe excluirse. El original debitado no representa el retiro. El candidato observado es 100.0000 NIO, fecha 2026-10-20, estado `exact`.
- Capacidad de detección: al inicio, la reversa same-period estaba fuera de la tolerancia de fecha, así que una mutación que permitía todas las anulaciones sobrevivió. Se acercó el par same-period a 2026-10-19/20 dentro del mismo período contable, preservando que la candidata compite por la misma fecha/importe/dirección. Repetir la mutación hizo fallar la prueba porque incluyó la línea same-period. Mutación restaurada; `git diff --exit-code -- cacao_accounting` pasó.
- Determinismo y calidad: sin mocks. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. Sin cambios a producto, fixtures compartidas, workflows o política de coverage.
- Commit de prueba: `c1a864ec` (`test: verify interperiod reversal candidates`).


### Revisión individual: `tests/test_bank_reconciliation_report_type_1252.py`

- Módulo: R2R/CTM, contrato del reporte para separar conciliaciones bancarias de conciliaciones AR/AP.
- Dependencias: aplicación Flask y SQLite `:memory:` exclusiva del caso; dos encabezados de conciliación y dos items persistidos, uno bank por 100 NIO y uno AR por 40 NIO; llamada al servicio público `get_reconciliation_report`.
- Resultado previo: 1 passed. Resultado final individual: 1 passed; grupo con aislamiento de diagnósticos multiempresa: 2 passed (8.00 s).
- Clasificación: KEEP el único caso. Protege filas y total bancario frente a una fila AR válida en la misma compañía y fecha. Verifica que el único tipo de conciliación no diagnóstica es `bank`, el importe visible es 100 y el total agregado es 100.
- Recalculo independiente: el conjunto contiene allocations bancarios 100 NIO y AR 40 NIO; el subtotal del reporte bancario es 100 NIO. Si se mezclaran AR/AP, la fila AR sería visible y un total general sería 140, ambos incumplen el contrato bancario.
- Capacidad de detección: retirar temporalmente el filtro de `Reconciliation.recon_type == "bank"` hizo aparecer la fila AR junto a la bancaria y falló la assertion de tipos. Código productivo restaurado y `git diff --exit-code -- cacao_accounting` pasó.
- Determinismo y calidad: DB efímera por ejecución, fecha/moneda/importes deterministas, sin mocks. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. Sin modificaciones al archivo, producto, fixtures comunes, workflows o coverage; por ello no se creó commit vacío.


### Revisión individual: `tests/test_bank_selector_clear_sync.py`

- Módulo: CTM/UI, sincronización observable del Smart Select bancario con moneda, cuenta, tipo de cambio y campos derivados de caja chica, notas y transferencias.
- Dependencias: rutas Flask autenticadas y HTML realmente renderizado para gasto/vale de caja chica, nota bancaria y transferencia. `HTMLParser` inspecciona configuraciones `x-data` completas y se decodifican entidades HTML como en el navegador. No mocks; DB por worker aislada.
- Resultado previo: 7 passed (9.60 s). Resultado final individual: 6 passed (9.18 s). Relacionados con item tracking y limpieza de templates recurrentes: 11 passed (10.06 s).
- Clasificación: REMOVE la única prueba que leía `transaction_form_macros.html` y verificaba que el parámetro `on_clear` y su interpolación existieran textualmente; es una inspección estructural. Sus efectos contractuales permanecen cubiertos al renderizar formularios y comprobar callback, selector y campos sincronizados. KEEP los seis casos de rutas para caja chica/nota/transferencia, incluido parseo de atributos completos y filtrado por compañía; protegen el HTML de integración que recibe Alpine.
- Cálculos: no aplica. Se comprueban restauraciones UI explícitas (`step=0.01`, monedas vacías/restauradas y tasa reiniciada a 1), no aritmética financiera.
- Capacidad de detección: hacer que la macro emitiera siempre `onClear: null` causó fallas en gasto, vale y transferencia. Mutación restaurada y `git diff --exit-code -- cacao_accounting` pasó.
- Determinismo y calidad: handlers estáticos y fechas/datos seed; no comparten estado mutable entre pruebas. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. Riesgo residual: el servidor de pruebas valida el markup/callback renderizado, pero no ejecuta eventos en un navegador real. Sin cambios a producto, fixtures compartidas, workflows o coverage.
- Commit de prueba: `35aafc57` (`test: simplify bank selector clear contracts`).


### Revisión individual: `tests/test_bank_statement_adapter_fingerprint.py`

- Módulo: Importaciones/CTM, identidad estable por archivo/fila para extractos sin referencia, y persistencia repetible.
- Dependencias: `entorno_contable_aislado`, cuenta/compañía/moneda reales con identificador UUID; `BankStatementAdapter.build_document` y `persist_document`, lecturas de `BankTransaction` persistido. Fecha 2026-05-15 fija; sin mocks.
- Resultado previo: 4 passed (9.07 s). Resultado final individual: 4 passed (9.26 s). Relacionados con deduplicación por referencia, identidad cross-batch y duplicados sin referencia: 14 passed, 1 omitido (12.00 s).
- Clasificación: REFACTOR los cuatro casos conservados para verificar efectos y evidencia persistida: se quitó la assertion sin valor de “tabla vacía” que seguía a `build_document` antes de cualquier persistencia; el caso con referencia ahora persiste y verifica referencia/importe y ausencia de identidad por huella; el reimport repetido verifica dos identidades de fila y dos retiros de 25.0000; movimientos de 25/30 con mismo día verifican el mapa persistido de discriminator a importe. No se alteraron expectativas funcionales.
- Recalculo independiente: dos retiros idénticos de 25 en el mismo extracto representan dos movimientos legítimos, total del conjunto 50; la reimportación del mismo archivo no debe duplicarlos. Filas de 25 y 30 permanecen separadas con total 55. El caso de referencia única conserva un retiro de 25. No se espera conversión monetaria ni redondeo; importes exactos de moneda configurada con escala 2, persistidos como 25.0000/30.0000 en `Numeric(20,4)`.
- Capacidad de detección: eliminar la exigencia de huella/referencia hizo que el caso sin identidad dejara de lanzar el error esperado. Forzar discriminador vacío hizo fallar la identidad de dos filas idénticas y la asociación importe/fila para montos diferentes. Mutaciones restauradas y `git diff --exit-code -- cacao_accounting` pasó. Hubo una primera ejecución de mutation test sin rutas de selección, que no recogió casos y fue descartada; las evidencias citadas son de la repetición corregida que ejecutó los IDs explícitos.
- Determinismo y calidad: cuentas con sufijo UUID, una app/base aislada por worker, secuencias independientes en cada escenario. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. Sin cambios a producto, fixtures compartidas, workflows o coverage.
- Commit de prueba: `75c913b0` (`test: verify bank import fingerprints persist`).


### Revisión individual: `tests/test_bank_statement_ambiguous_dates_1471.py` (eliminado)

- Módulo: Importaciones/CTM, rechazo de fecha bancaria ambigua y compatibilidad con formatos inequívocos.
- Dependencias: `app`, `entorno_contable` de seed, `BankStatementAdapter.validate_row` y `parse_import_date`; los fixtures usan una cuenta deliberadamente inexistente para separar el error de fecha del error de cuenta.
- Resultado previo: 4 passed (8.17 s). Tras retirar los casos repetidos, pruebas relacionadas `test_bank_statement_ambiguous_dates_1506.py` y `test_import_date_normalization.py`: 28 passed (9.23 s).
- Clasificación: REMOVE los cuatro casos parametrizados/individuales: el rechazo de fecha DD/MM-MM/DD ambigua, aceptación de DD/MM inequívoca, aceptación de MM/DD inequívoca e ISO ya se ejercitan en el contrato #1506 y la normalización común. El valor adicional `04-05-2026` no es un formato documentado del parser (contrato explícito: ISO y slash no ambiguo) y es una variante de entrada inválida cubierta por el rechazo general de cadenas inválidas. El adaptador conserva error de fecha específico y valores inequívocos mediante la suite relacionada.
- Cálculos: no aplica.
- Capacidad de detección: se mutó temporalmente `_parse_slash_date` para que aceptara la primera interpretación en vez de rechazar dos fechas distintas; las dos variantes del contrato #1506 fallaron al no lanzar ValueError. Fuente restaurada y `git diff --exit-code -- cacao_accounting` pasó. No se añade cobertura equivalente a la retirada.
- Determinismo y calidad: todos los casos usan valores fijos y no escriben datos. Archivo eliminado por redundancia; sin cambios a producto, fixtures compartidas, workflows o coverage.
- Commit de prueba: `2a7cdcea` (`test: remove duplicate bank date cases`).


### Revisión individual: `tests/test_bank_statement_ambiguous_dates_1506.py`

- Módulo: Importaciones/CTM, interpretación de fecha del extracto, fechas ambiguas y error del adaptador.
- Dependencias: función compartida `parse_import_date`; `BankStatementAdapter.validate_row` bajo app/fixture seed; la cuenta deliberadamente inexistente permite comprobar que el validador sigue reportando errores independientes junto al de fecha.
- Resultado previo: 7 passed (8.28 s). Resultado final individual: 7 passed (8.32 s). Suite relacionada con normalización general e internacionalización de errores de extracto: 40 passed (11.94 s).
- Clasificación: KEEP los cinco casos paramétricos de parser (ambas interpretaciones de fechas ambiguas y tres formatos inequívocos); KEEP la validación positiva de fecha inequívoca. REFACTOR el caso de error de adaptador: sustituye una negación imprecisa sobre “cuenta inválida” por la assertion positiva del error de cuenta no encontrada, además de conservar la fecha original en el mensaje.
- Cálculos: las cadenas `03/04/2026` y `04/03/2026` admiten dos fechas distintas al leer DD/MM o MM/DD, por lo que se rechazan. `13/04/2026`, `04/13/2026` y `2026-04-13` representan inequívocamente 13 de abril de 2026. No hay importes ni conversiones.
- Capacidad de detección: aceptar la primera interpretación de dos fechas ambiguas falló ambas parametrizaciones. Omitir el error de fecha en `validate_row` falló la prueba que protege el mensaje original. Mutaciones restauradas; `git diff --exit-code -- cacao_accounting` pasó.
- Determinismo y calidad: valores constantes, sin escritura ni estado compartido. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. Sin cambios a producto, fixtures compartidas, workflows o coverage.
- Commit de prueba: `3344d422` (`test: strengthen bank date error contract`).


### Revisión individual: `tests/test_bank_statement_amount_normalization.py`

- Módulo: Importaciones/CTM, lectura de importes de extracto en convención europea/estadounidense, ambigüedad de agrupación, celdas vacías y celdas XLSX numéricas.
- Dependencias: `BankStatementAdapter.build_document` mediante helper pequeño de test; `XLSXReader` sobre un XLSX temporal creado por la prueba; `Decimal` esperado literal. No DB ni mocks para conversión.
- Resultado previo: 17 passed (7.98 s). Resultado final: 16 passed (8.84 s). Relacionados con negativos, traducción de errores, precisión cross-backend y huella: 45 passed (23.72 s).
- Clasificación: REFACTOR los 16 casos retenidos para atravesar `build_document` en vez de llamar el helper privado `_optional_amount`; incluye cinco convenciones inequívocas, cinco ambiguas, cuatro valores vacíos, cero y Excel numérico frente a texto equivalente. REMOVE el caso parametrizado que esperaba que el helper privado devolviera un negativo como importe válido: el contrato real del adaptador prohíbe depósitos/retiros negativos y los rechazos se ejercitan en tests públicos dedicados.
- Recalculo independiente: `1.000,00`=1000.00; `1,234.56`=1234.56; ambas variantes agrupadas de `1,234,567.89`=1,234,567.89; `1234.56`=1234.56. Agrupación inválida o separador de mil ambiguo se rechaza para evitar errores x1000. Celdas None/vacías/espacios y `0,00` son lado ausente. Una celda nativa XLSX 1.234 es valor numérico exacto; el texto `1.234` es ambiguo por posible convención de miles.
- Capacidad de detección: al quitar el punto decimal al normalizar separadores, los cuatro formatos agrupados fallaron por importes alterados. Al omitir la validación de agrupación, `12,34.56` y otras cadenas irregulares dejaron de lanzar el error esperado. Las fuentes se restauraron byte por byte; `git diff --exit-code -- cacao_accounting` pasó. Una primera selección mutation-test usó ID de parámetro incorrecto y no recogió tests; fue descartada y repetida correctamente por función parametrizada completa.
- Determinismo y calidad: XLSX usa `tmp_path`, valores y fecha fijos; no recursos compartidos. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. Sin cambios a producto, fixtures comunes, workflows o coverage.
- Commit de prueba: `6998b3f4` (`test: exercise bank amount import contract`).


### Revisión individual: `tests/test_bank_statement_batch_dedup_1507.py`

- Módulo: Importaciones/CTM, rechazo de dos movimientos con la misma identidad de referencia dentro del mismo extracto.
- Dependencias: `app` aislada del test, moneda/entidad/banco/cuenta persistidos; `BankStatementAdapter.build_document` y `persist_document`; sin mocks.
- Resultado previo: 2 passed (7.59 s). Resultado final: 1 passed (8.72 s). Grupo con importación CSV de identidades con/sin referencia: 9 passed, 1 omitido (13.12 s).
- Clasificación: REMOVE el caso que llamaba directamente el método privado `_reference_identity` y comparaba el resultado interno. REFACTOR el caso de duplicado para crear filas por `build_document` en vez de armar dicts internos; conserva el contrato de rechazo ante la misma cuenta/fecha/referencia/importe aunque Decimal llega como `50.0` y `50.00`.
- Recalculo independiente: 50.0 y 50.00 son el mismo importe monetario; ambos se normalizan a la escala persistida 50.0000. El segundo movimiento de idéntica identidad debe ser rechazado. No se compara ni altera otra moneda.
- Capacidad de detección: desactivar el rechazo del adaptador y dar a cada fila una identidad DB distinta hizo que `persist_document` aceptara ambas; falló la expectativa `ValueError`. Mutaciones restauradas y `git diff --exit-code -- cacao_accounting` pasó.
- Determinismo y calidad: cuenta fija del fixture de app con base restaurada por test, fecha/importe constantes. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. Sin cambios a producto, fixtures compartidas, workflows o coverage.
- Commit de prueba: `c080101a` (`test: verify bank batch duplicate rejection`).


### Revisión individual: `tests/test_bank_statement_error_i18n.py`

- Módulo: Importaciones/CTM, mensajes localizados del adaptador bancario para precisión, importes negativos/vacíos, compañía y período.
- Dependencias: fixture `extracto_2267` crea con UUID dos compañías, moneda de cuatro decimales y una cuenta activa de la compañía opuesta; `validate_row`/`validate_document` reales; `force_locale` es y en; incluye `NumericCellValue` generado con Decimal. SQLite `StaticPool` efímera por test y disposal al teardown.
- Resultado previo: 12 passed (10.84 s). Resultado final individual: 12 passed (10.62 s). Grupo de validación con normalización, negativos, precisión, huellas y fechas: 52 passed (15.07 s).
- Clasificación: KEEP los 11 casos restantes de error traducido: texto/valor/detalle de monto inválido, negativos, el mismo límite con celdas textuales y numéricas, filas vacías, alcance de compañía y fecha del período. REFACTOR el primer error de precisión: reemplazó `12.345` (tres decimales; la razón real era separador ambiguo) por `12.34567` y ahora exige tres fragmentos de la misma respuesta en ambos idiomas, incluido detalle de máximo 4 decimales.
- Cálculos: la moneda de escenario soporta cuatro decimales; 12.34567 y 1.00001 exceden el límite por una fracción decimal (5>4) y se rechazan; -5 se rechaza por signo; ausencia de ambos lados debe informar error, sin crear una transacción. No son operaciones de impuesto/FX ni se espera conversión.
- Capacidad de detección: quitar temporalmente la localización del detalle numérico hizo fallar la parametrización inglesa de `test_detalle_de_precision_traduce_el_nombre_del_campo`; el caso español quedó pasando, confirmando que el fallo fue idioma. Fuente restaurada y `git diff --exit-code -- cacao_accounting` pasó.
- Determinismo y calidad: códigos de compañías únicos, fechas y valores fijos, locale controlado, teardown elimina session/engine. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. Sin cambios a producto, fixtures comunes, workflows o coverage.
- Commit de prueba: `eda124c3` (`test: assert translated bank precision details`).


### Revisión individual: `tests/test_bank_statement_import_concurrency.py`

- Módulo: Importaciones/CTM, dos escrituras concurrentes con misma identidad bancaria producen una sola fila persistida y un conflicto de negocio.
- Dependencias: prueba marcada `database`; backend PostgreSQL/MySQL, configuración cloud/URI y `CHECK_DATABASE=true`; dos threads y eventos; cuenta bancaria exclusiva por UUID. Primera conexión mantiene una fila insertada sin commit mientras la segunda ejecuta `BankStatementAdapter.persist_document`; ambas sesiones se eliminan y la fixture borra sus datos.
- Resultado previo: 1 omitido localmente (6.91 s), porque SQLite no tiene el locking read requerido. Tras cambio: 1 omitido por la misma limitación. Grupo con identidades bancarias en SQLite: 7 passed, 2 omitidos (11.43 s). En CI inicial el workflow de motores #46979502548 pasó SQLite, MySQL y PostgreSQL; en sus pasos `CHECK_DATABASE=true` activa este caso para MySQL/PostgreSQL.
- Clasificación: REFACTOR el único caso: agregó `second_started` y el hilo principal espera esa señal antes de liberar la primera transacción. Quitó la assertion de que la tarea debía demorar al menos 0,5 s, una medición temporal sensible al planificador y no requerida por el contrato. Conserva rechazo del duplicado y conteo persistido ==1.
- Cálculos: dos entradas con referencia `CONC-2172`, cuenta/fecha e importe 10 son la misma identidad; no se espera sumar ni duplicar el movimiento. Una fila exacta permanece.
- Capacidad de detección: no se ejecutó mutation test local porque la prueba es omitida con SQLite y el entorno no dispone de PostgreSQL/MySQL. El contrato se verifica en workflow externo al baseline y forma parte de la validación final pendiente en GitHub. La unicidad concurrente también comparte casos relacionados de persistencia que pasaron localmente.
- Determinismo y calidad: eventos sincronizan el insert inicial y confirman que el segundo worker entró al contexto antes del commit retenido; timeouts de 10 s son límites de bloqueo. La señal ocurre justo antes de la llamada al adaptador y no inspecciona SQL ni afirma que la consulta ya llegó al servidor. UUID y limpieza hacen el caso compatible con xdist. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. Sin cambios a producto, fixtures comunes, workflows o coverage.
- Commit de prueba: `aaa93a07` (`test: stabilize concurrent bank import case`).


### Revisión individual: `tests/test_bank_statement_import_legacy_redirect.py`

- Módulo: CTM/Importaciones, entrada desde el dashboard de bancos al asistente común que permite seleccionar extractos bancarios.
- Dependencias: `authenticated_client("admin")`, GET reales a `/cash_management/bancos` y `/imports/new`, respuesta HTML y opción de tipo de registro; sin mocks ni cálculos.
- Resultado previo: 3 passed (8.20 s). Resultado final: grupo con CSRF y validación de tipo no soportado del asistente: 16 passed (11.54 s).
- Clasificación: REFACTOR el caso de dashboard: comprueba un `href="/imports/new"` renderizado y que la pantalla compartida ofrezca `<option value="bank_statement">`. REMOVE la prueba que exigía que la ruta antigua retornara 404 y la que inspeccionaba ausencia de una plantilla en el filesystem; esas son decisiones de implementación/remoción de estructuras internas y no añaden un contrato funcional de importación.
- Cálculos: no aplica.
- Capacidad de detección: cambiar el enlace del dashboard a inicio falló la comprobación del destino; quitar `bank_statement` del selector falló el recorrido al asistente. Mutaciones restauradas y `git diff --exit-code -- cacao_accounting` pasó.
- Determinismo y calidad: respuestas fixtureadas por la app aislada habitual, contenido de registro estable, sin escritura de datos. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. Sin cambios a producto, fixtures compartidas, workflows o coverage.
- Commit de prueba: `638feebc` (`test: verify shared bank import assistant`).


### Revisión individual: `tests/test_bank_statement_inactive_account_1538.py`

- Módulo: Importaciones/CTM, rechazo de cuentas inactivas tanto en validación del lote como al persistir si el estado cambió tras validar.
- Dependencias: `entorno_contable_aislado`, banco/cuenta únicos UUID bajo compañía cacao con moneda NIO y `is_active=False`; `validate_document`, `build_document`, `persist_document`; lectura de transacciones por cuenta.
- Resultado previo: 2 passed (7.90 s). Resultado final individual: 2 passed (8.19 s). Relacionados con errores localizados, monto negativo y asistente de importación: 19 passed (11.62 s).
- Clasificación: KEEP el test de validación de cuenta inactiva. REFACTOR el test de persistencia para comprobar cero transacciones asociadas a la cuenta rechazada, no que toda la DB aislada carezca de cualquier movimiento bancario.
- Cálculos: no aplica; la fila usa un depósito válido de 10 NIO y fecha fija 2026-05-15 para aislar la condición de cuenta.
- Capacidad de detección: omitir el rechazo `is_active` en `validate_document` hizo fallar el error de dominio esperado; omitir la revalidación en `persist_document` permitió el insert y falló la expectativa ValueError. Mutaciones restauradas y `git diff --exit-code -- cacao_accounting` pasó.
- Determinismo y calidad: cuenta con UUID, app/base aislada de xdist, importe/fecha fijos, estado rechazado comprobado con filtro account ID. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. Sin cambios a producto, fixtures comunes, workflows o coverage.
- Commit de prueba: `22af87e5` (`test: scope inactive bank assertion`).


### Revisión individual: `tests/test_bank_statement_negative_amounts_1505.py`

- Módulo: Importaciones/CTM, rechazo de montos negativos de depósito/retiro y atomicidad del lote.
- Dependencias: adaptador público `BankStatementAdapter`, `ImportService`, SQLite `StaticPool` aislado por prueba, una compañía/cuenta/moneda/período válidos; CSV temporal por `tmp_path`. La fixture crea y dispone su base en contexto de app propio, compatible con xdist.
- Resultado previo: 4 passed (8.22 s). Resultado posterior individual: 4 passed (8.79 s). Archivos relacionados (`test_bank_statement_error_i18n.py`, `test_bank_statement_amount_normalization.py`, `test_bank_transaction_identity_uniqueness.py`, `test_import_non_finite_validation.py`): 53 passed, 1 omitido (16.60 s).
- Clasificación: REFACTOR la validación directa para exigir que el error identifique el campo negativo. REPLACE el test anterior que invocaba `build_document` con referencias ficticias y no comprobaba una importación por el flujo del servicio: ahora valida un CSV con depósito válido de 100.00 NIO y retiro inválido de -50.00 NIO, el lote queda rechazado, aparece el error de dominio de retiro negativo y no se persisten movimientos de la cuenta. KEEP los dos casos de traducción inglés parametrizados; se ajustó el nombre para indicar que validan el mensaje del adaptador.
- Cálculos independientes: no hay cálculo contable publicado. El caso positivo de 100.00 NIO solo sirve para demostrar que un registro válido del mismo lote no se importa parcialmente cuando el retiro de -50.00 NIO invalida el lote. No se suman, convierten ni contabilizan importes.
- Hallazgo: el lector CSV también puede añadir un diagnóstico de protección de fórmulas para el valor textual que empieza con `-`; el test exige la presencia del error de dominio `ROW_VALIDATION` que nombra `withdrawal` y “negativo”, sin asumir un número fijo de diagnósticos independientes. El lote permanece inválido. Esto no demuestra un defecto del producto y no motivó cambios productivos.
- Capacidad de detección: una mutación controlada que eliminó la guarda `amt < 0` hizo fallar el caso integrado porque ya no se encontró el error de dominio esperado; la mutación se restauró y `git diff --exit-code -- cacao_accounting` confirmó que no quedó cambio productivo.
- Determinismo y calidad: el lote, cuenta, período y compañía se crean dentro de una BD exclusiva de cada app fixture; el archivo es temporal único. El test confirma estado de lote, error de dominio y ausencia de transacciones de la cuenta. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. Sin cambios a producto, fixtures compartidas, workflows o coverage.
- Commit de prueba: `e006e891` (`test: verify negative bank import atomicity`).


### Revisión individual: `tests/test_bank_statement_no_ref_dedup_1510.py` (eliminado)

- Módulo: Importaciones/CTM, permitir cargos legítimos repetidos que no tienen referencia bancaria.
- Dependencias: fixture común `app`, entidades/cuenta de banco en SQLite y `BankStatementAdapter.persist_document`; sin mocks ni cálculos.
- Resultado previo: 1 passed (7.59 s). Tras retirar el duplicado, contratos relacionados (`test_bank_transaction_no_reference_identity.py`, `test_bank_statement_batch_dedup_1507.py`, `test_bank_statement_adapter_fingerprint.py`): 9 passed (11.51 s).
- Clasificación: REMOVE el único caso. Sus dos filas tienen la misma cuenta, fecha, dirección e importe, pero solo comprueba que el conteo sea 2. La garantía queda consolidada en `test_bank_statement_adapter_fingerprint.py`, que distingue filas por huella/posición y también cubre reimportación idempotente, y en `test_bank_transaction_identity_uniqueness.py`, que protege rechazo y aceptación con referencias.
- Cálculos: no aplica; solo compara identidad y persistencia de dos movimientos de igual importe.
- Capacidad de detección: la mutación temporal que eliminó `import_reference` de la identidad hizo persistir solo una fila y falló la aserción `len(filas) == 2` del contrato conservado en `test_bank_statement_adapter_fingerprint.py`. Código productivo restaurado y `git diff --exit-code -- cacao_accounting` confirmado.
- Determinismo y calidad: el caso eliminado usaba fixtures aisladas con xdist y el superviviente también genera IDs únicos y valida la identidad observable. No quedan assertions o fixtures que deban trasladarse. El grupo superviviente pasa; `git diff --check` se valida antes del commit. Sin cambios a producto, fixtures comunes, workflows o coverage.
- Commit de eliminación: `c9f6704f` (`test: remove duplicate bank identity case`).


### Revisión individual: `tests/test_bank_statement_precision_validation.py`

- Módulo: Importaciones/CTM, preservar importes bancarios al nivel de precisión compatible con la persistencia Tier 1.
- Dependencias: adaptador de extractos, `NumericCellValue` para ruta de celda numérica, `BankTransaction` y SQLite aislado; un caso `database` usa el URI configurado y limpia sus filas con IDs únicos.
- Resultado previo: 9 passed (10.45 s). Resultado posterior individual: 9 passed (10.56 s). Relacionados (`test_bank_statement_amount_normalization.py`, `test_bank_statement_error_i18n.py`, `test_bank_statement_negative_amounts_1505.py`, `test_bank_transaction_no_reference_identity.py`, `test_bank_statement_adapter_fingerprint.py`): 49 passed (16.78 s).
- Clasificación: KEEP los seis casos sobre persistencia real de valores representables, forma textual y numérica, escala máxima, trailing zeros, huella de reimportación y persistencia en la BD configurada. REFACTOR los tres casos de rechazo: quitaron assertions sobre tabla vacía cuando la prueba no invocaba persistencia; el valor por encima del rango ahora verifica primero el error de validación observable y después que `build_document` lo rechaza, aceptando excepciones aritméticas/de valor con el mensaje funcional en vez de exigir la clase privada `decimal.InvalidOperation`.
- Cálculos independientes: `123.45678` tiene cinco posiciones fraccionarias y no cabe en el contrato de escala 4; `123.4567` y `123.456700` representan el mismo valor decimal y se espera `Decimal("123.4567")`. El límite de portabilidad aprobado en #1087 es `99999999999.9999` (11 dígitos enteros y 4 fraccionarios, 15 cifras significativas); el valor siguiente de prueba `100000000000.0000` excede ese máximo. Es una política de exactitud SQLite/Tier 1 documentada por el cambio #1087, no una regla monetaria universal ni una deducción solo de `Numeric(20,4)`. No se calculan impuestos ni conversiones de moneda.
- Capacidad de detección: cambiar el límite inclusivo `>` por `>=` hizo fallar los dos casos que deben aceptar el máximo exacto. Eliminar la guarda hizo fallar los dos casos superiores por ausencia del error de validación. Ambas mutaciones se restauraron y `git diff --exit-code -- cacao_accounting` pasó.
- Determinismo y calidad: bases aisladas en pruebas unitarias y sufijos únicos en prueba configurada; no depende de orden ni comparte archivos SQLite. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. Sin cambios a producto, fixtures compartidas, workflows o coverage.
- Commit: `f775f3b8` (`test: sharpen bank amount range assertions`).


### Revisión individual: `tests/test_bank_transaction_cancellation_state.py`

- Módulo: CTM/R2R, cancelar un pago y recalcular la conciliación de una transacción bancaria con varias asignaciones.
- Dependencias: `entorno_contable_aislado`, datos de compañía/ledger preparados por la fixture, `submit_document` y `cancel_document` públicos, `approved_execution`/`audit_actor`; persistencia SQLite real. No se reemplaza la lógica de contabilización ni cancelación con mocks.
- Resultado previo: 4 passed (12.18 s). Resultado posterior individual: 4 passed (11.08 s). Con `test_payment_withholding_cancellation_1807.py`: 5 passed (16.95 s).
- Clasificación: REFACTOR los cuatro casos: en vez de invocar directamente `_apply_payment_cancellation_hooks`, crean y contabilizan pagos y cancelan por `cancel_document`; ahora confirman `docstatus == 2` junto con el estado bancario observable. La fila contable de partida era financieramente incorrecta: representaba un pago a proveedores como depósito; se corrigió el escenario a retiro de 100 y dirección `withdrawal`, consistente con dos pagos de 40 y 60. El caso heredado ahora cancela las partidas solo para la transacción del escenario, no todas las filas de la base.
- Cálculo independiente: dos pagos salientes de 40 y 60 suman 100; corresponden a un retiro bancario de 100. Cada asignación individual restante (40 o 60) es menor que el movimiento total, por tanto el estado conciliado debe quedar falso; con ambas canceladas la referencia debe quedar nula. No hay conversión de moneda (NIO en el pago y cuenta) ni diferencias/rounding.
- Capacidad de detección: una mutación temporal que dejó las partidas reconciliadas en vez de marcarlas canceladas hizo fallar ambos casos parametrizados: tras la cancelación, `is_reconciled` continuaba verdadero aunque solo una de las dos asignaciones debía seguir activa. Mutación restaurada y `git diff --exit-code -- cacao_accounting` confirmado.
- Determinismo y calidad: base aislada y fixture desechable por caso/worker; sin sleeps, estado global o dependencia de orden. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. Sin cambios a producto, fixtures compartidas, workflows o coverage.
- Commit: `231be1e5` (`test: exercise public payment cancellation`).


### Revisión individual: `tests/test_bank_transaction_empty_state.py`

- Módulo: CTM/UI, listado de transacciones bancarias con/sin resultados y anuncio accesible del estado vacío.
- Dependencias: `entorno_contable_aislado`, usuario admin de esa app, GET real a `/cash_management/bank-transaction/list`; la prueba positiva persiste un movimiento bancario de 100 antes de cargar la pantalla. Sin mocks ni fixtures mutables compartidas.
- Resultado previo: 2 passed (9.64 s). Resultado posterior: 2 passed (9.76 s).
- Clasificación: KEEP la prueba que anuncia el estado vacío con mensaje, `role="status"` y `aria-live="polite"`; KEEP la prueba de movimiento que exige descripción visible y ausencia del mensaje vacío. REFACTOR la primera quitando la assertion del caption oculto de la tabla: es estructura HTML que no forma parte del contrato del estado vacío.
- Cálculos: no aplica; el importe 100 solo suministra un movimiento visible para el estado con resultados.
- Capacidad de detección: una mutación que sustituyó `role="status"` por `role="group"` hizo fallar el test vacío en la assertion del contrato accesible. Template restaurado y `git diff --exit-code -- cacao_accounting` confirmado.
- Determinismo y calidad: cada caso usa app/SQLite aislados; el test positivo usa sufijo UUID y no depende de registros de otra prueba. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. Sin cambios a producto, fixtures compartidas, workflows o coverage.
- Commit: `7f68c657` (`test: focus empty bank list contract`).


### Revisión individual: `tests/test_bank_transaction_identity_uniqueness.py`

- Módulo: CTM/Importaciones, identidad única del movimiento, rechazo de duplicados y traducción acotada de conflictos en SQLite/Tier 1.
- Dependencias: fixtures de aplicación SQLite por prueba con compañía/cuenta/período UUID, insert directo para persistencia, adaptador público, `ImportService` y CSV temporal. El caso `database` usa motores externos solo cuando `CHECK_DATABASE=true`; con SQLite queda omitido.
- Resultado previo: 7 passed, 1 omitido (11.28 s). Resultado posterior en el grupo relacionado (`test_bank_transaction_no_reference_identity.py`, deduplicación de lotes y fingerprint, concurrencia): 16 passed, 2 omitidos (16.36 s); el test individual posterior al cambio también pasó en ese grupo.
- Clasificación: REFACTOR 2 casos. El test de unicidad deja de verificar nombre/columna de la restricción y comprueba únicamente que el duplicado real es rechazado y queda una fila. La traducción del conflicto usa `persist_document` en lugar de llamar `_build_transaction`/`_insert_transaction`; una lectura previa simulada como obsoleta fuerza el conflicto de carrera. Tras recibir el ValueError de negocio, se conserva la fila original y la sesión puede insertar y confirmar otra identidad. KEEP los seis escenarios restantes: duplicado secuencial directo, distintos movimientos con una misma referencia, duplicados dentro de CSV, reimportación entre lotes, clasificación de errores de driver y motor configurado.
- Cálculos: los dos movimientos CSV con referencia común valen independientemente 10.00 y 5.00; son identidades económicas distintas y se conservan ambos importes exactos (total aritmético 15.00, sin agregarlos en una fila). Las filas repetidas son idénticas en cuenta/fecha/dirección/referencia/importe y solo una puede persistir. No hay conversión de moneda ni contabilización GL.
- Capacidad de detección: retirar temporalmente la unicidad de base permitió insertar el duplicado y falló el caso de persistencia. Clasificar cualquier IntegrityError como duplicado hizo fallar el caso que protege errores ajenos. Ambas mutaciones fueron restauradas y `git diff --exit-code -- cacao_accounting` pasó.
- Determinismo y calidad: nombres/archivos/compañías son únicos; app y SQLite aislados por escenario. El caso del motor externo no se ejecuta localmente con SQLite; la corrida CI base `46979502548` verificó la suite de engines SQLite/MySQL/PostgreSQL, y la validación final de ese motor quedará pendiente hasta consultar CI final. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. Sin cambios a producto, fixtures compartidas, workflows o coverage.
- Commit: `3c9c7b42` (`test: assert bank identity through behavior`).


### Revisión individual: `tests/test_bank_transaction_no_reference_identity.py` (eliminado)

- Módulo: Importaciones/CTM, identidad de filas idénticas sin referencia, reimportación y rechazo con referencia.
- Dependencias: `app`, `entorno_contable`, compañías/cuentas UUID y `BankStatementAdapter.persist_document`; los escenarios directos no recorren el lector CSV.
- Resultado previo: 4 passed (9.63 s). Tras consolidar en los archivos comparadores conservados (`test_bank_statement_adapter_fingerprint.py`, `test_bank_transaction_identity_uniqueness.py`, `test_bank_statement_batch_dedup_1507.py`, `test_bank_statement_precision_validation.py`): 21 passed, 1 omitido (13.35 s).
- Clasificación: MERGE los cuatro casos. Las dos filas sin referencia de igual cuenta/fecha/monto y la reimportación del mismo origen están cubiertas por `test_con_huella_dos_filas_identicas_se_importan_y_reimportacion_es_idempotente`, que además rechaza filas sin huella. El duplicado con referencia aparece en el adaptador y en CSV dentro de `test_bank_transaction_identity_uniqueness.py`. Su control de referencias distintas con el mismo importe está en `test_adapter_rejects_a_sequential_duplicate_import`. Se elimina también la assertion directa sobre hashes internos `identity_key`; el contrato funcional es aceptar ambas filas distintas por procedencia.
- Cálculos: no aplica; los movimientos son retiros iguales de 25 NIO, sin conversión ni contabilización.
- Capacidad de detección: al omitir temporalmente la procedencia de `_bank_transaction_identity`, la prueba superviviente del fingerprint almacenó una sola fila en vez de dos y falló `len(filas) == 2`. Mutación restaurada y diff de producción vacío.
- Determinismo y calidad: los comparadores conservados usan SQLite/app aislados y UUID; el grupo xdist relacionado pasó. Sin cambios a producto, fixtures, workflows o coverage.
- Commit de consolidación/eliminación: `1300eb3f` (`test: consolidate bank import identity cases`).


### Revisión individual: `tests/test_bank_transaction_positive_side.py`

- Módulo: CTM, resolución de retiros positivos al listar y auto-conciliar movimientos bancarios.
- Dependencias: aplicación SQLite compartida por worker con restauración de snapshot por prueba, cliente autenticado, `statement_service`, regla matching y `BankTransaction`; el caso de auto-conciliación sustituye solo la búsqueda de candidato y la escritura final para inspeccionar la asignación solicitada.
- Resultado previo: 2 passed (8.28 s). Resultado posterior: 2 passed (7.64 s). Relacionados (`test_bank_matching_real_candidates.py`, `test_bank_reconciliation_interperiod_reversal_1502.py`): 13 passed (12.94 s).
- Clasificación: REFACTOR el caso de UI para extraer el valor del control `amount_<id>` sin exigir una clase CSS ni un orden particular de atributos; la fila también muestra el retiro. KEEP el caso unitario de auto-conciliación: candidatos y persistencia quedan aislados, pero el monto enviado y el resultado calculado se comprueban.
- Cálculo independiente: el movimiento tiene depósito 0 y retiro 125 NIO, así que el monto conciliable es `max(0, 125) = 125`; un único candidato exacto por 125 recibe `min(125, 125) = 125` y la conciliación completa queda verdadera. No hay conversión de moneda.
- Fixtures: se eliminó `_sin_transacciones_previas`, que borraba globalmente las transacciones del app compartido; la fixture autouse de `conftest.py` ya restaura la BD SQLite a su snapshot antes de cada prueba. Esto evita limpieza amplia e innecesaria.
- Capacidad de detección: cambiar `_bank_amount` para devolver el depósito hizo fallar la asignación (0 contra 125). Cambiar el valor del formulario para usar `transaction.deposit` hizo fallar la lectura del control por quedar en cero. Ambas mutaciones se restauraron y `git diff --exit-code -- cacao_accounting` pasó.
- Determinismo y calidad: IDs UUID, estado restaurado por prueba y sin dependencia de orden; no hay `sleep`. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. Sin cambios a producto, workflows o coverage.
- Commit: `ff861fd8` (`test: verify positive withdrawal matching`).


### Revisión individual: `tests/test_base_en_catalog_translation.py`

- Módulo: datos base de R2R e internacionalización; nombres del catálogo contable inglés importados directamente a `Accounts.name`.
- Dependencias/componentes: CSV `base_en.csv` y `base_es.csv`; lector local del test. El contrato de presentación se corroboró con `cargar_catalogos` y `setup.service`: el nombre se persiste como dato de cuenta y no pasa por gettext. Issue #1964 y commits `cd32e570`/`19cb3bfc` documentan la equivalencia de estructura y la traducción del catálogo.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_base_en_catalog_translation.py -q` — 2 passed en 8.16 s. Resultado posterior: mismo comando — 2 passed en 7.23 s. Relacionados (`tests/test_r2r_income_statement_cost_classification.py`): 23 passed en 9.43 s.
- Clasificación: KEEP `test_base_en_no_reutiliza_nombres_en_espanol`: compara contra el nombre español, permite solo los términos idénticos aprobados y detecta palabras y acentos españoles. REFACTOR `test_base_en_conserva_la_estructura_de_base_es`: conserva igualdad de códigos y de jerarquía/rubro/tipo/clasificación en cada cuenta; elimina únicamente `len(ingles) == 217`, cifra de implementación sin contrato que duplicaba la comparación y bloqueaba cambios simultáneos válidos en ambos catálogos. No hay cálculos financieros.
- Capacidad de detección: se cambió temporalmente `Bad Debt Provision` a `Estimación`; la prueba de nombres falló mostrando la cuenta `11.02.001.004`. El catálogo se restauró de inmediato y `git diff --exit-code -- cacao_accounting/contabilidad/ctas/catalogos/base_en.csv` confirmó restauración.
- Aislamiento/calidad: solo se leen recursos versionados, sin estado compartido ni dependencia de orden; la ejecución xdist pasó. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan. No se modificó código productivo, fixtures, workflows ni política de coverage. El detector es una lista explícita de marcadores españoles, no un clasificador general de idioma; la comparación exacta con el catálogo español y el escaneo de acentos complementan esa limitación.
- Commit: `41822973` (`test: flexibiliza estructura del catálogo inglés`).


### Revisión individual: `tests/test_batch_item_ownership_1754.py`

- Módulo: I2F/S2P, integridad de la dimensión lote en validación y devolución de compra.
- Dependencias/componentes: SQLite aislada, dos artículos, dos lotes; `validate_batch_serial` y writer de Stock Ledger/valuación en la rama de devolución. El segundo caso usa el writer privado porque #1754 se originó en esa rama que obtiene costo histórico antes de las validaciones generales de salida.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_batch_item_ownership_1754.py -q` — 2 passed en 7.27 s. Resultado final del archivo: mismo comando — 2 passed en 7.28 s. Relacionados (`test_purchase_return_exhausted_layer_1133.py`, `test_purchase_receipt_return_posting.py`): 11 passed en 18.80 s.
- Clasificación: KEEP el rechazo/aceptación del validador para un artículo sin control obligatorio de lote. REFACTOR el caso del writer: se agregó una recepción origen aprobada, una capa histórica válida de 1 unidad a 10 NIO y un saldo inicial de 1 unidad/10 NIO. El lote asociado a la línea pertenece al artículo B aunque la línea es del artículo A. Verifica el error de dominio, ausencia de SLE/SVL de devolución y que el saldo persistido de A no cambie.
- Cálculo independiente del escenario: costo de origen = 1 unidad × 10 NIO/unidad = 10 NIO; basta una capa disponible de cantidad 1 para una devolución de 1. La prueba solo espera rechazo por lote ajeno y no pretende certificar el cálculo del costo; el origen válido elimina el error alternativo que antes podía ocultar la mutación.
- Capacidad de detección: retiré temporalmente la condición `batch.item_code != item.code` manteniendo la verificación de existencia/actividad. Ambas pruebas fallaron: el validador no rechazó el lote y el writer no lanzó el error esperado con una recepción origen/capa/saldo válidos. Mutación restaurada; `git diff --exit-code -- cacao_accounting` pasó.
- Determinismo/calidad: IDs aleatorios únicos, datos aislados por fixture y xdist; no hay dependencias de orden. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. No hubo cambios productivos, de fixtures comunes, workflows o coverage.
- Commit: `46062456` (`test: valida lote ajeno en devolución de compra`).


### Revisión individual: `tests/test_book_detail_missing.py`

- Módulo: R2R/RBAC Cloud, detalle y listado de libros contables.
- Dependencias/componentes: rutas HTTP reales `/accounting/book/<code>` y `/accounting/book/list`, usuario autenticado, `Book`, `UserCompanyAccess`, `exige_acceso_compania` y `authorized_company_codes`. `SESSIONS.md` documenta que la compañía requiere grant explícito y que los usuarios sin grant no deben obtener recursos de compañías ajenas.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_book_detail_missing.py -q` — 2 passed en 7.64 s. Las dos regresiones añadidas se ejecutaron antes del cambio de producción: detalle de libro Alpha devolvió 200 en vez de 403 y el listado incluía el código, nombre y entidad Alpha. Resultado posterior del grupo (`test_book_detail_missing.py`, `test_accounting_company_guard.py`, `test_book_edit_mapping_guard_1775.py`): 11 passed en 16.35 s. La suite completa posterior al fix pasó 5.627, omitió 61, produjo 213 warnings y tardó 18:36 con 4 workers.
- Clasificación: KEEP los 2 casos existentes (404 de identificador inexistente y 200 con contenido identificable para `DEFAULT_BOOK`). ADD `test_detalle_de_libro_de_otra_compania_se_deniega_en_cloud` y `test_listado_de_libros_oculta_companias_sin_acceso_en_cloud`: ambos usan Cloud explícito, conceden solo `cacao` y verifican que el libro Alpha no se revela; el control del listado conserva el libro autorizado.
- Hallazgo de producto: el detalle solo exigía permiso de módulo y el listado consultaba libros sin filtro de compañía. Antes del fix se reprodujo con usuario admin asignado únicamente a `cacao`: el detalle devolvió 200 y mostró el recurso Alpha; el listado también reveló código, nombre y entidad. Se corrigió mediante `exige_acceso_compania` en el detalle y el filtro por `authorized_company_codes` en el listado. Es una corrección mínima a un incumplimiento explícito de aislamiento, separada del commit de tests. La evidencia ampliada está en `docs/test-audit/production-code-changes.md`.
- Cálculos: no aplican. Determinismo: códigos y nombres generados por UUID; base SQLite restaurada por caso; xdist usado. Sin cambios en fixtures globales, workflows o coverage.
- Validación de regresión: los dos tests nuevos fallaron en HEAD previo por exposición real; después del fix pasan y verifican HTTP 403/supresión de datos en detalle y ausencia en lista. La suite completa paralela posterior al fix pasó. No hubo una mutación artificial aparte de la reproducción del defecto.
- Linters: Black, Ruff, Flake8, mypy, pydocstyle y `complexipy cacao_accounting/contabilidad/routes.py --max-complexity-allowed 20` pasan; Pylint no está instalado.
- Commits: tests `46c658a1` (`test: cubre el alcance de libros por compañía`); corrección productiva `f8dee9ed` (`fix: restringe libros contables por compañía`).


### Revisión individual: `tests/test_book_edit_mapping_guard_1775.py`

- Módulo: R2R, integridad de reglas activas de mapeo entre libros.
- Dependencias/componentes: POST HTTP real a editar libro; `Book`, `LedgerMappingRule`, `UserCompanyAccess`, administrador autenticado y SQLite aislada. El test crea un destino secundario de cacao, una regla activa desde `DEFAULT_BOOK` y una entidad beta autorizada al mismo usuario para aislar el guard de mapeo frente a permisos de compañía.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_book_edit_mapping_guard_1775.py -q` — 1 passed en 8.02 s. Resultado final: mismo comando — 1 passed en 8.02 s. El archivo también pasó dentro del grupo de libro/aislamiento, 11 passed.
- KEEP `test_edicion_de_libro_con_mapeo_activo_se_rechaza`: intenta cambiar la compañía del libro mientras una regla activa lo referencia; espera respuesta de formulario con mensaje de dominio y confirma que la entidad permanece `cacao` y la regla continúa activa. El issue cerrado #1775 describe exactamente el estado huérfano que esta guarda previene; no se amplió el alcance al caso de cambio de moneda porque este escenario solicita un cambio de compañía.
- Cálculos: no aplica; no se generan movimientos ni importes contables.
- Capacidad de detección: sustituí temporalmente la consulta de `LedgerMappingRule` por un resultado vacío; el POST permitió la edición y respondió 302, por lo que falló la assertion esperada de rechazo (200). La consulta productiva se restauró y `git diff --exit-code -- cacao_accounting` pasó.
- Determinismo/calidad: fixture restaura la SQLite del worker; el usuario tiene acceso a ambas compañías para que la denegación no sea un falso positivo de ACL. No hay mocks, carreras ni dependencias de orden. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado.
- Cambios/commit: ninguno; la prueba ya protege la corrección aceptada del issue #1775.


### Revisión individual: `tests/test_bootstrap_incomplete_contract.py`

- Módulo: instalación/DB, detección de bootstrap incompleto, cierre de CLI/entrypoint e idempotencia del seed completo.
- Dependencias/componentes: `create_app` con SQLite en archivo independiente por `tmp_path`; `datos_base_completos`, `estado_esquema_base_datos`, `inicia_base_de_datos`, `cacaoctl db init` y entrypoint real; solo el resultado del inicializador se sustituye en el caso de frontera del entrypoint.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_bootstrap_incomplete_contract.py -q` — 5 passed en 29.16 s. Resultado final junto con pruebas relacionadas de estado de esquema y clave legacy: 16 passed en 43.43 s.
- Clasificación: KEEP `test_base_parcial_se_detecta_como_bootstrap_incompleto` (estado y presencia de usuario); REFACTOR `test_inicia_base_de_datos_no_muta_una_base_parcial` y `test_db_init_rechaza_base_parcial_sin_agregar_monedas` para compartir `_assert_seed_parcial_sin_mutaciones`, que verifica moneda y usuario iniciales y que no se agregan módulos, roles ni configuración; KEEP `test_entrypoint_no_arranca_con_bootstrap_parcial` (no propaga falso éxito al arranque cuando el inicializador falla); KEEP `test_bootstrap_completo_sigue_valido_y_sin_duplicados` (seed completo y segundo init no duplica usuario/monedas). Sin cambios en cantidad.
- Contrato contrastado: issue #1848 y `docs/cloud/internal-controls.es.md`: un usuario parcial no convierte el seed en completo; helper, CLI y entrypoint fallan cerrados, y un setup completo permanece idempotente. No se asume reparación, migración o llenado de datos históricos.
- Cálculos: no aplican; las monedas son filas de seed, no valores de una transacción financiera. No hay cálculo contable/fiscal.
- Capacidad de detección: reemplacé temporalmente el criterio de completitud por “hay cualquier User”. Cuatro casos fallaron: `datos_base_completos()` dio true, `inicia_base_de_datos` y `db init` aceptaron el parcial, y el entrypoint permitió arrancar. El control positivo de seed completo pasó. Fuente restaurada y `git diff --exit-code -- cacao_accounting` pasó.
- Aislamiento/calidad: cada app/DB usa ruta de `tmp_path`; no hay archivo compartido entre workers ni estado global de seed. El grupo relacionado pasó con `pytest -n auto`. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. Sin cambios productivos, fixtures compartidas, workflow o coverage.
- Commit: `aadf1d16` (`test: comprueba que bootstrap parcial no muta`).


### Revisión individual: `tests/test_cash_forecast_fiscal_year_scope.py`

- Módulo: CTM, fechas estimadas de entradas manuales dentro del año fiscal del pronóstico y aviso de datos históricos fuera de rango.
- Dependencias/componentes: rutas HTTP reales de pronóstico/entradas, `CashForecast` y `CashForecastEntry`; la fixture de app SQLite por worker y el cliente autenticado crean escenarios independientes. El alta válida usa el último día de FY2026; no se calcula importe contable.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_cash_forecast_fiscal_year_scope.py -q` — 2 passed en 10.66 s. Resultado final del archivo: 2 passed. Relacionados (`tests/test_cash_forecast_*.py` y `tests/test_ctm_cash_forecast_import.py`): 44 passed en 30.36 s.
- Clasificación: REFACTOR ambos casos. En el flujo de alta/edición, se exige el mensaje funcional de rechazo para 2027-01-01/02 y se comprueba que la fecha persistida queda en 2026-12-31. En el escenario histórico, se comprueba que el detalle advierte del registro de 2027-03-01 y no reescribe la evidencia. Se agregó limpieza en `finally` que borra únicamente las entradas y pronóstico creados por el caso, sin tocar filas preexistentes.
- Cálculos: no aplica; fechas fiscales según el año FY2026 del escenario. Límite inclusivo comprobado: 2026-12-31 válido; fecha siguiente 2027-01-01 inválida.
- Capacidad de detección: se desactivó temporalmente la condición de rango en `validate_forecast_entry_date`; el caso de alta/edición falló por ausencia del error esperado. Mutación restaurada.
- Determinismo/calidad: cleanup por `forecast_id`, no comparte IDs ni borra pronósticos de otros escenarios; validación relacionada ejecutada con `pytest -n auto`. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. No se modificó código productivo, fixtures globales, workflows ni coverage.
- Commit: `c86a9f1b` (`test: aísla pronósticos por año fiscal`).


### Revisión individual: `tests/test_cash_forecast_form_preserved.py`

- Módulo: CTM/UI, rechazo de creación de pronóstico duplicado y conservación de la selección/datos enviados.
- Dependencias/componentes: POST real a `/cash_management/cash-forecast/new`, `CashForecast`, año fiscal de la fixture contable y formulario HTML renderizado. Se crea una versión previa para la misma compañía/año y se intenta crearla con distinta descripción y periodicidad.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_cash_forecast_form_preserved.py -q` — 1 passed en 9.66 s. Resultado final del archivo: 1 passed en 9.15 s. Grupo de pronósticos e importación CTM: 44 passed en 25.86 s.
- Clasificación: REFACTOR el único caso. Sustituidas búsquedas de cadenas de markup por un parser HTML de los controles: compañía, versión, descripción, año fiscal seleccionado y periodicidad semanal. Se exige mensaje de duplicidad y persistencia única de la fila previa con su descripción intacta. La limpieza se basa en la identidad de negocio única del escenario (compañía/año/versión), retirando filas del escenario incluso si una regresión intenta persistir un duplicado.
- Contrato/resultado: una versión existente para compañía y año fiscal no se duplica; al rechazarla, el formulario mantiene todos los valores enviados para que puedan corregirse o reintentarse. No involucra cálculos monetarios.
- Capacidad de detección: la mutación que omitió el guard de duplicidad hizo fallar el POST con `IntegrityError` por la restricción de unicidad, en vez de devolver el formulario de rechazo con los valores preservados. La mutación se restauró; diff de código productivo vacío.
- Determinismo/calidad: la versión incluye UUID, la limpieza elimina solo la tupla de identidad creada por el caso y el grupo se ejecutó con xdist. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. Sin cambios a producto, fixtures globales, workflows o coverage.
- Commit: `64f58e7e` (`test: conserva datos al rechazar pronóstico`).


### Revisión individual: `tests/test_cash_forecast_functional_currency.py`

- Módulo: CTM/multimoneda, requisito de moneda funcional activa para la matriz de pronóstico.
- Dependencias/componentes: app/SQLite independiente de `entorno_contable_aislado`, `Entity`, moneda activa, `FiscalYear`, `CashForecast`, `CashForecastEntry` y servicio público `get_cash_forecast_matrix`. No se sustituye el servicio ni el cálculo.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_cash_forecast_functional_currency.py -q` — 4 passed en 10.27 s. Resultado final: 3 passed en 11.29 s. Grupo de pronósticos e importación CTM: 43 passed en 31.51 s.
- Clasificación: REPLACE la prueba de resolución directa para compañía configurada con el caso público de proyección en una moneda funcional activa distinta de NIO; REFACTOR la prueba de rechazo por moneda ausente para exigir el error de configuración desde la matriz; MERGE la segunda prueba duplicada de ausencia de moneda en ese contrato; REPLACE el caso directo de moneda inactiva por rechazo de la matriz pública.
- Cálculo independiente: la proyección se registra en la misma moneda funcional de la compañía: 125 × factor de conversión identidad 1 = 125; entrada, salida y saldo proyectado esperado para junio son 125, 0 y 125, y no debe marcarse incompleta. La fecha 15-jun-2026 es posterior al `today_date` 15-may-2026, por lo que cae en zona proyectada.
- Capacidad de detección: se forzó temporalmente que el resolver devolviera NIO; la matriz produjo `manual_inflow=0` (y el movimiento quedaba incompleto) en lugar de 125, haciendo fallar la assertion. Mutación restaurada y `git diff --exit-code -- cacao_accounting` confirmado.
- Determinismo/calidad: cada caso tiene app/SQLite aislada, el código de moneda/compañía/pronóstico usa sufijos UUID; fechas congeladas explícitamente y no hay mocks. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. Sin cambios productivos, fixtures compartidas, workflows o coverage.
- Commit: `89508779` (`test: verifica moneda funcional del pronóstico`).


### Revisión individual: `tests/test_cash_forecast_import_amount.py`

- Módulo: CTM/importaciones, validación de importes de entradas de pronóstico para CSV y XLSX.
- Dependencias/componentes: fixture de app SQLite por prueba con `create_all`, archivo `tmp_path`, escritores CSV/XLSX, `CashForecastEntryAdapter` y `ImportService.validate`; no hay mocks ni dependencia de DB compartida. El contrato de #1050 exige monto estrictamente positivo tanto en validación como al persistir documentos construidos externamente.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_cash_forecast_import_amount.py -q` — 13 passed en 13.80 s. Resultado final: 12 passed en 14.88 s. Grupo relacionado de importación (`test_cash_forecast_import_*.py` y `test_ctm_cash_forecast_import.py`): 16 passed en 14.95 s.
- Clasificación: REMOVE un caso parametrizado con `-100` textual porque cubría la misma regla de signo negativo que `-0.01`; se conservan cero y decimal negativo, casos numéricos int/float de hojas, signo con espacio, defensa de persistencia y los cuatro casos de lote por CSV/XLSX × Income/Expense. REFACTOR assertions de construcción/persistencia y errores de lote para exigir “mayor que cero” además del estado rechazado y la ausencia de entradas. Se anotó `_row` con los tipos efectivamente usados.
- Contrato/cálculo independiente: regla de validación es monto > 0; cero y negativos se rechazan sin conversiones o prorrateos. En los lotes, una primera línea positiva de 25 junto con una línea inválida no debe dejar entradas parciales. La base monetaria es NIO en estos fixtures.
- Capacidad de detección: cambiar temporalmente `positive=True` a `False` en la coerción hizo fallar 11 casos de validación/lote (el control de revalidación de persistencia permaneció cubierto por su guarda independiente). Quitar solo la guarda de persistencia hizo fallar `test_persist_rechecks_positive_amount_before_inserting` porque ya no se elevó el error. Ambas mutaciones se restauraron y `git diff --exit-code -- cacao_accounting` pasó.
- Determinismo/calidad: cada prueba usa app y SQLite propios, nombres con UUID y archivo único por `tmp_path`; xdist ejecutado. Black (formato aplicado y recheck), Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. Sin cambios productivos, fixtures globales, workflows o coverage.
- Commit: `4ca815f3` (`test: consolida validación de montos importados`).


### Revisión individual: `tests/test_cash_forecast_import_status.py`

- Módulo: CTM/importaciones, rechazo de entradas para pronósticos no borrador y fechas fuera de año fiscal.
- Dependencias/componentes: fixture de app SQLite independiente por prueba, `CashForecastEntryAdapter`, `CashForecast`, `CashForecastEntry`; sin mocks. El caso de fecha prueba la validación de importación y su defensa en persistencia. `SESSIONS.md` establece cierres y estados como autoridad para elegibilidad de operaciones.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_cash_forecast_import_status.py -q` — 3 passed en 10.62 s. Resultado final: 3 passed en 10.30 s. Relacionados (`tests/test_cash_forecast_import_*.py` y `tests/test_ctm_cash_forecast_import.py`): 16 passed en 17.04 s.
- Clasificación: REFACTOR los tres casos. La prueba de revalidación fue corregida para construir la fila cuando el pronóstico aún está Draft, cambiar después a Approved y solo entonces persistir; antes construía el documento tras aprobarlo y no representaba una carrera entre validación y persistencia. Se exige el mensaje específico de estado. Se comprueba que el estado aprobado persiste y que no se agrega ninguna entrada. La validación de fila/documento conserva el error de Draft y el control positivo de fila Draft. El rechazo fiscal conserva el caso de 2027-01-01 fuera del FY2026.
- Cálculos: no hay cálculo de saldos ni conversión. `150` NIO y 10-may-2026 identifican la fila que se intenta persistir; el contrato auditado es la transición de estado. Año fiscal 2026 termina el 31-dic; 01-ene-2027 debe rechazarse.
- Capacidad de detección: se retiró temporalmente el guard `status == Draft` de `persist_document`; la prueba de aprobación entre construcción y escritura falló porque no se lanzó el error esperado. Mutación restaurada; diff productivo vacío.
- Determinismo/calidad: base y app propias por test, fechas explícitas, sin estado de otras pruebas; xdist usado. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. Sin cambios productivos, fixtures comunes, workflows o coverage.
- Commit: `18ba225b` (`test: simula aprobación antes de importar`).


### Revisión individual: `tests/test_cash_forecast_incomplete_metadata.py`

- Módulo: CTM/multimoneda, exclusión segura y diagnóstico de facturas/proyecciones manuales que no pueden convertirse.
- Dependencias/componentes: app/SQLite por worker provista por `entorno_contable_aislado`, pronóstico, `SalesInvoice`, entrada manual y `get_cash_forecast_matrix`; no hay mocks. El reporte expone `is_incomplete`, la suma excluida y metadatos necesarios para resolver una fuente incompleta (#1325).
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_cash_forecast_incomplete_metadata.py -q` — 3 passed en 12.88 s. Resultado final: 3 passed en 11.70 s. Grupo completo (`tests/test_cash_forecast_*.py` más import CTM): 42 passed en 29.15 s.
- Clasificación: REFACTOR los tres casos para coherencia y evidencia. El fixture de factura ahora fija su base transaccional y base funcional de forma consistente con la tasa; sin tasa deja la base funcional no disponible. La prueba manual ahora compara el registro incompleto completo (ID, concepto, tipo, importe, moneda, fecha), no solo el concepto. Se conservan los escenarios factura sin tasa, factura convertible y manual sin tasa.
- Cálculos independientes: factura abierta 100 USD, tasa del escenario 36 NIO/USD; 100 × 36 = 3.600 NIO, balance proyectado en mayo. Sin tasa, la proyección se excluye (AR proyectado 0) y se informa saldo origen 100 USD para el 20-may. Entrada manual 50 EUR sin tasa: flujo reconocido 0 y fila incompleta con 50 EUR/21-may. Las fechas caen dentro del período de mayo y son posteriores al corte 15-may.
- Capacidad de detección: la mutación que dividió en vez de multiplicar por el tipo de cambio produjo 2.777… en lugar de 3.600 y falló la assertion exacta. Mutación restaurada y diff de producción vacío.
- Determinismo/calidad: los tests reciben app/SQLite aisladas, fechas fijadas, no comparten filas y corren bajo xdist. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. Sin cambios a producto, fixtures globales, workflows o coverage.
- Commit: `c15b2c0e` (`test: verifica diagnósticos de pronóstico incompleto`).


### Revisión individual: `tests/test_cash_forecast_interperiod_reversals.py`

- Módulo: CTM/R2R, reversiones GL en el pronóstico y diferencia temporal entre anulación y reversión.
- Dependencias/componentes: app SQLite aislada por `entorno_contable_aislado`, cuentas Caja/Gasto, FY/periodos, líneas GL y `get_cash_forecast_matrix` público. El archivo originalmente verificaba helpers privados; se cambió a comprobar la matriz/flujo y saldo observables.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_cash_forecast_interperiod_reversals.py -q` — 1 passed en 10.21 s. Resultado final: 1 passed en 9.38 s. Relacionados (suite de pronóstico, GL interperíodo y conciliación bancaria): 47 passed en 25.88 s.
- Clasificación: REFACTOR el único caso. Se creó pronóstico FY2026 y se verifica mayo y junio desde la matriz. La fixture ahora es contablemente consistente: asiento original de mayo (Debe Caja100/Haber Gasto100), reversa separada de junio (Haber Caja100/Debe Gasto100), con cada línea marcada cancelada y cada reversa ligada a su original de misma cuenta. La pareja de anulación de mayo por40 y reversa del mismo período también es partida doble y queda excluida por efecto neto cero.
- Cálculos independientes: sin FX (moneda NIO y tasa 1). Mayo conserva +100 en caja; en junio la reversa aporta −100 y el balance acumulado vuelve a 0. La anulación/reversa del mismo período representa +40−40=0 y no afecta el flujo. Los vouchers de los asientos y reversas son distintos.
- Capacidad de detección: al quitar temporalmente `reversa_posterior` de `effective_gl_scope`, el pronóstico dejó de incluir el original cancelado en mayo y falló el balance esperado de +100. Mutación restaurada y diff de producción vacío.
- Determinismo/calidad: fechas, importes, libros y períodos explícitos; fixture de app SQLite aislada y xdist utilizado. Black, Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. Sin cambios productivos, fixtures globales, workflows o coverage.
- Commit: `12926e42` (`test: verifica reversas en matriz de caja`).


### Revisión individual: `tests/test_cash_forecast_link_permission.py`

- Módulo: CTM/RBAC/UI, visibilidad de enlaces y autorización para listar/comparar pronósticos y gestionar entradas.
- Dependencias/componentes: app compartida del worker, escenario contable sembrado, roles/acciones de caja, sesión autenticada de prueba y rutas HTTP reales. El parser extrae los paths de enlaces sin asumir orden de atributos HTML.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_cash_forecast_link_permission.py -q` — 2 passed en 9.25 s. Resultado final: 2 passed en 10.39 s. Relacionados con visibilidad de caja: 13 passed en 14.02 s.
- Clasificación: REFACTOR ambos casos. Mantiene la distinción entre solo `reportes` y permiso `consultar`. Sin consulta, no hay enlaces a forecast y listado/comparación/entradas responden 403. Con consulta, se muestran las tres rutas y cada una responde 200 con su contenido identificable. Se eliminó la assertion redundante de identidad entre fixtures; el escenario entrega directamente su app.
- Cálculos: no aplica. No se consultan importes ni saldos; la autorización observada es el resultado.
- Capacidad de detección: se retiró temporalmente `exige_acceso_compania(..., "consultar")` de la comparación; la ruta dio 200 al usuario sin permiso en lugar de 403 y el test falló. Fuente restaurada, diff productivo vacío.
- Determinismo/calidad: los nombres de usuario/rol usan UUID; escenario DB del worker restaura estado por test; las rutas se iteran en orden estable. Black (formato aplicado y verificado), Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. Sin cambios productivos, fixtures globales, workflows o coverage.
- Commit: `04f0ac1f` (`test: verifica permisos de enlaces de pronóstico`).


### Revisión individual: `tests/test_cash_forecast_non_finite_amount.py`

- Módulo: CTM, rechazo en alta/edición, exclusión de históricos no finitos y diagnóstico de conversiones faltantes.
- Dependencias/componentes: rutas reales de alta/edición/detalle, app SQLite restaurada por worker, `CashForecastEntry`, `ExchangeRate`, cálculo manual; el caso unitario de histórico ejecuta la suma real del helper y el caso de FX inyecta un fallo controlado de conversión.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_cash_forecast_non_finite_amount.py -q` — 4 passed en 10.87 s. Resultado final tras formato: 4 passed en 12.64 s. Validación relacionada conjunta (`tests/test_cash_forecast_*.py`, importación CTM, coerción decimal y validación de importes importados): 78 passed en 30.80 s.
- Clasificación: REFACTOR casos HTTP de alta/edición para verificar el mensaje de finitud además del redirect y la ausencia/preservación de datos. REFACTOR el detalle que antes simulaba `_lookup_exchange_rate`: elimina las tasas USD/NIO y NIO/USD realmente sembradas en el escenario y deja que el resolver real responda al GET. KEEP el cálculo de una fila histórica `Infinity` junto a una entrada finita, y el caso unitario que inyecta el fallo de conversión de USD conservando el gasto válido en NIO.
- Cálculos independientes: `Infinity` se rechaza antes de persistir; el documento previo de 125.50 NIO no cambia ante la edición inválida. Una fila histórica infinita no aporta monto, la fila finita de 25 NIO deja ingreso 25. En el escenario de FX: USD50 sin tasa se excluye/reportea y NIO20 válido queda como egreso20. En detalle: USD75.25 sin tasa no se suma, se informa con la fecha 15-dic-2026 y el importe/moneda original permanecen almacenados.
- Capacidad de detección: se desactivó temporalmente `number.is_finite()` en `coerce_decimal`; el POST de alta persistió la entrada Infinity y falló el assertion de ausencia de filas. Mutación restaurada y `git diff --exit-code -- cacao_accounting` confirmado.
- Determinismo/calidad: datos de UI en base del worker restaurada antes de cada prueba, fechas fijas y sin llamadas externas; el detalle valida ausencia real de tasas SQL. Black (formato aplicado y validado), Ruff, Flake8, mypy, pydocstyle y `git diff --check` pasan; Pylint no está instalado. Sin cambios productivos, fixtures compartidas, workflows o coverage.
- Commit: `ea3c1ef3` (`test: valida importes no finitos en pronósticos`).


### Revisión individual: `tests/test_cash_payment_source_company_scope.py`

- Módulo: CTM/RBAC, filtrado y autorización de documentos fuente de pagos por compañía.
- Dependencias/componentes: fixture SQLite aislada por prueba, dos compañías y una fuente histórica sin compañía verificable; rutas reales GET/POST, permisos de usuario y creación de pago.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_cash_payment_source_company_scope.py -q` — 21 passed en 15.15 s. Resultado final tras restaurar la mutación: 21 passed en 17.39 s. Con `tests/test_payment_reference_requires_relation.py`: 26 passed en 18.71 s.
- Clasificación: KEEP 20 casos; REFACTOR 1 caso de POST rechazado para también comprobar que no se persiste evidencia GL parcial. Se mantienen diferenciados fuente ajena, fuente mixta (incluida la autorizada), fuente sin compañía, fuente autorizada, precedencia del formulario sobre parámetros de consulta y 15 formas malformadas del payload.
- Contratos: ninguna fuente de otra compañía o sin compañía verificable se expone ni acepta; la solicitud mixta se rechaza antes de renderizar datos autorizados; POST utiliza la selección del formulario; payload inválido o fuente no verificable no crea pago, aplicación, relación ni asiento GL.
- Cálculos: el POST rechazado usa orden de 25 NIO y solicitud por 25 NIO; no se registra ningún importe. No se altera cifra contable ni expectativa monetaria.
- Capacidad de detección: se retiró temporalmente la guarda `exige_acceso_compania` de la ruta. El GET de fuente Beta respondió 200 en lugar de 403 y el caso falló en la assertion de status. Guarda restaurada; `git diff -- cacao_accounting` vacío.
- Determinismo/calidad: DB en memoria dedicada a cada escenario, fechas fijas y sin estado compartido. Pruebas del archivo y relacionadas en xdist pasan. Black (check), Ruff, Flake8, mypy, pydocstyle, complexipy y Bandit pasan; Pylint no está instalado en `.venv`. Sin cambios a producto, fixtures globales, workflows o política de coverage.
- Commit: `f974877a` (`test: protege ledger en pagos multiempresa`).


### Revisión individual: `tests/test_cash_reports_visibility.py`

- Módulo: CTM/RBAC, navegación de reportes bancarios por permiso `reportes`.
- Dependencias/componentes: SQLite de worker restaurada por prueba, rol con `access=False` y `view=True`, rutas y plantilla reales del módulo de caja.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_cash_reports_visibility.py -q` — 2 passed en 11.42 s. Resultado final tras restaurar la mutación: 2 passed en 9.44 s. Grupo con `test_cash_forecast_link_permission.py` y `test_cash_action_visibility.py`: 6 passed en 14.84 s.
- Clasificación: REFACTOR ambos casos. El caso positivo ahora afirma HTTP 200 y presencia de los dos reportes; el negativo afirma HTTP 200 y ausencia de ambos enlaces. Se conserva la distinción entre `reportes` y acceso general.
- Contrato: usuario con permiso de reportes ve resumen y detalle; usuario sin ese permiso no recibe ninguno de los enlaces, aunque la página de caja sí está disponible.
- Cálculos: no aplica.
- Capacidad de detección: se reemplazó temporalmente la condición de plantilla por una condición siempre verdadera. El caso sin permiso falló al encontrar el resumen; plantilla restaurada y diff productivo vacío.
- Determinismo/calidad: usuarios y roles reciben sufijos UUID; el fixture autouse restaura la base por prueba; fechas y datos no dependen del orden. Black/Ruff/Flake8/mypy/pydocstyle/complexipy/Bandit pasan; Pylint no está instalado. Sin cambios a producto, fixtures globales, workflows o cobertura.
- Commit: `b4ec2283` (`test: completa visibilidad reportes caja`).


### Revisión individual: `tests/test_cash_transfer_form.py`

- Módulo: CTM, transferencia interna y notas de débito/crédito bancarias.
- Dependencias/componentes: cuentas bancarias reales en SQLite del worker, rutas HTTP, modelo PaymentEntry y numeración externa; solo el caso de fallo controlado simula el error del asignador de identificadores.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_cash_transfer_form.py -q` — 9 passed en 12.94 s. Resultado final tras restaurar la mutación: 9 passed en 10.60 s. Grupo relacionado de transferencia, moneda, conciliación y tipo de pago: 33 passed en 15.94 s.
- Clasificación: KEEP 5; REFACTOR 4 casos de rechazo para comparar los conteos previos/posteriores de PaymentEntry, PaymentReference, DocumentRelation de pago y GLEntry de pago. Se conservan casos distintos de validación inicial, autorización, fallo después del flush, datos presentados de nuevo y referencias de notas.
- Contratos: rechazo sin evidencia parcial; referencia externa de transferencia y notas se persiste como dato informativo; `external_number` JSON heredado se admite; referencias externas repetidas no son identificadores únicos; notas no consumen contadores de secuencia.
- Cálculos: transferencia del caso usa NIO→NIO con tasa 1; 100 NIO × 1 = 100 NIO. La expectativa `paid_amount=100` es exacta; no hay tasa cruzada ni redondeo adicional en este escenario.
- Capacidad de detección: se quitó temporalmente el rollback ante ValueError. El test de fallo de numeración encontró un PaymentEntry residual (conteos cambiaron de 0 a 1) y falló. Se restauró el rollback; diff productivo vacío.
- Determinismo/calidad: IDs de cuentas, usuarios y referencias usan UUID; la base se restaura por prueba. Black/Ruff/Flake8/mypy/pydocstyle/complexipy/Bandit pasan; Pylint no está instalado. Sin cambios a producto, fixtures globales, workflows o política de coverage.
- Commit: `01997442` (`test: verifica atomicidad en transferencias`).


### Revisión individual: `tests/test_cash_transfer_list_currency.py`

- Módulo: CTM, presentación de transferencias internas multi-moneda.
- Dependencias/componentes: listado HTTP real, transferencia y cuenta destino persistidas en la DB del worker, catálogo de monedas con precisiones distintas.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_cash_transfer_list_currency.py -q` — 2 passed en 9.49 s. Final tras restaurar la mutación: 2 passed en 10.45 s. Grupo con formulario, duplicados, reconciliación de pierna EUR y reconciliación por lote: 18 passed en 15.42 s.
- Clasificación: REFACTOR los dos casos. Un parser de HTML estándar localiza la fila por número de documento y compara la celda visible de importes, limitando las assertions al registro creado. Se quitan búsquedas globales que podían coincidir con otras áreas del listado.
- Contratos: los importes de origen/destino se muestran separados con moneda propia; escala de cada pierna procede del catálogo de monedas, no de la precisión almacenada en el decimal.
- Cálculos: caso 1: 100 USD × 36.5 NIO/USD = 3,650 NIO; no se suman monedas heterogéneas. Caso 2: USD 100.5000 se presenta a dos decimales como 100.50; moneda destino configurada a cero decimales con 12,345.0000 se presenta como 12,345.
- Capacidad de detección: se cambió temporalmente la moneda de destino por la de origen. La fila mostró `3,650.00 USD` en lugar de NIO y el test falló. Plantilla restaurada; diff productivo vacío.
- Determinismo/calidad: sufijos UUID únicos, filas seleccionadas por su documento y cleanup limitado a las filas propias; fixture autouse restaura DB por caso. Black/Ruff/Flake8/mypy/pydocstyle/complexipy/Bandit pasan; Pylint no está instalado. Sin cambios a producto, fixtures globales, workflows o cobertura.
- Commit: `430f1c8c` (`test: acota importes por fila de transferencia`).


### Revisión individual: `tests/test_cash_validation_cluster.py`

- Módulo: CTM, selección de periodicidad de pronóstico semanal o mensual.
- Dependencias/componentes: `FiscalYear` del fixture, servicio `generate_periods` y ruta real de creación del pronóstico; SQLite de worker restaurada por prueba.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_cash_validation_cluster.py -q` — 10 passed en 12.31 s. Resultado final tras restaurar la mutación: 10 passed en 11.49 s.
- Clasificación: KEEP los diez casos parametrizados. Los tres valores no soportados prueban rechazo de dominio; weekly y monthly prueban períodos completos y sin huecos; pruebas de ruta validan que solicitudes inválidas no persisten y que ambas opciones soportadas crean un borrador.
- Contratos/cálculos: FY2026 es 01-ene–31-dic (365 días). Semanas consecutivas de hasta siete días requieren ceil(365/7)=53 períodos; mensual requiere 12 períodos; el primero termina el 7-ene o 31-ene respectivamente, con continuidad diaria hasta 31-dic. `annual`, `daily` y valor desconocido deben rechazarse.
- Capacidad de detección: inversión temporal del predicado para rechazar weekly/monthly hizo fallar los dos casos válidos por `ValueError`; servicio restaurado y archivo vuelve a pasar.
- Determinismo/calidad: fechas de FY fijas, versión con UUID, fixture autouse repone la DB. No depende de orden ni del número de workers. Archivo sin cambios y sin reducción de cobertura; sin cambios productivos, fixtures globales, workflows ni exclusiones.
- Commit: sin commit de pruebas porque no hizo falta modificar el archivo; queda registrado en el commit de progreso asociado.


### Revisión individual: `tests/test_catalog_inactive_creation.py`

- Módulo: administración de catálogos: impuestos, plantillas fiscales y listas de precios.
- Dependencias/componentes: endpoints de creación reales, módulos y usuario admin del fixture, filas SQLAlchemy persistidas; fixture habilita el módulo admin para estos flujos.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_catalog_inactive_creation.py -q` — 6 passed en 9.16 s. Final tras restaurar mutación: 6 passed en 12.46 s.
- Clasificación: KEEP los seis escenarios. Cada modelo tiene caso separado de checkbox marcado/desmarcado; el estado se valida en la fila guardada tras el redirect.
- Contratos: sin `is_active` el registro creado queda inactivo; checkbox `on` persiste activo en Tax, TaxTemplate y PriceList.
- Cálculos: no aplica; los valores de tasa/moneda son datos mínimos válidos, no cálculos sometidos a prueba.
- Capacidad de detección: se fijó temporalmente `Tax.is_active=True` al crear. El caso sin checkbox recibió True y falló su assertion; el código productivo fue restaurado y el archivo volvió a pasar.
- Determinismo/calidad: UUID para nombres, el fixture autouse restaura el estado de base por prueba y cleanup se limita al prefijo QA3. Archivo sin cambios ni reducción de coverage; sin modificaciones a producto o workflows. Pylint no está instalado en el entorno.
- Commit: sin commit de pruebas, pues no se requirió modificar el archivo; registro en commit de progreso.


### Revisión individual: `tests/test_catalog_loading_transaction.py`

- Módulo: configuración inicial y contabilidad, carga de catálogo y creación atómica de compañía.
- Dependencias/componentes: SQLite in-memory aislada por app, CSV temporal, `cargar_catalogos`, `finalize_setup`, `Accounts`, `Entity` y `Book`; el fallo de mapeo se inyecta tras comprobar cuentas ya cargadas.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_catalog_loading_transaction.py -q` — 3 passed en 11.66 s. Resultado final tras restaurar mutación: 3 passed en 10.36 s. Grupo de catálogo y setup relacionado: 39 passed en 20.01 s.
- Clasificación: REFACTOR el caso `cargar_catalogos`: antes solo consultaba ausencia después de rollback, lo que no demostraba que el loader hubiera cargado nada. Ahora exige exactamente `(1101, Caja)` y `(1102, Bancos)` antes del rollback y que ya no haya cuentas para la entidad después. KEEP alta CSV seleccionado y rollback de Entity/Book/Accounts ante fallo posterior.
- Contratos: `cargar_catalogos` agrega cuentas a la transacción del caller y no confirma por cuenta propia; `finalize_setup` usa el catálogo seleccionado y revierte todas las filas de la compañía si una fase posterior falla.
- Cálculos: no aplica.
- Capacidad de detección: commit temporal añadido al final de `cargar_catalogos` hizo que `session.in_transaction()` fuera False; el caso falló. Fuente restaurada; diff de producto vacío.
- Determinismo/calidad: CSV reside en `tmp_path`; cada app usa SQLite aislada; fallos monkeypatch específicos y restaurados. Black/Ruff/Flake8/mypy/pydocstyle/complexipy/Bandit pasan; Pylint no está instalado. Sin cambios a producto o workflows.
- Commit: `e0ffaf1f` (`test: valida transacción del catálogo`).


### Revisión individual: `tests/test_catalog_onboarding_without_entities.py`

- Módulo: R2R/contabilidad, onboarding para catálogos de unidades y proyectos sin compañía configurada.
- Dependencias/componentes: rutas HTTP reales, templates de unidad/proyecto, cliente admin; el test controla únicamente el estado del global de Jinja `entidades_creadas` para representar ausencia de entidades.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_catalog_onboarding_without_entities.py -q` — 3 passed en 9.55 s. Resultado final después de eliminar la prueba estructural: 2 passed en 8.81 s. Suite relacionada con formularios y aislamiento de catálogos: 29 passed en 22.02 s.
- Clasificación: KEEP los dos casos parametrizados de rutas reales; REMOVE la prueba que recorrió todos los `.html` con regex para buscar uso de una cadena/función sin paréntesis. La prueba estructural no renderizaba páginas ni verificaba efectos visibles.
- Contratos: sin entidades se ofrece crear la primera entidad, se muestra el mensaje de onboarding y no se muestra el botón de crear unidad/proyecto que requiere una compañía.
- Cálculos: no aplica.
- Capacidad de detección: se sustituyó temporalmente `entidades_creadas()` por `entidades_creadas` en la plantilla de unidades. La función truthy hizo aparecer “Nueva Unidad” y el caso real de ruta falló. Plantilla restaurada.
- Determinismo/calidad: el estado Jinja se restaura en `finally` y se limpia el cache; bases de worker aisladas. Black/Ruff/Flake8 pasan; se ejecutará el lint completo antes del commit. Sin cambios productivos ni a workflows; coverage de lógica crítica permanece protegida por pruebas HTTP.
- Commit: `6ad45bf1` (`test: elimina inspección estática de templates`).


### Revisión individual: `tests/test_check_template_account_scope_1342.py`

- Módulo: CTM/impresión, selección de plantilla de cheque por cuenta bancaria.
- Dependencias/componentes: `PrintService.resolve_template` real, plantillas y cuentas bancarias persistidas en SQLite; sin mocks.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_check_template_account_scope_1342.py -q` — 2 passed en 8.39 s. Final tras restaurar mutación: 2 passed en 9.14 s.
- Clasificación: KEEP ambos contratos: rechazar plantilla específica ligada a una cuenta distinta; aceptar la propia y una plantilla genérica de compañía.
- Contratos: una plantilla de cheque de una cuenta no puede imprimirse/seleccionarse para otra; plantilla genérica sigue disponible para cuentas de la compañía.
- Cálculos: no aplica.
- Capacidad de detección: se retiró temporalmente la guarda de coincidencia de `bank_account_id`; la plantilla cruzada se resolvió y el caso falló porque no se lanzó `PrintTemplateNotFoundError`. Servicio restaurado, diff productivo vacío.
- Determinismo/calidad: base de SQLite por worker restaurada por test, códigos de plantilla con UUID; cuentas por caso aislado. Archivo sin cambios y sin cambio de cobertura; sin cambio a producto, fixtures compartidas o workflows.
- Commit: no hay commit de pruebas; estado registrado en el commit de progreso asociado.


### Revisión individual: `tests/test_cli_redis_status.py`

- Módulo: CLI del sistema, reporte de disponibilidad del caché Redis.
- Dependencias/componentes: comando público `cacaoctl status` invocado con `CliRunner`; Flask app del fixture; Redis es dependencia externa sustituida con clientes controlados y la conexión DB se fija como disponible.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_cli_redis_status.py -q` — 3 passed en 9.94 s. Resultado final tras restaurar mutación: 3 passed en 10.03 s. Todos los `tests/test_cli_*.py`: 9 passed en 16.68 s.
- Clasificación: REFACTOR los tres casos para ejercitar el comando público y su salida, en lugar de llamar directamente `_redis_status`. Se conserva control de “No configurado”, “Conectado” y “No disponible”; el caso no configurado falla si el comando intenta contactar Redis.
- Contratos: el comando distingue caché local/no configurada de Redis conectado y Redis caído; el sistema no debe asumir conectividad cuando no usa Redis.
- Cálculos: no aplica.
- Capacidad de detección: se desactivó temporalmente el manejo de cache type no Redis. El comando reportó “Configurado sin URL” en lugar de “No configurado” y el caso CLI falló. Código restaurado, diff productivo vacío.
- Determinismo/calidad: no accede a Redis ni a DB reales; mocks limitados a infraestructura externa; configuración global restaurada por `monkeypatch`. Archivo sin cambios de dependencia; Black/Ruff/Flake8 pasan. Sin cambios de producto, workflow o cobertura.
- Commit: `155ce109` (`test: valida estado Redis desde CLI`).


### Revisión individual: `tests/test_cli_seed_idempotent.py`

- Módulo: CLI/setup, carga idempotente del seed demo y su señal de finalización.
- Dependencias/componentes: `cacaoctl db seed` real vía `CliRunner`, app SQLite worker, `CacaoConfig`/`Entity`; se simulan únicamente las etapas costosas de datos demo o el error controlado en las pruebas que no deben ejecutarlas.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_cli_seed_idempotent.py -q` — 6 passed en 15.26 s. Suite CLI conjunta `tests/test_cli_*.py`: 9 passed en 16.68 s. Final tras restaurar mutación: 6 passed en 15.61 s.
- Clasificación: KEEP los seis casos: estado ya completo no recarga; CACAO sin señal se rechaza sin reintento ambiguo; una excepción no marca completado; `--force` autoriza ejecución; marcar completo es idempotente; y `dev_data` marca solo después de ambas etapas.
- Contratos: el seed solo declara éxito con señal persistida; no duplica datos ya completados ni reanuda silenciosamente una base ambigua; fuera de testing requiere `--force`.
- Cálculos: no aplica.
- Capacidad de detección: se omitió temporalmente la guarda `_demo_seed_presente`. `dev_data` se ejecutó y disparó el sentinel; `db seed` terminó con código 1 en vez de éxito idempotente. Código restaurado, diff productivo vacío.
- Determinismo/calidad: `semilla_limpia` restablece entidad/señal, tests de CLI controlan los datos de entrada y los fallos con monkeypatch; sin dependencia externa. Archivo sin cambios, no se reduce cobertura ni se cambia workflows.
- Commit: sin commit de pruebas, queda en el commit de progreso asociado.


### Revisión individual: `tests/test_close_recurring_status_i18n_1814.py`

- Módulo: R2R, traducciones de estados del cierre mensual, asientos recurrentes y frecuencia.
- Dependencias/componentes: gettext/Babel con catálogo `.mo` compilado, `force_locale("en")`, página real de detalle de plantilla recurrente con historial `reversed`.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_close_recurring_status_i18n_1814.py -q` — 24 passed en 11.86 s. Resultado final tras restaurar mutación: 23 passed en 10.77 s. Grupo con replay de cierre y enlace de aplicaciones recurrentes: 29 passed en 15.33 s.
- Clasificación: REFACTOR 21 casos que inspeccionaban y parseaban `messages.po` para comprobar traducciones: ahora llaman gettext en inglés y validan la traducción efectivamente resuelta. REMOVE el smoke test redundante que repetía tres etiquetas. KEEP detalle de aplicación `Reversed` sin exponer `reversed` y etiqueta `Monthly` de la frecuencia.
- Contratos: los 12 mensajes visibles de cierre y 9 de estados recurrentes tienen traducciones funcionales; los estados de plantilla e historial aparecen localizados en la página.
- Cálculos: no aplica.
- Capacidad de detección: se compiló temporalmente `En progreso` como “Incorrect translation” en un MO aislado y se sustituyó el MO mientras se ejecutaba la prueba. El caso falló con “Incorrect translation” vs “In progress”; el MO original se restauró byte por byte y `git diff --exit-code` confirmó que el catálogo permanente no cambió.
- Determinismo/calidad: locale forzado, SQLite app propia y fixture cierra el engine; sin acceso externo. Black/Ruff/Flake8 pasan; se ejecutará lint completo antes del commit. Sin cambios a producto o workflow.
- Commit: `4e1d0c4f` (`test: verifica etiquetas i18n con gettext`).


### Revisión individual: `tests/test_cloud_admin_company_scope.py`

- Módulo: RBAC/Compras Cloud; alcance de órdenes de compra y proveedores por `UserCompanyAccess`.
- Dependencias/componentes: app Flask y SQLite en memoria por fixture; dos compañías con proveedor/orden propios; cliente de sesión Flask; servicios y rutas reales. IDs con UUID para evitar colisiones en ejecución paralela.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_cloud_admin_company_scope.py -q` — 3 passed en 10.77 s. Resultado final con código restaurado: 3 passed en 11.01 s. Archivos relacionados de lectura de terceros, gestión de terceros y alcance temporal S2P: 61 passed.
- Clasificación: REFACTOR las dos pruebas de listados para afirmar HTTP 200 antes de interpretar ausencia/presencia de datos; así una respuesta técnica errónea no puede confundirse con una lista correctamente vacía. KEEP el rechazo de `?company=beta` y aceptación de Alpha, verificando ambas listas. Inicial 3, final 3.
- Contratos: admin Cloud sin asignaciones no ve ninguna compañía; con concesión explícita a Alpha solo aparecen orden/proveedor Alpha; query param de compañía no autorizada devuelve 403. `AGENTS.md` establece aislamiento por asignación explícita en modo Cloud; Desktop conserva otro comportamiento.
- Cálculos: no aplica.
- Capacidad de detección: se sustituyó temporalmente `explicit_company_grants()` por compañías visibles Alpha/Beta, simulando omisión del filtro Cloud. El caso sin asignaciones falló porque la respuesta incluyó `OC-A-<suffix>`. `services.py` restaurado inmediatamente y `git diff --exit-code -- cacao_accounting/compras/services.py` pasó.
- Determinismo/calidad: SQLite aislado, identificadores UUID, sin estado compartido; `pytest -n auto` pasa. Black, Ruff, Flake8, mypy, pydocstyle, complexipy y Bandit pasan. Pylint no disponible (`No module named pylint`). Sin cambios a código productivo, fixtures globales ni workflows.
- Commit: `c04a41b8` (`test: valida listados Cloud de compras`).


### Revisión individual: `tests/test_collaboration_task_company_revocation.py`

- Módulo: colaboración Cloud/RBAC; visibilidad, conteo y transición de tareas asignadas por compañía y permiso de módulo.
- Dependencias/componentes: app Flask SQLite por archivo; compañías Alfa/Beta, `DeliveryNote`, usuarios, roles y concesiones explícitas; rutas `/tasks/my`, `open_task_count` y `update_task_status` reales. IDs UUID, sin servicios externos.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_collaboration_task_company_revocation.py -q` — 8 passed en 12.86 s. Posterior: 7 passed en 12.83 s. Grupo relacionado `tests/test_collaboration_task_recipients_scope.py`: 11 passed en 15.05 s.
- Clasificación individual: KEEP los casos de visibilidad inicial, revocación, retirada de rol, documento sin compañía real, filtros tras revocación y rechazo de cambio de estado sobre documento huérfano. REFACTOR el caso del filtro de compañía y el de documento de otra compañía, afirmando además status HTTP 200 para evitar confundir error con ausencia de tarea. REMOVE `test_open_task_count_resolves_documents_in_bulk`: verificaba que no se llamara a `get_document` (detalle interno) y repetía el resultado funcional del contador que ya afirman los casos de acceso/revocación/rol/documento inválido. Inicial 8; final 7.
- Contratos/cálculos: la bandeja y badge respetan concesiones actuales y permiso del módulo; filtros no recuperan tareas revocadas; una tarea sin compañía, con compañía distinta a su documento o con documento no resoluble no expone metadatos ni permite cambiar estado. Cálculos monetarios: no aplica.
- Hallazgo en pruebas: docstring del módulo decía que tareas sin compañía se conservaban, mientras servicio y pruebas las ocultan de la bandeja; texto corregido para describir contrato observable.
- Capacidad de detección: se sustituyó temporalmente el alcance autorizado por todas las compañías del fixture. Tras revocar Alpha, la prueba mostró `Tarea Alfa <suffix>` y falló. Servicio original restaurado; `git diff --exit-code -- cacao_accounting/collaboration_service.py` pasó.
- Determinismo/calidad: datos por SQLite aislado, IDs UUID; xdist final pasó. Black, Ruff, Flake8, mypy, pydocstyle, complexipy y Bandit pasan. Pylint no disponible (`No module named pylint`). Sin cambios productivos, globales o de workflows.
- Commit: `4aafd523` (`test: depura contratos de tareas colaborativas`).


### Revisión individual: `tests/test_collaboration_task_recipients_scope.py`

- Módulo: colaboración Cloud/RBAC; selector de asignados y validación de destinatarios al crear una tarea documental.
- Dependencias/componentes: ruta real de detalle `/sales/delivery-note/<id>`, wrapper público `collaboration_active_users` y POST API; Flask/SQLite aislado, roles de Ventas e Inventario, acceso a Alpha/Beta.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_collaboration_task_recipients_scope.py -q` — 4 passed en 10.73 s. Final: 4 passed en 10.15 s. Con el archivo de revocación relacionado: 11 passed en 12.35 s.
- Clasificación: REFACTOR los cuatro escenarios/infraestructura: el fixture original carecía de un usuario de Beta con permiso de Inventario, de modo que mutar el filtro de compañía no producía falsos positivos porque ningún destinatario era elegible para ese módulo. Se agregó `beta_inventory`; selector y wrapper ahora ejercitan un candidato real fuera de alcance. La creación deniega por separado a `beta_inventory` (compañía no concedida, módulo permitido) y `alpha_no_module` (compañía permitida, módulo no permitido), confirma que no hay tareas persistidas y luego permite a `alpha_inventory`. Inicial/final: 4/4.
- Contratos/cálculos: el destinatario del selector debe tener simultáneamente acceso explícito a la compañía y permiso para el módulo propietario; API revalida ambas condiciones y no persiste tarea denegada. Cálculos: no aplica.
- Capacidad de detección: una primera mutación del filtro de compañía sobrevivió antes de corregir el fixture; se registró como brecha, no como evidencia positiva. Con candidato Beta elegible añadido, la misma mutación hizo aparecer `beta_inventory` en el selector y el caso falló. Servicio productivo restaurado y `git diff --exit-code -- cacao_accounting/collaboration_service.py` pasó.
- Determinismo/calidad: UUID y base SQLite por fixture; xdist final pasó. Black, Ruff, Flake8, mypy, pydocstyle, complexipy y Bandit pasan. Pylint no disponible (`No module named pylint`). Sin cambios al producto ni workflows.
- Commit: `f27cf446` (`test: asegura destinatarios de tareas por alcance`).


### Revisión individual: `tests/test_commercial_lists_currency.py`

- Módulo: O2C/S2P; presentación de moneda transaccional en listados de órdenes, cotizaciones, recepciones, facturas, notas de crédito, landed cost y entregas.
- Dependencias/componentes: 11 rutas Flask reales con SQLite; documentos de compra/venta en USD y EUR, monedas con dos decimales y usuario con acceso Cloud a la compañía. Sin mocks.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_commercial_lists_currency.py -q` — 11 passed en 13.86 s. Resultado final con código restaurado: 11 passed en 15.64 s.
- Clasificación: REFACTOR los 11 casos parametrizados. Antes buscaban dos cadenas en cualquier parte del HTML, lo que no probaba que los documentos ni sus importes fueran correctos. Ahora cada caso localiza la fila por número de documento y valida en esa misma fila su total y moneda esperados. Inicial/final: 11/11.
- Contrato/cálculo independiente: para cada documento, `grand_total=Decimal("100")`, moneda transaccional USD o EUR configurada a dos decimales; la pantalla debe conservar la moneda de origen y mostrar `USD 100.00` o `EUR 100.00`. No se espera conversión a NIO ni se aplica tasa de cambio en un listado que presenta el total transaccional.
- Capacidad de detección: la plantilla de órdenes se alteró temporalmente para presentar NIO; el caso `/buying/purchase-order/list` falló en la fila `PO-usd` aunque el HTML aún contuviera otros importes. Plantilla restaurada inmediatamente y `git diff --exit-code` confirmó que no quedan cambios de template/producto.
- Determinismo/calidad: fixture de app/base aislada; fechas fijas; xdist final pasó. Black, Ruff, Flake8, mypy, pydocstyle, complexipy y Bandit pasan. Pylint no disponible (`No module named pylint`). Sin cambios a producto o workflow.
- Commit: `dccfd8d6` (`test: vincula moneda al documento listado`).


### Revisión individual: `tests/test_company_party_preferences_cleanup.py`

- Módulo: compras/ventas y Document Flow; configuración comercial de relación tercero-compañía y resolución de moneda transaccional.
- Dependencias/componentes: app SQLite por test; servicio real de configuración de tercero y `currency_resolver`; `SimpleNamespace` solo representa el documento fuente mínimo para resolver moneda.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_company_party_preferences_cleanup.py -q` — 5 passed en 9.14 s. Final: 3 passed en 14.41 s. Módulos relacionados de moneda, precios de tercero, validación de configuración y cuentas de control: 96 passed en 19.77 s.
- Clasificación individual: REMOVE `test_removed_preferences_are_not_part_of_the_model` (assertea existencia/ausencia de atributos ORM sin flujo observable) y `test_currency_resolver_has_no_dead_party_currency_reader` (solo comprueba que un helper ya no existe). KEEP rechazo de parámetro obsoleto, round-trip de relación y configuración comercial mediante upsert/lector y resolución source/user/company. Inicial 5, final 3. Cobertura estructural retirada; permanece el contrato observable de moneda y los valores comerciales activos.
- Contratos/cálculo independiente: configuración vigente persiste y se lee por la compañía; moneda fuente USD prevalece y no admite conflicto EUR; sin fuente se acepta moneda seleccionada EUR; sin selección se usa moneda funcional NIO. Todas tienen base NIO explícita. No hay conversión ni importe en estas pruebas, por lo que no aplica cálculo monetario/tasa.
- Capacidad de detección: se alteró temporalmente el resolver para permitir que la selección del usuario reemplazara fuentes. El caso falló porque no lanzó `DocumentFlowError` para fuente USD/selección EUR. Resolver restaurado inmediatamente y `git diff --exit-code -- cacao_accounting/document_flow/currency_resolver.py` pasó.
- Determinismo/calidad: SQLite aislado y sin servicios externos; xdist final pasó. Black, Ruff, Flake8, mypy, pydocstyle, complexipy y Bandit pasan; Pylint no está instalado. Sin cambios productivos o de workflow.
- Commit: `8bdb5518` (`test: elimina assertions estructurales de terceros`).


### Revisión individual: `tests/test_compose_postgres_stack.py`

- Módulo: integración opt-in de despliegue PostgreSQL/Compose (`deploy`), fuera de la ejecución unitaria habitual. Contrato: levantar PostgreSQL 16, Redis y app; confirmar esquema/migración; servir el formulario real de login; apagar contenedores conservando volúmenes.
- Dependencias/componentes: Docker Compose o Podman Compose, daemon OCI y build de imagen. Fixture `tmp_path`, proyecto/credenciales aleatorios, DB PostgreSQL y Redis reales; sin mocks.
- Resultado base normal: `.venv/bin/python -m pytest -n auto tests/test_compose_postgres_stack.py` — 1 skipped en 11.04 s por `RUN_DEPLOY_TESTS`. Opt-in antes del refactor, Podman 6.2.1: primero no pudo resolver `redis:7-alpine` en modo no interactivo; con alias temporal, el binding fijo `80:80` chocó con Nginx preexistente (1 failed). El cleanup dejó los dos volúmenes aislados y eliminó contenedores/red.
- Clasificación: REFACTOR la única prueba, manteniendo el escenario. Reserva un puerto host efímero y construye un Compose temporal único bajo la raíz del repo para conservar la resolución del contexto `.` y del Dockerfile; verifica ese binding; comprueba los campos `usuario` y `acceso` del HTML de login; exige cantidad de tablas > 0 y revisión Alembic presente; limpia salida con todos los secretos incluso en timeout; comprueba que `down` tuvo éxito y conserva volúmenes solo si `up` completó.
- Resultado final: opt-in real con `.venv`/Podman Compose, PostgreSQL 16.16 y Redis 7 — 1 passed en 122.66 s bajo `pytest -n auto`; se usó alias Podman temporal `redis` → `docker.io/library/redis`, retirado al terminar y no versionado. Corrida normal final — 1 skipped en 7.58 s. La prueba preserva xdist mediante puerto, proyecto, entorno y archivo Compose exclusivos.
- Cálculos: no aplica. No se modificaron producto, Docker Compose original ni workflows. Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint no está instalado. El workflow Python no activa esta prueba de despliegue.
- Commit: `1546dcc7` (`test: aísla puerto del stack PostgreSQL`, `Refs: 2346`).


### Revisión individual: `tests/test_concurrency_seed_contract.py`

- Módulo: infraestructura de QA de concurrencia/contabilidad; semilla común consumida por varios módulos de concurrencia y lock PostgreSQL.
- Dependencias/componentes: importa `_seed` de `test_purchase_receipt_return_cancel_postgresql.py`; app SQLite aislada con `StaticPool`; verifica entidades, libro/periodo, catálogo de cuentas, defaults, UOM, artículo y bodega persistidos. No ejecuta locks/concurrencia PostgreSQL.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_concurrency_seed_contract.py -q` — 3 passed en 8.64 s. Final después de mutación restaurada: 3 passed en 9.90 s.
- Clasificación: KEEP los tres contratos de fixture. El primero conserva datos fijos que el conjunto de escenarios de lock consume; el segundo valida clases contables y vínculos del plan para poder postear; el tercero crea dos compañías con sufijos distintos en una misma base y verifica independencia de libros/cuentas. Ninguno se limita a inspeccionar existencia de helpers; se observan datos persistidos. Inicial/final 3.
- Cálculos/contabilidad: no hay importes calculados. Se valida clasificación contable de cuentas (cash, bank, receivable, payable, stock, bridge, tax, income, expense), defaults y cuenta de inventario por bodega; cada referencia debe apuntar a cuenta de naturaleza esperada. La prueba no sustituye la validación de asientos de los flujos consumidores.
- Capacidad de detección: se cambió temporalmente `default_expense` a la cuenta de ingreso. `test_siembra_provee_el_plan_contable_completo_para_postear` falló en la asociación del gasto. Se restauró inmediatamente `test_purchase_receipt_return_cancel_postgresql.py`; `git diff --exit-code` confirmó restauración.
- Determinismo/limitaciones: base SQLite en memoria, `StaticPool`, app context limpiado y engine cerrado; xdist pasó. Esta prueba de fixture no certifica semántica de locks en PostgreSQL; corresponde a sus consumidores con marcador `database`. Archivo sin cambios, por lo que no requiere linter. Sin cambios de producto/workflow.
- Commit: `e8c8fcec` (`docs: registra auditoría de semilla concurrency`).


### Revisión individual: `tests/test_config_env_bool.py`

- Módulo: configuración; interpretación de variables booleanas que habilitan/deshabilitan comportamiento del sistema.
- Dependencias/componentes: `env_bool` de `config.py`, entorno del proceso controlado/restaurado por `monkeypatch`; no requiere Flask app, DB ni servicios externos.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_config_env_bool.py -q` — 14 passed en 8.35 s. Final tras formato Black: 13 passed en 12.26 s. Con flags, clave de configuración y esquema legacy relacionados: 21 passed en 15.32 s.
- Clasificación: KEEP los 12 casos de representaciones verdaderas/falsas y el default cuando la variable falta. REMOVE `test_tracking_de_sqlalchemy_es_booleano`: solo comprobaba el valor literal de un elemento del diccionario de configuración, sin validar comportamiento funcional; sus imports quedaron limpios. Inicial 14, final 13.
- Contrato: variantes normalizadas verdaderas (`true`, `1`, `yes`, `on`, `y`), valores falsos (`false`, `0`, `no`, `off`, vacío), y default explícito cuando falta la variable. Cálculos contables/financieros: no aplica.
- Capacidad de detección: `_TRUE_VALUES` se alteró temporalmente para aceptar `no`; `test_valores_falsos[no]` falló al obtener `True`. `config.py` se restauró inmediatamente y `git diff --exit-code -- cacao_accounting/config.py` pasó.
- Determinismo/calidad: `monkeypatch` aísla entorno por caso; `pytest -n auto` final pasa. Black, Ruff, Flake8, mypy, pydocstyle, complexipy y Bandit pasan. Pylint no instalado. Sin cambios a producto o workflow.
- Commit: `140bb06d` (`test: elimina assertion estática de configuración`).


### Revisión individual: `tests/test_config_key_legacy_schema_1697.py` (eliminado)

- Módulo: configuración persistida; tres pruebas reescribían `cacao_config` para simular un esquema viejo sin restricción única.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_config_key_legacy_schema_1697.py -q` — 3 passed en 15.06 s. Tras retirar la suite legacy, pruebas del esquema vigente (`test_config_key_uniqueness.py`, `test_setup_config_guard.py`, `test_config_test_flags.py`) — 11 passed en 15.79 s. No existe ruta de test que ejecutar después de eliminar el archivo.
- Clasificación: REMOVE los tres casos: (1) writer contra tabla reconstruida sin unique, (2) get-or-create contra mismo esquema y (3) arranque sobre tabla antigua. Cada caso depende explícitamente de una forma histórica de esquema. `AGENTS.md` establece `create_all()` desde modelos como única fuente y prohíbe pruebas de compatibilidad histórica hasta autorización expresa.
- Contrato conservado: la unicidad y la escritura idempotente en el esquema actual creado desde modelos siguen verificadas por las pruebas relacionadas, incluida la defensa de la restricción y los escritores de configuración/setup. No se redujo cobertura de lógica crítica soportada.
- Cálculos: no aplica. Hallazgos de producto: ninguno; no se alteró `config_values.py` ni el verificador de esquema.
- Determinismo/alcance: archivo creaba SQLite aislado pero eliminaba/recreaba manualmente la tabla tras `create_all`, contrariando la política de base de datos vigente. Los workflows permanecen intactos. Black, Ruff, Flake8, mypy, pydocstyle, complexipy y Bandit pasan; Pylint no está instalado.
- Commit: `713def17` (`test: retira pruebas de esquema histórico`).


### Revisión individual: `tests/test_config_key_uniqueness.py`

- Módulo: configuración persistida; unicidad real de claves y actualización idempotente mediante escritores de configuración y setup.
- Dependencias/componentes: app Flask SQLite en memoria, tablas creadas desde modelos; `set_config_value`, `set_setup_value` y restricción SQLAlchemy real. No mocks.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_config_key_uniqueness.py -q` — 3 passed en 8.81 s. Resultado final tras restaurar mutación: 3 passed en 9.48 s. Con `test_setup_config_guard.py` y flags de config: 11 passed previamente.
- Clasificación: KEEP los tres casos: DB rechaza duplicados, el upsert de configuración mantiene una fila con valor actualizado, y el escritor de setup conserva la misma garantía. Son contratos separados de almacenamiento y no solo pruebas de existencia del constraint. Inicial/final 3.
- Cálculos: no aplica.
- Capacidad de detección: se retiró temporalmente `UniqueConstraint` de `CacaoConfig`; el caso de duplicados falló porque no se generó `IntegrityError`. Modelo restaurado y `git diff --exit-code -- cacao_accounting/database/__init__.py` pasó.
- Determinismo/calidad: clave aleatoria por caso y base aislada, xdist final pasó. No hubo cambios de test/producto ni workflow; checks relacionados previos pasaron.
- Commit: `f8f13f5b` (`docs: registra auditoría de claves config`).


### Revisión individual: `tests/test_config_test_flags.py`

- Módulo: configuración de ejecución; claves DEBUG y auto-reload aplicadas al importar con o sin `CACAO_TEST`.
- Dependencias/componentes: subprocesos Python aislados (`python -c`), entorno explícito; no comparte estado de `config.py` importado entre casos y no necesita servicios.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_config_test_flags.py -q` — 2 passed en 11.61 s. Final tras restaurar mutación: 2 passed en 11.52 s. Con parser bool: 15 passed en 15.05 s.
- Clasificación: KEEP ambos casos. El caso de prueba fuerza `CACAO_TEST` y valida los valores booleanos efectivos más ausencia de typo; el caso sin flags elimina `CACAO_TEST`, `CI` y `PYTEST_VERSION` y confirma que no fuerza debug/reload. Inicial/final 2.
- Capacidad de detección: se cambió temporalmente la clave `DEBUG` a `DEGUG`; el subprocess devolvió `None` para DEBUG y el test falló. `config.py` fue restaurado y `git diff --exit-code -- cacao_accounting/config.py` pasó.
- Cálculos financieros: no aplica. Determinismo: ambiente por subprocess, sin estado global compartido; xdist pasó. No se modificó el archivo ni producto/workflow; linter no requerido para cambio inexistente.
- Commit: `d1e0a7a1` (`docs: registra auditoría de flags de config`).


### Revisión individual: `tests/test_config_value_get_or_create_1697.py`

- Módulo: configuración/correo; inicialización durable de la sal usada para cifrar contraseñas SMTP.
- Dependencias/componentes: DB SQLite en archivo temporal con pool de cuatro conexiones, `get_or_create_config_value`, lector/escritor de configuración y `encrypt_smtp_pass`/`decrypt_smtp_pass`; se simula solo la fuente aleatoria en el caso que introduce explícitamente un ganador competidor.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_config_value_get_or_create_1697.py -q` — 3 passed en 9.84 s. Final con código restaurado: 3 passed en 9.88 s.
- Clasificación: KEEP los tres escenarios: valor persistido prevalece sobre candidato, sesión perdedora relee la sal ganadora sin duplicar clave, dos inicializaciones simultáneas comparten la misma sal y el cifrado puede descifrarse. Inicial/final 3.
- Contratos/cálculos: creación condicional idempotente y valor estable de 16 bytes; el cifrado usa dicha sal y recupera el texto original. No hay cálculos financieros. El barrier coordina de forma determinística dos sesiones/tareas concurrentes; SQLite representa el backend Desktop.
- Capacidad de detección: se quitó temporalmente `ON CONFLICT DO NOTHING` del camino SQLite. El caso de valor existente falló con `IntegrityError` al intentar insertar candidato nuevo. `config_values.py` se restauró inmediatamente y `git diff --exit-code -- cacao_accounting/config_values.py` pasó.
- Determinismo/calidad: archivo DB temporal único por test, sesiones retiradas por thread y fixture cierra engine; xdist final pasó. Sin cambios de tests/producto/workflow; linter no requerido al no haber cambios de código.
- Commit: `32f128a5` (`docs: registra auditoría de sal SMTP`).


### Revisión individual: `tests/test_contabilidad_facade_compat.py`

- Módulo: R2R/API Python; fachada pública del paquete `cacao_accounting.contabilidad`.
- Dependencias/componentes: imports reales de `audit_trail_service` y facade con `importlib`; wildcard ejecutado en namespace separado. Sin app, DB ni mocks.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_contabilidad_facade_compat.py -q` — 2 passed en 7.65 s. Final tras restaurar mutación: 2 passed en 8.55 s.
- Clasificación: KEEP ambos casos: alias nombrado `log_submit` conserva identidad pública y `__all__`/wildcard contiene símbolos históricos de rutas/servicios. La fachada y el comentario interno describen expresamente este contrato (#2149); es interfaz pública, no estructura privada accidental. Inicial/final 2.
- Cálculos contables: no aplica.
- Capacidad de detección: se quitó temporalmente `log_submit` de `__all__`; el wildcard falló con `KeyError: 'log_submit'`. `contabilidad/__init__.py` restaurado y `git diff --exit-code -- cacao_accounting/contabilidad/__init__.py` pasó.
- Determinismo/calidad: no hay estado externo; `pytest -n auto` final pasó. Archivo sin cambios, por lo que no se requirieron linters nuevos. Sin cambios de producto o workflow.
- Commit: `4ae82f6a` (`docs: registra auditoría de facade contable`).

### Revisión individual: `tests/test_dashboard_aggregation_identity.py`

- Módulo: dashboard; identidad de clientes en agregación de ventas y KPI de inventario.
- Dependencias/componentes: aplicación aislada SQLite, facturas publicadas, terceros y bins de inventario; dos llamadas al agregador de dashboard y consulta del KPI.
- Resultado previo: 3 passed. Resultado final: `.venv/bin/python -m pytest -n auto tests/test_dashboard_aggregation_identity.py` — 3 passed en 9.25 s. Grupo relacionado (`test_dashboard_bank_account_currency.py` y `test_dashboard_chart_year_grouping_1561.py`): 19 passed.
- REFACTOR dos pruebas de identidad para vincular cada ID al importe exacto, evitando que asserts de conjuntos independientes acepten un intercambio de importes. KEEP el KPI de existencias; eliminada solo una assertion no relacionada que comprobaba el largo de otra tabla del dashboard.
- Cálculos independientes: las facturas NIO de 100, 50 y 50 se agregan directamente, sin impuesto ni conversión; los dos terceros con nombre “Acme SA” dan 100 y 50 por ID, y la factura legacy cuyo nombre coincide con el ID del primer cliente permanece como grupo separado de 50. Hay dos bins no cero del mismo código, cantidades 3 y 2 en bodegas distintas, y un código con cantidad cero: el KPI cuenta un solo ítem distinto con existencia.
- Mutación: quitar solo el prefijo `id:` no alteró la colisión, por lo que esa mutación parcial fue inconclusa. La mutación correcta quitó ambos prefijos `id:` y `name:`; la prueba falló al fusionar factura legacy y moderna (2 grupos en vez de 3). Se restauró el código productivo y `git diff --exit-code -- cacao_accounting/api/dashboard.py` pasó.
- Determinismo: IDs de clientes y compañía pertenecen a fixture aislada; la factura adicional usa UUID y el grupo xdist pasó.
- Linters: Black, Ruff, Flake8, mypy y pydocstyle pasan. Pylint no está instalado en `.venv`. Bandit sobre todo el paquete informa 38 hallazgos de severidad baja preexistentes (cero medios/altos); no se modificó código productivo.
- Commit: `c1956480` (`test: fortalece contratos del dashboard`).

### Revisión individual: `tests/test_dashboard_bank_account_currency.py`

- Módulo: dashboard/CTM; saldo de cuenta bancaria, KPI en moneda de libro y atribución por identidad de cuenta.
- Dependencias/componentes: fixture SQLite aislada con libro primario NIO, una cuenta USD y asiento GL; los escenarios añaden monedas, cuentas, libros y asientos concretos; consulta `get_banks_data` y verifica el payload funcional.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_dashboard_bank_account_currency.py` — 13 passed en 11.79 s. Resultado posterior a restaurar mutación: 13 passed en 14.22 s.
- KEEP los 13 escenarios: 1) 100 USD vs KPI 3,600 NIO; 2) EUR 100 a 34 NIO y USD 100 a 36 NIO, KPI 7,000; 3) mismo GL con líneas USD 100 y EUR 50, KPI 5,300 NIO; 4) dos cuentas USD identificadas por separado; 5) legacy ambiguo no se adjudica a ninguna fila; 6) KPI se etiqueta con moneda USD del libro primario; 7) líneas directas y legacy se suman solo en el GL/moneda no ambiguo; 8) transferencia produce cuentas 70 y 80, conserva total neto; 9) cuenta bancaria inactiva mantiene ambigüedad y no absorbe legacy; 10) se excluyen cancelados y libro secundario; 11) asiento sin moneda no se duplica en USD/EUR; 12) línea directa sin monto en moneda de cuenta no inventa saldo por banco; 13) la línea sin moneda no se mezcla con el saldo exacto EUR.
- Recalculo independiente: las conversiones escritas en los datos son `100×36=3,600`, `100×34=3,400`, `50×34=1,700`, `50×36=1,800`, `200×36=7,200`, `30×36=1,080`. Los KPIs incluyen los saldos NIO del GL primario vigente: p.ej. caso transferencia añade `(100−30 + 50+30)×36 = 5,400` al saldo inicial 3,600, total 9,000; caso cancelación/libro secundario conserva solo 100 USD del nuevo saldo (3,600 NIO) más 3,600 iniciales, total 7,200. Los valores de cada fila bancaria usan importes en moneda de cuenta; no se suman USD y EUR entre sí. La semántica de filas legacy incompletas queda limitada a no atribuir un importe a moneda bancaria sin evidencia de moneda origen.
- Capacidad de detección: mutación temporal que eliminó la exclusión de líneas canceladas hizo fallar el caso de alcance con saldo USD 150 en lugar de 100. Se restauró el código y `git diff --exit-code -- cacao_accounting/api/dashboard.py` pasó.
- Determinismo: fixture en SQLite `StaticPool` separada por test; IDs/vouchers aislados; `pytest -n auto` con cuatro workers pasó antes y después de la mutación.
- Clasificación: KEEP 13, sin refactor, merge, eliminación, reemplazo ni adición; cada caso diferencia una moneda, una identidad, una ambigüedad o un alcance de libro/cancelación con consecuencia observada en el payload. No se necesitó cambiar tests ni código productivo, por lo que no se ejecutaron linters para este archivo.
- Commit: `6f7579f0` (`docs: registra auditoría de saldos bancarios`).

### Revisión individual: `tests/test_dashboard_chart_year_grouping_1561.py`

- Módulo: dashboard de contabilidad y ventas; series mensuales deben conservar el año en períodos históricos y filtrados.
- Dependencias/componentes: fixture SQLite aislada; inserciones de GL de ingreso y facturas publicadas; acceso por `get_accounting_data` y `get_sales_data`, verificando las series del payload.
- Resultado previo: 3 passed en 11.04 s. Resultado final: 3 passed en 11.38 s. Grupo relacionado con agregación/identidad y saldos bancarios: 19 passed en 29.78 s.
- REFACTOR los tres escenarios para dejar de llamar directamente `_accounting_monthly_result` y `_sales_trend`; ahora verifican `charts.monthly_result` y `charts.trend` expuestos por los datos funcionales del dashboard. Se conservó el contrato y no se añadieron escenarios.
- Recalculo independiente: los asientos acreedores de ingreso de NIO 100 y 200 se muestran como ingresos positivos en enero de 2025 y enero de 2026 respectivamente. Las facturas publicadas suman NIO 100 y NIO 200 en esos períodos, sin impuesto ni conversión; filtrar del 1 al 31 de enero de 2026 devuelve solo total NIO 200. La agrupación debe mantener la clave año/mes, por lo que dos eneros no se agregan entre sí.
- Capacidad de detección: dos mutaciones independientes reemplazaron la extracción de año por extracción de mes para las consultas GL y ventas; ambas pruebas fallaron al recibir una sola fila `(1, 1)` en vez de 2025/2026. Código productivo restaurado y diff limpio.
- Determinismo: fechas fijas, montos `Decimal`, fixture aislada; las llamadas públicas incluyen consultas adicionales sin alterar las series verificadas.
- Linters: Black, Ruff, Flake8, mypy y pydocstyle pasan. Pylint no está instalado en `.venv`. No hay cambio productivo.
- Commit: `90617765` (`test: usa payload público en series dashboard`).

### Revisión individual: `tests/test_dashboard_consult_permission.py`

- Módulo: Cloud/RBAC y dashboard; autorización de lectura global y redacción de secciones no autorizadas.
- Dependencias/componentes: aplicación Cloud y esquema SQLite aislado; roles con `access=True` pero sin `view`, y con `view=True`; concesión explícita de empresa; cliente HTTP autenticado; endpoint `/api/dashboard/data`.
- Resultado previo: 2 passed en 9.04 s. Resultado final: 2 passed en 17.11 s. Relacionado con `test_dashboard_pending_vouchers_permission.py`: 4 passed en 11.24 s.
- KEEP rechazo 403 para rol con acceso a empresa pero sin permiso consultar. REFACTOR el escenario de lector autorizado: conserva Accounting visible y verifica que bancos, compras, inventario y ventas se oculten **y** expongan `kpis`, `charts` y `tables` vacíos, evitando que la prueba acepte fuga de datos detrás de `visible=False`.
- Cálculos: no aplica.
- Capacidad de detección: mutación temporal que omitió el gate `_has_module_access` hizo visible la sección bancaria al usuario sin permiso; la prueba falló. Código productivo restaurado y diff de `api/dashboard.py` vacío.
- Determinismo: identificadores UUID parciales únicos y aplicación SQLite en memoria; xdist paralelo pasó también con el test relacionado.
- Linters: Black, Ruff, Flake8, mypy y pydocstyle pasan. Pylint no está instalado en `.venv`. No se modificó el producto.
- Commit: `15ee4b9b` (`test: afirma redacción en dashboard`).

### Revisión individual: `tests/test_dashboard_open_purchase_orders.py`

- Módulo: S2P/dashboard; KPI de órdenes abiertas según las cantidades recibidas/facturadas y el flujo de documentos.
- Dependencias/componentes: fixture transaccional SQLite `entorno_contable_aislado`, órdenes, líneas, recepciones, facturas y `DocumentRelation`; lectura por `get_purchases_data`; dos escenarios consultan también el estado calculado de la orden.
- Resultado previo: `.venv/bin/python -m pytest -n auto tests/test_dashboard_open_purchase_orders.py` — 5 passed en 12.80 s. Resultado final tras restaurar mutación: 5 passed en 12.62 s.
- KEEP los cinco casos. (1) una orden recibida y facturada por relaciones cierra, mientras otra abierta cuenta; (2) cantidades por línea recibida/facturada cierran aunque no haya relaciones explícitas; (3) recibir todo sin facturar sigue abierto; (4) recibir solo 4 de 10 mantiene pendiente; (5) recibir/facturar completamente inventario no oculta una línea de servicio 5/5 pendiente.
- Recalculo independiente: casos de línea usan cantidades en UND. Orden de 10 unidades a 10 cada una = 100; orden de 5 = 50. En el mixto son 50 de inventario satisfecho y 50 de servicio pendiente; el KPI es el número de órdenes abiertas (1), no una suma monetaria. En cada fixture hay exactamente una orden que conserva trabajo pendiente después de considerar su flujo y una cerrada, o una sola orden aún abierta.
- Capacidad de detección: mutación temporal que devolvió `True` para una orden con estado `completed` elevó KPI de 1 a 2 y falló la prueba. Código productivo restaurado y diff limpio.
- Determinismo: fechas y cantidades fijas; la fixture aísla compañía y base por prueba; xdist pasó antes y después de mutación.
- Clasificación: KEEP 5, no se observaron redundancias: las variantes distinguen relación Document Flow, fallback por cantidades acumuladas, no facturada, parcial y líneas de servicio. No se modificó el archivo ni producto; linters no requeridos.
- Commit: `26bd379e` (`docs: registra auditoría de órdenes abiertas`).

### Revisión individual: `tests/test_dashboard_payables_credit_note_1377.py`

- Módulo: S2P/AP y dashboard; una nota de crédito abierta reduce el saldo por pagar.
- Dependencias/componentes: fixture de compañía contable, dos facturas publicadas (factura y `purchase_credit_note`) en NIO, saldo expuesto por `get_purchases_data`.
- Resultado previo: 1 passed en 7.63 s. Resultado final después de restaurar mutación: 1 passed en 6.95 s.
- KEEP el único escenario; verifica salida financiera del KPI y no solo el conteo de documentos.
- Recalculo independiente: saldo inicial por factura NIO 100; nota de crédito abierta NIO 20; moneda base y transaccional coinciden, tasa 1, no hay impuestos ni aplicaciones. Saldo neto esperado: `100−20=80`.
- Capacidad de detección: mutación temporal `include_returns=False` excluyó la nota y produjo NIO 100; el test falló contra NIO 80. Código productivo restaurado y diff limpio.
- Determinismo: importes exactos `Decimal`, fecha fija 2026-05-15 (anterior a la fecha actual 2026-12-03), identificadores con UUID; fixture del worker restaura la base al terminar; xdist pasó.
- Clasificación: KEEP 1, sin redundancias evidentes ni cambios necesarios. No se modificó test ni producto; linters no requeridos.
- Commit: `a33302d8` (`docs: registra auditoría de notas de crédito`).

### Revisión individual: `tests/test_dashboard_pending_vouchers_permission.py`

- Módulo: Cloud/RBAC/CTM; el conteo de borradores de pago dentro de Contabilidad requiere permiso de consulta de Caja.
- Dependencias/componentes: fixture SQLite por worker, PaymentEntry en borrador, Roles/permiso contable, sesión HTTP autenticada y endpoint `/api/dashboard/data`.
- Resultado previo: 2 passed en 8.51 s. Resultado final con el archivo relacionado `test_dashboard_consult_permission.py`: 4 passed en 9.15 s.
- REFACTOR: el escenario autorizado obtiene un conteo base independiente de PaymentEntry de la compañía antes de crear sus dos comprobantes y afirma exactamente `previos + 2`, evitando el umbral permisivo `>=2`. El helper deja de devolver una lista de IDs que ningún caller utilizaba. KEEP el caso de usuario con permiso de Contabilidad y sin Caja: la sección contable permanece visible y omite `pending_vouchers`.
- Cálculos: el KPI cuenta filas de `PaymentEntry` en borrador de la compañía; el delta conocido del escenario es exactamente dos. No aplica cálculo monetario.
- Capacidad de detección: mutación temporal que forzó `include_pending_vouchers=True` presentó el KPI al usuario sin permiso (valor 1); el test falló. Producto restaurado, diff limpio.
- Determinismo: sufijos UUID evitan colisión de números y usuarios; la fixture worker restaura su snapshot entre pruebas; xdist pasó en el test y grupo de permisos.
- Linters: Black, Ruff, Flake8, mypy y pydocstyle pasan. Pylint no está instalado en `.venv`. Sin modificación de producto.
- Commit: `6d0f259f` (`test: fija exactitud del KPI de pagos pendientes`).

### Revisión individual: `tests/test_database_canonical_surface.py`

- Módulo: esquema/modelos contables; ausencia de columnas de estado muerto y aliases de compatibilidad retirados.
- Dependencias/componentes: metadatos ORM de `ComprobanteContable`, `Entity`, `ArApReconciliationPolicy`, `ARAPLedgerBookEntry` y constante de estados internos; sin DB ni mocks.
- Resultado previo: 2 passed en 8.29 s. Resultado final: 2 passed en 8.70 s. Pruebas funcionales relacionadas de conciliación AP, reversión de diario y detección de controles: 23 passed.
- KEEP ambas pruebas. A primera vista validan estructura interna, pero los issues cerrados #1683 (columnas y MUTABLE_STATE muertos de `BaseTransaccion`) y #1684 (aliases y synonyms sin consumidores) documentan explícitamente como resultado esperado conservar un único nombre canónico y no restaurar compatibilidad ORM innecesaria en Pre-Alpha. Esa decisión arquitectónica aprobada justifica la aserción estructural; no es una prueba accidental de que el ORM funciona.
- Cálculos: no aplica. No se modifica producto ni prueba y no corresponde una mutación funcional para un contrato de presencia/ausencia explícito.
- Linters globales `.venv`: Flake8, mypy y pydocstyle pasan; Black señala 4 archivos ajenos aún pendientes y Ruff señala 7 diagnósticos en `test_sales_invoice_duplicate_fiscal_inventory.py` y `test_schema_contract_i18n.py`; Pylint no está instalado. Este archivo no es origen de esos hallazgos.
- Commit: ninguno, no se requirieron cambios al archivo; el resultado se registra en el commit documental de esta auditoría.

### Revisión individual: `tests/test_database_uri_logging.py`

- Módulo: configuración/seguridad de diagnóstico de base de datos.
- Dependencias/componentes: test unitario de `_log_database_version` con URI sintética y versión controlada; prueba marcada `database` crea una app con el motor configurado y ejecuta la consulta real de versión.
- Resultado previo: 2 passed en 11.01 s. Resultado final tras restaurar mutación: 2 passed en 11.32 s; motor local SQLite.
- KEEP ambos contratos: el diagnóstico conserva etiqueta/dato de versión y no registra usuario, password, password SSL ni token; la consulta real del motor configurado también registra versión sin exponer la URI completa. El mock del primer caso solo aisla la respuesta del motor para verificar la frontera de logging.
- Cálculos: no aplica.
- Capacidad de detección: mutación temporal agregó la URI a `log.info`; el caso unitario falló al encontrar `ci-user`, y mostró también password, SSL y token. Se restauró fuente y el diff productivo quedó vacío.
- Determinismo: URI ficticia y salida capturada en memoria para el caso unitario; sink se elimina en `finally`; el segundo escenario deja sesión y engine cerrados.
- Clasificación: KEEP 2, no hay detalles privados superfluos ni expectativas débiles que requieran cambio. Sin cambios en archivo o producto; no se requirió linter por ausencia de modificación de código.
- Commit: ninguno, no se requirieron cambios al archivo; el resultado queda registrado en el commit documental de esta auditoría.

### Revisión individual: `tests/test_database_url_parts.py`

- Módulo: configuración/deploy; composición de URL PostgreSQL desde variables independientes que contienen contraseñas con caracteres reservados.
- Dependencias/componentes: `database_url_from_parts`, parser SQLAlchemy para validar componentes, lectura y parseo YAML de Compose, subproceso aislado que importa la configuración pública con CACAO_DB_*.
- Resultado previo: 3 passed en 7.52 s. Resultado final tras restaurar mutación: 3 passed en 11.31 s.
- KEEP prueba de round-trip de password. REFACTOR prueba Compose: elimina búsquedas de substrings crudos y lee `services.app.environment` como YAML, afirma ausencia de `CACAO_DATABASE_URL` interpolada y valores de componentes user/password/name. REPLACE llamada directa al privado `_database_url_from_environment` por importación aislada de `configuracion` en subprocess; valida username/password/database observables y evita estado global importado. Issue #1851 aprobó el contrato de despliegue.
- Cálculo/encoding independiente: contraseña `p@ss:/word con % y espacios` debe reaparecer intacta al parsear la URI; la configuración integra `clave@segura:2026/01` como password y `cacaodb` como nombre, sin calcular valores por el builder bajo prueba.
- Capacidad de detección: mutación temporal que dejó password sin codificar hizo que SQLAlchemy interpretara `@` y `:` como delimitadores y fallara con `ValueError` de puerto; test detectó el defecto. Código productivo restaurado y `git diff --exit-code -- cacao_accounting` pasó.
- Determinismo: subproceso recibe ambiente controlado sin URLs explícitas; parser YAML tolera cambios de formato equivalentes; xdist tras restauración pasó.
- Linters: Black, Ruff, Flake8, mypy y pydocstyle pasan. Pylint no está instalado en `.venv`; sin modificación del producto.
- Commit: `41971849` (`test: refuerza contrato de URL de DB`).

### Revisión individual: `tests/test_database_engine_smoke.py`

- Módulo: capa de persistencia; smoke de un motor habilitado por la matriz de bases de datos.
- Dependencias/componentes: configuración del motor, aplicación Flask aislada, modelo `Currency`, base de datos SQLite temporal local; la suite de CI marca y ejecuta la misma prueba contra los motores disponibles.
- Resultado previo: 1 passed en 8.09 s. Resultado final: 1 passed en 7.08 s bajo xdist.
- REFACTOR: amplió el sufijo aleatorio de 16 a 64 bits para eliminar colisiones prácticas y reemplazó `expire_all()` por `database.session.remove()` antes de reconsultar, haciendo que la comprobación lea desde una sesión/conexión nueva y valide el commit visible fuera de la sesión escritora. La limpieza final elimina la moneda del motor configurado.
- Cálculos: no aplica; verifica campos de referencia exactos (`name`, `decimals=2`) tras persistencia.
- Capacidad de detección: mutación temporal sustituyendo `commit()` por `flush()` hizo que la nueva sesión no encontrara la fila (`NoResultFound`); la prueba detectó la pérdida de durabilidad. Código productivo no cambió.
- Determinismo/alcance: SQLite usa un fichero único de `tmp_path`; código aleatorio de 64 bits; prueba marcada `database` y `CHECK_DATABASE` habilita motores externos. Esta sesión local comprobó SQLite; no sustituye la matriz PostgreSQL/MySQL que debe confirmarse en CI.
- Linters: Black, Ruff, Flake8, mypy y pydocstyle pasan. Pylint no está instalado en `.venv`.
- Commit: `0540a2c7` (`test: verifica persistencia en sesión nueva`).

### Revisión individual: `tests/test_db_version_postgres_uri.py`

- Módulo: persistencia; selección de consulta de versión del motor efectivo, conforme al bug confirmado #1731.
- Dependencias/componentes: `db_version()` recibe un bind simulado de dialecto y un resultado de consulta mínimo; configuración de URI se usa como señuelo para verificar que no determina la consulta.
- Resultado previo: 3 passed en 8.51 s. Resultado final con `test_database_uri_logging.py`: 5 passed en 16.36 s.
- KEEP los dos casos PostgreSQL paramétricos (`postgresql`, `postgres`) y sus assertions de `VERSION()` sin SQLite. REFACTOR el resultado simulado de SQLite: ahora representa `SQLite 3.50.0` en lugar del valor imposible `PostgreSQL 17`; conserva la comprobación de que un dialecto SQLite ejecuta `sqlite_version()` aunque la URI configurada diga PostgreSQL.
- Cálculos: no aplica.
- Capacidad de detección: mutación temporal que eligió la consulta desde el prefijo de URI en vez del dialecto del bind falló porque no se emitió `sqlite_version()`; se restauró `database/helpers.py` y el diff productivo quedó vacío.
- Determinismo: dialectos y resultados se controlan en fixture local; monkeypatch limita el fake al test y xdist corre en paralelo.
- Linters: Black, Ruff, Flake8, mypy y pydocstyle pasan. Pylint no está instalado en `.venv`; no se modificó producto.
- Commit: `8fa801c2` (`test: alinea fixture de versión al dialecto`).

### Revisión individual: `tests/test_dead_code_contract.py`

- Módulo: contratos de retiro de código sin consumidores y política de API pública.
- Dependencias/componentes: guardas de presencia/ausencia de símbolos y archivos por issues cerrados; inventario #1841; formularios del asistente de setup; decisiones arquitectónicas documentadas.
- Resultado previo: 89 passed en 11.65 s con 4 workers. Resultado final: 88 passed en 25.44 s con 4 workers. Relacionados (query tool schema isolation y flujos setup): 18 passed en 30.25 s.
- KEEP 88 casos parametrizados/individuales que protegen retiros explícitos aprobados en #1357, #1841, #1899, #1909, #1916 y decisiones vinculadas; los 61 símbolos de #1841 reflejan decisiones individuales de retiro, no una prueba genérica de estructura. Se conserva la guarda de formularios de setup, cuyo contrato de no emitir campos `step` coincide con #1909: el avance usa sesión y CSRF y no debe reintroducir el formulario/campo muerto.
- REMOVE 1 assertion superficial de `query_tools` que solo comprobaba `callable`/`hasattr`. La API pública se protege funcionalmente en `test_query_tool_schema_isolation.py`, que verifica aislamiento observable de esquemas a través del decorador y `Registry`.
- Cálculos: no aplica. Pruebas de este archivo verifican decisiones de alcance/arquitectura y no operaciones numéricas. No se modificó producto ni se hicieron mutaciones artificiales sobre símbolos retirados.
- Linters: Black, Ruff, Flake8, mypy y pydocstyle pasan. Pylint no está instalado en `.venv`.
- Determinismo: casos sin estado mutable compartido; xdist final con cuatro workers pasó. Sin cambios de fixtures.
- Commit: `ea7be1c1` (`test: elimina asercion vacia de query_tools`).

### Revisión individual: `tests/test_dead_gettext_fallbacks_1119.py`

- Módulo: internacionalización; wrapper local muerto/recursivo y traducción fuera de contexto Flask.
- Dependencias/componentes: imports de seis módulos afectados por #1119 y helper central `cacao_accounting.i18n._`.
- Resultado previo/final: 7 passed en 10.14 s con `pytest -n auto`. Pruebas relacionadas de traducciones de reportes/cierre y este archivo: 34 passed en 13.20 s.
- KEEP los seis casos parametrizados que preservan la decisión explícita de retirar wrappers locales no consumidos y recursivos en #1119. KEEP la comprobación observable de que `_("Periodo contable")` devuelve la cadena de entrada fuera de un request/app context.
- Cálculos: no aplica. La expectativa de identidad se verificó directamente como comportamiento de fallback sin contexto; no se comparó con salida del producto mediante una segunda ruta.
- Producto y tests sin cambios. Sin mutación: estas pruebas protegen exclusivamente la decisión de retiro y fallback central; el fallo de reintroducir un wrapper se demuestra directamente con la guarda de ausencia. No hay riesgo de concurrencia: importaciones estables y sin estado mutable compartido.
- Linters/commit: no requeridos al no haber cambios de código; se registra como auditado sin commit de test.

### Revisión individual: `tests/test_debit_note_pagination_endpoint.py`

- Módulo: O2C; listado, paginación y estado de aprobación de notas de débito.
- Dependencias/componentes: Flask client autenticado, sesión del worker, `SalesInvoice` y `ApprovalRequest`; contrato del issue #2050 confirmado y aceptado en QA.
- Resultado previo: 1 passed en 10.33 s. Resultado posterior al cambio y restauración de mutación: 1 passed en 9.89 s. Relacionados de etiqueta y estado por subtipo: 16 passed en 20.90 s.
- REFACTOR el caso para solicitar efectivamente ambas páginas y comprobar que una fila de la página adicional conserva la nota y el badge `Pendiente de Aprobación`; antes solo comprobaba el enlace a la segunda página y que alguna fila de la primera tuviera estado. Conserva la comprobación del enlace público hacia notas de débito y no hacia devoluciones.
- Retiró la limpieza manual que borraba las facturas de prueba y solicitudes de aprobación; el fixture autouse reconstruye el estado de SQLite al comenzar cada prueba. No se generaron movimientos GL/AR ni se borran filas de evidencia del producto.
- Cálculos: no aplica. Los importes sembrados (`10` por documento) solo habilitan una página adicional; no son expectativas financieras verificadas.
- Mutation testing: fijar temporalmente en la plantilla el paginador al endpoint de devoluciones hizo fallar la assertion del enlace. El producto fue restaurado de inmediato y `git diff -- cacao_accounting` quedó vacío. Cambiar el argumento `list_endpoint` del contexto no alteró el HTML porque la plantilla usa `request.endpoint`, evitando acoplamiento con ese parámetro interno.
- Determinismo/linters: sufijo UUID evita colisiones; xdist con cuatro workers pasó. Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint no está instalado.
- Commit: `06cb43b8` (`test: cubre nota de debito en pagina dos`).

### Revisión individual: `tests/test_decimal_input_coercion.py`

- Módulo: fronteras numéricas y validación HTTP de tasas de impuesto.
- Dependencias/componentes: helper puro `coerce_decimal`, endpoint de alta de `Tax`, Flask client y base de worker aislada por la fixture autouse.
- Resultado previo: 22 passed en 9.62 s. Resultado posterior a restaurar mutación: 22 passed en 10.22 s. Relacionados de administración fiscal: 35 passed en 13.79 s.
- KEEP los 22 casos: entradas decimales/números finitos conservan su valor exacto; parsing inválido y NaN/sNaN/±Infinity se rechazan; positivity excluye cero y negativos; non-negative acepta cero; límite de escala elimina ceros no significativos, rechaza dígitos fraccionarios significativos extra y no redondea; combinaciones inválidas de restricciones fallan. La ruta HTTP rechaza `abc`, NaN e Infinity, muestra mensaje localizado y no persiste el impuesto identificado.
- Cálculo independiente: no hay cálculos contables/fiscales comprobados; la coerción se contrasta con valores explícitos `Decimal` (p.ej., `1.2300` permanece numéricamente 1.2300; `1.23456` excede cuatro dígitos significativos de fracción y se rechaza sin cuantizar). Decimal igualdad no preserva representación/escala como formato y las pruebas no la afirman.
- Mutation testing: al omitir el guard de finitud, los cuatro casos (`NaN`, `sNaN`, `Infinity`, `-Infinity`) fallaron por falta de `ValueError`; restaurado `numbers.py`, diff de producto vacío y los 22 casos pasaron.
- Determinismo/linters: sin estado global mutable; xdist con cuatro workers pasa. Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint no instalado.
- Sin cambios de test o producto: auditado sin commit.

### Revisión individual: `tests/test_default_accounts_configured_count.py`

- Módulo: administración; contrato observable del contador de cuentas predeterminadas por compañía.
- Dependencias/componentes: endpoint autenticado `/settings/default-accounts`, compañías y cuentas únicas de prueba, dos filas `CompanyDefaultAccount` (una con `default_cash`, otra sin asignaciones).
- Resultado previo: 1 passed en 8.29 s. Resultado tras mutación y restauración: 1 passed en 8.51 s.
- KEEP el caso único: en la respuesta HTTP la compañía con un campo asignado muestra `1`, mientras que una configuración vacía muestra `0`. El helper encuentra cada fila por su código de compañía, así que un total global o cruzado no satisface ambas expectativas.
- Cálculo independiente: `default_cash` es una asignación no nula; el conteo de esa fila es 1. Ningún campo asignado en la segunda fila produce 0. No hay importes financieros ni cálculos contables en esta prueba.
- Mutation testing: reemplazar temporalmente la cardinalidad de asignaciones por el total de definiciones devolvió 26 y falló exactamente al esperar `1`. Se restauró `admin/routes.py`; diff productivo vacío.
- Determinismo/linters: códigos de compañías aleatorios por UUID y datos de referencia por worker. xdist con cuatro workers pasó. Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint no instalado.
- Sin cambios de test o producto: auditado sin commit.

### Revisión individual: `tests/test_default_accounts_delete_guard.py`

- Módulo: administración/controles internos; configuración contable de cuentas predeterminadas en Desktop y Cloud.
- Dependencias/componentes: aplicación SQLite en memoria creada por caso, usuario/rol/admin y compañía aislados, endpoint autenticado, modelo `CompanyDefaultAccount` protegido, cuentas contables y `AuditTrail`.
- Resultado previo: 14 passed en 12.15 s. Resultado tras mutación y restauración: 14 passed en 13.50 s.
- KEEP los 14 escenarios: rechazo de la acción antigua delete en ambos modos y fila preservada; UI sin acción de borrar y actualización de configuración persistida en ambos; asignar/limpiar una cuenta genera dos entradas de auditoría con antes/después, compañía y actor correctos; cuenta inexistente no altera config ni auditoría; cuenta inactiva, deshabilitada o de grupo no reemplaza la cuenta válida ni cambia anticipos/auditoría, en ambos modos.
- Cálculos: no aplica. El cambio de cuenta y la casilla de anticipos son cambios de configuración, no importes; no hay expectativa financiera que recalcular.
- Mutation testing: sustituir temporalmente `abort(400)` ante `action=delete` por una redirección produjo 302 en lugar del rechazo exigido y falló en Desktop y Cloud (dos casos). Código productivo restaurado inmediatamente, diff vacío.
- Determinismo/aislamiento: cada parametrización construye una app y SQLite en memoria propias y dispone el engine al terminar; IDs/estado no se comparten entre workers. xdist con cuatro workers pasó. Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint no instalado.
- Revisión de #2062: el issue cerrado documenta la decisión aprobada de retirar el borrado de la interfaz y rechazar POST legacy, manteniendo actualización auditada. Sin cambios de test o producto; auditado sin commit.

### Revisión individual: `tests/test_default_permissions_idempotent.py`

- Módulo: autenticación/RBAC; idempotencia de la carga de permisos predeterminados.
- Dependencias/componentes: fixture base de roles/módulos/compañía, `crea_roles_predeterminados`, `cargar_permisos_predeterminados` y filas persistidas `RolesAccess`.
- Resultado previo: 1 passed en 8.22 s. Resultado tras mutación y restauración: 1 passed en 8.97 s.
- KEEP el caso: tras crear los roles y ejecutar la carga inicial, toma el conteo persistido de asignaciones, vuelve a ejecutar la carga y exige que no cambie. La guarda `antes > 0` evita pasar si el escenario no cargó permisos.
- Reproducción/mutación de #1730: quitar temporalmente la deduplicación por `(rol_id, module_id)` reprodujo 27 filas iniciales frente a 54 al reintentar; falló `despues == antes`. Se restauró `auth/permisos.py` y el diff productivo quedó vacío.
- Cálculos: no aplica; la cardinalidad de filas es el contrato de idempotencia, no una expectativa financiera. No se infiere corrección de permisos efectivos solo desde el conteo; los contratos de autorización se ejercitan en sus pruebas de flujo.
- Determinismo/linters: xdist con cuatro workers pasó; usa datos aislados del worker. Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint no instalado.
- Sin cambios de test o producto: auditado sin commit.

### Revisión individual: `tests/test_delivery_customer_validation.py`

- Módulo: O2C/I2F; validación de cliente de remisiones manuales, ediciones y devoluciones.
- Dependencias/componentes: endpoints Flask autenticados, `Party`/`CompanyParty`, `DeliveryNote`/líneas, ledger GL y stock; fixture de escenario contable aislada por worker.
- Resultado previo: 7 passed en 13.07 s. Resultado final tras restaurar mutación: 7 passed en 23.92 s. Relacionados de autorización/origen de remisiones: 12 passed en 30.74 s.
- KEEP los 3 rechazos paramétricos de alta (proveedor, cliente inactivo, falta de vínculo), que afirman mensaje y ausencia de documento. REFACTOR 4 casos: alta válida ahora comprueba el `customer_id` persistido y estado draft; los dos rechazos de edición comprueban que cliente, `remarks` y `docstatus` permanecen intactos; submit de devolución divergente confirma que el borrador permanece y no aparecen entradas GL ni Stock Ledger.
- Independencia matemática: no hay resultados contables/monetarios afirmados. La fixture del submit crea una línea de 1 unidad × NIO 10 = NIO 10, conversión base 1; esos datos solo hacen válida la línea previa y la prueba no afirma un cálculo del motor.
- Mutation testing: sustituir temporalmente `_validated_delivery_customer` por lookup sin las reglas de rol/actividad/pertenencia provocó 302 en los tres escenarios inválidos en lugar del rechazo 200 con error; los tres fallaron. Se restauró el servicio productivo y su diff quedó vacío.
- Determinismo/linters: sufijos UUID, datos recreados por el fixture autouse del worker. xdist con cuatro workers pasó. Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint no instalado.
- Commit de pruebas: `4e83ec7b` (`test: fortalece validacion de clientes`). Sin cambios al producto.

### Revisión individual: `tests/test_delivery_note_inventory_authorization.py`

- Módulo: I2F/O2C; alta de remisiones por rol de Inventario, aislamiento de compañía y ocultamiento de datos comerciales.
- Dependencias/componentes: fixture de roles con permisos disjuntos, alcance explícito por compañía, Flask client autenticado, `SalesOrder`/línea con precio, `DeliveryNote` y `AuditTrail`.
- Resultado previo: 6 passed en 12.46 s. Resultado final tras cambios y restore de mutación: 6 passed en 24.90 s. Relacionados de acceso a origen/entregas: 7 passed en 25.15 s.
- KEEP el GET del CTA/formulario y el POST fuera de compañía (el segundo ya afirma que no persiste nota). REFACTOR el alta autorizada: comprueba cliente, compañía, estado draft, total monetario y auditoría vinculada a compañía y usuario Inventory. REFACTOR los dos casos parametrizados sin `inventory.crear`: guardan un prefijo único, exigen 403 en GET/POST y ausencia de nota persistida. KEEP la privacidad desde origen; el pedido sembrado ahora incluye línea comercial con cantidad/precio, y config visible al perfil Inventory mantiene `showPricing=False` y omite campos de cliente.
- Recalculo independiente: línea del borrador manual 2 UND × NIO 10/UND = NIO 20; moneda base NIO y tasa 1 mantienen total 20. La aserción usa `Decimal("20")`, sin acoplarse al formato de escala de la columna.
- Mutation testing: reemplazar temporalmente el guard `verifica_permiso("inventory", "crear")` por login sin permiso hizo que los dos perfiles sin permiso recibieran 200 en GET (esperado 403); ambos casos detectaron la regresión. Guard restaurado y diff del producto vacío.
- Determinismo/aislamiento: sufijos aleatorios para usuarios/roles/documentos; la fixture de entorno repone la SQLite del worker antes de cada caso. Sin dependencia de `reference_users` (el setup de `app` ya lo siembra). xdist con cuatro workers pasó.
- Linters: Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint no instalado. Commit `86149459` (`test: refuerza permisos de remision en inventario`). Sin cambios al producto.

### Revisión individual: `tests/test_delivery_note_period_picker_scope.py`

- Módulo: R2R/O2C/I2F; selector de período y filtro combinado de compañías Ventas/Inventario (#2110).
- Dependencias/componentes: listado HTTP autenticado con `UserCompanyAccess`/`RolesAccess`, SQLite temporal en `tmp_path`, `AccountingPeriod` y documentos de dos compañías; una prueba de unidad simula concesiones por módulo porque el modelo actual comparte compañías globalmente.
- Resultado previo: 3 passed en 10.53 s. Resultado final tras restaurar mutación: 3 passed en 19.22 s. Relacionado `test_delivery_note_source_access.py`: 2 passed en 18.30 s.
- KEEP el caso UI que confirma selector de compañía/períodos para Inventario y su compañía accesible; KEEP el GET real que conserva notas de ambas compañías autorizadas en el listado combinado sin parámetro de compañía; KEEP el borde unitario de unión, donde Ventas autoriza `cacao` e Inventario `alpha`, para no inyectar arbitrariamente solo `cacao`.
- Justificación de la prueba simulada: el contrato intermodular de #2110 no se puede construir por HTTP en el modelo actual porque la concesión de compañías no varía por módulo. El mock solo representa esa frontera; ejecuta el resolver real y verifica que no fuerza una compañía. QA3 aprobó expresamente tanto el caso simulado como el GET real.
- Cálculos: no aplica; los valores `Mayo 2026` y fechas de documentos son filtros de período, no resultados financieros.
- Mutation testing: cambiar temporalmente el resolver para retornar la compañía única del primer módulo hizo fallar el caso disjunto (`cacao` en vez de `None`). Producto restaurado, diff vacío; suite de archivo y related pasaron.
- Determinismo/aislamiento: SQLite propia por `tmp_path`; la prueba de unidad limita monkeypatch al caso y el fixture restaura la base compartida al iniciar pruebas. xdist con cuatro workers pasó. Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint no instalado.
- Sin cambios de test o producto: auditado sin commit de test.

### Revisión individual: `tests/test_delivery_note_return_source_1802.py`

- Módulo: O2C/I2F/R2R; devoluciones ligadas a entrega origen y publicación multilibro (#1802).
- Dependencias/componentes: submit HTTP autenticado; SalesOrder, DeliveryNote y DocumentRelation; Stock Ledger, valuation layers, StockBin, ledger-book entries y GL en dos libros activos.
- Resultado previo: 4 passed en 13.69 s. Resultado final: 3 passed en 11.66 s. Archivo relacionado `test_delivery_note_source_access.py`: 2 passed en 8.50 s.
- REMOVE la prueba directa que invocaba `_validate_delivery_note_submit_source` y `_validate_sales_source_link`; el flujo HTTP positivo y el rechazo de capacidad de devolución prueban observablemente que se valida contra la entrega origen (2 unidades), no contra la orden heredada (5). REFACTOR los tres casos HTTP restantes: el éxito comprueba cuentas y montos GL por libro; los rechazos por relación revertida y sobredevolución comprueban ausencia de SLE, valuation layer, GL y entradas book.
- Cálculo independiente: costo inicial 5 unidades/50 = 10 por unidad; salida de 2 × 10 = 20 (SLE −2/−20 y por libro débito COGS 20/crédito inventario 20); devolución de 2 × 10 = 20 (SLE +2/+20 y por libro débito inventario 20/crédito COGS 20). Inventario final 5 unidades/50. La devolución inválida de 3 unidades excede las 2 entregadas y no produce evidencia ni altera el stock posterior a la salida (3/30).
- Mutation testing: invertir cuentas de debe/haber en el posteo hizo fallar el flujo positivo en la aserción de débito de COGS; una versión inicial de la assertion que solo comprobaba el conjunto de cuentas no detectó esa mutación y fue reforzada para validar importes por cuenta, ambos lados en cero y exactamente dos libros. Mutación revertida inmediatamente; diff de código productivo vacío.
- Aislamiento/validación: pytest-xdist con cuatro workers pasó; Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint no instalado. No se alteraron fixtures ni configuración compartida.
- Commit de pruebas: `c9b5391a` (`test: fortalece contrato de devoluciones`, `Refs: 1802`). Sin cambios al producto.

### Revisión individual: `tests/test_delivery_note_source_access.py` (eliminado)

- Módulo: O2C/I2F; autorización del origen al preparar el formulario de remisión (#2104).
- Dependencias/componentes: fixture general `app`/`entorno_contable`, SalesOrder persistida, usuario de referencia, `login_user` y llamada directa a `_load_delivery_note_sources`.
- Resultado previo: 2 passed en 8.50 s. Archivo final: eliminado; resultado final 0 pruebas.
- REMOVE las dos pruebas individuales: el negativo invocaba el helper privado con `no_access` (un usuario sin ningún permiso) y el positivo solo afirmaba que la consulta devolvía un objeto y `None`. El contrato observable queda mejor cubierto por `test_document_flow_read_access.py::test_sales_forms_reject_foreign_source_before_rendering` (403 y valor privado ausente) y `test_inventory_delivery_permissions.py::test_inventory_user_opens_delivery_form_without_pricing` (GET autorizado 200, precio/cliente omitidos). El primero protege el aislamiento de compañía; el segundo protege el contrato vigente de Inventario sin permiso de lectura de Ventas, en línea con #1332/#2052. No se cambió la lógica del producto.
- Mutation testing: omitir temporalmente `exige_acceso_compania("inventory", source_company, "crear")` hizo fallar el caso HTTP de remisión de origen ajeno: 200 en lugar de 403. La mutación se restauró inmediatamente; `git diff` de producto vacío. Así se verificó la capacidad de detección en el contrato público sobreviviente.
- Cálculos: no aplica. No hay importes, cantidades ni resultados contables verificados por este archivo.
- Validación relacionada posterior: los dos casos de rechazo HTTP pasaron (2 passed en 9.82 s); GET autorizado de Inventario pasó (1 passed en 9.62 s); pytest-xdist con cuatro workers. Se eliminó el archivo, por lo que no hay imports ni lint de test pendientes.
- Justificación: las pruebas retiradas se acoplaban al helper privado y no probaban por HTTP los metadatos expuestos; además, su nombre afirmaba una ACL de Ventas, mientras el flujo vigente permite el acceso logístico a usuarios Inventory-only y oculta datos comerciales. Commit `0cb1c14b` (`Refs: 2104`). Sin cambios al producto.

### Revisión individual: `tests/test_demo_default_cost_center.py`

- Módulo: R2R/S2P; defaults canónicos de centros de costo demo y resolución de centro implícito en presupuesto (#2169).
- Dependencias/componentes: factory de centros demo, seed real `demo_entidad()` + `cargar_centros_de_costos()`, `BudgetService.resolve_cost_center`, SQLAlchemy con SQLite aislada y prueba externa PostgreSQL mediante schema único.
- Resultado previo: 8 passed, 1 skipped en 24.47 s. Resultado final del archivo dentro del grupo de centro de costo: 17 passed, 3 skipped en 18.40 s; incluye dos archivos relacionados y prueba externa del resolvedor. Los casos PostgreSQL requieren `CHECK_DATABASE=true`; no hay PostgreSQL/MySQL local configurado.
- KEEP los 8 contratos no redundantes: la factory no introduce default competidor; MAIN posteable sin flag gana a default legacy; agrupador/inactivo/deshabilitado no se resuelven; no se hereda el default de otra compañía; el fallback legacy elige menor código aunque se inserte al final; el seed real crea exactamente MAIN posteable por cada compañía demo en SQLite; y la misma integración para PostgreSQL. La cobertura complementa los casos externos y la decisión funcional aprobada/cerrada en #2169; no se eliminan aunque se superponga parcialmente la ruta lógica porque uno comprueba fixtures/seed y el otro el comportamiento de fallback en SQLite/PostgreSQL.
- REFACTOR `test_resolver_usa_main_posteable_aun_sin_default`: elimina la segunda llamada idéntica al servicio y afirma explícitamente resultado presente antes del código. El helper de siembra ya no recibe un parámetro `main_default` que no usaba ningún escenario; MAIN queda explícitamente `default=False`, haciendo visible el preestado que distingue la prioridad canónica.
- Cálculos: no aplica; las pruebas resuelven una dimensión contable y no calculan importes, saldos ni movimientos.
- Mutation testing: retirar temporalmente `order_by(CostCenter.code)` hizo fallar el caso legacy; al sembrar Z99999, M99999 y A99999 en ese orden, el resultado mutado fue Z99999 frente a A99999 esperado. Restauré el código inmediatamente; diff productivo vacío.
- Determinismo/aislamiento: SQLite de prueba en memoria; códigos aleatorios por UUID; cleanup en `finally`; schema PostgreSQL único por ejecución. xdist con cuatro workers pasó el lote. Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint no instalado.
- Commit de test: `40a8a10c` (`test: simplifica prueba del centro MAIN`, `Refs: 2169`). Sin cambios al producto.

### Revisión individual: `tests/test_demo_exchange_rates_consistency.py`

- Módulo: CTM/multimoneda; consistencia de la tabla demo de cambio USD/EUR/NIO (#2170).
- Dependencias/componentes: `tasas_de_cambio()` público, SQLite en memoria aislada, monedas y filas persistidas `ExchangeRate`; no consulta directamente el helper privado `_make_tasas_de_cambio`.
- Resultado previo: 2 passed en 13.12 s. Resultado final: 1 passed en 12.01 s; junto con `test_currency_contract_complete.py`, 54 passed en 19.78 s.
- MERGE los dos casos que generaban independientemente el mismo conjunto de datos (consistencia directa/triangular y fecha común) en una integración de seed persistido. REFACTOR para exigir los tres pares de moneda desde el cargador público, igualdad exacta de las tres tasas de escenario y misma fecha. Elimina las comprobaciones redundantes `rate < 1` y `rate != 1.0954`; la tasa esperada exacta protege tanto dirección como valor anterior incorrecto.
- Recalculo independiente: con convención `1 origin = rate destination`, USD/NIO = 36.6243 y EUR/NIO = 40.1234 implican USD/EUR = 36.6243 ÷ 40.1234 = 0.912791538 a nueve decimales. La comprobación triangular da 0.912791538 × 40.1234 = 36.6242999957892 NIO/USD, diferencia 0.0000000042108 respecto a 36.6243; el límite de 0.00000001 NIO se deriva de la precisión de tasa de nueve decimales. Los tres pares comparten la fecha de publicación.
- Mutation testing: cambiar temporalmente la división por multiplicación produjo 1469.491438620 EUR/USD; la regresión falló contra 0.912791538. Código productivo restaurado inmediatamente, diff limpio.
- Determinismo/validación: la DB aislada evita fechas actuales o datos de otros tests; sólo exige que las tasas de la misma publicación compartan fecha. Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint no instalado.
- Commit de test: `5c7248d8` (`test: valida tasa demo desde seed publico`, `Refs: 2170`). Sin cambios al producto.

### Revisión individual: `tests/test_deploy_postgres_driver.py`

- Módulo: despliegue/PostgreSQL Tier 1; dialecto psycopg, requerimiento de password y readiness de Compose (#1851).
- Dependencias/componentes: configuración pública de `cacao_accounting.config` en subprocess con entorno controlado; YAML de Compose parseado como documento de servicios. No se usa Docker en la prueba unitaria.
- Resultado previo: 3 passed en 8.17 s. Resultado final: 2 passed en 11.69 s. Relacionadas `test_database_url_parts.py` y `test_heroku_buildpack_contract.py` junto con el archivo auditado: 13 passed en 13.29 s.
- REFACTOR la regresión principal: evita llamar `_database_url_from_environment` privado y valida la URI pública que aparece en `configuracion`, incluyendo `postgresql+psycopg`, usuario, password con `@`, `:` y `/`, y base. REFACTOR comprobaciones de Compose para parsear YAML, comparar entorno de app y postgres, exigir password y comprobar que la app espera `service_healthy` con `pg_isready` usando las variables del servidor. REMOVE la lectura de `requirements.txt` para buscar la palabra psycopg: el contrato de empaquetado ya está en `test_heroku_buildpack_contract.py` y el job PostgreSQL conecta con el driver.
- Regresión demostrada: la mutación del generador a `postgresql+psycopg2://` hizo que la prueba fallara al faltar `SQLALCHEMY_DATABASE_URI`; la mutación del healthcheck a credenciales hardcoded falló al comparar comando efectivo. Ambas mutaciones fueron restauradas, `git diff` de producto/Compose quedó vacío.
- Cálculos: no aplica; el caso prueba configuración de infraestructura, no importes financieros.
- Determinismo/validación: subprocess aísla variables de entorno; parser de YAML tolera formato mapping o lista; pytest-xdist con cuatro workers pasó. Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint no instalado.
- Commit de test: `dbcf4839` (`test: valida config Postgres del compose`, `Refs: 1851`). Sin cambios productivos ni workflows.

### Revisión individual: `tests/test_desktop_smoke_company_scope_routes.py`

- Módulo: Desktop; acceso a listados de Inventario/Caja tras guardas de alcance y resolución del catálogo local de usuarios.
- Dependencias/componentes: aplicación Flask con SQLite en memoria aislada, usuario administrador y módulos Inventario/Caja habilitados; cliente autenticado; rutas públicas de listado y `/api/search-select`.
- Resultado previo: 2 passed en 8.58 s. Resultado posterior del archivo junto a `test_search_select_user_company_scope.py`: 10 passed en 10.17 s. Cuatro archivos de listados relacionados: 12 passed en 13.29 s.
- KEEP el smoke que valida la disponibilidad (HTTP 200) de los cuatro listados Desktop afectados por las guardas de módulo/compañía. Aquí el status es el contrato de acceso/ruta, no una afirmación de que los datos del listado sean correctos. REFACTOR el selector para exigir exactamente el único usuario sembrado: detecta tanto ausencia del usuario local como filtrado indebido o filtración de otro usuario.
- Cálculos: no aplica. Mutación: no realizada en este archivo; la protección específica es que Desktop resuelve catálogo sin grants Cloud, mientras el contrato de aislamiento Cloud se valida en `test_search_select_user_company_scope.py`.
- Determinismo/validación: DB SQLite en memoria y sufijos UUID por escenario, teardown de sesión/engine; las ejecuciones relacionadas usaron pytest-xdist con cuatro workers. Black, Ruff, Flake8, mypy y pydocstyle pasan. Sin cambios productivos.
- Commit de test: `41dad64a` (`test: limita directorio local en Desktop`).

### Revisión individual: `tests/test_detail_email_modal_once.py`

- Módulo: O2C/UI; renderizado de acciones del detalle de factura y modal de notificación.
- Dependencias/componentes: fixture de aplicación/autenticación, SQLite de `entorno_contable`, fila persistida de factura y detalle, renderizado Jinja de macros de detalle/correo.
- Resultado previo: 1 passed en 11.01 s. Resultado final del archivo con pruebas de detalle de factura y controles de estado: 7 passed en 15.46 s.
- KEEP la prueba integrada: confirma que el detalle renderiza una sola instancia del modal y su etiqueta accesible y que el menú declara su fuente de acciones en el encabezado. Esos IDs son targets consumidos por Bootstrap y el selector conecta los controles clonables del encabezado con el menú. No se afirma que el test client ejecute JavaScript de navegador; la ejecución runtime del macro script no queda cubierta por este test.
- Cálculos: no aplica. Sin defecto conocido. No se realizó mutation testing; este contrato de markup no afecta cálculos ni asientos.
- Determinismo/validación: factura identificada por UUID y sesión DB aislada por fixtures. Pytest-xdist con cuatro workers pasó. Black, Ruff, Flake8, mypy y pydocstyle pasan. Sin cambios de código, no hay commit de pruebas; evidencia registrada en este commit de progreso.

### Revisión individual: `tests/test_dev_info_admin_role.py`

- Módulo: Seguridad/RBAC de diagnóstico; acceso a `/info` y aliases de la página de desarrollo.
- Dependencias/componentes: aplicación Flask cloud con SQLite aislada, usuario autenticado de clasificación `system`, sesión Flask-Login y vista de diagnóstico.
- Resultado previo: 6 passed en 11.98 s. Resultado posterior: 1 prueba conservada + `tests/test_dev_page_active_role_required.py` relacionado, 4 passed en 11.96 s bajo pytest-xdist.
- KEEP el caso de usuario sin rol ni clasificación administrativa. REMOVE cinco casos solapados: alta/revocación del rol ya se valida desde el test relacionado, incluidos los tres aliases; acceso por clasificación `admin` también está cubierto allí. Simplificada la fixture para sembrar solo el usuario necesario, quitando role, link revocado, usuario admin y moneda no usados.
- Contrato: autenticación no concede por sí sola acceso a información técnica del sistema; usuario system sin rol admin recibe 403. Mutation testing temporal eliminando la denegación produjo 200 y la prueba falló; código productivo restaurado, sin diff.
- Cálculos: no aplica. Determinismo: app/db aisladas y user ID UUID. Black, Ruff, Flake8, mypy y pydocstyle pasan. Sin modificaciones productivas.
- Commit: `4cb1affa` (`test: elimina casos redundantes de /info`, `Refs: 1641`).

### Revisión individual: `tests/test_dev_page_active_role_required.py`

- Módulo: Seguridad/RBAC; concesión por vínculo activo, bypass administrativo y aliases de información de desarrollo.
- Dependencias/componentes: fixture `app` transaccional de pytest, usuarios y RolesUser persistidos, cliente autenticado y misma vista Flask expuesta por `/info`, `/dev` y `/development`.
- Resultado previo: 3 passed en 9.37 s. Validación posterior con `test_dev_info_admin_role.py`: 4 passed en 10.39 s.
- KEEP los tres contratos diferenciados: el vínculo admin activo concede `/info`; clasificación admin conserva acceso sin depender de asignación; vínculo revocado produce 403 en los tres aliases, lo cual también prueba que la ruta no expone información con 404 ni 200. No son redundantes entre sí aunque usen la misma vista.
- Mutation testing temporal que ignoró `tiene_rol(...)` hizo fallar el acceso de asignación activa (403 frente a 200); restaurado inmediatamente con diff de producto vacío. Cálculos: no aplica.
- Determinismo/aislamiento: IDs UUID, test app por worker y snapshot DB restaurado antes/después de cada prueba. Pytest-xdist con cuatro workers pasó. Black, Ruff, Flake8, mypy y pydocstyle pasan. Sin cambios productivos.
- Sin commit de pruebas; la auditoría sin cambios se registra en el commit de progreso.

### Revisión individual: `tests/test_dimension_type_inactive_creation.py`

- Módulo: R2R/dimensiones analíticas; alta de tipos con checkbox «Activo» desmarcado o marcado (#1720).
- Dependencias/componentes: fixture `app` con base SQLite aislada, usuario admin, módulo admin habilitado, POST de formulario y consulta del tipo persistido.
- Resultado previo: 2 passed en 9.55 s. Resultado posterior del archivo junto con `test_dimension_values_inactive_type_1339.py`: 6 passed en 10.18 s.
- REFACTOR dos cuerpos de prueba en una prueba parametrizada con los dos casos intactos: campo omitido por checkbox desmarcado → `is_active=False`; campo `on` → `is_active=True`. Ambas verifican la persistencia y la redirección de la operación.
- Regla: semántica de formularios HTML para checkbox (desmarcado no envía el campo); no hay cálculo numérico. Mutación temporal fijando siempre `is_active=True` hizo fallar el caso omitido (True persistido frente a False esperado); código productivo restaurado con diff vacío.
- Determinismo: nombres UUID y DB transaccional aislada por prueba; xdist con cuatro workers pasó. Black, Ruff, Flake8, mypy y pydocstyle pasan. Sin cambio productivo.
- Commit: `bcc7b8a8` (`test: parametriza checkbox de dimensión`, `Refs: 1720`).

### Revisión individual: `tests/test_dimension_value_resolution_1340.py`

- Módulo: R2R/dimensiones; precedencia de valores globales/locales, resolución para discovery y Smart Select (#1340).
- Dependencias/componentes: QueryContext con permiso de reportes, handler `dimension_values.search`, catálogo de Smart Select y API HTTP, SQLite transaccional de pytest, roles/permiso contable.
- Resultado previo: 6 passed en 8.92 s. Resultado posterior junto a uniqueness #1340 e inactividad #1339: 27 passed, 1 skip condicionado a `CHECK_DATABASE`, 11.72 s.
- KEEP los seis contratos: preferencia del valor local activo sobre global antes de paginar; búsqueda trim/case normalizada; endpoint Smart Select autorizado ofrece las mismas dos identidades y limita a lector sin permiso; ausencia de compañía y tipo inactivo dan errores de dominio; compañía fuera del scope da 403; lectura no altera identidad, compañía ni estado de opciones.
- REFACTOR datos de apoyo: elimina creación de `Entity(beta)` no referenciada por ningún escenario, asigna nombres a cada fila de dimensión en vez de extraer IDs por índices posicionales y retorna únicamente los IDs usados. Las pruebas permanecen seis.
- Verificación independiente: al company `cacao`, global `Norte` normaliza a `norte` y lo reemplaza el local `NORTE` activo; global `Sur` permanece visible porque su equivalente local está inactivo. `Este` y `Oeste` inactivos, valor de `alpha` y valor de otro tipo se excluyen. El conjunto elegible contiene exactamente dos IDs; por tanto page_size 1 da total 2 y dos páginas sin que el global sombreado consuma lugar. Búsqueda `  NORTE  ` produce solo el ID local.
- Mutation testing: al quitar temporalmente la condición que excluye el global sombreado, `total_items` cambió a 3 y la regresión falló. Producto restaurado, diff vacío. No hay cálculos monetarios.
- Determinismo/validación: IDs UUID y app DB aislada por worker, fixtures restauradas; xdist con cuatro workers pasó. Black, Ruff, Flake8, mypy y pydocstyle pasan. Sin cambios productivos.
- Commit: `063e4e45` (`test: aclara fixtures de dimensión`, `Refs: 1340`).

### Revisión individual: `tests/test_dimension_value_uniqueness_1340.py`

- Módulo: R2R/dimensiones; identidad normalizada, unicidad por tipo/compañía, escritura administrativa y concurrencia (#1340).
- Dependencias/componentes: apps SQLite de archivo aisladas, ORM de dimensiones, restricciones reales, dos conexiones/hilos, POST de configuración y prueba opt-in contra DB configurada.
- Resultado previo: 17 passed, 1 skip en 10.15 s (18 casos; el caso externo se omite localmente con SQLite). Resultado posterior del archivo: 13 passed, 1 skip en 9.54 s; con resolution e inactividad relacionadas: 23 passed, 1 skip en 11.92 s.
- KEEP (8 casos): seis ejemplos de normalización NFC/espacios/casefold que conservan acentos y signos; escritura ORM deriva la clave sin reescribir valor legible; colisión de escritura simultánea deja exactamente una fila y una identidad `norte`; choque de carrera en el POST se traduce al mensaje de dominio y no persiste fila fantasma.
- REFACTOR (6 casos): duplicado normalizado global/local ahora confirma que la fila previa conserva cantidad, texto, clave y estado inactivo; convivencia global/local/por compañía/por tipo afirma tuplas exactas; el POST admin confirma pares de ámbito y clave exactos; prueba real de backend agrega variante acentuada y limpia ambas filas globales. La prueba concurrente afirma la identidad persistida exacta. Se conserva el caso externo que CI ejecuta con PostgreSQL/MySQL.
- REMOVE (4): introspección de `Column.type.dialect_impl().collation` y compilación de expresión/DDL del índice para tres dialectos. Eran assertions de la implementación SQLAlchemy; su garantía ahora se expresa mediante inserts/colisiones reales, incluyendo `Norte` y `Nórte` que deben coexistir.
- Verificación independiente: la regla Unicode bajo prueba conserva tildes; `normalize("Norte") == "norte"` y `normalize("Nórte") == "nórte"`, identidades distintas. Dos escrituras con variaciones de espacios/caso/tabs de «Área Norte» en el mismo ámbito comparten clave `área norte`, incluso si la primera fila está inactiva, y la segunda no debe alterar la primera.
- Mutation testing: quitar el índice único hizo fallar ambos casos (global y local); colapsar `ó` a `o` causó una colisión y falló convivencia de identidades. Ambas mutaciones fueron restauradas, diff productivo vacío.
- Determinismo/aislamiento: archivos SQLite bajo `tmp_path`, barrera explícita para carrera y timeout; pytest-xdist con cuatro workers pasó. La integración local externa quedó omitida porque el URI local es SQLite; `.github/workflows/databases.yml` ejecuta este caso con MySQL y PostgreSQL habilitados (`CHECK_DATABASE=true`). Black/Ruff/Flake8/mypy/pydocstyle pasan; Pylint no instalado.
- Commit: `e6326d68` (`test: verifica identidad dimensional en DB`, `Refs: 1340`). Sin cambios productivos, workflows ni migraciones.

### Revisión individual: `tests/test_dimension_values_inactive_type_1339.py`

- Módulo: R2R/dimensiones; catálogo y alta de valores asociados a tipos activos (#1339).
- Dependencias/componentes: fixture `app` con SQLite por worker y snapshot por test, usuario admin autenticado, módulo admin y POST/GET reales de `/settings/dimensions`.
- Resultado previo: 4 passed en 9.21 s. Resultado posterior junto a creación de tipo y resolución: 12 passed en 10.58 s.
- KEEP los cuatro casos funcionales: selector incluye tipo activo y excluye el inactivo, que permanece visible para reactivación; POST de valor con tipo inactivo o inexistente muestra el error de dominio y no crea filas; POST con tipo activo muestra éxito y persiste el valor activo.
- Mutation testing temporal retiró el rechazo `is_active=False`; el caso de tipo inactivo falló al no recibir el mensaje de rechazo. Mutación restaurada y diff productivo vacío.
- Cálculos: no aplica. Determinismo/aislamiento: UUID, DB transaccional y reinicio de estado entre casos; xdist de cuatro workers pasó. Black, Ruff, Flake8, mypy y pydocstyle pasan. No hubo modificaciones del archivo ni del producto; no se crea commit de código.

### Revisión individual: `tests/test_disabled_company_access_guard.py`

- Módulo: Seguridad/compañías en Desktop; bypass administrativo limitado a entidades habilitadas (#1338).
- Dependencias/componentes: app Flask Desktop SQLite aislada, un usuario admin, módulo cash, una Entity habilitada y otra deshabilitada; `login_user` real y guarda `exige_acceso_compania`.
- Resultado previo: 2 passed en 9.80 s. Resultado posterior con `test_query_tools_company_enabled.py`: 6 passed en 11.44 s.
- KEEP ambos contratos: administrador Desktop puede consultar compañía habilitada y recibe `Forbidden` para la deshabilitada. Complementa, sin duplicar, la validación de compañía habilitada/deshabilitada para service principals en query tools.
- Mutation testing temporal que omitió la comprobación de acceso a compañía dejó pasar la entidad deshabilitada y falló la expectativa `Forbidden`; producto restaurado con diff limpio. Cálculos: no aplica.
- Alcance: prueba directamente la guarda común; no certifica una ruta concreta ni se presenta como test HTTP de un flujo. Determinismo: base SQLite en memoria y un escenario fijo. Xdist con cuatro workers pasó; Black, Ruff, Flake8, mypy y pydocstyle pasan. Pylint no instalado.
- Sin cambios de código ni commit de pruebas; evidencia registrada en el commit de progreso.

### Revisión individual: `tests/test_docs_home_links.py`

- Módulo: documentación pública; destinos de los enlaces de instalación y CLI de la portada (#2001).
- Dependencias/componentes: `HTMLParser` de biblioteca estándar que extrae etiqueta visible y `href` de los anchors del template de portada.
- Resultado previo: 3 passed en 8.50 s. Resultado final: 2 passed en 7.92 s.
- REFACTOR dos pruebas: reemplaza búsqueda de subcadenas y listas de palabras/URLs prohibidas por pares semánticos de texto y destino del anchor de instalación y del CLI. REMOVE la prueba que únicamente confirmaba que `docs/cacaoctl.md` existe y contiene las palabras `cacaoctl`/`CLI`; no validaba que el sitio resolviera su destino.
- Mutation testing cambió temporalmente la URL publicada de `setup/` a la ruta obsoleta `despliegue/`; el test de navegación falló. Template restaurado y sin diff.
- Alcance residual: valida anchors en el template fuente, no el HTML generado de MkDocs. El ejecutable MkDocs no está instalado y no se añadió dependencia de documentación para el test. No hay cálculos ni cambios al producto.
- Determinismo/validación: parser HTML estándar, lectura inmutable de template; pytest-xdist cuatro workers pasó. Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint no instalado.
- Commit: `dac28a8a` (`test: valida enlaces semánticos de portada`, `Refs: 2001`).

### Revisión individual: `tests/test_document_flow_alternative_uom.py`

- Módulo: O2C/document flow; conversión de UOM de presentación a UOM base, cantidades pendientes, rechazo cuando falta una conversión y progreso parcial. Componentes: `create_target_document`, `get_source_items` y estado observable del flujo.
- Dependencias: fixture `entorno_contable_aislado`, modelos de pedido/orden/entrega y relaciones documentales; conversión real de artículo CAJA→UND.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_document_flow_alternative_uom.py -q` — 4 passed en 10.88 s.
- Clasificación: REFACTOR 4 casos, conservando los 4 escenarios funcionales. Se amplió la verificación observable para que línea y relación de entrega conserven cantidad/UOM/importes; el rechazo por conversión faltante compara las filas persistidas contra el estado previo después del rollback del llamador; el consumo parcial ahora enlaza una línea `DeliveryNoteItem` real en vez de usar incorrectamente el ID de la línea de origen como destino. Se retiró la assertion negativa de etiqueta, redundante con el código de estado exacto.
- Recalculo independiente: 2 cajas × 12 unidades/caja = 24 unidades base; pendiente de presentación 2 cajas; importe a 5 por caja = 10. En el caso de parcialidad, 24 unidades base menos 5 consumidas deja 19, por lo que el estado debe seguir parcial. Valores monetarios y cantidades afirmados exactamente con `Decimal`.
- Mutation check: se sustituyó temporalmente en `status.py` el total normalizado por la cantidad de presentación. El caso de parcialidad falló (código observado `pending_billing` en lugar de `partially_delivered`); mutación restaurada inmediatamente y `git diff --exit-code -- cacao_accounting/document_flow/status.py` confirmó fuente limpia.
- Validación posterior: archivo 4 passed en 10.29 s; junto con `test_document_flow_target_base_qty.py`, 5 passed en 12.32 s. Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint no está instalado. `git diff --check` pasó. Compatible con xdist; fixture usa SQLite aislada por prueba.
- Sin defectos de producto ni cambios productivos. Commit `b7e1ec6c` (`test: refuerza contratos de UOM alternativa`, `Refs: 2274, 966`).

### Revisión individual: `tests/test_document_flow_close_line_scope.py`

- Módulo: O2C/document flow; pertenencia de línea, acceso por compañía, estados de origen y cierre de saldo de línea/documento. Dependencias: fixture propia con SQLite en memoria, dos compañías, usuario de ventas scoped a Alfa, órdenes aprobadas y cliente Flask.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_document_flow_close_line_scope.py -q` — 9 passed en 13.27 s.
- Clasificación individual KEEP (9): `test_close_line_rejects_a_line_from_another_document` protege rechazo de línea que no pertenece a la cabecera y ausencia de estado; `test_close_line_rejects_consistent_foreign_document_and_line` protege el ACL 403 cuando cabecera y línea coinciden pero pertenecen a Beta; `test_service_rejects_a_line_from_another_document` protege la validación de dominio fuera de HTTP; `test_close_line_accepts_its_own_line` protege cierre autorizado y cantidad resultante 10; `test_service_rejects_a_draft_source` y `test_close_document_rejects_a_draft_source` protegen el rechazo de borradores en cierre puntual y masivo; `test_service_rejects_a_pair_outside_the_allowed_flows` protege el catálogo de flujos y no creación de estado; `test_close_line_api_rejects_a_draft_source` protege traducción HTTP 409 y ausencia de estado; `test_close_document_ignores_draft_target_reservations` protege que una relación de factura en borrador no consuma disponibilidad y se cierre el pendiente real de 10.
- No hay consolidaciones justificadas: los escenarios de servicio y ruta prueban límites distintos (validación/ACL frente a traducción HTTP), y el caso de rechazo intercompañía no equivale a un par de cabecera/línea cruzado.
- Cálculos independientes: cada orden de la fixture contiene 10 unidades base; el cierre total autorizado es 10, y la reserva de borrador también indica 10 pero debe ignorarse al calcular consumo, por lo que el cierre efectivo sigue siendo 10. No se pretende comprobar importes/contabilización en este contrato de cierre de estado.
- Mutation check: se omitió temporalmente la guarda que exige que la línea pertenezca a la cabecera. `test_service_rejects_a_line_from_another_document` falló por `DID NOT RAISE DocumentFlowError`; servicio restaurado inmediatamente y diff productivo limpio.
- Validación posterior: archivo con `test_document_flow_close_persistence.py` — 11 passed en 12.70 s. Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint no instalado. Aislamiento por base en memoria y sufijos UUID; pytest-xdist pasó.
- Archivo sin modificaciones; no se crea commit de prueba. Registro de progreso en el commit documental siguiente.

### Revisión individual: `tests/test_document_flow_close_persistence.py`

- Módulo: O2C/document flow; garantía de que la API persiste los cierres antes de responder HTTP 200. Componentes: endpoints público de cierre de línea y documento, sesión SQLAlchemy nueva tras teardown de request. Fixture en SQLite en memoria, rol de ventas y dos órdenes independientes.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_document_flow_close_persistence.py -q` — 2 passed en 9.07 s.
- Clasificación: REFACTOR los dos escenarios manteniendo cantidad 2. El fixture ahora tiene dos líneas de cantidades 50 y 25; el cierre puntual afirma estado solo para la línea seleccionada (y ausencia de estado para la otra), y el cierre del documento afirma el conjunto completo de IDs/cantidades en respuesta y persistencia duradera individual de cada línea. Se cambió la búsqueda auxiliar para seleccionar por ID de línea, evitando que el escalar ocultara dos estados.
- Recalculo independiente: con una unidad de presentación igual a una unidad base, los saldos a cerrar son 50 y 25 y ambos deben quedar pendientes 0. El precio de fixture es 5 por unidad (importes 250 y 125); no forma parte del resultado funcional probado por esta ruta.
- Mutation check: cambiar temporalmente el commit final de `api_document_flow_close_document` por `flush` hizo fallar el test masivo porque no encontró persistido el primer estado. Código productivo restaurado; diff de API limpio.
- Validación posterior: archivo 2 passed en 8.63 s; junto con `test_document_flow_close_line_scope.py`, 11 passed en 11.63 s. Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint no instalado. SQLite en memoria por app y sufijos UUID; pytest-xdist pasó.
- Sin defectos de producto. Commit `9db2bb7a` (`test: verifica cierre documental de varias líneas`, `Refs: 1466`).

### Revisión individual: `tests/test_document_flow_delivery_note_lines.py`

- Módulo: O2C/RBAC; consulta de líneas pendientes de una nota de entrega por Ventas o Inventario. Dependencias: endpoint autenticado, app Cloud SQLite, roles distintos, compañía habilitada y una línea de entrega real.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_document_flow_delivery_note_lines.py -q` — 3 passed en 10.61 s.
- Clasificación: REFACTOR los dos lectores permitidos se expresan como parámetros Sales/Inventory con expectativas funcionales comunes; el caso sin ambos permisos se conserva y además comprueba que la respuesta 403 no filtra el código del artículo. Antes, los casos positivos solo afirmaban status 200 y permitían que la API devolviera una lista vacía.
- Contrato observable afirmado para ambos roles: `target_type=sales_invoice`, una sola línea, identidad de nota y línea, código de artículo, UOM EA, cantidad y pendiente `Decimal(1)` tanto presentada como base, estado `open`. No se prueba el motor de permisos mediante mocks.
- Cálculo independiente: una EA de presentación corresponde a una EA base; cantidad total y pendiente = 1. No aplica cálculo monetario (la línea logística no contiene rate/amount).
- Mutation check: el bypass temporal de `abort(403)` para usuarios no autorizados produjo HTTP 200; el test falló esperando 403. Fuente restaurada y diff productivo limpio.
- Validación posterior: archivo 3 passed en 9.58 s; con `test_document_flow_read_access.py` y `test_inventory_delivery_permissions.py`, 47 passed en 49.95 s (39 warnings de clave HMAC de pruebas existentes). Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint no instalado. Fixture SQLite por app, sufijo UUID y xdist compatible.
- Sin defectos productivos. Commit `8aa8190c` (`test: verifica respuestas de líneas de entrega`, `Refs: 1410`).

### Revisión individual: `tests/test_document_flow_read_access.py`

- Módulo: O2C/RBAC; lectura de líneas fuente, selector de documentos, formulario de venta, creación/cierre y aislamiento de compañías, permisos de módulo y subtipo.
- Dependencias: fixture de app Cloud SQLite con roles reales (Ventas, Inventario y Caja), dos compañías, órdenes, solicitud, líneas y notas de crédito/devolución; monkeypatch solo para aislar filas de selección o para verificar que el control de ruta antecede la consulta.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_document_flow_read_access.py -q` — 39 passed en 43.43 s (39 avisos de longitud insuficiente de la clave HMAC del fixture).
- Clasificación: 33 KEEP; REFACTOR 6 ejecuciones en cuatro contratos: `test_document_flow_credit_sources_require_sales_permission` comprueba que cada tipo oculta su propio número documental; `test_document_flow_items_returns_lines_for_authorized_sales_source` ahora exige línea exacta, identidad, UOM, pendiente 5 y monto 50 en vez de aceptar cualquier fila con el mismo código; `test_source_document_picker_filters_sales_for_cash_only_user` inyecta una fila de orden de venta para evitar que un resultado vacío haga pasar el test; los dos parámetros de `test_pending_lines_accepts_alternative_read_module` incluyen tarifa/monto en su respuesta simulada y prueban retención comercial para Ventas frente a redacción para recepción logística.
- KEEP restante: rechazo de fuentes extranjera/mezclada y de usuario Caja sin permiso; filtros de nota de crédito, formularios y fuentes por módulo alternativo; controles de compañía faltante/diferente; rechazo de subtipo y línea malformada; creación con línea ajena, destino sin autorización, cliente inválido y fuente extranjera; alta válida y relación persistida; controles anti-enumeración para compañía/destino inválido y autorización antes de resolver fuente/ítem/cliente. Los casos parametrizados conservan cada combinación funcional.
- Recalculo independiente: 5 unidades × 10 = 50 en línea propia; fuente privada de Cafe: 9 × 999 = 8,991; nota de crédito/devolución: 2 × 50 = 100. Estos valores identifican el dato que debe conservarse/ocultarse; el endpoint no recalcula factura. La línea autorizada devuelve pendiente 5 y monto 50. No hay conversiones FX.
- Mutation check: bypass temporal del filtro de fuentes por módulo hizo fallar `test_source_document_picker_filters_sales_for_cash_only_user` al volver visible `SO-CACAO`; API restaurada y diff productivo limpio. Los asserts de contenido también rechazan resultados vacíos y mock sin campos comerciales.
- Validación posterior: archivo y relacionados `test_document_flow_delivery_note_lines.py`, `test_inventory_delivery_permissions.py` — 47 passed en 44.51 s (39 avisos HMAC). Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint no instalado. Xdist usa un app/SQLite en memoria por caso.
- Sin defectos productivos. Commit `17996592` (`test: refuerza contratos de lectura documental`, `Refs: 1515, 2056, 2171`).

### Revisión individual: `tests/test_document_flow_journal_entry_rejected_1516.py`

- Módulo: O2C/R2R; el constructor genérico de flujos operativos no acepta `journal_entry`; la creación contable debe usar su servicio canónico.
- Dependencias: fixture `app`/`entorno_contable`, sesión SQLite aislada, origen de factura real para el endpoint; conteo de cabeceras/detalles contables y relaciones antes/después.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_document_flow_journal_entry_rejected_1516.py -q` — 2 passed en 8.38 s.
- Clasificación: KEEP ambos casos. La prueba directa exige que el destino se rechace como error 400 antes de resolver la fuente inexistente (un 404 sería un falso éxito); la prueba API da una factura/línea válidas, exige HTTP 400 y que no aparezcan cabecera, detalles ni relaciones.
- Cálculos: no se prueba cálculo contable. La fixture contiene una factura de 1 línea × 100 = 100 únicamente para atravesar guardas de origen; el resultado esperado es rechazo antes de cualquier efecto.
- Mutation check: al retirar temporalmente la guardia `target_type == journal_entry`, ambas pruebas fallaron. El servicio llegó a insertar una cabecera contable huérfana (conteo pasó de `(0,0,0)` a `(1,0,0)`); mutación restaurada y fuente productiva limpia.
- Validación final: 2 passed en 8.01 s. Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint no instalado. Sin dependencias de orden ni estado compartido.
- Sin cambios productivos ni de pruebas; sin commit vacío. Evidencia de auditoría en el commit documental siguiente. Refs: #1516.

### Revisión individual: `tests/test_document_flow_related_zero_total.py`

- Módulo: UI/R2R; la lista de documentos relacionados debe mostrar un total monetario `Decimal(0)` y dejar vacío solo un campo `None`.
- Dependencias: app de pytest, Jinja renderiza el template real `document_flow_related_list.html` con un documento representativo y la configuración de columna Total. No se sustituye la expresión bajo prueba.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_document_flow_related_zero_total.py -q` — 2 passed en 7.50 s.
- Clasificación KEEP los dos casos: cero visible como valor y `None` visible como celda vacía. Son resultados semánticamente distintos y no redundantes. Aunque verifican una celda HTML, esa celda es la salida visible de la columna Total; no se inspecciona estructura de fuente o función privada.
- Cálculo independiente: no hay fórmula; el valor esperado es exactamente Decimal cero frente a ausencia explícita (`None`).
- Mutation check: reemplazar temporalmente el guard `is not none` por un test de truthiness ocultó Decimal(0) y el caso de cero falló. Template restaurado y diff limpio.
- Validación final: 2 passed en 7.90 s. Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint no instalado. Dos escenarios aislados; xdist pasó.
- Sin cambios productivos ni de pruebas; sin commit vacío. Registrar evidencia en commit documental. Refs: #1555.

### Revisión individual: `tests/test_document_flow_target_base_qty.py` (eliminado)

- Módulo: O2C/document flow; propagación de `qty_in_base_uom` de solicitud de venta a orden.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_document_flow_target_base_qty.py -q` — 1 passed en 7.44 s.
- Clasificación: MERGE 1. El único escenario era `10 UND` con cantidad base `10`, igual al valor presentado, y afirmaba el campo en la línea destino. Ese contrato queda estrictamente subsumido por `test_conversion_alternativa_se_conserva_en_linea_relacion_y_siguiente_flujo` en `tests/test_document_flow_alternative_uom.py`: convierte 2 cajas × 12 UND/caja = 24 UND tanto en línea como en relación y recorre la entrega posterior. No se retira ningún caso de negocio singular.
- Cálculo independiente: antiguo escenario `10 UND × 1 = 10 UND base`, importe de fixture 10 × 5 = 50. El caso conservado aporta una conversión dimensional no trivial: 2 × 12 = 24 UND, importe comercial en cajas 2 × 5 = 10.
- Mutation check: la prueba conservada se ejecutó con `_relation_qty_in_base_uom` temporalmente sustituido por cantidad cruda; falló al producir base 2 en vez de 24. Código restaurado y diff productivo limpio.
- Validación posterior: `.venv/bin/python -m pytest -n auto tests/test_document_flow_alternative_uom.py -q` — 4 passed en 10.66 s. El archivo eliminado no requiere lint; los controles Black/Ruff/Flake8/mypy/pydocstyle del archivo conservado ya pasaron. Refs: #1639.
- Sin modificaciones productivas. Commit `840d4135` (`test: consolida contrato de cantidad base`, `Refs: 1639, 2274`).

### Revisión individual: `tests/test_document_flow_target_payment_date_1461.py`

- Módulo: CTM/O2C; fecha de posteo normalizada al crear Payment Entry desde una factura fuente.
- Dependencias: `entorno_contable` SQLite por prueba, factura cliente real de NIO con saldo 100, servicio público `create_target_document` y Payment Entry persistido.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_document_flow_target_payment_date_1461.py -q` — 1 passed en 8.24 s.
- Clasificación REFACTOR 1: se cambió la comparación `str(payment.posting_date)` por igualdad directa con `date(2026, 5, 16)`, verificando el tipo y fecha persistidos; se añadió docstring al caso.
- Contrato/cálculo independiente: la referencia de 100 NIO se asigna por 100 NIO (saldo inicial 100, monto aplicado 100, tasa NIO→NIO 1); no hay diferencia cambiaria. La assertion principal es que el Payment Entry guarda exactamente la fecha ISO recibida como `datetime.date`.
- Mutation check: fecha temporalmente fijada a `2026-05-15` produjo fallo contra la fecha solicitada `2026-05-16`; módulo restaurado y diff productivo limpio.
- Validación posterior: archivo 1 passed en 7.22 s; junto con `test_payment_target_http.py` y `test_payment_target_allocation_contract.py`, 13 passed en 12.53 s. Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint no instalado. xdist y fixture aislada.
- Sin hallazgo de producto. Commit `9b009dab` (`test: compara fecha de pago con tipo date exacto`, `Refs: 1461`).

### Revisión individual: `tests/test_document_lang_locale.py`

- Módulo: UI/I18N; atributo `lang` del documento debe reflejar idioma efectivo de usuario autenticado o configuración pública.
- Dependencias: app Flask con Babel, usuario de referencia y persistencia real del idioma; el caso público cambia/restaura `SETUP_LANGUAGE` y renderiza login y recuperación de contraseña.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_document_lang_locale.py -q` — 2 passed en 7.66 s.
- Clasificación: REFACTOR ambos casos para extraer el atributo `lang` mediante `HTMLParser`, en vez de exigir substring `<html lang="en">`; preserva la afirmación del contrato de accesibilidad/locale y tolera cambios de formato HTML. Se tipó el parser y se añadió type contract explícito del atributo raíz.
- Resultados: el perfil autenticado en inglés y las páginas públicas configuradas en inglés deben producir `lang=en`; se restauran idioma del usuario y configuración en `finally`, y el fixture global restaura el snapshot SQLite por prueba.
- Cálculos: no aplica. Mutation check: fijar temporalmente `lang="es"` en `base.html` hizo fallar el perfil (`es` frente a `en`); template restaurado y sin diff.
- Validación final: 2 passed en 8.75 s. Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint no instalado. Xdist compatible, sin estado residual.
- Sin hallazgos de producto. Commit `8272563b` (`test: valida idioma semántico del documento`, `Refs: 1918`).

### Revisión individual: `tests/test_document_line_description_import_2351.py`

- Módulo: O2C/S2P; texto de descripción enviado por el formulario de línea se conserva al guardar siete tipos de documento: cotización, orden, factura y entrega de venta; orden, recepción y factura de compra.
- Dependencias: endpoints Flask HTTP reales con admin autenticado, fixture `entorno_contable` restaurada por prueba, catálogo de artículos y documentos SQLAlchemy persistidos; marcadores UUID evitan colisión entre corridas.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_document_line_description_import_2351.py -q` — 7 passed en 11.78 s.
- Clasificación KEEP los siete casos: cada formulario alimenta un mapeo distinto y la consulta posterior confirma `description` y `item_name`; no se fusionan solo por compartir el helper. REFACTOR solo el nombre del helper `_assert_sales_description` → `_assert_persisted_line_description`, porque también consulta documentos de compra y el nombre anterior era engañoso.
- Contrato: un texto libre/importado no se pierde ni sustituye el nombre de catálogo al persistirse en la línea de cada documento. La respuesta 302 se acompaña siempre de lectura del documento/línea identificados por marcador; no se considera éxito por status aislado.
- Cálculos: no son objeto del archivo. El formulario de cada caso usa qty 1 y rate 10; no se infiere cobertura de contabilización, impuestos ni cálculo monetario a partir de este contrato de texto.
- Mutation check: en el alta HTTP de Sales Order se sustituyó temporalmente la descripción del formulario por `None`; el test encontró la fila persistida y falló con `None` frente al texto esperado. Servicio restaurado y sin diff productivo.
- Validación posterior: 7 passed en 9.80 s. Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint no instalado. Pruebas paralelas con fixture por caso y datos UUID.
- Sin defectos de producto. Commit `bea6e86e` (`test: aclara helper de descripción documental`, `Refs: 2351`).

### Revisión individual: `tests/test_document_relation_concurrency.py`

- Módulo: O2C; creación concurrente de relaciones no puede superar la cantidad aprobada de una cotización.
- Dependencias: app Cloud aislada por test con SQLite en archivo bajo `tmp_path`, cotización aprobada por 5 EA, dos órdenes destino por 3 EA y dos transacciones en `ThreadPoolExecutor`.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_document_relation_concurrency.py -q` — 2 passed en 8.83 s.
- Clasificación KEEP el caso de carrera y REFACTOR su sincronización: la contendiente emite señal explícita al iniciar y el test ahora afirma que no termina mientras la primera está pausada; `release.set()` queda protegido por `finally`. REMOVE `test_creacion_de_relacion_bloquea_documento_origen_y_destino`: solo comprobaba con spy que se invocara un helper de lock para dos IDs, sin resultado de negocio observable ni defensa ante locking equivocado.
- Cálculo independiente: capacidad de origen 5 EA; dos solicitudes concurrentes de 3 EA sumarían 6 EA, por lo que el contrato exige una creada y otra rechazada, y suma activa exacta 3 EA.
- Mutation checks: omitir únicamente el lock por línea no alteró el resultado porque el lock documental aún serializó el caso; eso confirmó que el test no debe presentar protección de una granularidad interna específica. Al omitir ambos locks, la carrera terminó antes de liberar la primera y falló la assertion de espera. Código productivo restaurado y diff limpio.
- Validación posterior: 1 passed en 9.85 s. Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint no instalado. Eventos y `ThreadPoolExecutor` explícitos; sin sleeps, base temporal única, compatible con xdist.
- Sin defecto de producto. Commit `39eac5ac` (`test: endurece carrera de relaciones`).

### Revisión individual: `tests/test_document_relation_party_scope_1496.py`

- Módulo: S2P/document flow; las relaciones entre orden y recepción y la respuesta de proveedor a una RFQ deben conservar el mismo tercero (#1496).
- Dependencias: `entorno_contable_aislado` (SQLite por test), entidades Party/CompanyParty y documentos persistidos; el caso RFQ ejecuta el handler de creación bajo un request context Flask autenticado como admin y consulta después SupplierQuotation persistida.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_document_relation_party_scope_1496.py -q` — 3 passed en 8.85 s.
- Clasificación KEEP 2: orden → recepción con proveedor distinto se rechaza sin relaciones y con mismo proveedor se crea una relación activa con los IDs esperados. REFACTOR 1: el caso RFQ llamaba directamente `_validate_supplier_quotation_supplier` y se sustituyó por el flujo de creación que lo consume; una respuesta con proveedor diferente devuelve rechazo con mensaje de dominio, no deja SupplierQuotation, y el proveedor de origen sí crea una respuesta persistida asociada a esa RFQ.
- Validación independiente: contrato de identidad del tercero, no cálculo financiero. La cotización de fixture usa cantidad 1 y precio 10 solo para cumplir el formulario y validar el camino de persistencia; no se infiere contrato monetario de esos importes.
- Mutation check: se desactivó temporalmente la condición de igualdad de proveedor en el validador. El POST creó y devolvió la respuesta (302) en vez del rechazo esperado, y la prueba falló por ese resultado. Código productivo restaurado; `git diff -- cacao_accounting/compras/services.py` vacío.
- Validación final: archivo 3 passed en 10.26 s; junto con los casos de cierre documental, concurrencia, aislamiento de partes en O2C y proveedor de devolución S2P, 22 passed en 16.07 s. Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint no está instalado. Datos y DB aislados, ejecución xdist verificada.
- Sin hallazgo ni cambio productivo. Commit `6be7963d` (`test: valida proveedor en respuesta de RFQ`, `Refs: 1496`).

### Revisión individual: `tests/test_document_status_multiple_approvals.py`

- Módulo: presentación del estado documental para facturas de venta y órdenes de compra; solicitudes aprobadas/rechazadas históricas no deben confundir la aprobación actualmente pendiente (#1613, #1593).
- Dependencias: app aislada SQLite por worker, objetos persistidos `SalesInvoice`/`PurchaseOrder`, usuario admin semilla, `ApprovalRequest` y el cálculo público de estado. `contexto_de_aplicacion_por_prueba` restaura la base sembrada después de cada caso.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_document_status_multiple_approvals.py -q` — 2 passed en 8.91 s.
- Clasificación REFACTOR 2 ejecuciones: parametriza las dos variantes de documento y reemplaza `SimpleNamespace` por documentos SQLAlchemy reales. Elimina borrado manual de solicitudes porque el fixture autouse restaura el snapshot SQLite; el estado queda aislado sin commits explícitos. Ambas rutas verifican código, etiqueta y tono observable del badge.
- Contrato y valores: historial `Rejected` junto a `Pending Approval` debe producir `pending_approval`, etiqueta “Pendiente de Aprobación” y tono `orange`, tanto en invoice como en purchase order. `grand_total=Decimal("0")` evita introducir una condición de pago en el ejemplo; el cero no es un resultado de negocio calculado por este archivo.
- Mutation check: se quitó temporalmente el filtro `status.startswith("Pending")`; el estado terminó con etiqueta `Rejected` para ambos documentos y las dos variantes fallaron. Código de producto restaurado, diff vacío.
- Validación final: archivo 2 passed en 10.18 s; combinado con `test_document_status_pending_cancellation.py`, 4 passed en 12.87 s. Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint no está instalado. No hay dependencias de orden y xdist se ejecutó con éxito.
- Sin defecto de producto. Commit `6ff0a5e8` (`test: valida estados con historiales mixtos`, `Refs: 1613, 1593`).

### Revisión individual: `tests/test_document_status_pending_cancellation.py`

- Módulo: ventas/document flow; la solicitud pendiente de anulación de una nota de débito debe gobernar el estado y ocultar la acción de anular de nuevo (#1638).
- Dependencias: app SQLite aislada por worker, `SalesInvoice` persistida con `document_type=sales_debit_note`, registro `ApprovalRequest` con tipo `cancel_sales_debit_note`, cálculo de estado/payload y GET autenticado del detalle de venta.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_document_status_pending_cancellation.py -q` — 2 passed en 10.22 s.
- Clasificación REFACTOR en ambos casos: se mantienen los contratos de que el estado directo y payload identifican `pending_cancellation`, y la página autorizada muestra el badge y no renderiza la acción de cancelar. Se eliminó el DELETE SQL de limpieza manual y el ID de solicitud del helper; `contexto_de_aplicacion_por_prueba` restaura toda la base SQLite al snapshot, manteniendo las filas append-only durante el escenario y la independencia entre pruebas.
- Cálculos: no hay importes calculados. La factura de fixture deja `grand_total` sin valor porque el contrato evaluado es transición/estado documental.
- Mutation check: se sustituyó temporalmente la condición de template que omite la acción cuando el estado es `pending_cancellation`; el GET volvió a contener el formulario `/sales/sales-invoice/<id>/cancel` y la prueba falló. Template restaurado y diff productivo vacío.
- Validación final: archivo 2 passed en 9.74 s; junto con `test_document_status_multiple_approvals.py`, 4 passed en 11.97 s. Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint no está instalado. El orden del test no es requisito, IDs son UUID y xdist pasa.
- Sin defectos de producto. Commit `7fe123ca` (`test: aísla estado de anulación pendiente`, `Refs: 1638`).

### Revisión individual: `tests/test_document_subtype_creation_and_lists.py`

- Módulo: O2C/document flow y colaboración; los alias `sales_credit_note` y `sales_return` comparten modelo físico, pero deben persistirse y resolverse por subtipo lógico (#2254/#2255).
- Dependencias: fixture SQLite aislada creada por prueba con compañía Cloud, usuario admin, UOM/ítem y facturas con subtipos distintos; API Flask autenticada para la lista; servicios públicos `create_target_document` y `create_document_task`. El número de documento y `log_create` se stubbean para no depender de configuración de numeración/auditoría ajena a la identidad del subtipo.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_document_subtype_creation_and_lists.py -q` — 4 passed en 11.85 s.
- Clasificación REFACTOR 4 ejecuciones sin cambiar su cantidad: dos alias se crean desde una factura mediante el flujo público y se comprueba el tipo persistido y la relación activa; la lista se prueba por ruta HTTP y descarta una fila de relación deliberadamente mal tipada cuyo ID corresponde a una factura simple, a la vez que conserva la devolución válida; el servicio público de tareas devuelve 404 para factura usada como devolución y permite crear tarea sobre nota de crédito, verificando tipo, documento y estado persistidos. Se retiraron llamadas directas a `_create_target_header`, `_filter_authorized_documents` y `_document_for_collaboration`.
- Auditoría numérica: no se afirma una regla de cálculo monetario. Cantidad 1 y tarifa 100 son datos de línea mínimos para crear una relación; assertions del archivo solo protegen subtipo, asociación, filtrado y tarea.
- Mutation check: el retorno de `document_matches_type` se cambió temporalmente para aceptar cualquier subtipo. La lista HTTP incluyó la factura simple entre devoluciones y la colaboración aceptó la factura simple como devolución; ambos tests fallaron. Código productivo restaurado y diff limpio.
- Validación posterior: archivo 4 passed en 9.91 s; con `test_document_alias_subtype_access.py` y `test_document_type_legacy_rows.py`, 29 passed en 16.95 s. Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint no está instalado. IDs UUID y DB por prueba mantienen xdist independiente.
- Sin hallazgos ni cambios productivos. Commit de prueba y registro conjunto en este commit. Refs: #2254, #2255.

### Revisión individual: `tests/test_document_tree_limits_1517.py`

- Módulo: Document Flow; el árbol recursivo debe imponer límites de profundidad y nodos y emitir marcadores de truncamiento solo cuando hay relaciones restantes (#1517).
- Dependencias: fixture `entorno_contable_aislado`, solicitudes de venta y relaciones persistidas, Payment Entry con referencias a facturas; el servicio público `build_document_flow_tree`. El helper local solo cuenta marcadores dentro del resultado observable.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_document_tree_limits_1517.py -q` — 4 passed en 14.18 s.
- Clasificación KEEP 4: (1) una cadena mayor que `MAX_DEPTH_LIMIT` solicitando profundidad 5000 no alcanza recursión insegura y marca una sola vez; (2) max_nodes=8 corta la cadena y anuncia el límite; (3) varias referencias de pago con max_nodes=1 emiten un marcador único; (4) max_depth=0 sin relaciones no inventa nodos y con relación pendiente de recorrer sí devuelve marcador. Los escenarios son límites funcionalmente distintos; no son duplicados.
- Cálculos independientes: no se valida cálculo contable ni saldo de settlement. La fixture de pago registra 8 asignaciones de 50 (=400) frente a `paid_amount=500`; solo crea varias referencias para ejercitar truncamiento, por lo que no se infiere una regla sobre el saldo no asignado. La cadena de profundidad usa `MAX_DEPTH_LIMIT + 15` relaciones/documentos y se compara con el límite publicado por el módulo.
- Mutation check: se sustituyó temporalmente el clamp por paso de los parámetros sin limitar. La prueba falló (`max_depth=5000` frente al límite configurado 200). Código restaurado; `git diff -- cacao_accounting/document_flow/tree.py` vacío.
- Validación posterior: grupo `test_document_tree_limits_1517.py`, `test_document_tree_node_permissions.py`, `test_document_tree_subtype_scope.py`, `test_document_tree_payment_currency_1378.py` y `test_document_tree_payment_reference_types.py`: 15 passed en 17.20 s. Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint no está instalado. El árbol y datos se crean dentro de la base aislada, y xdist permanece activo.
- Sin defecto de producto ni cambios de pruebas; no se crea commit vacío. Evidencia registrada en el commit documental siguiente. Refs: #1517.

### Revisión individual: `tests/test_document_tree_node_permissions.py`

- Módulo: seguridad y Document Flow; cada nodo relacionado del árbol debe volver a verificar los permisos de módulo y compañía antes de exponer metadatos (#1407).
- Dependencias: app Cloud con SQLite aislada por prueba, factura de venta, Payment Entry, asiento contable, relaciones persistidas, roles y permisos explícitos; clientes Flask autenticados contra el endpoint `/api/document-flow/tree`.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_document_tree_node_permissions.py -q` — 4 passed en 10.17 s.
- Clasificación KEEP 2: el usuario solo Caja no recibe el ID, tercero ni total de la factura relacionada; usuario con Ventas/Caja sí ve la factura autorizada; usuario con Ventas/Contabilidad sí ve el asiento y usuario de solo Ventas no recibe ese nodo. REFACTOR 2: se agregó comparación exacta del total en la salida autorizada y se corrigió el docstring del caso contable para reflejar que el usuario probado también tiene Caja y Ventas. No se eliminó escenario.
- Validación numérica: total de fixture `Decimal("12345.67")` persistido en una columna de cuatro decimales se compara como `Decimal` exacto contra el total JSON. No es un cálculo contable bajo prueba; se comprueba visibilidad autorizada y ausencia ante usuario de Caja.
- Mutation check: se hizo retornar temporalmente acceso positivo a todos los nodos. El test cash-only falló porque el árbol expuso id de factura, `Sensitive Customer` y `12345.6700`. Código productivo restaurado; `git diff` del servicio vacío.
- Validación posterior: archivo 4 passed en 12.47 s; junto con límites del árbol y alcance de subtipo, 12 passed en 17.50 s. Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint no está instalado. La autenticación/compañía y las bases son aisladas; xdist verificado.
- Sin defecto ni cambio productivo. Commit `d660ea80` (`test: protege acceso a nodos del árbol`, `Refs: 1407`).


### Revisión individual: `tests/test_document_alias_subtype_access.py`

- Módulo: seguridad/API de documentos; subtipo real, acceso por compañía y permiso del módulo para documentos/adjuntos de notas de crédito de venta y compra (#998).
- Dependencias/componentes: fixture SQLite en memoria por worker, usuarios con roles de ventas/compras, compañías Alfa/Beta, cliente Flask autenticado y seis archivos adjuntos reales en `tmp_path`. `monkeypatch` solo desactiva la disponibilidad externa de correo.
- Línea base: 23 passed en 14.75 s con `.venv/bin/python -m pytest -n auto tests/test_document_alias_subtype_access.py -q`.
- Clasificación: KEEP 4 verificaciones de acceso/rechazo del endpoint de estado; REFACTOR 19 casos restantes para afirmar documento exacto/enabled, contenido y tipo MIME del archivo, lista completa de adjuntos esperada y ausencia de bytes privados ante 403/404. Se retiró el spy sobre `api_module.get_attachment_file`: protegía el orden privado de llamadas en vez del resultado de autorización; el contrato ahora comprueba que el contenido no llega al solicitante no autorizado. Se precisó el docstring que nombraba debit notes/devoluciones no ejercitadas. Total sin cambios: 23 casos; ningún escenario funcional eliminado.
- Contratos/resultados independientes: el subtipo invoice/credit note se identifica por `document_type`; 404 para alias incompatible, 403 por compañía o falta de rol vigente, y éxito para documento permitido. La lista autorizada contiene exactamente un archivo `credit-note.pdf`, tamaño `len(PDF_CONTENT)` y MIME `application/pdf`; la descarga autorizada entrega exactamente `PDF_CONTENT`. No hay cálculos financieros.
- Mutation test: cambiar temporalmente `document_matches_type` para aceptar cualquier subtipo provocó 8 fallos (rutas status, email, listado y descarga) y 15 casos no afectados pasaron. Se restauró inmediatamente y `git diff --exit-code -- cacao_accounting/document_flow/repository.py` confirmó el código productivo limpio.
- Validación posterior: archivo final 23 passed en 14.19 s; conjunto con `test_document_flow_read_access.py` y `test_document_type_legacy_rows.py`: 64 passed en 46.93 s. Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint no está instalado. Sin cambios productivos.
- Commit: `7917af94` (`test: refuerza contratos de alias documental`, `Refs: 998`).

### Revisión individual: `tests/test_document_tree_payment_currency_1378.py`

- Módulo: Document Flow/tesorería; representación del importe aplicado y saldo de cobros en el árbol. Componentes: `build_document_flow_tree`, `get_document_node` y `compute_payment_unallocated_amount`.
- Dependencias/fixtures: el caso multimoneda crea app Cloud y SQLite en memoria con factura NIO, pago USD y referencia persistida; el caso de saldo usa `entorno_contable_aislado` y un Payment Entry real sin `paid_amount`.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_document_tree_payment_currency_1378.py -q` — 2 passed en 11.11 s.
- Clasificación KEEP 2. La referencia registra 370 NIO y 3.70 USD: el nodo debe exponer 3.70 en `applied_amount` y la moneda USD del pago. En el segundo escenario, un cobro con `received_amount=100` y `paid_amount=None`, sin aplicaciones, debe mostrar total y saldo no aplicado de 100 NIO.
- Cálculo independiente: no se recalcula una tasa FX. Se verifican exactamente los importes de origen y destino ya persistidos en la referencia, y el fallback de importe total del cobro sin ledger de aplicaciones ni referencias; no se afirma que 370/3.70 sea una tasa universal.
- Mutation checks: sustituir el importe de pago por el importe asignado al documento produjo 370.0000 en lugar de 3.70 y falló el primer test. Omitir `received_amount` en el cálculo del disponible hizo que el segundo test obtuviera 0 en lugar de 100. Ambas mutaciones fueron restauradas; `git diff --exit-code` confirmó los módulos productivos limpios.
- Validación posterior: archivo 2 passed en 9.60 s. Black, Ruff, Flake8, mypy y pydocstyle pasan. No se modificó el archivo de pruebas; no corresponde commit individual ni commit vacío.

### Revisión individual: `tests/test_document_tree_payment_reference_types.py`

- Módulo: Document Flow/tesorería; el árbol conserva el subtipo lógico de notas y devoluciones referenciadas por un pago, además de compatibilidad con referencias históricas. Componentes: `build_document_flow_tree` y el registro público de tipos documentales.
- Dependencias/fixtures: fixture propia de app Cloud y SQLite en memoria con seis pares reales de `PaymentEntry`/`PaymentReference` y facturas de compra/venta; incluye cinco filas modernas con `flow_source_type` y una legacy sin ese campo. La fixture elimina la sesión y dispone el engine al terminar.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_document_tree_payment_reference_types.py -q` — 1 passed en 10.38 s.
- Clasificación KEEP: la parametrización interna verifica seis resultados funcionales, incluyendo crédito/débito/devolución de venta, crédito/débito de compra, factura legacy y número/estado/etiqueta del documento mostrado. El label se contrasta con el registro de tipos porque es el catálogo de presentación esperado por el árbol; la identidad lógica se afirma separadamente mediante valor exacto.
- Cálculos: no se verifica una regla financiera. `grand_total=100` y asignación 100 son datos mínimos para crear referencias válidas; ninguna assertion infiere saldos o importes.
- Mutation check: se cambió temporalmente la normalización a usar únicamente `reference_type`; las referencias modernas se mostraron como `sales_invoice` y el test falló frente al esperado `sales_credit_note`. Mutación restaurada y diff productivo limpio.
- Validación posterior: archivo 1 passed en 9.95 s. Black, Ruff, Flake8, mypy y pydocstyle pasan. No se modificó el archivo; no hay commit individual.

### Revisión individual: `tests/test_document_tree_subtype_scope.py`

- Módulo: seguridad/Document Flow; impedir que relaciones o lecturas por alias documental expongan metadatos de otro subtipo; además, los truncamientos del árbol deben mostrarse al usuario.
- Dependencias: app Cloud SQLite por prueba, `SalesInvoice` con subtipos de crédito/venta, relaciones activas, rol de ventas y acceso a la compañía. El caso del renderer invoca JavaScript real con Node y llama a `renderTree` del componente de Document Flow.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_document_tree_subtype_scope.py -q` — 4 passed en 10.59 s.
- Clasificación: KEEP 3 casos sobre subtipo, metadatos y límites de nodos; REFACTOR 1 prueba que leía `macros.html` y buscaba el texto literal de `x-if`, reemplazándola por ejecución de `renderTree` y assertions sobre el mensaje visible y el nodo de truncamiento. Se conserva la protección funcional del límite y se elimina el acoplamiento al texto fuente del template.
- Cálculos: no se prueban importes ni cantidades; `qty=1` y los headers son datos mínimos para crear relaciones de fixture.
- Mutation checks: forzar `document_matches_type` a aceptar cualquier subtipo hizo que la lectura devolviera el número de factura en vez del ID opaco esperado; retirar la generación del marcador en `renderTree` produjo lista vacía y el test del renderer falló. Las mutaciones se restauraron y `git diff --exit-code` confirmó archivos productivos limpios.
- Validación posterior: el archivo pasó 4 pruebas en 9.85 s; junto con los otros cuatro contratos del árbol, 15 passed en 25.70 s. Black, Ruff, Flake8, mypy y pydocstyle pasan. `pylint` no está instalado en `.venv`.
- Commit del test: `e1e81b66` (`test: valida marcador visible del flujo documental`, `Refs: #998`).

### Revisión individual: `tests/test_document_type_legacy_rows.py` (eliminado)

- Módulo: Document Flow; casos supuestos de factura de venta/compra sin tipo lógico persistido.
- Dependencias: no usaba fixtures ni base de datos; ambos casos construían `SimpleNamespace(document_type=None)` y llamaban directamente a `document_matches_type`.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_document_type_legacy_rows.py -q` — 2 passed en 7.14 s.
- Clasificación REMOVE 2. La expectativa trata explícitamente filas históricas sin subtipo como un contrato. En el esquema vigente, las columnas de `SalesInvoice` y `PurchaseInvoice` son `nullable=False`, y la política Pre-Alpha exige crear desde cero y prohíbe pruebas de compatibilidad histórica hasta que se autorice cambiarla. No se reduce cobertura de flujos vigentes: aliases y subtipos reales continúan protegidos por pruebas de creación, acceso, lista y árbol.
- Cálculos: no aplica.
- Validación posterior: como se eliminó el único archivo que cubría ese escenario no soportado, se ejecutaron los contratos relacionados `test_document_tree_subtype_scope.py`, `test_document_tree_payment_reference_types.py`, `test_document_subtype_creation_and_lists.py` y `test_document_alias_subtype_access.py`: 32 passed en 19.14 s con xdist. No se modificó producto.
- Motivo de eliminación: no se mantiene una prueba sintética que preserve compatibilidad con datos históricos expresamente fuera de alcance. La lógica defensiva del helper queda sin assertion específica para ese escenario y se documenta como cobertura no requerida por política.

### Revisión individual: `tests/test_document_versioning.py`

- Módulo: integridad de edición optimista en R2R/O2C/I2F/CTM, rechazo antes de validar o guardar, y envío del snapshot de versión desde el formulario compartido.
- Dependencias/fixtures: fixture `app` SQLite aislada por worker; dos `Session` ORM para el escritor ganador y el obsoleto; `SimpleNamespace` en validaciones de guardia para mantener el foco en rechazo temprano; macro Jinja renderizada para el campo oculto de versión.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_document_versioning.py -q` — 6 passed en 8.16 s.
- Clasificación KEEP 2: el guard acepta solo versión positiva exacta y rechaza ausente/malformada/obsoleta; la macro envía versión 7 al editar y la omite al crear. REFACTOR 4: la colisión del commit y handlers de Ventas, Inventario y Caja exigen además el flash de dominio de conflicto (“modificado por otro usuario”), no solo un redirect 302 que podría aparecer también tras éxito. El centinela de validación de inventario asegura que el formulario no se valida con snapshot vencido.
- Invariante/cálculo independiente: el pedido nace en versión 1; el escritor ganador persiste `remarks="winner"` y avanza a versión 2; la sesión con snapshot 1 no puede sobreescribirlo y la versión persistida permanece en 2. No hay cálculos financieros.
- Mutation check: hacer aceptar todas las versiones hizo que el test del guard aceptara `None` y fallara en esa aserción. Fuente restaurada; diff de producción limpio.
- Validación posterior: archivo 6 passed en 9.53 s; junto con `tests/test_optimistic_locking_docbase.py`, 12 passed en 9.84 s. Black, Ruff, Flake8, mypy y pydocstyle pasan; pylint no está instalado. El archivo específico conserva llamadas a handlers de flujo para probar que cada módulo aplica el mismo guard; el fallo se valida por el efecto visible y no por llamadas a spies.
- Commit del test y registro: `409e4022` (`test: refuerza conflictos de versión obsoleta`).

### Revisión individual: `tests/test_drilldown_period_http.py`

- Módulo: R2R/reportes; el drilldown del resumen debe conservar `accounting_period_from/to` y el detalle HTTP debe aplicar exactamente ese intervalo.
- Dependencias/fixtures: fixture `app` con snapshot SQLite por worker, `entorno_contable`, usuario autorizado `admin`; rutas reales `/reports/account-summary` y `/reports/account-movement`. Períodos únicos por UUID; los vouchers internos representan movimientos de diario en NIO.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_drilldown_period_http.py -q` — 1 passed en 9.37 s.
- Clasificación REFACTOR (1): conserva el recorrido real resumen→enlace HTML→detalle y las fechas de enero/febrero frente al movimiento de marzo; reemplaza los tres GL de débito unilateral por pares balanceados de 10 NIO débito a Caja y 10 NIO crédito a Ventas. Retira el `DELETE` manual de líneas GL y períodos del teardown; el fixture autouse restaura el snapshot de prueba y mantiene evidencia append-only durante el escenario.
- Recalculo independiente: cada voucher aporta 10 débito = 10 crédito. Enero y febrero suman 20 débito y 20 crédito y ambos vouchers quedan dentro del rango; marzo añade otros 10 por lado pero debe quedar fuera. La assertion de este archivo protege el filtro/paso de rango y presencia de cada voucher, no sustituye pruebas de exactitud de saldos agregados.
- Mutation check: omitir `accounting_period_to` del enlace real hizo fallar la prueba al encontrar solo `accounting_period_from`; restaurado el helper y diff productivo limpio.
- Validación posterior: archivo 1 passed en 8.81 s; con `tests/test_drilldown_period_scope.py`, 3 passed en 7.40 s. Black, Ruff, Flake8, mypy y pydocstyle pasan; pylint no está instalado.
- Commit del test y registro: pendiente (`Refs: #1939`).

### Revisión individual: `tests/test_drilldown_period_scope.py` (eliminado)

- Módulo: R2R/reportes; paso del filtro contable desde el resumen al drilldown.
- Componentes cubiertos: `_build_drill_down_url` privado; no intervenían DB ni fixtures funcionales.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_drilldown_period_scope.py -q` — 2 passed en 8.05 s.
- Clasificación REMOVE (2): un caso afirmaba los parámetros de rango invocando directamente el helper y era redundante frente a `test_drilldown_period_http.py`, que extrae el enlace renderizado y comprueba el filtro en el destino. El otro solo comparaba strings del helper para período único; la resolución de períodos por id/nombre y el rechazo de períodos inválidos o ajenos ya se prueban mediante rutas reales en `test_financial_report_period_validation.py`.
- Cálculos independientes: no aplica.
- Validación posterior: `.venv/bin/python -m pytest -n auto tests/test_drilldown_period_http.py tests/test_financial_report_period_validation.py -q` — 10 passed en 11.75 s. Lint/tipos completos de `cacao_accounting/`: Black, Ruff, Flake8, mypy y pydocstyle pasan; pylint no está instalado. No se modificó producto.
- Justificación: los asserts aislados del helper privado no comprobaban que el usuario recibiera el enlace ni que el destino aplicara el filtro; sobreviven pruebas de comportamiento para los contratos de navegación y período.
- Commit de eliminación y registro: pendiente (`Refs: #1939`).

### Revisión individual: `tests/test_duplicate_line_metadata.py`

- Módulo: O2C/S2P; duplicación HTTP de Purchase Request, Sales Request, Supplier Quotation y Purchase Quotation/RFQ.
- Dependencias/fixtures: `app`, `entorno_contable`, `authenticated_client`; modelos reales de cabecera/línea y rutas Flask de compras y ventas. Cuatro pruebas independientes cubren cuatro operaciones públicas distintas.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_duplicate_line_metadata.py -q` — 4 passed en 10.20 s.
- Clasificación REFACTOR (4): se conservan los cuatro contratos distintos de descripción y bodega; cada caso ahora demuestra que la copia tiene identidad nueva, queda como borrador enlazado por la redirección y el origen conserva `docstatus=1`. No se consolidan porque cada ruta del flujo puede omitir metadatos de forma independiente.
- Datos/cálculos: cada línea fuente usa cantidad 1, precio 10 y total 10; el test verifica metadatos textuales y de ubicación, no recalcula totales, así que no presenta un resultado financiero esperado.
- Mutation check: sustituir la copia de descripción por `None` en el handler de Purchase Request hace fallar el test por `None != "Especificación de compra"`; restauración inmediata comprobada, sin diff productivo.
- Validación posterior: archivo con `test_sales_request_customer_role.py` y `test_sales_customer_role_writers.py`: 24 passed en 21.73 s con xdist. Black, Ruff, Flake8, mypy y pydocstyle pasan para el archivo; pylint no está instalado.
- Hallazgos: ninguna expectativa incorrecta; no se modificó producto.
- Commit del test y registro: pendiente.

### Revisión individual: `tests/test_duplicate_payment_transfer.py`

- Módulo: CTM; aviso opcional de pago similar durante registro de pagos/transferencias.
- Dependencias/fixtures: `app`, `entorno_contable`; inserta un PaymentEntry recibido en SQLite y ejercita el efecto `flash` del servicio con solicitud Flask activa.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_duplicate_payment_transfer.py -q` — 1 passed en 7.76 s.
- Clasificación REFACTOR (1): conserva el caso de transferencia y agrega el control positivo: un cobro con mismo tipo, importe NIO 100, compañía, party y fecha ±0 días sí emite el aviso que identifica `REC-DUP-1`; al ejecutar la transferencia por igual importe no se agrega ningún aviso. Esto evita que un helper completamente desactivado haga pasar el caso negativo.
- Cálculo independiente: coincidencia exacta de importe `Decimal("100")`, moneda NIO y misma fecha; estos campos satisfacen la ventana de ±3 días. La transferencia se clasifica como operación interna y no se trata como cobro recibido para advertir al usuario.
- Mutation check: retirar temporalmente la exclusión de `internal_transfer` agregó el segundo warning; la aserción de igualdad con los avisos del control falló. Guard restaurado inmediatamente, sin diff productivo.
- Validación posterior: `.venv/bin/python -m pytest -n auto tests/test_duplicate_payment_transfer.py tests/test_bank_internal_transfer_batch_reconcile_1303.py tests/test_bank_reconciliation_internal_transfer_multicurrency.py -q` — 7 passed en 11.88 s. Black, Ruff, Flake8, mypy y pydocstyle pasan; pylint no instalado.
- Hallazgos: no se hallaron expectativas erróneas; no se modificó producto.
- Commit del test y registro: pendiente (`Refs: #2083`).

### Revisión individual: `tests/test_ecommerce_catalog.py`

- Módulos: catálogo eCommerce, precios O2C y disponibilidad I2F; protección de alcance multiempresa.
- Dependencias/fixtures: `entorno_contable` y registros SQLAlchemy reales (`Item`, propiedades, grupos, `PriceList`, `ItemPrice`, `ExchangeRate`, `StockBin`, UOM y bodegas). 11 pruebas existentes, sin dependencia de servicios externos.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_ecommerce_catalog.py -q` — 11 passed en 9.85 s.
- Clasificación: KEEP 8 pruebas de lectura/búsqueda/paginación, grupos únicos, reemplazo y eliminación sin borrar SKU, propiedades, disponibilidad, scope, bodegas inactivas y entradas inválidas. REFACTOR 3: el rechazo de grupos incompletos/repetidos ahora distingue membresía exclusiva por compañía de la exclusividad por SKU; la prueba de código grupal confirma que el mismo código normalizado y hasta el mismo SKU permanecen aislados entre `cacao` y `alpha`; la prueba de precio incluye ausencia de tasa FX y exige el error de dominio.
- Cálculos independientes: lista en NIO 100 convertida a USD usando tasa NIO→USD = 1/36,50 da 2,739726… y, a cuatro decimales, 2,7397; precio por volumen 95 aplica desde cantidad 10. Stock: 24 UND reales menos 6 reservadas da 18 UND disponibles; 12 UND por CAJA produce 2 reales, 0,5 reservadas y 1,5 disponibles. Sin tolerancias monetarias.
- Mutation check: cambiar la conversión de multiplicar por la tasa a dividirla produjo 3650,0000 USD y falló frente a 2,7397; producto restaurado inmediatamente. El nuevo caso elimina ambos sentidos de tasa y confirma `price_currency_unavailable`.
- Validación posterior: archivo completo 11 passed en 9.04 s. No hay otros archivos que importen este servicio. Black, Ruff, Flake8, mypy y pydocstyle pasan para el test; pylint no está instalado.
- Hallazgos: no se hallaron resultados erróneos. Se eliminó duplicación del setup de aislamiento tenant que ya queda más directamente demostrado. Sin cambios productivos.
- Commit del test y registro: pendiente.

### Revisión individual: `tests/test_email_queue_durability.py`

- Módulo: CTM/API; durabilidad, fallos SMTP y resultado parcial de notificaciones.
- Dependencias/fixtures: aplicación Cloud aislada en SQLite por `tmp_path`; usa `_send_document_emails` y `deliver_email_queue_item` reales, con un transporte SMTP falso únicamente para aceptar/rechazar de forma determinística. Lee filas en sesión nueva tras retirar el identity map.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_email_queue_durability.py -q` — 4 passed en 8.99 s.
- Clasificación: KEEP 2 contratos de éxito durable tras rollback y evidencia fallida cuando SMTP rechaza. REFACTOR 2 resultados de rechazo/parcial para exigir que las listas retornadas no reporten destinatarios enviados indebidamente y que cada error nombre el destinatario fallido. El caso de commit posterior verifica que el correo fue aceptado antes de fallar la confirmación y que la fila queda `failed`, con `sent_at=None` para reconciliación.
- Cálculos: no aplica; se verifican estados, destinatarios y persistencia, no resultados financieros.
- Mutation check: eliminar temporalmente el commit que hace durable la fila antes de SMTP hizo fallar la prueba del commit posterior (`llamadas["n"] == 0`, no se intentó confirmación recuperable). Restaurado inmediatamente.
- Validación posterior: archivo junto a `test_o2c_invoice_notification_retry.py` y `test_o2c_invoice_notification_delivery.py`: 11 passed en 12.27 s con xdist. Black, Ruff, Flake8, mypy y pydocstyle pasan para el archivo; pylint no instalado.
- Determinismo: cada instancia usa una ruta SQLite temporal distinta; SMTP no abre conexiones de red.
- Hallazgos: no se identificaron defectos del producto ni cambios productivos.
- Commit del test y registro: pendiente (`Refs: #1958`).

### Revisión individual: `tests/test_email_queue_identifier_validation.py`

- Módulo: API/seguridad de notificaciones; validar el ID de cola hostil antes de consulta o registro en logs (#2249).
- Dependencias/fixtures: prueba el servicio real `deliver_email_queue_item`; `caplog` captura el logger del módulo y el contexto app SQLite aislado proviene del autouse común. No sustituye el guard ni la consulta.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_email_queue_identifier_validation.py -q` — 6 passed en 9.88 s.
- Clasificación REFACTOR (6 casos parametrizados mantenidos): LF con texto de falsificación, CRLF, NUL, traversal, vacío y exceso de longitud. Se conserva `FORGED` no aparezca en el logger y se retira `"\\n" not in caplog.text`, que prohibía cualquier newline de cualquier registro y no aislaba el riesgo de inyección.
- Comportamiento normal relacionado: `test_email_queue_durability.py` y las dos pruebas O2C de entrega/reintento ejecutaron con éxito 11 casos; la entrega fallida produce error por destinatario y mantiene el estado persistido.
- Cálculos: no aplica.
- Mutation check: al retirar temporalmente el guard, la entrada LF llegó a consulta y terminó con “El registro de correo no existe” en vez del error de identificador; el `pytest.raises(..., match="identificador")` falló. Guard restaurado de inmediato y diff productivo limpio.
- Validación posterior: archivo completo 6 passed en 10.87 s con xdist. Black, Ruff, Flake8, mypy y pydocstyle pasan; pylint no está instalado.
- Hallazgos: no se requieren cambios productivos. El patrón actual limita a caracteres seguros ASCII y longitudes 1–64, lo cual bloquea las entradas de control cubiertas; esta prueba no certifica que cada ID sea un ULID canónico. El contrato demostrado es rechazo de cargas de log maliciosas, y la aceptación de IDs generados por la aplicación queda cubierta por entrega normal.
- Commit del test y registro: pendiente (`Refs: #2249`).

### Revisión individual: `tests/test_entity_crud_validation.py`

- Módulos: R2R/admin; unicidad de identidad fiscal y razón social, actualización de entidad y restricción de borrado Cloud.
- Dependencias/fixtures: 11 casos HTTP con app SQLite `StaticPool` propia por test, tres entidades reales A/B/C, usuario administrador con permiso limitado a A, y modo Cloud para los dos rechazos de eliminación. No usa mocks.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_entity_crud_validation.py -q` — 11 passed en 12.44 s.
- Clasificación KEEP (11): conflictos por identificador o razón social y dos entidades distintas; vacíos y espacios; actualización válida persistida; 404; rechazo Cloud con fila intacta; ausencia del botón de borrado Cloud. Los rechazos verifican texto de dominio y que los campos de A no cambiaron. Los casos son distintos y no se consolidan.
- Cálculos: no aplica.
- Mutation checks: preservar el `tax_id` anterior en vez de guardar el enviado hizo fallar la prueba de edición válida. Al neutralizar temporalmente el precheck de duplicidad, el fallback de `IntegrityError` mantuvo el mismo error/estado y la prueba siguió pasando, como se espera de una assertion de contrato que tolera una refactorización interna. Ambas mutaciones fueron restauradas; diff productivo limpio.
- Validación posterior: archivo más `test_entity_edit_deactivation.py`: 16 passed en 13.80 s, con cuatro advertencias JWT por llave de prueba de 19 bytes; no fallos. Black/Ruff/Flake8/mypy/pydocstyle pasan; pylint no instalado.
- Hallazgos: prueba adecuada y sin reducción de cobertura. Sin cambios al test ni al producto; no se creó commit vacío.

### Revisión individual: `tests/test_entity_edit_deactivation.py`

- Módulo: R2R/admin; Desktop debe conservar al menos una entidad activa, y Cloud/idioma deben respetar los contratos de entidades relacionados.
- Dependencias/fixtures: app SQLite aislada por archivo temporal; inicia sesión real con contraseña protegida; registra una compañía y consulta su estado persistido. El quinto caso lee `messages.mo` para verificar traducciones efectivamente compiladas.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_entity_edit_deactivation.py -q` — 5 passed en 11.49 s; cuatro warnings de PyJWT por `SECRET_KEY` de 19 bytes.
- Clasificación REFACTOR 4 / KEEP 1: conserva cuatro operaciones que podrían dejar Desktop sin entidad activa (edición, nueva, inactivación, borrado) y la traducción inglesa de los dos rechazos. Cambia la clave estática del fixture a una longitud segura, eliminando advertencias ajenas al contrato. No se unifican las cuatro rutas porque tienen efectos y respuestas distintos.
- Cálculos: no aplica.
- Mutation check: bajar el límite del servicio de `active_count <= 1` a `< 1` dejó pasar la inactivación y cambió el destino de `/accounting/entity/C001` a la lista; la prueba falló. Código restaurado inmediatamente.
- Validación posterior: archivo 5 passed en 12.05 s sin warnings; junto con `test_entity_crud_validation.py`, 16 passed en 13.85 s. Black, Ruff, Flake8, mypy y pydocstyle pasan; pylint no instalado.
- Hallazgos: ninguna regla incorrecta; no se modificó código productivo.
- Commit del test y registro: pendiente (`Refs: #1771 #2231`).

### Revisión individual: `tests/test_entity_set_default_missing.py`

- Módulo: administración/R2R; predeterminación de entidad y coherencia entre sus indicadores persistidos y el lector funcional.
- Dependencias: rutas Flask autenticadas, entidades SQLAlchemy reales y `obtener_entidad`; fixtures comunes `app`, `entorno_contable` y `authenticated_client`.
- Línea base: 3 pruebas, 3 passed en 8.62 s mediante `pytest -n auto`.
- Clasificación: KEEP 1 (`test_set_default_alinea_indicadores_y_lectores`) para transición, estado anterior/nuevo y lector funcional; REFACTOR 1 para el 404 de entidad inexistente, que ahora compara todos los `(id, default, status)` antes/después; REMOVE 1, el 404 de edición duplicaba el contrato ya cubierto por `test_entity_crud_validation.py::test_entidad_inexistente_responde_404`.
- Cálculos: no aplica.
- Mutation check: dejar sin cambiar `status` al quitar la predeterminación hizo fallar el caso de transición porque la entidad anterior permanecía en `default`; código de producto restaurado y diff productivo limpio.
- Validación posterior: archivo y `tests/test_entity_crud_validation.py`: 13 passed en 12.64 s con xdist. Black, Ruff, Flake8, mypy y pydocstyle pasan; pylint no está instalado.
- Hallazgos: sin defecto de producto. La reducción elimina solo duplicación de 404; se conserva la verificación de transición válida y la ausencia de mutación ante ID inválido.
- Commit: `44f7b23f` (`test: audita entidad predeterminada`; `Refs: #1787 #1770`).

### Revisión individual: `tests/test_exchange_rate_duplicate_edit.py`

- Módulo: CTM/multimoneda; unicidad `(origin, destination, date)`, integridad de la tasa histórica tras uso contable y serialización entre posting y edición en PostgreSQL.
- Dependencias: app/DB efímera SQLite para nueve escenarios; instancia PostgreSQL temporal descartable para concurrencia, con privilegio `CREATEDB`; monkeypatch solo para forzar un precheck obsoleto y que el constraint único real active el manejo de conflicto.
- Línea base: 10 pruebas recogidas; SQLite `pytest -n auto` dio 9 passed, 1 omitida por configuración externa. Habilitando la fixture contra el PostgreSQL local, 10 passed.
- Clasificación: KEEP 9 contratos distintos: conflicto al editar, edición libre, tasa usada por GL, revaluación normal y registro legacy con `run_date=None`, conflicto posterior a precheck obsoleto en edición, alta duplicada, conflicto posterior a precheck obsoleto en alta, y alta libre. REFACTOR 1 prueba concurrente: sustituye el listener que inspeccionaba SQL `FOR UPDATE` por observación del PID bloqueador/estado de espera en `pg_stat_activity`, que valida la serialización observable del contrato PostgreSQL. La ruta se mantiene, no cambia el producto.
- Recalculo: fixture GL utiliza 1 USD × 37 NIO/USD = 37 NIO; agrega débito de 37 NIO a la cuenta USD y crédito de 37 NIO a contrapartida NIO. Cada voucher queda balanceado. No se audita P&L adicional.
- Mutation check: reemplazar temporalmente `with_for_update()` por una opción ORM sin lock hizo fallar la prueba PostgreSQL: tras quedar pendiente en el update y liberarse el posting, la ruta respondió 302 (edición exitosa) en lugar de rechazar la tasa que acababa de usarse. Se restauró `routes.py` byte por byte y `git diff --exit-code -- cacao_accounting/contabilidad/routes.py` pasó.
- Validación posterior: el archivo con `tests/test_exchange_rate_form_preserved.py`: 11 passed/1 omitida en SQLite; archivo entero contra PostgreSQL: 10 passed. Black, Ruff, Flake8, mypy y pydocstyle pasan. Pylint ejecutado pero retorna 12 por advertencias heredadas del archivo (`protected-access`, `too-many-locals`, `redefined-outer-name`, excepciones amplias y `too-many-statements`); la línea base antes de cambios también retornaba 12 (9.73/10 frente a 9.79/10 actual). La suite CI de lint solo abarca `cacao_accounting/`, no tests.
- Hallazgos: casos originales usaban una línea GL débito sin contrapartida, con voucher desequilibrado; se reemplazó por pares balanceados coherentes con 1 USD a 37 NIO. Sin defecto de producto ni cambios persistentes al código productivo.
- Commit: `4e0585d5` (`test: protege concurrencia de tasas`; `Refs: #1763 #546`).

### Revisión individual: `tests/test_exchange_rate_form_preserved.py`

- Módulo: CTM/API; el formulario de tasa conserva la entrada enviada al rechazar monedas iguales, y la edición inválida no altera la tasa persistida.
- Dependencias: `authenticated_client`, base SQLite compartida por worker y `entorno_contable`; autouse de `tests/conftest.py` restaura el snapshot inicial antes de cada prueba.
- Línea base: 2 pruebas, 2 passed en 10.67 s con xdist.
- Clasificación REFACTOR (2): alta rechazada ahora exige mensaje de dominio, conserva ambos códigos y compara snapshot completo de tasas antes/después; edición confirma moneda/tasa/fecha cargadas por GET, mensaje de rechazo, los cuatro valores enviados que el formulario vuelve a renderizar y que la fila persistida conserva exactamente su estado original. Se elimina el DELETE de cleanup: el snapshot SQLite aísla workers/pruebas y evidencia append-only permanece durante el escenario.
- Recalculo: no aplica. La tasa 36 se preserva como dato fuente; no hay conversión ni expectativa derivada.
- Mutation check: vaciar el valor renderizado de `origin` hizo fallar el test de alta rechazada; template restaurado byte por byte y diff productivo limpio.
- Validación posterior: archivo 2 passed en 9.40 s; grupo con `tests/test_exchange_rate_duplicate_edit.py`: 11 passed, 1 omitida (solo la prueba PostgreSQL condicionada, ejecutada y pasada por separado en la auditoría anterior). Black, Ruff, Flake8, mypy, pydocstyle y Pylint pasan; score Pylint 10/10.
- Hallazgos: ambas pruebas protegen escenarios complementarios; ninguna expectativa incorrecta. Sin cambios persistentes al producto.
- Commit: `6efe681a` (`test: conserva campos de tasas rechazadas`; `Refs: #1956`).

### Revisión individual: `tests/test_exchange_rate_import_errors.py`

- Módulo: CTM/importaciones; rechazar bytes CSV con codificación distinta de UTF-8 y convertir el fallo de parser en error de dominio visible, sin escribir tasas.
- Dependencias: servicio de importación real; ruta Flask multipart con `authenticated_client`; fixture `entorno_contable` aplicada con `usefixtures` sobre SQLite aislada por worker.
- Línea base: 2 pruebas, 2 passed en 10.09 s con xdist.
- Clasificación: KEEP el test de parser: `b"\xff\xfe\x00"` es una secuencia no decodificable por UTF-8 y exige `ExchangeRateImportError` con indicación UTF-8. REFACTOR el caso de endpoint: además del estado y mensaje, compara identidad, par, importe y fecha de todas las tasas antes/después; count igual por sí solo no detectaría una edición in-place. Se conservan ambos contratos (excepción de dominio y feedback HTTP), no son redundantes.
- Recalculo: no aplica; el contenido no puede aportar ninguna tasa válida.
- Mutation check: cambiar temporalmente el handler de `UnicodeDecodeError` por otro tipo hizo fallar ambos tests (el parser escapó excepción técnica y el endpoint no renderizó el feedback esperado). Servicio restaurado byte por byte; diff productivo limpio.
- Validación posterior: archivo 2 passed; junto a `test_exchange_rate_form_preserved.py`, 4 passed en 11.54 s con xdist. Black, Ruff, Flake8, mypy, pydocstyle y Pylint pasan; Pylint 10/10.
- Hallazgos: no se detectó defecto ni expectativa incorrecta. Sin modificaciones persistentes al producto.
- Commit: `a9de811e` (`test: valida error de codificacion CSV`; `Refs: #1765`).

### Revisión individual: `tests/test_exchange_rate_list_precision.py`

- Módulo: CTM/multimoneda; presentación de precisión persistida en el listado de tasas.
- Dependencias: ruta Flask GET `/accounting/exchange`, autenticación real y `entorno_contable` sembrado en la SQLite aislada del worker.
- Línea base: 1 prueba, 1 passed en 7.42 s.
- Clasificación REFACTOR (1): conserva el contrato de no redondear a cuatro decimales; reemplaza una fecha construida con UUID por una fecha fija fuera del período sembrado y exige el texto de equivalencia y la fecha en la misma vista, evitando que una coincidencia accidental de texto satisfaga la prueba. Se declara fixture vía `usefixtures`, no argumento sin uso.
- Recalculo: el valor explícito `Decimal("37.123456789")`, si se cuantiza a cuatro decimales, redondea a `37.1235`; el contrato del listado conserva los nueve decimales persistidos.
- Mutation check: formatear temporalmente la columna a cuatro decimales hizo fallar la prueba; template restaurado byte por byte, sin diff productivo.
- Validación posterior: 1 passed en 9.74 s con xdist. Black, Ruff, Flake8, mypy, pydocstyle y Pylint pasan; Pylint 10/10.
- Hallazgos: ninguna expectativa incorrecta ni modificación de producto.
- Commit: `cd0efb97` (`test: fija precisión de tasa en listado`; `Refs: #2163`).

### Revisión individual: `tests/test_exchange_revaluation_historical_balance.py`

- Módulo: R2R/multimoneda; saldo en libros de un documento a una fecha histórica frente a corridas de revaluación posteriores (#2120).
- Dependencias: `app`, sesión SQLAlchemy de la base aislada por worker; una factura GL balanceada y dos vouchers de revaluación persistidos con sus líneas e items enlazados.
- Línea base: 1 prueba, 1 passed en 6.92 s mediante `pytest -n auto`.
- Clasificación: REFACTOR (1). Conserva el contrato del corte temporal, pero comprueba el saldo combinado del servicio (`_current_ledger_balance`) en lugar de solo la suma interna de las corridas. El fixture ahora representa partida doble: factura de 100 USD × 36 NIO/USD = 3.600 NIO; corrida de septiembre agrega 100 NIO; corrida futura de noviembre agrega otros 100 NIO, excluidos al corte del 31 de octubre. Resultado independiente esperado: 3.700 NIO.
- Mutation check: retirar temporalmente el filtro `coalesce(run_date, posting_date) <= as_of_date` dio 3.800 en vez de 3.700 y la prueba falló. El código productivo se restauró byte por byte y `git diff --exit-code -- cacao_accounting/contabilidad/exchange_revaluation_service.py` pasó.
- Validación posterior: archivo 1 passed en 8.81 s; después de una corrección de tipado, 1 passed en 7.63 s y finalmente 1 passed en 8.81 s. Black, Ruff, Flake8, mypy, pydocstyle y Pylint pasan; Pylint 10/10.
- Hallazgos: el caso original construía una línea GL no balanceada y vinculaba `voucher_id` al número de documento en vez del ID de la corrida. Se corrigió solo el escenario de prueba. Sin defectos ni modificaciones persistentes al código productivo.
- Commit: `02a54412` (`test: audita saldo historico de revaluacion`; `Refs: #2120`).

### Revisión individual: `tests/test_exchange_revaluation_historical_payments.py`

- Módulo: R2R/multimoneda; reconstrucción del saldo AR en libros al corte, sin incorporar cobros contabilizados después (#2333).
- Dependencias: `entorno_contable_aislado`, DB SQLite por worker, relación activa, PaymentEntry, PaymentReference y GL reales; el servicio reutiliza el cálculo contable común.
- Línea base: 3 pruebas, 3 passed en 12.13 s mediante `pytest -n auto`.
- Clasificación: REFACTOR (3). Se conservan los contratos complementarios: pago fuera del corte (1.000), pago incluido (600 y estado actual sin corte también 600), y el saldo usado por el servicio de revaluación (1.000 al corte; 600 al 30-junio). La fixture ahora tiene partida doble en cada voucher: factura Dr AR/Cr ventas 1.000; cobro Dr caja/Cr AR 400. La relación está creada el 20-mayo mientras el pago se contabiliza el 15-junio, de modo que la fecha contable, no solo la fecha de relación, determina el corte.
- Recalculo independiente: NIO, sin conversión; saldo antes del pago = 1.000; al incluir un cobro aplicado de 400, 1.000 − 400 = 600.
- Mutation check: retirar únicamente el filtro de fecha de PaymentEntry sobrevive porque la consulta de líneas GL también excluye posting_date posterior. Al retirar temporalmente ambos predicados de corte, los dos contratos de saldo histórico fallan con 600 frente a 1.000. Producto restaurado byte por byte y diff productivo limpio.
- Validación posterior: archivo y `test_exchange_revaluation_historical_payments_extra.py`: 8 passed/11.58 s. Black, Ruff, Flake8, mypy, pydocstyle y Pylint pasan (10/10).
- Hallazgos: sin defectos de producto ni expectativas incorrectas. Se mantiene el uso de un helper protegido en el único test de integración al servicio; el servicio no ofrece una API pública de cálculo del saldo por documento.
- Commit: `5c76e1c9` (`test: balancea escenario de pago historico`; `Refs: #2333`).

### Revisión individual: `tests/test_exchange_revaluation_historical_payments_extra.py`

- Módulo: R2R/multimoneda; valoración al corte de documentos AP/AR, aislamiento entre libros, bajas y reversas (#2333/#2120).
- Dependencias: `entorno_contable_aislado`, SQLite por worker, GL, PaymentEntry, PaymentReference y DocumentRelation persistidos. Los helper builders insertan pares GL balanceados en una sola transacción; el pago multilibro y sus líneas GL también quedan atómicos en la fixture.
- Línea base: 5 pruebas, 5 passed en 11.21 s mediante `pytest -n auto`.
- Clasificación: REFACTOR (5). Se mantienen escenarios distintos: AP con pago posterior al corte (también mide saldo después del pago); saldo independiente por libro; anulación intraperíodo; reversión interperíodo; y factura sin pagos. Se corrigió el voucher AP para enlazar su GL al ID real del pago. El caso multilibro representa una exposición equivalente de 1.000 NIO y 200 USD (tasa 5 NIO/USD); el cobro de 400 NIO se refleja como 80 USD en el libro USD. Los casos de anulación/reversión contienen las dos líneas originales bajo lápida y las contraentradas append-only enlazadas a sus originales. La expectativa posterior a la anulación/reversión cambió de 1.000 a ausencia de saldo, porque el documento queda cerrado y no tiene saldo abierto.
- Recalculo independiente: AP 1.000 − 400 = 600; libro NIO 1.000 − 400 = 600; libro USD 200 − (400 ÷ 5) = 120; la factura de 750 sin pagos conserva 750. Cada voucher GL tiene débitos iguales a créditos. No se asume cálculo del motor para derivar expectativas.
- Mutation check: eliminar el filtro de `ledger_id` en la consulta del valor contable combinó 1.000 NIO y 200 USD, devolvió 1.200 al primer libro y la prueba multilibro falló. Se restauró el producto byte por byte y `git diff --exit-code -- cacao_accounting/accounting_engine/document_builders.py` pasó.
- Validación posterior: archivo y AR relacionado: 8 passed/10.73 s. Black, Ruff, Flake8, mypy, pydocstyle y Pylint pasan (10/10).
- Hallazgos: la expectativa original de 1.000 después de la reversa no representaba un documento cerrado; se corrigió solo la prueba. Las filas originales siguen marcadas canceladas y las reversas se agregan como filas nuevas. Sin cambios productivos.
- Commit: `23a2a198` (`test: balancea escenarios de saldos historicos`; `Refs: #2333 #2120`).

### Revisión individual: `tests/test_exchange_revaluation_internal_controls.py`

- Módulo: R2R/multimoneda; integridad de contabilización, posting, anulación y reversas de revaluación con `INTERNAL_CONTROLS_ENFORCE` activo (#2119).
- Dependencias: fixture `business_app` usa DB SQLite temporal por test, esquema desde modelos y servicio real `ExchangeRevaluationService`; `monkeypatch` solo inyecta una falla de numeración para comprobar rollback. Test marcado `database` para correr también contra backends del workflow.
- Línea base: 7 pruebas, 7 passed en 12.15 s mediante `pytest -n auto`.
- Clasificación: REFACTOR (7), sin eliminar escenarios. El asiento de apertura quedó balanceado (Dr banco 3.600 NIO / Cr patrimonio 3.600). La prueba de run verifica la cuenta de banco al debe y la cuenta de ganancia no realizada al haber por 60.00; posting correcto: 100 USD × 36.60 NIO/USD = 3.660 NIO frente a 3.600 NIO en libros, diferencia +60 NIO. La prueba de void compara las líneas nuevas con las originales invertidas, `reversal_of`, lápidas y balance. La reejecución compara exactamente corridas posted/voided, ausencia de originales activos viejos y dos nuevas líneas por 60. Los rechazos de reversa ajena/doble conservan el conteo de evidencia tras rollback.
- Mutation check: omitir el `session.rollback()` ante la falla de `_assign_identifier` dejó la corrida parcial y falló la assertion que exige cero corridas. Hacer incondicional el bypass para `is_reversal` aceptó una línea de otro voucher y falló la expectativa `ValueError`. Ambas modificaciones al código productivo se restauraron byte por byte y los diffs productivos quedaron vacíos.
- Validación posterior: archivo y los relacionados `test_exchange_revaluation_cancellation_contract.py` y `test_exchange_revaluation_journal_cancel_action_2390.py`: 11 passed en 14.35 s con xdist. Black, Ruff, Flake8, mypy, pydocstyle y Pylint pasan (10/10).
- Hallazgos: las expectativas de ganancia/pérdida son correctas; no se modificó el core. Sin pérdida de escenarios ni cambios productivos.
- Commit: `3ccfb526` (`test: audita reversas de revaluacion`; `Refs: #2119`).

### Revisión individual: `tests/test_exchange_revaluation_cancellation_contract.py`

- Módulo: R2R/multimoneda; impedir que el servicio genérico de cancelación dirija mal la anulación de una revaluación, y conservar evidencia.
- Dependencias: `cancel_submitted_journal` real con base SQLite aislada por prueba; registra comprobante de soporte y consulta el ledger asociado.
- Línea base: 2 pruebas, 2 passed en 8.21 s.
- Clasificación: KEEP 1, rechazo de cancelación genérica por `JournalValidationError` que comunica el flujo dedicado y verifica que estado del comprobante y filas GL permanecen iguales. REMOVE 1, que asignaba directamente `status/docstatus/voided_at/voided_by/void_reason/reversal_journal_id` en ORM: no ejecutaba la operación dedicada ni sus invariantes; el contrato está ejercitado por la prueba real `test_anulacion_de_revalorizacion_funciona_con_controles_activos` (incluye corrida anulada y reversas GL) de `test_exchange_revaluation_internal_controls.py`.
- Cálculos: no aplica.
- Mutation check: retirar el guard específico cambia el rechazo visible a “El documento no tiene entradas GL para reversar”; el matcher que exige derivación al flujo dedicado falla. Esto protege la guía de dominio del servicio; no se presenta como validación de contabilización de reversas.
- Validación posterior: el caso junto con `test_exchange_revaluation_journal_cancel_action_2390.py` y `test_exchange_revaluation_internal_controls.py`: 11 passed en 13.95 s. Black, Ruff, Flake8, mypy, pydocstyle y Pylint pasan; Pylint 10/10.
- Hallazgos: el segundo test era una mutación estructural de ORM redundante frente al uso real del servicio; ninguna expectativa financiera se usa ni se modifica. Sin cambios productivos.
- Commit: pendiente (`Refs: #1313`).

### Revisión individual: `tests/test_exchange_revaluation_journal_cancel_action_2390.py`

- Módulo: R2R/UI; mostrar la acción genérica para journals manuales y la ruta dedicada de revaluación; rechazar POST de cancelación genérica sin cambiar el estado documental.
- Dependencias: fixture `entorno_contable_aislado`, journal `ComprobanteContable`, corrida persistida `ExchangeRevaluation`, cliente Flask autenticado como administrador.
- Línea base: 3 pruebas, 3 passed en 10.78 s mediante xdist.
- Clasificación: REFACTOR (2), la corrida y el journal revaluado ahora quedan enlazados por IDs persistidos reales; se conserva la navegación diferenciada y se verifica también el mensaje de dominio. KEEP (1), el journal manual mantiene el flujo genérico. Cantidad final: 3.
- Cálculos independientes: no aplica; no se generan importes ni movimientos GL en este contrato de UI/guard.
- Mutation check: retirar temporalmente el guard específico permitió llegar al siguiente error (journal sin líneas GL); el assert del mensaje dedicado hizo fallar el test. Código productivo restaurado byte a byte y `git diff` limpio para el archivo.
- Validación posterior: archivo 3 passed/12.92 s; con controles internos y contrato de cancelación 11 passed/15.44 s. Black, Ruff, Flake8, mypy, pydocstyle y Pylint pasan; Pylint 10/10.
- Hallazgos: el fixture previo apuntaba a un identificador de corrida inexistente; se sustituyó por una corrida real vinculada al comprobante. No hay cambios productivos ni hallazgos financieros.
- Commit: test: protege cancelación de revaluación (`Refs: #2390`).

### Revisión individual: `tests/test_exchange_revaluation_missing_rate.py`

- Módulo: R2R/multimoneda y cierre mensual; bloqueo por tasa de cierre inexistente, conversión secundaria a moneda funcional, posting en el período exacto y conservación de revaluaciones de períodos previos.
- Dependencias: aplicación con SQLite temporal por prueba (y backend externo en CI `database`), modelos reales de libros, divisas, tipos de cambio, cuentas, períodos, corrida y GL. Las monedas y empresa tienen códigos únicos para aislamiento paralelo.
- Línea base: 7 casos, 7 passed en 11.32 s mediante xdist.
- Clasificación: REMOVE (1), test que verificaba únicamente una función auxiliar de fechas del propio archivo y observaba SQL incidental, no un comportamiento del producto. REFACTOR (6), se conserva falta de tasa sin persistencia parcial, cálculo y posting exitosos, fallo registrado en cierre, cierre de segmento exacto y conservación del segmento anterior con período abierto/cerrado. La apertura del banco quedó balanceada con su contrapartida de patrimonio en el mismo libro. Cantidad final: 6.
- Recalculo independiente: apertura 100 USD × 0,90 EUR/USD = 90 EUR; cierre 100 × 1,10 = 110 EUR; diferencia 20 EUR; tasa EUR/NIO 40 produce 800 NIO. En los segmentos: 100 × 1,05 − 90 = 15 EUR, es decir 600 NIO; siguiente diferencia 100 × (1,10 − 1,05) = 5 EUR, es decir 200 NIO.
- Mutation check: sustituir temporalmente la excepción por una tasa 1 hizo fallar el rechazo de tasa ausente (`DID NOT RAISE`). Código productivo restaurado byte a byte, sin diff.
- Validación posterior: archivo 6 passed/12.12 s; archivo + UI y controles internos: 16 passed/15.87 s. Black, Ruff, Flake8, mypy, pydocstyle y Pylint pasan (10/10).
- Hallazgos: no se encontró defecto en producto ni expectativas financieras incorrectas. El caso eliminado no ejercitaba rutas de negocio. Sin cambios productivos.
- Commit: test: balancea escenario de revaluación (`Refs: #2121 #1157`).

### Revisión individual: `tests/test_exchange_revaluation_related_notes.py`

- Módulo: R2R y AR/AP; incorporar GL de notas de crédito relacionadas a la reconstrucción del valor en libros y respetar su estado al corte tanto en cuentas por cobrar como por pagar.
- Dependencias: fixture de empresa/libros aislada, facturas de venta/compra, relaciones documentales, GL, tasas y servicio de revaluación; las pruebas directas llaman al helper contable común porque este saldo por documento no tiene API pública independiente.
- Línea base: 6 casos, 6 passed en 10.64 s mediante xdist.
- Clasificación: REFACTOR (6). Se conservaron contratos distintos: nota vigente; ninguna diferencia cambiaria con tasa igual a la histórica; cancelación posterior visible al corte; cancelación previa excluida; nota de compra; y relación aplicada después del corte. Se completó la partida doble de facturas y notas en todos los libros (cuenta de ventas 4101 / gasto 5201 como contrapartidas).
- Recalculo independiente: factura de 100 USD a 36 NIO/USD = 3.600 NIO; nota de 25 USD = 900 NIO; neto vigente = 2.700 NIO. Si la cancelación o aplicación ocurre después del corte, al corte permanece ese neto; si la nota fue cancelada antes o la relación se crea después, el saldo es 3.600 NIO. Saldos de ventas/devolución y compras/aplicación se reflejan en lados opuestos de AR/AP.
- Mutation check: omitir temporalmente el GL de notas relacionadas devolvió 3.600 en vez de 2.700 y falló el caso objetivo. Producto restaurado byte a byte, sin diff.
- Validación posterior: archivo 6 passed/13.70 s; con archivos de tasas faltantes y saldo histórico extra: 17 passed/16.92 s. Black, Ruff, Flake8, mypy, pydocstyle y Pylint pasan (10/10).
- Hallazgos: no se detectaron defectos de producto ni expectativas incorrectas. Sin cambios productivos.
- Commit: test: balancea GL de notas relacionadas (`Refs: #1161 #2391`).

### Revisión individual: `tests/test_exchange_revaluation_ui.py`

- Módulo: R2R/UI e internacionalización; filtros de corrida por estado, nombres traducidos, moneda en totales y traducciones compiladas.
- Dependencias: app Flask con SQLite `StaticPool` creada por prueba, un usuario administrador y dos corridas con estado opuesto; limpieza de sesión y engine en `finally`. No comparte datos entre tests ni workers.
- Línea base: 3 pruebas, 3 passed en 9.36 s mediante xdist.
- Clasificación: REFACTOR (3). Se conservaron los tres contratos funcionales. Los valores monetarios del fixture cambian de float a `Decimal` exactos (12,50 y 3,00 NIO); no se cambian expectativas.
- Cálculos independientes: solo formato de totales ya persistidos; 12,50 NIO y 3,00 NIO deben conservar dos decimales según la moneda del escenario. Sin operaciones contables a recalcular.
- Mutation check: omitir temporalmente el filtro de estado común hizo fallar la consulta `posted` porque incluyó también `REV-2`; helper restaurado byte a byte y diff productivo limpio.
- Validación posterior: archivo 3 passed; en conjunto con tasas faltantes 9 passed/13.32 s. Black, Ruff, Flake8, mypy, pydocstyle y Pylint pasan (10/10).
- Hallazgos: sin defectos ni cambios productivos. El test del catálogo `.mo` se conserva como contrato observable del paquete de traducciones desplegado.
- Commit: test: audita filtros de UI de revaluación (`Refs: #2134`).

### Revisión individual: `tests/test_external_counter_company_scope.py`

- Módulo: CTM/numeración documental y aislamiento multiempresa; una serie global no debe asignar ni consumir contadores de otra compañía.
- Dependencias: `entorno_contable_aislado`, series y secuencias persistidas, mapeos condicionales, contadores propios/ajenos y `assign_document_identifier`. La base se descarta por test.
- Línea base: 6 pruebas, 6 passed en 10.88 s mediante xdist.
- Clasificación: REMOVE (2), dos pruebas idénticas que llamaban al resolver privado y solo repetían el caso de contador ajeno condicional/más prioritario ya observado por la asignación pública. REFACTOR (2), “sin contador elegible” desactiva el propio y ejecuta asignación pública (folio interno presente, sin número/uso ajeno); la precedencia de condiciones propias ahora prueba el número externo asignado. KEEP (2), contador propio automático y rechazo explícito del contador ajeno sin mutar documento, secuencia o log. El fixture construye la secuencia como datos directos en vez de llamar `_ensure_series_sequence`; se quitó limpieza manual de evidencia en una base aislada efímera. Final: 4 pruebas.
- Cálculos contables: no aplica; se verifica incremento secuencial esperado (`PROP-00001`, `ESP-00001`) y que el contador ajeno permanezca en cero.
- Mutation check: omitir temporalmente la condición de compañía hizo que la asignación automática intentara utilizar el contador ajeno y la prueba de ausencia de contador falló; fuente restaurada byte por byte.
- Validación posterior: archivo 4 passed/9.74 s; con archivos de auditoría y monotonicidad relacionados 7 passed/11.13 s. Black, Ruff, Flake8, mypy, pydocstyle y Pylint pasan (10/10).
- Hallazgos: sin defectos productivos; reducción de dos casos redundantes no disminuye protección contractual porque el camino público valida el mismo escenario con efectos persistidos.
- Commit: test: aisla contadores por compañía (`Refs: #2331`).

### Revisión individual: `tests/test_external_counter_edit_audit.py`

- Módulo: CTM/numeración y trazabilidad; la edición general no puede alterar `last_used`; el flujo explícito de ajuste debe persistir el cambio y su evidencia atribuible.
- Dependencias: `entorno_contable_aislado`, `ExternalCounter`, `ExternalCounterAuditLog`, cliente autenticado como admin y rutas reales de edición/ajuste.
- Línea base: 2 pruebas, 2 passed en 9.21 s mediante xdist.
- Clasificación: REFACTOR (2). Ambas pruebas se movieron del app compartido a una DB SQLite aislada descartada por fixture, se eliminó el borrado manual de contador/evidencia, y la de ajuste ahora valida también `changed_by`. Se conserva rechazo al cambio general de 10 a 999 sin auditoría; el ajuste dedicado persiste de 10 a 42 y una auditoría con motivo y actor. Final: 2 pruebas.
- Cálculos: no aplica; son valores de secuencia enteros. Los datos esperados son exactos: el contador mantiene 10 ante intento de edición general y pasa a 42 en ajuste explícito.
- Mutation check: quitar temporalmente el `session.add(audit_entry)` permitió cambiar el contador pero dejó cero filas auditables; el assert de una fila falló. Código productivo restaurado byte a byte, sin diff.
- Validación posterior: archivo 2 passed/9.26 s; con aislamiento y monotonicidad de contadores 7 passed/13.30 s. Black, Ruff, Flake8, mypy, pydocstyle y Pylint pasan (10/10).
- Hallazgos: ninguna modificación productiva. La base efímera evita tener que borrar evidencia append-only tras el caso.
- Commit: test: preserva auditoría de contadores (`Refs: #1733`).

### Revisión individual: `tests/test_external_counter_monotonic_2371.py`

- Módulo: CTM/numeración; bajo dos transacciones que cargaron el mismo valor previo, confirmar primero un número alto y después uno menor no debe retroceder el contador.
- Dependencias: app con DB por archivo temporal (SQLite en ejecución local; PostgreSQL cuando `CHECK_DATABASE=true` en CI), dos sesiones y conexiones, `Barrier`, `Event`, `ThreadPoolExecutor`, y registro GL-independent de usos externos. Llamada al helper de registro de bajo nivel justificada para cargar ambos snapshots antes de confirmar; es la operación sincrónica que soporta el contrato de concurrencia y no hay API pública para fijar esa intercalación determinísticamente.
- Línea base: 1 prueba, 1 passed en 8.30 s mediante xdist.
- Clasificación: REFACTOR (1): se añadió conteo exacto de los dos usos registrados y excepciones de worker se agrupan para que el hilo padre presente el resultado; se mantiene el escenario con commits ordenados explícitamente. Cantidad final: 1.
- Cálculos: no aplica a importes; valores enteros secuenciales: empezando en 10, registros INV-15 e INV-12 dejan `last_used=15`, siguiente sugerencia 16, y ambos folios persistidos una vez.
- Mutation check: quitar el predicado SQL que actualiza solo si `last_used < sequence_value` dejó el valor persistido en 12 después del 15; la prueba falló. Código restaurado byte a byte, sin diff.
- Validación posterior: archivo 1 passed/7.55 s; con archivos de aislamiento y auditoría de contadores 7 passed/12.74 s. Black, Ruff, Flake8, mypy, pydocstyle y Pylint pasan (10/10).
- Hallazgos: sin defectos productivos. Limitación local: no se corrió el backend PostgreSQL de este caso; el archivo se marca `database` y CI está configurado para su cobertura cuando lo habilita.
- Commit: test: conserva máximo monotónico de contador (`Refs: #2371`).

### Revisión individual: `tests/test_external_number_atomicity.py`

- Módulo: CTM/numeración documental; rechazos de prefijo, duplicado y colisión de unicidad no pueden consumir secuencias ni persistir identidades parciales; un reintento válido debe funcionar.
- Dependencias: `entorno_contable_aislado`, serie/secuencia y contador reales, `assign_document_identifier`, evidencia `GeneratedIdentifierLog`/`ExternalNumberUsage`; monkeypatch solo evita la validación previa para reproducir la carrera entre prevalidación y constraint único de DB.
- Línea base: 4 pruebas, 4 passed en 12.11 s mediante xdist.
- Clasificación: REFACTOR (4), los cuatro contratos se mantienen. La fixture crea `Sequence`/`SeriesSequenceMap` como datos directamente en lugar de llamar al helper privado `_ensure_series_sequence`. Los rechazos revisan documento, logs, uso y contador; tras cada uno el mismo documento se puede asignar correctamente.
- Cálculos: sin importes monetarios; expectativas secuenciales exactas: reintentos usan folio interno 00001 y los números externos establecidos consumen como máximo 1, 2, 9 y 7 respectivamente; al 7 el siguiente externo es CHK-00008.
- Mutation check: cambiar temporalmente la captura de `IntegrityError` por `ValueError` dejó escapar el error SQL de la colisión de unicidad; la prueba falló antes de que hubiera identidad parcial. Fuente restaurada byte a byte, sin diff.
- Validación posterior: archivo 4 passed/10.63 s; junto con validación de prefijo e aislamiento por compañía 10 passed/12.37 s. Black, Ruff, Flake8, mypy, pydocstyle y Pylint pasan (10/10).
- Hallazgos: sin defectos productivos ni escenarios superfluos; no se elimina evidencia y el savepoint se verifica desde efectos persistidos.
- Commit: test: protege atomicidad de numeración (`Refs: #2332`).

### Revisión individual: `tests/test_external_number_prefix_validation.py` (eliminado)

- Módulo: CTM/numeración externa; prefijo requerido y conversión de sufijo en secuencia.
- Dependencias originales: app compartida por worker, `ExternalCounter`, `ExternalNumberUsage`, y llamada directa al helper privado `_validate_and_register_external_number`. La fixture borraba de forma explícita el contador y usos luego de cada prueba.
- Línea base: 2 pruebas, 2 passed en 7.94 s mediante xdist.
- Clasificación: REMOVE (2). El caso de prefijo inválido/estado sin mutación/reintento válido está cubierto con más aserciones por `test_prefijo_invalido_no_consume_serie_y_permite_reintentar` en `test_external_number_atomicity.py`. El caso válido con número CHK-00042 no protegía una regla distinta a los casos CHK-00007/00009/00002 de asignación completa, que comprueban el sufijo, `last_used`, la siguiente sugerencia, persistencia de identidad y registros de uso. Ambos tests originales solo ejercitaban un helper privado.
- Cálculos: secuencia entera no monetaria; el valor `42` no representa un límite funcional distinto de otros enteros positivos ya verificados en la operación pública.
- Mutation check: no se requiere una mutación nueva; el archivo equivalente ya prueba contrato público con rechazos y reintento, y la mutación de unicidad del archivo preservado se detecta.
- Validación posterior: tras borrar el archivo, `test_external_number_atomicity.py` y `test_external_counter_company_scope.py`: 8 passed en 12.05 s. Linters de los archivos conservados ya pasan en sus respectivas auditorías.
- Hallazgos: la redundancia no reduce la protección funcional; el caso persistido de forma integral además detecta secuencia interna parcialmente consumida. Sin cambios productivos.
- Commit: test: consolida validación de prefijos (`Refs: #1580 #2332`).

### Revisión individual: `tests/test_external_validation_base_url.py`

- Módulo: seguridad/configuración para impresión y validación documental pública; URL debe usar HTTP(S), sin credenciales, query ni fragmentos, y validarse antes de persistir.
- Dependencias: servicio real `printing.settings`; fixture falsa de almacenamiento que captura valores/commit para probar atomicidad, app Flask por worker para contexto, catálogo inglés compilado para contrato de traducción.
- Línea base: 13 casos, 13 passed en 10.93 s mediante xdist.
- Clasificación: REFACTOR (13), se mantienen los contratos: una URL HTTPS se normaliza y persiste; seis URLs inseguras rechazan sin `set` ni commit; URL histórica inválida cae al default; cuatro variantes de error producen mensaje español; los tres msgid tienen traducción inglesa compilada. Se añadieron docstrings y se retiraron args de fixtures no utilizados en la prueba de catálogo.
- Cálculos: no aplica.
- Mutation check: desactivar temporalmente la regla que rechaza query/fragment hizo que cinco entradas inválidas se aceptaran y persistieran; la prueba parametrizada falló. Código productivo restaurado byte a byte, sin diff.
- Validación posterior: archivo y ruta de formulario administrativo relacionada: 14 passed/11.10 s. Black, Ruff, Flake8, mypy, pydocstyle y Pylint pasan (10/10).
- Hallazgos: sin fallos de producto ni brechas que justifiquen cambiar lógica; settings y mensajes visibles se validan observacionalmente.
- Commit: test: audita URL base de validación externa (`Refs: #2131`).

### Revisión individual: `tests/test_financial_report_export_validation.py`

- Módulo: R2R/API; tres reportes públicos (balanza, resumen por cuenta, estado de resultados) rechazan export no soportado, descargan CSV/XLSX y conservan la vista HTML sin parámetro de exportación.
- Dependencias: `authenticated_client("admin")`, rutas Flask reales y servicios/reportes reales con datos por defecto del worker. No se reemplaza ni mockea el reporte.
- Línea base: 21 ítems, 21 passed en 11.25 s mediante xdist.
- Clasificación: KEEP (12), cuatro formatos inválidos (`bogus`, `docx`, `CSV`, `xls`) por cada una de tres rutas devuelven 400. REFACTOR (9), CSV ahora verifica adjunto y bytes no vacíos; XLSX verifica adjunto, MIME y firma ZIP `PK`; HTML normal verifica el título funcional específico. Se conserva igual cantidad (21).
- Cálculos: estas pruebas no afirman importes; la lógica financiera se prueba en contratos separados de balanza, income statement y grouping, incluyendo archivos adyacentes como `test_financial_report_grouping.py`. Aquí se certifica solo el contrato de transporte/representación del formato.
- Mutation check: desactivar temporalmente el rechazo de formatos desconocidos devolvió 200 en las tres rutas para `bogus`; los tres casos parametrizados fallaron. Código productivo restaurado byte a byte, sin diff.
- Validación posterior: archivo 21 passed/11.61 s; archivo + grouping y validación de período: 34 passed/15.07 s. Black, Ruff, Flake8, mypy, pydocstyle y Pylint pasan (10/10).
- Hallazgos: no se identifican defectos productivos ni disminución de cobertura lógica crítica.
- Commit: test: valida descargas de reportes financieros (`Refs: #2192`).


### Revisión individual: `tests/test_financial_report_grouping.py`

- Módulo: R2R, agrupación y subtotales de detalle GL; contratos consumidos por la plantilla del reporte financiero y por la paginación del detalle.
- Dependencias: fixture `app`, contexto Flask y dos helpers de transformación. Datos pequeños A/B/A en orden de fecha; no hay persistencia compartida ni mocks. La representación `group`/`group_subtotal` alimenta la plantilla visible del reporte.
- Línea base: 4 pruebas, 4 passed en 10.00 s mediante `pytest -n auto`. Resultado final: 4 passed en 9.32 s. Con `test_financial_report_export_validation.py` y `test_trial_balance_opening_balance.py`: 39 passed en 13.43 s.
- KEEP (2): `test_agrupa_filas_intercaladas_en_un_unico_bloque` protege que A/B/A se presenta como dos bloques con orden de primera aparición; `test_conserva_el_orden_de_primera_aparicion_y_de_filas` protege la estabilidad del orden de los grupos y de los movimientos dentro de cada bloque. REFACTOR (2): subtotales ahora comparan literales independientes de `_format_cell`: A=10.00+5.00=15.00 y B=7.00; la página final de un grupo de dos filas muestra el subtotal real 2.0098 NIO redondeado a 2.01.
- Cálculo: todas las entradas se tratan como importes NIO con dos decimales de presentación. La suma del grupo A es 15.00 y del B 7.00; el subtotal paginado se deriva directamente de los acumuladores completos 2.0098, que se representa como 2.01. Ya no se calcula el esperado mediante el formateador productivo.
- Mutation check: se cambió temporalmente el ordenamiento de grupos por índice de entrada, reproduciendo la agrupación solo de filas consecutivas. Las pruebas de bloque y subtotal fallaron (3 encabezados en vez de 2; 10.00 en vez de 15.00). Helper restaurado y `git diff --exit-code -- cacao_accounting/reportes/helpers.py` pasó.
- Calidad/alcance: xdist pasó en línea individual y corrida relacionada; black, ruff, flake8, mypy, pydocstyle y pylint pasan. Sin modificación productiva ni cambios a fixture/configuración. Las assertions del formato agrupado permanecen acotadas a la estructura de filas que consume la plantilla.
- Hallazgos: no se encontraron errores en las expectativas originales; la mejora elimina el oráculo circular del formateador privado.
- Commit: `test: verifica subtotales de agrupacion GL` (`Refs: #2189`).


### Revisión individual: `tests/test_financial_report_hierarchy_template.py`

- Módulo: R2R, semántica DOM que conecta detalle de cuentas con enlaces de drilldown y permite que el árbol jerárquico mantenga scopes independientes dentro de grupos repetidos (issues #2195/#2196).
- Dependencias: aplicación Flask de prueba, `render_template` real, template real y metadatos de filas. Datos de cuenta padre/hija con códigos repetidos en dos grupos distintos; sin BD, mocks ni estado compartido.
- Línea base: 2 pruebas, 2 passed en 7.85 s con xdist. Resultado final: 2 passed en 8.23 s; con `test_financial_report_grouping.py`: 6 passed en 9.64 s.
- KEEP (1): la prueba de filas repetidas conserva scopes DOM `group-0` y `group-1`, con dos filas padre/hija en cada scope; ese atributo es el contrato de coordinación que consume `financial-report-tree.js` para no asociar el hijo al padre del otro grupo. REFACTOR (1): el caso de detalle sin agrupación conserva sección contable y enlace de cuenta observables; se retiró la assertion que solo comprobaba que una URL específica del asset JS aparecía en el HTML.
- Cálculos: no hay cálculos monetarios. Se verificó la cardinalidad del escenario: dos pares padre/hija, asignados a scopes distintos, dos filas por scope.
- Mutation check: en la plantilla se asignó temporalmente `group-0` fijo a todas las filas. La prueba falló porque el scope 0 tenía cuatro filas en vez de dos. Restaurada la plantilla y `git diff --exit-code` confirmó el archivo productivo sin cambios.
- Validación/calidad: xdist individual y combinado pasan; black, ruff, flake8, mypy, pydocstyle y pylint pasan. Sin cambios productivos.
- Hallazgos: no se detectó defecto; la aserción del asset era estructural y no verificaba comportamiento.
- Commit: `test: protege scopes del arbol financiero` (`Refs: #2195 #2196`).


### Revisión individual: `tests/test_financial_report_ledger_validation.py`

- Módulo: R2R/RBAC, validación de ledger explícito y selección del libro activo permitido en balanza, resumen por cuenta y estado de resultados (issue #2194).
- Dependencias: Flask app/authenticated client, SQLAlchemy `Book`/`Entity` y fixture de entorno contable cuando se requiere el libro primario. Los datos base se restauran por prueba en cada worker; las entidades/books de escenario son locales al caso.
- Línea base: 15 casos, 15 passed en 11.35 s con xdist. Resultado final tras cambios y restauración de mutación: 15 passed en 11.72 s. Archivo junto con validación de período: 24 passed en 11.51 s.
- KEEP (9): los tres reportes rechazan ledger inexistente, de otra compañía e inactivo (9 combinaciones). REFACTOR (6): los tres reportes aceptan ledger activo por código y por ID y ahora muestran el valor seleccionado junto con NIO; al omitir ledger muestran explícitamente `DEFAULT_BOOK (NIO)`, protegiendo además la selección por defecto. Se eliminaron argumentos `app` y `entorno_contable` no usados.
- Assertions: HTTP 400 es el contrato observable de rechazo. No se exige la descripción interna en el body: el manejador genérico presenta la página 400 sin filtrar la descripción del `abort`. En los caminos exitosos, el HTTP 200 ahora se acompaña de evidencia visible del ledger y moneda seleccionados.
- Cálculos: no hay cálculos financieros ni importes; se verifica selección de moneda de libro (NIO) como metadato de reporte.
- Mutation check: una mutación que hizo retornar inmediatamente a `_validate_requested_ledger` (omitiendo la validación explícita) permitió HTTP 200 para los tres libros de otra compañía; los tres casos parametrizados fallaron. Una modificación limitada de un predicado se mantuvo bloqueada por una defensa posterior en el servicio; esto confirma una segunda barrera y no se presenta como una mutación detectada. Fuente restaurada y `git diff --exit-code` confirma sin cambios productivos.
- Validación/calidad: archivo 15 passed; junto con validación de período 24 passed. Black, Ruff, Flake8, mypy, pydocstyle y Pylint pasan; calificación Pylint 10/10.
- Hallazgos: no se encontraron defectos del producto. El intento de assertion sobre la descripción textual se descartó porque la página HTTP pública no la expone.
- Commit: `test: valida alcance de ledger en reportes` (`Refs: #2194`).


### Revisión individual: `tests/test_financial_report_period_validation.py`

- Módulo: R2R, asociación de filtros temporales de reportes financieros con períodos contables de la compañía solicitada (issue #1248).
- Dependencias: cliente autenticado, las tres rutas de reporte financiero y fixture `foreign_period`. Esta crea una compañía/período de UUID por caso, confirma su inserción para que la petición HTTP lo vea y elimina ambas filas al finalizar; los workers tienen DB SQLite independiente y el reset autouse vuelve a la plantilla base.
- Línea base: 9 casos, 9 passed en 13.29 s con xdist. Resultado combinado con la auditoría de ledger: 24 passed en 11.51 s. No se modificó el archivo; la línea base cubre el estado final.
- KEEP (9): tres reportes rechazan el nombre de un período inexistente; tres rechazan ID de período existente en otra compañía; tres aceptan un período perteneciente a cacao tanto por ID como por nombre. Son validaciones de integración por ruta, no tests de existencia de atributos ni de implementación. Fixture de período extranjero usa UUID para evitar colisiones y cleanup reversible del dato de prueba.
- Cálculos: no aplican importes contables. El período fijo de entorno va del 1 al 31 de mayo de 2026; aquí se prueba únicamente la pertenencia/forma de resolver el filtro, mientras que el detalle y apertura/saldos temporales se verifica en `test_trial_balance_opening_balance.py`.
- Mutation check: un retorno prematuro temporal en `_validate_requested_period` hizo que los seis casos de período inexistente/ajeno devolvieran HTTP 200 en vez de 400; las seis instancias fallaron. Código restaurado y `git diff --exit-code -- cacao_accounting/reportes/helpers.py` pasó.
- Calidad: sin cambios de prueba no se necesitó lint específico. La ejecución xdist y corrida relacionada pasan; no se alteraron fixtures globales ni configuración.
- Hallazgos: no se detectó defecto; no se encontró motivo para modificar pruebas o producto.
- Commit de registro: `docs: registra auditoria de periodos` (`Refs: #1248`).


### Revisión individual: `tests/test_financial_report_section_labels.py`

- Módulo: R2R/estado de flujo de efectivo; las secciones de actividad que llegan al reporte deben presentarse como etiquetas localizadas y nunca como tokens internos (issue #2193).
- Dependencias: fixture `app` y contexto Flask del reporte; formateador real de la celda. Sin DB, mocks, aleatoriedad ni estado compartido.
- Línea base: 4 casos, 4 passed en 8.75 s con xdist. Tras consolidación: 3 passed en 7.32 s; corrida relacionada con `test_r2r_cash_flow_statement.py`: 5 passed en 9.61 s. Validación final tras restaurar mutación: 3 passed en 8.15 s.
- Clasificación: MERGE (1), la prueba específica de operación duplicaba el primer caso parametrizado. REFACTOR (3), los casos parametrizados ahora esperan etiquetas funcionales exactas: `operating` → `Operación`, `investing` → `ACTIVIDADES DE INVERSIÓN`, `financing` → `ACTIVIDADES DE FINANCIAMIENTO`; se eliminó comparación permisiva `!= token` y el oráculo circular que llamaba gettext para construir el esperado. Final: 3 pruebas.
- Cálculos: no aplican cálculos numéricos; se contrastan tres tokens de sección con sus etiquetas visibles en español.
- Mutation check: cambiar temporalmente la etiqueta de `operating` a su token interno hizo fallar el caso `operating` (`operating` frente a `Operación`). Código productivo restaurado y `git diff --exit-code -- cacao_accounting/reportes/helpers.py` pasó.
- Validación/calidad: xdist individual y junto con el estado de flujo; black, ruff, flake8, mypy, pydocstyle y pylint pasan (10/10). Sin modificaciones productivas.
- Hallazgos: no hay defectos de producto; se eliminó una prueba duplicada y se hizo más estricto el oráculo restante.
- Commit: `test: verifica etiquetas del flujo de efectivo` (`Refs: #2193`).


### Revisión individual: `tests/test_fiscal_closing_cancel_permission.py`

- Módulo: R2R/RBAC, actor autorizado para invocar la anulación genérica de un cierre de año fiscal (issue #1786).
- Dependencias: cada caso construye app SQLite propia sobre `StaticPool`, schema nuevo, usuarios/roles/compañía/libro con sufijos UUID, cliente autenticado por cookie Flask; descarga el engine al terminar. No usa DB compartida, servicios externos ni mocks.
- Línea base: 4 casos, 4 passed en 11.27 s. Resultado después de los cambios: 4 passed en 12.11 s con xdist. Junto con `test_fiscal_year_closing_company_scope.py` y `test_fiscal_year_closing_classification_case.py`: 10 passed en 11.59 s.
- KEEP (1): verificación de que el msgid de rechazo de permiso tiene traducción inglesa compilada. REFACTOR (3): la operación rechazada verifica además que permanecen `status=submitted`, `cancelled_at/by/reason` nulos y no hay filas GL asociadas; las pruebas de UI ahora buscan la acción POST a la ruta de anulación del cierre en lugar de la etiqueta de botón. Conserva tanto el rechazo del actor contable como la acción disponible al administrador.
- Cálculos: no aplica; moneda NIO y tasa 1 solo configuran el envoltorio del documento. No se afirman saldos.
- Mutation check: desactivar temporalmente la guarda de rol en la ruta llevó al actor contable al intento de cancelación; la respuesta fue redirect 302 en vez de 403 y el caso falló. El escenario no contiene líneas GL (aislamiento enfocado en autorización); el flujo posterior reportó ausencia de entradas a reversar, no se produjo cancelación. Código restaurado y diff productivo vacío.
- Validación/calidad: xdist individual y grupo relacionado pasan. Black, Ruff, Flake8, mypy, pydocstyle y Pylint 10/10.
- Hallazgos/limitaciones: no hay defecto de producto. El fixture representa el documento enviado con bandera de cierre y no valida la contabilización ni el flujo administrativo de reversión; esos contratos quedan fuera de este test de autorización. No se modificó producto.
- Commit: `test: protege permiso de cierre fiscal` (`Refs: #1786`).


### Revisión individual: `tests/test_fiscal_engine_country_filter.py`

- Módulo: motor fiscal, coincidencia de reglas según país de transacción y país configurado en regla; el preview debe tomar el país real de la compañía (issue #1634).
- Dependencias: casos unitarios ejecutan `FiscalEngine` real con `CalculationContext` en memoria; un caso adicional crea app/SQLite efímera, una compañía NI y una regla TaxRule hondureña y ejecuta `fiscal_preview` real. Sin mocks ni DB compartida; dispose de engine en `finally`.
- Línea base: 5 casos, 5 passed en 9.22 s con xdist. Eliminada redundancia, resultado final 4 passed en 9.52 s. Junto con `test_fiscal_preview_document_type_1437.py` y `test_fiscal_payload_rule_applicability.py`: 20 passed en 12.88 s.
- KEEP (4): la parametrización conserva NI (aplica general, no regla HN), HN (aplica general y HN), país ausente (solo general) y preview NI con regla persistida HN (sin impuesto). MERGE/REMOVE (1): se eliminó `test_regla_de_otro_pais_no_afecta_al_documento`, que usaba NI con únicamente una regla HN; estaba cubierto por NI de la parametrización, que incluye ambas reglas y verifica también el impuesto general y el total del documento. Su docstring además decía erróneamente “sin país” aunque usaba NI.
- Recalculo independiente: base neta = 100.00 NIO, tasas no acumulativas 10% y 15%. General: 100×0.10=10.00. NI y país ausente: 10.00. Honduras: 10.00+15.00=25.00. Preview: la compañía es NI y la única regla persistida es HN, por tanto impuesto=0 y total=100.00. Esperados Decimal/textuales fijados, sin ejecutar motor para producirlos.
- Mutation check: forzar que cualquier regla por país coincida hizo fallar NI y país ausente: se aplicó `HN-IVA` además de la general. Fuente productiva restaurada y `git diff --exit-code` confirmó que no quedan cambios en `engine.py`.
- Calidad/xdist: línea individual, grupo relacionado y validación final pasan. Black, Ruff, Flake8, mypy, pydocstyle y Pylint 10/10. Sin cambios productivos.
- Hallazgos: no se encontraron expectativas erróneas ni defecto del producto; no hay pérdida de escenario crítico por la consolidación.
- Commit: `test: simplifica filtro de país fiscal` (`Refs: #1634`).


### Revisión individual: `tests/test_fiscal_item_category_condition.py`

- Módulo: Fiscal Engine/persistencia fiscal; una regla restringida calcula únicamente sobre líneas de categorías admitidas, mantiene la base por documento y no permite cascadas/inclusiones incompatibles con el subtotal (issue #1353).
- Dependencias: casos puros ejecutan `FiscalEngine` con contextos/Decimal; fixture `persisted_rule` crea tax rule/categoría/artículo reales en SQLite del worker y cada caso trabaja con app/contexto aislados por autouse DB reset. Pruebas de snapshot usan servicios de resolución, persistencia y carga reales; identificadores aleatorios únicos.
- Línea base: 16 casos, 16 passed en 10.03 s. Resultado final: 15 passed en 9.08 s con xdist. Grupo relacionado con `test_fiscal_merge_strategy_1634.py`, `test_tax_rule_item_categories.py` y `test_fiscal_persistence_single_engine_2432.py`: 45 passed en 14.09 s.
- KEEP (13): base restringida vs global; regla sin categorías; acumulación con exclusión; concepto repetido se contabiliza una vez; línea sin categoría; cero línea sin coincidencias; múltiples categorías; tres restricciones que deben fallar; snapshot de categoría/base y reconstrucción posterior; snapshot sin subtotales de categoría conserva base explícita; reconstrucción de acumulación; suma de varias líneas de un mismo concepto; normalización de conceptos repetidos al crear regla. REFACTOR (2): snapshot ahora prueba dos categorías distintas, comprobando también suma monetaria persistida; la normalización de conceptos ya no simula una fila heredada manipulando directamente la DB. REMOVE (1): `test_tax_rule_persists_the_category_without_migrations`, que inspeccionaba un campo ORM sin operación observable y duplicaba el test más fuerte que crea regla, la resuelve desde DB, guarda snapshot y reconstruye la restricción. Final: 15 casos.
- Recalculo independiente: (1) base total150 NIO, categoría admitida100 y otra50, tasa15% ⇒ base gravada100, impuesto15, total165; (2) categoría A100+B50, tasa10% ⇒ base150/impuesto15; (3) base general150 a10% ⇒15; (4) exclusión: goods100−IVA10=base90, tasa5%=4.50; (5) deduplicación goods/IVA: 100−10=90, tasa10%=9; (6) categoría B50×10%=5; (7) sin coincidencias: base e impuesto0; (8) snapshot 100×15%=15 y subtotal100 ⇒115; (9) dos impuestos fijos10+8, acumulado18×10%=1.80, total119.80. Importes NIO y comparaciones Decimal exactas.
- Corrección de datos de prueba: el snapshot inicial pasaba subtotal server-side115 con subtotal de categorías100 y afirmaba línea fiscal15, sin contabilizar la diferencia. El escenario ahora representa 150 de mercadería (100 categoría gravada +50 no gravada), 15 de impuesto y 165 total. La regla del fixture marca explícitamente `affects_document_total`, conforme a su uso como impuesto trasladado. No se cambió el producto.
- Mutation check: se omitió temporalmente `category_subtotals` al construir el snapshot. La prueba observó base fiscal150 en vez de100 y falló. Fuente restaurada y `git diff --exit-code -- cacao_accounting/fiscal_persistence_service.py` pasó.
- Calidad/xdist: archivo y 45 casos relacionados pasan; black, ruff, flake8, mypy, pydocstyle y pylint (10/10) pasan. Datos fixture por UUID y DB aislada/restaurada; sin colisiones xdist.
- Hallazgos: no se detectó defecto productivo. No se conserva el test de “legacy duplicates” que mutaba directamente los valores serializados y afirmaba soporte de datos históricos; la normalización de entrada vigente continúa cubierta y no se añade soporte de compatibilidad histórica contra la política Pre-Alpha.
- Commit: `test: audita categoría fiscal y snapshot` (`Refs: #1353`).


### Revisión individual: `tests/test_fiscal_manual_rule_duplicates.py`

- Módulo: motor fiscal, unicidad de `source_rule_id` en líneas manuales desde el preview hasta el snapshot persistido (issue #1008).
- Dependencias: preview y servicios de persistencia reales; un caso de `FiscalEngine` con `CalculationContext` en memoria. Fixture crea una app SQLite `:memory:` por prueba, esquema desde los modelos vigentes, moneda NIO y compañía Alfa; cada engine se dispone al terminar. No mocks ni datos compartidos entre workers.
- Línea base/final: `.venv/bin/python -m pytest -n auto tests/test_fiscal_manual_rule_duplicates.py -q` — 6 passed en 10.06 s. No se cambió el archivo, por lo que esa ejecución valida el resultado final.
- KEEP (6): preview rechaza IDs repetidos; control positivo preserva dos conceptos únicos; el cálculo de total persistible rechaza la ambigüedad; persistencia de snapshot rechaza antes de crear resumen/líneas; snapshot positivo conserva ambos IDs; el motor devuelve error sin líneas ambiguas. Los casos abarcan entradas funcionalmente distintas, no son tests de existencia de atributos.
- Recalculo independiente: subtotal de la única línea de venta = 100 NIO; impuestos manuales fijos de 10 y 20 NIO ⇒ impuesto total 30 y gran total 130 NIO. Las expectativas positivas usan `Decimal`; las pruebas de duplicidad no dependen del resultado numérico.
- Mutation check: no ejecutado; el rechazo está ejercitado en cuatro puntos públicos/servicios, incluida la persistencia sin efectos parciales. No se modificó producto.
- Hallazgos: no se identificó defecto. No hay cambios de prueba que requieran lint específico. Archivo sin cambios y sin commit propio; esta nota registra su auditoría. Refs: #1008.


### Revisión individual: `tests/test_fiscal_merge_strategy_1634.py`

- Módulo: resolución fiscal por nivel, concepto, tipo, ámbito y estrategia; además, flag que determina si un impuesto separado capitaliza inventario (issue #1634).
- Dependencias: `FiscalEngine` real en memoria; creación/resolución de `TaxRule`, preview fiscal y persistencia/reconstrucción de snapshot con SQLite `:memory:`. `_app` crea schema vigente y entidad/moneda por cada caso de persistencia; teardown dispone la sesión y el engine. Sin mocks ni recursos compartidos.
- Línea base: 15 passed en 8.97 s con xdist. Tras el refactor: 16 passed en 10.20 s; junto con categoría, persistencia de un solo motor y duplicados manuales: 44 passed en 13.35 s.
- Clasificación individual: KEEP `test_override_de_compania_sustituye_la_global`, `test_append_autoriza_la_acumulacion_explicita`, `test_conceptos_independientes_se_conservan`, `test_nivel_item_prevalece_dentro_de_la_misma_compania`, `test_exclude_conserva_la_regla_que_excluye`, `test_replace_group_descarta_reglas_de_nivel_inferior`, `test_tipo_fiscal_distinto_no_es_equivalente`, `test_ambito_de_categoria_distinto_es_independiente`, `test_mismo_ambito_elige_la_secuencia_menor_de_forma_determinista`, `test_persiste_merge_strategy_y_lo_expone_al_motor`, `test_rechaza_estrategia_desconocida`, `test_preview_aplica_la_misma_precedencia_que_el_motor`, `test_flag_de_inventario_capitaliza_aunque_el_tratamiento_sea_separado` y `test_tratamiento_capitalizable_activa_inventario_sin_flag`. REFACTOR `test_snapshot_y_preview_conservan_affects_inventory`: reemplazó aserciones de diccionarios de helpers privados por preview, persistencia, carga de línea y reconstrucción de regla configurada. ADD `test_snapshot_manual_conserva_affects_inventory`: segundo recorrido end-to-end del flag para una línea manual, contrato separado del de regla configurada. Los tests abarcan ámbitos y transiciones de prioridad distintos, por lo que no son redundantes.
- Cálculos independientes, moneda NIO, línea base neta de 100: override global15/compañía8 deja impuesto8; append calcula15+8=23; conceptos IVA15+ICE5=20; precedencia item5 sobre transacción8 deja5; exclusión 0 deja0; `replace_group` deja0; tipo fiscal distinto conserva ambas reglas; categoría A agrega 15+8=23; orden 5 prevalece independientemente del orden de entrada. Preview global15/compañía8 deja impuesto8 y total108. Flag de inventario capitaliza15 (y separado0) aun con tratamiento separado; el tratamiento capitalizable produce15 incluso sin flag. Los escenarios de persistencia suman100+15=115; asserts numéricos comparan `Decimal`, sin acoplarse a formato de escala textual.
- Mutation check: se cambió temporalmente el constructor persistido de línea para fijar `affects_inventory=False`. Ambas pruebas de round-trip fallaron al releer la fila. Fuente restaurada y `git diff --exit-code -- cacao_accounting/fiscal_persistence_service.py` pasó.
- Calidad/xdist: prueba final individual y conjunto relacionado pasan. Black, Ruff, Flake8, mypy y pydocstyle pasan. Pylint devuelve la advertencia R0913 en el helper de datos preexistente `_rule` (11 argumentos; 9.93/10); no es una regresión funcional ni se amplió ese helper. No se modificó producto.
- Hallazgos: expectativa de formato textual inicial `"0.00"` no coincidía con salida válida `"0"` aunque el importe era cero; se cambió a comparación exacta de `Decimal("0.00")`. No es un defecto del producto. Commit: `e6857205`.


### Revisión individual: `tests/test_fiscal_missing_account_1549.py`

- Módulo: R2R/fiscal, el asiento proforma no puede omitir una línea fiscal con importe positivo por no tener cuenta contable (issue #1549; comportamiento de exención cero vinculado a #2410).
- Dependencias: AccountingMapper.map_to_proforma real y objetos inmutables CalculationContext/FiscalResult construidos en memoria; sin DB, mocks, fecha dinámica o recursos compartidos.
- Línea base: 4 passed en 9.81 s con xdist. Final: 4 passed en 8.62 s.
- Clasificación individual: KEEP test_impuesto_sin_cuenta_rechaza_el_mapa y test_impuesto_capitalizable_sin_cuenta_rechaza_el_mapa, ambos exigen el error de dominio para impuesto positivo. REFACTOR test_impuesto_con_cuenta_se_mapea, ahora verifica las dos cuentas y lados completos del asiento y que débitos=créditos=10; REFACTOR test_linea_fiscal_en_cero_sin_cuenta_no_bloquea_el_asiento, ahora exige que el asiento quede sin líneas en el contexto mínimo y no usa una condición existencial vacua. El fixture ajusta affects_inventory, capitalizable_tax_total y separate_tax_total según tratamiento para que el objeto represente un resultado fiscal internamente coherente.
- Cálculos: base indicada100 NIO ×10%=impuesto10 NIO; en la venta, la línea fiscal es crédito10 y AR es débito10. En tratamiento capitalizable, esos 10 pertenecen al subtotal capitalizable (no al impuesto separado). Con importe cero y sin movimientos del documento en el contexto, el mapeo no necesita cuenta ni produce asiento. Estos son valores de mapeo; el mapper recibe deliberadamente un FiscalResult ya calculado, sin duplicar el alcance del motor fiscal.
- Mutation check: se sustituyó temporalmente el error por omisión silenciosa de la línea. Los dos rechazos fallaron (no hubo ValueError) y los otros dos escenarios siguieron pasando. Fuente productiva restaurada y diff productivo limpio.
- Calidad/xdist: archivo individual pasa tras restaurar la mutación; black, Ruff, Flake8, mypy, pydocstyle y Pylint pasan. No hay fixture compartida y xdist usa la misma prueba por worker.
- Hallazgos: no se encontraron defectos de producto ni expectativas erróneas. Commit: `f3d71ddb`.


### Revisión individual: `tests/test_fiscal_non_finite_validation.py`

- Módulo: motor fiscal, validación de entradas NaN/sNaN/±Infinity en subtotal, payload manual, reglas configurables, preview y cálculo del motor; contrato de precisión documentado en docs/precision_contract.es.md (issues #1007/#1010).
- Dependencias: fixture fiscal_app crea una app y base SQLite en memoria por caso; servicios de preview, persistencia y creación de reglas reales; FiscalEngine en memoria; un mock únicamente en la prueba de deduplicación para aislar la búsqueda de reglas persistidas mientras se procesa una regla manual real. No comparte estado entre workers.
- Línea base: 23 passed en 11.07 s con xdist. Final: 33 passed en 19.39 s; la ejecución relacionada de este archivo más merge de estrategia, categoría y duplicados manuales fue 70 passed en 16.06 s.
- KEEP (3 casos): rechazo de base/tasa/importe manual negativos en preview y cálculo persistible; total sin impuesto permanece100. REFACTOR (20 casos previos, incluido el test de deduplicación de conceptos incluidos repetidos): conversores privados de persistence, preview y tax-rule se reemplazaron por operaciones observables; los cuatro valores no finitos se prueban como subtotales del snapshot (valor enviado y valor de resumen), como base/tasa/importe manuales, y en el cálculo del motor. Los escenarios de creación comprueban que ni una tasa ni un monto inválidos dejan TaxRule. ADD (10): distinción entre ambos orígenes de subtotal, campos manuales independientes, assertion de total del preview y caso sNaN en motor; se redujeron cruces repetidos en preview y servicio de reglas.
- Cálculos y resultados: tax preview con base100 NIO, porcentaje10% y concepto goods repetido calcula base100, impuesto10 y total110; cada negativo conserva total100 y se reporta. Subtotales no finitos se rechazan antes de crear DocumentTaxSummary. Tasa/monto fiscal inválidos no dejan regla persistida. Para cada regla no finita (NaN, sNaN, +Infinity, -Infinity), el motor devuelve cero líneas, exactamente un error, base de bienes100 y total de impuesto0; cada total del resultado es finito. No se asume que el producto normalice valores a cero, pues los contratos de las entradas examinadas los rechazan.
- Mutation check: se retiró temporalmente la comprobación is_finite de la conversión del preview. Las tres pruebas públicas (base_amount, rate, amount) fallaron por InvalidOperation sin controlar en vez del ValueError fiscal esperado. Se restauró fiscal_preview_service.py y se confirmó diff productivo vacío.
- Calidad/xdist: ejecución final del archivo 33 passed; conjunto relacionado 70 passed. Black, Ruff, Flake8, mypy, pydocstyle y Pylint pasan (10/10). Sin modificaciones de producto.
- Hallazgos: pruebas iniciales invocaban directamente helpers privados y la prueba de línea manual asignaba el mismo valor inválido a rate y amount, haciendo imposible saber cuál campo era validado. Se reemplazaron por pruebas de frontera; cada campo se invalida independientemente. La aserción de engine no fija el texto de InvalidOperation, solo un error controlado, cero líneas y totales finitos. Commit `e3a88389`.


### Revisión individual: `tests/test_fiscal_payload_rule_applicability.py`

- Módulo: motor fiscal y servicios de cálculo/persistencia, las reglas incluidas en el payload tienen que corresponder a compañía, tipo de operación, evento, moneda, fecha y jurisdicción del documento (issue #1635).
- Dependencias: fixture tax_rule_scene crea app SQLite con StaticPool y esquema fresco por test, NIO/USD y compañía cacao configurada NI; crea reglas TaxRule reales y ejecuta los servicios reales de cálculo/persistencia. IDs de documento UUID; no mocks, estados compartidos ni fechas actuales.
- Línea base: 8 passed en 12.26 s con xdist. Después del cambio: 8 passed en 11.48 s. Validación del archivo más filtros de país, merge y duplicados manuales: 34 passed en 15.29 s.
- KEEP (7): cinco dimensiones distintas de regla no aplicable (direction/event, event, currency, valid_to y country); rechazo en snapshot para regla HN sobre compañía NI; rechazo cuando el cliente omite regla de venta vigente. REFACTOR (1): snapshot extranjero verifica además que no queda DocumentTaxSummary ni DocumentTaxLine del documento rechazado. KEEP (1): regla de venta vigente produce total correcto.
- Recalculo independiente: la regla vigente de venta configura15%; base100 NIO ×0.15=impuesto15 y total115. USD no coincide con documento NIO; valid_to 30-abr-2026 antecede posting_date 15-may-2026; país HN no coincide con la entidad NI. Las otras entradas de rechazo son compra contra factura de venta y evento de compra contra sales_invoice_confirmed.
- Mutation check: se desactivó temporalmente el filtro de país en la consulta de reglas. La variante de cálculo y el flujo de snapshot para regla HN dejaron de rechazar y fallaron. tax_rule_service.py fue restaurado y diff productivo vacío.
- Calidad/xdist: el archivo final y grupo relacionado pasan; black, Ruff, Flake8, mypy, pydocstyle y Pylint pasan (10/10). La fixture mantiene su app/DB SQLite aislada por caso y los documentos usan UUID.
- Hallazgos: no se detectaron expectativas numéricas incorrectas ni defectos productivos. La prueba de snapshot ahora cubre ausencia de efectos persistidos tras el rechazo. Commit `5cfc8461`.


### Revisión individual: `tests/test_fiscal_payment_resolution_2431.py`

- Módulo: settlement fiscal de pagos/cobros, reglas generales vs plantillas de factura, moneda de compañía, override de retención por proveedor, snapshot histórico y posting a GL/AP (issue #2431).
- Dependencias: fixture integrada entorno_contable_aislado con schema/DB por caso; entidades/terceros/cuentas/reglas/plants y relaciones reales; preview, snapshot, build_calculation_context, posting de pago y ledger AP; no se simulan motor ni persistencia. IDs y números de documento con UUID, fechas fijas.
- Línea base: 11 passed en 15.81 s con xdist. Final: 11 passed en 15.50 s; junto con base de withholding, flag de settlement y motor fiscal: 28 passed en 18.55 s.
- KEEP (1): preview de pago no hereda plantilla del proveedor y combina IVA genérico5% con retención10%, dejando total95. REFACTOR (10): preview de cobro ahora verifica importe4 y total104; preview con moneda omitida verifica importe7 y total107 al usar USD configurado; los 7 overrides de retención inválidos además confirman que permanece la única retención general válida. El E2E de pago conserva preview, snapshot, posting y saldo AP, pero usa cuenta de pasivo para la retención retenida al pagar al proveedor.
- Cálculos independientes: (1) base100 NIO + impuesto genérico5 − retención10 = neto95; (2) cobro100 +4%=104; (3) base100 +7%=107 USD cuando la moneda de payload falta y la moneda de compañía es USD. E2E: factura AP abierta100; retención sobre pago liquidado100 al10%=10; efectivo pagado90; asiento del pago Dr AP100 / Cr banco90 / Cr retenciones por pagar10, balanceado por ledger; saldo AP resultante0. La cuenta de retención ahora está configurada como pasivo, conforme a docs/tax-cost-engines/fiscal-engine.es.md (withholding_payable). El snapshot conserva10 al cambiar la regla vigente de10% a50%.
- Mutation check: se desactivó temporalmente el uso del snapshot confirmado durante resolución. Después del cambio de tasa y retiro del override, el posting intentó resolver otra cifra y falló por asiento desbalanceado; el E2E detectó la mutación. fiscal_resolution_service.py fue restaurado y diff productivo limpio.
- Calidad/xdist: archivo y grupo relacionado pasan con xdist. Black, Ruff, Flake8, mypy y pydocstyle pasan. Pylint informa R0913 para la factory _rule de 12 argumentos y R0914 para el escenario E2E de 21 locales, puntuación9.90/10; ambos avisos corresponden a helpers/escenario existentes y no se agrandaron con este refactor. Fixture DB por caso/worker.
- Hallazgos: no se encontró defecto de producto. El test inicial afirmaba en sus datos que la retención afectaba una cuenta de gasto, aunque el contrato documentado es retención por pagar; se corrigió exclusivamente el dato de prueba y se conservaron las mismas cuentas/lados/valores de asiento. Commit `d5b6ea5a`.


### Revisión individual: `tests/test_fiscal_persistence_single_engine_2432.py`

- Módulo: motor fiscal único; cálculo de importes, snapshots de factura/pago, copia/replay, reglas confirmadas históricas y rechazo atómico de sustituciones inválidas (issue #2432).
- Dependencias: entorno_contable_aislado con DB por caso, reglas y plantillas persistidas; servicios reales de preview, cálculo, guardado/copia/carga de snapshot, resolución histórica y BusinessEventOrchestrator. No hay mocks. Identificadores aleatorios con UUID.
- Línea base: 7 passed en 11.60 s con xdist. Final: 6 passed en 13.28 s; agrupado con categoría, regla por categoría y merge: 45 passed en 14.73 s.
- KEEP (4 casos): la persistencia guarda importe fijo12/base100 del motor; el flag affects_settlement True/False sobrevive snapshot, copia y replay y cambia la liquidación; la regla confirmada conserva tasa10, importe10, cuenta y flag aunque la regla activa se cambie a50, se desactive y se retire la cuenta. REFACTOR (2): el total deductivo se nombra con precisión como preview/total/snapshot, sin afirmar posting GL que no ejecuta; el rechazo de regla inexistente compara identidad y campos monetarios/contables de resumen y líneas antes del rollback y vuelve a leer después. REMOVE (1): test_guard_arquitectonico_persistencia_sin_segunda_aritmetica inspeccionaba source code y nombres de helpers privados; el test de importe fijo y el E2E de preview/total/snapshot ya detectan divergencia aritmética de manera funcional.
- Recalculo independiente: método fixed entrega12 aunque tasa=0 y base=100; para subtotal100, impuesto10% es10, que se liquida solo cuando affects_settlement=True y es cero cuando no. Snapshot histórico de subtotal100 y10%=10 preserva importes/cuenta/flag. En plantilla, IVA10% sobre100=10; retención20% sobre goods100+IVA10=22; neto100+10−22=88. Moneda NIO y Decimal exactos. Un intento de regla ID NO-EXISTE debe dejar intactos ID, subtotal, importes y líneas del snapshot vigente.
- Mutation check: se inyectó eliminación temprana de snapshot antes de validar el payload entrante. test_persistencia_invalida_conserva_snapshot_previo detectó que desapareció DocumentTaxSummary antes del rollback. Se restauró fiscal_persistence_service.py y el diff productivo quedó limpio.
- Calidad/xdist: archivo y 45 pruebas relacionadas pasan en paralelo. Black, Ruff, Flake8, mypy y pydocstyle pasan; Pylint emite R0913 en factory _rule (8 argumentos), puntuación9.93/10. Sin modificación productiva ni nuevos helpers globales.
- Hallazgos: se eliminó una inspección estructural sin pérdida de contrato crítico; la prueba de rechazo ahora captura borrado temporal que antes podía quedar oculto por rollback. Commit `023042df`.


### Revisión individual: `tests/test_fiscal_preview_company_scope.py`

- Módulo: autorización multiempresa del endpoint público de preview fiscal para perfiles de caja, incluyendo aliases de cobro y operaciones bancarias (#997).
- Dependencias: cliente Flask autenticado, role/access reales y base SQLite `:memory:` aislada por escenario; sin mocks ni datos compartidos. La fecha de posting es fija.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_fiscal_preview_company_scope.py -q` — 7 passed en 11.77 s. Resultado final: 7 passed en 11.01 s.
- KEEP (6 escenarios): el alias collection, `payment_entry`+receive y tres perfiles bancarios deben rechazar compañía extranjera (403); la matriz de políticas debe cubrir los perfiles fiscales admitidos (fail-closed/configuración de acceso). REFACTOR (1): el caso autorizado ahora confirma respuesta calculada y valores observables, no solo que no sea 403. El payload común cambió de `quantity`/`unit_price` a `qty`/`rate`, campos que el servicio de preview consume.
- Recalculo independiente: 1 unidad × 100 NIO/unidad = subtotal100 NIO. Sin reglas fiscales configuradas en el escenario, impuesto0 y total100 NIO. El response confirma ambos importes y cero líneas fiscales.
- Mutation check: reemplazo en memoria de la guardia de autorización por no-op; los cuatro casos seleccionados de compañía extranjera fallaron al devolver200 en lugar de403. El cambio fue solo en el proceso Python, no se modificó ningún archivo productivo.
- Calidad: Black, mypy, Ruff, Flake8 y pydocstyle pasan. Pylint termina en9.38/10 con cuatro `W0621` debido al patrón estándar de argumentos de fixtures de pytest; no hay cambios adicionales de calidad introducidos. No se cambió configuración ni código productivo.
- Nota: se conserva el chequeo de cobertura de política por perfil porque comprueba que todos los tipos de documento fiscal actualmente aceptados tienen una política explícita de acceso; esta matriz define el contrato de autorización y evita perfiles habilitados sin configuración.


### Revisión individual: `tests/test_fiscal_preview_document_type_1437.py`

- Módulo: contratos de tipo documental del preview fiscal para notas de crédito/devoluciones y cálculo de deducciones (#1437).
- Dependencias: pruebas de formularios con fixtures compartidas; cálculo real `fiscal_preview` con entidad, moneda y `TaxRule` sobre SQLite `StaticPool` aislado; el esquema y la sesión se crean por test. Sin mocks; fechas y moneda NIO fijadas.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_fiscal_preview_document_type_1437.py -q` — 8 passed en11.50 s. No hubo cambios y se conserva el resultado.
- KEEP (8): tres renders de formulario establecen tipo real de nota en la configuración enviada al preview; tres perfiles públicos resuelven dirección/evento y soportan impuestos; preview de nota de crédito no hereda tasa de factura; deducción reduce el total.
- Recalculo independiente: crédito de venta: bienes100 NIO, tasa de evento de nota5%, impuesto5, total105; deducción de factura de venta10% sobre bienes100 genera línea−10 y total90. La regla de factura15% no debe aplicarse al evento de nota. Los importes coinciden exactamente con Decimal.
- Calidad: Black, mypy, Ruff, Flake8 y pydocstyle pasan. Pylint9.72/10 con dos advertencias `W0621` por nombres pytest fixture convencionales. No se necesitó refactor ni commit de código de prueba; solo se actualizó el registro de auditoría.


### Revisión individual: `tests/test_fiscal_preview_error_contract.py`

- Módulo: contrato HTTP del endpoint de preview cuando el motor fiscal devuelve errores de dominio (#1943).
- Dependencias: fixture autenticada estándar; el servicio se sustituye en el límite API para aislar el mapeo del resultado del motor a respuesta HTTP.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_fiscal_preview_error_contract.py -q` — 1 passed en8.61 s. Sin cambios.
- KEEP (1): simula un cálculo parcial con error y afirma que el endpoint responde422, no reporta éxito, y conserva en JSON el error y resumen para que el cliente pueda mostrar el diagnóstico.
- No calcula importes del producto; los importes de la respuesta simulada son datos de contexto, no expectativas matemáticas. No aplica cálculo independiente.
- Calidad: Black, mypy, Ruff, Flake8, Pylint10/10 y pydocstyle pasan. Sin modificación productiva ni refactor de prueba.


### Revisión individual: `tests/test_fiscal_settlement_flag_1275.py`

- Módulo: settlement financiero; regla porcentual de tipo `tax` que se descuenta del efectivo únicamente cuando forma parte de la liquidación (#1275).
- Dependencias: `SettlementEngine` real y `TaxRuleContext` inmutable; sin persistencia ni mocks. El flujo persistido/contextual de flag true y false está cubierto por `test_fiscal_persistence_single_engine_2432.py`.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_fiscal_settlement_flag_1275.py -q` — 4 passed en10.86 s. Final: 2 passed en9.84 s; los casos relacionados `test_fiscal_persistence_single_engine_2432.py` + `test_accounting_engine_dedicated.py`: 19 passed en14.78 s.
- KEEP (1): regla fiscal marcada se incluye en liquidación completa y verifica la línea, su tipo/flag e impuesto. REFACTOR (1): liquidación parcial conserva impuesto y saldo y también verifica efectivo neto. REMOVE (2): el caso `affects_settlement=False` no incluía la regla en la entrada y solo reafirmaba el valor del objeto; la prueba directa de `_to_context` verificaba un helper privado, redundante con snapshot/copia/reconstrucción/orquestador E2E.
- Recalculo independiente: completo base100 NIO, tasa10%=10 de impuesto y efectivo90; parcial 400/1000=40%, base aplicada400, tasa10%=40, efectivo360 y saldo abierto1000−400=600. Coincide con Decimal y saldos del motor.
- Calidad: Black, mypy, Ruff, Flake8, Pylint10/10 y pydocstyle pasan. No se tocó producto. Los escenarios persistidos existentes siguen comprobando true y false mediante la orquestación de settlement.


### Revisión individual: `tests/test_fiscal_single_engine_1686.py`

- Módulo: cálculo fiscal operativo para reglas generales, plantilla explícita/predeterminada, manuales, notas de crédito y snapshot reproducible (#1686).
- Dependencias: contexto contable SQLite aislado por caso; servicios reales `fiscal_preview`, `calculate_document_total_with_taxes`, `calculate_taxes` y persistencia/carga de snapshots. IDs con UUID, fecha y moneda fijas. No mocks en tests de resultados.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_fiscal_single_engine_1686.py -q` — 8 passed en13.33 s. Final7 passed en13.15 s. Con integración de plantillas, impuestos inclusivos y snapshots de motor: 16 passed en18.16 s.
- KEEP (6): regla general (15%), precedencia de plantilla explícita (10%), plantilla predeterminada del tercero (8%), ausencia de reglas (cero), línea manual (10%) y snapshot conserva línea canónica (importe/base). REFACTOR (1): el adaptador legacy `calculate_taxes` ahora se verifica por salida pública completa en lugar de espiar llamada a `FiscalEngine`. REMOVE (1): inspección `inspect.getsource` de nombres privados y ausencia de funciones internas.
- Recalculo independiente, todas las cifras NIO: 100×15%=15, total115; 100×10%=10, total110; 100×8%=8; sin reglas impuesto0/total100; línea manual base100×10%=10/total110; snapshot retiene base100 e importe10. Los valores provienen de reglas porcentuales aditivas configuradas en el escenario y `Decimal`.
- Calidad: Black, mypy, Ruff, Flake8, Pylint10/10 y pydocstyle pasan. Sin cambios de producto. No se requirió mutation check: la cobertura existente combina preview, total, snapshot y E2E de posting en archivos relacionados.


### Revisión individual: `tests/test_fiscal_year_closing_classification_case.py`

- Módulo: R2R, inclusión de cuentas clasificadas como Income, Expense y Cost en el cálculo de saldos de cierre (#2151).
- Dependencias: `calculate_closing_balances` consulta el ledger real de SQLite provisto por fixtures; crea cuatro cuentas y GLEntry independientes por UUID, libro principal y fecha fija dentro de FY2026.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_fiscal_year_closing_classification_case.py -q` — 1 passed en10.35 s. Final: 1 passed en11.90 s.
- REFACTOR (1): la aserción antes solo comprobaba presencia de códigos; ahora cada clasificación capitalizada y su caso minúsculo deben producir exactamente el saldo de cierre esperado.
- Recalculo independiente: cada asiento aporta débito0−crédito10=−10. Para las cuatro cuentas se esperan saldos−10 NIO; el test filtra el mapa de salida por los códigos creados, así mantiene independencia de otros movimientos de setup sin tolerar importes equivocados en los escenarios probados.
- Calidad: Black, mypy, Ruff, Flake8, pydocstyle y Pylint10/10 pasan. No hay cambios productivos.


### Revisión individual: `tests/test_fiscal_year_closing_company_scope.py`

- Módulo: R2R/RBAC, lista de cierres fiscales: alcance de compañías, diferencias entre rol lector y administrador, filas de comprobante y enlace al documento (#1169/#1315).
- Dependencias: app/SQLite `:memory:` independiente, entidades Alfa/Beta, roles/access grants, ejercicios, comprobantes y detalle contable persistidos; identificadores basados en UUID, fechas fijas. Se prueba por endpoint HTML real.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_fiscal_year_closing_company_scope.py -q` — 5 passed en13.37 s. Final: 5 passed en12.13 s.
- KEEP (5): selector/lista solo empresa permitida; filtro explícito extranjero recibe403; administrador ve las dos compañías; lector ve comprobante de cierre y su link por ID, no el ejercicio fiscal ni asiento ordinario; administrador ve ambos cierres sin asiento ordinario. Se verifican fecha e importe de la fila.
- Recalculo independiente: el único detalle de la factura de cierre del escenario es débito de125.00; `ComprobanteContable.total` muestra la suma de débitos positivos, por ello la lista debe mostrar125.00 NIO en 2026-12-31. No se afirma el balance del asiento ni se usan datos que pretendan ser comprobante balanceado.
- Calidad: Black, mypy, Ruff, Flake8 y pydocstyle pasan. Pylint9.45/10 informa cinco `W0621` por nombres pytest fixture estándar. La descripción del módulo se ajustó para no afirmar paginación, que el archivo no ejercita (solo crea dos cierres).


### Revisión individual: `tests/test_fiscal_year_duration.py`

- Módulo: R2R, rangos de año fiscal, límite de doce períodos, años cortos y creación de períodos contables (#1954).
- Dependencias: generación pura de rangos y rutas/setup reales sobre SQLite; algunos tests usan `app` estándar con fixtures de datos. Nombres únicos por UUID; las limpiezas defensivas eliminan únicamente años creados por su caso. No hay mocks ni dependencia del orden.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_fiscal_year_duration.py -q` — 11 passed en11.65 s. Final después de refactor/format: 10 passed en13.73 s.
- KEEP (9 casos): rangos completos de tres/seis meses (2); rechazo de más de doce meses; el setup y formulario no persisten rangos largos; formulario permite tres/seis meses (2); setup persiste los tres períodos exactos y un año homónimo ajeno no se reutiliza ni muta. REFACTOR (1): los doce períodos anclados en 2025-01-31 ahora también deben ser contiguos. REMOVE (1): test que probaba la función auxiliar de limpieza de esta misma suite, sin contrato de producto.
- Cálculo independiente: `2025-01-31` + aniversario de 12 meses = `2026-01-31`, por lo que el último día admitido es `2026-01-30`; las 12 fechas generadas deben ser contiguas, primer rango `2025-01-31`–`2025-02-27` y último `2025-12-31`–`2026-01-30`. La fecha `2026-01-31` ya excede el máximo. Rango `2025-01-01`–`2026-06-30` abarca18 meses y debe rechazarse. Setup de año corto enero-marzo genera límites de meses calendario exactos.
- Calidad: Black, mypy, Ruff, Flake8, pydocstyle y Pylint10/10 pasan. Black ajustó la línea de continuidad y quitó el whitespace EOF heredado. Sin cambios al producto.


### Revisión individual: `tests/test_fiscal_year_period_validation.py`

- Módulo: R2R, validación de posting y numeración en períodos/años cerrados: operaciones normales, cierre operativo y cierre fiscal anual (#1024).
- Dependencias: servicio `validate_accounting_period` y asignación de identificador de diario; fixture crea app SQLite aislada con FY cerrado2025, FY abierto2026 y tres períodos contiguos. La serie se crea por bootstrap si falta. No hay mocks ni fechas del sistema.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_fiscal_year_period_validation.py -q` — 6 passed en9.74 s. Final: 6 passed en12.37 s.
- KEEP (4): año fiscal cerrado rechaza documento normal; `allow_closing=True` no evade el cierre anual; la bandera exclusiva de cierre fiscal permite validar la fecha cerrada; un período cerrado admite cierre operativo mientras el ejercicio siga abierto y el flag operativo no evade un año sellado. REFACTOR (2): test de cierre fiscal conserva la observación funcional de identificador generado; prueba de documento manual tiene control positivo que numera un manual en año abierto, después confirma que fecha equivalente del ejercicio cerrado no recibe número. Fixture y nombres se hicieron ASCII/independientes del año actual para lint y determinismo.
- Recalculo/calendario independiente: ejercicio cerrado 2025-01-01–2025-12-31; ejercicio abierto 2026-01-01–2026-12-31. La fecha 2026-06-15 está dentro del período cerrado 10–20 de junio y el 2025-12-15 pertenece solo al año cerrado. No hay montos contables en estos casos.
- Calidad: Black, mypy, Ruff, Flake8, pydocstyle y Pylint10/10 pasan. Para la convención de pytest se desactiva solo el aviso Pylint `redefined-outer-name`; los nombres funcionales y fixtures quedan ASCII. Sin cambio a producto.


### Revisión individual: `tests/test_fiscal_year_range_concurrency.py`

- Módulo: R2R, serialización de altas/ediciones concurrentes de años fiscales por compañía (#2356).
- Dependencias: SQLite por archivo `tmp_path`/worker en esta corrida, app Flask real, dos conexiones/hilos, barreras explícitas y transacciones. Las pruebas están marcadas `database`; motores externos se usan únicamente con `CHECK_DATABASE=true`. `sleep(0.5)` mantiene el primer lock/transacción activo para dar oportunidad a la segunda operación de competir, no sustituye una barrera ni oculta una carrera.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_fiscal_year_range_concurrency.py -q` — 4 passed en9.24 s. Final: 4 passed en12.49 s.
- KEEP (2): rangos nuevos inclusivos solapados dejan un solo ejercicio; rangos adyacentes al día siguiente son válidos y persisten ambos. REFACTOR (2): mismo rango en distintas compañías confirma ambos registros exactos; ediciones que se solapan confirman resultado de threads y uno de los dos estados persistidos disjuntos, no solo etiquetas de retorno. El catch de concurrencia ahora se limita a `SQLAlchemyError`/`BrokenBarrierError` para no ocultar fallos inesperados.
- Mutation check: `lock_default_scope` se sustituyó por no-op solo en memoria y se ejecutó la prueba de altas solapadas sin xdist. Ambos rangos se crearon y la aserción falló (esperaba un creado y un rechazado). El archivo productivo no se modificó.
- Recalculo independiente: los rangos inclusivos 2026-01-01–2026-12-31 y 2026-06-01–2027-05-31 comparten fechas; 2026 completo termina el 31-dic y el siguiente inicia el 1-ene-2027, sin día común. Las propuestas de edición enero–abril y marzo–junio se solapan entre marzo y abril. No hay importes financieros.
- Calidad: Black, mypy, Ruff, Flake8, pydocstyle y Pylint10/10 pasan. El test mantiene paralelismo y aislamiento local con `tmp_path`; no hay filas compartidas entre workers.


### Revisión individual: `tests/test_fiscal_year_reversed_range.py`

- Módulo: R2R, validación de creación/edición de ejercicios fiscales con rangos invertidos o inclusivamente solapados (#1974).
- Dependencias: POST reales de CRUD con app/client autenticado y SQLite por worker; las pruebas consultan las fechas persistidas. El UUID hace únicos los nombres temporales. No mocks.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_fiscal_year_reversed_range.py -q` — 5 passed en10.55 s. Final: 5 passed en14.22 s.
- KEEP (3): ejercicio con cierre financiero conserva las fechas históricas; creación con un rango 2040 solapado se rechaza mientras el ejercicio consecutivo 2041 sí se guarda; edición que intenta cruzar al día inicial del ejercicio siguiente mantiene las fechas anteriores. REFACTOR (2): creación y edición de rango invertido conservan las assertions de rechazo/persistencia, usan identidad única y eliminan por `finally` los registros de prueba aunque falle una assertion, sin residuos para pruebas posteriores.
- Validación independiente: rango invertido `2026-12-31`–`2026-01-01` es inválido. Solapamiento de alta: 2040-07-01–2041-06-30 cruza 2040-01-01–2040-12-31; adyacencia 2041-01-01 empieza al día siguiente. Edición: nuevo fin2042-12-31 coincide con el inicio inclusivo del próximo año y debe rechazarse, conservando el fin2042-12-30.
- Calidad: Black, mypy, Ruff, Flake8, pydocstyle y Pylint10/10 pasan. Se marca solo `redefined-outer-name` como no aplicable a argumentos-fixture de pytest; `entorno_contable` se consume explícitamente por setup en los dos casos iniciales.


### Revisión individual: `tests/test_flow_evidence_append_only.py`

- Módulo: Document Flow / S2P / O2C; inmutabilidad de relaciones y resultados de conciliación, más transiciones autorizadas de caches, reservas y vínculo factura-entrega (#923; el cache contract se contrasta con #2438).
- Dependencias: app SQLite en memoria aislada por caso; ORM SQLAlchemy real, `INTERNAL_CONTROLS_ENFORCE=True`, datos semilla de PO/recepción/factura, SO/entrega/factura y relaciones activas. Sin mocks. Fixture `flow_app` retira sesión y dispone el engine al terminar.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_flow_evidence_append_only.py -q` — 40 passed en20.44 s. Final: 40 passed en22.88 s. Relacionados: archivo + `tests/test_structural_integrity_guards.py` — 130 passed en44.83 s.
- KEEP (36 casos parametrizados): matriz ORM/Core/SQL textual × UPDATE/DELETE × `DocumentRelation`/`PurchaseReconciliation`/`PurchaseReconciliationItem` × Desktop/Cloud; cada rechazo revierte transacción y vuelve a leer las cifras originales.
- REFACTOR (4 casos parametrizados): dos perfiles confirman que se actualizan caches derivados de fuentes activas y que un cambio de cantidad de evidencia se rechaza sin alterar ni cantidades ni caches; dos perfiles confirman transición permitida de reserva y vínculo activo de entrega, y luego rechazo persistente de quitar dicho vínculo. No hubo MERGE/REMOVE/REPLACE/ADD.
- Cálculo independiente: cantidades de PO/SO=5 unidades × tarifa NIO10 = importe50. La relación de recepción/entrega activa es2; por tanto `received_qty`/`delivered_qty` cacheado=2, y las relaciones de factura activas dan caches billed=5 (compras) y1 (ventas). Para reconciliación 2-way la semántica documentada en el constructor del servicio define `received_qty` como la cantidad ordenada, así que el valor5 no contradice la recepción parcial; `matched_qty=5`, `matched_amount=50` es 5 × tarifa10. Las igualdades usan Decimal. La expectativa compara con documentos y relaciones sembradas, no llama al cálculo de cache para construir el esperado.
- Mutation: la matriz de escritura directa comprueba que los tres canales de persistencia no eluden la protección de evidencia y que el rollback deja cifras originales. No se aplicó una mutación temporal adicional al listener global.
- Aislamiento: app y base SQLite únicas por caso; nombres de documento e ítem llevan UUID; teardown de sesión/engine; ejecución con xdist completada tanto en línea base como después.
- Calidad: Black, mypy, Ruff, Flake8, pydocstyle y Pylint10/10 pasan. Las desactivaciones Pylint están limitadas al archivo y documentan las convenciones de inyección/parametrización de fixtures pytest y la construcción realista de la semilla.
- Commit: `c257d6ad` (`test: audit append-only flow evidence`).


### Revisión individual: `tests/test_flow_evidence_postgresql_runtime_role.py`

- Módulo: Cloud/PostgreSQL; permisos efectivos del rol runtime sobre las seis tablas de evidencia append-only.
- Dependencias: dos URLs PostgreSQL configuradas por entorno, base aislada con prefijo `cacao_test_`, una identidad owner para introspección y una identidad runtime para probar SQL real. No usa mocks ni SQLite para simular privilegios PostgreSQL.
- Línea base/validación: `.venv/bin/python -m pytest -n auto tests/test_flow_evidence_postgresql_runtime_role.py -q` — 1 skipped en7.94 s porque no se configuraron las URLs. La ejecución de privilegios reales está pendiente de entorno PostgreSQL con ambos roles; no se declara validada funcionalmente contra PostgreSQL.
- KEEP (1): prueba sobre las seis tablas exige identidad distinta del owner, no superuser, ausencia de membresía del owner, ausencia de `CREATE` en schema, lectura/inserción permitidas, UPDATE/DELETE/TRUNCATE denegados con SQLSTATE42501 y UPDATE de `status` permitido. Los probes usan `WHERE FALSE`/SAVEPOINT para no alterar filas y distinguir permiso denegado de otros fallos SQL.
- Contrato contrastado: coincide con `docs/cloud/internal-controls.md`: rol runtime separado del owner, GRANT de lectura/inserción, UPDATE solo para `status`, y sin borrar o truncar. La restricción de prefijo y misma base impide ejecutar accidentalmente sobre una base no aislada.
- Cálculos: no aplica; prueba de privilegios/persistencia.
- Calidad: Black, mypy, Ruff, Flake8, Pylint10/10 y pydocstyle pasan.
- Resultado: auditado estáticamente; ejecución real aplazada por entorno ausente según la política de Tier1. No se modificó la prueba y no se creó commit vacío.


### Revisión individual: `tests/test_form_line_indexes.py`

- Módulo: formularios de líneas para validadores de compras/ventas e inventario.
- Dependencias: parser puro `form_line_indexes` y `form_line_items`; un escenario usa `request.form` real de Flask/Werkzeug, y otro usa un `Mapping` explícito. No toca base de datos ni tiene efectos globales.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_form_line_indexes.py -q` — 3 passed en10.13 s. Validación posterior: mismo comando — 3 passed en10.69 s.
- KEEP (2): índice `0` vacío no trunca filas `1`/`2`, y el alias numérico `01` no duplica índice1 en un formulario real; cuando la familia no aparece, no se inventan filas desde campos ajenos. REFACTOR (1): el caso explícito ahora verifica solo la salida de `form_line_items` en Mapping con hueco/valor vacío/alias, en vez de afirmar también el helper de índices interno.
- Contrato: suffixes numéricos producen índices únicos ordenados; filas vacías no pasan como líneas de negocio; huecos no interrumpen filas posteriores. No verifica cálculos contables ni montos.
- Aislamiento: cada request context es local; sin estado compartido, orden ni filesystem.
- Linters: Black, mypy, Ruff, Flake8, Pylint10/10 y pydocstyle pasan.
- Commit de prueba: `a4330eeb` (`test: audit sparse form line parsing`); registro actualizado en `02174fc9`.


### Revisión individual: `tests/test_generated_identifier_scope.py`

- Módulo: generación de folios comerciales e identificadores internos, incluyendo exclusión concurrente.
- Dependencias: `generate_identifier` con SQLite real por archivo temporal (`tmp_path`); ORM, restricciones y dos hilos con `Barrier`. Fixtures `folios` crean compañías A/B, series/secencias y destruyen la sesión/engine. No mocks.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_generated_identifier_scope.py -q` — 6 passed en10.07 s. Final: 6 passed en12.17 s.
- KEEP (6): coincidencia de folio entre compañías; rechazo de mismo folio para misma compañía y tipo aunque la serie cambie; mismo folio permitido en otro tipo documental; claves internas `company=None` globalmente únicas; ambas compañías generan el mismo folio concurrentemente y quedan persistidas; fallback de unicidad global sigue rechazando duplicados cuando falta el índice parcial.
- Contrato y cálculos: `INV-` + primer contador (valor0 + incremento1, padding5) = `INV-00001`. La restricción comercial equivale a `(company, entity_type, full_identifier)`; la global equivale a `full_identifier` para `company IS NULL`. Cada caso vuelve a consultar filas persistidas. No hay cálculo financiero.
- Evaluación de backend: el caso que elimina el índice parcial verifica el fallback de servicio útil para backends que no soportan el índice condicional, pero lo ejecuta sobre SQLite; no se presenta como validación real de MySQL. La carrera verificada permite el mismo folio entre compañías en SQLite con archivos aislados; PostgreSQL/MySQL dependen de sus propios checks de CI.
- Aislamiento: archivos por prueba/worker, nombres acotados y sesiones retiradas; concurrencia sincronizada con `Barrier`, sin sleeps ni orden compartido.
- Calidad: Black, mypy, Ruff, Flake8, Pylint10/10 y pydocstyle pasan. Renombrada variable local con tilde; supresión Pylint solo para inyección de fixture pytest.
- Commit: `cf98459e` (`test: audit generated identifier scope`).


### Revisión individual: `tests/test_gl_bank_candidate_lock_concurrency.py`

- Módulo: CTM/R2R; serialización de altas GL que compiten con conciliación automática bancaria (#2306).
- Dependencias: PostgreSQL real y base desechable creada/desechada mediante helpers compartidos con `test_purchase_receipt_return_cancel_postgresql`; seed de cuentas/libro, locks transaccionales y worker concurrente. No mocks. En PostgreSQL el archivo se puede ejecutar con `CHECK_DATABASE=true` y `CACAO_DATABASE_URL` del contenedor de pruebas.
- Línea base: pytest local con SQLite — 1 skipped por `pytestmark=database`. Se proporcionó conexión al PostgreSQL del stack: antes de editar, 1 passed en18.06 s; el resultado era falso positivo porque se capturaba cualquier excepción en worker.
- Auditoría: REFACTOR (1). Se quitó `sleep(0.5)` y ahora un evento SQLAlchemy señaliza que el worker llegó al SQL de lock; mientras la transacción principal sostiene el lock, `finished` debe seguir sin activarse. Se propagan errores del worker vía `Future.result()`. Un intento reveló que la propia fixture omitía el `posting_date` obligatorio de `GLEntry`; se fijó `2026-05-15`. Tras liberar el lock, la prueba consulta el ledger y verifica las dos cuentas y débitos/créditos exactos de1.
- Validación: con PostgreSQL real, la prueba corregida pasó (1 passed en18.98 s). Un ciclo intermedio falló correctamente por `NotNullViolation` en datos incompletos, sin cambios al producto. Black, mypy, Ruff, Flake8, Pylint10/10 y pydocstyle pasan.
- Contabilidad independiente: asiento de dos líneas, cuenta de banco débito1 y cuenta de ingreso crédito1, total debe=haber=1; NIO/moneda no forma parte del importe afirmado. Esto valida tanto éxito de posteo como bloqueo concurrente.
- Aislamiento: lock se sincroniza con `Event`, worker con `Future`, espera limitada; evento engine se retira en `finally`; base PostgreSQL de prueba se elimina vía `_drop`. No sleep ni shared database entre ejecuciones.
- Mutation: no se aplicó mutación de lock tras fortalecer señal del intento SQL.
- Commit: `75f0bc5c` (`test: verify bank candidate lock waiting`; Refs: 2306).


### Revisión individual: `tests/test_gl_interperiod_reversal_scope.py`

- Módulo: R2R; alcance GL de anulaciones intraperíodo, reversas interperíodo, cortes históricos y su efecto en presupuesto/reportes.
- Dependencias: `entorno_contable`/`entorno_contable_aislado`, SQLite real, libro/cuentas/períodos, partidas GL debitadas y acreditadas, transición de anulación y API pública de reportes financieros y presupuesto.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_gl_interperiod_reversal_scope.py -q` — 4 passed en12.05 s. Final: 4 passed en10.32 s. Relacionados (`test_analytics_reversal_scope.py`, `test_bank_reconciliation_interperiod_reversal_1502.py`, `test_cash_forecast_interperiod_reversals.py`): 9 passed en16.42 s.
- REFACTOR (4): (1) el corte conserva original y reversa interperíodo, excluye par de cancelación intraperíodo y confirma gasto real `-10` mediante el reporte público presupuesto-real; (2) un par inválido cuya reversa precede al origen no revive abril ni altera el detalle público; (3) el corte por fecha conserva el costo10 antes de la transición y lo lleva a0 después usando gross margin público; se retiraron assertions de SQL helper privado de analytics, budget y conciliación; (4) detalle GL, estado de resultados y balanza confirman saldo de apertura15, crédito10 y diferencia cero en cada período. No hubo MERGE/REMOVE/REPLACE/ADD.
- Cálculo independiente y corrección de expectativa/datos: la reversa de un gasto original de10 debe acreditar gasto10 y debitar banco10; gasto de noviembre =0−10=−10, no +10. El presupuesto aprobado100 queda con actual−10. En mayo el gasto es5 activo +10 original interperíodo vigente =15; la anulación intraperíodo de7 aporta0; en junio se acredita10, por lo que resultado del mes es−10 y saldo acumulado5. Los movimientos banco compensatorios dejan débito=crédito por período, `difference=0`. Para el corte histórico, Dr COGS10 y Cr banco10 antes del evento, y reversos contrarios en la fecha del evento: COGS10 antes,0 después. La pareja adelantada de10 queda excluida tanto en gasto como banco.
- Justificación del retiro de assertions: se removieron llamadas a funciones privadas de bank eligibility, acumulador analytics, query builder budget y sumador de reconciliación; los contratos de gasto/reporte permanecen comprobados a través de reportes públicos, mientras las pruebas específicas de conciliación bancaria ya verifican la elegibilidad mediante `find_bank_reconciliation_candidates`. No se conserva cobertura artificial para líneas internas.
- Aislamiento: datos contables y períodos por fixture por caso/worker; IDs temporales únicos para centro y presupuesto; el ledger íntegro queda equilibrado; sin filesystem, sleeps ni orden.
- Calidad: Black, mypy, Ruff, Flake8, Pylint10/10 y pydocstyle pasan. No hubo mutation testing adicional.
- Commit: `f6c00f57` (`test: audit interperiod reversal reporting`).


### Revisión individual: `tests/test_gl_legacy_removed.py`

- Módulo: R2R, superficie de comprobantes manuales; cubre el retiro de rutas GL sin contrato operativo y la ruta HTTP canónica de comprobantes.
- Dependencias: fixture local `contabilidad_admin` con SQLite en memoria para login y acceso, además de `app`, `entorno_contable` y `authenticated_client` para crear/postear un comprobante contra el ledger; consultas de lectura verifican estado y líneas GL persistidas.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_gl_legacy_removed.py -q` — 5 passed, 4 advertencias JWT por clave de prueba corta, en13.57 s. Resultado final tras refactor: 4 passed, 3 advertencias iguales, en16.50 s.
- KEEP (2): rutas legacy `/accounting/gl/list` y `/accounting/gl/new` devuelven 404 tras login; preservan el contrato de que no se ofrece una pantalla GL manual muerta. El caso end-to-end crea el comprobante vía POST, persiste en borrador, lo somete y confirma estado `submitted`, dos líneas y publicación en el libro primario.
- REFACTOR (2): la disponibilidad del formulario nuevo dejó de limitarse al código HTTP: verifica el formulario y su campo `journal_payload`. El GET del listado se integró al escenario de posteo, donde verifica que la referencia del comprobante recién publicado está visible. Se quitó la parametrización redundante de dos checks HTTP 200; se eliminó 1 caso neto.
- Cálculos: el asiento de NIO100 tiene débito100 a cuenta1101 y crédito100 a cuenta4101; debe=haber=100. La prueba verifica el payload y las líneas creadas/publicadas, sin inferir el resultado desde el servicio. No aplica cálculo fiscal ni conversión de moneda (moneda origen/destino NIO y tasa1).
- Aislamiento: la prueba del flujo canónico usa el app/DB de test y una referencia con UUID; la fixture SQLite local elimina sesión y dispone el engine en teardown. No depende del orden ni de datos creados por otros tests.
- Mutation: no se ejecutó mutación deliberada. Las assertions funcionales fallarían si el formulario pierde el campo de envío, el listado omite el documento, el posteo no cambia estado, o faltan/son mal asignadas las líneas GL.
- Calidad: Black, mypy, Ruff, Flake8, Pylint10/10 y pydocstyle pasan. Pylint documenta la inyección pytest `redefined-outer-name`; fixture de inicialización declarada mediante `usefixtures`.
- Commit: `382d13f3` (`test: strengthen manual journal route contract`).


### Revisión individual: `tests/test_heroku_buildpack_contract.py`

- Módulo: despliegue Cloud; contratos externos del Procfile, Aptfile, manifiesto Heroku, requisitos del buildpack y hook de compilación.
- Dependencias: configuración pública versionada y ejecución del `bin/post_compile` real en `tmp_path`; `pip` se sustituye únicamente por un stub que registra argumentos o falla con código7, mientras `python` es el del mismo venv que pytest. Los `.po` reales se copian al área temporal para compilar sin alterar el checkout.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_heroku_buildpack_contract.py -q` — 8 passed en11.81 s. Final: 9 passed en10.78 s. Grupo con `tests/test_deploy_postgres_driver.py`: 11 passed en14.10 s.
- KEEP (6): proceso web/release; versión declarada compatible; dependencias del sistema requeridas por PDF/MIME/PostgreSQL; orden y variables requeridas en app.json; inclusión de dependencias base y Cloud en `requirements.txt`; exclusión de `uv.lock` del slug. Estos archivos son interfaces de despliegue consumidas por buildpacks/Heroku, no detalles privados del Python backend. Configuraciones JSON y TOML se interpretan con parsers.
- REFACTOR (2): `post_compile` ya no se valida buscando cadenas en su código: se ejecuta, registra `pip install --no-cache-dir --no-input .` y verifica los `.mo` compilados a partir de catálogos reales. El contrato de fail-fast se prueba haciendo fallar `pip` y confirmando que el build devuelve el error y no intenta compilar. El TOML de `pyproject.toml` se valida semánticamente con `tomllib`, sin comparación de texto fuente.
- ADD (1): caso independiente de fallo de instalación para proteger que un slug no continúe con dependencias incompletas.
- Cálculos: no hay importes contables. La cobertura de dependencias confirma que los requisitos base son subconjunto del paquete Cloud; los extras declarados son psycopg, PyMySQL, Flask-Limiter, flask-caching y redis.
- Aislamiento/xdist: stubs, logs y directorio de traducciones son exclusivos por `tmp_path`/worker; no instala dependencias ni escribe en el repositorio. El intérprete de Python se fija al ejecutable de pytest.
- Mutation: el fallo controlado del stub `pip` ejercita directamente la rama fail-fast. No se modificó el hook ni código de producto.
- Calidad: Black, mypy, Ruff, Flake8, Pylint10/10 y pydocstyle pasan.
- Commit: `10830758` (`test: exercise Heroku post compile hook`).


### Revisión individual: `tests/test_hierarchy_attribute_refresh.py`

- Módulo: R2R; cálculo persistido de `level`/`path` para jerarquías de unidades y proyectos (#2188/#1578).
- Dependencias: SQLite de fixture `app` + `entorno_contable`, modelos Unit/Project y helper compartido de propagación. La fila UUID evita colisiones; la base/sesión vive en fixture por test.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_hierarchy_attribute_refresh.py -q` — 3 passed en16.76 s. Final — 3 passed en23.72 s.
- REFACTOR (3): el caso de propagación ya no inspecciona atributo privado SQLAlchemy `_for_update_arg`: carga antes `raiz.children` vacío, agrega un hijo después y verifica nivel1/ruta `Raíz / Hijo`, demostrando que la propagación observa al hijo pese a colección ORM obsoleta. Los casos parametrizados de Unit y Project conservan profundidad1050 (sobre el límite usual de recursión de Python), nivel1049 y ahora comparan toda la ruta contra el join independiente `N0 / ... / N1049`, no solo el sufijo.
- Contrato: tras modificación de jerarquía, todos los descendientes reflejan nivel y ruta completa correctos; la implementación iterativa no falla por profundidad. La regresión multitransacción PostgreSQL/MySQL permanece además en `test_r2r_unit_hierarchy_concurrency.py`; no se alteró ni se afirmó ejecutar ese backend en esta validación.
- Cálculos: no aplica monetariamente; `level` esperado es profundidad desde cero (1050 nodos → último nivel1049) y `path` concatena cada nombre ancestral exactamente una vez.
- Mutation: no se introdujo mutación deliberada. La caché ORM previa permitiría detectar restaurar el recorrido mediante la colección almacenada; ruta exacta detecta omisiones, duplicados y nombres incorrectos, y profundidad detecta restauración de recursión.
- Calidad: Black, mypy, Ruff, Flake8, Pylint10/10 y pydocstyle pasan.
- Commit: `d424c560` (`test: audit hierarchy refresh behavior`; Refs: #2188).


### Revisión individual: `tests/test_home_company_periods_scope.py`

- Módulo: Cloud/RBAC; aislamiento de datos de período en serialización inicial del dashboard (#1558) y acceso administrativo por compañía explícita (#1828).
- Dependencias: app Flask y SQLite en memoria independientes, `AccountingPeriod`/`FiscalYear`, roles y grants `UserCompanyAccess`, cliente autenticado de test. Los códigos y IDs llevan UUID; teardown remueve sesión y dispone engine.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_home_company_periods_scope.py -q` — 2 passed en10.78 s. Final: 2 passed en10.45 s.
- REFACTOR (2): se conserva lector no administrador y administrador, pero el período de beta ahora tiene fechas únicas de junio. El HTML inicial del lector alpha comprueba presencia de ID y fechas de su compañía y ausencia del ID, nombre y fechas de beta. La prueba administrativa confirma que ID, nombre y fechas de ambos períodos autorizados aparecen. No se omitieron compañías silenciosamente ni se simula el filtro de JavaScript: se inspecciona la respuesta inicial enviada por el servidor.
- Cálculos: no hay montos contables. Fechas usadas: alpha 2026-05-01…2026-05-31, beta 2026-06-01…2026-06-30, dentro de sus ejercicios 2026.
- Aislamiento/xdist: DB por app en memoria y sufijo UUID; sesiones retiradas y engine dispuesto en teardown. No hay estado global ni dependencia del orden.
- Mutation: no se ejecutó mutación deliberada; omitir el filtro de `authorized_codes` filtraría el ID/nombre/fechas beta y haría fallar la respuesta del lector.
- Calidad: Black, mypy, Ruff, Flake8, Pylint10/10 y pydocstyle pasan.
- Commit: `14f5f820` (`test: strengthen home period isolation`; Refs: #1558, #1828).


### Revisión individual: `tests/test_i2f_uom_editing.py`

- Módulo: I2F; catálogo y conversión de UOM de movimientos, conservación de borradores editados/rechazados y dimensiones de conciliación.
- Dependencias: fixture app SQLite aislada por worker con restauración autouse entre pruebas; modelos Item/UOM/StockEntry; formulario JS real `transaction-form.js` ejecutado en Node con decimal.js; validadores de compañía/dimensiones simulados solo en el escenario de conversión para aislar formulario del acceso; renderers de edición y wrapper de rollback.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_i2f_uom_editing.py -q` — 8 passed en11.33 s. Final — 8 passed en13.82 s.
- KEEP (3): render normal conserva valores enviados ante rechazo; error de dominio simulado después de mutar header revierte el valor persistido y devuelve el control para re-render; edición ordinaria conserva campos de cabecera ajenos al formulario.
- REFACTOR (5): (1) el catálogo afirma UOM permitidas como conjunto y factores `Decimal`, sin orden de consulta/escala textual ni multiplicar un factor obtenido del mismo resultado; (2) el test JS utiliza valores iniciales decimales como strings, explica la derivación y tiene timeout; (3) el render de conciliación fallida comprueba artículo, UOM, almacén, cantidades, tarifas y valores de stock; (4) el contrato #1834 confirma `remarks` tras commit y lectura persistida nueva; (5) al rechazar cuenta de ajuste de otra compañía se conservan en conjunto cuenta y las tres dimensiones válidas previas. No hubo MERGE/REMOVE/REPLACE/ADD.
- Cálculos independientes: 2 cajas × 12 unidades/caja = 24 EA; 2 × NIO5/caja = NIO10; tasa en EA = 10/24 = 0,416666…; el formulario la presenta a 9 decimales como0,416666667. El roundtrip produce tasa decimal finita5,000000004 por esa presentación, pero conserva importe10. La columna `basic_rate` guarda cuatro decimales (0,4167); multiplicar esa tasa aislada por24 da10,0008. El importe extendido es el valor contractual y el posteo lo usa para derivar tasa de valoración `amount / qty_in_base_uom`, así que 10/24 vuelve a representar exactamente el total10 antes del redondeo aplicable al libro. Conciliación de ejemplo: existencia actual10 × tasa2 =20; contada8 ×2=16; diferencia física−2 y valor−4. Sin impuestos ni conversión de moneda.
- Evaluación de contratos: hallazgo de #1902 exige conservar cantidad física y valor de línea al cambiar UOM; comentarios QA confirman la cantidad base y el importe son autoritativos ante la escala acotada de la tarifa unitaria. El test sigue ejercitando Node real para el cálculo visible y vuelve a persistir la línea en el servicio. No se modificó código de producto.
- Aislamiento/xdist: los códigos UOM/ítem y dimensiones llevan UUID; `tmp` no se comparte; base SQLite es restaurada al snapshot antes y después de cada caso. El proceso Node lee un archivo inmutable, no escribe archivos y tiene límite de 30 s. Limpieza por rollback o restauración autouse.
- Mutation: no se aplicó mutación deliberada. Las assertions fallan si se pierde el factor, se multiplica el importe al cambiar UOM, se descarta contenido posteado o se acepta referencia de cuenta de otra compañía.
- Calidad: Black, mypy, Ruff, Flake8, Pylint10/10 y pydocstyle pasan.
- Commit: `78a42f65` (`test: audit inventory UOM edit contracts`; Refs: #1902, #1834, #1512).


### Revisión individual: `tests/test_import_account_hierarchy_concurrency.py`

- Módulo: Importación de catálogo / R2R, serialización entre la persistencia de cuentas importadas y la degradación de su padre (#1063/#2139).
- Dependencias: `pytest.mark.database`; `ChartOfAccountsAdapter.persist_document`, `lock_default_scope`, dos transacciones y `ThreadPoolExecutor`; SQLite usa DB file exclusiva en `tmp_path`, y el job con `CHECK_DATABASE` puede usar su backend dedicado. Cuenta, compañía, código fiscal y moneda llevan datos únicos. Se borran cuenta/compañía/moneda del escenario al cerrar y se dispone el engine.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_import_account_hierarchy_concurrency.py -q` — 1 passed en11.10 s. Final — 1 passed en13.19 s. Relacionados `test_import_chart_account_parent.py` y `test_import_chart_accounts_domains.py`: 17 passed en12.71 s.
- REFACTOR (1): el evento anterior `started` se emitía antes de entrar al adaptador, pudiendo confundir una demora de scheduler con espera por lock. Ahora se instala `before_cursor_execute` solo después de que la transacción de degradación sostiene el bloqueo y la señal se emite al ejecutar la sentencia de adquisición (`BEGIN IMMEDIATE` en SQLite o INSERT en `default_scope_lock` en PostgreSQL/MySQL). El `Future` debe continuar pendiente durante la transacción; después del commit, la importación devuelve rechazo de dominio y la consulta confirma que la hija no persistió y el padre sí quedó degradado. El `TimeoutError` se renombra y las excepciones Pylint para escenario de dos workers quedan acotadas a la función.
- Contrato: el importador vuelve a validar un padre bajo serialización en el punto de escritura; si el padre se degrada a no-grupo mientras la importación espera, el hijo no puede persistirse. El test no se basa en orden de workers ni en una señal emitida antes de la operación protegida.
- Cálculos: no aplica; no hay importes. La moneda se crea solo para cumplir FK de la compañía y no participa en la regla de jerarquía.
- Aislamiento/xdist: SQLite crea un archivo por `tmp_path`; los códigos y el nombre de moneda son únicos para motores externos; los datos de negocio se limpian al final. Event listener engine se instala después del primer lock y se retira en `finally`; worker exceptions se propagan por `Future.result()`. No se corrió el backend externo en esta auditoría; el historial del commit `454d579b` registra la corrida PostgreSQL17.12 previa (1 passed/49.08 s), no equivalente a validar esta revisión contra ese backend.
- Mutation: no se aplicó una mutación deliberada; al retirar la adquisición de lock, el hook no observaría la sentencia requerida y el test fallaría sin que la espera dependa de un worker que aún no inició.
- Calidad: Black, mypy, Ruff, Flake8, Pylint10/10 y pydocstyle pasan.
- Commit: `174d990e` (`test: prove imported parent lock wait`; Refs: #2139 #1063).


### Revisión individual: `tests/test_import_bank_period_end_date_1472.py`

- Módulo: importación de extractos bancarios/CTM; interpretación de fecha de contabilización en límites inclusivos del período abierto y rechazo de períodos cerrados (#1472).
- Dependencias: `BankStatementAdapter.build_document/validate_document`, `is_period_open`, Flask y SQLite en memoria por fixture; compañía, cuenta bancaria y período se crean dentro de la fixture y el engine se dispone al terminar.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_import_bank_period_end_date_1472.py -q` — 7 passed en 11.33 s. Final: mismo comando, 7 passed en 16.90 s.
- REFACTOR (6 ejemplos parametrizados): los escenarios de inicio y fin abiertos ahora exigen lista completa de errores vacía; antes solo comprobaban ausencia de un mensaje de período y podían pasar con otro error. El caso cerrado conserva `is_period_open(...) is False` y también verifica que el adapter de importación reporta el rechazo del período.
- KEEP (1): la prueba del helper cubre directamente `date`, `datetime` y fuera de rango el 1-nov; los casos de adapter, en cambio, protegen el contrato observable de importación y las distintas representaciones recibidas de fechas.
- Cálculo independiente: el período es 2026-10-01…2026-10-31; sus dos extremos son inclusivos. 2026-11-01 queda fuera. No hay cantidades ni importes a recalcular.
- Aislamiento/xdist: base SQLite en memoria de la fixture, sufijo UUID en datos únicos y limpieza de sesión/engine; no comparte archivos ni estado mutable entre workers.
- Mutation: no ejecutada. La assertion `not errores` detecta validaciones ajenas al período; verificar el rechazo a través del adapter detecta que se omita el guard operativo. No se modificó código productivo.
- Calidad: Black (127), mypy, Ruff, Flake8, Pylint10/10 y pydocstyle pasan.
- Commit: `0d206011` (`test: refuerza límites de importación bancaria`; Refs: #1472).


### Revisión individual: `tests/test_import_batch_resumable_checkpoints_1062.py`

- Módulo: importación de datos maestros; recuperación tras interrupción en checkpoint durable y protección de evidencia ante cambio de fuente (#1062).
- Dependencias: `ImportService` real, lector CSV, adapter Customer, modelos de lote/checkpoint/error y `recover_crashed_batches`; fixture `app`, archivo bajo `tmp_path` y cliente autenticado para inspeccionar el estado del lote. La interrupción controlada ocurre después del commit documental y antes de registrar el progreso del lote.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_import_batch_resumable_checkpoints_1062.py -q` — 2 passed en 10.05 s. Final: 2 passed en 11.17 s.
- REFACTOR (2): (1) la recuperación ahora afirma exactamente dos referencias documentales únicas, una fila por documento, el mismo fingerprint y un solo registro para el documento ya confirmado; se elimina la consulta ORM legacy `Query.get` del test. (2) la prueba de archivo cambiado antes agregaba dos celdas bajo un solo encabezado, así que podía terminar en rechazo estructural sin ejecutar el control de fingerprint. Ahora agrega una fila de una sola celda, conserva la estructura y exige `SYSTEM_ERROR` con diagnóstico de archivo/documentos cambiados. También confirma que el checkpoint previo no cambia, que `replace_source` no sustituye filename/formato/path y que el nuevo tercero no se importa.
- Contrato/cálculos: retomar el archivo original salta evidencia ya confirmada y completa solo el documento pendiente; el contador final y checkpoints son exactamente 2, y el cliente inicial aparece una sola vez. Para fuente alterada, la validación debe fallar por huella/conjunto documental y no permitir que la fuente nueva reemplace la evidencia. No hay cálculos monetarios.
- Aislamiento/xdist: sufijo UUID en nombres, CSV exclusivo por `tmp_path`, fixture `app` y cliente de test por invocación; no hay estado global ni dependencia del orden. Los dos casos pasan con `-n auto`.
- Mutation: no ejecutada sobre el producto. La corrección elimina el falso positivo estructural y las nuevas assertions distinguen el fallo específico de fingerprint, la integridad del checkpoint y la no persistencia de datos añadidos.
- Calidad: Black (127), mypy, Ruff, Flake8, Pylint10/10 y pydocstyle pasan. Persiste una advertencia `LegacyAPIWarning` emitida durante la fixture/ruta, no por la consulta de error del test.
- Commit: `35925a9f` (`test: valida reanudación de importaciones`; Refs: #1062).


### Revisión individual: `tests/test_import_batch_revalidation_1393.py`

- Módulo: importaciones/Cloud; lote previamente inválido puede recuperar la validación, reemplazar su archivo y resolver la carrera entre ambas operaciones (#1393).
- Dependencias: ImportService y rutas Flask, SQLite real (incluidas dos apps sobre el mismo archivo para carreras), filesystem `tmp_path`, usuario/rol/grant real. Solo se aísla la detección opcional del MIME externo al probar el upload.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_import_batch_revalidation_1393.py -q` — 5 passed en 11.27 s. Final: este archivo junto a `test_import_form_csrf.py` — 12 passed en 18.39 s (4 casos de este archivo y 8 de CSRF).
- KEEP (3): revalidación de lote con `started_at` residual tras corregir el CSV; carrera donde gana el reemplazo y se valida exclusivamente el archivo nuevo; carrera donde la validación reclama primero y el upload concurrente no sobrescribe el origen ni el error recién producido.
- REFACTOR (1): la ruta de upload prueba mediante GET que un usuario autorizado ve acciones funcionales de reemplazo y validación en los estados 2 y 7; tras POST verifica estado/contadores/fuente nueva y que el error previo sigue como evidencia histórica (`is_current=False`). Se estrechó respuesta esperada a redirect HTTP302. La prueba de source-text que inspeccionaba literales del template quedó MERGE en este comportamiento observable.
- MERGE (1): prueba estructural retirada; el contrato de disponibilidad de las acciones se incorporó al test de ruta/upload real. No se pretende fijar la estructura ni la sintaxis privada de Jinja.
- Contrato de concurrencia: `Event` establece el punto de carrera sin `sleep`: se pausa antes del claim para que el reemplazo gane, y después del claim para que gane la validación. Se comprueban estado, archivo y errores actuales/históricos persistidos; threads tienen límite de 10 s y cleanup en `finally`.
- Cálculos: no hay importes financieros. Las rutas validan filas CSV con encabezado `nombre`; el source señuelo de ambas carreras contiene una fila inválida y el nuevo una válida.
- Aislamiento: bases SQLite dedicadas por `tmp_path` en las carreras y engines separados; DB compartida por fixture app en el test Flask; sufijos UUID para identidad; disposals y sesión removida en `finally`. `pytest -n auto` pasó.
- Mutation: no se aplicó mutación deliberada. Los resultados observables diferencian orden de claim y preservación de errores; eliminar el filtro por estado/claim permitiría el upload que debe rechazarse o cambiaría el resultado de la carrera.
- Calidad: Black (127), mypy, Ruff, Flake8, Pylint10/10 y pydocstyle pasan. `LegacyAPIWarning` se genera en una ruta/fixture preexistente de Flask-SQLAlchemy y no bloquea.
- Commit: `28470590` (`test: valida recuperación de lotes importados`; Refs: #1393).


### Revisión individual: `tests/test_import_batch_started_at_lifecycle.py`

- Módulo: importaciones; lifecycle de `started_at` y estados de lotes al validar, ejecutar y recuperar tras timeout (#1528).
- Dependencias: `ImportService` real, recovery utilitario, lector/adaptador Customer, modelos ImportBatch/ImportBatchError/Party y SQLite `:memory:`/StaticPool privado por fixture; archivos CSV de `tmp_path`.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_import_batch_started_at_lifecycle.py -q` — 4 passed en 10.88 s. Final: archivo junto a `test_import_recovery_missing_started_at.py` y `test_import_batch_resumable_checkpoints_1062.py` — 7 passed en 17.76 s; corrida específica final del archivo — 3 passed en 11.06 s.
- REFACTOR (3): el happy path de validación→ejecución ahora verifica contadores y que el tercero Customer persiste al ejecutar; el caso error→revalidación afirma mensaje de campo requerido, evidencia anterior archivada y que validar no persiste el tercero ni cuenta éxito; el caso vencido hace recovery y revalidación real desde CSV, conservando el error `SYSTEM_TIMEOUT` como histórico. La primera ejecución de los cambios expuso una expectativa errónea (success_rows=1 al validar): el producto correctamente conserva 0 hasta la ejecución. Corregí solo la prueba y la prueba quedó verde.
- REMOVE (1): `test_datos_confirmados_no_aparecen_en_otra_app_aislada` solo certificaba que una función de fábrica crea dos SQLite en memoria separadas; esa infraestructura efímera no es un contrato de negocio ni requiere caso dedicado.
- Contrato/cálculos: validar no persiste transacciones ni incrementa el conteo de éxito; ejecutar un documento Customer sí persiste una Party y completa el lote con una fila. El timeout es cinco horas anterior a recovery y excede el umbral funcional de cuatro horas. No hay cálculos monetarios.
- Aislamiento/xdist: fixture app dedicada, teardown de sesión y engine; nombres de compañía/cliente únicos; CSV exclusivo por `tmp_path`. Tres pruebas auditadas pasan con `pytest -n auto`.
- Mutation: no se ejecutó mutación deliberada. La verificación de persistencia separa validación de ejecución y el retiro de la marca `started_at` se observa en transiciones reales; otros archivos de recovery cubren de manera específica cutoff e idempotencia concurrente.
- Calidad: Black (127), mypy, Ruff, Flake8, Pylint10/10 y pydocstyle pasan. Se desactivó localmente `redefined-outer-name` en las funciones de test porque pytest inyecta explícitamente la fixture propia `isolated_app`.
- Commit: `36ecf20e` (`test: audita ciclo de vida de lotes`; Refs: #1528).


### Revisión individual: `tests/test_import_blank_batch_optional.py`

- Módulo: S2P/I2F, importación de recepciones con lote opcional o lote del maestro existente (#1675).
- Dependencias: `ImportService` y `PurchaseReceiptAdapter` reales mediante CSV; fixture `entorno_contable_aislado` crea proveedor, artículo, UOM y bodega; filas/maestro lote únicos, `tmp_path`, modelos de receipt e ImportBatchError.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_import_blank_batch_optional.py -q` — 3 passed en 13.00 s. Final: este archivo junto a `test_import_expired_batch_receipt.py` — 6 passed en 20.86 s.
- REMOVE (1): la prueba del valor vacío llamaba `_resolve_batch_id` con `"   "`, `""` y `None`; el CSV integrado ya prueba el campo en blanco real y comprueba la línea persistida sin lote.
- REPLACE (1): la llamada directa privada para resolver un número válido se sustituye por una importación completa con un Batch preexistente. El caso compara el ID persistido, y así detecta pérdida del vínculo o asociación a un lote incorrecto.
- REFACTOR/ADD (1 función → 2 casos): la importación existente se parametriza con campo en blanco y lote válido rodeado por espacios. Ambos casos verifican validación, ejecución, documento draft y una sola línea; se comprueba que el caso vacío no produce error de lote. Se añaden assertions numéricas independientemente calculadas para ambos escenarios.
- Cálculo independiente: 2 unidades × precio NIO10 por unidad = NIO20, sin impuesto configurado y con moneda/tasa NIO/1 de fixture; la cabecera y línea quedan en NIO20, y la recepción importada sigue en draft (`docstatus=0`), sin asumir posting al ledger o movimiento de stock.
- Aislamiento/xdist: nombres/refs incluyen UUID corto; CSV separado en `tmp_path`; fixture de entorno restaura DB por prueba; no hay cleanup de Batch manual que pueda violar la integridad referencial. Casos relacionados de vencimiento pasan bajo `pytest -n auto`.
- Mutation: no se ejecutó. Los resultados persistidos detectarían perder normalización del espacio, omitir el vínculo al maestro, crear un batch para campo vacío o alterar la cantidad/tarifa.
- Calidad: Black (127), mypy, Ruff, Flake8, Pylint10/10 y pydocstyle pasan. Sin cambios de código productivo.
- Commit: `3876f495` (`test: valida lotes en recepciones importadas`; Refs: #1675).


### Revisión individual: `tests/test_import_chart_account_parent.py`

- Módulo: R2R/importación de catálogo; validez, normalización, orden y persistencia de jerarquía de cuentas (#1063).
- Dependencias: `ChartOfAccountsAdapter` y `ImportService` reales, modelos Accounts/Entity/ImportBatch/ImportBatchError y DB de fixture app; CSV real en `tmp_path`. `chart_adapter` es una instancia nueva por caso.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_import_chart_account_parent.py -q` — 13 passed en 9.79 s. Final: archivo junto a `test_import_chart_accounts_domains.py` — 13 passed en 16.42 s (9 casos de este archivo).
- KEEP (3): código padre repetido en archivo se rechaza por ambiguo; ciclo compuesto solo por cuentas importadas se rechaza; cuenta de detalle del mismo CSV no puede actuar como padre-grupo.
- REFACTOR (6): estados del padre existente incluyen cuenta inactiva, deshabilitada y no-grupo, con un padre grupo activo como control positivo; aislamiento de compañía conserva limpieza por sentencia explícita; ciclo entre cuenta persistida e importada consulta el comportamiento de validación del lote; rechazo en ImportService exige el error de dominio preciso y cero cuentas parciales; importación válida invierte orden hijo/padre y normaliza códigos con espacios en el CSV, y verifica vínculos/account group persistidos; recheck rechaza el padre degradado después de preflight y verifica ausencia persistida del hijo. Consultas heredadas se expresan con `database.select/delete`.
- MERGE (3): pruebas directas de validación para padre declarado después, normalización de códigos y padre en blanco se consolidaron en la importación E2E, que ya cubre el orden child-before-parent, códigos con espacios y cuenta raíz con `parent is None`.
- REMOVE (1): `validate_document([]) == []` era una llamada vacía al método y no protegía el flujo de importación; archivos sin filas se validan en los contratos del servicio de importación.
- Contratos: un padre debe pertenecer a la compañía, estar activo/habilitado y ser grupo; las referencias importadas deben ser únicas y no crear ciclos; la validación bloquea sin persistencia parcial; las cuentas válidas se enlazan sin depender del orden de filas y el adaptador vuelve a verificar antes de persistir.
- Cálculos: no hay importes ni cantidades. Se comprobó semánticamente que `grupo=si/sí` representa group=True en los escenarios, y los códigos normalizados son identidades exactas (trim del espacio exterior).
- Aislamiento/xdist: códigos de cuentas/entidades con UUID cuando hay persistencia; escenarios unitarios sin datos persistidos usan códigos locales; archivo temporal y fixture DB por worker; rollback/cleanup en paths de escritura. El caso de lock concurrente de la misma jerarquía vive en `test_import_account_hierarchy_concurrency.py` y se conserva aparte.
- Mutation: no ejecutada en esta auditoría; los errores específicos distinguen padre deshabilitado/no grupo/externo, el ciclo se detecta antes de la persistencia y los casos E2E verifican existencia/enlace de ambas cuentas.
- Calidad: Black (127), mypy, Ruff, Flake8, Pylint10/10 y pydocstyle pasan. No se modificó código productivo.
- Commit: `b2244f65` (`test: valida jerarquía contable importada`; Refs: #1063).


### Revisión individual: `tests/test_import_chart_accounts_currency.py`

- Módulo: R2R/importación del catálogo de cuentas; contrato del campo opcional de moneda en el documento y al persistirlo (#1676).
- Dependencias: `ChartOfAccountsAdapter.build_document/persist_document`, Accounts y Currency reales; una prueba usa la fixture app/compañía, códigos con UUID y limpieza de la cuenta creada.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_import_chart_accounts_currency.py -q` — 5 passed en 11.09 s. Final: archivo junto a `test_import_chart_accounts_currency_validation.py` — 17 passed en 16.74 s (5 de este archivo).
- KEEP (5 ejemplos): tres entradas representativas de ausencia (`""`, solo espacios y `None`) producen `currency is None`; un código válido con espacios exteriores se normaliza a `NIO`; el guardado confirma en DB `NULL`, no string vacío. Los tests usan la interfaz de construcción/persistencia que invoca el adaptador de importación.
- Redundancia: el archivo relacionado valida en `validate_document` cuatro formas (blanco y NIO activo), moneda inválida/inactiva y cambio de estado entre preflight/persistencia. Eso no verifica que `build_document` produzca el campo normalizado ni que una ausencia termine como SQL NULL; se conservan esos contratos separados.
- Cálculos: no hay importes. `NIO` es un código de moneda y la igualdad esperada es normalización textual; no se asume conversión ni tasa FX.
- Aislamiento/xdist: persistencia usa código UUID y cleanup específico de la cuenta; no hay estado compartido. No modifica factories ni configuración.
- Mutation: no aplicada. Los casos detectan mantener cadena vacía/espacios como código, perder trim de una moneda válida o guardar string vacío en vez de NULL.
- Calidad: Black (127), mypy, Ruff, Flake8, Pylint10/10 y pydocstyle pasan. No se modificaron pruebas ni código productivo.
- Commit de progreso: `0008f443` (`docs: registra auditoría de moneda importada`; Refs: #1676). No hubo commit del archivo de pruebas.

### Revisión individual: `tests/test_import_chart_accounts_currency_validation.py`

- Módulo: R2R/importación de catálogo y reportes; validación de moneda, normalización de clasificación y tratamiento de alias históricos (#1676, #1668).
- Dependencias: `ChartOfAccountsAdapter` e `ImportService` reales, modelos Accounts/Currency/ImportBatch/ImportBatchError/GLEntry/Book, reportes financieros y búsqueda de cuentas; CSV exclusivo por `tmp_path`, sufijos UUID y fixtures `app`/`entorno_contable`.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_import_chart_accounts_currency_validation.py -q` — 12 passed en 12.08 s. Final junto al archivo de moneda relacionado — 17 passed en 11.93 s (12 casos de este archivo).
- REFACTOR: validación para moneda inválida/inactiva ahora exige el mensaje y tipo de regla de negocio exactos y cero cuenta persistida. Cambio entre preflight y ejecución se prueba por ImportService completo; la revalidación detecta la moneda inactiva, conserva `import_status=2`, `success_rows=0`, registra `BUSINESS_RULE` exacto y no persiste la cuenta. Normalización de tres clasificaciones ahora se comprueba en DB; reporte de alias históricos comprueba importes y totales; filtro de búsqueda exige exactamente las dos cuentas de activo y excluye pasivo. Se hizo explícito `usefixtures` para el entorno y se eliminaron warnings de Pylint, sin desactivar checks salvo `too-many-locals` localizado en el escenario de reporte.
- Cálculo independiente: journal balanceado con débito a Caja NIO10 y crédito a Ventas NIO10; Assets=10, Income=10, net profit=10, equity=10 y diferencia del balance=0. Moneda NIO, tasa 1; no hay cálculo de conversión. No se modificó el producto.
- Hallazgo de auditoría: una expectativa temporal de status 6 era incorrecta. La inspección y ejecución confirmaron que el preflight de ejecución vuelve a clasificar la moneda desactivada como `BUSINESS_RULE` y transiciona correctamente el lote a status 2; se corrigió únicamente la prueba.
- Aislamiento/xdist: códigos identificadores con UUID, archivos CSV en `tmp_path`, limpieza de cuentas y asientos creados; ejecución paralela de los 17 casos relacionados exitosa.
- Mutation: no aplicada. Las assertions exactas detectan que se acepte una moneda desactivada, se persista la cuenta pese al rechazo, cambie la normalización/clasificación, se pierda una fila de reporte o se incluya pasivo en filtro activo.
- Calidad: Black (127), mypy, Ruff, Flake8, Pylint 10/10 y pydocstyle pasan.
- Clasificación/counts: KEEP 4 ejemplos de normalización opcional/activa; REFACTOR 8 ejemplos restantes. Total 12 antes y después; no se eliminaron ni agregaron pruebas.
- Commit asociado: `7d04e35c` (`test: refuerza contratos de moneda contable`; Refs: #1676).

### Revisión individual: `tests/test_import_chart_accounts_domains.py`

- Módulo: R2R/importación de catálogo de cuentas; dominio permitido para clasificación y tipo de cuenta (#1668).
- Dependencias: `ChartOfAccountsAdapter.validate_document/build_document`, dominio de clasificación reconocido por reportes y choices de tipo de cuenta. Casos unitarios sin escrituras; se apoyan en el contexto global de pytest que usa SQLite aislada por test/worker.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_import_chart_accounts_domains.py -q` — 4 passed en 10.08 s. Final: 4 passed en 11.56 s; junto a jerarquía y validación de moneda, 25 passed en 13.83 s.
- KEEP (4): rechazo exige ambos errores exactos para dos valores arbitrarios; control positivo `activo`/`cash` mantiene un par soportado; vacío/espacios confirma que ambos campos opcionales no bloquean; construcción de `account_type` confirma lowercase+trim de `ASSET` y `None` cuando está vacío. Los contratos de tipo no se duplican en el archivo de moneda (allí se trata normalización de clasificación y moneda). No se inspeccionan constantes internas.
- REFACTOR: expresiones `== []` se cambiaron por `not errores` tras Pylint C1803; semántica idéntica porque el adaptador devuelve una secuencia de errores. No se alteró el comportamiento probado.
- Cálculos: ninguno. No hay importes, tasas, cantidades ni saldos.
- Aislamiento/xdist: tests no mutan DB; prefijo `_fila` crea entrada nueva por llamada, no hay estado compartido. Archivo ejecutado con `-n auto`.
- Mutation: no ejecutada. Los asserts exactos detectan aceptar valores arbitrarios o dejar de aceptar los valores soportados; el caso de construcción detecta pérdida de canonicalización del campo `tipo`.
- Calidad: Black (127), mypy, Ruff, Flake8, Pylint 10/10 y pydocstyle pasan.
- Clasificación/counts: KEEP 4, REFACTOR 2 assertions de estilo; 4 pruebas antes/después, sin altas/eliminaciones/consolidaciones.
- Commit asociado: `73dcb1d9` (`test: refuerza dominios del catálogo contable`; Refs: #1668).

### Revisión individual: `tests/test_import_corrupt_reader_recovery.py`

- Módulo: importaciones; rechazo recuperable de XLSX corrupto durante validación/preview y recuperación de lote zombi (#1031).
- Dependencias: ImportService, XLSXReader real, `recover_crashed_batches`, `create_app`, SQLite `:memory:` por escenario, archivo ZIP con estructura engañosa pero sin workbook y `tmp_path`. La fixture crea moneda/entidad/lote propios y dispone la sesión/engine al terminar.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_import_corrupt_reader_recovery.py -q` — 4 passed en 10.27 s. Final: 4 passed en 12.26 s. Final relacionado — seis archivos de recovery/lifecycle, 24 passed en 20.60 s.
- KEEP (4): validación termina status7, limpia `started_at` y persiste un error SYSTEM_ERROR; preview posterior presenta el error persistido sin reabrirlo y devuelve columnas/muestras/conteo vacíos; preview previo clasifica de forma determinista el error sin persistir; recovery reclama exactamente el lote zombi con `started_at=None` y registra SYSTEM_TIMEOUT. Las assertions distinguen error técnico de timeout y garantizan que el preview no desestabiliza el lote.
- REFACTOR infraestructura: se cambió el nombre Python de la función fábrica manteniendo `corrupt_xlsx_batch` como nombre pytest explícito; eso evita la falsa advertencia Pylint de sombreado de parámetros fixture sin supresiones. El ciclo de teardown sigue cerrando DB aislada.
- Cálculos: ninguno. No hay importes ni cantidades.
- Aislamiento/xdist: cada prueba recibe una app y DB SQLite en memoria; archive vive en `tmp_path`; identificadores de compañía únicos; no comparte ruta/DB/estado mutable. `pytest -n auto` pasó.
- Mutation: no ejecutada; los estados, categorías y mensajes concretos comprueban detección de archivo ilegible y de recuperación con timestamp nulo, y el preview-before-validation afirma ausencia de efectos persistidos.
- Calidad: Black (127), mypy, Ruff, Flake8, Pylint 10/10 y pydocstyle pasan.
- Clasificación/counts: KEEP 4, REFACTOR 1 ajuste de fixture; 4 pruebas antes/después, sin altas/eliminaciones/consolidaciones.
- Commit asociado: `4926cdf0` (`test: aclara recuperación de importación corrupta`; Refs: #1031).

### Revisión individual: `tests/test_import_csv_fallback_delimiters.py`

- Módulo: importaciones; contrato de paridad entre fallback de MIME y CSVReader para delimitadores y reglas de comillas (#1662, #2268).
- Dependencias: CSVReader y parser real, sample/dialect helpers, dos puntos de entrada MIME en test request context, `FileStorage`, `tmp_path`. No DB ni servicios externos; `python-magic` se reemplaza explícitamente por ausencia para recorrer el fallback autorizado.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_import_csv_fallback_delimiters.py -q` — 22 passed en 11.92 s. Final tras auditoría — 22 passed en 12.18 s.
- KEEP (22): las parejas para coma/semicolon/tab y comillas verifican consistencia de contrato entre fallback de carga y lector. Casos distintos cubren TSV, una columna, tabs citadas y no citadas (incluyendo tras cierre, cita literal, `skipinitialspace`, campos consecutivos y siguiente fila), muestra tardía (>2048), UTF-8 multibyte/corte 8192 bytes, BOM, CR/LF/CRLF y contenido completo fuera de la ventana MIME. Muestras sintéticas representan entradas reales reproducibles; no hacen aserciones sobre la implementación del scanner.
- REFACTOR (2 escenarios de carga): nombres dejaron de sugerir que ejecutaban el endpoint HTTP cuando invocan la validación MIME dentro de un request context; ahora el nombre indica fallback+lector. Se verificó adicionalmente que el stream de `FileStorage` vuelve al offset cero para aceptación y rechazo, condición necesaria para que la ruta pueda persistir/leer el archivo completo.
- Cálculos: no hay aritmética contable. Números en CSV son contenido de fixtures, no resultados financieros.
- Aislamiento/xdist: cada archivo se crea en `tmp_path`; FileStorage y monkeypatch viven en la prueba; no hay estado DB ni mutable entre casos. `pytest -n auto` pasó.
- Mutation: no ejecutada. Casos independientes cubren errores de delimitador/tamaño/muestra y divergencia de fallback frente al lector; exactitud de filas prueba que el parser no confunde tabs citadas con separadores.
- Calidad: Black (127), mypy, Ruff, Flake8, Pylint 10/10 y pydocstyle pasan. Los dos usos del helper privado de MIME tienen supresión Pylint `protected-access` en la línea de assertion; se mantienen para aislar la rama fallback bajo request context sin incorporar autenticación/DB que no es el objeto de estos tests.
- Clasificación/counts: KEEP 22; REFACTOR 2 escenarios (sin consolidaciones ni cambios de cardinalidad); 22 pruebas antes/después.
- Commit asociado: `9a265538` (`test: valida paridad de delimitadores CSV`; Refs: #1662).

### Revisión individual: `tests/test_import_date_normalization.py`

- Módulo: importaciones R2R/CTM; normalización común de fechas XLS/XLSX/texto, validación de cabeceras y rechazo antes de ejecutar documentos inválidos (#1055, #1529, #1374).
- Dependencias: `parse_import_date`, adaptadores de asiento, extracto bancario y documentos de transacción; fixture crea app/SQLite aislada, moneda NIO y entidad alpha. No realiza posting ni persiste documentos importados.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_import_date_normalization.py -q` — 21 passed en 14.00 s. Final: 21 passed en 12.98 s. Relacionados: normalización más consumer XLSX, lectores XLS/XLSX, fin de período bancario y fechas ambiguas de banco — 56 passed en 20.15 s.
- KEEP (15): seis representaciones válidas normalizadas a `date`; seis inválidas controladas por `ValueError`; formatos equivalentes en una cabecera y el constructor de extracto preservan la fecha sin hora; serial fuera de rango se controla con ValueError. El serial 46152 se recalculó con la época Excel 1899-12-30 y suma 2026-05-10.
- REFACTOR (6): conflicto de cabecera, fecha inválida de journal/PO y fecha numérica gigante exigen mensajes funcionales concretos. Test del `datetime` de journal dejó de invocar `_validate_period` privado y usa `validate_document` con dos líneas balanceadas (Débitos10=Créditos10); el resultado exacto es que 2026-05-10 cae en un período que no existe/cerrado, demostrando que el parser llegó al control de período. Caso transaccional con datetime ahora exige que no aparezca el mensaje exacto de fecha malformada.
- Contrato/cálculos: ISO date/datetime, tipo `datetime`, serial int/float de Excel se normalizan al día esperado; el parser rechaza texto vacío/malformado y serial no positivo/fuera de rango. La fila de journal de ejemplo está balanceada 10/10, pero prueba validación de fecha, no posting. No hay expectativas de cantidad monetaria/cambio de moneda.
- Aislamiento/xdist: app y DB memory por fixture con teardown, entidad/IDs UUID, no se usa estado de fecha actual; `pytest -n auto` pasó tanto individual como conjunto relacionado.
- Mutation: no ejecutada; los errores exactos y normalizaciones concretas detectan rechazo de datetimes/seriales admitidos, aceptación de fechas inválidas y conflictos entre fechas equivalentes.
- Calidad: Black (127), mypy, Ruff, Flake8, Pylint 10/10 y pydocstyle pasan.
- Clasificación/counts: KEEP 15, REFACTOR 6; 21 pruebas antes/después, sin altas/eliminaciones/consolidaciones. Sin cambios al producto.
- Commit asociado: `d4281e7b` (`test: endurece contratos de fechas importadas`; Refs: #1055, #1529).

### Revisión individual: `tests/test_import_document_row_validation.py`

- Módulo: importaciones S2P/I2F/O2C; identificación de artículo por código y requisito de bodega para recepciones y entregas de inventario (#1198).
- Dependencias: `DeliveryNoteAdapter` y `PurchaseReceiptAdapter` completos; modelos Item/UOM/Party y la DB real de `entorno_contable`, moneda NIO, período abierto mayo 2026, cliente/proveedor y bodega BOD01. Los artículos/UOM nuevos reciben sufijo UUID; entorno de pytest restaura su DB por caso.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_import_document_row_validation.py -q` — 4 passed en 12.13 s. Final: 4 passed en 13.57 s y, después del mutation check/restauración, 4 passed en 10.69 s. Relacionado con `test_purchase_receipt_warehouse_required.py`: 6 passed en 12.01 s.
- REFACTOR (4 instancias parametrizadas): reemplazadas llamadas al helper privado `_validate_document_row` y assertions permisivas `any(...)` por `validate_document` público. Sin bodega ahora el error completo esperado es exactamente el único error; con Party activo, fecha dentro del período abierto, moneda funcional, cantidad/UOM válidas y BOD01, el documento obtiene `errors == []`. Así el caso positivo ya no pasa si existen errores ajenos y el caso negativo prueba la validación del importador observable.
- Contrato/cálculos: “producto” se resuelve por el código textual del Item, la recepción y la entrega de un artículo de inventario requieren bodega, y la bodega activa de la compañía es válida. El precio NIO10 solo prepara el dato requerido y no se calcula/documenta total en esta prueba; no hay cálculo contable.
- Aislamiento/xdist: artículo y UOM tienen UUID, party/warehouse de fixture se consultan dentro de sesión activa por códigos deterministas, período fijo 2026-05-15 dentro del período abierto seeded; `-n auto` pasó. Un intento inicial con atributos ORM detached falló solo por preparación de la prueba; se sustituyó por consultas/valores dentro de contexto válido, sin tocar producto.
- Mutation: retiré temporalmente el guard de bodega en `transaction_documents.py`. Las dos variantes sin bodega fallaron (DeliveryNoteAdapter y PurchaseReceiptAdapter); mutation restaurada byte por byte y `git diff --exit-code -- cacao_accounting/imports/adapters/transaction_documents.py` pasó. El archivo completo volvió a pasar inmediatamente después.
- Calidad: Black (127), mypy, Ruff, Flake8, Pylint 10/10 y pydocstyle pasan.
- Clasificación/counts: REFACTOR 4; sin pruebas nuevas/eliminadas/consolidadas, cardinalidad 4→4. Sin modificación productiva.
- Commit asociado: `c133d4ec` (`test: valida filas importadas de inventario`; Refs: #1198).

### Revisión individual: `tests/test_import_duplicate_headers_1479.py`

- Módulo: R2R/importación de presupuestos; no perder datos si un archivo tabular repite un encabezado (#1479).
- Dependencias/contratos: `BudgetImportService.parse_file()` público, parser CSV con `DictReader`, parser XLSX con openpyxl y validador de cabeceras común a formatos matriciales.
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_import_duplicate_headers_1479.py -q` — 1 passed en 8.80 s.
- REFACTOR/ADD en curso: se reemplazó la llamada directa a `_matrix_to_dicts` sobre `BudgetImportService.__new__` por el parser público y un archivo XLSX real; se agregó CSV parametrizado. Duplicados se espera que produzcan `BudgetError` en ambos formatos. Contra el código anterior, XLSX pasó y CSV falló con `DID NOT RAISE`, 1 failed/1 passed en 8.40 s.
- Defecto demostrado: CSV de entrada `Cuenta,Centro de Costo,Enero,Enero` con valores `6000,MAIN,100,` devolvía `Enero=''`, perdiendo el `100` sin rechazo. Causa: CSV usa `DictReader` y no pasa por `_matrix_to_dicts`/`_validate_duplicate_headers`. El historial de #1479 documenta expresamente el contrato de rechazo de duplicados en importación de presupuestos; la cobertura anterior solo ejercía ruta matricial XLSX.
- Corrección local mínima: `_parse_csv` invoca `_validate_duplicate_headers` sobre `DictReader.fieldnames` antes de iterar. El archivo pasa 2/2; suite relacionada (`test_import_duplicate_headers_1479`, `test_budget_import_empty_and_bom`, `test_r2r_budget_import_owner_scope`) 10 passed/15.93 s.
- Calidad del código corregido: Black, mypy, Ruff, Flake8, pydocstyle y Complexipy≤20 pasan; Pylint completo en `budget_import_service.py` señala reglas preexistentes fuera del cambio (`_parse_csv` list comprehension, firmas/locals de métodos largos, test directo de helper protegido), rating 9.77. Pylint test-only 10/10 y Pylint `--errors-only --disable=import-error` para ambos pasa. No se modificaron esos sitios ajenos.
- Cálculos independientes: no hay cálculo contable. El `100` es dato que se perdía por colisión de la clave `Enero`, no resultado de cálculo.
- Resultado final: 2 casos paramétricos pasan; no hay dependencias del orden y xdist ejecutó bien. La pérdida de cobertura del comportamiento estructural no aplica, ya que se conserva el escenario XLSX y se añade CSV, donde se comprobó una brecha real.
- Clasificación/counts: KEEP 1 contrato original de rechazo XLSX, REFACTOR 1 vía de entrada para verificar parse_file público, ADD 1 escenario CSV por la brecha demostrada; 1 prueba inicial, 2 instancias finales. Sin eliminaciones ni consolidaciones.
- Commits: prueba `6f816788` (`test: valida duplicados CSV y XLSX`); corrección productiva mínima `c8723ae7` (`fix: rechaza encabezados CSV duplicados`). Evidencia productiva registrada en `production-code-changes.md`.

### Validación global posterior al fix de encabezados CSV

- Comando: `.venv/bin/python -m pytest -n auto`.
- Resultado: **5.559 passed, 61 skipped, 208 warnings; 1.462,64 s (24:22)**, exit code 0.
- Alcance: suite unitaria completa, ejecutada después de `c8723ae7`; incluye las dos variantes CSV/XLSX del contrato #1479.
- Incidencias: ningún test falló. Los warnings incluyen claves JWT de pruebas más cortas que la recomendación, usos de `Query.get()` legado y advertencias existentes de ordenamiento SQLAlchemy; no impidieron la corrida.
- Validación local; no equivale a CI de GitHub. No se hizo push.

### Revisión individual: `tests/test_import_empty_cells_normalized.py`

- Módulo: importaciones CTM; normalización de celdas vacías de extractos bancarios y pronósticos de caja (#1033).
- Línea base/final: `.venv/bin/python -m pytest -n auto tests/test_import_empty_cells_normalized.py -q` — 2 passed en 8.85 s. No hubo cambios, por tanto el mismo resultado es la validación posterior.
- Contratos: las celdas `None` para referencia/descripción/nota/concepto llegan como cadena vacía; moneda vacía usa NIO. Las expectations coinciden directamente con `_text(value, default)`, que devuelve el default para None o texto en blanco. No son pruebas de existencia ni de librería: invocan `build_document` observable y afirman valores transformados.
- Cálculos: se pasan depósito 10 y monto de pronóstico 25, pero esta prueba no pretende comprobar cálculos ni persistencia; no deriva resultados monetarios. Mantener los checks limitados al contrato de normalización evita ampliar su alcance accidentalmente.
- Clasificación: KEEP 2, sin refactor, merge, eliminación, reemplazo ni adición. Sin modificación del producto. No se requirieron pruebas relacionadas dado que no cambiaron código ni fixtures compartidas.
- Paralelismo/calidad: `pytest -n auto` pasó. Black (127), Ruff, Flake8, mypy, pydocstyle y Pylint (10/10) pasan.
- Commit de cambios en la prueba: ninguno; no se necesitó refactor. La fila de inventario y esta evidencia se registran en el commit de progreso.

### Revisión individual: `tests/test_import_empty_file_rejected.py`

- Módulo: servicio de importación de documentos; rechazo de archivo sin filas y protección frente a cambio de fuente entre execute y worker (#1065, #1200).
- Línea base: `.venv/bin/python -m pytest -n auto tests/test_import_empty_file_rejected.py -q` — 3 passed en 12.36 s. Final: 3 passed en 11.54 s.
- KEEP (1): validar el CSV con solo encabezados deja el lote en estado 7, limpia `started_at` y persiste únicamente el error `NO_DATA_ROWS`.
- REFACTOR (2): el lote legado en estado ejecutable vacío afirma `FATAL_ERROR` y mensaje exactos; el test de carrera afirma estado 7, cero filas exitosas/procesadas y exactamente el error esperado. El refactor de seam parchea `CSVReader.read` real con `monkeypatch` para reemplazar el archivo entre las dos lecturas; ya no asigna `_get_reader` privado ni reemplaza el reader por una clase sintética. Renombré la fixture para evitar colisión y documenté las dos supresiones Pylint `redefined-outer-name` requeridas por inyección de fixtures pytest.
- Mutación: al retirar temporalmente el guard `if not table.rows` del worker, el test de carrera falló porque el lote acabó en estado 5 en vez de 7. Restauré el código productivo y `git diff --exit-code -- cacao_accounting/imports/services/import_service.py` confirmó que no quedó modificación.
- Cálculos/side effects: la cabecera describe un asiento balanceado con débitos 100 y créditos 100, pero ninguna fila debe procesarse tras quedar vacío el archivo; no se usa ese importe como resultado esperado. La prueba verifica el resultado de fallo y contadores en cero.
- Aislamiento: cada caso usa SQLite en memoria, archivos únicos bajo `tmp_path` y entidad con sufijo UUID; `monkeypatch` restaura `CSVReader.read`. La secuencia de dos lecturas se fuerza de forma determinística, sin sleeps ni estado compartido entre workers.
- Calidad: Black (127), Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y diff-check pasan. No hubo cambio productivo.
- Conteo: KEEP 1, REFACTOR 2; 3→3, sin eliminaciones/consolidaciones/adiciones. Commit de progreso asociado abajo.

### Revisión individual: `tests/test_import_excel_native_dates_consumer.py`

- Módulo: lectores XLS/XLSX e importación R2R de comprobante contable con fechas nativas (#1201, #1291).
- Línea base: 2 passed en 11.27 s. Final: `.venv/bin/python -m pytest -n auto tests/test_import_excel_native_dates_consumer.py -q` — 2 passed en 11.79 s.
- KEEP (1): la fecha nativa XLSX se valida y se ejecuta por `ImportService`; el lote llega a estado 3 antes de ejecución y 5 después, y el comprobante persistido contiene `date(2026, 5, 15)`.
- REFACTOR (1): la verificación de validación ahora exige `errores == []`, en vez de aceptar errores arbitrarios mientras no mencionen “fecha”. Se añadieron docstrings a los métodos del workbook/worksheet simulado que modelan la interfaz usada por xlrd.
- Contrato/cálculo: un mismo día en XLSX y XLS con ambos datemode de Excel se normaliza al 2026-05-15 y llega intacto al consumidor. Recalculo independiente por diferencia de fechas: 2026-05-15 menos la época Excel 1899-12-30 = serial 46.157; menos la época 1904-01-01 = serial 44.695. Diferencia 1.462 días; ambos seriales representan el mismo día. El archivo XLS usa interfaces simuladas para aislar la lógica del lector y no probar xlrd; XLSX usa un workbook real.
- Contabilidad: el asiento importado de preparación tiene débitos 100 NIO y créditos 100 NIO, igualdad comprobada conceptualmente; el caso protege la fecha, no el cálculo monetario ni la clasificación de cuentas.
- Aislamiento/mocks: los XLSX/XLS se escriben bajo `tmp_path`; lote y referencia aislados por fixture/UUID. Se simulan las estructuras externas de xlrd y se usa `monkeypatch`, que restaura los atributos al finalizar. La prueba de consumidor utiliza la fixture de entorno contable existente.
- Calidad: Black (127), Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y diff-check pasan. Sin cambio productivo.
- Conteo: KEEP 1, REFACTOR 1; 2→2, sin adiciones/eliminaciones/consolidaciones. Commit de progreso asociado abajo.

### Revisión individual: `tests/test_import_expired_batch_receipt.py`

- Módulo: S2P/inventario; rechazo de recepciones para lote vencido y aceptación de lote vigente (#1674).
- Línea base: 4 passed en 12.79 s. Final tras cambios/restauración de mutación: 3 passed en 9.00 s.
- REMOVE (1): el test que llamaba `PurchaseReceiptAdapter._validate_row_batch` directamente repetía la condición de vencimiento y el texto del error ya cubiertos por el flujo observable de importación. Se eliminó el acoplamiento al helper privado y se consolidó su expectativa textual en el caso end to end.
- REFACTOR (3 casos restantes): fechas iguales y posteriores a la expiración ahora exigen el estado de error exacto, ausencia de recepción y el único mensaje completo esperado; la fecha anterior exige estado completado, borrador persistido y línea ligada al ID del lote concreto, no solo que exista alguna línea.
- Regla/cálculo independiente: expiry 2026-05-20 es inválida para posting_date 2026-05-20 o 2026-05-21 por `expiry <= posting_date`; posting_date 2026-05-19 es válida. No se esperaba costo: el CSV usa cantidad 2 y precio unitario 10 solo como datos mínimos del documento.
- Mutation: cambiar temporalmente `<=` por `<` hizo que la variante del mismo día completara en estado 5 en lugar de rechazarse en estado 2; el test falló. Operador original restaurado y `git diff --exit-code -- cacao_accounting/imports/adapters/transaction_documents.py` confirmó que no quedó edición productiva.
- Aislamiento: archivos CSV bajo `tmp_path`, referencias/lotes con UUID, datos de compañía proporcionados por fixture aislada. No se comparte estado entre pruebas ni workers.
- Calidad: Black (127), Ruff, Flake8, mypy, pydocstyle y Pylint 10/10 pasan. No hay cambios productivos.
- Conteo: 4→3; REMOVE 1 prueba de helper redundante; REFACTOR 3 casos E2E; sin altas ni consolidaciones adicionales. Commit de auditoría asociado abajo.

### Revisión individual: `tests/test_import_finalize_respects_recovery.py`

- Módulo: importaciones; recuperación de workers, cancelación, finalización atómica e idempotencia de estados (#1032, #1203).
- Línea base: 11 passed en 11.25 s. Final: 11 passed en 13.06 s con `pytest -n auto`.
- REFACTOR (3 áreas): el caso secuencial recovery→finalizador ahora llama la API pública `recover_crashed_batches()`, verifica su resultado y la evidencia `SYSTEM_TIMEOUT`; los controles de finalización preparan `total_rows` coherentes con sus recuentos, y el caso de parada entre documentos comprueba también el contador persistido. Los dos métodos de adapter simulado documentan sus roles y los argumentos de interfaz no usados llevan prefijo `_`.
- KEEP (8): controles de finalización en 5/6, carreras de recovery y cancelación justo antes del UPDATE, cancelación de lectura vacía, cancelación solo con worker activo, contadores tras cancelación después de un documento, y parada del segundo documento cuando recovery toma el lote. En estas carreras el seam interno controla el instante del interleaving; los assertions verifican estado, flags, contadores y evidencia persistidos, no el orden de helpers como contrato.
- Mutación: retirar temporalmente el predicado de propiedad `import_status == 4` del UPDATE del finalizador hizo que el lote recuperado terminara en estado 5; la prueba falló esperando 7. Restauré el producto y `git diff --exit-code -- cacao_accounting/imports/services/import_service.py` pasó; la suite del archivo pasó después.
- Integridad/contadores: las pruebas de orquestación usan conteos de documentos, no cálculos monetarios. Sus ejemplos de filas son marcadores de persistencia/control, no se afirman como asientos contables.
- Aislamiento/determinismo: cada test usa archivo SQLite bajo `tmp_path` y dispone engine/session al terminar. Los vencimientos se fijan con un margen de 5h frente al umbral de 4h, sin sleeps; los interleavings se fuerzan mediante monkeypatch y se restauran.
- Calidad: Black (127), Ruff, Flake8, mypy, pydocstyle, `pylint --errors-only --disable=import-error` y diff-check pasan. Pylint completo devuelve exit 4 por 15 advertencias `protected-access`: se acceden internals de worker/recovery para provocar límites concurrentes determinísticamente; cada test comprueba después el efecto persistido. No hay advertencias Pylint de argumentos/helpers sin usar tras el refactor.
- Conteo: KEEP 8, REFACTOR 3; 11→11, sin altas, eliminaciones o consolidaciones. Sin modificaciones productivas. Commit de auditoría asociado abajo.

### Revisión individual: `tests/test_import_form_csrf.py`

- Módulo: importaciones Cloud, formularios del wizard CSRF y validación de series por tipo/compañía.
- Línea base: 8 passed/14.08 s. Final tras refactor: 8 passed/10.83 s, 8 `LegacyAPIWarning` provenientes de rutas SQLAlchemy.
- KEEP (4 instancias): creación de lote exige token y persiste compañía/tipo; las dos selecciones de series ajenas a tipo o compañía se rechazan sin lote; la serie válida queda asociada.
- REFACTOR (4 instancias parametrizadas): las acciones upload/validate/execute/cancel extraen el token de su propio formulario, rechazan POST sin token y completan la transición funcional esperada.
- REFACTOR: los cuatro POST rechazados ahora comparan el estado observable del lote antes/después para detectar efectos laterales; validate exige estado válido 3, execute estado completado 5, y helpers independientes reducen variables del test. El CSV de upload se construye de nuevo por POST: Werkzeug consume y cierra los streams de archivo enviados, por lo que cada solicitud debe tener un `BytesIO` nuevo.
- Fixture: se dividió la inicialización de módulo, snapshot de filas/contadores, seed de lotes, limpieza FK ordenada y restauración de secuencias/módulo en helpers. Se mantiene la restauración de CSRF/modo escritorio incluso si falla el cleanup; el fixture usa tmp_path, snapshots de IDs y `authenticated_client`.
- Mutation: cambiar temporalmente `WTF_CSRF_ENABLED=True` a False en el fixture hizo que el POST de creación sin token respondiera 302 en vez de 400; el caso falló. Valor restaurado y suite completa del archivo pasó después.
- Cálculos: no hay importes financieros esperados. La fila de cliente es semilla para validar upload/execute y la aserción verifica el cliente persistido con el nombre leído.
- Calidad: Black (127), Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y diff-check pasan. Sin cambios productivos.
- Conteo: KEEP 4, REFACTOR 4; 8→8, sin eliminaciones, consolidaciones o adiciones. Commit de auditoría asociado abajo.

### Revisión individual: `tests/test_import_header_consistency.py`

- Módulo: importaciones de compras/ventas/contabilidad; coherencia de cabeceras entre filas agrupadas como un documento (#1054, #1478).
- Línea base: 19 passed en 10.35 s. Final: 18 passed en 9.94 s; junto con `test_import_header_consistency_mixed_rows.py`: 20 passed en 11.94 s.
- REMOVE (1): la prueba que llamaba `ImportService._get_adapter("purchase_order")` y luego ejecutaba una validación duplicada solo certificaba el mapping privado del registry. Las pruebas restantes ejercen los contratos de cabecera de cada adaptador; otras pruebas funcionales cubren importaciones de órdenes.
- REFACTOR (17): sustituidas assertions permisivas `any(field,row)` por el mensaje de dominio completo esperado (campo, documento y fila) en conflictos de compra, venta, journal y valores inválidos. El test equivalente conserva su alcance de comparar solo conflictos de cabecera. Retirado un list-comprehension sin efecto en el test PurchaseOrder.
- KEEP (1): representaciones equivalentes — `date`/ISO, tasa `Decimal(1.000)`/texto `1`, None/espacios — no producen conflicto. Valores independientes: 2026-05-15 equivale a su ISO, Decimal('1.000') == Decimal('1'), y ambos textos vacíos normalizan a ausencia.
- Línea fuente intercalada: se conserva el caso donde el grupo reaparece en la fila 3. Utiliza `_group_by_reference` como seam determinístico porque ahí se preserva el ordinal físico; valida el error observable exacto de fila 3, con supresión Pylint puntual y justificada.
- Mutation: devolver temporalmente lista vacía desde `validate_header_consistency` hizo fallar la variante de fecha; el resultado ya no contenía el error de conflicto esperado. Restauré `base.py`, `git diff --exit-code` confirmó ausencia de cambios de producto; este archivo y el relacionado pasaron luego.
- Contabilidad/cálculos: se cubren fechas, monedas, tasas y terceros de cabecera; no se calculan saldos ni importes de asientos. El journal de preparación es débito 10/crédito 10, balanceado, pero la aserción protege la fecha del encabezado.
- Calidad: Black (127), Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y diff-check pasan. Sin cambios productivos.
- Conteo: KEEP 1, REFACTOR 17, REMOVE 1; 19→18. Sin altas/consolidaciones. Commit de auditoría asociado abajo.

### Revisión individual: `tests/test_import_journal_error_i18n.py`

- Módulo: importación de comprobantes contables; diagnósticos de validación traducidos al idioma activo (#2305).
- Línea base: 6 passed en 12.21 s. Final: 6 passed en 14.29 s con `pytest -n auto`.
- REFACTOR (6 variantes): se exige pertenencia del mensaje traducido completo a los errores persistidos (no solo un fragmento). También se comprueba que el lote queda rechazado sin timestamp de ejecución, sin filas exitosas y sin crear comprobante contable.
- Contratos incluidos: importe no numérico con referencia dinámica, fecha no válida y período inexistente/cerrado; cada escenario se valida en español e inglés usando `force_locale` y la ruta real de lectura y validación del lote.
- Cálculos: no se espera resultado monetario contabilizado; se proporciona una segunda línea para que el caso llegue a validar el documento, y se verifica ausencia de efecto contable ante el rechazo. No aplica cálculo independiente de saldos.
- Aislamiento: cada caso usa app/base SQLite aislada, archivo en `tmp_path`, referencia UUID y contexto de locale restaurado por `force_locale`; compatible con xdist.
- Calidad: Black (127), Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y diff-check pasan. Sin cambio productivo ni mutation testing particular.
- Conteo: REFACTOR 6; 6→6. Sin altas, eliminaciones o consolidaciones. Commit: `87a28a3a`.

### Revisión individual: `tests/test_import_journal_invalid_accounts.py`

- Módulo: importación de comprobantes; rechazo por cuenta fuera del catálogo y creación válida de borrador (#1672).
- Línea base: 3 passed en 10.65 s. Final: 3 passed en 9.18 s con `pytest -n auto`.
- REFACTOR (3): la validación de cuenta ahora exige el mensaje completo para la cuenta inexistente `9999`; la revalidación previa a ejecutar exige el mismo error, estado 2, cero filas exitosas y ausencia de documentos. El control positivo verifica estado `draft` y las dos líneas concretas, ordenadas por ordinal.
- Integridad contable independiente: el CSV válido define débito 100 en 1101 (Caja General, activo) y crédito 100 en 4101 (Ventas, ingreso). Las líneas persistidas deben ser `(1101, +100)` y `(4101, -100)`; débito y crédito suman 100 cada uno. No se afirma publicación en GL porque la importación crea un borrador, aún no posteado.
- La prueba rechazada también confirma que no se generan cabecera, detalles ni movimientos GL en la base aislada. El caso de revalidación modifica el archivo después de validar y confirma que la ejecución no usa datos obsoletos.
- Calidad: Black (127), Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y diff-check pasan. Sin modificación productiva ni mutation testing específico.
- Conteo: REFACTOR 3; 3→3. Sin altas, eliminaciones o consolidaciones. Commit: `7b5acba9`.

### Revisión individual: `tests/test_import_journal_line_currency_headers.py`

- Módulo: importación de comprobantes; monedas y tasas por línea, cabeceras bilingües y balance por libro (#2269).
- Línea base: 5 passed en 11.39 s. Final: 4 passed en 13.61 s con `pytest -n auto`.
- REMOVE (1): la prueba que consultaba `JournalEntryAdapter.localized_columns()` directamente no descargaba ni recorría una plantilla pública, pese a afirmar que la plantilla ofrece dichos encabezados. La carga real con cabeceras canónicas en español y aliases ingleses sigue protegiendo la importabilidad de ambos formatos.
- REFACTOR (4): los casos positivos ahora ejecutan ambos CSV y verifican las líneas por transacción, cuenta, importe firmado, moneda y tasa; los escenarios inválidos exigen estado 2 y mensaje exacto de desbalance o error de tipo negocio.
- Cálculo independiente: débito 100 USD × 36 NIO/USD = 3.600 NIO; crédito 3.600 NIO × 1 = 3.600 NIO. El libro queda balanceado. El caso negativo usa crédito 3.500, dejando una diferencia de 100 NIO, y debe rechazarse.
- Mutation: omitir temporalmente el rechazo `total != 0` permitió validar el documento (estado 3 en vez de 2); el test falló por esa diferencia. Restauré `journal_service.py`; `git diff --exit-code` confirmó restauración y el archivo completo pasó después.
- La tasa textual no numérica se comprueba por rechazo de negocio; no se protege el texto interno del error de conversión. No hay cambios al código productivo.
- Calidad: Black (127), Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y diff-check pasan.
- Conteo: REFACTOR 4, REMOVE 1; 5→4. Sin altas ni consolidaciones. Commit: `aa5855f7`.

### Revisión individual: `tests/test_import_journal_line_rates_balance.py`

- Módulo: contabilidad; validación de asientos multimoneda, fallback de tasa y manejo fail-closed (#1673).
- Línea base: 5 passed en 9.28 s. Final: 3 passed en 8.74 s; en conjunto con `test_import_journal_line_currency_headers.py`, 7 passed en 11.58 s.
- REMOVE (2): los dos casos directos de aceptación/rechazo con tasas explícitas repetían el mismo contrato y datos (100 USD × 36 frente a 3.600 NIO) que el flujo CSV real, incluyendo el rechazo por 3.500 NIO, ya verificado en el archivo anterior.
- REFACTOR (3): los casos restantes usan `entorno_contable_aislado` y ya no mutan cuentas compartidas. El fallo simulado del validador exige el mensaje fail-closed completo; la línea con tasa ausente usa ahora EUR, para el que no existe tasa en el fixture, y comprueba el error explícito de tasa faltante.
- Cálculo independiente: el fallback de cabecera 36 convierte 100 USD a 3.600 NIO, que se compensa con crédito de 3.600 NIO. Para EUR sin tasa, el cálculo no puede determinar un equivalente; el caso usa nominales iguales (100/100), de modo que sustituir silenciosamente tasa ausente por 1 aceptaría incorrectamente el comprobante.
- Mutation: sustituir temporalmente el error de tasa ausente por tasa 1 permitió que el asiento EUR 100 / NIO 100 se validara; la prueba falló esperando el error concreto. Restauré `posting_service.py`; `git diff --exit-code` confirmó que no queda modificación productiva.
- Calidad: Black (127), Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y diff-check pasan. Sin cambios al producto.
- Conteo: KEEP 0, REFACTOR 3, REMOVE 2; 5→3. Sin altas ni consolidaciones. Commit: `edbff670`.

### Revisión individual: `tests/test_import_journal_multibook_publication.py`

- Módulo: importación de diarios y publicación a libros NIO/USD, tasas explícitas, históricas y ausentes (#2287).
- Línea base: 4 passed en 10.85 s. Final: 5 passed en 13.93 s; el archivo junto con los tres tests de tasas multimoneda relacionados: 14 passed en 15.30 s.
- REFACTOR (4 contratos originales): la búsqueda del diario importado se limita a su referencia del CSV, no al último documento de la compañía. Las assertions GL validan por libro la cuenta origen y cada importe débito/crédito, no solo el balance agregado. El rechazo por tasa inválida y el desbalance quedaron en casos separados para diagnosticar su causa independiente.
- Contratos conservados: publicación a ambos libros activos; uso de tasa explícita por línea; uso de tasa histórica si la tasa de línea está vacía; rechazo cuando falta toda tasa aplicable; tasa no numérica; descuadre en moneda funcional.
- Cálculo independiente: NIO `DEFAULT_BOOK`: débito 100 USD × 36.50 = 3,650 NIO, compensado por crédito 3,650 NIO. NIIF USD: débito 100 USD y crédito 3,650 NIO ÷ 36.50 = 100 USD. Los GLEntry requeridos son 1101 débito y 4101 crédito por esos valores. El caso de desbalance registra crédito 3,000 NIO, 650 por debajo del débito convertido.
- Tasa ausente: sin USD/NIO ni NIO/USD histórica y sin tasa de línea, el test acepta rechazo en validación o al enviar el borrador; en ambos caminos exige evidencia del error cambiario y ausencia de GL parcial. La rama posterior a borrador verifica el voucher específico `AS-2287-NR`.
- Aislamiento: cada caso usa `entorno_contable_aislado`, archivos por `tmp_path` y referencias únicas; `_setup_two_books_usd` solo muta la base de cada test.
- Calidad: Black (127), Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y diff-check pasan. No hubo cambios productivos ni mutation testing individual.
- Conteo: REFACTOR 4; un caso con dos motivos independientes se dividió para hacer fallos diagnosticables; 4→5 instancias. Sin eliminación de contratos ni nuevas reglas. Commit: `7ee9c21a`.

### Revisión individual: `tests/test_import_journal_unknown_accounts.py`

- Módulo: contabilidad; prechequeo de existencia, vigencia y pertenencia de cuentas al diario importado (#1672).
- Línea base: 6 passed en 10.09 s. Final: 4 passed en 9.56 s; junto con la prueba de importación end-to-end de cuenta inexistente y la matriz de estado de cuentas: 18 passed en 18.31 s.
- REMOVE (2): el caso de cuenta inexistente y el control de cuenta existente duplicaban el archivo anterior, que realiza importación CSV real para ambas situaciones y verifica cuentas, valores y estado del borrador.
- REFACTOR (4): validaciones de `active=False` y `enabled=False` ahora ejecutan en `entorno_contable_aislado` y comparan el error completo. El caso de cuenta extranjera también compara el mensaje exacto tanto al recibir código como ID de otra compañía.
- Aislamiento: eliminada fixture autouse que cambiaba y luego hacía rollback de cuentas en la base compartida; las cuatro variantes ahora crean su propio entorno. La cuenta ajena usa código basado en UUID.
- Cálculos: las filas válidas/desechadas conservan 100 débito y 100 crédito en NIO; no hay cálculo monetario ni asiento esperado que recalcular, el contrato es únicamente resolución/alcance de cuenta.
- Calidad: Black (127), Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y diff-check pasan. Sin cambios productivos ni mutation testing específico.
- Conteo: REFACTOR 4, REMOVE 2; 6→4. Sin altas ni consolidaciones. Commit: `10332cf7`.

### Revisión individual: `tests/test_import_item_eligibility.py`

- Módulo: importación de compras, ventas y líneas de inventario; elegibilidad de artículos, UOM y bodegas (#1060).
- Línea base: 17 passed en 11.32 s. Final: 18 passed en 14.43 s con `pytest -n auto`; los archivos relacionados de adapters/importación pasaron juntos (91 passed en 31.89 s).
- REFACTOR (17 instancias previas): mensajes de artículo no elegible y UOM inválida ahora se comparan exactamente por campo; las validaciones válidas exigen ausencia de errores, y el error de bodega incluye referencia, compañía/estado. La prueba de bodega crea un registro único y deja de mutar una bodega compartida del fixture.
- Fixture: `entorno_contable` se aplica mediante `pytestmark`; solo el caso de bodega accede expresamente al contexto de su app. Artículos/UOM usan códigos UUID para evitar colisiones bajo xdist.
- ADD (1): una orden de compra con cantidad 1.5 en UOM alternativa y factor 2 persiste cantidad base `Decimal("3.0")`; cálculo independiente: 1.5 × 2 unidades base por unidad presentada = 3.0.
- Observación de la validación: omitir UOM en la prueba de línea genera tanto el error de columna requerida como el error de UOM inactiva; se conservan y comprueban ambos. La admisión de UOM alternativa requiere conversión configurada por artículo.
- No se verifican importes monetarios ni impuestos; precio 10 solo habilita el esquema y no forma parte de la expectativa de esta suite.
- Calidad: Black (127), Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y diff-check pasan. Sin modificaciones productivas. Mutation testing específico no ejecutado; el contrato compartido de filas ya tuvo mutación detectada en la auditoría de cabeceras.
- Conteo: REFACTOR 17, ADD 1; 17→18. Sin eliminaciones ni consolidaciones. Commit: `19d8ef45`.

### Revisión individual: `tests/test_import_header_consistency_mixed_rows.py`

- Módulo: importación de solicitudes de venta; coherencia de moneda, tasa, fecha y tercero entre las filas de un documento.
- Línea base: 2 passed en 9.43 s. Final tras refactor: 2 passed en 9.82 s con `pytest -n auto`.
- KEEP (2): ambos escenarios cubren conflictos distintos en las cabeceras de la segunda fila, no redundantes con los adaptadores de compras, órdenes y journal del archivo relacionado.
- REFACTOR (2): las assertions ahora comparan la lista completa de diagnósticos de conflicto, incluyendo campo, fila física 2 y referencia del documento, en vez de aceptar cualquier mensaje que contuviera dos fragmentos.
- Fixture: `entorno_contable` se solicita por `pytestmark` para ambos casos; la referencia única del documento evita colisiones. No se comparte estado mutable entre pruebas.
- Cálculos independientes: la tasa 1 frente a 36.5 y las monedas NIO/USD son entradas divergentes para comprobar consistencia; no son importes calculados ni se afirma una conversión cambiaria.
- Validación: archivo 2 passed; Black (127), Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y diff-check pasan. No se modificó código productivo. Sin mutation testing particular; la lógica de consistencia compartida tuvo mutación detectada en el archivo relacionado.
- Conteo: KEEP 2; 2→2. Commit: `c5f875da`.

### Revisión individual: `tests/test_import_landed_cost_creation_event.py`

- Módulo: compras / Landed Cost; persistencia atómica del documento y su evidencia de auditoría (#1751).
- Dependencias: `entorno_contable_aislado`, cliente Flask local, factura de compra aprobada, período fiscal de octubre 2026 y usuario admin seed. No hay fixtures globales mutables.
- Línea base: 2 passed en 8.84 s. Final: 2 passed en 8.46 s mediante `pytest -n auto`.
- REFACTOR (2): el caso exitoso pasó de la app/cliente de worker compartidos a una app SQLite exclusiva. Ahora comprueba vínculo con la factura, compañía y fecha, y verifica el único evento `created` con el ID, número, compañía y actor esperados.
- REFACTOR (1): en el caso de fallo de `log_create`, se reemplazó `ROLLBACK` SQL envuelto en `except Exception` por `Connection.rollback()`, que limpia la transacción sin silenciar errores arbitrarios. El caso confirma desde sesión nueva que el documento y su evento no persisten.
- Cálculos independientes: no hay importes ni asignaciones de costo en este escenario; se audita el contrato de creación/auditoría, no el prorrateo de Landed Cost.
- Aislamiento: las dos pruebas usan bases/app independientes por prueba; la prueba posterior a excepción limpia la sesión y la transacción SQLite antes de consultar persistencia. El archivo pasa con xdist.
- Validación: archivo 2 passed; Black, Ruff, Flake8, mypy, pydocstyle y Pylint (10/10) enfocados al archivo pasan. Controles de workflow sobre `cacao_accounting/` pasan: Flake8, Ruff, pydocstyle, mypy (262 archivos), Black (262 archivos), Complexipy (límite 20) y Bandit. `git diff --check` pasa.
- Conteo: REFACTOR 2; 2→2. No se alteró código productivo. Sin mutation testing individual. Commit: `7020fcf6`.

### Revisión individual: `tests/test_import_landed_cost_server_validation_1791.py`

- Módulo: compras / Landed Cost; validación del payload de alta y conservación del borrador ante edición inválida (#1791).
- Dependencias: `entorno_contable_aislado`, datos de compañía/contabilidad del fixture, factura aprobada y sesión admin. UUID evita colisiones de códigos. No hay fixtures compartidas mutables.
- Línea base: 12 passed en 15.76 s con xdist. Final: 12 passed en 13.89 s; junto con `test_import_landed_cost_creation_event.py`, 14 passed en 19.50 s.
- KEEP (12): cantidad cero, artículo inexistente, matriz de tres condiciones de artículo no elegible, cargo cero, cuenta de cargo inexistente, UOM desconocida/inactiva/vacía, edición con UOM inválida preserva línea/cargo originales, y cuenta perteneciente a otra compañía. Los escenarios son reglas independientes; no se consolidaron.
- REFACTOR (10 rechazos de creación): `_assert_sin_evidencia` además de verificar cabecera, línea y cargo, verifica que el rechazo no deja un evento `import_landed_cost` huérfano. Los errores de dominio se comprueban en respuesta; los casos de edición comparan los datos originales persistidos.
- Cálculos independientes: no se afirma el prorrateo del cargo ni valuación de inventario; la línea de 100 y cargo 10 solo establecen payload válido. La verificación `UND`/`100` y `Flete`/`10` tras rechazo es preservación del borrador, no un cálculo del motor.
- Validación: archivo 12 passed; relacionados 14 passed. Black, Ruff, Flake8, mypy, pydocstyle y Pylint (10/10) enfocados pasan; `git diff --check` pasa. No se modificó código productivo. Sin mutation testing específico.
- Conteo: KEEP 12, REFACTOR en helper compartido; 12→12. Commit: `556d11b4`.

### Revisión individual: `tests/test_import_negative_rates.py`

- Módulo: importación de compras; rechazo de precios negativos, catálogo de moneda y conversión en moneda funcional (#1064).
- Dependencias: fixture `negative_rate_scenario` crea una app y base SQLite en memoria por caso, con moneda NIO y compañía alpha. La nueva comprobación de contrato usa `PurchaseRequestAdapter` y agrega UOM/artículo dentro de la misma base aislada.
- Línea base: 6 passed en 9.02 s con xdist. Final: 6 passed en 14.27 s; suite relacionada de tasa cero, no finitos y moneda de origen: 26 passed en 14.28 s.
- REFACTOR (6): los precios negativos de adaptador genérico y de orden de compra verifican el mensaje de dominio exacto. Los rechazos de moneda inactiva/inexistente comparan el texto exacto correspondiente. La prueba de moneda funcional dejó de invocar `_currency_and_rate` y ahora usa `build_document` del adaptador funcional; confirma moneda transaccional/base NIO, tasa resultante 1 y línea por 1, pese a tasa declarada 99.
- Cálculo independiente: conversión NIO→NIO es identidad; la tasa efectiva contractual es 1, de modo que precio/cantidad 1 produce importe 1. Los valores negativos `-0.01` y `-1` están por debajo del límite permitido de cero; no se verifica otra operación financiera.
- Aislamiento/paralelo: cada prueba recibe app y SQLite en memoria propios, sin datos compartidos; UUID limita colisión de nombres fiscales. xdist pasa.
- Calidad: archivo 6 passed; relacionados 26 passed. Black, Ruff, Flake8, mypy, pydocstyle y Pylint 10/10 enfocados pasan; `git diff --check` pasa. Sin cambios productivos. Sin mutation testing manual; la igualdad de tasa se afirma contra el resultado público del adaptador.
- Conteo: REFACTOR 6; 6→6. Commit: `63864abd`.

### Revisión individual: `tests/test_import_non_finite_validation.py`

- Módulo: frontera de importación de compras/ventas, extractos bancarios y pronóstico de caja; rechazo de `NaN` y ±`Infinity` (#950).
- Dependencias: app SQLite en memoria creada por `non_finite_scenario`, con USD/NIO y compañía alpha; una instancia por caso para xdist. No se usan mocks.
- Línea base: 14 passed en 11.18 s. Final: 14 passed en 14.44 s; relacionados con negativos, tasa cero y moneda fuente: 26 passed en 15.82 s.
- REFACTOR (14 instancias): assertions sobre cantidades/precios ahora requieren diagnósticos exactos por campo; las tasas no finitas requieren el error específico en `validate_document` genérico y de Purchase Order (antes invocaban `_currency_and_rate` directamente); importes bancarios y de pronóstico exigen error de número no finito, no un mensaje genérico.
- Contratos conservados: cantidad, precio, tasa de cambio, depósito bancario y entrada de pronóstico rechazan los tres valores no finitos; validación de compra protege cantidad/precio y construcción de pronóstico también vuelve a rechazar el valor.
- Cálculos: no hay cálculo monetario finito esperado; los datos no finitos deben fallar en el límite antes de contabilización/conversión. El escenario de banco solo comprueba que no acepta el importe y no afirma una persistencia bancaria.
- Paralelismo: fixtures de app/base independientes; las pruebas relacionadas ejecutadas juntas con xdist (26 passed).
- Calidad: Black (127), Ruff, Flake8, mypy, pydocstyle y Pylint 10/10 enfocados pasan; `git diff --check` pasa. Sin cambios productivos ni mutation testing manual.
- Conteo: REFACTOR 14; 14→14. Commit: `747306cb`.

### Revisión individual: `tests/test_import_party_consistency_1535.py`

- Módulo: importación de compras/ventas; coherencia del tercero entre filas de un mismo documento (#1535).
- Dependencias: `entorno_contable_aislado` aporta compañía, períodos, ítems y terceros de referencia; adapter de transacción configurado para validar campo de tercero.
- Línea base: 2 passed en 8.16 s. Final: 2 passed en 7.94 s con xdist. Archivos relacionados de roles de tercero y consistencia de cabecera: 25 passed en 12.67 s.
- KEEP (2): se conservan rechazo de terceros distintos y aceptación del mismo tercero en todas las filas; representan resultados opuestos del mismo contrato, no redundancia.
- REFACTOR (2): el caso de conflicto exige el diagnóstico completo `tercero`, fila 2 y referencia de documento; el caso válido exige lista vacía de conflictos en vez de una negación de búsqueda demasiado permisiva.
- Cálculos: cantidad/precio son datos mínimos para construir filas y no se afirma su importe ni efecto financiero. No hay cálculo fiscal o contable.
- Aislamiento/paralelo: base de datos aislada por prueba; fixtures sin mutaciones compartidas. xdist y grupo relacionado pasan.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle y Pylint 10/10; `git diff --check` pasa. No hubo cambios productivos ni mutation testing separado.
- Conteo: KEEP 2, REFACTOR 2; 2→2. Commit: `38da36a2`.

### Revisión individual: `tests/test_import_recovery_atomic_claim.py`

- Módulo: importaciones; atomicidad e idempotencia al recuperar lotes expirados (#1669).
- Dependencias: app SQLite file-backed por `tmp_path`, dos threads/contexts independientes, `Barrier` que alinea ambas lecturas iniciales y monkeypatch de la lectura de lotes solo como sincronización de la carrera.
- Línea base: 3 passed en 9.64 s. Final: 3 passed en 10.00 s; junto con recuperación sin `started_at` y corte UTC: 6 passed en 13.12 s.
- KEEP (3): competición de dos recuperaciones produce exactamente un timeout; repetición secuencial es idempotente y deja estado fallido; un lote dentro del corte sigue en ejecución.
- REFACTOR: el reintento de `OperationalError: database is locked` dejó de relanzar la pareja completa (lo que podía ocultar el resultado ganador o producir `[0, 0]`). Ahora solo reintenta los workers fallidos tras concluir la carrera inicial; la barrera sincroniza únicamente las dos primeras lecturas. La fecha vencida se genera como UTC sin tz, coherente con la columna DateTime naïve y el reloj del servicio.
- Assertions/contrato: los conteos observables `[0, 1]`, un solo error `SYSTEM_TIMEOUT`, transición del lote a estado 7, idempotencia `0` en la segunda recuperación y preservación del lote reciente detectan duplicación o transición indebida.
- Cálculos: no aplica; son estados, concurrencia y persistencia de errores.
- Paralelismo: base file-backed única por `tmp_path` de prueba; sesiones por thread y limpieza en `finally`; grupo xdist completo pasa.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle y Pylint 10/10; `git diff --check` pasa. Sin cambios productivos. Mutation testing manual no ejecutado; duplicación produce error count 2 y/o conteo `[1,1]`, que los asserts detectan.
- Conteo: KEEP 3, REFACTOR helpers/fixture; 3→3. Commit: `93ff9372`.

### Revisión individual: `tests/test_import_recovery_missing_started_at.py`

- Módulo: importaciones; recuperación de lotes sin timestamp y abandono del worker tras perder la propiedad (#1203).
- Dependencias: ambos casos usan `entorno_contable_aislado`, incluyendo compañía cacao, y entidades `ImportBatch`/errores en SQLite separada por prueba.
- Línea base: 2 passed en 8.60 s. Final: 2 passed en 11.19 s; junto con recuperación atómica y corte UTC: 6 passed en 16.12 s.
- KEEP (2): lote `status=4, started_at=None` debe ser recuperado; worker sin propiedad `status=7` no puede alcanzar persistencia ni alterar el estado terminal.
- REFACTOR (2): eliminada preparación condicional de moneda/compañía en la app compartida; la fixture aislada ahora es la única fuente de datos. El número de lotes recuperados exige exactamente 1 (antes aceptaba cualquier valor >=1, incluyendo recuperación ajena al caso).
- Alcance interno: el segundo caso llama intencionalmente `_process_document` para situar al worker entre la reclamación inicial y la persistencia, tras ganar recovery. El adaptador espía únicamente la frontera `persist_document`; el contrato observable es que no se persisten documentos financieros tardíos. Esta seam privada es necesaria para reproducir la interleaving sin simular el guard.
- Cálculos: no aplica; se protegen estado terminal e idempotencia, sin importes.
- Paralelismo: bases aisladas, ninguna dependencia con orden ni datos compartidos; grupo xdist pasa.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle y Pylint 10/10; `git diff --check` pasa. Sin modificaciones productivas ni mutation testing manual; el test detecta cualquier llamada a `persist_document` y estado no terminal.
- Conteo: KEEP 2, REFACTOR 2; 2→2. Commit: `7cc04ed7`.

### Revisión individual: `tests/test_import_recovery_utc_cutoff.py`

- Módulo: importaciones; recuperación de lote según antigüedad calculada en UTC (#1671).
- Dependencias: fixture `entorno_contable_aislado`; reloj sustituido por subclase determinística que representa 2026-11-01 21:00 UTC y 15:00 local.
- Línea base: 1 passed en 7.67 s. Final: 1 passed en 9.63 s; junto con los otros dos archivos de recuperación relacionados: 6 passed en 12.00 s.
- KEEP (1): con el reloj fijado, 16:00 UTC es anterior al corte de cuatro horas 17:00 y debe recuperarse; 19:00 UTC es reciente y debe permanecer en estado 4.
- REFACTOR: la prueba ahora usa base/app SQLite aislada y deja de crear moneda/compañía estática en la app compartida. Se comprueba además que el lote vencido termina en estado 7 con `started_at=None`.
- Cálculo independiente: 21:00 UTC − 4 h = 17:00 UTC; 16:00 < 17:00 (vence) y 19:00 > 17:00 (sigue activo). Un corte erróneo basado en 15:00 local sería 11:00 y dejaría sin recuperar incluso el lote vencido de 16:00, haciendo fallar el conteo esperado de uno.
- Aislamiento/paralelo: reloj fijo y DB por prueba; no depende del huso horario de ejecución ni de datos de otros tests. Grupo relacionado xdist pasa.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. Sin cambios productivos ni mutation testing manual; el lote de 19:00 es el control que detecta corte mal calculado.
- Conteo: KEEP 1, REFACTOR de fixture/assertions; 1→1. Commit: `5ef70aa2`.

### Revisión individual: `tests/test_import_required_whitespace.py`

- Módulo: importación del catálogo contable; campos obligatorios con valores nulos, vacíos o solo whitespace (#1052).
- Dependencias: únicamente `ChartOfAccountsAdapter`; no requiere DB, filesystem, mocks ni fixtures.
- Línea base: 3 passed en 7.74 s. Final: 3 passed en 8.20 s con xdist.
- REFACTOR (2): los dos escenarios negativos ahora son una familia parametrizada con IDs explícitos (`solo-espacios`, `vacios-y-espacios`) y exigen exactamente los tres errores de campo faltante, no fragmentos ni conteo. KEEP (1): fila con código/nombre/clasificación válidos no genera errores.
- Contrato: espacios ordinarios y tabulación se consideran faltantes; combinaciones de `None`, cadena vacía y espacios producen el mismo resultado por cada campo obligatorio. No verifica estructuras privadas ni persistencia.
- Cálculos: no aplica.
- Paralelismo: adaptadores nuevos en cada llamada y solo datos inmutables; no existe estado compartido.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. Sin cambios productivos ni mutation testing manual; mutar el trim o eliminar un required field invalida la lista exacta.
- Conteo: KEEP 1, REFACTOR 2; 3 casos iniciales→3 casos parametrizados/finales (dos funciones negativas consolidadas en una familia; sin pérdida de escenario). Commit: `70685b36`.

### Revisión individual: `tests/test_import_serial_validation.py`

- Módulo: importaciones de documentos de inventario; reglas de seriales para DeliveryNote y PurchaseReceipt, validación de borradores y conversión de UOM.
- Dependencias: fixture SQLite aislada `entorno_contable_aislado`; datos `Item`, `Party`, `CompanyParty`, `SerialNumber`, `UOM` y `ItemUOMConversion` creados por cada caso.
- Línea base: 9 passed en 12.06 s. Final del archivo: 9 passed en 12.43 s mediante `pytest -n auto`; junto con `tests/test_import_template_serial_column.py`: 14 passed en 15.11 s.
- REFACTOR (9): todas las pruebas ahora usan la base aislada; errores de dominio se verifican con mensajes completos y el caso válido requiere ausencia de errores. `_fila` obtiene el ID real del tercero; antes usaba códigos como `CLI001`/`PRV001`, lo que agregaba errores de tercero que las comprobaciones por fragmentos ocultaban. El caso de duplicidad prepara un serial existente/disponible para aislar la duplicidad de la regla de disponibilidad. Se eliminó la aserción de configuración privada `serial_allow_transfer`; los dos casos de recepción verifican el rechazo observable.
- KEEP: se conservan los nueve escenarios de cantidad serializada, serie requerida, serie de otro artículo, borrador con cantidad inválida, serial entregado, duplicado intra-documento, recepción de serial entregado, recepción de serial existente y conversión de UOM.
- Cálculos: en el caso de UOM, 2 CAJA × 0.5 UND/CAJA = 1 UND base; una unidad serializada debe ser válida. Sin importes monetarios.
- Paralelismo: cada caso usa base temporal aislada; identificadores de serial/artículo/documento tienen sufijo UUID. La corrida con xdist y la prueba de plantilla relacionada pasan.
- Hallazgo de calidad: las assertions permisivas permitían que casos de entrega pasaran con un tercero inválido. Se corrigieron los datos de prueba y se exige el único error esperado. No se modificó código productivo.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. Mutation testing manual no ejecutado.
- Conteo: KEEP 9, REFACTOR 9, MERGE/REMOVE/REPLACE/ADD 0; 9→9.
- Commit: `beb8efb4` (`test: precisa validación de series importadas`).

### Revisión individual: `tests/test_import_smart_select_invalidation.py`

- Módulo: importación de terceros y refresco del selector de datos maestros (#1900).
- Dependencias: fixtures `app`, `entorno_contable` y `reference_users`; `ImportBatch`, `Party`/`CompanyParty`; Redis solo para el escenario marcado `cache`.
- Línea base: 2 passed, 1 skipped en 8.48 s. Final: 2 passed, 1 skipped; junto con `tests/test_cache_user_isolation.py`: 2 passed, 2 skipped en 12.29 s. Los skips corresponden a escenarios Redis no disponible en este entorno.
- KEEP (2): tras persistencia confirmada se invalida el espacio del selector y el tercero aparece; sin Redis, una búsqueda posterior observa también el dato nuevo. El test de Redis conserva la comprobación de que una respuesta previamente cacheada deja de ocultar el tercero cuando ese backend está habilitado.
- REFACTOR (1): limpieza del tercero importado y del lote ahora está en `finally`, con rollback previo, por lo que una assertion fallida no deja estado persistente en la app compartida. Se conservaron las llamadas a `_process_document` como seam del worker para alcanzar la frontera post-commit que dispara invalidación; `persist_document` se sustituye para controlar el dato persistido.
- Cálculos: no aplica. Comportamiento verificado: invalidación de cache y visibilidad por compañía.
- Paralelismo: identificadores de tercero generados con UUID; limpieza de filas completadas aun ante fallo. xdist pasó; los casos Redis no corren sin servicio/configuración Redis.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. Mutation testing manual no ejecutado. Sin cambios al código productivo.
- Conteo: KEEP 2, REFACTOR 1, MERGE/REMOVE/REPLACE/ADD 0; 3→3.
- Commit: `19994c80` (`test: asegura limpieza tras invalidar selector`).

### Revisión individual: `tests/test_import_source_line_relations.py`

- Módulo: importaciones S2P; identificación de línea de origen, capacidad pendiente, seguridad al persistir y `DocumentRelation`.
- Dependencias: `entorno_contable` para base de datos y tercero/artículo/proveedor; dos escenarios de orden usan base SQLite aislada. Casos crean órdenes, líneas, recepciones, relaciones y lotes.
- Línea base: 16 passed en 11.20 s. Final: 16 passed en 12.30 s; con `tests/test_purchase_order_source_capacity_1333.py` y `tests/test_receipt_quantities_against_po.py`: 18 passed en 16.67 s.
- REFACTOR (15): diagnósticos de validación ahora comprueban frases completas; datos negativos de tercero/artículo son válidos en sí mismos para no pasar por errores de elegibilidad o existencia; verificaciones de resultados válidos expresan ausencia de errores; regex de aborto durante persistencia delimita el mensaje completo. El caso de cantidades inválidas describe que la prevalidación por fila rechaza la entrada y el agregador la omite sin fallar. Se eliminó la dependencia de parámetros de helper que solo transportaban la fixture; la fixture queda declarada en cada caso para sembrar el contexto. Se conservó como seam la recolección interna de errores del lote porque el contrato del caso exige observar los `ImportBatchError` persistidos.
- KEEP (1): persistencia de la recepción conserva la relación con los IDs exactos de orden y líneas, verificando cantidad comercial y cantidad base.
- Contratos/cálculos: fila sin `linea_origen_id` rechazada; ID perteneciente a otro documento o una referencia ambigua rechazada; cantidad excesiva rechazada tanto dentro de un documento como al combinar documentos; relaciones activas a recepciones draft no consumen capacidad; solo documentos fuente aprobados, de la compañía/tercero correctos y del artículo correspondiente son aceptados; posteo falla cerrado si cambia la identidad entre preflight y persistencia; compras desde solicitud conservan vínculo opcional o explícito. Cálculo independiente: línea fuente de 5 UND; 3+3=6 UND excede por 1; consumo draft de 4 UND se excluye y deja 5 UND disponibles para la solicitud de 3 UND.
- Hallazgo de calidad: las assertions por fragmentos no distinguían los diagnósticos pretendidos de errores extra; los escenarios ahora aíslan las condiciones de negocio para las reglas de tercero y artículo. No se modificó código productivo.
- Paralelismo: sufijos UUID para artículos/terceros agregados; las filas financieras conservan contexto de compañía explícito. xdist pasó en archivo y en grupo relacionado.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. Mutation testing manual no ejecutado.
- Conteo: KEEP 1, REFACTOR 15, MERGE/REMOVE/REPLACE/ADD 0; 16→16.
- Commit: `6723bb9f` (`test: endurece relaciones de línea origen`).

### Revisión individual: `tests/test_import_supplier_validation.py`

- Módulo: importación de órdenes de compra; elegibilidad del proveedor por estado, rol y vínculo activo con compañía (#1057).
- Dependencias: `entorno_contable` siembra compañía, moneda, fecha abierta y artículo; `_create_party` crea proveedor/cliente y vínculo por caso con sufijo UUID.
- Línea base: 6 passed en 8.21 s. Final: 6 passed en 10.86 s; junto con `tests/test_purchase_order_approval_supplier.py` y `tests/test_purchase_rfq_supplier_role.py`: 35 passed en 18.50 s.
- REFACTOR (6): se eliminaron assertions triviales `entorno_contable is not None` manteniendo la fixture como setup; casos inválidos exigen el diagnóstico completo y la excepción de construcción exacta; el caso válido requiere cero errores. Se usa una constante para el mensaje funcional compartido.
- KEEP: los tres motivos de inelegibilidad siguen separados por parametrización (`wrong-role`, tercero inactivo, vínculo de compañía inactivo); además se conserva proveedor válido, ID desconocido y tercero ausente. Cada rechazo se evalúa tanto en prevalidación como al construir el documento.
- Contratos/cálculos: el tercero usado por una orden debe existir, estar activo, tener rol supplier y vínculo activo con la compañía; la creación debe fallar de forma cerrada aunque se omita prevalidación. No hay cálculo contable/monetario objeto de estas pruebas.
- Paralelismo: entidades con códigos aleatorios por caso; fixture de entorno por worker; xdist pasó.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. Mutation testing manual no ejecutado. Sin cambios productivos.
- Conteo: KEEP 0, REFACTOR 6, MERGE/REMOVE/REPLACE/ADD 0; 6→6.
- Commit: `7166ec72` (`test: precisa elegibilidad de proveedor importado`).

### Revisión individual: `tests/test_import_template_locale_isolation.py`

- Módulo: importaciones; idioma por petición, descarga de plantillas CSV/XLSX/ODS sin archivos temporales compartidos (#1678).
- Dependencias: app autenticada, módulo Imports habilitado de forma temporal y restaurado en `finally`, fixture de instancia temporal; `openpyxl` para leer XLSX. ODS se inspecciona con `zipfile` de Python.
- Línea base: 8 passed en 8.87 s. Final del archivo: 8 passed en 8.40 s; junto con `tests/test_import_template_serial_column.py`: 13 passed en 9.64 s.
- REFACTOR (1): caso parametrizado de entregas binarias ahora verifica que `content.xml` del ODS contiene el encabezado esperado; antes solo verificaba firma ZIP y un paquete sin contenido podía pasar. La rama XLSX conserva la lectura de workbook y chequeo de A1. Se hizo explícito el valor del idioma en el closure por iteración; la fixture se aliasó para evitar colisión Pylint con el nombre inyectado. Las exclusiones de lint para accesos protegidos y propagación de errores de threads explican las seams de concurrencia.
- KEEP (7): CSV devuelve encabezados por locale y no deja archivos en instancia; descargar con `instance_path` inexistente funciona; workbook XLSX conserva MIME/attachment/cabecera; dos hebras concurrentes reciben contenido independiente; estado de módulo ausente/deshabilitado/habilitado se restaura al fallar el contexto.
- Contratos/cálculos: cambio de idioma afecta las columnas; archivos descargables tienen MIME, attachment y contenido; la generación concurrente no comparte payload; el módulo Imports vuelve a su presencia/estado previo. Sin cálculos financieros.
- Paralelismo: la ruta estática se verifica con xdist; la prueba de carrera interna usa `Barrier`, timeout acotado y estado por hebra. Identidad de idioma capturada por closure; no hay disco compartido.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. Mutation testing manual no ejecutado. Los skips Desktop están condicionados por `CACAO_ACCOUNTING_DESKTOP` y documentados en la prueba; no se añadieron exclusiones.
- Conteo: KEEP 7, REFACTOR 1, MERGE/REMOVE/REPLACE/ADD 0; 8→8.
- Commit: `f612eb81` (`test: verifica contenido de plantilla ODS`).

### Revisión individual: `tests/test_import_template_serial_column.py`

- Módulo: importación; contrato de cabeceras de serie de artículo frente a serie de numeración (#1061).
- Dependencias: adaptador transaccional ligero, normalizador de cabeceras localizadas y `ImportService`; sin DB ni archivos.
- Línea base: 5 passed en 8.77 s. Final junto con prueba de generación/locale relacionada: 13 passed en 17.69 s.
- KEEP (4): en español/inglés, la cabecera visible canonicaliza a `numero_serie` y no a `serie`; las cabeceras de plantilla no producen errores `PROHIBITED_COLUMN`.
- REFACTOR (1): escenario `serie` reservada fuera del esquema de seriales ahora exige un único diagnóstico prohibido con `field_name="serie"` y mensaje esperado exacto; ya no acepta cualquier error prohibido como sustituto.
- Contrato: un template de ítem serializado se puede reimportar conservando la identidad de columna; la palabra reservada sola sigue rechazada cuando el adaptador no declara soporte de serie. Sin cálculo financiero.
- Alcance interno: usa `_collect_header_errors` para probar de forma unitaria la regla de columna, evitando montar lector/archivo/DB. Se documenta la supresión Pylint local por ser la función enfocada de la prueba.
- Paralelismo: no hay estado mutable global ni dependencia entre locales; xdist pasó con archivos relacionados.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. Mutation testing manual no ejecutado. Sin cambios productivos.
- Conteo: KEEP 4, REFACTOR 1, MERGE/REMOVE/REPLACE/ADD 0; 5→5.
- Commit: `15392c3a` (`test: precisa diagnóstico de serie importada`).

### Revisión individual: `tests/test_import_unsupported_record_type.py`

- Módulo: importaciones; rechazo de tipos sin adaptador en alta, carga y detalle (#1661).
- Dependencias: app autenticada, fixture `entorno_contable`, módulo Imports y permisos de roles; `ImportBatch`/`Modules` se escriben temporalmente y una fixture autouse restaura estado y permisos. Requests CSV en memoria.
- Línea base: 7 passed en 13.42 s. Final: 7 passed en 14.32 s (2 `LegacyAPIWarning` de Flask-SQLAlchemy al renderizar detalle/upload).
- KEEP (5): cuatro estados del módulo (`ausente`, `NULL`, `false`, `true`) distinguen existencia/default/enabled y comprueban restauración; upload de lote con tipo inválido rechaza y conserva status/path.
- REFACTOR (2): la creación ya verifica ausencia del lote por su tipo UUID, no por el conteo global de filas (que podía cambiar por trabajo ajeno); el detalle requiere además que el tipo solicitado aparezca en la respuesta, no solo HTTP 200.
- Contratos: un tipo sin adaptador no crea lote; upload no almacena archivo ni altera el estado; un lote legado con tipo inválido puede abrir su página de detalle sin disparar preview/adaptador. La fixture preserva existencia, `enabled`, `default` y permisos.
- Cálculos: no aplica. Paralelismo: tipos de alta con sufijo UUID; lote temporal eliminado en `finally`; módulo/permisos restaurados en teardown. xdist pasó.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. Mutation testing manual no ejecutado. Skip de rutas de import en Desktop permanece condicionado y documentado. Sin modificaciones productivas.
- Conteo: KEEP 5, REFACTOR 2, MERGE/REMOVE/REPLACE/ADD 0; 7→7.
- Commit: `8c469699` (`test: afirma rechazo de tipos sin adaptador`).

### Revisión individual: `tests/test_import_validation_translations.py`

- Módulo: importaciones y soporte multilingüe; tres mensajes visibles deben tener traducción inglesa en el catálogo compilado (#2070/#2073/#2074).
- Dependencias: archivo `messages.mo` del repositorio y `gettext.GNUTranslations`; no requiere app, DB, locale de proceso ni mocks.
- Línea base: 1 passed en 8.65 s. Final: 1 passed en 8.48 s, incluso ejecutada desde `/tmp` con ruta absoluta.
- REFACTOR (1): la ruta del catálogo se resuelve desde `Path(__file__)` en vez del directorio de trabajo; el test deja de depender de que el runner invoque pytest desde la raíz.
- KEEP: se preservan las tres traducciones exactas y su catálogo binario compilado. No se derivan expectativas desde el `.po` ni desde la misma función de producción.
- Contrato/cálculos: verifica traducciones exactas de validación booleana `enabled`, subtipo documental y tipo de pago. Sin cálculo contable.
- Paralelismo: solo lectura del catálogo, sin estado mutable; xdist pasa.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. Mutation testing manual no ejecutado. Sin cambios productivos.
- Conteo: KEEP 0, REFACTOR 1, MERGE/REMOVE/REPLACE/ADD 0; 1→1.
- Commit: `1c4a0ed9` (`test: desacopla traducciones del cwd`).

### Revisión individual: `tests/test_import_worker_commit_lease.py`

- Módulo: recuperación de importaciones; un commit interno del adaptador renueva el lease y recovery no reclama un lote mientras el worker conserva una transacción abierta.
- Dependencias: DB, aplicación Flask aislada en archivo SQLite y dos hebras coordinadas con eventos; el archivo está marcado `database`.
- Línea base: 2 passed en 9.62 s. Final: 8 pruebas del archivo y recuperación relacionadas pasaron con xdist (14.72 s).
- REFACTOR (2): se eliminó la aserción sobre `_expired_batch_ids` y se verifica el `started_at` persistido exacto. El tiempo de corte se fija para que la prueba no dependa del reloj de pared; el escenario usa lease de 5 h frente al vencimiento de 4 h. Se añadieron limpiezas para filas temporales en DB compartida externa.
- KEEP: se conservan ambos contratos: commit interno renueva el lease y la recuperación espera la transacción real del worker. El intento de recuperación retorna sin reclamar mientras el worker sostiene el lock; tras el commit queda una sola evidencia `WORKER_DOCUMENT`.
- Cálculos: lease inicial `lease_time - 5 h` está vencido bajo el umbral configurado de 4 h; renovación a `lease_time` lo deja vigente. Sin importes monetarios.
- Paralelismo: coordinación por `Event`, esperas con timeout, DB temporal SQLite y cleanup en `finally`; pruebas relacionadas de recuperación pasaron con xdist. Backend externo no fue ejercitado en esta corrida local.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. Mutation testing manual no ejecutado. Sin cambios productivos.
- Conteo: KEEP 0, REFACTOR 2, MERGE/REMOVE/REPLACE/ADD 0; 2→2.
- Commit: `de381566` (`test: fija reloj del lease concurrente`).

### Revisión individual: `tests/test_import_zero_exchange_rate_1382.py`

- Módulo: importación de órdenes de compra; una tasa cero declarada no se trata como campo omitido ni activa silenciosamente el histórico.
- Dependencias: adaptador registrado en Imports, app/DB compartida del worker y `entorno_contable` (tasa USD→NIO de 36.50 para 2026-05-01).
- Línea base: 4 passed en 10.02 s. Final: 4 passed en 9.94 s.
- REFACTOR (3 instancias): los tres escenarios de tasa cero ahora exigen el mensaje de dominio exacto; se quitó una comprobación estructural de tipo de adaptador. Se documentó la supresión Pylint local para el helper protegido que esta unidad prueba.
- KEEP (1): sin tasa explícita se conserva la conversión histórica USD→NIO de 36.50; la fecha del documento es 2026-05-10 y la fixture provee la tasa del 2026-05-01.
- Contrato/cálculos: tanto alias `tipo_cambio` como `exchange_rate` rechazan valor numérico 0; cero explícito prevalece sobre un valor alterno positivo en el campo secundario. No se recalcula importe monetario.
- Paralelismo: no se crea estado propio; ejecución con xdist pasó. Sin cambios de producto.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. Mutation testing manual no ejecutado.
- Conteo: KEEP 1, REFACTOR 3, MERGE/REMOVE/REPLACE/ADD 0; 4→4.
- Commit: `dfebd0d1` (`test: precisa rechazo de tasa cero importada`).

### Revisión individual: `tests/test_incoterm_catalog_policy.py`

- Módulo: logística/Incoterms; el catálogo activo es la fuente para opciones y validación de términos.
- Dependencias: app y SQLite en memoria aislados por archivo; tabla `Incoterm`; funciones públicas `incoterm_options` y `validate_incoterm`.
- Línea base: 3 passed en 10.16 s. Final: 3 passed en 10.37 s.
- KEEP (3): catálogo ausente, catálogo solo inactivo, y selección/rechazo dentro de un catálogo mixto. Se conservaron escenarios funcionalmente distintos.
- REFACTOR (3 assertions): la excepción ya requiere el texto de dominio exacto para EXW/versión 2020, evitando que una excepción distinta satisfaga la prueba. Se documentó en el módulo la regla Pylint sobre argumentos fixture.
- Contratos: sin catálogo no se ofrece ni acepta un valor estático; solo códigos activos aparecen disponibles; la versión predeterminada 2020 participa en la validación. Sin cálculos contables/financieros.
- Paralelismo: DB SQLite en memoria por test con teardown y dispose; `pytest -n auto` pasó. Sin cambios productivos.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. Mutation testing manual no ejecutado.
- Conteo: KEEP 0, REFACTOR 3, MERGE/REMOVE/REPLACE/ADD 0; 3→3.
- Commit: `aebba617` (`test: precisa validación del catálogo Incoterm`).

### Revisión individual: `tests/test_incoterm_form_render.py`

- Módulo: formularios de O2C/S2P; selección de Incoterm activa en orden de venta y orden de compra.
- Dependencias: app autenticada del worker, fixture contable y DB SQLAlchemy compartida.
- Línea base: 1 passed en 9.63 s. Final, junto con política del catálogo: 4 passed en 12.36 s.
- REFACTOR (1): sustituidos códigos fijos por códigos aleatorios únicos para evitar colisiones/eliminación de filas preexistentes; el cleanup ahora cubre el sembrado dentro del `try/finally`. Las assertions localizan el campo `incoterm_code`, exigen la opción activa y excluyen la inactiva en ambas páginas.
- Contratos: compra y venta renderizan el dropdown compartido con el término activo y no exponen términos inactivos. Sin cálculos contables.
- Paralelismo: UUID evita colisiones entre ejecuciones; cleanup de únicamente las filas creadas; xdist pasó con prueba de catálogo relacionada. Sin cambios productivos.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. Mutation testing manual no ejecutado.
- Conteo: KEEP 0, REFACTOR 1, MERGE/REMOVE/REPLACE/ADD 0; 1→1.
- Commit: `cf84863f` (`test: aísla opciones de Incoterm en formularios`).

### Revisión individual: `tests/test_initial_credentials.py`

- Módulo: CLI/bootstrap; resolución de credenciales por entorno, aliases, marcadores de test y ejecución de checks DB en CI.
- Dependencias: `resolver_credenciales_iniciales`, CLI Click (`version`) y `monkeypatch` de entorno; sin DB ni servicios externos.
- Línea base: 17 passed en 11.05 s. Final: 17 passed en 11.56 s.
- KEEP (6 casos): cuatro combinaciones ENV/FLASK_ENV y `dev`/`development`; carveout de credenciales para check DB de CI; `CACAO_TEST=0` con CLI explícitamente dev.
- REFACTOR (10 casos): ausencia de credenciales fuera de dev, credenciales predeterminadas configuradas en producción/testing, test marker, flags DB sin CI y CLI que no sobrescribe entornos ahora comparan el mensaje de error esperado, evitando que cualquier `ValueError` dé falso positivo. El escenario CLI dev además comprueba que FLASK_ENV queda establecido.
- REPLACE (1): comprobación directa de `_entorno_actual()` se sustituyó por invocar `version` con `ENV=prod` y verificar `FLASK_ENV=production`, un efecto observable de la CLI.
- Contratos: defaults solo con dev explícito; credenciales por aliases explícitos; marker/test y entorno prod impiden weak defaults; excepción limitada a `CI + CACAO_TEST + CHECK_DATABASE` sin entorno configurado; `--env dev` no debilita prod/testing. Sin cálculos financieros.
- Determinismo: cada escenario limpia los marcadores relevantes y monkeypatch revierte variables; xdist pasó. Sin cambios productivos.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. Mutation testing manual no ejecutado.
- Conteo: KEEP 6, REFACTOR 10, MERGE/REMOVE 0, REPLACE 1, ADD 0; 17→17.
- Commit: `5a1774b5` (`test: exige causa precisa al bloquear credenciales`).

### Revisión individual: `tests/test_inline_translation_tojson_1859.py`

- Módulo: plantillas/Jinja y cadenas traducidas en JavaScript inline; issue #1859.
- Dependencias: Jinja real de Flask, macro de botones de workflow, macro transaction grid y ruta real de detalle de confirmación; la ruta usa app y DB compartidas del worker.
- Línea base: 1 passed en 10.05 s. Final: 3 pruebas de este archivo y 2 de snapshot de confirmación relacionadas pasaron juntas (5 passed en 11.92 s).
- REPLACE (1): retiró búsqueda regex de texto fuente, lectura de tres archivos y afirmación de que existe `|tojson`; ahora el macro real se renderiza con una traducción que contiene apóstrofe y comillas, se parsean sus atributos HTML y se decodifican argumentos JS como JSON para demostrar que la traducción conserva su valor.
- ADD (2): comprobación independiente de placeholders serializados por el transaction grid y respuesta de la página real de confirmación `sent`, incluyendo ambos formularios de confirmación.
- Contrato: una traducción con ambos tipos de comillas no rompe los handlers inline `prompt`/`confirm` ni los placeholders Alpine; el detalle HTTP se mantiene funcional con el texto traducido. Sin cálculo contable.
- Paralelismo/aislamiento: las macros no escriben estado; página crea número de documento UUID, usa compañía/tercero de fixture y borra únicamente su confirmación en `finally`. xdist pasó con pruebas de snapshot relacionadas. Sin cambios productivos.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. Mutation testing manual no ejecutado; `json.loads` exige un string JS serializado y no acepta interpolación raw.
- Conteo: KEEP 0, REFACTOR 0, MERGE/REMOVE 0, REPLACE 1, ADD 2; 1→3.
- Commit: `c6e95375` (`test: valida traducciones inline renderizadas`).

### Revisión individual: `tests/test_internal_control_sql_detection.py`

- Módulo: controles internos/append-only; detector de sentencias SQL textuales que escriben tablas protegidas.
- Dependencias: función de detección compartida por el guard de SQL crudo; no usa DB, mocks ni fixtures.
- Línea base: 13 passed en 9.18 s. Final: 13 passed en 9.84 s.
- KEEP (13): 4 lecturas que proyectan nombres de columna `delete`/`update`, lectura con `SELECT *` y lectura de GL deben permitirse; 9 formas reales (`DELETE`, `UPDATE`, schema-qualified, `INSERT` con/sin INTO, `TRUNCATE`, CTE+DELETE y variantes MySQL `REPLACE`/multi-delete) deben bloquearse.
- Contrato: reconoce mutaciones sobre `roles_access`, `gl_entry` y `audit_trail` sin tratar referencias de columna como instrucciones; los controles de persistencia del guard se validan adicionalmente en `test_flow_evidence_append_only.py`. No cálculos contables.
- Determinismo: entrada literal, sin estado global y compatible con xdist; ambos lados del booleano están cubiertos. Sin cambios de prueba ni producto.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. Mutation testing manual no ejecutado.
- Conteo: KEEP 13, REFACTOR/MERGE/REMOVE/REPLACE/ADD 0; 13→13.
- Commit: ninguno para el archivo; solo se registra el progreso.

### Revisión individual: `tests/test_inventory_batch_company_scope.py`

- Módulo: Inventario/RBAC Cloud; aislamiento de lista, detalle, saldo y movimientos de lotes compartidos entre compañías.
- Dependencias: app y SQLite en memoria aislados, dos compañías, rol y usuario con acceso solo a Alpha, usuario sin permiso de consulta, Item/UOM, dos lotes y tres movimientos.
- Línea base: 2 passed en 9.32 s. Final con `tests/test_inventory_batch_posted_date_1413.py`: 4 passed en 11.31 s.
- KEEP (1): usuario autenticado sin permiso recibe 403 tanto en lista como detalle.
- REFACTOR (1): detalle de lote compartido demuestra por filas renderizadas que solo Alpha aparece; cantidad y saldo ahora se convierten a `Decimal` en vez de exigir la presentación interna de nueve decimales. También afirma cantidad del movimiento Alpha.
- Cálculo independiente: Alpha recibe 5 unidades a 10 NIO = saldo 5 unidades y 50 NIO. Beta tiene 70 unidades/700 NIO en el mismo lote y 9/90 en un lote solo Beta; ninguno debe filtrarse a la vista/lista del usuario Alpha y el lote solo Beta responde 404.
- Aislamiento/xdist: DB por prueba, códigos y documentos UUID, teardown dispone el engine; xdist y prueba relacionada pasaron. Sin cambios productivos.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. Mutation testing manual no ejecutado; el saldo esperado exacto detecta omisión de filtro de compañía.
- Conteo: KEEP 1, REFACTOR 1, MERGE/REMOVE/REPLACE/ADD 0; 2→2.
- Commit: `10b9d7d5` (`test: comprueba saldos visibles por compañía`).

### Revisión individual: `tests/test_inventory_batch_creation_race.py`

- Módulo: Inventario/atomicidad; carrera entre dos creaciones simultáneas del mismo lote para el mismo ítem (#2173).
- Dependencias: SQLite de archivo por test, dos workers de hilo con sesiones reales y `Barrier` tras validación para garantizar que ambos ven la clave disponible.
- Línea base: 1 passed en 7.47 s. Final junto con control de aislamiento de lotes: 3 passed en 11.01 s (2 casos relacionados de carrera/scope más el test de control company-scope).
- REFACTOR (1): el resultado de cada worker ahora conserva el error de dominio exacto y la consulta posterior al rollback; se comprueba que el perdedor puede seguir usando su sesión y ve el único lote ganador. El conteo final ya consulta `Batch` directamente, sin obtener el modelo desde el módulo de servicio. Engine cleanup se registra en finalizer.
- Contrato: de dos solicitudes concurrentes, exactamente una crea; la perdedora recibe `El lote 'LOTE-RACE' ya existe...`, puede consultar DB y la persistencia termina con una sola fila.
- Cálculos: no monetarios. Aislamiento/xdist: filename bajo `tmp_path`, sufijo UUID para item/company, sesiones removidas por hilo, barrera con timeout y engine finalizer. Sin cambios productivos.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. Mutation testing manual no ejecutado; omitir el manejo IntegrityError debería propagar error al executor y fallar el test.
- Conteo: KEEP 0, REFACTOR 1, MERGE/REMOVE/REPLACE/ADD 0; 1→1.
- Commit: `0f270038` (`test: verifica conflicto de carrera de lote`).

### Revisión individual: `tests/test_inventory_batch_posted_date_1413.py`

- Módulo: Inventario/stock; el saldo de lote disponible para una salida debe calcularse al corte de `posting_date` (#1413).
- Dependencias: app y DB compartidas del worker con fixture `entorno_contable`; Item/Batch/StockLedgerEntry creados con UUID y validador `validate_batch_serial`.
- Línea base: 2 passed en 7.85 s. Final junto con alcance y carrera de lotes: 5 passed en 11.88 s.
- REFACTOR (2): mensaje del rechazo retroactivo ahora es exacto; ambas pruebas eliminan sus datos de ledger, lote e ítem en `finally`, evitando residuos persistentes.
- Cálculo independiente: entrada de 10 unidades el 10-Nov y salida solicitada de 1 el 1-Nov → saldo a corte cero y rechazo. Entrada de 10 el mismo 1-Nov → saldo a corte 10 e ingreso de 1 aceptado (límite inclusivo). No se verifica importe monetario.
- Paralelismo: entidades con UUID y cleanup dirigido a filas creadas; las tres pruebas relacionadas de lotes pasaron con xdist. Sin cambios productivos.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. Mutation testing manual no ejecutado.
- Conteo: KEEP 0, REFACTOR 2, MERGE/REMOVE/REPLACE/ADD 0; 2→2.
- Commit: `0d05cd0a` (`test: limpia evidencia al validar fecha de lote`).

### Revisión individual: `tests/test_inventory_delivery_permissions.py`

- Módulo: Inventario/O2C; usuario de almacén con permiso de crear entregas sin permiso de lectura de Ventas, además de aislamiento por compañía (#1332/#2052).
- Dependencias: fixture SQLite en memoria por caso, usuario autenticado, compañías Alpha/Beta, pedido y línea de venta, terceros, artículo, bodega y período; clientes de prueba Flask y persistencia observable de DeliveryNote/DeliveryNoteItem/StockLedgerEntry.
- Línea base: 5 passed en 14.23 s.
- Clasificación: KEEP (1), REFACTOR (4); 5→5. La proyección del API ahora comprueba `pricing_redacted`; la respuesta del formulario comprueba ausencia observable del nombre, tarifa y total de la fuente en lugar de acoplarse al nombre de una clave JSON privada; la creación manual afirma rate e importe; el rechazo entre compañías comprueba ausencia de efectos persistidos.
- Contratos/cálculos: el endpoint logístico solo devuelve artículo/cantidad/UOM y omite precios e identidad comercial de la fuente; una entrega autorizada desde pedido conserva cliente, pedido e importe. En NIO, 5 × 12.50 = 62.50; en captura manual, 2 × 7.00 = 14.00. El POST Beta desde usuario solo autorizado para Alpha devuelve 403 y no persiste nota, línea ni movimiento de stock.
- Mutation check: se retiró temporalmente `exige_acceso_compania("inventory", company, "crear")`; el caso Beta falló porque obtuvo 200 en vez de 403. El guard se restauró inmediatamente y `git diff --exit-code -- cacao_accounting/ventas/routes.py` confirmó producto sin cambios.
- Validación final: archivo 5 passed en 14.47 s y nuevamente 5 passed en 14.03 s tras restaurar mutación; con `test_delivery_note_inventory_authorization.py` y `test_document_flow_delivery_note_lines.py`, 14 passed en 18.06 s. Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. IDs de fixture deterministas aislados por app/SQLite; xdist activo.
- Hallazgos: no se detectó defecto de producto. Sin eliminación ni cambio de cantidad de pruebas. No se requiere modificar producción.
- Conteo: KEEP 1, REFACTOR 4, MERGE/REMOVE/REPLACE/ADD 0; 5→5.
- Commit de prueba: `62966505` (`test: valida permisos de entregas de inventario`, `Refs: #1332, #2052`).
- Registro en commit documental separado de la prueba: este commit.

### Revisión individual: `tests/test_inventory_item_category_list.py`

- Módulo: Inventario/catálogo; la lista de artículos debe mostrar el nombre de la categoría asignada (#1944).
- Dependencias: `app`, `entorno_contable`, `authenticated_client`, SQLite base restaurada antes/después de cada caso por `contexto_de_aplicacion_por_prueba`, Item e ItemCategory persistidos con sufijo UUID. La ruta consultada es la vista HTTP de listado y el dato se contrasta en la fila que contiene el código.
- Línea base: 1 passed en 10.67 s. Final después de restaurar mutación: 1 passed en 8.70 s.
- Clasificación: KEEP (1); no se requieren cambios. La aserción de estado HTTP se complementa con el valor funcional en la fila, distingue el nombre de categoría del guion vacío y no inspecciona llamadas, esquema ni nombres de funciones privadas.
- Mutation check: se sustituyó temporalmente el render de la categoría por `-`; el test falló exactamente al buscar el nombre único de la categoría dentro de la fila. Plantilla restaurada; `git diff --exit-code -- cacao_accounting/inventario/templates/inventario/articulo_lista.html` confirmó diff productivo vacío.
- Cálculos: no aplica. El nombre y código usan UUID para evitar colisiones. La DB aislada de cada worker mantiene compatibilidad con `pytest -n auto`.
- Validación: Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. No hay cambios de prueba, helpers o fixtures; no se crea commit de prueba vacío.
- Conteo: KEEP 1, REFACTOR/MERGE/REMOVE/REPLACE/ADD 0; 1→1.
- Registro de auditoría: commit documental separado, asociado a esta revisión.

### Revisión individual: `tests/test_inventory_master_duplicate_codes.py`

- Módulo: Inventario/maestros; validación de UOM y bodega, alta válida, manejo de códigos duplicados y configuración de cuenta por compañía.
- Dependencias: app SQLite compartida por worker con snapshot restaurado por caso; admin autenticado; `inventory_account`, `inventory_master_cleanup` y `duplicate_inventory_codes` crean datos con códigos UUID y los limpian al final. Rutas POST de UOM y bodega; persistencia observada con SQLAlchemy.
- Línea base: 6 passed en 17.92 s. Final: 8 passed en 11.26 s.
- Clasificación: KEEP (4) las altas válidas y conflictos duplicados de UOM/bodega. REFACTOR (2) los dos rechazos por campos requeridos, parametrizados individualmente por `code` y `name`; ADD (2) escenarios que dejan válido el campo contrario, para que su fallo no oculte una validación rota. Conteo 6→8.
- Contratos: código/nombre requeridos con mensaje “Este campo es obligatorio.” y sin persistencia; UOM válida conserva código/nombre; bodega válida persiste compañía y relación de cuenta activa; duplicados devuelven error de dominio “El código ya está en uso.”, preservan la fila preexistente y no dejan configuración parcial.
- Mutation check: se cambió temporalmente el validador `DataRequired` de `FormularioUOM.name` a `Optional`; el caso `name` omitido devolvió 302 y el test falló donde esperaba la respuesta de validación 200. Se restauró `DataRequired`; diff de `cacao_accounting/inventario/forms.py` vacío.
- Cálculos: no hay importes ni cantidades financieras. Fixtures crean/limpian únicamente maestros y su configuración; UUID y snapshot por worker conservan aislamiento paralelo.
- Calidad: después de formatear y añadir supresión específica para `redefined-outer-name` de fixtures pytest, Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. El archivo completo se volvió a ejecutar después del experimento de mutación.
- Sin defecto productivo identificado; el cambio se limita a mejorar el test de required-field.
- Commit de prueba: `88c57d18` (`test: valida campos requeridos en maestros`, `Refs: #1739`).
- Registro documental: commit separado de la prueba.

### Revisión individual: `tests/test_inventory_pending_deliveries.py`

- Módulo: Inventario/O2C/document flow; lista y API de entregas pendientes desde pedidos aprobados, con proyección logística y aislamiento por compañía (#1332/#1515).
- Dependencias: app SQLite independiente por prueba, dos compañías y órdenes/líneas persistidas, usuario de Inventario con acceso solo a Alpha, cliente HTTP y rutas pública JSON/HTML. La fixture de escenario y cliente son locales a este archivo y se desmonta el engine al final.
- Línea base: 2 passed en 10.83 s. Final: 2 passed en 10.93 s; grupo con las rutas de entrega/autorización y cálculo de líneas: 14 passed en 18.26 s.
- Clasificación: REFACTOR (2), sin cambio en cantidad. La proyección verifica compañía, source type/IDs, documento, artículo, UOM y cantidades exactas; comprueba ausencia de campos comerciales/cliente en JSON y respuesta HTML. La página conserva enlace a Alpha y omite la orden Beta; el API Beta devuelve 403.
- Cálculo independiente: la orden Alpha tiene 5 UND aprobadas y no tiene notas destino; pendiente = 5 − 0 = 5 UND (también en UOM base). La orden Beta tiene 9 UND y no aparece para el usuario Alpha. Las tarifas/importe sembrados son datos de confidencialidad, no resultados numéricos esperados del sistema.
- Mutation check: se añadió temporalmente `rate` a la lista de campos publicados por la proyección logística; el API test falló en `assert "rate" not in line`. Se restauró el servicio; diff de `cacao_accounting/document_flow/service.py` vacío.
- Determinismo: códigos, compañías y usuario usan constantes dentro de una app SQLite nueva por test; no comparten filas entre workers. `pytest -n auto` permanece activo.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. No se encontraron defectos de producto.
- Conteo: KEEP 0, REFACTOR 2, MERGE/REMOVE/REPLACE/ADD 0; 2→2.
- Commit de prueba: `f82d068a` (`test: valida entregas pendientes de inventario`, `Refs: #1332, #1515`).
- Registro documental: commit separado de la prueba.

### Revisión individual: `tests/test_inventory_stock_entry_company_scope.py`

- Módulo: Inventario/RBAC Cloud; alcance de listados de movimientos y acceso a formularios/catálogos de compañía (#1173/#1176/#1543/#1828).
- Dependencias: fixture por test con SQLite en memoria, dos compañías y bodegas, dos movimientos y cuatro perfiles (lector, creador, sin permiso y admin); rutas HTTP Flask y catálogo Smart Select. Compañías, códigos, users y documentos llevan sufijo UUID; engine se dispone en teardown.
- Línea base: 10 passed en 13.31 s. Final: 10 passed en 12.81 s; junto con `test_search_select_company_filter.py` y `test_inventory_batch_company_scope.py`, 17 passed en 15.45 s.
- Clasificación: KEEP (7): listado por alcance implícito, filtro autorizado, compañía ajena 403, falta de permiso de consulta 403, admin con concesiones explícitas, filtro Beta del admin y permisos de lectura de ambos listados. REFACTOR (3): reemplaza llamadas directas a `_inventory_company_choices` por GET del formulario que muestra bodega autorizada y excluye la ajena, 403 HTTP real para el perfil sin permiso de alta y catálogo Smart Select de compañías autorizado para admin. Total 10→10.
- Contratos: usuario con grant de Inventario solo ve movimientos Alpha; la URL no amplía el grant; el admin Cloud ve ambas compañías por grants explícitos; el formulario para creador de Inventario usa el alcance de ese módulo, excluye warehouses de Beta; el usuario sin crear no abre formulario. El endpoint del selector devuelve exactamente las dos compañías autorizadas al administrador.
- Mutation check: retirar únicamente el guard de compañía explícito no cambió el resultado debido al guard independiente de corte contable. Retirar temporalmente ambos guards (`_apply_inventory_company_scope` y `_inventory_period_company`) hizo que la petición Beta devolviera 200 y el test falló, como se esperaba. Código productivo restaurado; diff de `cacao_accounting/inventario/services.py` vacío.
- Cálculos: no aplica; se verifican documentos por compañía, no saldos ni importes. No hay dependencia entre pruebas y `pytest -n auto` funciona.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. Sin defecto de producto.
- Conteo: KEEP 7, REFACTOR 3, MERGE/REMOVE/REPLACE/ADD 0; 10→10.
- Commit de prueba: `2f3d354f` (`test: valida alcance de movimientos de inventario`, `Refs: #1173, #1176, #1543, #1828`).
- Registro documental: commit separado de la prueba.

### Revisión individual: `tests/test_inventory_transfers_base_uom_1038.py`

- Módulo: reportes operativos/Inventario; movimientos de transferencia deben reportar cantidad y unidad base, no la cantidad/unidad comercial (#1038).
- Dependencias: fixture `entorno_contable_aislado` crea app y base SQLite exclusivas por test; se persisten UOM CAJA/UND, ítem, conversión, bodega, transferencia aprobada y línea; el servicio público del reporte devuelve filas y totales.
- Línea base: 1 passed en 9.75 s. Final: 1 passed en 9.95 s; agrupado con alcance de bodega y compañía de traslados: 5 passed en 12.71 s.
- Clasificación: REFACTOR (1), 1→1; se añadió a la fixture la conversión explícita CAJA1038→UND1038 de factor 12 y una derivación breve para que el dato persistido sea coherente con la premisa del caso. Conserva assertions exactas de fila y total.
- Cálculo independiente: 1 CAJA × 12 UND/CAJA = 12 UND. Una sola fila da total reportado de 12 UND. El reporte usa la cantidad canónica persistida; no valida valuación ni importes monetarios.
- Mutation check: se sustituyó temporalmente `source_qty_in_base_uom(line)` por `line.qty`; el caso falló al recibir 1.000000000 en vez de 12. El servicio se restauró inmediatamente y `git diff --exit-code -- cacao_accounting/reportes/services.py` confirmó producto sin cambios.
- Determinismo: app/DB y conversión específicas de la prueba; no existe orden compartido; xdist activo.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. No hay defecto de producto.
- Conteo: KEEP 0, REFACTOR 1, MERGE/REMOVE/REPLACE/ADD 0; 1→1.
- Commit de prueba: `10a3e662` (`test: fija unidad base del reporte de traslados`, `Refs: #1038`).
- Registro documental: commit separado de la prueba.

### Revisión individual: `tests/test_inventory_transfers_effective_warehouse.py`

- Módulo: reporte operativo de transferencias; filtros y valores usan almacenes efectivos de línea y, cuando faltan, heredan los de cabecera (#1729).
- Dependencias: `entorno_contable_aislado` crea DB SQLite exclusiva por prueba; se persisten warehouses, documento y una línea con UOM base, y se consulta `get_inventory_transfers`. El teardown de fixture remueve y dispone la base completa.
- Línea base: 2 passed en 9.81 s. Final: 2 passed en 10.62 s; con los casos de alcance y UOM del reporte, 5 passed en 14.01 s.
- Clasificación: REFACTOR (2), 2→2. Ambos casos dejan de eliminar manualmente `StockEntryItem`, `StockEntry` y warehouses; se descartan con la base aislada, evitando borrar evidencia/documentos para limpiar. Se afirma origen y destino de la fila tanto cuando prevalecen los datos de línea como cuando se heredan de cabecera; se elimina el importe sintético irrelevante.
- Contrato/cálculos: con source/target de línea LA/LB y cabecera HA/sin destino, filtrar por LA o LB devuelve la línea con almacenes LA/LB, y filtrar por HA no la incluye. Cuando ambos almacenes de línea se omiten, la misma fila hereda origen/destino de cabecera. Cantidad es 1 UND base en ambos casos; no se valida valoración ni importe.
- Mutation check: sustituir temporalmente el origen efectivo por `entry.from_warehouse` hizo fallar el caso de prioridad (obtuvo HA en vez de LA). Código productivo restaurado; sin diff en `cacao_accounting/reportes/services.py`.
- Determinismo: códigos de bodega/documento UUID y DB aislada por caso; ejecución xdist verificada.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. No se detectó defecto de producto.
- Conteo: KEEP 0, REFACTOR 2, MERGE/REMOVE/REPLACE/ADD 0; 2→2.
- Commit de prueba: `814651f3` (`test: filtra traslados por bodega efectiva`, `Refs: #1729`).
- Registro documental: commit separado de la prueba.

### Revisión individual: `tests/test_inventory_transfers_report_scope.py`

- Módulo: R2R/Inventario; el reporte de traslados solo incluye movimientos contabilizados y limita filas a la compañía y artículo solicitados (#1118).
- Dependencias: fixture `app` con SQLite restaurada por caso; se persisten UOM, artículo, tres estados de traslado (draft, submitted, cancelled), una segunda entidad y un traslado aprobado de esa compañía; consulta al servicio público `get_inventory_transfers`.
- Línea base: `.venv/bin/python -m pytest -n auto -q tests/test_inventory_transfers_report_scope.py` — 2 passed en 9.91 s.
- Clasificación individual: KEEP `test_reporte_excluye_transferencias_sin_contabilizar`, ampliada para afirmar el conjunto exacto de IDs de la compañía solicitada; REMOVE `test_reporte_etiqueta_la_cantidad_base_con_la_uom_base`, duplicada del contrato mejorado en `test_inventory_transfers_base_uom_1038.py`, que persiste explícitamente la conversión CAJA→UND factor 12. Conteo 2→1.
- Contrato y cálculo: para Alpha, entre un borrador, una transferencia aprobada, una anulada y una aprobada de Beta, el reporte de Alpha/artículo contiene exactamente la transferencia aprobada de Alpha. Cantidad esperada: 10 unidades base de la única línea publicada; total 10. Estado de salida `submitted`. No se calcula ningún importe financiero.
- Mutation check: se eliminó temporalmente del query `StockEntry.company == filters.company`; la prueba falló en `transfer_ids == {posted.id}` porque apareció el ID de Beta. El archivo productivo fue restaurado byte a byte y `git diff --exit-code -- cacao_accounting/reportes/services.py` pasó.
- Validación: archivo 1 passed en 10.35 s; con `test_inventory_transfers_base_uom_1038.py` y `test_inventory_transfers_effective_warehouse.py`, 4 passed en 12.58 s. Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. xdist permanece habilitado; la fixture aisla datos por caso.
- Hallazgos: no se detectó defecto de producto. La reducción elimina únicamente un duplicado, mientras se conserva la cobertura distinta de estado y compañía.
- Commit de prueba: `be30580a` (`test: acota traslados por compañía`, `Refs: #1118`).


### Revisión individual: `tests/test_inventory_turnover_idle_stock_1129.py`

- Módulo: Inventario/R2R; reporte de rotación por artículo y bodega (#1129) y promedio diario ponderado inclusivo (#1246). Issue #1129 define incluir cada artículo/bodega con existencia durante el rango, incluso sin movimientos; excluye stock cero sin actividad. Issue #1246 define saldo de cierre por día, incluyendo días sin movimientos. Ambos issues están cerrados como `fixed`.
- Dependencias: `entorno_contable_aislado` crea SQLite por caso; artículo, bodega, y `StockLedgerEntry` persistidos; `get_inventory_turnover` es la API de servicio bajo prueba. Sin mocks ni borrado de evidencia.
- Línea base: `.venv/bin/python -m pytest -n auto -q tests/test_inventory_turnover_idle_stock_1129.py` — 3 passed en 9.32 s.
- Clasificación individual: KEEP `test_rotacion_incluye_existencia_sin_movimientos_en_el_rango` (10 UND inmóviles aparecen con promedio 10 y ratio 0; cinco unidades entradas y luego agotadas quedan excluidas); KEEP `test_rotacion_conserva_salidas_del_rango` (salida 4 y promedio de stock verifican integración con movimientos); REFACTOR `test_rotacion_pondera_saldo_por_dias` para verificar explícitamente también `turnover_ratio`, que antes solo comprobaba cantidad de salida y denominador. Conteo 3→3.
- Cálculos independientes según contrato aprobado: junio 1–30: saldo 10 durante 9 días y 6 durante 21 días; `(9×10 + 21×6)/30 = 7.2`. Enero 1–31: saldo 0 por 29 días, 100 el día 30 y 90 el día 31; `(29×0 + 100 + 90)/31 = 190/31`. Ratio = salidas `10 / (190/31)` con Decimal. En el caso inmóvil no hay salidas; la existencia positiva 10 produce rotación 0. El stock que entra y sale antes del rango termina en saldo cero y no tuvo saldo durante el rango, por lo que se excluye.
- Mutation check: se cambió temporalmente el ratio de `outgoing_qty / average_stock` a `outgoing_qty`; el test ponderado falló con 10 en vez de `10/(190/31)`. Se restauró el servicio byte a byte y `git diff --exit-code -- cacao_accounting/reportes/services.py` pasó.
- Validación final: archivo y `tests/test_stock_cancellation_historical_cutoff.py`: 4 passed en 11.46 s con xdist. Black, Ruff, Flake8, mypy, pydocstyle, Pylint 10/10 y `git diff --check` pasan. Sin defectos de producto; no se modifica código productivo.
- Commit de prueba: `02a72bad` (`test: verifica ratio ponderado de inventario`, `Refs: #1129, #1246`).


### Revisión individual: `tests/test_inventory_uom_factor_validation.py`

- Módulo: Inventario/UOM; validación de configuración, parseo de formulario, escritura de artículo y conversiones directa/inversa (#1072, #1174, #1034; issues cerrados como `fixed`).
- Dependencias: fixture `catalogo_uom` crea una app Flask y SQLite en memoria aislada por caso, empresa/moneda/UOM/artículo; servicios de configuración y conversión reales. Los escenarios de conversiones heredadas insertan una fila directamente para representar datos que el alta actual habría rechazado.
- Línea base: 19 passed en 11.26 s con `pytest -n auto`; final 19 passed en 14.66 s. No hay cambios de casos/assertions; se añadió solo una supresión Pylint específica para el nombre pytest de la fixture inyectada, y se comprobó Pylint 10/10.
- Clasificación individual: KEEP los 19 casos recogidos. Las tres familias parametrizadas de factores no finitos validan servicio, parser y ausencia de persistencia, respectivamente; las conversiones directas/inversas para datos almacenados inválidos y el positivo finito prueban contratos separados. Se conservan cero/negativo, Infinity/NaN, precisión no representable y ambos extremos admitidos. No hay consolidaciones funcionalmente equivalentes.
- Cálculos auditados: 2 CAJA×12 UND/CAJA=24 UND; 24 UND÷12 UND/CAJA=2 CAJA; 3 CAJA×12=36 UND. Factor mínimo de Numeric(20,9): 0.000000001; máximo representable: 99999999999.999999999 (11 dígitos enteros y 9 decimales). 0.0000000001 tiene 10 decimales y se rechaza. No hay cálculos monetarios. Los límites máximos/mínimos se comprueban en validación; este archivo no pretende probar persistencia Numeric en PostgreSQL/MySQL.
- Assertions y atomicidad: errores se tipan como `InventoryServiceError`; el escritor debe rechazar el factor antes de dejar artículo o conversión en la sesión tras rollback. El positivo valida salida exacta en ambas direcciones y normalización a UOM base. No se encontraron expectativas incorrectas.
- Mutation testing: al retirar solo la guarda de finitud del factor, los 19 casos pasan porque la validación del resultado todavía evita devolver Infinity; al retirar solo la guarda del resultado, pasan porque la guarda del factor rechaza el registro Infinity. Esto es independencia de la implementación y no un falso positivo contractual: la prueba demuestra el rechazo observable. Al retirar ambas guardas, `test_conversion_persistida_no_finita_falla_de_forma_controlada` falló con `DID NOT RAISE`, mostrando que Infinity se habría devuelto. Restauré el código fuente byte a byte y `git diff --exit-code -- cacao_accounting/inventario/service.py` confirmó ausencia de cambios productivos.
- Determinismo: cada caso crea y dispone su propia app/engine SQLite; el archivo pasó con xdist. Sin estados globales compartidos ni dependencia de orden.
- Validación final: 19 passed; Black, Ruff, Flake8, mypy, pydocstyle y Pylint 10/10; diff productivo limpio. Se corrigió una advertencia real de Pylint sobre el fixture inyectado usando supresión local del archivo.
- Hallazgos: no se identificaron defectos de producto. No se eliminaron ni agregaron pruebas.
- Commit de prueba: `6a8fec52` (`test: aclara fixture pytest para Pylint`, `Refs: #1072, #1174, #1034`).


### Revisión individual: `tests/test_inventory_uom_read_permissions.py`

- Módulo: I2F/RBAC; acceso al catálogo global de unidades de medida en Cloud (#1926, issue cerrado `fixed`). El criterio aprobado exige `inventory.consultar`; no se limita por compañía porque UOM es global.
- Dependencias: fixture `uom_permission_scenario` crea app y SQLite por caso, módulo inventory activo, UOM única, dos usuarios/roles/grants; cliente HTTP Flask con sesión autenticada. No hay mocks. La sesión evita probar autenticación del login, pero el control de permiso corre por las rutas reales.
- Línea base: 3 passed en 9.40 s; final 3 passed en 11.44 s con `pytest -n auto`.
- Clasificación individual: REFACTOR los dos parámetros list/detail del usuario sin `view`; además de exigir HTTP 403, ahora comprueban que ni el código ni el nombre de la UOM aparezcan en el cuerpo. KEEP el usuario autorizado, que comprueba HTTP 200 y presencia del dato en ambas superficies. Conteo 3→3.
- Assertions: las dos denegaciones cubren rutas independientes; el control positivo distingue acceso autorizado de endpoints inexistentes y demuestra que la vista sí entrega el catálogo. No hay cálculos contables ni monetarios.
- Mutation check: se retiró temporalmente `verifica_permiso("inventory", "consultar")` de listado y detalle; ambos parámetros respondieron 200 en vez de 403 y fallaron. Guardas restauradas byte a byte; `git diff --exit-code -- cacao_accounting/inventario/routes.py` pasó.
- Determinismo: identificadores con UUID y base de datos SQLite exclusiva por fixture, destruida al terminar; xdist probado sin colisiones ni orden compartido.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle y Pylint 10/10 pasan; `git diff --check` limpio. Se agregó supresión Pylint específica para la fixture inyectada.
- Hallazgos: sin defectos de producto ni contratos ambiguos; sin cambios productivos.
- Conteo: KEEP 1, REFACTOR 2, MERGE/REMOVE/REPLACE/ADD 0; 3→3.
- Commit de prueba: `84e11a7a` (`test: protege lectura del catálogo UOM`, `Refs: #1926`).


### Revisión individual: `tests/test_inventory_valuation_invalid_company.py`

- Módulo: Admin/I2F; selección de compañía al configurar el método de valuación (#1866, issue cerrado `fixed`). GET/POST deben rechazar códigos desconocidos, mantener la página disponible y no cambiar ninguna compañía válida.
- Dependencias: `app` de sesión con estado SQLite restaurado por caso, `authenticated_client("admin")`, módulo admin activado, rutas HTTP reales y entidades de fixture (`alpha`, `cacao`). No hay mocks.
- Línea base: 3 passed en 8.41 s; final 3 passed en 10.62 s. Con `test_valuation_method_change.py` y `test_valuation_method_concurrency.py`, 5 passed y 1 omitido por requerir PostgreSQL dedicado; xdist activo.
- Clasificación: REFACTOR 3 casos, 3→3. El helper previo interpretaba HTML buscando `selected` en una posición fija tras `value`; se cambió por `HTMLParser`, limitado al `<select name="company">`, y ahora exige exactamente una compañía seleccionada. GET inválido confirma compañía válida y mensaje; GET válido confirma selección `cacao`; POST inválido confirma mensaje/selección válida y compara sin mutación el mapa completo de métodos antes/después.
- Contrato protegido: código inexistente no causa 500; la redirección deja accesible la configuración, ofrece una selección existente y hace visible el error. Un POST `valuation_method=fifo` para `NO_EXISTE` no modifica el método de `alpha`, `cacao` ni otra compañía. Un GET válido conserva el filtro solicitado. No hay cálculo contable o monetario.
- Mutation check: se deshabilitó temporalmente la guarda `selected_company not in company_codes`. GET propagó `ValueError` y el GET de seguimiento del POST también propagó la excepción; ambas pruebas fallaron. Código restaurado byte a byte y `git diff --exit-code -- cacao_accounting/admin/routes.py` pasó.
- Determinismo: compañía seleccionada por orden de códigos en lugar de asumir que es `cacao`; estado base restaurado por la fixture entre pruebas/workers. El parser valida semántica de selección, no el orden de atributos HTML.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle y Pylint 10/10; `git diff --check` limpio. Se añadió supresión acotada a los argumentos de fixture pytest. Sin defecto de producto ni cambios fuera de tests.
- Commit de prueba: `1ca566ae` (`test: valida compañía en valuación de inventario`, `Refs: #1866`).


### Revisión individual: `tests/test_item_category_search_value.py`

- Módulo: I2F/API Smart Select; el control de categorías debe enviar el ID de `ItemCategory` esperado por `item_category_id`/su FK (#1850, cerrado `fixed`).
- Dependencias: `app` compartida por worker, `authenticated_client("admin")`, una categoría con nombre UUID persistida y endpoint real `/api/search-select?doctype=item_category&q=...`. Sin mocks.
- Línea base: 1 passed en 7.27 s. Final: 1 passed en 9.16 s con `pytest -n auto`.
- Clasificación: REFACTOR único caso, 1→1. Se eliminó la fixture `entorno_contable` que no era necesaria para autenticación/consulta, y el `DELETE` manual en `finally`; `contexto_de_aplicacion_por_prueba` restaura la DB del worker después de cada test. Se añade assertion de `label` igual al nombre, manteniendo `value`/`id` iguales al ID.
- Contrato: buscar categoría activa por nombre devuelve JSON con `value` e `id` iguales a la clave que consume el formulario, mientras `label` conserva el nombre legible. La categoría usa nombre único y el endpoint/API no se confunde con otras opciones. Sin cálculos financieros.
- Mutation check: se cambió temporalmente solo el `value_field` de `item_category` de `id` a `name`; la prueba falló en `resultados[0]["value"] == categoria_id`, recibiendo el nombre de la categoría. `search_select.py` se restauró byte a byte; `git diff --exit-code -- cacao_accounting/search_select.py` pasó.
- Determinismo/xdist: nombre con UUID y base SQLite aislada por snapshot de worker; sin limpieza manual ni datos compartidos entre pruebas.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle y Pylint 10/10; test final en xdist exitoso. No hay defectos de producto.
- Commit de prueba: `18ec3400` (`test: valida ID de categoría en Smart Select`, `Refs: #1850`).


### Revisión individual: `tests/test_item_default_uom_request_lines_1847.py`

- Módulo: I2F/UOM; líneas documentales existentes bloquean cambiar la UOM base del artículo (#1847, issue cerrado `fixed`). Casos: solicitud de compra, cotización de venta y línea de landed cost.
- Dependencias: fixture `entorno_contable_aislado` con SQLite aislado por caso; UOM e ítem propios con UUID; proveedor seed `PRV001` para el landed cost. Sin mocks.
- Línea base: 3 passed en 8.93 s con `pytest -n auto`; final 3 passed en 8.82 s. El archivo relacionado `test_item_uom_base_frozen_1334.py` pasó 5 casos en 9.23 s.
- Clasificación: REFACTOR 3 casos, 3→3. Se parametrizó cada constructor junto con el modelo de línea correspondiente. Tras confirmar rechazo del servicio y del listener ORM, el test ahora revierte la sesión y verifica que el artículo conserva su UOM base y que la línea persistida mantiene cantidad `2` y su UOM original.
- Contrato: las líneas persistidas son evidencia histórica; no se puede reinterpretar la cantidad de un documento mediante el cambio posterior de UOM base. El rechazo del flush no cambia el artículo ni reescribe la línea. Solicitud y cotización almacenan `qty_in_base_uom=2`; landed cost almacena `qty=2`, `uom=base`, `rate=10` y `amount=20` (2×10). No se encontró resultado esperado incorrecto; no hay cálculo financiero bajo prueba fuera de la igualdad cantidad×tasa del fixture.
- Mutation check: quitar temporalmente `PurchaseRequestItem` de `_item_has_records()` hizo fallar el resultado funcional del servicio (`True` en vez de `False`). Quitar temporalmente la tabla de `_item_has_usage()` hizo fallar la expectativa de rechazo del flush (`DID NOT RAISE`). Ambos archivos productivos se restauraron byte a byte; no hay cambios productivos.
- Determinismo: UUID por caso, fixture de base aislada, sin archivos/puertos/estado global compartido. Validado con xdist en baseline y final.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle y Pylint 10/10; `git diff --check` limpio.
- Hallazgos: ninguno; los tres casos siguen siendo distintos por el tipo de documento y la superficie ORM de persistencia. Sin eliminaciones ni modificaciones al producto.
- Commit de prueba: `5ee9c35b` (`test: conserva UOM tras rechazo documental`, `Refs: #1847`).


### Revisión individual: `tests/test_item_delete_award_usage.py`

- Módulo: I2F/S2P; no borrar físicamente un artículo que ya está referenciado por una adjudicación (#2184). La prueba comprueba además la política transversal de RESTRICT para referencias a ítem y bodega.
- Dependencias: `entorno_contable_aislado` crea app/SQLite exclusiva; el test persiste un artículo no inventariable y una línea de adjudicación. No usa mocks. El test relacionado `test_restrictive_delete_guards.py` prueba rechazos reales de borrado de artículo y bodega por referencias persistidas.
- Línea base: 2 passed en 8.19 s; el test de inspección de metadata emitía `SAWarning` al recorrer `metadata.sorted_tables` por un ciclo entre tablas de caja chica. Final: 2 passed en 8.43 s, sin esa advertencia; test relacionado 1 passed en 8.29 s.
- Clasificación: REFACTOR el caso de adjudicación; KEEP el invariante de FK restrictivas. Conteo 2→2. El caso de adjudicación verifica que la conexión SQLite realmente tiene `foreign_keys=OFF`, espera el error de dominio del guard de artículo y confirma tras rollback que artículo y línea de adjudicación siguen presentes. La conexión vive en engine aislado y el pragma se restaura/verifica antes de teardown. El invariante ahora itera `metadata.tables.values()`, sin ordenamiento topológico ajeno al contrato ni warning de ciclos; exige que cada columna de referencia `item_code`, `warehouse` o `warehouse_code` tenga FK RESTRICT/NO ACTION.
- Contratos y cálculos: la adjudicación persistida no permite el borrado físico del ítem aun sin enforcement de FK SQLite, y el rechazo no elimina la evidencia. El test transversal mantiene la garantía de integridad referencial restrictiva en todas las tablas declaradas. En el fixture `qty=1`, `rate=10`, `amount=10` (1×10); no se verifican cálculos de producto ni se detectaron expectativas numéricas incorrectas.
- Mutation check: retirar únicamente `PurchaseQuotationAwardItem` del scanner específico sobrevivió porque el scanner genérico de FK también protege la misma referencia; esto confirma que la garantía observable no depende de una sola ruta interna. Retirar temporalmente ambas guardas del borrado permitió el DELETE con FK desactivadas y produjo `DID NOT RAISE`; la prueba lo detectó. Código productivo restaurado byte a byte.
- Determinismo: identificadores únicos, base aislada por caso y estado SQLite confirmado explícitamente; compatible con xdist.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle y Pylint 10/10; `git diff --check` limpio.
- Hallazgos: no se identifican defectos del producto. Se mantiene el invariante de metadata porque cubre transversalmente el contrato de integridad referencial; se eliminó únicamente la dependencia del ordenamiento de tablas.
- Commit de prueba: `98690eb8` (`test: protege adjudicación contra borrado de ítem`, `Refs: #2184`).


### Revisión individual: `tests/test_item_detail_company_scope.py`

- Módulo: Cloud/I2F/RBAC (#1541, #1181); el detalle global de un artículo exige permiso de consulta, limita `ItemAccount` a compañías autorizadas y revela el proveedor predeterminado solo si tiene vínculo activo en alguna compañía autorizada.
- Dependencias: fixture `item_detail_scope_scenario` crea app Flask Cloud y SQLite `:memory:` por caso, dos compañías, usuarios/roles/grants, ítem global, filas contables y relaciones de proveedor independientes. `_authenticated_client` establece la sesión Flask para aislar el contrato de autorización de login. Sin mocks.
- Línea base: 6 passed en 10.61 s. Final: 6 passed en 10.92 s; `test_item_edit_company_scope.py` relacionado pasó 17 en 14.59 s.
- Clasificación individual: REFACTOR el caso sin permiso; además de 403, comprueba que el cuerpo no expone el código del ítem, cuentas de ninguna compañía ni el nombre del proveedor secreto. KEEP: lector con una compañía ve solo su cuenta; usuario sin grants conserva el detalle global pero sin filas contables; proveedor de compañía ajena se oculta; proveedor vinculado activo autorizado se muestra; relación local inactiva no habilita visibilidad. Conteo 6→6.
- Contratos: acceso denegado no filtra la respuesta; datos contables globales por artículo se proyectan únicamente dentro del alcance efectivo del usuario; `default_supplier_id` no equivale a autorización de acceso al tercero. Los casos positivo, compañía ajena y vínculo inactivo son materialmente distintos. No hay cálculos contables o financieros.
- Mutation check: cambiar la proyección de filas por compañía para devolver todas las `ItemAccount` hizo fallar el caso autorizado al detectar el ID secreto en HTML. Hacer que el filtro de proveedor devolviera el tercero sin comprobar compañía hizo fallar la denegación del proveedor extranjero por fuga de nombre. Código productivo restaurado byte a byte.
- Determinismo: cada fixture crea/dispose su app y engine; sufijos UUID evitan colisiones. Ejecución en xdist sin dependencias de orden.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle y Pylint 10/10. Pylint inicialmente señaló nombres de fixture pytest y 16 locales en el factory; se añadieron supresiones acotadas con comentario, sin cambiar la fixture.
- Hallazgos: ninguno. No se eliminaron escenarios ni se modificó código productivo.
- Commit de prueba: `99168dda` (`test: evita filtrar datos en detalle de item`, `Refs: #1541`).


### Revisión individual: `tests/test_item_edit_company_scope.py`

- Módulo: Cloud/I2F/RBAC; edición de artículo global con cuentas por compañía, cuenta de ajuste de inventario y conversiones UOM (#1418, #1542, #1826, #1825, #1737). El contrato limita la edición al grant autorizado, conserva filas ajenas y valida/revierte configuración contable y UOM inválidas.
- Dependencias: `item_edit_scope_scenario` crea app Cloud y SQLite `:memory:` por caso, dos compañías, usuario/grant de edición local, cuentas por tipo y artículo compartido. Cliente autenticado por sesión Flask; rutas HTTP reales y lecturas persistidas. Sin mocks.
- Línea base: 17 passed en 14.03 s; final 17 passed en 14.96 s y, tras la mutation, repetición final 17 passed en 14.49 s con `pytest -n auto`.
- Clasificación: KEEP 14 escenarios; REFACTOR los 3 parámetros de factor UOM no finito/no representable. Cada caso ahora verifica el mensaje de error de dominio visible en español además de conservar artículo y no crear conversiones. Los escenarios de alta/edición, aceptado/rechazado, omisión/vacío de campo, compañía autorizada/ajena y tipos de cuenta representan contratos distintos y se mantienen; conteo 17→17.
- Contratos/cálculos: payload omitido no elimina configuración de compañía ajena; solo se modifica fila del grant local; payload ajeno se rechaza sin mutar artículo ni cuentas; GET de edición no serializa datos contables ajenos. Una cuenta `inventory_adjustment` se acepta en el campo de ajuste y se rechaza en COGS; una cuenta `cost_of_goods_sold` se rechaza como ajuste. Alta inválida no agrega artículos/filas; edición inválida conserva nombre y cuentas. Omisión del campo de ajuste preserva valor anterior, mientras vacío explícito lo limpia. Factores `NaN`, `Infinity` y `1e-10` se rechazan con mensaje visible; 1e-10 excede los 9 decimales admitidos por el Numeric de conversión. No hay importes de negocio recalculados en este archivo.
- Mutation check: retirar el `flash_error` del manejo de ValueError dejó la respuesta 200 y el estado sin cambios, pero los tres casos fallaron por ausencia del mensaje esperado; así se evita que el handler descarte silenciosamente entradas. Código productivo restaurado byte a byte.
- Determinismo: app y SQLite de memoria independientes por fixture y sufijos UUID. Los casos de rechazo comparan persistencia antes/después. Compatible con xdist.
- Calidad: Black, Ruff, Flake8, mypy, pydocstyle y Pylint 10/10. Pylint requiere supresión acotada para fixtures pytest inyectadas y el factory con muchos registros; no se reestructuró la fixture porque el arreglo de entidades/cuentas es el contexto legible del escenario.
- Riesgo/nota: el test del filtro de tipo en el Smart Select inspecciona el fragmento renderizado asociado al campo `stock_adjustment_account_id`; se conserva porque el POST aceptado por sí solo no demuestra que el formulario ofrezca esa opción al usuario. No se detectaron defectos del producto.
- Commit de prueba: `ac0977ec` (`test: verifica errores de edición de artículo`, `Refs: #1737`).
