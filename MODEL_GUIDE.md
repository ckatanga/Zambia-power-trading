# Power trading model guide

[Study overview](README.md) · [Assumptions and calculations](METHODS.md) · [Check the saved run](verify_snapshot.py)

## Working with the saved files

The [report](report.html) opens offline. The [risk summary](risk.csv), [contracts](customer_structures.csv), [annual accounts](strategies.csv) and [grid summary](grid_check.csv) are available directly. The [additional tables](study_tables.json) include solar, network, price and financing sensitivities as well as the earlier model results. Keys under linked and earlier match the output table names. Values retain their original CSV text and precision.

Run `python run.py` from the repository root to regenerate the full hourly ledgers and the individual simulated years. Each scenario has its own directory in run_output. The study includes all seven precomputed dispatch inputs in a single XZ-compressed JSON file. Python reads it directly. No manual extraction is required.

## What changed in this version

The first release passed only import headroom and prices from the national model to the trade. Supplier reliability was typed in separately at about 99%. This version links them.

| Area | First release | Now |
|---|---|---|
| Primary plant | Four-hour interruptions, independent each day | 80% availability read from the national workbook, outages averaging 10 days |
| Backup price | US\$200 per delivered MWh | US\$218.53, from the national model's fuel oil running cost plus losses and wheeling |
| Regional prices | US\$90 average | US\$77.50 in the base case and US\$150 in dry cases, both from published SAPP averages ([source table](sapp_dam_prices.csv)) |
| Regional access | Open unless exporting | Also curtailed on 40% of days in the base case and 5% in dry cases, close to SAPP reports for each period |
| Shared failures | None | One event can stop primary, imports and backup together |
| Severe drought | Not run | `Both_rivers_dry` is a fourth grid case |
| Network | None | A simplified [line and substation map](network_lines.csv) prices each single loss |
| Solar | Replaces the primary plant only | Can run beside it |
| National shortage | No effect on the trade | Cuts wheeled power pro rata |
| Import orders | Any saving is taken | Saving must exceed the expected cost of a route failure |
| Contract terms | None | Outage compensation, cap, guarantee, take-or-pay and customer tolerance |

`python run.py --original` selects the earlier assumptions and risk engine. Its summary tables are in [the earlier results](study_tables.json).

## Start with the saved results

Download [the interactive report](report.html) and open it in a browser. It works offline.

1. **The firm contract at US\$100 loses money in every grid case.** Mean annual result: base negative US\$0.97 million, Kafue drought negative US\$1.08 million, both rivers dry negative US\$1.26 million, Stress negative US\$2.71 million.
2. **A top-up contract stays positive on average.** The mine keeps ZESCO supply and the trader promises no firm delivery. It earns about US\$449,000 in the base case and US\$307,000 with both rivers dry, before any ZESCO standby charge. [customer_structures.csv](customer_structures.csv)
3. **High SAPP prices do not sink the top-up contract. Producer diversion might.** Imports stop above a SAPP average near US\$90 and profit settles at about US\$307,000. At US\$150 the producer gains US\$63.50/MWh by selling elsewhere. [regional price](study_tables.json), [supplier price ceiling](study_tables.json)
4. **The producer's own link is the costliest single line.** The mine substation is the only loss that stops all delivery. [line failures](study_tables.json) uses placeholder loads and some assumed circuit counts.
5. **Solar cuts the daytime gap and leaves the evening gap unchanged.** At US\$78 it lowers top-up profit. [solar mix](study_tables.json)
6. **Shared failures** cost the firm contract about US\$44,000 a year on average under the assumed rates. [shared failures](study_tables.json)
7. Also see [producer terms](study_tables.json), [joint event capital](study_tables.json) and [battery lease](study_tables.json).

The main risk tables use 10,000 paths per case. Decision tables use 2,000, and the supplier price ceiling uses 500. A full run takes roughly ten minutes.

## Rerun on a laptop

Use Python 3.12 for the pinned dependencies. The linked snapshot was generated separately under Python 3.13.18. See [run.json](run.json) for the exact versions. Open a terminal in the extracted folder. Keep the extracted files together. The first installation needs access to the listed Python packages.

**Windows PowerShell**

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe run.py
.\.venv\Scripts\python.exe -m unittest discover -v
```

**macOS or Linux**

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python run.py
.venv/bin/python -m unittest discover -v
```

The new report is under `run_output/report.html`. The shipped results stay intact. The commands below assume the environment is active. Otherwise use the full Python path above.

| Run | Command |
|---|---|
| Reproduce the first release | `python run.py --original --out first_release` |
| Deterministic results only | `python run.py --paths 0` |
| Short stress simulation | `python run.py --scenario Stress --paths 100 --out first_test` |
| Recompute the dispatch and all 10,000 paths per case | `python run.py --refresh --out refreshed` |
| Reuse a custom hourly price and availability file | `python run.py --scenario Base_2027 --market quotes.csv --out quoted` |
| Run revised input copies | `python run.py --terms new_terms.xlsx --config new_settings.json --out revised` |
| Choose a different seed | `python run.py --seed 27 --paths 1000 --out seed27` |

Use a new output directory for distinct studies. Rerunning in a previous directory replaces same-named files. The national optimizer can take several minutes when solving all four scenarios. The bundled extracts avoid repeating this step on commercial-only reruns.

## Change the assumptions

- Edit the yellow cells in [Zambia_Power_Trade.xlsx](Zambia_Power_Trade.xlsx). Save and close the workbook before running Python. The model reads numeric inputs directly. Keep the sheet name, units and locations. Formula-based inputs are rejected.
- Set the assumed import rights, loss factors, balancing premium, standby charge, overhead, storage terms, credit, exchange rate and event probabilities in [market.json](market.json). Setting `primary_type` to `solar` scales the PPA by the original dispatch model's solar availability profile.
- The `linked` block in market.json holds plant source, outage lengths, curtailment, contract terms and the reference tariff. Remove it to use the original risk engine. The backup price in F15 is replaced by the grid-derived price unless `backup_price_from` is `workbook`.
- The workbook's C19 delivery days affect the separate single-trade reconciliation. The annual engine always follows the national calendar. F13 sets the duration of the planned outage in the last two strategies and of an interruption if one occurs in the simulations. F18 is the gap after each month-end payment.
- To change the national generation mix or demand, work on a copy of [the national inputs](zambia_dispatch_inputs_v4.xlsx) and use `--grid your_copy.xlsx`. For another national scenario, add its exact name and an explicit risk block to the commercial JSON. The national inputs and engine are fingerprinted. Changes trigger a fresh dispatch solve.
- To load your own hourly data, first run `python run.py --scenario Base_2027 --paths 0` and copy `quick_output/Base_2027/market.csv` outside the output folder and replace its values. The accepted columns and units are described in [the methods](METHODS.md). Use one scenario per custom file. The input must span its entire year.

## Follow one transaction

The [two-day example](battery_example.csv) shows how orders, delivered electricity and battery charge differ during interruptions. To see the full hourly record, run `python run.py --scenario Stress --paths 0` and open quick_output/Stress/storage_outage.csv. Filter the [monthly statements](monthly.csv) and [cash ledger](cash.csv) to Stress and storage_outage. Reconcile the monthly invoices to the annual result and locate the peak funding date.

| File | Purpose |
|---|---|
| [run.py](run.py) | CLI, case execution, source capacity test and exports |
| [grid.py](grid.py) | National dispatch adapter and validated cache |
| [terms.py](terms.py) | Workbook and JSON validation |
| [procurement.py](procurement.py) | Hourly orders, storage optimisation, purchases and settlement |
| [finance.py](finance.py) | Cash dates, interest, break-even price and Excel reconciliation |
| [risk.py](risk.py) | Paired conditional annual paths and funding risk |
| [linked_risk.py](linked_risk.py) | Risk paths with reliability, shortage and curtailment taken from the grid |
| [decisions.py](decisions.py) | Producer terms, joint-event cash, customer structures and battery lease |
| [network.py](network.py) | Path model for line and substation losses. Inputs in [network.json](network.json) |
| [report.py](report.py) | Offline HTML report with price sensitivity |
| [test_trading.py](test_trading.py) | Merchant tests alongside the original national tests |
| [test_linked.py](test_linked.py) | Tests of the linked engine and contract terms |
| [run.json](run.json) | Assumptions, input hashes, runtime and output manifest |

The model is an offline commercial analysis. It has no exchange connection and sends no orders. Any proposed delivery still needs a real supplier, an approved route, applicable agreements, local tariff inputs and counterparty credit terms.
