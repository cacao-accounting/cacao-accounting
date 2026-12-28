# Inventario de moneda en recursos de lectura MCP (Refs: #2844)

Estado de trabajo: **en verificación**. Este inventario registra el contrato de
moneda de las herramientas MCP de lectura y la evidencia local disponible. Los
campos cuantitativos (cantidades, días y porcentajes) no reciben moneda.

## Criterio

- Cada importe debe tener una moneda en la misma fila o una moneda única y
  explícita para todo el reporte.
- Las facturas y pagos conservan importe transaccional y, cuando está guardado,
  importe funcional/base con sus monedas separadas.
- Las agregaciones de monedas distintas se presentan como subtotales por
  moneda. No se publican sumas nominales cruzadas.
- Los importes funcionales derivados usan el snapshot de tasa del documento o
  la tasa histórica pertinente. Una tasa ausente no se sustituye por una
  moneda supuesta.
- `provenance.completeness` distingue truncamiento de moneda no resuelta. Un
  resumen con importe de moneda desconocida indica `currency_resolved: false`
  y `complete: false`.

## Recursos con importes

| Recursos | Base y moneda del importe | Agregación / filtro temporal | Evidencia y estado |
| --- | --- | --- | --- |
| `accounting.get_trial_balance`, `accounting.get_general_ledger` | Moneda funcional del libro solicitado; el GL también conserva `account_currency` y `company_currency` por línea. | Libro y rango `date_from`–`date_to`; compañía validada contra el libro. | `test_report_currency_contract_2844.py` verifica libro secundario EUR y provenance; `test_query_tools_trial_balance_opening_1341.py` cubre apertura y período. **PASS** |
| `accounting.get_income_statement`, `accounting.get_balance_sheet`, `accounting.get_account_summary`, `accounting.get_account_movement_detail`, `accounting.get_budget_variance` | Moneda del libro seleccionado; el adaptador expone `currency` en respuesta y provenance. | Período contable, filtros de cuenta y paginación disponibles por herramienta. | Servicios financieros retornan `ledger_currency`; `_report_result` conserva la moneda y filtros. **PASS (contrato compartido)** |
| `sales.get_by_customer`, `sales.get_by_item`, `purchases.get_by_supplier`, `purchases.get_by_item` | Moneda funcional primaria de la compañía. Las facturas se convierten por documento con tasa persistida; cada fila o reporte declara la moneda. | Fecha, cliente/proveedor o artículo; devoluciones firman el importe y documentos anulados no se incluyen. | `test_report_currency_contract_2844.py` prueba NIO/USD/EUR, tasas distintas, devolución y anulación; `test_report_item_qty_base_uom_1037.py` cubre ventas/compras por artículo. **PASS** |
| `sales.get_gross_margin` | Moneda del libro primario; ingreso, COGS y margen salen del mismo GL. | Rango de fechas y alcance del libro primario. | `get_gross_margin` declara `currency` en fila y `ledger_currency` en resumen. **PASS (contrato compartido)** |
| `inventory.get_kardex`, `inventory.get_existence`, `inventory.get_stock_balance`, `inventory.get_valuation`, `inventory.get_batches` | Moneda funcional primaria de la compañía para valor de stock, variación y valuación; cantidades/UOM permanecen sin moneda. | Fecha de corte, artículo y bodega cuando aplican. | `test_report_currency_contract_2844.py` valida valuación con importe sintético USD; `_report_result` propaga la moneda. **PASS** |
| `receivables.get_subledger`, `payables.get_subledger` | Filas conservan `transaction_currency` y `currency` para importes funcionales/base. | Corte, tercero, `open_only` y paginación del auxiliar. | El servicio agrupa cada importe por moneda y omite totales planos heterogéneos. `test_report_currency_contract_2844.py` reproduce AR USD/NIO. **PASS** |
| `receivables.get_aging`, `payables.get_aging` | La fila presenta importes transaccionales y `base_outstanding` en `base_currency`; el resumen se separa por moneda base. | `as_of_date`, tercero y paginación. | `test_arap_aging_signed_credits_1585.py` y la prueba de contrato cubren saldos firmados y resumen; provenance marca moneda no resuelta/incompleta. **PASS** |
| `receivables.get_open_documents`, `payables.get_open_documents` | `total` y `outstanding` están en `transaction_currency` por fila. | Documentos abiertos al consultar; filtro opcional por tercero y paginación. | Cada fila expone `transaction_currency`; provenance distingue moneda no resuelta y truncamiento. Prueba de saldo canónico y moneda ausente en `test_query_tools_open_documents_balance.py`. **PASS** |
| `banking.get_accounts`, `banking.get_transactions` | Saldo y movimientos en `BankAccount.currency` por fila. | Compañía; cuenta, fecha y paginación para movimientos. | `test_bank_balance_currency_1560.py`, `test_bank_account_search_currency.py` y `test_dashboard_bank_account_currency.py`; `currency_resolved` y `complete` cubren páginas con moneda ausente. **PASS** |
| `banking.get_balance_summary` | Saldos funcionales por moneda de cuenta, con subtotales separados. | Corte por `as_of_date` o rango, según filtros. | El servicio agrupa cuentas por código y no totaliza monedas distintas. `test_bank_balance_summary_currency.py`. **PASS** |
| `banking.get_unreconciled_transactions` | `incoming_amount` y `outgoing_amount` en moneda de cada cuenta bancaria. | Compañía, cuenta, fechas; sin alterar conciliación. | `test_report_currency_contract_2844.py` separa NIO 350 y USD 20, y marca incompleto un importe de moneda desconocida. **PASS** |
| `banking.get_reconciliation_status` | Importe en la moneda de la asignación/fuente resuelta. Una moneda desconocida queda como `currency: null`, subtotal unresolved y completeness false. | Corte `as_of_date`; pendientes de Compras solo cuando el contexto tiene permiso. | La prueba de contrato cubre NIO, USD y una asignación sin moneda; `test_bank_reconciliation_report_type_1252.py` cubre tipos/scope. **PASS** |
| `treasury.get_maturity_schedule` | Cada fila conserva `transaction_outstanding_amount` + `transaction_currency` y `outstanding_amount` funcional/base + `currency`; resumen por moneda y por AR/AP/neto. | Fecha de corte, horizonte, tercero y paginación. | `test_report_currency_contract_2844.py` confirma AR USD 100, AP USD 40, neto USD 60 y NIO separado. **PASS** |
| `treasury.get_cash_forecast`, `treasury.compare_forecasts` | Proyección en moneda funcional de la compañía; cada fila identifica moneda y si el cálculo quedó incompleto. | Pronóstico(s) seleccionados y períodos del pronóstico. | `test_cash_forecast_functional_currency.py`, `test_cash_forecast_compare_labels.py` y `test_cash_forecast_incomplete_metadata.py`. **PASS** |
| `payments.search`, `payments.get_unapplied` | Importes de pago y no aplicados en la moneda transaccional; importes base en `base_currency`. Transferencias internas separan moneda origen y destino. | Fechas, tercero, tipo, estado y paginación. | `_payment_items` expone moneda por pierna y provenance señala filas incompletas. `test_query_tools_document_acl.py` verifica USD→NIO y destino ausente. **PASS** |
| `payments.get_applications` | `allocated_amount`/diferencias en monedas de aplicación; `base_allocated_amount` en `base_currency`. | Pago o documento y paginación. | El handler expone `currency`, `payment_currency`, `base_currency` y estado de resolución en provenance. **PASS (contrato por fila)** |
| `documents.get_details`, `documents.get_lines` | Importes de documento/línea en `transaction_currency`; importes `base_*` en `base_currency`; transferencias internas identifican moneda de origen y destino. | Un documento de la compañía autorizada. | `test_query_tools_document_acl.py` comprueba monedas de factura, pago, líneas y transferencias. **PASS** |
| `documents.get_flow`, `documents.get_related_documents`, `documents.search_relations` | `amount_currency` solo se resuelve cuando ambos lados visibles tienen la misma moneda; distintos códigos se marcan `ambiguous`, falta de fuente `unresolved`, falta de permiso `redacted`. | Documento/compañía, tipo de relación y paginación. | `test_query_tools_document_acl.py` cubre relación resuelta y redacción por ACL; resolver hace consultas agrupadas por tipo. **PASS** |
| `analytics.get_kpi_snapshot`, `analytics.compare_periods`, `analytics.get_trend`, `analytics.get_concentration` | Moneda funcional primaria; las facturas se normalizan documento por documento. `gross_margin`, income/expense y saldos de GL usan la moneda del libro primario. | Rangos fechados y métrica/dimensión permitida. | `test_report_currency_contract_2844.py`, `test_analytics_compare_currency.py`, `test_analytics_reversal_scope.py` y `test_kpi_snapshot_ledger_scope.py`. **PASS** |
| `accounting.get_revaluations` | Moneda de revaluación por fila; la tasa y la ganancia/pérdida permanecen identificadas por esa moneda. | Compañía, moneda, fechas y paginación. | Handler expone `currency`, importe, tasa y filtros en provenance. **PASS (contrato por fila)** |

## Recursos sin importes monetarios

`inventory.get_serials`, `inventory.get_negative_stock`,
`inventory.get_reorder_alerts`, `inventory.get_transfers`,
`inventory.get_slow_moving_items` e `inventory.get_turnover` devuelven identidad,
cantidades, UOM, fechas o razones de rotación, sin total monetario. Por eso no
reciben moneda. El precio o valor de existencia se consulta por los reportes de
valuación listados arriba.

`documents.get_status`, búsquedas de cuentas/partes/artículos, períodos,
catálogos y auditoría no devuelven importes; se excluyen del inventario
monetario. El reporte fiscal HTTP de retenciones conserva moneda por certificado
y subtotales por moneda, pero no está registrado como herramienta MCP.

## Evidencia sintética y límite actual

La nueva regresión `tests/test_report_currency_contract_2844.py` usa importes
NIO, USD y EUR, tasas persistidas distintas, devolución, anulación, libro
secundario EUR, dos cuentas bancarias y monedas no resueltas. Compara reportes
de servicio y respuestas MCP, y evita sumar 350 NIO + 20 USD como 370.

La matriz identifica contratos compartidos y las pruebas que los ejercitan; no
afirma que cada herramienta haya sido invocada en un servidor MCP conectado a
datos de producción. La validación es sintética y local. No se tocaron bases
productivas ni se cambió el esquema.
