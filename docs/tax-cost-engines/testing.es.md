# Estrategia de pruebas

Los motores de cálculo se prueban proporcionando varios objetos `CalculationContext` y verificando las estructuras `Result` esperadas.

## 1. Pruebas unitarias
- Motor fiscal: `tests/test_fiscal_single_engine_1686.py`, `tests/test_fiscal_merge_strategy_1634.py`, `tests/test_tax_pricing_inclusive_mixed.py`.
- Motor de costos de importación: `tests/test_landed_cost_weight_volume.py`, `tests/test_landed_cost_net_allocation_base_2742.py`, `tests/test_landed_cost_functional_valuation.py`.
- Motor de liquidación: `tests/test_fiscal_settlement_flag_1275.py`, `tests/test_advance_settlement_currency_1569.py`, `tests/test_payment_reconciliation_order_invariant_2603.py`.

## 2. Prueba de referencia obligatoria
- `tests/test_import_landed_cost_invoice_flow_2686.py`: Verifica el flujo de importación con cargos (incluye DAI), su prorrateo y la contabilización por libro. Para el tratamiento de impuestos capitalizables se complementa con `tests/test_purchase_invoice_capitalizable_tax_gl_2711.py`.
