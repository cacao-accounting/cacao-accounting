# Testing strategy

Calculation engines are tested by providing several `CalculationContext` objects and verifying the expected `Result` structures.

## 1. Unit tests
- Fiscal engine: `tests/test_fiscal_single_engine_1686.py`, `tests/test_fiscal_merge_strategy_1634.py`, `tests/test_tax_pricing_inclusive_mixed.py`.
- Landed cost engine: `tests/test_landed_cost_weight_volume.py`, `tests/test_landed_cost_net_allocation_base_2742.py`, `tests/test_landed_cost_functional_valuation.py`.
- Settlement engine: `tests/test_fiscal_settlement_flag_1275.py`, `tests/test_advance_settlement_currency_1569.py`, `tests/test_payment_reconciliation_order_invariant_2603.py`.

## 2. Mandatory reference test
- `tests/test_import_landed_cost_invoice_flow_2686.py`: Verifies the import flow with charges (including DAI), their allocation and per-book posting. For capitalizable tax handling it is complemented by `tests/test_purchase_invoice_capitalizable_tax_gl_2711.py`.
