"""Cash settlement for one contract. Customer receipts are distinct from invoices."""
import numpy as np
import pandas as pd
from procurement import outage_mask


def treasury(costs, receipts, month_ends, gap, collateral, rate, details=False):
    """Each row is a simulated year. Same-day flows net. Interest capitalises at events."""
    costs, receipts = (np.atleast_2d(np.asarray(x, dtype=float)) for x in (costs,receipts))
    if costs.shape!=receipts.shape or costs.shape[1]!=len(month_ends):
        raise ValueError("Monthly cost and receipt arrays must match the billing dates.")
    n = len(costs)
    if details and n!=1:
        raise ValueError("Detailed cash records require a single annual path.")
    events = {}
    for j, day in enumerate(month_ends):
        events.setdefault(int(day),[]).append(("cost",j))
        events.setdefault(int(day+gap),[]).append(("receipt",j))
    events.setdefault(0,[])
    release = max(events)
    cash, interest, peak = np.zeros((3,n))
    previous, rows = 0,[]
    for day in sorted(events):
        dt = day-previous
        charge = np.maximum(0.,-cash)*(rate*dt/365.)
        paid, collected = np.zeros((2,n))
        for kind,j in events[day]:
            if kind=="cost":
                paid += costs[:,j]
            else:
                collected += receipts[:,j]
        movement = collateral*(int(day==release)-int(day==0))
        opening = cash.copy() if details else None
        cash += collected-paid+movement-charge
        interest += charge
        peak = np.maximum(peak,-cash)
        if details:
            rows.append(dict(day=day,opening_cash_usd=opening[0],interest_usd=charge[0],
                        purchases_and_costs_usd=paid[0],customer_cash_usd=collected[0],
                        collateral_change_usd=movement,closing_cash_usd=cash[0],draw_usd=max(0.,-cash[0])))
        previous = day
    if not np.allclose(cash, (receipts-costs).sum(1)-interest, rtol=1e-10,atol=1e-5):
        raise ArithmeticError("Cash did not reconcile through collateral release.")
    return cash,interest,peak,pd.DataFrame(rows) if details else None


def excel_bridge(deal):
    """Independent hourly reconstruction of the 30-day screen, or its edited term."""
    records = []
    for label,duration,lag in [("uninterrupted",0.,deal.gap),
                               ("workbook",deal.outage_hours,deal.gap),
                               ("longer_gap",deal.outage_hours,deal.gap+30)]:
        # A fractional hour splits into available and unavailable subperiods.
        out = outage_mask(np.arange(24),17,duration)
        received = min(deal.mw,deal.source_mw*(1-deal.loss))
        primary = (1-out)*received
        backup = (1-out)*min(deal.mw-received,deal.cover_mw)+out*min(deal.mw,deal.cover_mw)
        delivered = (primary+backup).sum()*deal.days
        missing = max(0.,deal.mw*24*deal.days-delivered)
        cost = (primary*deal.delivered_price+backup*deal.cover_price).sum()*deal.days+missing*deal.penalty
        invoice = delivered*deal.sale
        principal = cost+deal.collateral
        interest = principal*deal.rate*lag/365.
        records.append(dict(case=label,days=deal.days,outage_hours_day=duration,gap_days=lag,
             source_mwh=primary.sum()*deal.days/(1-deal.loss),backup_mwh=backup.sum()*deal.days,
             delivered_mwh=delivered,unserved_mwh=missing,invoice_usd=invoice,
             cash_before_collection_usd=principal,before_interest_usd=invoice-cost,
             interest_usd=interest,after_interest_usd=invoice-cost-interest,
             break_even_usd_mwh=(cost+interest)/delivered if delivered>1e-8 else None))
    return pd.DataFrame(records)


def fixed_costs(deal,cfg,strategy):
    standby = 0 if strategy=="import_only" else deal.cover_mw*1000*cfg["cover_reservation_usd_kw_month"]
    lease = cfg["battery"]["lease_usd_per_month"] if strategy=="storage_outage" and cfg["battery"]["power_mw"] else 0.
    return dict(reservation_usd=standby,overhead_usd=cfg["overhead_usd_month"],lease_usd=lease)


def month_end_offsets(index):
    dates = pd.DatetimeIndex(index).to_period("M").unique().to_timestamp("M")
    return (dates-index[0].normalize()).days.to_numpy()


def required_tariff(costs, volumes, dates, deal):
    """Uniform tariff giving nonnegative post-interest cash. Includes nonlinear draw costs."""
    if sum(volumes)<1e-8:
        return np.nan
    def net(price):
        return treasury(costs,volumes*price,dates,deal.gap,deal.collateral,deal.rate)[0][0]
    low,high=0.,max(1.,2*sum(costs)/sum(volumes))
    for _ in range(40):
        if net(high)>=0:
            break
        high*=2
    else:
        raise ArithmeticError("Could not bracket break-even tariff.")
    for _ in range(42):
        middle=(low+high)/2
        if net(middle)<0:
            low=middle
        else:
            high=middle
    return high


def annual_accounts(h,deal,cfg,strategy):
    cols=["target","delivered","unserved","ppa_source","ppa","import_source","da_import",
          "rt_import","backup","loss_mwh","charge","discharge","invoice_usd","ppa_usd",
          "da_usd","rt_usd","wheeling_usd","backup_usd","penalty_usd","wear_usd",
          "variable_usd","gross_usd"]
    m = h[cols].groupby(h.index.to_period("M")).sum()
    m.index.name = "month"
    m["hours_short"] = (h.unserved>1e-6).groupby(h.index.to_period("M")).sum()
    fixed = fixed_costs(deal,cfg,strategy)
    for name,cost in fixed.items():
        m[name] = cost
    m["cost_usd"] = m.variable_usd+sum(fixed.values())
    m["before_interest_usd"] = m.invoice_usd-m.cost_usd
    dates = month_end_offsets(h.index)
    cost,volume = m.cost_usd.values,m.delivered.values
    cash,interest,peak,ledger = treasury(cost,m.invoice_usd.values,dates,deal.gap,
                                         deal.collateral,deal.rate,details=True)
    ledger.insert(0,"date",h.index[0].normalize()+pd.to_timedelta(ledger.day,unit="D"))
    summary = m.sum().to_dict()
    summary.update(strategy=strategy,interest_usd=interest[0],profit_usd=cash[0],peak_draw_usd=peak[0],
          credit_gap_usd=max(0.,peak[0]-cfg["credit_limit_usd"]),
          delivery_share=1-m.unserved.sum()/m.target.sum() if m.target.sum() else np.nan,
          hour_reliability=1-m.hours_short.sum()/len(h),
          break_even_usd_mwh=required_tariff(cost,volume,dates,deal),
          peak_soc_mwh=h.soc_mwh.max())
    return summary,m,ledger
