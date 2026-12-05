# Modificaciones justificadas al código productivo

Al comparar la referencia local inicial `832344a0` con HEAD, las modificaciones funcionales de producción quedan limitadas a los defectos reproducidos y documentados abajo. `version/__init__.py` también difiere porque la referencia GitHub verde inicial (`6b5792c6`) ya contenía la actualización de fecha `20261203`; no es una modificación funcional de esta auditoría.

## Aislamiento de cuentas de control al contabilizar (#2018)

- Archivos productivos: `cacao_accounting/contabilidad/posting_service.py`.
- Contrato incumplido: una línea GL debe usar una cuenta perteneciente a la compañía del documento. `SESSIONS.md` exige aislamiento por compañía y el GL conserva la evidencia financiera de cada entidad.
- Prueba de regresión: `tests/test_admin_tax_rule_form.py`, caso de publicación con una cuenta fiscal de otra compañía (commit de pruebas `f22c6e51`, Refs: 2018).
- Datos de reproducción: factura de compra en NIO con base imponible 100.00, tasa 10%, cuenta fiscal persistida en otra compañía y dos libros activos para la compañía del documento.
- Resultado anterior: el posting aceptaba la cuenta ajena y persistía seis líneas GL (tres por libro), balanceadas pero atribuidas a una cuenta fuera de la compañía.
- Resultado esperado independiente: el registro debe rechazarse antes de persistir cualquier GL y el documento debe permanecer en borrador. El cálculo fiscal de referencia es 100.00 × 10% = 10.00 de impuesto, total 110.00; el defecto auditado era de alcance de cuenta y no de fórmula fiscal.
- Evidencia de reproducción: con la expectativa funcional de rechazo, la prueba falló contra el código previo con `DID NOT RAISE PostingError`; después del fix verificó rechazo, estado borrador y cero líneas GL.
- Causa raíz: el builder GL común aceptaba un ID de cuenta sin comprobar que `Accounts.entity` coincidiera con la compañía del contexto.
- Corrección mínima: `_create_gl_entry` resuelve la cuenta y valida su compañía antes de crear la evidencia; conserva el código de cuenta desde esa misma fila.
- Justificación: una contabilización balanceada con cuenta de otra compañía viola aislamiento y atribución contable; la modificación es necesaria para el contrato, no para facilitar pruebas.
- Validaciones registradas al corregir: 116 pruebas fiscales/contables relacionadas; suite paralela 5.658 passed, 61 skipped en 20:22; Black, Ruff, Flake8, mypy, pydocstyle y complejidad del archivo productivo dentro del máximo 20.
- Commit productivo presente en la historia auditada: `64dc3213` (`fix: validate company scope for GL accounts`; Refs: 2018). Un hash de commit previo no presente en la historia actual (`f5e49e4e`) aparecía en notas antiguas; se conserva aquí únicamente el hash efectivo de HEAD.

## Aislamiento de libros contables en Cloud

- Archivos productivos: `cacao_accounting/contabilidad/routes.py`.
- Contrato incumplido: una identidad sin `UserCompanyAccess` a una compañía no debe obtener ni listar sus recursos contables. Está documentado en `SESSIONS.md`, sección “Acceso multiempresa y caché”; `exige_acceso_compania` y `authorized_company_codes` implementan ese límite en otras rutas.
- Regresiones: `tests/test_book_detail_missing.py::test_detalle_de_libro_de_otra_compania_se_deniega_en_cloud` y `::test_listado_de_libros_oculta_companias_sin_acceso_en_cloud`.
- Datos de reproducción: modo Cloud (`MODO_ESCRITORIO=False`); usuario administrador con grant únicamente a `cacao`; libro de la compañía existente `alpha`, con código y nombre únicos. Antes de la corrección, GET `/accounting/book/<code>` devolvió HTTP 200 y mostró nombre/entidad; GET `/accounting/book/list` devolvió HTTP 200 e incluyó código, nombre y `alpha`.
- Resultado esperado independiente: detalle de libro extranjero rechazado con HTTP 403 y sin mostrar su identificador/nombre; listado conserva el libro autorizado `DEFAULT_BOOK` y omite el libro de Alpha.
- Evidencia: las dos pruebas se ejecutaron antes de cambiar producto y fallaron exactamente por la exposición descrita (`200` en lugar de `403`, y el libro Alpha presente en la página). No se modificaron datos ni lógica de negocio para que las pruebas pasaran.
- Causa raíz: la ruta de detalle protegía solo el permiso del módulo; el listado consultaba todos los libros sin acotar `Book.entity` a las compañías autorizadas.
- Corrección mínima: el detalle aplica `exige_acceso_compania("accounting", entity, "consultar")`; el listado restringe la consulta mediante `authorized_company_codes("accounting")`. Se mantienen los códigos/respuestas para usuarios autorizados y el 404 de libros inexistentes.
- Justificación: es una violación reproducible de aislamiento multiempresa, un contrato explícito del proyecto; no es una mejora de estilo o testabilidad.
- Validaciones: antes del fix fallaron ambas regresiones; después, 11 pruebas de libros y aislamiento relacionadas pasaron; suite completa `.venv/bin/python -m pytest -n auto`: 5.627 passed, 61 skipped, 213 warnings en 18:36. Black, Ruff, Flake8, mypy y pydocstyle pasan para ambos archivos; `complexipy cacao_accounting/contabilidad/routes.py --max-complexity-allowed 20` pasa; Pylint no está instalado. No se tocó workflow ni se hizo push durante esta etapa.
- Commits: prueba de regresión `46c658a1`; corrección productiva `f8dee9ed` (`fix: restringe libros contables por compañía`).

## Actualización de caches operativos y estados de reserva tras el posteo (#2438)

- Archivos productivos recibidos en el commit upstream `0080d714` (integrado localmente como `28d2c6f7`): `cacao_accounting/internal_control_service.py` y `cacao_accounting/ventas/services.py`.
- Contrato incumplido: el posteo hace inmutable la evidencia comercial y financiera, pero las cantidades agregadas de recepción/facturación/entrega y el estado operativo de reserva son proyecciones mutables de esa evidencia. Las operaciones aprobadas deben poder refrescar esas proyecciones sin reescribir cantidades de línea. La creación de una factura desde entrega también debe poder persistir su vínculo derivado, pero solo mientras exista la relación activa que respalda el vínculo.
- Regresiones incluidas: `tests/test_flow_evidence_append_only.py::test_posted_operational_flows_refresh_source_quantity_caches`, `::test_reservation_state_and_generated_delivery_link_allow_only_supported_transitions`, `tests/test_sales_order_closed_cancel_reservation.py::test_posted_order_cancellation_releases_reservation_under_internal_controls` y la regresión HTTP completa `tests/test_purchase_invoice_flow_posting_2438.py::test_postear_factura_desde_recepcion_actualiza_caches_sin_error` (commit `7eedb830`).
- Datos y resultados esperados: la orden de compra de 5 EA enlazada a una recepción activa de 2 EA y factura de 5 EA debe reflejar `received_qty=2` y `billed_qty=5`; la orden de venta de 5 EA enlazada a una entrega de 2 EA y factura de 1 EA debe reflejar `delivered_qty=2` y `billed_qty=1`. Las cantidades originales de ambas líneas siguen en 5. En la prueba de reserva hay dos órdenes de 10 y 5 EA y reserva agregada 15; liberar la orden de 10 deja exactamente 5 reservadas. El vínculo de factura-entrega solo se permite bajo transición acotada y con `DocumentRelation` activa; retirar el puntero fuera de esa transición continúa rechazado.
- Evidencia antes del fix: se restauraron temporalmente en el árbol de trabajo los dos archivos productivos del padre de `0080d714`, manteniendo las pruebas nuevas, y se ejecutaron los tres casos de regresión con `pytest -n auto`. Los dos parámetros Desktop/Cloud del refresco de caches y la liberación de reserva fallaron con `ValueError: Los datos financieros posteados son inmutables`, desde `_guard_line_parents` o la guarda de documento posteado. Se restauraron los archivos de HEAD y `git diff --exit-code` confirmó que no quedó mutación.
- Causa raíz: `MUTABLE_STATE` no contemplaba las transiciones operativas de reserva; además, `_guard_line` enviaba cualquier cambio de una línea bajo padre posteado a la protección de evidencia sin reconocer los campos de cache derivados. La actualización del vínculo de factura estaba bloqueada por la guarda de documento posteado aunque la relación documental activa ya se hubiera creado.
- Corrección mínima del commit upstream: añade los dos campos de reserva al conjunto mutable; permite exclusivamente `received_qty`/`billed_qty` y `delivered_qty`/`billed_qty` como cambios de cache en las líneas operativas correspondientes; introduce un contexto acotado para autorizar el puntero exacto de una SalesInvoice posteada únicamente con relación activa, y lo utiliza al crear la entrega desde factura. No relaja la inmutabilidad de cantidades ni de relaciones append-only.
- Validación después del fix: los tres casos de regresión (cinco ejecuciones parametrizadas) pasan, 5 passed en 12.65 s; los dos archivos completos del commit pasan, 46 passed; suite completa `.venv/bin/python -m pytest -n auto`: 5.573 passed, 61 skipped, 211 warnings en 20:58. Esta validación es local; CI GitHub del commit final todavía no se consultó y no se hizo push.
- Validación adicional de la ruta end-to-end: la regresión de recepción y factura contra documentos fuente posteados pasó con `pytest -n auto` (1 passed); el lote de 48 pruebas de compra/trazabilidad también pasó. Recalculo: 2 unidades recibidas de 5 dejan `received_qty=2`; facturar esas 2 deja `billed_qty=2` y el saldo AP de la factura es 2 × 10 = 20 NIO. El documento de origen conserva 5 unidades y la relación recepción-factura queda activa.
- Commit asociado: `28d2c6f7` (`fix: desbloquea caches operativos`, Refs: 2438), cherry-pick firmado del upstream `0080d714`.

### Extensión al posting directo O2C y entrega automática

- Archivos productivos adicionales: `cacao_accounting/ventas/routes.py`, `cacao_accounting/ventas/services.py` y `cacao_accounting/document_flow/service.py`.
- Contrato incumplido: el envío directo de una entrega o factura, sin aprobación intermedia, debe refrescar los caches de sus fuentes; crear una entrega desde factura debe actualizar delivered/billed una sola vez por línea de factura.
- Prueba de regresión: `tests/test_sales_document_flow_cache_posting.py`; rutas HTTP reales con controles internos habilitados, Desktop/Cloud y persistencia SQLite aislada.
- Datos y resultado anterior: la orden de venta tiene 5 unidades en el caso de entrega y 3 en el caso de factura; los posting HTTP daban éxito, pero al omitir refresh los caches observables quedaban en 0. Al sumar las rutas directa e indirecta, una factura de 2 unidades producía `billed_qty=4`.
- Resultado correcto independiente: envío de 1 unidad de stock inicial 5 deja 4; factura automática de 2 deja 3. Con valoración FIFO a NIO10, stock inicial NIO50 queda NIO40 o NIO30 y SLE registra −NIO10 o −NIO20. La factura está vinculada directamente a la orden y por la entrega generada, pero representa las mismas 2 unidades; por tanto `billed_qty=2`. Una factura sin inventario de 2 unidades contra orden de 3 deja billed=2, delivered=0 y stock intacto en 5/NIO50.
- Evidencia reproducible: la mutación que quitó ambas llamadas de refresh hizo fallar las cuatro variantes originales; al quitar solo el refresh de factura, fallaron ambos casos sin inventario; al cambiar la deduplicación por suma, los dos casos con entrega automática devolvieron 4 en vez de 2. Restauradas las mutaciones, el archivo pasó 6 casos con xdist.
- Causa raíz: las rutas de envío directo ejecutaban `submit_document` sin llamar al refresco de la fuente; la factura con inventario generaba además una entrega cuyo camino indirecto podía repetir una línea ya contabilizada por relación directa.
- Corrección mínima: los endpoints directos refrescan la relación del documento posteado; el servicio refresca la entrega recién creada; la propagación de billed agrupa cantidades por línea destino y deduplica la misma línea observada por relación directa e intermedia.
- Justificación: sin estos cambios los saldos operativos derivados no reflejan el flujo publicado, y el doble camino puede inflar capacidad/cantidades de facturación. No se reescriben cantidades de evidencia ni importes del ledger.
- Validaciones: archivo relacionado 6 passed; suite completa `.venv/bin/python -m pytest -n auto` en HEAD `f446bdf6`: 5.587 passed, 61 skipped, 201 warnings, 27:02, 4 workers, exit 0. El test recibió dos casos adicionales después de esa corrida; el código productivo no cambió. Black, Ruff, Flake8, mypy, pydocstyle y Complexipy≤20 pasaron sobre los archivos productivos; Pylint reportó advertencias en los módulos productivos, mientras el test obtuvo 10/10.
- Commits productivos: `1ddc35bf` (`fix: refresca caches al postear ventas`) y `f446bdf6` (`fix: corrige caches de entrega automatica`), Refs: #2438. CI GitHub de esos commits aún no verificado; no se hizo push.

## Presupuesto: encabezados duplicados omitidos en CSV (#1479)

- **Archivo:** `cacao_accounting/contabilidad/budget_import_service.py`.
- **Contrato incumplido:** `BudgetImportService.parse_file()` debe rechazar encabezados ambiguos antes de mapear filas; un campo repetido no puede descartar silenciosamente el valor de una columna.
- **Evidencia y reproducción anterior a la corrección:** `BudgetImportService().parse_file("presupuesto.csv", b"Cuenta,Centro de Costo,Enero,Enero\\n6000,MAIN,100,\\n")` devuelve `[{"Cuenta": "6000", "Centro de Costo": "MAIN", "Enero": ""}]`. El importe `100` de la primera columna Enero se pierde al sobrescribirse con la segunda.
- **Resultado correcto independiente:** rechazar el archivo con `BudgetError` de encabezados duplicados antes de devolver filas o staging.
- **Causa raíz:** `_parse_csv()` construía directamente `csv.DictReader` y no llamaba `_validate_duplicate_headers()`, mientras que XLSX/XLS/ODS pasan por `_matrix_to_dicts()`, que sí aplica esa validación.
- **Prueba de regresión:** `tests/test_import_duplicate_headers_1479.py`, que invoca el parser público para CSV y XLSX y exige `BudgetError`.
- **Corrección mínima:** `_parse_csv()` ahora pasa `reader.fieldnames` a `_validate_duplicate_headers()` antes de iterar `DictReader`; conserva el parser existente para filas y evita cambios en normalización de valores.
- **Evidencia:** regresión esperada ejecutada antes del cambio: CSV falló con `DID NOT RAISE`, XLSX pasó. Tras el cambio, ambos casos pasan y el mensaje de dominio `Encabezados duplicados` se exige.
- **Validaciones:** archivo regresión 2 passed; con `test_budget_import_empty_and_bom.py` y `test_r2r_budget_import_owner_scope.py`, 10 passed. Black, mypy, Ruff, Flake8, pydocstyle y Complexipy≤20 pasan. Pylint sobre módulo existente reporta advertencias preexistentes fuera de la línea cambiada; `--errors-only --disable=import-error` pasa; test file Pylint 10/10.
- **Commits:** regresión `6f816788` (`test: valida duplicados CSV y XLSX`); fix productivo `c8723ae7` (`fix: rechaza encabezados CSV duplicados`; Refs: #1479).

## Espera de compañía en carga de documentos origen (#2532)

- Archivo productivo modificado: `cacao_accounting/static/js/transaction-form.js`.
- Contrato: no consultar documentos origen hasta que el formulario tenga una compañía; una vez establecida, enviar su código en la búsqueda.
- Evidencia: al abrir el formulario sin compañía, el endpoint recibía `company=` y respondía 400. La prueba JavaScript `waits for a company before loading source documents` comprueba que no se hace esa consulta; al seleccionar `cacao`, exige una solicitud y la respuesta con `OC-2026-0001`.
- Causa/corrección: el componente llamaba el endpoint con contexto vacío; ahora devuelve sin error y espera selección antes de continuar.
- Verificación adicional del comentario de la persona usuaria: `tests/test_purchase_receipt_edit_currency.py::test_factura_desde_recepcion_hidrata_la_compania` envía GET con `from_receipt` y confirma que `transaction_config.initialHeader.company` coincide con `recepcion_origen.company` (`cacao`). El HTML conecta ese valor con `header.company`; en ambas ejecuciones locales del archivo (Cloud y Desktop), los cinco casos pasan. Esta continuación no modificó código productivo.
- Validación del commit original: `npm test`, 225 passing. La prueba JavaScript original selecciona compañía en forma manual; la prueba HTTP agregada valida el contexto desde recepción.
- Commit productivo: `94921227` (`fix: espera compañía para cargar documentos`, Refs: #2532). Commit de prueba HTTP: `06086990`.

## Referencias de origen legibles en factura de compra (#2533)

- Archivos productivos modificados: `cacao_accounting/compras/routes.py`, `cacao_accounting/compras/templates/compras/factura_compra.html` y `cacao_accounting/templates/macros.html`.
- Contrato: la ficha de factura muestra números documentales legibles y enlaces a orden/recepción origen; no expone ni enlaza fuentes de otra compañía.
- Pruebas: `tests/test_purchase_invoice_traceability_display_2533.py` conserva caso positivo de misma compañía y agrega el caso de referencias extranjeras. La mutación que retiró los filtros de compañía hizo fallar el caso extranjero al aparecer el enlace indebido.
- Validación registrada: 2 passed con `pytest -n auto`; lote relacionado con posting S2P y evidencia append-only: 42 passed. No hay cálculos monetarios en este contrato.
- Commits: productivo `bb7e57cf` (`fix: mejora trazabilidad de compras`, Refs: #2533); prueba `df2eb85c`.
