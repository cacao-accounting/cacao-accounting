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

## Candidatos por prefijo: conservados hasta medición

El script enumera 23 índices cuyas columnas son prefijo de otro índice. Ninguno se
eliminó: un índice corto puede ser más barato o servir otra ordenación/cobertura, y la
política del issue exige plan real antes/después por consulta. Se mantienen también los
UNIQUE parciales que protegen invariantes (`uq_naming_series_default_*`,
`uq_document_relation_active_line`, `uq_approval_pending_review`, etc.).

## Cobertura de FKs

El script detecta las FKs cuyo prefijo inicial no está cubierto por ningún índice. Se
prioriza GL/cierre/AR-AP e inventario (P0), luego Bancos y documentos (P1) y el resto
(P2). No se agrega ningún índice sin registrar la consulta real, el plan antes/después
y el costo de escritura.
