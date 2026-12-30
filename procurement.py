"""Forward purchases, dispatch constraints, and real-time settlement at a mine meter.

One row is one chronological hour. Orders and balances use delivered MWh.
Physical source limits and prices are converted to meter equivalents exactly once.
"""
import numpy as np
import pandas as pd
from scipy.optimize import linprog

MARKET = ["target_mw", "ppa_forecast_mw", "ppa_actual_mw",
          "import_forecast_mw", "import_actual_mw", "da_usd_mwh",
          "rt_usd_mwh", "cover_actual_mw", "cover_actual_usd_mwh"]
STRATEGIES = ("import_only","ppa_cover","mixed","mixed_outage","storage_outage")
TOL = 1e-6


def outage_mask(h, start, duration):
    # Fraction of each hour unavailable, including fractional hours and midnight wrap.
    return np.clip(duration-(np.asarray(h)-start) % 24, 0., 1.)


def market_data(grid, deal, cfg, file=None):
    """Import a complete hourly tape or construct transparent illustrative offers."""
    if file:
        m = pd.read_csv(file, parse_dates=["hour"], index_col="hour")
        if not m.index.equals(grid.index) or set(m) != set(MARKET):
            raise ValueError("Market tape must match the grid calendar and template columns exactly.")
        m = m[MARKET].astype(float)
        if not np.isfinite(m.values).all() or (m.values < 0).any():
            raise ValueError("Missing, negative or non-finite market entry.")
        return m
    m = pd.DataFrame(index=grid.index)
    m["target_mw"] = deal.mw
    primary = deal.source_mw*(grid.solar_cf if cfg["primary_type"]=="solar" else 1.)
    m["ppa_forecast_mw"] = m["ppa_actual_mw"] = primary
    # Previous day's same hour is a deliberately simple availability forecast.
    spare = grid.headroom_mw.copy()
    if cfg["block_against_spot_exports"]:
        spare = spare.where(grid.exports <= TOL, 0.)
    m["import_actual_mw"] = spare.clip(upper=cfg["import_right_mw_at_source"])
    m["import_forecast_mw"] = m.import_actual_mw.shift(24, fill_value=0.)
    # Published hourly shape is a scenario assumption. Never use the dispatch shadow price.
    m["da_usd_mwh"] = grid.import_price
    m["rt_usd_mwh"] = grid.import_price + cfg["balancing_premium_per_source_mwh"]
    m["cover_actual_mw"] = deal.cover_mw
    m["cover_actual_usd_mwh"] = deal.cover_price
    return m[MARKET]


def merit_order(limit, price, target):
    """Exact linear procurement solution for independent hours, delivery first."""
    order = price.argsort(axis=1, kind="stable")
    available = np.take_along_axis(limit, order, axis=1)
    wanted = target[:, None] - (available.cumsum(1)-available)
    filled = np.minimum(available, np.maximum(0, wanted))
    return np.take_along_axis(filled, order.argsort(axis=1), axis=1)


def storage_plan(limit, price, target, b, boundary=0):
    """Optimise 24-hour blocks ending after the outage, with partial end blocks."""
    n = len(target)
    if n % 24:
        raise ValueError("Storage optimisation requires full days.")
    if b["power_mw"]==0:
        return np.column_stack((merit_order(limit,price,target), np.zeros((n,3))))
    left = (-boundary) % 24
    if left:
        def pad(x):
            return np.pad(x, ((left,24-left),(0,0)))
        plan = storage_plan(pad(limit),pad(price),np.pad(target,(left,24-left)),b)
        return plan[left:left+n]
    # Blocks of 24 variables: primary, day-ahead import, backup, in, out, energy, unmet.
    eta = b["round_trip_efficiency"]**.5
    eye = np.eye(24)
    A = np.zeros((48,168))
    A[:24,:] = np.hstack([eye,eye,eye,-eye,eye,eye*0,eye])
    A[24:,72:144] = np.hstack([-eye*eta,eye/eta,eye-np.eye(24,k=-1)])
    inverter = np.zeros((24,168))
    inverter[:,72:120] = np.hstack([eye,eye])
    power = np.full(24, float(b["power_mw"]))
    # Reuse only identical forecast days, without inspecting realised availability.
    solved = {}
    result = np.empty((n,6))
    for i in range(0,n,24):
        day = slice(i,i+24)
        key = (limit[day].tobytes(), price[day].tobytes(), target[day].tobytes())
        if key not in solved:
            upper = np.r_[limit[day].T.ravel(),power,power,
                          np.full(23,b["capacity_mwh"]),0.,target[day]]
            bounds = np.column_stack([np.zeros(168), upper])
            rhs = np.r_[target[day],np.zeros(24)]
            obj = np.r_[price[day].T.ravel(), np.zeros(24),
                        np.full(24, b["wear_usd_per_mwh_out"]+1e-7), np.zeros(48)]
            # In most cases backup alone makes all forecast hours feasible.
            if (limit[day].sum(axis=1) >= target[day]).all():
                bounds[-24:,1] = 0.
                AA, zz = A, rhs
            else:
                service = np.r_[np.zeros(144),np.ones(24)]
                stage1 = linprog(service,inverter,power,A,rhs,bounds,method="highs")
                if not stage1.success:
                    raise RuntimeError(stage1.message)
                AA, zz = np.vstack([A,service]), np.r_[rhs,stage1.fun]
            lp = linprog(obj,inverter,power,AA,zz,bounds,method="highs")
            if not lp.success:
                raise RuntimeError(lp.message)
            solved[key] = np.maximum(0., lp.x.reshape(7,24).T[:,:6])
        result[day] = solved[key]
    if np.max(np.minimum(result[:,3],result[:,4])) > TOL:
        raise ArithmeticError("Simultaneous battery charge and discharge.")
    return result


def failure_hurdle(cfg, name, replacement, alternative):
    """Extra cost per nominated import MWh for the chance that the route fails after
    nomination. Zero when the setting is off, so original runs are unchanged."""
    if not cfg.get("linked", {}).get("import_failure_hurdle") or name is None:
        return 0.
    r = cfg["risk"][name]
    q = 1-(1-r["route_day"])*(1-r["supply_shock_day"])
    return q/(1-q)*max(0., replacement-alternative) if q < 1 else np.inf


def nominate(grid, market, deal, cfg, strategy, name=None):
    """Freeze forward orders. Realised limits/prices never enter the optimisation."""
    if strategy not in STRATEGIES:
        raise ValueError(strategy)
    n = len(grid)
    on = strategy!="import_only"
    uses_import = strategy!="ppa_cover"
    daily_outage = strategy.endswith("_outage")
    out = pd.DataFrame(index=grid.index)
    out["target"] = market.target_mw
    shape = 1.-outage_mask(grid.index.hour,cfg["outage_start_hour"],deal.outage_hours) if daily_outage else 1.
    out["ppa_limit"] = np.minimum(deal.source_mw, market.ppa_forecast_mw)*(1-deal.loss)*shape*on
    out["import_limit"] = np.minimum(cfg["import_right_mw_at_source"],market.import_forecast_mw)*(1-cfg["import_loss"])*uses_import
    out["cover_limit"] = deal.cover_mw*on
    out["ppa_price"] = deal.delivered_price
    out["da_price"] = market.da_usd_mwh/(1-cfg["import_loss"])+cfg["import_wheeling_per_delivered_mwh"]
    out["cover_quote"] = deal.cover_price
    limits = out[["ppa_limit","import_limit","cover_limit"]].values
    prices = out[["ppa_price","da_price","cover_quote"]].values.copy()
    prices[:,1] += min(1e6, failure_hurdle(cfg,name,deal.cover_price,deal.delivered_price))
    if strategy=="storage_outage":
        boundary = int(np.ceil(cfg["outage_start_hour"]+deal.outage_hours)) % 24
        orders = storage_plan(limits, prices, out.target.values, cfg["battery"], boundary)
    else:
        orders = np.column_stack((merit_order(limits,prices,out.target.values),np.zeros((n,3))))
    out[["ppa_order","da_order","cover_order","charge_order","discharge_order","soc_plan"]] = orders
    out["planned_short"] = (out.target+out.charge_order-out.discharge_order-
                            out.ppa_order-out.da_order-out.cover_order).clip(lower=0)
    return out


def actuals(grid, market, deal, cfg, strategy):
    """Physical capacity, independent from booked offers. All limits at delivery."""
    on = strategy!="import_only"
    share = 1.-outage_mask(grid.index.hour,cfg["outage_start_hour"],deal.outage_hours) if strategy.endswith("_outage") else 1.
    act = pd.DataFrame(index=grid.index)
    act["ppa_available"] = np.minimum(market.ppa_actual_mw,deal.source_mw)*(1-deal.loss)*share*on
    room = np.minimum(grid.headroom_mw, cfg["import_right_mw_at_source"])
    if cfg["block_against_spot_exports"]:
        room = room.where(grid.exports <= TOL,0.)
    act["import_available"] = np.minimum(room,market.import_actual_mw)*(1-cfg["import_loss"])*(strategy!="ppa_cover")
    act["cover_available"] = np.minimum(market.cover_actual_mw,deal.cover_mw)*on
    act["rt_price"] = market.rt_usd_mwh/(1-cfg["import_loss"])+cfg["import_wheeling_per_delivered_mwh"]
    act["cover_price"] = market.cover_actual_usd_mwh
    return act


def call_balance(gap, spare, backup, rt_price, backup_price):
    """Use the lower posted deliverable offer first, then the other. No speculative excess."""
    rt_first = rt_price <= backup_price
    spot = np.minimum(spare, np.where(rt_first, gap, np.maximum(0., gap-backup)))
    cover = np.minimum(backup, np.maximum(0., gap-spot))
    return spot, cover, np.maximum(0.,gap-spot-cover)


def battery_actual(received, target, plan, b):
    """Only metered excess can charge. A curtailed order can reduce later discharge."""
    eta = b["round_trip_efficiency"]**.5
    surplus, deficit = np.maximum(0,received-target),np.maximum(0,target-received)
    charge = np.minimum(plan.charge_order.values,surplus)
    desired = np.minimum(plan.discharge_order.values,deficit)
    stock, discharge, state = np.zeros(len(plan)),np.zeros(len(plan)),0.
    for i in range(len(plan)):
        discharge[i] = min(desired[i], max(0.,state)*eta)
        state += charge[i]*eta - discharge[i]/eta
        stock[i] = state
    if (stock.min() < -TOL or stock.max() > b["capacity_mwh"]+TOL or
        abs(stock[-1]) > TOL or (stock-plan.soc_plan.values).max() > TOL or
        (charge+discharge).max() > b["power_mw"]+TOL or np.max(np.minimum(charge,discharge))>TOL):
        raise ArithmeticError("Battery energy or inverter constraint failed.")
    return charge, discharge, stock


def settle(plan, act, deal, cfg):
    """One-hour physical ledger and cash accruals. Unavailable orders are not billed."""
    ppa = np.minimum(plan.ppa_order.values,act.ppa_available.values)
    da = np.minimum(plan.da_order.values,act.import_available.values)
    reserved = np.minimum(plan.cover_order.values,act.cover_available.values)
    received = ppa+da+reserved
    target = plan.target.values
    charge, dis, soc = battery_actual(received,target,plan,cfg["battery"])
    gap = np.maximum(0.,target-received+charge-dis)
    spot, cover_extra, short = call_balance(gap,act.import_available.values-da,
                act.cover_available.values-reserved,act.rt_price.values,act.cover_price.values)
    cover = reserved+cover_extra
    h = pd.concat([plan, act], axis=1)
    h["ppa"],h["da_import"],h["rt_import"],h["backup"] = ppa,da,spot,cover
    h["charge"],h["discharge"],h["soc_mwh"] = charge,dis,soc
    h["unserved"],h["delivered"] = short,target-short
    h["ppa_source"] = ppa/(1-deal.loss)
    h["import_source"] = (da+spot)/(1-cfg["import_loss"])
    h["loss_mwh"] = h.ppa_source+h.import_source-ppa-da-spot
    h["invoice_usd"] = h.delivered*deal.sale
    h["ppa_usd"] = h.ppa_source*deal.purchase
    wheel = cfg["import_wheeling_per_delivered_mwh"]
    h["da_usd"] = da*(plan.da_price-wheel)
    h["rt_usd"] = spot*(act.rt_price-wheel)
    h["wheeling_usd"] = ppa*deal.wheel+(da+spot)*wheel
    h["backup_usd"] = cover*act.cover_price
    h["penalty_usd"] = short*deal.penalty
    h["wear_usd"] = dis*cfg["battery"]["wear_usd_per_mwh_out"]
    h["variable_usd"] = h[["ppa_usd","da_usd","rt_usd","wheeling_usd",
                            "backup_usd","penalty_usd","wear_usd"]].sum(axis=1)
    h["gross_usd"] = h.invoice_usd-h.variable_usd
    verify(h,deal,cfg)
    return h


def verify(h,deal,cfg):
    """Independent source, meter, inventory and money reconciliations."""
    if not np.isfinite(h.values).all() or (h.drop(columns="gross_usd").values < -TOL).any():
        raise ArithmeticError("Non-finite or negative physical result.")
    eta = cfg["battery"]["round_trip_efficiency"]**.5
    residual = {
        "meter":h.ppa+h.da_import+h.rt_import+h.backup+h.discharge-h.charge-h.delivered,
        "contract":h.delivered+h.unserved-h.target,
        "source":h.ppa_source*(1-deal.loss)-h.ppa,
        "imports":h.import_source*(1-cfg["import_loss"])-h.da_import-h.rt_import,
        "SOC":h.soc_mwh-np.r_[0.,h.soc_mwh.values[:-1]]-eta*h.charge+h.discharge/eta,
        "cost":h.variable_usd-h.ppa*deal.delivered_price-h.da_import*h.da_price-
               h.rt_import*h.rt_price-h.backup*h.cover_price-h.penalty_usd-h.wear_usd,
        "schedule":h.ppa_order+h.da_order+h.cover_order+h.discharge_order-
                   h.charge_order+h.planned_short-h.target}
    for label,z in residual.items():
        if abs(z).max()>TOL:
            raise ArithmeticError(f"{label} mismatch of {abs(z).max()}")
    for z in (h.ppa-h.ppa_available,h.da_import+h.rt_import-h.import_available,
              h.backup-h.cover_available,h.da_import-h.da_order,h.ppa-h.ppa_order,
              h.ppa_order-h.ppa_limit,h.da_order-h.import_limit,h.cover_order-h.cover_limit):
        if z.max()>TOL:
            raise ArithmeticError("Purchase exceeded the order or physical capacity.")
