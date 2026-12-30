"""Contract terms, survival capital and customer structures, built on the linked risk engine."""
import copy
from dataclasses import replace
import numpy as np
import pandas as pd
from finance import treasury, month_end_offsets, annual_accounts
from linked_risk import simulate_linked
from network import contingencies
from procurement import actuals, nominate, settle, market_data

PATHS = 2000


def _setup(cfg, **linked):
    c = copy.deepcopy(cfg)
    c["simulations"] = min(PATHS, cfg["simulations"])
    c["linked"].update(linked)
    return c


def _route(g, m, d, c):
    return actuals(g, m, d, c, "mixed").import_available.values


def _profits(costs, units, ends, lags, d):
    out = np.zeros(len(costs))
    for lag in np.unique(lags):
        z = lags == lag
        out[z] = treasury(costs[z], units[z]*d.sale, ends, lag, d.collateral, d.rate)[0]
    return out


def _solve(f, lo, hi, steps=40):
    """Smallest x with f(x) true, for a monotone test. NaN when even hi fails."""
    if not f(hi):
        return np.nan
    if f(lo):
        return lo
    for _ in range(steps):
        mid = (lo+hi)/2
        lo, hi = (lo, mid) if f(mid) else (mid, hi)
    return hi


def producer_terms(name, g, m, facts, d, cfg, target_loss=.05):
    """What outage compensation, purchase price or sale price makes each reliability level bankable."""
    rows = []
    for A in (.80,.85,.90,.95):
        c = _setup(cfg, primary_availability_override=A)
        c["linked"]["contract"].update(outage_compensation_usd_mwh=0., take_or_pay_share=0.)
        rec, s, raw = simulate_linked(name, g, m, _route(g,m,d,c), d, c, facts)
        lags = rec.gap_days.values
        def with_ld(rate, guarantee, cap):
            x = raw["costs"].copy()
            need = np.maximum(0., rec.primary_missed_mwh.values-(1-guarantee)*raw["schedule"].sum())
            pay = np.minimum(need*rate, cap*raw["contract_value"])
            x[:,-1] -= pay
            return _profits(x, raw["units"], raw["ends"], lags, d), pay
        ok = lambda p: (p<0).mean() <= target_loss
        full = d.cover_price-d.delivered_price
        rate = _solve(lambda z: ok(with_ld(z,.95,np.inf)[0]), 0., 1000.)
        p15 = with_ld(full,.95,.15)[0]
        puncapped, pay = with_ld(full,.95,np.inf)
        def price_shift(field):
            def test(x):
                if field=="sale":
                    return ok(_profits(raw["costs"], raw["units"], raw["ends"], lags, replace(d,sale=x)))
                e = replace(d, purchase=80.-x)
                rr, _, w = simulate_linked(name, g, m, _route(g,m,e,c), e, c, facts)
                return ok(_profits(w["costs"], w["units"], w["ends"], rr.gap_days.values, e))
            return test
        sale = _solve(price_shift("sale"), d.sale*.5, 400.)
        cut = _solve(price_shift("purchase"), 0., 80., steps=9)
        # Paying for 80% of contract volume even when the plant is down.
        paid_down = np.maximum(0., .8*raw["schedule"].sum()-(raw["schedule"].sum()-rec.primary_missed_mwh.values))
        rows.append(dict(scenario=name, primary_availability=A, mean_profit_usd=s["mean_profit_usd"],
            loss_probability=s["loss_probability"], full_cost_compensation_usd_mwh=full,
            compensation_for_5pct_loss_usd_mwh=rate,
            loss_probability_full_compensation_15pct_cap=(p15<0).mean(),
            mean_profit_full_compensation_uncapped_usd=puncapped.mean(),
            loss_probability_full_compensation_uncapped=(puncapped<0).mean(),
            cap_needed_p95_share_of_contract=np.quantile(pay,.95)/raw["contract_value"],
            sale_price_for_5pct_loss_usd_mwh=sale,
            purchase_price_for_5pct_loss_usd_mwh=80.-cut if np.isfinite(cut) else np.nan,
            mean_cost_unconditional_80pct_take_or_pay_usd=paid_down.mean()*d.purchase/(1-d.loss),
            paths=c["simulations"]))
    return pd.DataFrame(rows)


def joint_event(name, g, d, cfg):
    """Primary down and imports shut together. Backup may also fail. Worst calendar start."""
    hours = len(g)
    ends = month_end_offsets(g.index)
    start = np.r_[0, (ends[:-1]+1)*24]
    fixed = cfg["overhead_usd_month"]+d.cover_mw*1000*cfg["cover_reservation_usd_kw_month"]
    late = cfg["risk_terms"]["extra_collection_days"]
    monthly = lambda x: np.add.reduceat(x, start)
    def run(first, days, backup, gap, sale=d.sale):
        out = np.zeros(hours, bool)
        out[first*24:(first+days)*24] = True
        cover = np.where(out, min(d.mw, d.cover_mw*backup), 0.)
        ppa = np.where(out, 0., d.mw)
        short = d.mw-ppa-cover
        cost = monthly(ppa*d.delivered_price+cover*d.cover_price+short*d.penalty)+fixed
        p, _, peak, _ = treasury(cost, monthly(ppa+cover)*sale, ends, gap, d.collateral, d.rate)
        return p[0], peak[0]
    calm = run(0, 0, 1, d.gap)[0]
    rows = []
    for days in (0,30,60,90):
        for backup in ((1.,) if days==0 else (1.,.5,0.)):
            firsts = [0] if days==0 else [x for x in np.r_[0, ends[:-1]+1] if x+days<=hours//24]
            on_time = [run(x, days, backup, d.gap) for x in firsts]
            slow = [run(x, days, backup, d.gap+late) for x in firsts]
            rows.append(dict(scenario=name, event_days=days, backup_share=backup,
                annual_profit_usd=min(x[0] for x in on_time), event_loss_usd=calm-min(x[0] for x in on_time),
                peak_funding_usd=max(x[1] for x in on_time),
                peak_funding_late_payment_usd=max(x[1] for x in slow)))
    return pd.DataFrame(rows)


def structures(name, g, m, facts, d, cfg):
    """Same power, different promise to the mine, priced below the reference tariff."""
    k = cfg["linked"]
    price = k["reference_tariff_usd_mwh"]*(1-k["customer_discount"])
    e = replace(d, sale=price)
    rows = []
    for label, grid_block, scale, use, firm in [
        ("Firm supply, trader carries outages", True, 1., {"ppa":1,"cover":1,"import":1}, True),
        ("Primary plus imports, ZESCO tops up", True, 1., {"ppa":1,"cover":0,"import":1}, False),
        ("Cheap SAPP hours only, ZESCO tops up", True, 1., {"ppa":0,"cover":0,"import":1}, False)]:
        c = _setup(cfg)
        c["block_against_spot_exports"] = grid_block
        c["linked"]["contract"].update(outage_compensation_usd_mwh=0., take_or_pay_share=0.)
        mm = market_data(g, e, c)
        mm[["da_usd_mwh","rt_usd_mwh"]] *= scale
        rec, s, _ = simulate_linked(name, g, mm, _route(g,mm,e,c), e, c, facts, use=use, firm=firm)
        rows.append(dict(scenario=name, structure=label, sale_usd_mwh=price,
            mean_profit_usd=s["mean_profit_usd"], p05_profit_usd=s["p05_profit_usd"],
            loss_probability=s["loss_probability"], share_of_mine_load=s["mean_delivery_share"],
            p95_peak_draw_usd=s["p95_peak_draw_usd"],
            mine_saving_usd=rec.delivered_mwh.mean()*(k["reference_tariff_usd_mwh"]-price)))
    return pd.DataFrame(rows)


def battery_break_even_lease(grids, d, cfg):
    """Highest monthly lease at which the daily-interruption battery case still breaks even."""
    rows = []
    for name, (g, m, _) in grids.items():
        h = settle(nominate(g,m,d,cfg,"storage_outage",name), actuals(g,m,d,cfg,"storage_outage"), d, cfg)
        def profit(lease):
            c = copy.deepcopy(cfg)
            c["battery"]["lease_usd_per_month"] = lease
            return annual_accounts(h, d, c, "storage_outage")[0]["profit_usd"]
        zero = profit(0.)
        top = np.nan if zero < 0 else 1e6-_solve(lambda y: profit(1e6-y)>=0, 0., 1e6)
        plain = settle(nominate(g,m,d,cfg,"mixed_outage",name), actuals(g,m,d,cfg,"mixed_outage"), d, cfg)
        without = annual_accounts(plain, d, cfg, "mixed_outage")[0]["profit_usd"]
        rows.append(dict(scenario=name, assumed_lease_usd_month=cfg["battery"]["lease_usd_per_month"],
            profit_at_assumed_lease_usd=profit(cfg["battery"]["lease_usd_per_month"]),
            profit_without_battery_usd=without, contract_break_even_lease_usd_month=top,
            lease_where_battery_beats_none_usd_month=1e6-_solve(lambda y: profit(1e6-y)>=without, 0., 1e6)))
    return pd.DataFrame(rows)


def regional_price_test(name, g, m, facts, d, cfg):
    """Top-up structure across SAPP price levels, and the producer's temptation to sell elsewhere."""
    k = cfg["linked"]
    e = replace(d, sale=k["reference_tariff_usd_mwh"]*(1-k["customer_discount"]))
    c = _setup(cfg)
    rows = []
    now = m.da_usd_mwh.mean()
    for level in (50,60,70,80,90,100,125,150,200):
        mm = m.copy()
        mm["da_usd_mwh"] *= level/now
        mm["rt_usd_mwh"] = mm.da_usd_mwh+cfg["balancing_premium_per_source_mwh"]
        out = {}
        for label, use in (("both",{"ppa":1,"cover":0,"import":1}),("imports",{"ppa":0,"cover":0,"import":1})):
            out[label] = simulate_linked(name, g, mm, _route(g,mm,e,c), e, c, facts, use=use, firm=False)[1]
        # What the producer nets by exporting at this average price, on the same loss and wheeling.
        netback = level*(1-cfg["import_loss"])-cfg["import_wheeling_per_delivered_mwh"]
        rows.append(dict(scenario=name, sapp_average_usd_mwh=level, top_up_mean_profit_usd=out["both"]["mean_profit_usd"],
            top_up_loss_probability=out["both"]["loss_probability"], import_mwh=out["both"]["mean_import_mwh"],
            imports_alone_mean_profit_usd=out["imports"]["mean_profit_usd"],
            producer_gain_from_diverting_usd_mwh=netback-d.purchase))
    return pd.DataFrame(rows)


def drought_supplier_price(grids, d, cfg):
    """Highest primary price the top-up structure can absorb in each grid case."""
    k = cfg["linked"]
    e = replace(d, sale=k["reference_tariff_usd_mwh"]*(1-k["customer_discount"]))
    rows = []
    for name, (g,m,facts) in grids.items():
        c = _setup(cfg)
        c["simulations"] = min(500, c["simulations"])
        def mean(x):
            z = replace(e, purchase=80.-x)
            # Test the obligation, not the option to stop buying: price must stay below the resale price.
            return simulate_linked(name, g, m, _route(g,m,z,c), z, c, facts, use={"ppa":1,"cover":0,"import":1}, firm=False)[1]["mean_profit_usd"]
        ceiling = (e.sale-e.wheel)*(1-e.loss)
        cut = _solve(lambda x: mean(x)>=0, 80.-ceiling+1e-6, 80., steps=9)
        rows.append(dict(scenario=name, break_even_primary_price_usd_mwh=80.-cut, resale_ceiling_usd_mwh=ceiling))
    return pd.DataFrame(rows)


def solar_test(grids, d, cfg):
    """Add solar beside the primary plant. Track where the remaining gap falls."""
    k = cfg["linked"]
    top = k["reference_tariff_usd_mwh"]*(1-k["customer_discount"])
    rows = []
    for name in [x for x in ("Base_2027","Both_rivers_dry") if x in grids]:
        g, m, facts = grids[name]
        for primary in (1, 0):
            for mw in ((0,10,20) if primary else (10,20)):
                sun = np.minimum(mw*g.solar_cf.values*(1-d.loss), m.target_mw.values)
                spill = (mw*g.solar_cf.values*(1-d.loss)-sun).sum()
                for label, firm in (("Firm",True),("Top-up",False)):
                    e = d if firm else replace(d, sale=top)
                    c = _setup(cfg)
                    # Unused solar is still paid for.
                    price = (k["solar_purchase_usd_mwh"]/(1-d.loss)*(sun.sum()+spill)/max(sun.sum(),1e-9)+d.wheel) if mw else 0.
                    use = {"ppa":primary,"cover":int(firm),"import":1}
                    rec, s, _ = simulate_linked(name, g, m, _route(g,m,e,c), e, c, facts, use=use, firm=firm,
                                                sun=sun, sun_price=price)
                    rows.append(dict(scenario=name, contract=label, primary_plant="yes" if primary else "no", solar_mw=mw,
                        solar_cost_usd_mwh=price, mean_profit_usd=s["mean_profit_usd"], loss_probability=s["loss_probability"],
                        solar_share=rec.solar_mwh.mean()/m.target_mw.sum(), mean_import_mwh=s["mean_import_mwh"],
                        evening_gap_mwh=rec.evening_gap_mwh.mean(), other_hours_gap_mwh=rec.daytime_gap_mwh.mean(),
                        evening_share_of_gap=rec.evening_gap_mwh.mean()/max(1e-9,(rec.evening_gap_mwh+rec.daytime_gap_mwh).mean())))
    return pd.DataFrame(rows)


def shared_failure_test(name, g, m, facts, d, cfg):
    """How much the common failure costs, and which protection removes it."""
    k = cfg["linked"]
    top = replace(d, sale=k["reference_tariff_usd_mwh"]*(1-k["customer_discount"]))
    rows = []
    for label, change in [("No shared failures",dict(major_per_year=0.,disturbances_per_year=0.)),
                          ("As assumed",{}), ("Five times as often",dict(major_per_year=5*k["shared_failure"]["major_per_year"],
                                                                      disturbances_per_year=5*k["shared_failure"]["disturbances_per_year"])),
                          ("As assumed, force majeure relief",dict(penalty_applies=False)),
                          ("As assumed, backup on site",dict(backup_on_site=True))]:
        c = _setup(cfg)
        c["linked"]["shared_failure"].update(change)
        z = {}
        for tag, e, use, firm in (("firm",d,{"ppa":1,"cover":1,"import":1},True),("top_up",top,{"ppa":1,"cover":0,"import":1},False)):
            z[tag] = simulate_linked(name, g, m, _route(g,m,e,c), e, c, facts, use=use, firm=firm)
        rows.append(dict(scenario=name, case=label, firm_mean_profit_usd=z["firm"][1]["mean_profit_usd"],
            firm_worst_5pct_usd=z["firm"][1]["worst_5pct_mean_profit_usd"], firm_short_mwh=z["firm"][1]["mean_short_mwh"],
            top_up_mean_profit_usd=z["top_up"][1]["mean_profit_usd"], top_up_worst_5pct_usd=z["top_up"][1]["worst_5pct_mean_profit_usd"]))
    return pd.DataFrame(rows)


def answer_questions(grids, d, cfg):
    first = next(iter(grids))
    g, m, facts = grids[first]
    return dict(producer_terms=producer_terms(first, g, m, facts, d, cfg),
                joint_event_capital=joint_event(first, g, d, cfg),
                customer_structures=pd.concat([structures(n, *grids[n], d, cfg) for n in grids], ignore_index=True),
                regional_price=pd.concat([regional_price_test(n, *grids[n], d, cfg) for n in grids if n in (first,"Both_rivers_dry")], ignore_index=True),
                supplier_price_ceiling=drought_supplier_price(grids, d, cfg),
                line_failures=contingencies(d, cfg["linked"]["reference_tariff_usd_mwh"]*(1-cfg["linked"]["customer_discount"])),
                solar_mix=solar_test(grids, d, cfg),
                shared_failures=shared_failure_test(first, g, m, facts, d, cfg))
