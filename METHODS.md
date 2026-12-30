# Model methods and interpretation

## 1. Boundaries

The [national engine](zambia_dispatch_fixed.py) is copied from the existing Zambia portfolio. It retains the original hourly least-cost solve, reservoir balances, reserves, priority exports and dispatch checks. The adapter calls `load_inputs`, `build_profiles`, `solve_dispatch` and `check`. The [dispatch cache](dispatch.json.xz) contains the four current and three earlier hourly extracts as compressed JSON. Each extract is checked against its workbook, solver and CSV fingerprint. The earlier study also includes [reference results](reference_v2.csv). A fresh solve writes local CSV and JSON files beside the model and leaves the bundled data intact. To inspect the source of the checks, see [dispatch_cache.py](dispatch_cache.py).

The merchant is small relative to the system. The mine already appears in national demand. This model values the trader's exposure against a fixed dispatch. It does not add the load again, credit a private purchase as new national generation, or reallocate national shortages to a specific customer. Primary and independent backup deliverability are supplied assumptions. Contract shortfall is distinct from national load shedding. A new mine or a large new plant needs a revised national run. The long-term expansion model's proxy for new dispatchable generation is never treated here as interconnector space.

Available gross import capacity equals the least of the trader's assumed rights, actual market availability and the positive part of national import capacity less national imports. By default, discretionary export hours also close this proxy route. Firm exports remain embedded in the original national schedule. The original system has a single price node. It cannot certify transmission rights, location-specific congestion, priority or network feasibility. Available supply is therefore an assumption to verify before quoting.

## 2. Hourly inputs and order of events

Use local Zambia time at the start of each hour. The supplied 2027 calendar has 8,760 rows. A leap year has 8,784. The numbers for one hour in MW and MWh coincide. Energy totals sum hourly MWh. Peak demand, line ratings and battery inventories are not additive.

| Custom columns in market.csv | Meaning |
|---|---|
| hour | Local timestamp without timezone, sorted, complete, unique |
| target_mw | Hourly demand at the customer's meter, replacing the flat annual obligation |
| ppa_forecast_mw, ppa_actual_mw | Supplier's expected and realised injection capacity before losses |
| import_forecast_mw, import_actual_mw | Expected and realised import availability before losses |
| da_usd_mwh, rt_usd_mwh | Day-ahead and replacement import prices at source |
| cover_actual_mw, cover_actual_usd_mwh | Available backup and its all-in delivered price |

The CSV supports finite, nonnegative prices only. Primary and backup capacities remain bounded by the contract. Use actual quotes and separately maintained forecasts. Copying realised availability into forecasts would overstate performance. When using a custom file, daily outage strategies apply the additional planned reduction to the file. Do not include that same interruption twice. Use zero simulation paths for a straight historical replay if the input already includes disruptions.

The example market uses the national input price shape as a posted offer. The national shadow price is never a tradeable quote. Next-day space uses the previous day's same hour, with zero forecast space on day one. National dispatch itself has annual foresight, so the example is a planning experiment. The commercial order function only reads forecasts, posted terms and known interruptions.

The primary purchase agreement is flexible and paid on accepted source MWh, with no take-or-pay minimum or recall after scheduling. The import contract also pays accepted volumes only. The system curtails failed orders without paying for them. The trader first honours accepted orders, then buys the cheapest available replacement between intraday imports and unused backup. A single shortfall penalty applies to residual unmet energy, which also earns no revenue. Backup already includes transmission and losses. No charge is counted twice. The specification has no speculative resales, cross-border netting, carry trade or exchange clearing.

## 3. Procurement alternatives

- `import_only` restricts purchases to the regional route. It keeps the customer obligation and penalties even in the hours with no route.
- `ppa_cover` uses primary energy and local backup. The merchant can reserve backup at the monthly fee in the settings.
- `mixed` may also buy regional energy. The forward schedule minimises cost among the posted offers while meeting as much contracted demand as possible. This is an exact hourly merit order for independent periods.
- `mixed_outage` applies a known interruption to the primary source every day. In the initial example it runs from 17:00 to 21:00.
- `storage_outage` adds leased storage to that same interruption test. A linear program first maximises delivered MWh, then minimises purchase and wear costs given the service constraint. Lease costs accrue monthly.

The storage program uses 24-hour windows ending after the daily interruption, allowing charge to carry across midnight. Partial opening and closing windows are padded with zero supply and demand. Each window starts and finishes empty. Inverter throughput and energy capacity are bounded. State increases by charge times the square root of round-trip efficiency and decreases by discharge divided by the same factor. Actual charging requires a paid surplus. Missed charging reduces discharge and may trigger replacement purchases. Storage cannot charge and discharge simultaneously. The empty-window rule precludes multi-day arbitrage.

The source sensitivity changes only available primary MW in the flat-source battery case. It includes incremental energy costs and assumes the same per-MWh term. A supplier's separate capacity fee and its financing must be added to judge a real offer. This sensitivity is omitted for an external tape or solar-only production.

## 4. Settlement

The workbook reconciliation uses a single block, upfront outlays, simple interest and full return of collateral. It excludes overhead and reservation charges as in the original example. Annual results use monthly accruals. Costs are paid at each month-end. Customer receipts follow by the collection gap. Collateral posts at the start and returns on the last collection date. Same-day items net. Earnings remain available within the business. Negative balances accrue interest on actual days divided by 365, capitalised at cash events. Positive balances earn zero. Funding continues above the example line so any deficit remains visible.

Annual break-even tariffs are solved by repricing metered volume and recalculating borrowing until final cash is zero. A blank threshold means no tariff recovers outlays with no sales. A high tariff cannot cure non-delivery. Results exclude income and turnover taxes, regulatory fees, unmodelled cost of capacity rights, capital expenditure, customer damages above the stated rate and collateral calls above the posted amount.

## 5. Monte Carlo

The two non-storage policies with and without imports face the same random years. The plan is frozen before actual shocks. Each case reuses its own national hourly calendar. National conditions are conditional scenarios, not random redraws of the hydrology model.

- Independent daily draws govern primary interruption, all-day loss of the import route and backup failure. A joint shock also triggers the primary interruption, closes the route, derates backup and raises replacement prices. Daily shocks are independent across days. Primary interruptions use the configured time and duration.
- Intraday energy and backup prices receive a common daily lognormal multiplier with mean one before the joint shock premium. Day-ahead accepted prices and wheeling remain fixed.
- One customer may pay all invoices late. A second draw can impair one randomly chosen invoice by the specified loss fraction. The remaining invoices continue normally. This is a single-invoice stress test.
- The fixed kwacha share is converted at the opening exchange rate and reconverted at collection using a lognormal FX path. The remaining share is USD denominated. Zero fixed kwacha share removes the FX exposure.
- Mean annual profit, probability of loss, worst 5% mean profit, peak draw, line breach, volume fulfilment, hourly reliability and years with no shortfalls are separate measures. The 95th percentile tariff is the empirical price needed for 95% of simulated years to break even financially, holding orders fixed. A missing threshold can reflect insufficient paths with saleable volume.
- The illustrative score weights overall mean profit at 75% and mean profit in the worst 5% at 25%. This is a user-changeable preference. It ranks two forecast-based strategies ex post. The hourly optimiser prioritises firm delivery and forward cost. It cannot anticipate random events.

The battery comparisons are deterministic. The price slider uses stored per-path break-even prices from mixed procurement only. It re-evaluates financial coverage without changing the original model run.

## 6. Grid-linked engine

Used when market.json contains a `linked` block. It replaces the primary, backup and route draws described in section 5. The credit and FX draws are unchanged. Risk-block fields `outage_day` and `backup_failure_day` are ignored.

- **Plant outages.** Primary and backup units follow a daily two-state chain with a set availability and mean outage length. The primary figure comes from the national workbook. That 80% is derived from Maamba's reported output, so it may understate technical availability. Backup availability of 90% is an assumption. The national workbook's 35% for fuel oil reflects output, not reliability.
- **Information.** The trader learns of an outage the next day and re-plans. The plant also loses one day on return before it is scheduled again, so energy supplied is slightly below the availability figure. This matters more when outages are short and frequent.
- **National shortage.** Primary and import deliveries are reduced by the hourly share of national demand unserved, times `shed_exposure`. Backup uses a separate route and is unaffected. Open-access customers may have different curtailment priority.
- **Regional curtailment.** A daily draw closes the route before orders are placed. The 40% setting is near the average of the five reported months in the SAPP table. A separate surprise closure follows `route_day`.
- **Prices.** The annual level is the mean of July 2025 to June 2026. Off-peak, standard and peak ratios use 2026 reports. Assigning them to hours is an assumption because the reports reviewed do not define the periods.
- **Hurdle.** With failure chance q, an import must save at least q/(1-q) times the gap between backup and primary cost.
- **Producer terms.** Compensation applies to missed MWh beyond the guarantee, is capped as a share of annual purchase value and is settled in the final month. Take-or-pay is tested monthly on volume the plant actually offered.
- **Joint event.** Primary and imports stop together from the worst calendar month. All other days are perfect, so results are floors.
- **Top-up structures.** The mine retains ZESCO supply. No penalty applies and no replacement is bought. Any ZESCO standby charge is excluded.

## 7. Drought, shared failures, network and solar

- **Drought prices.** Dry cases use US$150, the mean of eight published SAPP monthly averages from June 2024 to May 2025. Missing months were not filled. The national dispatch is solved at this price. No probability is attached to a drought year, and consecutive dry years are not chained.
- **Drought access.** SAPP reported that 95.2% of matched energy was traded in July 2024, so dry cases assume 5% curtailment.
- **Shared failures.** A rare multi-day event and brief disturbances stop every wheeled source at once. Rates and lengths are assumptions: 0.2 major events a year lasting 7 days on average, and 3 disturbances of 4 hours starting at 18:00. Reported national blackouts mostly lasted hours. Backup survives only if marked on site.
- **Network.** A transport model on 16 nodes. It finds the largest equal share of load that can be served after each loss and checks whether primary, import and backup nodes still reach the mine. Ratings for some lines come from Zambia's Integrated Resource Plan. Circuit counts marked assumed, loads, generation split and a 60% usable rating are placeholders. The usable rating is set so that a normal day is fully served. It ignores voltage and stability, which often bind first on long lines. Results are not fed into the annual simulation because no failure rates by asset were available.
- **Producer diversion.** The gain is the SAPP average less losses and wheeling, minus the contract price. It ignores export permits and producer obligations to other buyers.
- **Solar.** Must-take, with the national model's solar shape and no plant outages. Surplus energy is paid for and wasted. The US$78 price is the reported tariff of the 100 MW Maamba solar plant.

## 8. Model checks

The test suite covers the original solver, annual benchmarks, order timing, unavailable imports, partial backup, one-hour balances, inventory and losses, cash timing, repricing, random seed reproducibility, missing timestamps and agreement between the no-shock simulation and deterministic ledger. Run tests against a clean copy to compare with the supplied results. Changing the national data intentionally changes regression benchmarks.
