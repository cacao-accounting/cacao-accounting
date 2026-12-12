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

SQLite stores exact decimals as canonical `TEXT` with the numeric
`cacao_decimal` collation and per-connection decimal functions; PostgreSQL and
PostgreSQL keeps native `NUMERIC`/`DECIMAL`. The adapter validates finiteness, scale
and range for every engine and never rounds or truncates silently. External
SQLite tools do not register the collation or functions, so they must treat
those columns as decimal text; see the Spanish contract for details.
