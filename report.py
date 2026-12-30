"""Render a portable, offline, browser-readable results file with a tariff sensitivity."""
from html import escape
import json
import math
import numpy as np
import pandas as pd

CSS = """
:root{color-scheme: light;--ink:#112f3d;--teal:#006b60;--line:#d6e1e2;--warm:#b7482f}
*{box-sizing:border-box}body{margin:0;background:#f3f6f5;color:var(--ink);font:15px/1.5 system-ui, sans-serif;font-variant-numeric:tabular-nums}
main{max-width:1080px;margin:auto;padding:30px 25px 50px}
header{background:#123341;padding:28px 32px;color:white;border-top:5px solid #dd995a}
h1,h2,h3,p{margin:0}h1{font-size:clamp(26px,4vw,41px);line-height:1.2;letter-spacing:-.04em;margin:9px 0}
h2{font-size:23px;letter-spacing:-.03em}h3{font-size:17px;margin-bottom:7px}
header p{color:#dce9eb;max-width:810px}.eyebrow{font-size:11px;letter-spacing:.16em;text-transform:uppercase;font-weight:700;color:#9de2d4}
nav{display:flex;gap:8px;flex-wrap:wrap;margin:16px 0}
button{font:600 14px system-ui;cursor:pointer;border:1px solid #bfd1d0;background:white;color:var(--teal);padding:10px 18px;border-radius:6px}
button[aria-pressed=true]{background:var(--teal);color:white;border-color:var(--teal)}
section,.panel{padding:22px 25px;background:white;border:1px solid var(--line);margin:13px 0;border-radius:8px}
.small,small{color:#4d6571;font-size:13px;line-height:1.5}h2+p,.small+p{margin-top:4px}
.kpi{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin:19px 0 8px}
.kpi div{border-top:3px solid #67a69d;padding:12px 0 6px}.kpi span{font-size:13px;color:#48616a}.kpi strong span{font-size:inherit;color:var(--teal)}.kpi strong .negative{color:var(--warm)}
.kpi strong{display:block;font-size:clamp(21px,2.5vw,27px);line-height:1.35;letter-spacing:-.03em}
.money{color:var(--teal)}.negative{color:var(--warm);font-weight:650}
.split{display:grid;grid-template-columns:1fr 1fr;gap:25px;margin:14px 0 0}
dl{margin:0}dl div{display:flex;gap:8px;justify-content:space-between;padding:7px 0;border-bottom:1px solid #e6eeef;font-size:14px}
dd{margin:0;font-weight:650;text-align:right;white-space:nowrap}
.slider{background:#edf6f3;padding:18px;margin-top:18px;border-radius:6px}
.slider input{accent-color:var(--teal);width:100%;margin:13px 0;cursor:pointer}
.slider label{display:flex;align-items:center;justify-content:space-between;gap:8px;font-weight:700}
.slider output{font-size:20px;color:var(--teal);white-space:nowrap}
.slider p{font-size:14px;margin-bottom:5px}
.scroll{overflow-x:auto;margin:12px 0}
table{border-collapse:collapse;width:100%;font-size:14px;white-space:nowrap}
th,td{padding:10px 9px;border-bottom:1px solid #dfebea;text-align:right}
th{background:#eef3f4;font-size:12px}td:first-child,th:first-child{text-align:left}
tr:last-child td{border-bottom:none} .lead{color:#315364;margin-top:8px}
.note{border-left:4px solid #c67c42;background:#fdf4e9;margin:14px 0 2px;padding:12px 15px;font-size:14px}
figure{margin:12px 0}svg{display:block;max-width:100%;height:auto}
figcaption{font-size:12px;color:#48616a}summary{cursor:pointer;font-size:17px;font-weight:650}
details p{margin:9px 0}footer{margin-top:18px}
@media(max-width:740px){main{padding:12px 10px}header,section,.panel{padding:17px 14px}.split{grid-template-columns:1fr;gap:16px}.kpi{grid-template-columns:1fr 1fr}button{padding:10px 12px}
dt,dd{font-size:13px}.scroll table{font-size:13px}td,th{padding:9px 7px}th:first-child,td:first-child{position:sticky;left:0;background:#f4f8f7;box-shadow:2px 0 3px #13272f0c;white-space:normal;min-width:104px}.slider{padding:14px}.slider output{font-size:17px}}
@media print{body{background:white;font-size:11px}main{padding:0}nav,.slider{display:none}article[hidden]{display:block!important}article{break-before:page}article:first-of-type{break-before:auto}section,figure{break-inside:avoid}header{color:#112f3d;background:white}header p,header .eyebrow{color:#112f3d}table{font-size:11px}.scroll{overflow:visible}}
"""
JS = """
const buttons=[...document.querySelectorAll('nav button')],books=[...document.querySelectorAll('article')];
function select(i){books.forEach((s,j)=>{s.hidden=j!==i;buttons[j].setAttribute('aria-pressed',String(i===j))})}
buttons.forEach((b,i)=>b.onclick=()=>select(i));select(0);
for(const box of document.querySelectorAll('.slider')){
 const v=box.querySelector('input'),thresholds=JSON.parse(box.querySelector('script').textContent);
 function price(){let lo=0,hi=thresholds.length;
 while(lo<hi){let mid=Math.floor((lo+hi)/2); if(thresholds[mid]<=+v.value)lo=mid+1;else hi=mid}
 box.querySelector('output').textContent='$'+(+v.value).toFixed(2)+'/MWh';
 box.querySelector('b').textContent=(100*lo/Number(box.dataset.n)).toFixed(2)+'%';}
 v.oninput=price;price();
}
"""

def money(x,dec=0):
    if not math.isfinite(x):
        return "n.a."
    return ("−" if x<0 else "")+f"\u0024{abs(x):,.{dec}f}"

def signed(x):
    shade="negative" if x<0 else "money"
    return f'<span class="{shade}">{money(x)}</span>'

def pct(x):
    return f"{x:.2%}" if np.isfinite(x) else "n.a."

def table(headers,rows):
    hs="".join(f'<th scope="col">{x}</th>' for x in headers)
    rs="".join("<tr>"+"".join(f"<td>{x}</td>" for x in row)+"</tr>" for row in rows)
    return f'<div class="scroll"><table><thead><tr>{hs}</tr></thead><tbody>{rs}</tbody></table></div>'

def pairs(items):
    return "<dl>"+"".join(f"<div><dt>{title}</dt><dd>{val}</dd></div>" for title,val in items)+"</dl>"

def distribution(profits):
    lo=min(float(profits.min()),0.)
    hi=max(float(profits.max()),1.)
    counts,edges=np.histogram(profits,bins=36,range=(lo,hi))
    scale=lambda x: 20+(x-lo)*440/(hi-lo)
    cols=[]
    for i,n in enumerate(counts):
        x,y=scale(edges[i]),n/counts.max()*108
        width=scale(edges[i+1])-x
        col="#b7482f" if edges[i+1]<=0 else "#10796e"
        tip=f"{money(edges[i])} to {money(edges[i+1])}, {n:,} years"
        cols.append(f'<rect x="{x:.1f}" y="{127-y:.1f}" width="{width-1.3:.1f}" height="{y:.1f}" fill="{col}"><title>{tip}</title></rect>')
    zero=scale(0)
    return f"""<figure><svg viewBox="0 0 480 157" role="img" aria-label="Frequency distribution of annual profit, in US dollars">
    {''.join(cols)}<path d="M20 127H460 M{zero} 16V128" stroke="#597380" stroke-width="1.3"/>
    <g fill="#3f5a64" font-size="12"><text x="20" y="146">{money(lo)}</text><text x="460" text-anchor="end" y="146">{money(hi)}</text>
    <text x="{max(44,min(436,zero))}" text-anchor="middle" y="12">$0</text></g></svg>
    <figcaption>Each bar counts simulated years in a profit range. The vertical line marks zero.</figcaption></figure>"""

def usd2(x):
    return money(x,2) if np.isfinite(x) else "not reachable"

def decision_sections(a,c):
    t,j,s,b=(a[x] for x in ("producer_terms","joint_event_capital","customer_structures","battery_lease"))
    names={"Base_2027":"Base 2027","Kafue_dry":"Kafue drought","Both_rivers_dry":"Both rivers dry","Stress":"Stress"}
    late=c["risk_terms"]["extra_collection_days"]
    k=c["linked"]
    out=['<section><h2>What must the producer agree to?</h2><p class="small">Base case, mixed procurement. Each row finds the single term that brings the chance of an annual loss to 5%, changing nothing else. Compensation starts below 95% availability.</p>']
    out.append(table(["Plant availability","Mean profit today","Chance of loss","Compensation / MWh, no cap","Loss chance, full cost but 15% cap","Or purchase price","Or sale price"],
      [[pct(x.primary_availability),signed(x.mean_profit_usd),pct(x.loss_probability),usd2(x.compensation_for_5pct_loss_usd_mwh),
        pct(x.loss_probability_full_compensation_15pct_cap),usd2(x.purchase_price_for_5pct_loss_usd_mwh),usd2(x.sale_price_for_5pct_loss_usd_mwh)] for x in t.itertuples()]))
    out.append(f'<p class="note">Full replacement cost is {money(t.full_cost_compensation_usd_mwh.iloc[0],2)}/MWh. The 15% cap is a share of annual purchase value. At 80% availability the compensation bill reaches {pct(t.cap_needed_p95_share_of_contract.iloc[0])} of that value in a 1-in-20 year.</p></section>')
    out.append('<section><h2>How much cash survives a joint failure?</h2><p class="small">Primary supply and imports stop together, starting in the worst month. The rest of the year runs perfectly, so these are floors, not forecasts.</p>')
    out.append(table(["Event","Backup available","Event cost","Annual profit","Peak cash need",f"Peak if customer pays {late} days late"],
      [[f"{x.event_days} days" if x.event_days else "None",pct(x.backup_share),signed(-x.event_loss_usd) if x.event_days else money(0),signed(x.annual_profit_usd),money(x.peak_funding_usd),money(x.peak_funding_late_payment_usd)] for x in j.itertuples()]))
    out.append('<p class="note">When backup costs more than the sale price plus the penalty, the trader loses less by failing to deliver. A customer will want a higher penalty to remove that incentive.</p></section>')
    out.append(f'<section><h2>Which promise can undercut the mine tariff?</h2><p class="small">Every structure sells at {money(s.sale_usd_mwh.iloc[0],2)}/MWh, {k["customer_discount"]:.0%} below an assumed {money(k["reference_tariff_usd_mwh"],2)} reference tariff. Actual mine tariffs are bilateral. In the top-up structures the mine keeps its ZESCO supply and the trader owes no penalty. Any ZESCO standby charge would reduce the mine saving.</p>')
    out.append(table(["Structure","Grid case","Mean profit","Chance of loss","Share of mine load","Peak cash, 95th pct","Mine saving"],
      [[x.structure,names.get(x.scenario,escape(x.scenario)),signed(x.mean_profit_usd),pct(x.loss_probability),pct(x.share_of_mine_load),money(x.p95_peak_draw_usd),money(x.mine_saving_usd)] for x in s.itertuples()]))
    out.append("</section>")
    q,v,w,x,z=(a[y] for y in ("regional_price","supplier_price_ceiling","line_failures","solar_mix","shared_failures"))
    title=lambda y: names.get(y,escape(y))
    out.append('<section><h2>What if a drought drives up SAPP prices?</h2><p class="small">Top-up contract, primary plant plus imports. The trader stops importing once the landed price passes the sale price, so profit settles at a floor. The last column is what the producer would gain by exporting instead of serving this contract.</p>')
    out.append(table(["Grid case","SAPP average / MWh","Mean profit","Chance of loss","Imports MWh","Producer gain from diverting / MWh"],
      [[title(y.scenario),money(y.sapp_average_usd_mwh),signed(y.top_up_mean_profit_usd),pct(y.top_up_loss_probability),f"{y.import_mwh:,.0f}",money(y.producer_gain_from_diverting_usd_mwh,2)] for y in q.itertuples()]))
    out.append('<p class="note">The floor depends on the producer honouring its price. Highest primary price before mean profit reaches zero: '+", ".join(f"{title(y.scenario)} {money(y.break_even_primary_price_usd_mwh,2)}" for y in v.itertuples())+'.</p></section>')
    mine=w.mine.iloc[0]
    out.append(f'<section><h2>Which single failure hurts most?</h2><p class="small">Mine connected at {escape(mine)}. Daily cost against a normal day. This is a simplified path model with placeholder loads, usable ratings and some circuit counts. Verify it with ZESCO before use.</p>')
    top=w[(w.mine==mine)&(w.loss_type!="None")].head(16)
    yes=lambda y: "open" if y else "lost"
    out.append(table(["Asset lost","Type","Primary path","Import path","Backup path","Undelivered / day","Firm cost / day","Top-up cost / day"],
      [[escape(y.asset),y.loss_type,yes(y.primary_path),yes(y.import_path),yes(y.backup_path),f"{y.undelivered_mwh_day:,.0f} MWh",money(y.firm_cost_usd_day),money(y.top_up_cost_usd_day)] for y in top.itertuples()])+"</section>")
    out.append('<section><h2>What do shared failures cost?</h2><p class="small">Base case. One event stops the primary plant, imports and backup together. Frequency and length are assumptions.</p>')
    out.append(table(["Case","Firm mean profit","Firm worst 5%","Firm shortfall MWh","Top-up mean profit"],
      [[y.case,signed(y.firm_mean_profit_usd),signed(y.firm_worst_5pct_usd),f"{y.firm_short_mwh:,.0f}",signed(y.top_up_mean_profit_usd)] for y in z.itertuples()])+"</section>")
    out.append(f'<section><h2>Does solar reduce the exposure?</h2><p class="small">Solar is bought at {money(k["solar_purchase_usd_mwh"],2)}/MWh at source and used first. The gap is energy left for backup, or for ZESCO under a top-up contract. Evening means 18:00 to 22:00.</p>')
    out.append(table(["Grid case","Contract","Primary plant","Solar MW","Mean profit","Evening gap MWh","Other hours MWh","Evening share"],
      [[title(y.scenario),y.contract,y.primary_plant,y.solar_mw,signed(y.mean_profit_usd),f"{y.evening_gap_mwh:,.0f}",f"{y.other_hours_gap_mwh:,.0f}",pct(y.evening_share_of_gap)] for y in x.itertuples()]))
    out.append('</section><section><h2>What lease can the battery carry?</h2><p class="small">Daily four-hour interruption, no unplanned outages.</p>')
    out.append(table(["Grid case","Assumed lease / month","Contract breaks even at","Battery beats no battery up to"],
      [[names.get(x.scenario,escape(x.scenario)),money(x.assumed_lease_usd_month),money(x.contract_break_even_lease_usd_month) if np.isfinite(x.contract_break_even_lease_usd_month) else "never",money(x.lease_where_battery_beats_none_usd_month)] for x in b.itertuples()])+"</section>")
    return "".join(out)

def report(output,manifest,bridge,gridfacts,rows,risk,limits,answers=None):
    d,c=manifest["inputs"],manifest["settings"]
    scenario_titles={"Base_2027":"Base 2027","Kafue_dry":"Kafue drought","Both_rivers_dry":"Both rivers dry","Stress":"Stress"}
    names={"import_only":"Imports only","ppa_cover":"Primary + backup","mixed":"Mixed procurement",
           "mixed_outage":"Daily outage","storage_outage":"Daily outage with battery"}
    start=c["outage_start_hour"]
    body,nav=[],[]
    for i,fact in enumerate(gridfacts):
        case=fact["scenario"]
        title=escape(scenario_titles.get(case,case))
        nav.append(f'<button aria-controls="book{i}">{title}</button>')
        book=[x for x in rows if x["scenario"]==case]
        s=[x for x in limits if x["scenario"]==case]
        body.append(f'<article id="book{i}"><section><h2>{title}</h2><p class="lead">The national model used {fact["national_imports_gwh"]:,.1f} GWh of imports and left {fact["national_shed_gwh"]:,.1f} GWh of demand unserved. The import limit was fully used in {fact["full_import_hours"]:,} of {fact["hours"]:,} hours.</p>')
        if risk:
            r=risk[i]
            paths=pd.read_csv(output/case/"annual_paths.csv")
            thresholds=np.sort(paths.break_even_usd_mwh.dropna().values)
            strip=[("Mean annual profit",signed(r["mean_profit_usd"])),("Chance of loss",pct(r["loss_probability"])),
                   ("Peak draw, 95th percentile",money(r["p95_peak_draw_usd"])),("Years with no shortfall",pct(r["full_year_delivery_probability"]))]
            body.append('<div class="kpi">'+"".join(f'<div><span>{name}</span><strong>{value}</strong></div>' for name,value in strip)+"</div>")
            riskrows=[("Mean profit in the worst 5%",signed(r["worst_5pct_mean_profit_usd"])),
                      ("Average share of energy delivered",pct(r["mean_delivery_share"])),
                      ("Average annual shortfall",f'{r["mean_short_mwh"]:,.1f} MWh'),
                      (f'Chance of exceeding the {money(c["credit_limit_usd"])} line',pct(r["line_breach_probability"])),
                      ("95th percentile break-even per MWh",money(r["p95_break_even_usd_mwh"],2))]
            body.append(f"""<div class="split"><div><h3>Annual profit after funding</h3>{distribution(paths.profit_usd)}</div>
              <div><h3>Delivery and funding risk</h3>{pairs(riskrows)}</div></div>
              <p class="small">Each of the {r['paths']:,} years uses the mixed procurement strategy with unexpected outages, floating replacement costs, currency changes and payment risk. The national dispatch is fixed within this case.</p>
              <div class="slider" data-n="{r['paths']}"><label for="price{i}">Test the sale price <output for="price{i}">{money(d['sale'],2)}/MWh</output></label>
              <input id="price{i}" type="range" min="0" max="{max(200,2*d['sale'])}" value="{d['sale']}" step="0.01">
              <p><b>{pct(1-r['loss_probability'])}</b> of simulated years cover all modelled costs at this price.</p>
              <div class="small">Only this percentage updates. Orders and physical performance stay fixed. Other figures use the original sale price.</div>
              <script type="application/json">{json.dumps(thresholds.tolist(),separators=(',',':'))}</script></div>""")
            if "primary_availability" in r:
                k=c["linked"]
                body.append(f'''<p class="note">The primary plant is available {r['primary_availability']:.0%} of days, as assumed in the national model. It is down for {r['mean_outage_days']:.0f} days in an average year, in outages averaging {k['primary_mean_outage_days']:g} days. Transmission curtails regional trades on {k.get('import_dayahead_curtailment_by_case',{}).get(case,k['import_dayahead_curtailment']):.0%} of days, and national load shedding cuts wheeled power pro rata. Shared failures stop every source for {r['mean_shared_days']:.1f} full days in an average year, plus short disturbances.</p>''')
        else:
            body.append('<p class="small">Deterministic run. No risk paths requested.</p>')
        if risk:
            body.append('<h3 style="margin-top:20px">Does access to regional imports add value?</h3>')
            compare_rows=[]
            for label,prefix in [("Primary + backup","ppa_cover_"),("Mixed procurement","")]:
                compare_rows.append([label,signed(r[prefix+"mean_profit_usd"]),
                    signed(r[prefix+"worst_5pct_mean_profit_usd"]),signed(r[prefix+"risk_adjusted_usd"]),
                    pct(r[prefix+"full_year_delivery_probability"])])
            body.append(table(["Same simulated years","Mean profit","Worst 5% mean","Risk-adjusted","Full years served"],compare_rows))
            body.append(f"""<p class="small">The comparison gives {c['downside_weight']:.0%} weight to average profit in the worst 5% of years and the balance to overall mean profit. The mixed plan changes this score by {money(r['incremental_score_usd'])} before any separate fee for import rights.</p>""")
        body.append('</section><section><h2>Contract alternatives</h2>')
        body.append(f'<p class="small">Annual results before tax, with fixed prices, on-time collection and no unplanned plant outages. The simulated results above include them. The last two rows add a planned {d["outage_hours"]:g}-hour daily interruption beginning at {start:02d}:00.</p>')
        body.append(table(["Purchase plan","Energy served","Backup MWh","After funding","Break-even / MWh","Peak draw"],
            [[names[x["strategy"]],pct(x["delivery_share"]),f'{x["backup"]:,.0f}',signed(x["profit_usd"]),
            money(x["break_even_usd_mwh"],2),money(x["peak_draw_usd"])] for x in book]))
        body.append('<p class="small">The mixed plan can use the primary contract, regional imports and local backup. Import-only delivery is capped by assumed rights and spare capacity. A break-even price on partial delivery still leaves a physical shortfall.</p></section>')
        if s:
            body.append(f"""<section><h2>How much power can the battery use?</h2>
            <p class="small">The daily interruption is unchanged. Only the primary supply limit increases. The {c['battery']['power_mw']:g} MW / {c['battery']['capacity_mwh']:g} MWh battery starts empty and incurs lease and wear charges.</p>""")
            body.append(table(["Source limit","Spare at meter","Peak stored","Battery output","Annual profit","Change in profit"],
                [[f'{x["source_limit_mw"]:g} MW',f'{x["spare_delivered_mw"]:.2f} MW',f'{x["peak_soc_mwh"]:.2f} MWh',
                  f'{x["battery_output_mwh"]:,.0f} MWh',signed(x["profit_usd"]),signed(x["incremental_profit_before_extra_capacity_fee_usd"])] for x in s]))
            body.append('<p class="note">Incremental energy purchases are included. Any extra fixed charge for higher supply capacity would reduce the gain. A larger source limit may have little value when other charging energy is already available.</p></section>')
        body.append("</article>")
    extra=decision_sections(answers,c) if answers else ""
    compare=table(["Single delivery period","Gap","Delivered","Before interest","After interest","Cash tied up"],
      [[label,f"{row.gap_days:g} days",f"{row.delivered_mwh:,.0f} MWh",signed(row.before_interest_usd),
        signed(row.after_interest_usd),money(row.cash_before_collection_usd)]
          for label,row in zip(["No interruption","Workbook terms","Payment 30 days later"],bridge.itertuples())])
    doc=f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
    <title>Zambia power trading | Contract analysis</title><style>{CSS}</style><noscript><style>nav,.slider{{display:none}}</style></noscript></head><body><main>
    <header><div class="eyebrow">Zambia power trading</div><h1>Can the supply contract hold?</h1>
    <p>Illustrative {'hourly' if manifest['hashes']['market'] else str(d['mw'])+' MW'} mine contract at {money(d['sale'],2)}/MWh. The primary supplier charges {money(d['purchase'],2)}/MWh at source, with {d['loss']:.1%} losses and {money(d['wheel'],2)} wheeling per MWh delivered. All amounts are in US dollars.</p></header>
    <nav aria-label="National dispatch scenario">{''.join(nav)}</nav>{''.join(body)}{extra}
    <section><h2>Reconciliation to the Excel example</h2><p class="small">A separate {d['days']:g}-day block at {d['mw']:g} MW with {money(manifest['workbook_backup_price'])}/MWh backup. The annual runs also include recurring fees, a rolling cash balance and changing supply availability.</p>{compare}</section>
    <details class="panel" open><summary>Scope and assumptions</summary>
    <p>Regional price levels come from published SAPP monthly averages when the grid-linked settings are used. All other trading inputs are illustrative. No capacity, indicative tariff or trading right is confirmed. The mine is treated as part of existing national demand. A private agreement can reallocate existing power without adding generation.</p>
    <p>Annual costs include losses, transmission, backup, shortfall penalties, financing and overhead. Monthly standby costs are {money(d['cover_mw']*1000*c['cover_reservation_usd_kw_month'])} when backup is reserved. Collateral of {money(d['collateral'])} is released after final collection. Tax, initial capital expenditure and licence costs are excluded.</p>
    <p>The customer pays {d['gap']:g} days after supplier payment in the deterministic cases. Simulations treat {c['fixed_zmw_share']:.1%} of the sale as fixed in kwacha. Exceeding the credit line is reported as a financing need, with trading assumed to continue.</p>
    </details><footer class="small">The probabilities describe the chosen assumptions. Alternative national scenarios have no assigned probabilities.</footer></main>
    <script>{JS}</script></body></html>"""
    (output/"report.html").write_text(doc,encoding="utf-8")
