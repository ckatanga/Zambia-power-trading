"""Risk paths in which plant reliability, shortages and trade limits come from the grid model.

Differences from risk.simulate:
* primary and backup plant fail for days or weeks (two-state daily Markov chain);
* mean primary availability is read from the national workbook;
* national load shedding cuts wheeled energy pro rata;
* transmission curtailment of regional trades is known when orders are placed;
* the trader re-plans the day after an outage starts, using only past information;
* one shared failure can stop primary, imports and backup together;
* producer and customer contract terms are settled explicitly.
"""
import numpy as np
import pandas as pd
from finance import month_end_offsets
from procurement import merit_order, call_balance, failure_hurdle, outage_mask
from risk import summarise


def outage_chain(u, availability, mean_days):
    """True on days a unit is down. Starts from the long-run mix. u is paths x days."""
    if availability >= 1:
        return np.zeros(u.shape, bool)
    if availability <= 0:
        return np.ones(u.shape, bool)
    repair = 1/mean_days
    fail = repair*(1-availability)/availability
    if fail > 1:
        raise ValueError("Outage length is too short for this availability.")
    down = np.empty(u.shape, bool)
    down[:,0] = u[:,0] < 1-availability
    for t in range(1, u.shape[1]):
        down[:,t] = np.where(down[:,t-1], u[:,t] >= repair, u[:,t] < fail)
    return down


def availability(cfg, facts):
    k = cfg["linked"]
    x = k["primary_availability_override"]
    return facts[k["primary_source"]] if x is None else x


def curtailment(cfg, name):
    k = cfg["linked"]
    return k.get("import_dayahead_curtailment_by_case", {}).get(name, k["import_dayahead_curtailment"])


def shared_mask(u_major, u_short, cfg, hour):
    """Hourly share lost to a common failure: rare multi-day events plus brief disturbances."""
    z = cfg["linked"]["shared_failure"]
    fail, repair = z["major_per_year"]/365, 1/z["major_mean_days"]
    major = outage_chain(u_major, repair/(repair+fail), z["major_mean_days"])
    short = u_short < z["disturbances_per_year"]/365
    window = outage_mask(hour, z["disturbance_start_hour"], z["disturbance_hours"])
    return np.maximum(np.repeat(major,24,axis=1), np.repeat(short,24,axis=1)*window), major, short


def build_plans(grid, market, deal, cfg, name, use, firm, sun=None):
    """Orders for four information states: primary known up/down x route open/curtailed."""
    k, t = cfg["linked"], cfg["linked"]["contract"]
    target = market.target_mw.values-(0. if sun is None else sun)
    ppa = np.minimum(deal.source_mw, market.ppa_forecast_mw.values)*(1-deal.loss)*use["ppa"]
    imp = np.minimum(cfg["import_right_mw_at_source"], market.import_forecast_mw.values)*(1-cfg["import_loss"])*use["import"]
    cov = np.full(len(target), deal.cover_mw*use["cover"])
    da = market.da_usd_mwh.values/(1-cfg["import_loss"])+cfg["import_wheeling_per_delivered_mwh"]
    n = len(target)
    fallback = deal.cover_price if firm else deal.sale
    plans = {}
    for down in (0, 1):
        for shut in (0, 1):
            limits = np.column_stack([ppa*(1-down), imp*(1-shut), cov])
            # Paying more than the customer pays is only rational under a firm obligation.
            if not firm:
                limits[da >= deal.sale, 1] = 0
                if deal.delivered_price >= deal.sale:
                    limits[:,0] = 0
            extra = 0. if down or not use["ppa"] else failure_hurdle(cfg,name,fallback,deal.delivered_price)
            price = np.column_stack([np.full(n,deal.delivered_price), da+min(extra,1e6), np.full(n,deal.cover_price)])
            q = merit_order(limits, price, target)
            if not down and use["ppa"] and t["take_or_pay_share"] > 0:
                q = respect_take_or_pay(q, limits, price, target, grid.index.month.values, t["take_or_pay_share"])
            plans[down, shut] = q
    return plans, da


def respect_take_or_pay(q, limits, price, target, month, share):
    """Keep only the most valuable import hours within the monthly take-or-pay allowance."""
    q = q.copy()
    saving = price[:,0]-price[:,1]
    for m in np.unique(month):
        idx = np.flatnonzero((month==m) & (q[:,1]>0) & (saving>0))
        idx = idx[np.argsort(-saving[idx], kind="stable")]
        budget = (1-share)*target[month==m].sum()
        keep = np.cumsum(q[idx,1]) <= budget+1e-9
        for i in idx[~keep]:
            back = min(q[i,1], limits[i,0]-q[i,0])
            q[i,0] += back
            q[i,1] -= back
    return q


def simulate_linked(name, grid, market, actual_import, deal, cfg, facts, use=None, firm=True,
                    batch=96, fixed_monthly=None, sun=None, sun_price=0.):
    """sun is expected must-take solar at the meter (MWh by hour), bought at sun_price delivered."""
    use = dict(ppa=1, cover=1, **{"import":1}) if use is None else use
    k, t, r, rt = cfg["linked"], cfg["linked"]["contract"], cfg["risk"][name], cfg["risk_terms"]
    paths, n = cfg["simulations"], len(grid)
    days, ends = n//24, month_end_offsets(grid.index)
    start = np.r_[0, (ends[:-1]+1)*24]
    plans, da_price = build_plans(grid, market, deal, cfg, name, use, firm, sun)
    stack = np.stack([plans[0,0], plans[0,1], plans[1,0], plans[1,1]])       # state x hour x source
    streams = [np.random.default_rng(s) for s in np.random.SeedSequence(cfg["seed"]).spawn(12)]
    schedule = market.target_mw.values
    # The commercial link: a national shortage also reaches power wheeled across the grid.
    cut = 1-k["shed_exposure"]*(grid.shed/grid.demand).clip(0,1).values
    wheel = cfg["import_wheeling_per_delivered_mwh"]
    rt_base = market.rt_usd_mwh.values/(1-cfg["import_loss"])
    ppa_cap = np.minimum(market.ppa_actual_mw.values,deal.source_mw)*(1-deal.loss)*use["ppa"]*cut
    imp_cap = actual_import*use["import"]*cut
    sun_cap = np.zeros(n) if sun is None else sun*cut
    evening = (grid.index.hour>=18)&(grid.index.hour<22)
    cov_cap = np.minimum(market.cover_actual_mw.values,deal.cover_mw)*use["cover"]
    if fixed_monthly is None:
        fixed_monthly = cfg["overhead_usd_month"]+use["cover"]*deal.cover_mw*1000*cfg["cover_reservation_usd_kw_month"]
    A = availability(cfg, facts)
    unit_source = deal.purchase/(1-deal.loss)
    contract_value = schedule.sum()*unit_source
    hours = lambda x: np.repeat(x, 24, axis=1)
    months = lambda x: np.add.reduceat(x, start, axis=1)
    costs, units = np.zeros((2, paths, len(ends)))
    out = []
    hod = np.arange(n)
    for i in range(0, paths, batch):
        b = min(batch, paths-i)
        size = (b, days)
        severe = streams[0].random(size) < r["supply_shock_day"]
        chain = outage_chain(streams[1].random(size), A, k["primary_mean_outage_days"])
        closed = (streams[2].random(size) < r["route_day"]) | severe
        bdown = outage_chain(streams[3].random(size), k["backup_availability"], k["backup_mean_outage_days"])
        curtailed = streams[9].random(size) < curtailment(cfg, name)
        lost, major, blip = shared_mask(streams[10].random(size), streams[11].random(size), cfg, grid.index.hour)
        live = 1-lost
        down = chain                       # shocks hit routes, backup and price, plant reliability has one source
        # Yesterday's status is what the trader knows. Day one status is known at signing.
        known = np.c_[chain[:,:1], chain[:,:-1]]
        sigma = r["regional_price_sigma"]
        x = np.exp(sigma*streams[4].standard_normal(size)-sigma**2/2)
        mult = hours(x*np.where(severe, rt["shock_price_multiplier"], 1.))
        cover_price, rt_price = market.cover_actual_usd_mwh.values*mult, rt_base*mult+wheel
        state = hours(2*known+curtailed)
        order = stack[state, hod[None,:]]                                     # path x hour x source
        up = hours(~down)
        solar = sun_cap*live
        ppa = np.minimum(order[:,:,0], ppa_cap*up*live)
        room = imp_cap*hours(~closed & ~curtailed)*live
        da = np.minimum(order[:,:,1], room)
        cap = cov_cap*hours(~bdown*np.where(severe, rt["shock_backup_available_fraction"], 1.))
        if not k["shared_failure"]["backup_on_site"]:
            cap = cap*live
        booked = np.minimum(order[:,:,2], cap)
        gap = np.maximum(0., schedule-solar-ppa-da-booked)
        if firm:
            spot, extra, short = call_balance(gap, room-da, cap-booked, rt_price, cover_price)
        else:
            spot = extra = np.zeros_like(gap)
            short = gap
        cover = booked+extra
        delivered = schedule-short
        if (abs(solar+ppa+da+spot+cover-delivered).max() > 1e-6 or (da+spot-room).max() > 1e-6 or
                (cover-cap).max() > 1e-6 or (ppa-ppa_cap*up).max() > 1e-6):
            raise ArithmeticError("Linked simulation violated physical limits.")
        cs = months(ppa*deal.delivered_price+da*da_price+spot*rt_price+cover*cover_price
                    +short*deal.penalty*firm+solar*sun_price)+fixed_monthly
        # Producer terms. Outage days bound the contract quantity, so unavailable plant is never paid.
        offered = schedule*up*hours(~known)*cut*live*use["ppa"]
        top = np.maximum(0., t["take_or_pay_share"]*months(offered)-months(ppa))*unit_source
        cs += top
        missed = (schedule*(~up)*use["ppa"]).sum(1)
        eligible = np.maximum(0., missed-(1-t["guaranteed_availability"])*schedule.sum())
        paid = np.minimum(eligible*t["outage_compensation_usd_mwh"], t["compensation_cap_share"]*contract_value)
        excused = 0. if k["shared_failure"]["penalty_applies"] else np.minimum(short, schedule*lost).sum(1)
        relief = (excused+np.minimum(short.sum(1)-excused, t["customer_tolerance_share"]*schedule.sum()))*deal.penalty*firm
        cs[:,-1] -= paid+relief                                                # settled at the year-end true-up
        sold = months(delivered)
        late = streams[5].random(b) < rt["late_payment_probability"]
        lag = deal.gap+late*rt["extra_collection_days"]
        default = streams[6].random(b) < rt["one_invoice_default_probability"]
        index = streams[7].integers(len(ends), size=b)
        dt = np.broadcast_to(np.diff(np.r_[0.,ends]), (b,len(ends))).copy()
        dt[:,0] += lag
        dt /= 365
        step = rt["annual_fx_log_drift"]*dt+rt["annual_fx_volatility"]*np.sqrt(dt)*streams[8].standard_normal(dt.shape)
        fx = cfg["initial_zmw_per_usd"]*np.exp(step.cumsum(1))
        share = cfg["fixed_zmw_share"]
        u = sold*((1-share)+share*cfg["initial_zmw_per_usd"]/fx)
        before = u.sum(1)
        u[np.arange(b),index] *= 1-default*rt["loss_given_default"]
        costs[i:i+b], units[i:i+b] = cs, u
        out.append(pd.DataFrame(dict(
            path=np.arange(i+1,i+b+1), delivered_mwh=sold.sum(1), short_mwh=short.sum(1),
            hours_short=(short>1e-6).sum(1), backup_mwh=cover.sum(1), imports_delivered_mwh=(da+spot).sum(1),
            shock_days=severe.sum(1), outage_days=down.sum(1), gap_days=lag, invoice_default=default,
            shared_days=major.sum(1), disturbance_days=blip.sum(1), solar_mwh=solar.sum(1),
            evening_gap_mwh=((cover+short)*evening).sum(1), daytime_gap_mwh=((cover+short)*~evening).sum(1),
            primary_missed_mwh=missed, compensable_mwh=eligible, compensation_usd=paid,
            take_or_pay_usd=top.sum(1), end_fx_zmw_usd=fx[:,-1], nominal_invoice_usd=sold.sum(1)*deal.sale,
            fx_effect_usd=(before-sold.sum(1))*deal.sale, bad_debt_usd=(before-u.sum(1))*deal.sale,
            collections_usd=u.sum(1)*deal.sale, cost_before_interest_usd=cs.sum(1))))
    records = pd.concat(out, ignore_index=True)
    rec, summary = summarise(name, records, costs, units, ends, schedule, deal, cfg)
    summary.update(primary_availability=A, mean_outage_days=records.outage_days.mean(),
                   mean_shared_days=records.shared_days.mean(),
                   mean_import_mwh=records.imports_delivered_mwh.mean(),
                   mean_compensation_usd=records.compensation_usd.mean())
    return rec, summary, dict(costs=costs, units=units, ends=ends, schedule=schedule, contract_value=contract_value)
