# Zambia power trading

**Would I guarantee a Zambian mine 10 MW at US\$100/MWh?**

Buying power for US\$70/MWh and selling it for US\$100/MWh leaves an apparent spread of US\$30. After 5% transmission losses and US\$8/MWh in wheeling charges, that spread falls to **US\$18.32 per delivered MWh**. When the primary plant goes down, replacement power in this model costs **US\$218.53/MWh**.

I built an hourly model to test how much that delivery promise costs, who bears the risk and how much working capital the trader needs. At US\$100/MWh, the firm contract loses **US\$972,686 on average in the base case**, across 10,000 simulated years.

[Interactive report](report.html) · [Model guide](MODEL_GUIDE.md) · [Methods](METHODS.md) · [National dispatch](DISPATCH.md)

Download the HTML report and open it in a browser to use the controls offline. The tables and charts below are available directly on GitHub.

## What changes if the mine keeps its ZESCO connection?

I priced both offers at **US\$88.635/MWh**, a 5% discount to the assumed US\$93.30 reference tariff. Under firm supply, the trader covers outages. Under the second offer, the trader supplies available power from the primary producer and imports. The mine buys the balance from ZESCO.

![Mean annual profit at the same tariff. Firm supply loses US\$2.04m to US\$3.75m across four cases. The alternative earns US\$0.27m to US\$0.45m before standby charges.](contract-comparison.svg)

| Base case at the same tariff | Firm supply | ZESCO covers the shortfall |
|---|---:|---:|
| Mean annual trader profit | −US\$2,035,196 | +US\$448,507 |
| Probability of a loss | 99.65% | 0.85% |
| Share of mine demand supplied by trader | 97.7% | 80.8% |
| 95th percentile of peak funding needs | US\$4,389,722 | US\$1,642,687 |
| Estimated annual saving for the mine | US\$399,208 | US\$330,286 |

Source data for the [contract comparison](customer_structures.csv) use 2,000 simulated years per scenario. The [US\$100/MWh risk study](risk.csv) uses 10,000. Changing the tariff changes the comparison.

**The commercial decision.** I would pursue the second offer only after pricing standby service and securing funding. An incremental annual standby charge of about US\$330,000 would absorb the mine’s estimated base-case saving. The trader’s 95th-percentile funding need also exceeds the assumed US\$1.5 million credit line by about US\$143,000.

## Follow the money

1. [National dispatch](grid.py) limits how much power the trader can import each hour. The mine is already part of national demand.
2. [Procurement](procurement.py) schedules primary power, regional purchases, backup and storage. Orders are set before actual delivery is known.
3. [Settlement and financing](finance.py) turn metered deliveries into invoices, cash movements, interest and the break-even tariff.
4. [Risk simulation](linked_risk.py) compares contracts under common shocks to plant availability, transmission, prices, exchange rates and collections.

For a worked example, start with the [first 48 hours of battery operation](battery_example.csv). The [monthly statements](monthly.csv) and [cash ledger](cash.csv) cover the entire year. Filter both to the Stress scenario and the storage_outage strategy.

## Verify or run the model

From the repository root, check the saved input and code fingerprints, national dispatch extracts, monthly totals, cash balances and the tariff thresholds in the report with the Python standard library.

```bash
python verify_snapshot.py
```

For a new analysis, use a Python 3.12 virtual environment. [Windows, macOS and Linux setup](MODEL_GUIDE.md#rerun-on-a-laptop) includes the exact commands.

```bash
python -m pip install -r requirements.txt
python -m unittest discover -v
python run.py --scenario Base_2027 --paths 0
python run.py
```

The repository keeps the summary results and all the inputs needed to regenerate the detailed ledgers. The full run also produces the individual simulation paths for each scenario.

The short run writes `quick_output/report.html`. The full run writes `run_output/report.html`. The [file checksums](snapshot_hashes.json) cover the reorganised edition. The [saved run manifest](run.json) records the seed, code hashes and the Python 3.13 environment that produced the linked results. The pinned Python 3.12 setup comes from the [earlier study](study_tables.json). Small numerical differences can arise across environments.

## Assumptions and limits

The [trade workbook](Zambia_Power_Trade.xlsx), [market settings](market.json) and [regional price series](sapp_dam_prices.csv) separate commercial assumptions from historical price inputs. Outages, curtailment, the tariff, credit terms and network loads are scenario inputs. The model treats plant output as a proxy for availability. A real contract would require evidence on outage histories, counterparties, wheeling rights and standby charges.

The report describes an illustrative study. It sends no orders and contains no live trading link.

**Chiyangi Katanga** · Commercial analytics · Zambia

## Automated checks

Run the tests above locally. The [GitHub Actions workflow](ci.yml) is a template in this single-directory edition. To enable it, move the file to `.github/workflows/ci.yml` on GitHub and commit the change.
