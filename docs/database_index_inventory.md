# Inventario y política de índices de base de datos (#2597)

Herramienta reproducible de solo lectura:

```sh
python scripts/audit_database_indexes.py
python scripts/audit_database_indexes.py --database-url sqlite:////tmp/cacao.sqlite
```

Clasifica los índices declarados en la metadata como duplicados exactos de PK/UNIQUE
(eliminación inequívoca), candidatos por prefijo (requieren medición) y FKs sin
cobertura inicial (se priorizan por tabla y consulta real, no por recuento).

## Línea base (`b1942b00`, 175 tablas)

| Métrica | Valor |
| --- | ---: |
| Índices explícitos en metadata | 866 |
| Índice no único idéntico a la PK | 162 |
| Índice no único idéntico a un UNIQUE global | 12 |

## Fase A ejecutada: duplicados exactos

Se eliminaron 174 índices que no aportaban ninguna garantía adicional:

- **162 duplicados de PK**: el patrón `index=True` junto a `primary_key=True`, heredado
  de `BaseTabla`, `GLBase`, `CacaoConfig`, `AuditTrail`, `StockLedgerEntry`,
  `StockValuationLayer`, `GLEntry` y `AuditLog`. La PK ya crea su índice en SQLite,
  PostgreSQL y MySQL; un segundo índice sobre las mismas columnas solo amplifica la
  escritura.
- **12 duplicados de UNIQUE global**: índices no únicos sobre exactamente las mismas
  columnas y orden que un `UniqueConstraint` global (sin predicado ni cláusula por
  dialecto), p. ej. `ix_accounts_entity_code` frente a `cta_unica` y
  `ix_cacao_config_key` frente a `uq_cacao_config_key`. El índice único satisface las
  mismas búsquedas y rangos; se conserva la restricción que impone la regla de negocio.

Resultado: **692 índices explícitos** y cero duplicados exactos de PK/UNIQUE en
metadata (`scripts/audit_database_indexes.py` devuelve código 0).

## Verificación física por motor

Con `--database-url` sobre esquemas creados con `create_all()` (175 tablas en cada motor):

| Motor | Resultado |
| --- | --- |
| SQLite | 175 tablas, sin índices declarados ausentes |
| PostgreSQL 18 | 175 tablas, sin índices declarados ausentes (los nombres largos se truncan con hash a 63 caracteres) |
| MySQL 8.4 (retirado) | 175 tablas; 6 UNIQUE parciales no existen físicamente |

Los 6 UNIQUE parciales ausentes en MySQL son `uq_approval_pending_review`,
`uq_document_relation_active_line`, `uq_generated_identifier_log_global_identifier`,
`uq_naming_series_default_company`, `uq_naming_series_default_global` y
`uq_petty_cash_account_default_company`. MySQL no soporta índices parciales: era una
divergencia funcional entre motores, no una redundancia. El 2026-12-12 se aprobó retirar
MySQL del soporte del proyecto (SQLite Desktop y PostgreSQL Cloud), por lo que la
divergencia deja de aplicar; #2608 se cierra con esa decisión.

## Candidatos por prefijo: decisión de conservar los 23

**Decisión de la persona responsable (2026-12-12): conservar los 23 índices
restantes y diferir optimizaciones adicionales hasta disponer de estadísticas
reales de producción.**

El script enumera 23 índices cuyas columnas son prefijo de otro índice. Ninguno se
elimina: un índice corto puede ser más barato o servir otra ordenación/cobertura, y la
política del issue exige plan real antes/después por consulta. Se mantienen también los
UNIQUE parciales que protegen invariantes (`uq_naming_series_default_*`,
`uq_document_relation_active_line`, `uq_approval_pending_review`, etc.).

## Cobertura de FKs

El script detecta las FKs cuyo prefijo inicial no está cubierto por ningún índice. Se
prioriza GL/cierre/AR-AP e inventario (P0), luego Bancos y documentos (P1) y el resto
(P2). No se agrega ningún índice sin registrar la consulta real, el plan antes/después
y el costo de escritura.

## Fase C medida: FKs P0 de `gl_entry`

Medición reproducible con `scripts/measure_indexes_2597.py` (SQLite real, base
desechable, 100.000 filas de `gl_entry`, mediana de 7 ejecuciones):

| Consulta | Antes | Después | Plan después |
| --- | ---: | ---: | --- |
| `party_id = ?` | 21.05 ms | 0.11 ms | SEARCH `ix_gl_entry_party_id` |
| `party_type = ? AND party_id = ?` | 0.09 ms | 0.07 ms | SEARCH `ix_gl_entry_party` (sin cambio) |
| `accounting_period_id = ?` | 56.57 ms | 0.07 ms | SEARCH `ix_gl_entry_accounting_period_id` |
| `fiscal_year_id = ?` | 62.46 ms | 10.01 ms | SEARCH `ix_gl_entry_fiscal_year_id` |
| `company = ? AND cost_center_code = ?` | 311.22 ms | 2.61 ms | SEARCH `ix_gl_entry_company_cost_center` |
| `reference_open_item_id = ?` | 48.59 ms | 0.09 ms | SEARCH `ix_gl_entry_reference_open_item_id` |

Todas pasan de `SCAN` a `SEARCH`; la ganancia es de dos a tres órdenes de
magnitud en las FKs de período, partida abierta y centro de costo. `party_id` se
conserva porque es la cobertura general de la FK exigida por la política (un
índice cuya columna aparece después de una no restringida no cuenta como
cobertura general) y aporta una mejora medible.

**Costo de escritura:** insertar 10.000 filas de `gl_entry` pasa de 13.075 ms a
17.603 ms (+34.6 %, ≈0.45 ms por fila). Es el precio de cinco índices sobre el
ledger append-only; se justifica porque las consultas de saldo, cierre y
partidas abiertas mejoran entre 6× y 300× y la escritura contable es mucho
menos frecuente que su lectura. La medición es reproducible con el mismo
script y no usa umbrales frágiles en CI.

Los índices agregados son los cinco de `gl_entry`: `ix_gl_entry_party_id`,
`ix_gl_entry_accounting_period_id`, `ix_gl_entry_fiscal_year_id`,
`ix_gl_entry_reference_open_item_id` e `ix_gl_entry_company_cost_center`.
