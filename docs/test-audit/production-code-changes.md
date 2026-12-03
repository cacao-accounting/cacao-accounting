# Modificaciones justificadas al código productivo

Al comparar la referencia local inicial `832344a0` con HEAD, las modificaciones funcionales de producción quedan limitadas a los dos defectos reproducidos y documentados abajo. `version/__init__.py` también difiere porque la referencia GitHub verde inicial (`6b5792c6`) ya contenía la actualización de fecha `20261203`; no es una modificación funcional de esta auditoría.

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
