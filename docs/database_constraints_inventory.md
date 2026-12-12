# Inventario de restricciones CHECK

Generado a partir de la metadata SQLAlchemy (fuente de verdad del esquema).
`Nuevo` indica las restricciones incorporadas por #2598; el resto es preexistente
y se conserva sin cambios.

Total: 79 CHECK en 49 tablas.

| Tabla | Restricción | Expresión | Origen |
| --- | --- | --- | --- |
| `accounting_period` | `ck_accounting_period_start_le_end` | `accounting_period.start <= accounting_period."end"` | Nuevo |
| `ar_ap_ledger_book_entry` | `ck_ar_ap_ledger_book_entry_amount_nonzero` | `book_amount <> '0'` | Preexistente |
| `ar_ap_ledger_book_entry` | `ck_ar_ap_ledger_book_entry_debit_credit_integrity` | `(debit > '0' AND credit = '0') OR (debit = '0' AND credit > '0')` | Preexistente |
| `ar_ap_ledger_book_entry` | `ck_ar_ap_ledger_book_entry_rate_positive` | `exchange_rate > '0'` | Preexistente |
| `ar_ap_ledger_entry` | `ck_ar_ap_ledger_entry_amount_nonzero` | `document_amount <> '0'` | Preexistente |
| `ar_ap_open_item` | `ck_ar_ap_open_item_unallocated_nonnegative` | `unallocated_amount >= '0'` | Preexistente |
| `ar_ap_open_item` | `ck_ar_ap_open_item_original_positive` | `original_amount > '0'` | Preexistente |
| `ar_ap_open_item` | `ck_ar_ap_open_item_direction` | `direction IN ('debit', 'credit')` | Preexistente |
| `ar_ap_reconciliation_policy` | `ck_ar_ap_reconciliation_policy_mode` | `mode IN ('strict', 'warn', 'log')` | Preexistente |
| `ar_ap_reconciliation_policy` | `ck_ar_ap_reconciliation_policy_tolerance_nonnegative` | `tolerance >= '0'` | Preexistente |
| `currency` | `ck_currency_decimals_range` | `decimals BETWEEN 0 AND 8` | Preexistente |
| `delivery_note` | `ck_delivery_note_docstatus_vocab` | `docstatus IN (0, 1, 2)` | Nuevo |
| `delivery_note_item` | `ck_dni_rate_non_negative` | `rate >= '0'` | Preexistente |
| `delivery_note_item` | `ck_dni_amount_non_negative` | `amount >= '0'` | Preexistente |
| `delivery_note_item` | `ck_dni_qty_positive` | `qty > '0'` | Preexistente |
| `exchange_rate` | `ck_exchange_rate_positive` | `rate > '0'` | Nuevo |
| `exchange_revaluation` | `ck_exchange_revaluation_docstatus_vocab` | `docstatus IN (0, 1, 2)` | Nuevo |
| `fiscal_year` | `ck_fiscal_year_start_le_end` | `year_start_date <= year_end_date` | Nuevo |
| `gl_entry` | `ck_gl_entry_debit_non_negative` | `debit >= '0'` | Preexistente |
| `gl_entry` | `ck_gl_entry_debit_credit_integrity` | `(debit > '0' AND credit = '0') OR (debit = '0' AND credit > '0')` | Preexistente |
| `gl_entry` | `ck_gl_entry_credit_non_negative` | `credit >= '0'` | Preexistente |
| `import_landed_cost` | `ck_import_landed_cost_docstatus_vocab` | `docstatus IN (0, 1, 2)` | Nuevo |
| `import_landed_cost_charge` | `ck_ilcc_amount_non_negative` | `amount >= '0'` | Preexistente |
| `import_landed_cost_item` | `ck_ilci_amount_non_negative` | `amount >= '0'` | Preexistente |
| `import_landed_cost_item` | `ck_ilci_qty_positive` | `qty > '0'` | Preexistente |
| `import_landed_cost_item` | `ck_ilci_rate_non_negative` | `rate >= '0'` | Preexistente |
| `landed_cost_allocation` | `ck_lca_allocated_amount_nn` | `allocated_amount >= '0'` | Preexistente |
| `landed_cost_allocation` | `ck_lca_base_amount_nn` | `base_amount >= '0'` | Preexistente |
| `payment_entry` | `ck_payment_entry_docstatus_vocab` | `docstatus IN (0, 1, 2)` | Nuevo |
| `payment_external_references` | `ck_payment_external_reference_version_positive` | `version > 0` | Preexistente |
| `petty_cash_expense` | `ck_petty_cash_expense_docstatus_vocab` | `docstatus IN (0, 1, 2)` | Nuevo |
| `petty_cash_reconciliation` | `ck_petty_cash_reconciliation_docstatus_vocab` | `docstatus IN (0, 1, 2)` | Nuevo |
| `petty_cash_replenishment` | `ck_petty_cash_replenishment_docstatus_vocab` | `docstatus IN (0, 1, 2)` | Nuevo |
| `petty_cash_voucher` | `ck_petty_cash_voucher_docstatus_vocab` | `docstatus IN (0, 1, 2)` | Nuevo |
| `purchase_invoice` | `ck_purchase_invoice_docstatus_vocab` | `docstatus IN (0, 1, 2)` | Nuevo |
| `purchase_invoice_item` | `ck_pii_rate_non_negative` | `rate >= '0'` | Preexistente |
| `purchase_invoice_item` | `ck_pii_qty_positive` | `qty > '0'` | Preexistente |
| `purchase_invoice_item` | `ck_pii_amount_non_negative` | `amount >= '0'` | Preexistente |
| `purchase_order` | `ck_purchase_order_docstatus_vocab` | `docstatus IN (0, 1, 2)` | Nuevo |
| `purchase_order_item` | `ck_poi_amount_non_negative` | `amount >= '0'` | Preexistente |
| `purchase_order_item` | `ck_poi_rate_non_negative` | `rate >= '0'` | Preexistente |
| `purchase_order_item` | `ck_poi_qty_positive` | `qty > '0'` | Preexistente |
| `purchase_quotation` | `ck_purchase_quotation_docstatus_vocab` | `docstatus IN (0, 1, 2)` | Nuevo |
| `purchase_quotation_item` | `ck_pqi_amount_non_negative` | `amount >= '0'` | Preexistente |
| `purchase_quotation_item` | `ck_pqi_qty_positive` | `qty > '0'` | Preexistente |
| `purchase_quotation_item` | `ck_pqi_rate_non_negative` | `rate >= '0'` | Preexistente |
| `purchase_receipt` | `ck_purchase_receipt_docstatus_vocab` | `docstatus IN (0, 1, 2)` | Nuevo |
| `purchase_receipt_item` | `ck_prci_amount_non_negative` | `amount >= '0'` | Preexistente |
| `purchase_receipt_item` | `ck_prci_rate_non_negative` | `rate >= '0'` | Preexistente |
| `purchase_receipt_item` | `ck_prci_qty_positive` | `qty > '0'` | Preexistente |
| `purchase_request` | `ck_purchase_request_docstatus_vocab` | `docstatus IN (0, 1, 2)` | Nuevo |
| `purchase_request_item` | `ck_preqi_qty_positive` | `qty > '0'` | Preexistente |
| `sales_invoice` | `ck_sales_invoice_docstatus_vocab` | `docstatus IN (0, 1, 2)` | Nuevo |
| `sales_invoice_item` | `ck_sii_rate_non_negative` | `rate >= '0'` | Preexistente |
| `sales_invoice_item` | `ck_sii_amount_non_negative` | `amount >= '0'` | Preexistente |
| `sales_invoice_item` | `ck_sii_qty_positive` | `qty > '0'` | Preexistente |
| `sales_order` | `ck_sales_order_docstatus_vocab` | `docstatus IN (0, 1, 2)` | Nuevo |
| `sales_order_item` | `ck_soi_amount_non_negative` | `amount >= '0'` | Preexistente |
| `sales_order_item` | `ck_soi_qty_positive` | `qty > '0'` | Preexistente |
| `sales_order_item` | `ck_soi_rate_non_negative` | `rate >= '0'` | Preexistente |
| `sales_quotation` | `ck_sales_quotation_docstatus_vocab` | `docstatus IN (0, 1, 2)` | Nuevo |
| `sales_quotation_item` | `ck_sqti_rate_non_negative` | `rate >= '0'` | Preexistente |
| `sales_quotation_item` | `ck_sqti_amount_non_negative` | `amount >= '0'` | Preexistente |
| `sales_quotation_item` | `ck_sqti_qty_positive` | `qty > '0'` | Preexistente |
| `sales_request` | `ck_sales_request_docstatus_vocab` | `docstatus IN (0, 1, 2)` | Nuevo |
| `sales_request_item` | `ck_sri_rate_non_negative` | `rate >= '0'` | Preexistente |
| `sales_request_item` | `ck_sri_qty_positive` | `qty > '0'` | Preexistente |
| `sales_request_item` | `ck_sri_amount_non_negative` | `amount >= '0'` | Preexistente |
| `sequence` | `ck_sequence_increment_positive` | `increment > 0` | Nuevo |
| `stock_bin` | `ck_stock_bin_reserved_non_negative` | `reserved_qty >= '0'` | Preexistente |
| `stock_entry` | `ck_stock_entry_docstatus_vocab` | `docstatus IN (0, 1, 2)` | Nuevo |
| `stock_entry_item` | `ck_sei_amount_non_negative` | `amount >= '0'` | Preexistente |
| `stock_ledger_book_entry` | `ck_stock_ledger_book_entry_rate_positive` | `exchange_rate > '0'` | Preexistente |
| `stock_valuation_layer` | `ck_svl_rate_non_negative` | `rate >= '0'` | Preexistente |
| `supplier_quotation` | `ck_supplier_quotation_docstatus_vocab` | `docstatus IN (0, 1, 2)` | Nuevo |
| `supplier_quotation_item` | `ck_sqi_qty_positive` | `qty > '0'` | Preexistente |
| `supplier_quotation_item` | `ck_sqi_rate_non_negative` | `rate >= '0'` | Preexistente |
| `supplier_quotation_item` | `ck_sqi_amount_non_negative` | `amount >= '0'` | Preexistente |
| `withholding_certificate` | `ck_withholding_certificate_docstatus_vocab` | `docstatus IN (0, 1, 2)` | Nuevo |
