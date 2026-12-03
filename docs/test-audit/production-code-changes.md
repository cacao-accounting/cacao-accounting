# Modificaciones al código productivo

## Defecto corregido: alcance de cuenta fiscal al contabilizar GL

- Archivo modificado: `cacao_accounting/contabilidad/posting_service.py`.
- Contrato incumplido: cada línea GL de un documento debe usar una cuenta que pertenezca a la compañía del documento. Una referencia fiscal de otra compañía debe impedir la publicación completa.
- Prueba: `tests/test_admin_tax_rule_form.py::test_tax_posting_rejects_account_owned_by_another_company`.
- Entrada reproducible: factura de venta de `cacao`, subtotal 100.00 NIO; línea fiscal de venta 10% = 10.00 NIO, con cuenta existente propiedad de otra compañía; total = 110.00 NIO. Hay dos libros activos en el escenario.
- Resultado esperado: `submit_document` rechaza la operación; el documento sigue en borrador y no persiste ninguna línea GL.
- Resultado actual observado antes de corregir: la operación no lanzó `PostingError`, aprobó la factura y persistió seis líneas: tres por libro (ingreso 100.00 crédito, impuesto 10.00 crédito y CxC 110.00 débito). La cuenta fiscal de 10.00 pertenece a la compañía ajena. El asiento queda balanceado, pero viola el alcance multiempresa. La expectativa matemática se deriva de base 100.00 × tasa 10% y total 100.00 + 10.00.
- Evidencia de reproducción: `.venv/bin/pytest -n auto tests/test_admin_tax_rule_form.py -k tax_posting_rejects` falla con `DID NOT RAISE PostingError`; inspección temporal del resultado mostró seis filas GL y confirmó el propietario ajeno de la cuenta. La sonda temporal fue retirada; la prueba de regresión mantiene la aserción correcta de rechazo y ausencia de GL.
- Causa raíz: `submit_document` usa el flujo `BusinessEventOrchestrator`/`post_proforma_to_gl`; `_create_gl_entry` comprueba existencia, pero no que la cuenta corresponda a `LedgerContext.company`. El camino anterior `_append_tax_entries` sí hacía esa verificación, por lo que la prueba de unidad previa daba una falsa confianza sobre la ruta operativa vigente.
- Corrección mínima: `_create_gl_entry` resuelve la cuenta, exige que `Accounts.entity` coincida con `LedgerContext.company` y conserva el error de dominio ya traducible. La verificación ocurre en el constructor común antes de persistir; no se altera la atomicidad ni la política de cuentas inactivas para reversiones. Sin cambios arquitectónicos ni migraciones.
- Validaciones: regresión y archivo (`40 passed`); selección fiscal/accounting relacionada (`116 passed`); suite completa `pytest -n auto` (`5,658 passed, 61 skipped`, 20:22). Black, Ruff, Flake8, pydocstyle y mypy completos pasaron; complexipy de `posting_service.py` dentro del límite 20. `git diff --check` pasó.
- Commits separados: producto `f5e49e4e` (`fix: validate company scope for GL accounts`; Refs: 2018); prueba `f22c6e51` (`test: audit fiscal rule posting contracts`; Refs: 2018).
- Estado final de la auditoría productiva: este fue el único defecto real hallado hasta ahora; se corrigió con evidencia de regresión. Los demás archivos auditados hasta la fecha no requirieron cambios de producto.
