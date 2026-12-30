# Zambia electricity dispatch model

**29 December 2026 · Model revision 2**

The national solver supplies hourly demand, generation, imports and shortages to the [mine contract model](README.md). The standalone commands below use the [version 2 workbook](zambia_dispatch_inputs_v2.xlsx) and [reference results](reference_v2.csv). The linked trading study uses [version 4](zambia_dispatch_inputs_v4.xlsx).

[Merchant model](README.md) · [Hourly model](zambia_dispatch_fixed.py) · [Regression tests](test_dispatch.py)

## What the review found

I reproduced all 11 cases from the original model before changing it. The most consequential choice is how much water the model leaves between Itezhi-Tezhi (ITT) and Kafue Gorge Upper at year-end. Matching the opening volume increases the stress case shortfall by **786.36 GWh**. The base case still meets demand in every modelled hour.

| Annual domestic energy unserved | Original GWh | Revised GWh | Revised share of demand |
|---|---:|---:|---:|
| Base case | 0.0 | 0.0 | 0.00% |
| Stress | 1,857.0 | 2,643.4 | 13.72% |
| Stress with a 500 MW, 2,000 MWh battery | 1,857.0 | 2,643.4 | 13.72% |
| Stress with 1,000 MW more solar | 0.0 | 628.6 | 3.26% |

The stress case assumes annual domestic demand of 19,272 GWh, both new thermal blocks delayed, lower Kafue inflows, a 200 MW import limit and continuous priority for 150 MW of firm exports. It retains the 11.5 billion m³ Kariba budget. The default also allows the ITT reservoir to fall from 3 to 2 billion m³.

### Why the year-end rule matters

The supplied model uses a 60-day travel time. The first 60 days receive 150 m³/s released before January. The original stress optimisation releases only the 40 m³/s minimum during the final 60 days. Both behaviours can be physically feasible in a single year. Repeating that schedule with the same opening water each January requires replenishment outside the model.

| Calculation | Result |
|---|---:|
| Opening volume in transit at 150 m³/s | 777.60 million m³ |
| Original closing volume at 40 m³/s | 207.36 million m³ |
| Water drawn down in transit | 570.24 million m³ |
| Kafue Gorge Upper generation from that difference at 0.934 kWh/m³ | 532.60 GWh |
| Kafue Gorge Lower generation at 0.445 kWh/m³ | 253.76 GWh |
| Total effect in Stress | 786.36 GWh |

Revision 2 tracks this volume separately from the three reservoirs. The default sets the minimum ending volume to the opening amount. It protects the aggregate stock only. It does not prescribe a constant flow or match every hour of the next year. This is a planning assumption. Actual prior releases and a multi-year operating plan would be better evidence. The two drawdown runs relax this assumption and recover the original stress and solar shortfalls.

### What changes the solar result

An additional 1,000 MW at the assumed 23% capacity factor supplies 2,014.8 GWh in this run. The stress shortfall falls by that full amount. The 500 MW battery stays idle both with and without this solar addition. The model finds no economical way to shift energy given the deficit, storage losses and flexibility of hydro. A separate test charges the battery with 10 MWh of surplus and recovers 8.1 MWh at 81% efficiency.

| Scenario | Difference from Stress | Unserved GWh |
|---|---|---:|
| Stress_drawdown | Allow lower year-end water in transit | 1,857.0 |
| Solar_drawdown | Same relaxation plus 1,000 MW solar | 0.0 |
| Stress_no_firm | Remove the assumed 150 MW export obligation | 1,329.4 |
| Solar_no_firm | Same change plus 1,000 MW solar | 0.0 |
| Stress_coal_on | Restore two 300 MW thermal blocks on the assumed dates | 330.4 |
| Solar_battery | Add 1,000 MW solar and the four-hour battery | 628.6 |
| Solar_Kariba8 | Add 1,000 MW solar and cut Kariba to 8 billion m³ | 1,384.6 |
| Solar_ITT3 | Add 1,000 MW solar and restore the ITT reservoir to 3 billion m³ | 2,105.6 |
| Solar_1300 | Add 1,300 MW solar | 42.6 |
| Solar_1350 | Add 1,350 MW solar | 0.0 |

Solar additions are relative to 1,127.5 MW in Stress. The last two trials bracket a change in the result under this profile. They cannot establish a minimum investment or guarantee adequacy. Firm exports total 1,314 GWh per year under the 150 MW assumption. The no_firm cases measure exposure to that assumption. They convey no contractual right to interrupt exports. Both_rivers_dry is a separate sensitivity that starts from Kafue_dry and keeps the base thermal programme and import limit.

### Two financial and capacity reporting errors

- **The original 744.36 MW of “unused supply” combined unlike quantities.** It added 276.11 MW of energy already sold on average, 400 MW of unused import capacity and 68.25 MW of idle oil capacity. The new report shows actual annual spot exports in Energy, unused import and oil limits in Checks, and renewable curtailment separately. It makes no claim about firm spare capacity.
- **The original US$70.79 million “fuel and import cost” was a net figure.** In that same run, gross fuel and imports were US$235.96 million. Hydro charges of US$13.12 million and spot receipts of US$178.29 million explain the difference. In the revised base dispatch the equivalent figures are US$239.63 million gross, US$12.33 million hydro, US$137.65 million spot receipts and US$114.32 million net. Hourly import payments and spot receipts use their own hourly prices.

The objective adds a shortage penalty to net variable cost. Cost bands apply to the first 5%, next 10% and remaining 85% of hourly domestic demand. The penalty represents assumed harm, separate from cash outlays. Annual costs exclude fixed generation charges, project capital costs, network costs and receipts from firm exports. A negative net variable cost in Good_rains reflects assumed spot sales. The model cannot calculate utility profit or rank investments by return.

## Other corrections and checks

- A linear demand rescaling cancelled the mining-share input. Mining is now a constant share of average underlying load. An exponent fits the residual weekday and weekend profile to both the peak and annual mean. The extra flat MW block is added last. Solar and run-of-river scaling respect their output caps and fail clearly on impossible targets.
- The model uses the selected calendar, including 29 February in 2024. An existing thermal block can start the horizon at an unknown dispatch. A block commissioned later enters at its minimum output and then ramps against available capacity. Availability remains a constant derating.
- Charge and discharge share the inverter. The battery starts and finishes at 50% with symmetric losses. The checks reject simultaneous charge and discharge. A solver result with a simultaneous spot sale and domestic shortfall also fails. Firm exports remain a fixed obligation in the main runs.
- Each run checks hourly power, reservoir and battery balances, transit arrivals and closing stock, Kariba usage, operating limits, trade, thermal ramps, reserve headroom and objective cost. Validation runs under optimised Python as well. Stored checks cover 192,744 scenario-hours, including one leap year. The largest power discrepancy was below 0.000001 MW. The recomputed cost agreed with each solver objective within US$0.001.
- The 12 regression tests exercise active battery operation, stored energy at the horizon, input errors, inheritance, zero overrides, physical constraints, tariff accounting and leap-year profiles. Run the tests from the repository root with `python -m unittest -v test_dispatch`.

## Rerunning the model

From this directory, use Python 3.12. SciPy supplies the HiGHS solver.

```bash
python -m pip install -r requirements.txt
python -m unittest -v test_dispatch.py
python zambia_dispatch_fixed.py --list
python zambia_dispatch_fixed.py Base_2027 Stress Stress_solar --jobs 2 --out trial
python zambia_dispatch_fixed.py --out all_cases
```

Use one process on a machine with limited memory. The default writes CSV files, report_data.json and the PNG into run. An existing non-empty destination receives a new timestamped subfolder. For a different input workbook, pass `--inputs my_inputs.xlsx`. Use an unmodified copy of the supplied inputs for the regression tests.

1. Edit the Parameters sheet. Values in the scenario columns are numeric except the parent name. Blank settings inherit from row 70, with Base_2027 as the default parent. A zero overrides its parent. Row 71 selects the year. Row 72 sets the fraction of opening water in transit to protect. Save numeric inputs before running.
2. For a new case add a column with a unique name in row 1, choose a parent in row 70 and change only the affected settings. The solar input is total installed MW. The original Drought_2024_repeat name is accepted as an alias for Kafue_dry in the supplied revision. Create a new name when changing the meaning of a labelled scenario. The chart captions and Audit notes describe the reference definitions.
3. Edit Monthly and Hourly only when changing the relative profiles. The model normalises the weights. To use metered hourly demand, solar or hydrology directly, replace the synthetic profiles in build_profiles and rerun the reconciliation checks.

### Reading the output files

- CSV power is MW for one-hour intervals in Zambian local time. Sum hourly MW and divide by 1,000 for GWh. Water flows are million m³ per hour. Reservoirs and water in transit are end-of-hour million m³. State of charge is MWh. The hourly price column is the marginal system value in US$/MWh. Separate columns list the assumed trade prices. Cost fields ending in _musd are millions of US dollars.

## Historical scope and sources

The input workbook supplies the demand shapes, inflows, solar profile assumptions, thermal costs, availability and trade constraints. Keep the published, derived and placeholder distinctions in the input notes. No probability weights are assigned.

- [ERB 2025 Annual Statistical Bulletin](https://www.erb.org.zm/wp-content/uploads/files/statBullet2025.pdf), tables 13 and 16–18, and [2025 Energy Sector Report](https://www.erb.org.zm/wp-content/uploads/files/esr2025.pdf). The original coal reference included Ngonye solar at 39.58 GWh in 2024 and 23.25 GWh in 2025. The historical model includes only Maamba in its coal fleet. The revised comparison uses Maamba at 2,133.45 and 2,078.90 GWh respectively. ERB lists Kariba North Bank and the Extension separately. The workbook shows North Bank alone and the sum of both reported figures, pending confirmation of the coverage of each series.
- [Zambezi River Authority 2024 Annual Report](https://www.zambezira.org/sites/default/files/ZAMBEZI%20RIVER%20AUTHORITY%202024%20ANNUAL%20REPORT_FINAL.pdf), section 1.2.4. The 2024 historical case uses the reported 9.309 billion m³ of water used by ZESCO. The 8 billion m³ allocation remains available as a drought sensitivity.
- [ZESCO Integrated Report 2025](https://www.zesco.co.zm/assets/documents/annual_reports/2025_ZESCO_Integrated_Report_Digital.pdf), Lake Kariba reservoir inflows. The 2025 case uses 14 billion m³ plus 3.81 billion m³ authorised, as a ceiling. Actual usage is unconfirmed.
- [ZRA Council of Ministers communiqué, 4 December 2026](https://zambezira.org/sites/default/files/COMMUNIQU%C3%89_44TH%20ZRA%20COM%20MEETING_4%20DEC%202026.pdf), item 5, and the [Zambezi River Authority Act](https://www.zambezira.org/sites/default/files/ZAMBEZI_RIVER_AUTHORITY_ACT_20_23ZIM.pdf), Annexure II. The working 2027 budget uses half of the 23 billion m³ joint allocation. A water budget alone cannot guarantee delivered output.

### Limits on decisions

The backcasts use partly calibrated inflows, fixed yields and annual trade averages. Revised Kafue Gorge Upper generation is about 9.2% below ERB in 2024 and 8.0% below in 2025. These gaps warrant checking actual flows and storage before relying on the forecast. The backcasts cannot independently validate reliability.

The optimisation sees the full year in advance, pools the country at one node and uses prescribed thermal availability. The 120 MW reserve rule measures spare hydro turbine capacity. Deliverability depends on water, machine status and transmission. Before sizing a project, obtain dated water releases, opening stocks and closing targets, metered load and generation, actual outage schedules, commissioning dates and hourly firm trade constraints. Test several consecutive water years with transmission limits and project costs.
