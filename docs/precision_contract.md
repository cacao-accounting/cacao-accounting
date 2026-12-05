# Financial Precision Contract

The approved monetary precision and rounding policy is maintained in
[Spanish](precision_contract.es.md). `Currency.decimals` determines final
amount precision for the destination currency. Intermediate conversion, tax,
valuation, unit-cost and allocation calculations retain high precision; final
amounts are quantized by their destination. Per-book GL balance remains exact,
and legitimate final rounding residuals use the configured
`CompanyDefaultAccount.default_rounding_account_id`.

The policy was approved on 2026-12-05 and recorded in `SESSIONS.md`. Monetary
columns support up to eight decimal places; quantity and exchange-rate scales
remain separate contracts.
