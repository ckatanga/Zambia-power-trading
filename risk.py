"""Conditional annual risk paths with fixed hourly orders and stochastic delivery."""
import math
import numpy as np
import pandas as pd
from finance import month_end_offsets, treasury, fixed_costs
from procurement import call_balance, outage_mask


def funding_paths(cost, units, ends, lags, deal):
    """Units are MWh adjusted for contractual FX and credit recovery."""
    n = len(cost)
    profit,interest,peak = np.zeros((3,n))
    breakeven = np.full(n,np.inf)
    for lag in np.unique(lags):
        use = lags == lag
        x,y = cost[use],units[use]
        def at(price):
            return treasury(x,y*np.asarray(price).reshape(-1,1),ends,lag,deal.collateral,deal.rate)[:3]
        profit[use],interest[use],peak[use] = at(deal.sale)
        # A zero-volume contract cannot recover costs at any positive sale tariff.
        valid = y.sum(1)>1e-8
        lo = np.zeros(len(x))
        hi = np.maximum(1.,2*(x.sum(1)+deal.collateral)/np.where(valid,y.sum(1),1))
        for _ in range(30):
            grow = valid & (at(hi)[0]<0)
            if not np.any(grow):
                break
            hi[grow]*=2
        else:
            raise ArithmeticError("Risk price search failed to bracket a solution.")
        for _ in range(36):
            mid=(lo+hi)/2
            neg=at(mid)[0]<0
            lo,hi=np.where(neg,mid,lo),np.where(neg,hi,mid)
        breakeven[use]=np.where(valid,hi,np.inf)
    return profit,interest,peak,breakeven


def simulate(name, plan, actual, deal, cfg, batch=96):
    """Replay a non-storage book with backup. Same draws across strategies and scenarios.

    Network headroom and the day-ahead schedule remain fixed within the named
    national case. Independent draws for each risk factor preserve batch invariance.
    """
    paths,rt=cfg["simulations"],cfg["risk_terms"]
    r = cfg["risk"][name]
    n = len(plan)
    if n%24 or paths<=0 or batch<=0 or plan.charge_order.max()>1e-8 or plan.discharge_order.max()>1e-8:
        raise ValueError("Use a non-storage book, whole days and positive simulation counts.")
    days=n//24
    ends=month_end_offsets(plan.index)
    start=np.r_[0, (ends[:-1]+1)*24]
    fixed=sum(fixed_costs(deal,cfg,"mixed").values())
    streams=[np.random.default_rng(s) for s in np.random.SeedSequence(cfg["seed"]).spawn(9)]
    output=[]
    schedule=plan.target.values
    outage = outage_mask(plan.index.hour,cfg["outage_start_hour"],deal.outage_hours)
    def hours(day):
        return np.repeat(day,24,axis=1)
    def months(x):
        return np.add.reduceat(x,start,axis=1)
    wheel=cfg["import_wheeling_per_delivered_mwh"]
    # Retain the month, not the 8,760-column paths, after settlement.
    costs,paid_units = np.zeros((2,paths,len(ends)))
    for i in range(0,paths,batch):
        b=min(batch,paths-i)
        size=(b,days)
        severe=streams[0].random(size)<r["supply_shock_day"]
        interrupted=(streams[1].random(size)<r["outage_day"])|severe
        closed=(streams[2].random(size)<r["route_day"])|severe
        up=streams[3].random(size)>=r["backup_failure_day"]
        sigma=r["regional_price_sigma"]
        x=np.exp(sigma*streams[4].standard_normal(size)-sigma**2/2)
        mult=hours(x*np.where(severe,rt["shock_price_multiplier"],1.))
        cover_price=actual.cover_price.values*mult
        rt_price=(actual.rt_price.values-wheel)*mult+wheel
        ppa=np.minimum(plan.ppa_order.values,actual.ppa_available.values*(1-hours(interrupted)*outage))
        available=actual.import_available.values*hours(~closed)
        da=np.minimum(plan.da_order.values,available)
        cover_cap=actual.cover_available.values*hours(up*np.where(severe,rt["shock_backup_available_fraction"],1.))
        booked=np.minimum(plan.cover_order.values,cover_cap)
        gap=np.maximum(0.,schedule-ppa-da-booked)
        spot,extra,short=call_balance(gap,available-da,cover_cap-booked,rt_price,cover_price)
        cover=booked+extra
        delivered=schedule-short
        if (np.max(abs(ppa+da+spot+cover-delivered))>1e-6 or
            np.max(da+spot-available)>1e-6 or np.max(cover-cover_cap)>1e-6):
            raise ArithmeticError("Simulation violated physical limits.")
        cs=months(ppa*deal.delivered_price+da*plan.da_price.values+
                  spot*rt_price+cover*cover_price+short*deal.penalty)+fixed
        sold=months(delivered)
        # One customer's payment pattern per path, including potential late payment.
        late=streams[5].random(b)<rt["late_payment_probability"]
        lag=deal.gap+late*rt["extra_collection_days"]
        default=streams[6].random(b)<rt["one_invoice_default_probability"]
        index=streams[7].integers(len(ends),size=b)
        dt=np.broadcast_to(np.diff(np.r_[0.,ends]),(b,len(ends))).copy()
        dt[:,0]+=lag
        dt/=365
        step=rt["annual_fx_log_drift"]*dt+rt["annual_fx_volatility"]*np.sqrt(dt)*streams[8].standard_normal(dt.shape)
        fx=cfg["initial_zmw_per_usd"]*np.exp(step.cumsum(1))
        share=cfg["fixed_zmw_share"]
        units=sold*((1-share)+share*cfg["initial_zmw_per_usd"]/fx)
        before_default=units.sum(1)
        units[np.arange(b),index]*=1-default*rt["loss_given_default"]
        costs[i:i+b],paid_units[i:i+b]=cs,units
        output.append(pd.DataFrame(dict(
            path=np.arange(i+1,i+b+1),delivered_mwh=sold.sum(1),short_mwh=short.sum(1),
            hours_short=(short>1e-6).sum(1),backup_mwh=cover.sum(1),imports_delivered_mwh=(da+spot).sum(1),
            shock_days=severe.sum(1),outage_days=interrupted.sum(1),gap_days=lag,
            invoice_default=default,end_fx_zmw_usd=fx[:,-1],nominal_invoice_usd=sold.sum(1)*deal.sale,
            fx_effect_usd=(before_default-sold.sum(1))*deal.sale,
            bad_debt_usd=(before_default-units.sum(1))*deal.sale,
            collections_usd=units.sum(1)*deal.sale,cost_before_interest_usd=cs.sum(1))))
    return summarise(name,pd.concat(output,ignore_index=True),costs,paid_units,ends,schedule,deal,cfg)


def summarise(name,records,costs,paid_units,ends,schedule,deal,cfg):
    """Fund each path, then report the same statistics for either risk engine."""
    paths,n=len(records),len(schedule)
    profit,interest,peak,threshold=funding_paths(costs,paid_units,ends,records.gap_days.values,deal)
    records["interest_usd"],records["profit_usd"],records["peak_draw_usd"]=interest,profit,peak
    records["break_even_usd_mwh"]=np.where(np.isfinite(threshold),threshold,np.nan)
    records["no_sale_volume"]=~np.isfinite(threshold)
    records["line_breach"]=peak>cfg["credit_limit_usd"]
    if not np.allclose(records.collections_usd-records.cost_before_interest_usd-interest,profit,atol=1e-4):
        raise ArithmeticError("Cash simulation failed.")
    tail=max(1,math.ceil(.05*paths))
    # Empirical order statistics include paths that cannot break even.
    required=np.sort(threshold)[math.ceil(.95*paths)-1]
    summary=dict(scenario=name,paths=paths,mean_profit_usd=profit.mean(),median_profit_usd=np.median(profit),
        p05_profit_usd=np.quantile(profit,.05),p95_profit_usd=np.quantile(profit,.95),
        worst_5pct_mean_profit_usd=np.sort(profit)[:tail].mean(),loss_probability=(profit<0).mean(),
        p95_peak_draw_usd=np.quantile(peak,.95),p99_peak_draw_usd=np.quantile(peak,.99),line_breach_probability=records.line_breach.mean(),
        full_year_delivery_probability=(records.hours_short==0).mean(),
        mean_hour_reliability=1-records.hours_short.mean()/n,
        mean_delivery_share=1-records.short_mwh.mean()/schedule.sum() if schedule.sum()>0 else np.nan,
        mean_short_mwh=records.short_mwh.mean(),mean_backup_mwh=records.backup_mwh.mean(),
        p95_break_even_usd_mwh=required if np.isfinite(required) else np.nan,
        no_sale_probability=records.no_sale_volume.mean(),
        all_conditions_met=((records.hours_short==0)&(profit>=0)&~records.line_breach).mean())
    w = cfg["downside_weight"]
    summary["risk_adjusted_usd"] = (1-w)*summary["mean_profit_usd"]+w*summary["worst_5pct_mean_profit_usd"]
    return records,summary
