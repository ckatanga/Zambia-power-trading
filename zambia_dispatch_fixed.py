"""Zambia hourly dispatch v2. See README.md for conventions, tests and reruns.

One price node, hourly energy in MWh for each 1 h period, water in million m³.
Uses scipy's HiGHS solver. Scenario weights or probabilities are not assumed.
Run: python zambia_dispatch_fixed.py [Base_2027 Stress] [--jobs 2]
"""
import argparse
import json
import re
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
import scipy.sparse as sp
from scipy.optimize import linprog, brentq

HERE = Path(__file__).resolve().parent
INPUTS = HERE / "zambia_dispatch_inputs_v2.xlsx"
if not INPUTS.exists():
    INPUTS = HERE / "zambia_dispatch_inputs.xlsx"
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
M3S_TO_MM3H = 3600 / 1e6
BIG = ["kariba", "itt", "kgu", "kgl"]
COAL = ["coal1", "coal2", "coal3", "coal4"]
SHED = ["shed1", "shed2", "shed3"]
SPILL = ["itt_spill", "kgu_spill", "kgl_spill"]
REQUIRED = set("""peak_mw load_factor mining_share extra_flat_mw firm_export_mw
kariba_mw kariba_bcm kariba_kwh_m3 itt_mw itt_kwh_m3 itt_cap_bcm itt_open_bcm
itt_close_bcm itt_inflow_bcm itt_min_m3s lag_days prior_release_m3s kgu_local_bcm
kgu_mw kgu_kwh_m3 kgu_cap_bcm kgu_open_bcm kgl_mw kgl_kwh_m3 kgl_cap_bcm
hydro_avail ror_mw ror_cf solar_mw solar_cf batt_mw batt_hours batt_eff coal1_mw
coal1_avail coal2_mw coal3_mw coal3_start coal4_mw coal4_start newcoal_avail
coal_min coal_ramp coal_cost hfo_mw hfo_avail hfo_cost diesel_mw diesel_avail
diesel_cost import_mw import_price export_mw export_disc reserve_mw shed1 shed2 shed3""".split())
DEFAULTS = {"transit_floor": 1.0, "coal1_start": 1., "coal2_start": 1.}
MONTH_COLUMNS = ["Demand shape", "Solar shape", "Kafue inflow shape", "Run-of-river shape"]
HOUR_COLUMNS = ["Non-mining demand, weekday", "Non-mining demand, weekend", "Import price shape"]


def load_inputs(path=INPUTS):
    """Check keys before inheritance. Missing cells inherit. An explicit zero overrides."""
    with pd.ExcelFile(path, engine="openpyxl") as xf:
        def table(name):
            raw = xf.parse(name, header=None, keep_default_na=False)
            labels = [str(v).strip() for v in raw.iloc[0]]
            if len(labels) != len(set(labels)) or "" in labels:
                raise ValueError(f"{name}: blank or duplicate column heading")
            raw = raw.iloc[1:].copy()
            raw.columns = labels
            return raw
        par = table("Parameters")
        if list(par.columns[:5]) != ["key", "Description", "Unit", "Status", "Source / note"]:
            raise ValueError("Parameters: expected the five supplied metadata columns")
        names = list(par.columns[5:])
        if "Base_2027" not in names or len(set(n.lower() for n in names)) != len(names):
            raise ValueError("Use one Base_2027 and unique scenario names")
        for n in names:
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_ -]{0,60}", n):
                raise ValueError(f"Invalid scenario name {n!r}. Use letters, numbers, spaces, - or _.")
        par["key"] = par["key"].astype(str).str.strip()
        if (par.loc[par.key=="", names]!="").any().any():
            raise ValueError("Values found beside a missing parameter key")
        par = par[par.key!=""].set_index("key")
        if not par.index.is_unique:
            raise ValueError("Duplicate parameter key")
        keys = set(par.index)
        unknown = keys - REQUIRED - set(DEFAULTS) - {"inherits", "year"}
        if REQUIRED-keys or unknown:
            raise ValueError(f"Missing keys {sorted(REQUIRED-keys)}, unknown keys {sorted(unknown)}")

        def profile(name, index, labels, fields):
            frame = table(name)
            if set(frame.columns) != {index, *fields}:
                raise ValueError(f"{name}: use the named profile columns in the input template")
            frame = frame[frame[index].isin(labels)]
            if len(frame)!=len(labels) or set(frame[index])!=set(labels):
                raise ValueError(f"{name}: missing or duplicate {index}")
            frame = frame.set_index(index).loc[labels, fields]
            if (frame=="").any().any():
                raise ValueError(f"{name}: blank profile cell")
            return frame.astype(float)
        monthly = profile("Monthly","Month",MONTHS,MONTH_COLUMNS)
        hourly = profile("Hourly","Hour starting",list(range(24)),HOUR_COLUMNS)
    scenarios = {}

    def resolve(n, chain=()):
        if n in chain or n not in names:
            raise ValueError(f"Invalid inheritance chain {chain+(n,)}")
        if n in scenarios:
            return scenarios[n]
        parent = str(par.at["inherits", n]).strip() if "inherits" in keys else ""
        if n=="Base_2027":
            if parent:
                raise ValueError("Base_2027 cannot inherit")
            p = DEFAULTS.copy()
        else:
            p = resolve(parent or "Base_2027", chain+(n,)).copy()
        for key, v in par[n].items():
            if key=="inherits":
                continue
            if v=="":
                if n=="Base_2027":
                    raise ValueError(f"Missing base value for {key}")
                continue
            try:
                p[key]=float(v)
            except (ValueError, TypeError) as ex:
                raise ValueError(f"{n} / {key}: numeric value required") from ex
        if "year" not in keys:
            p["year"] = int(n[-4:]) if re.fullmatch("Backcast_[0-9]{4}", n) else 2027
        validate(p)
        scenarios[n] = p
        return p
    return {n:resolve(n) for n in names}, monthly, hourly


def validate(p):
    for k, value in p.items():
        if not np.isfinite(value) or value < 0:
            raise ValueError(f"{k} must be finite and non-negative")
        if k.endswith(("_cf","_avail")) or k in ("mining_share","load_factor","batt_eff",
                                                   "coal_min","coal_ramp","export_disc","transit_floor"):
            if value > 1:
                raise ValueError(f"{k} must be a fraction in [0, 1]")
        if k.endswith("_start") and (not 1<=value<=12 or int(value)!=value):
            raise ValueError(f"{k} must be a whole month from 1 to 12")
        if (k.endswith("_kwh_m3") or k in ("peak_mw","load_factor","batt_eff")) and value<=0:
            raise ValueError(f"{k} must be positive")
    if not (1901 <= p.get("year",2027) <= 2261 and int(p.get("year",2027))==p.get("year",2027)):
        raise ValueError("Year must be a whole calendar year in 1901–2261")
    if p['batt_mw'] and not p['batt_hours']:
        raise ValueError("Positive battery power requires a positive duration")
    if abs(p["lag_days"]*24-round(p["lag_days"]*24))>1e-8:
        raise ValueError("lag_days must represent whole hours")
    if max(p["itt_open_bcm"],p["itt_close_bcm"]) > p["itt_cap_bcm"] or p["kgu_open_bcm"] > p["kgu_cap_bcm"]:
        raise ValueError("Opening or terminal water exceeds usable capacity")
    if not 0 < p["shed1"] < p["shed2"] < p["shed3"]:
        raise ValueError("Require 0 < shed1 < shed2 < shed3")
    if p["reserve_mw"] > sum(p[k+"_mw"] for k in BIG)*p["hydro_avail"]:
        raise ValueError("Reserve exceeds available large-hydro MW")


def capped_cf(shape, target, cap, label):
    """Scale a production profile to a specified mean while respecting its cap."""
    z = np.asarray(shape,dtype=float)
    if target==0:
        return np.zeros_like(z)
    possible = cap*np.mean(z>0)
    if target>possible+1e-12:
        raise ValueError(f"{label} CF {target:g} exceeds attainable mean {possible:.5f}")
    if abs(possible-target)<1e-12:
        return cap*(z>0).astype(float)
    k = brentq(lambda a:np.minimum(z*a,cap).mean()-target,0,cap/z[z>0].min())
    return np.minimum(k*z,cap)


def build_profiles(p, monthly, hourly, year):
    """Match both annual mean and peak, preserving a physical flat mining block."""
    validate(p)
    t = pd.date_range(f"{year}-01-01",f"{year}-12-31 23:00",freq="h")
    m,h = t.month.to_numpy()-1,t.hour.to_numpy()
    M,H = monthly.to_numpy(dtype=float),hourly.to_numpy(dtype=float)
    if M.shape != (12,4) or H.shape != (24,3) or not all(np.isfinite(z).all() and (z>=0).all() for z in (M,H)):
        raise ValueError("Use 12 monthly and 24 hourly rows with finite, non-negative shapes")
    if np.any(M[:,0]<=0) or np.any(H[:,:2]<=0) or M[:,2].sum()<=0 or H[:,2].sum()<=0:
        raise ValueError("Demand shapes must be positive. Inflow and price weights need positive totals.")
    shape = np.where(t.dayofweek>=5,H[h,1],H[h,0])*M[m,0]
    peak = p["peak_mw"]
    mean = peak*p["load_factor"]
    flat = mean*p["mining_share"]
    if p["load_factor"]==1:
        demand = np.full(len(t),peak+p["extra_flat_mw"])
    else:
        # A linear stretch around the mean cancels mining_share. Solve for the
        # elasticity of non-mine load instead. Peak non-mine load is peak - flat.
        r = shape / shape.max()
        target = (mean-flat)/(peak-flat)
        if target<=np.mean(r==1):
            raise ValueError("Peak, flat mine share, load factor and demand shape are inconsistent")
        def gap(beta):
            return np.power(r,beta).mean()-target
        top=1.
        while gap(top)>0 and top<1e12:
            top*=2
        beta = brentq(gap,0,top)
        demand = flat+(peak-flat)*np.power(r,beta)+p["extra_flat_mw"]
    if abs(demand.mean()-mean-p["extra_flat_mw"])>1e-6 or abs(demand.max()-peak-p["extra_flat_mw"])>1e-6:
        raise ValueError("Demand calibration failed")
    ndays = len(t)//24
    decl = np.radians(23.45)*np.sin(2*np.pi*(284+t.dayofyear.to_numpy())/ndays)
    lat, ha = np.radians(-14.),np.radians(15*(h+0.5-12))
    sun = np.sin(lat)*np.sin(decl)+np.cos(lat)*np.cos(decl)*np.cos(ha)
    solar = p["solar_mw"]*capped_cf(np.maximum(sun,0)**0.7*M[m,1],p["solar_cf"] if p["solar_mw"] else 0,0.95,"Solar")
    ror = p["ror_mw"]*capped_cf(M[m,3],p["ror_cf"] if p["ror_mw"] else 0,1.,"Run-of-river")
    inflow = (M[:,2]/M[:,2].sum()/np.bincount(m,minlength=12))[m]
    price = H[h,2]/H[h,2].mean()*p["import_price"]
    if p["export_mw"] and (price*p["export_disc"]).max()>=p["shed1"]:
        raise ValueError("Spot export price must stay below the first shedding penalty")
    return dict(t=t,m=m,demand=demand,solar=solar,ror=ror,price=price,
                itt_in=inflow*p["itt_inflow_bcm"]*1000,kgu_in=inflow*p["kgu_local_bcm"]*1000)


def coal_limit(p,k,m):
    availability = p["coal1_avail"] if k=="coal1" else p["newcoal_avail"]
    return np.where(m+1>=p.get(k+"_start",1),p[k+"_mw"]*availability,0.)


class LP:
    """Small helper: named hourly variable blocks and sparse constraint rows."""
    def __init__(self, T):
        self.T, self.n, self.idx = T, 0, {}
        self.c, self.lo, self.hi = [], [], []
        self.rows = {"eq": [], "ub": []}
        self.rhs = {"eq": [], "ub": []}
        self.tag = {}

    def var(self, name, lo=0.0, hi=np.inf, cost=0.0):
        T = self.T
        self.idx[name] = np.arange(self.n, self.n + T)
        self.n += T
        for store, v in ((self.lo, lo), (self.hi, hi), (self.c, cost)):
            store.append(np.broadcast_to(np.asarray(v, float), T).copy())

    def add(self, kind, terms, rhs, tag=None):
        """terms: list of (row numbers, column numbers, coefficients)."""
        rhs = np.atleast_1d(np.asarray(rhs, float))
        self.rows[kind].append((terms, len(rhs)))
        start = sum(len(x) for x in self.rhs[kind])
        self.rhs[kind].append(rhs)
        if tag:
            self.tag[tag] = (kind, slice(start, start + len(rhs)))

    def matrix(self, kind):
        I, J, V, off = [], [], [], 0
        for terms, n in self.rows[kind]:
            for r, c, v in terms:
                I.append(r + off); J.append(c)
                V.append(np.broadcast_to(np.asarray(v, float), len(c)))
            off += n
        return sp.csr_matrix((np.concatenate(V), (np.concatenate(I), np.concatenate(J))),
                             shape=(off, self.n))

    def solve(self):
        res = linprog(np.concatenate(self.c), A_ub=self.matrix("ub"), b_ub=np.concatenate(self.rhs["ub"]),
                      A_eq=self.matrix("eq"), b_eq=np.concatenate(self.rhs["eq"]),
                      bounds=np.column_stack([np.concatenate(self.lo), np.concatenate(self.hi)]),
                      method="highs-ipm")
        if res.status != 0:
            raise RuntimeError(f"No solution: {res.message}")
        return res


def storage(lp, name, cap, open_, close, inflow, ins, outs, exact=False):
    """level[t] = level[t-1] + inflow + ins - outs   (million m3, or MWh for batteries)"""
    T, a = lp.T, np.arange(lp.T)
    lo = np.zeros(T); lo[-1] = close
    hi = np.full(T, cap, float)
    if exact:
        hi[-1] = close
    lp.var(name, lo, hi)
    lvl = lp.idx[name]
    terms = [(a, lvl, 1.0), (a[1:], lvl[:-1], -1.0)]
    terms += [(r, c, -k) for r, c, k in ins] + [(r, c, k) for r, c, k in outs]
    rhs = np.broadcast_to(np.asarray(inflow, float), T).copy()
    rhs[0] += open_
    lp.add("eq", terms, rhs, tag=name)


def solve_dispatch(p, f):
    T = len(f["demand"])
    a = np.arange(T)
    lp = LP(T)
    lag = round(p["lag_days"]*24)
    if lag<0 or lag>T:
        raise ValueError("Travel lag exceeds the horizon")
    transit_open = lag*p['prior_release_m3s']*M3S_TO_MM3H
    transit_floor = transit_open*p.get("transit_floor",1.0)
    env = p['itt_min_m3s']*M3S_TO_MM3H
    if (p['itt_open_bcm']-p['itt_close_bcm'])*1000+sum(f['itt_in'])+1e-6 < (T-lag)*env+max(lag*env,transit_floor):
        raise ValueError("Insufficient ITT water for mandated release, closing storage and water in transit")
    av = p["hydro_avail"]

    # Hydro
    lp.var("kariba", 0, p["kariba_mw"] * av, 1.0)
    lp.var("itt", 0, p["itt_mw"] * av, 1.0)
    lp.var("kgu", 0, p["kgu_mw"] * av, 1.0)
    lp.var("kgl", 0, p["kgl_mw"] * av, 1.0)
    for s in ("itt_spill", "kgu_spill", "kgl_spill"):
        lp.var(s, cost=0.01)                          # million m3 per hour
    lp.var("ror", 0, f["ror"], 0.5)
    lp.var("solar", 0, f["solar"], 0.0)

    # Coal: must run between minimum and available output once commissioned
    coal = COAL
    for k in coal:
        cap = coal_limit(p,k,f['m'])
        lp.var(k,cap*p["coal_min"],cap,p["coal_cost"])
        if cap.max()>0 and T>1:
            x,r = lp.idx[k],np.arange(T-1)
            # The first on-line hour after a zero block may jump to minimum.
            # Existing units on Jan 1 have no pre-horizon dispatch observation.
            ramp = p["coal_ramp"]*cap.max()
            up = np.where(np.diff(cap)>0,cap[1:]*p["coal_min"],ramp)
            lp.add("ub", [(r,x[1:],1.),(r,x[:-1],-1.)], up)
            lp.add("ub", [(r,x[1:],-1.),(r,x[:-1],1.)], np.full(T-1,ramp))

    lp.var("hfo", 0, p["hfo_mw"] * p["hfo_avail"], p["hfo_cost"])
    lp.var("diesel", 0, p["diesel_mw"] * p["diesel_avail"], p["diesel_cost"])
    lp.var("imports", 0, p["import_mw"], f["price"])
    lp.var("exports", 0, p["export_mw"], -f["price"] * p["export_disc"])
    need = f["demand"] + p["firm_export_mw"]
    lp.var("shed1", 0, 0.05 * f["demand"], p["shed1"])
    lp.var("shed2", 0, 0.10 * f["demand"], p["shed2"])
    lp.var("shed3", 0, 0.85 * f["demand"], p["shed3"])
    lp.var("charge", 0, p["batt_mw"], 0.1)
    lp.var("discharge", 0, p["batt_mw"], 0.1)
    x = lp.idx

    # 1. Power balance, every hour
    supply = ["kariba", "itt", "kgu", "kgl", "ror", "solar", *coal, "hfo", "diesel",
              "imports", "shed1", "shed2", "shed3", "discharge"]
    lp.add("eq", [(a, x[s], 1.0) for s in supply] + [(a, x["exports"], -1.0), (a, x["charge"], -1.0)],
           need, tag="balance")

    # 2. Kariba: annual water allocation. MWh / (kWh per m3) / 1000 = million m3.
    use = {k: 1 / (p[f"{k}_kwh_m3"] * 1000) for k in ("kariba", "itt", "kgu", "kgl")}
    zero = np.zeros(T, int)
    lp.add("ub", [(zero, x["kariba"], use["kariba"])], p["kariba_bcm"] * 1000, tag="kariba_water")

    # 3. Kafue cascade: Itezhi-Tezhi -> (lag) -> Kafue Gorge Upper -> Lower
    storage(lp, "itt_store", p["itt_cap_bcm"] * 1000, p["itt_open_bcm"] * 1000, p["itt_close_bcm"] * 1000,
            f["itt_in"], [], [(a, x["itt"], use["itt"]), (a, x["itt_spill"], 1.0)])
    lp.add("ub", [(a, x["itt"], -use["itt"]), (a, x["itt_spill"], -1.0)],
           np.full(T, -p["itt_min_m3s"] * M3S_TO_MM3H))
    # In-flight water is a separate stock. Arrivals include releases before
    # January. Preserve a user-selected portion of that stock at Dec 31.
    if lag and transit_floor > 0:
        tr = np.zeros(lag,dtype=int)
        lp.add("ub", [(tr,x["itt"][-lag:],-use["itt"]), (tr,x["itt_spill"][-lag:],-1.)],
               -transit_floor, tag="transit_floor")
    late = a[lag:]
    prior = np.where(a < lag, p["prior_release_m3s"] * M3S_TO_MM3H, 0.0)
    kgu0 = p["kgu_open_bcm"] * 1000
    storage(lp, "kgu_store", p["kgu_cap_bcm"] * 1000, kgu0, kgu0, f["kgu_in"] + prior,
            [(late, x["itt"][:T - lag], use["itt"]), (late, x["itt_spill"][:T - lag], 1.0)],
            [(a, x["kgu"], use["kgu"]), (a, x["kgu_spill"], 1.0)])
    kgl0 = p["kgl_cap_bcm"] * 500
    storage(lp, "kgl_store", p["kgl_cap_bcm"] * 1000, kgl0, kgl0, 0.0,
            [(a, x["kgu"], use["kgu"]), (a, x["kgu_spill"], 1.0)],
            [(a, x["kgl"], use["kgl"]), (a, x["kgl_spill"], 1.0)])

    # 4. Spare hydro capacity for reserve
    big = ["kariba", "kgu", "kgl", "itt"]
    lp.add("ub", [(a, x[k], 1.0) for k in big],
           np.full(T, sum(p[f"{k}_mw"] for k in big) * av - p["reserve_mw"]))

    # 5. Battery
    e = p["batt_mw"] * p["batt_hours"]
    eff = p["batt_eff"] ** 0.5
    storage(lp, "batt_store", e, e / 2, e / 2, 0.0, [(a, x["charge"], eff)], [(a, x["discharge"], 1 / eff)], exact=True)
    if e>0:
        lp.add("ub",[(a,x["charge"],1.),(a,x["discharge"],1.)],np.full(T,p["batt_mw"]))

    res = lp.solve()
    out = pd.DataFrame({k: res.x[v] for k, v in lp.idx.items()}, index=f["t"])
    # Net out cost-neutral counterflows at zero spread. Positive-spread
    # simultaneity is independently checked and never masked.
    net = np.where(f["price"]*(1-p["export_disc"])==0,
                   np.minimum(out["imports"],out["exports"]),0.)
    out["imports"] -= net
    out["exports"] -= net
    out["demand"], out["need"] = f["demand"], need
    out["solar_avail"] = f["solar"]
    out["shed"] = out[["shed1", "shed2", "shed3"]].sum(axis=1)
    out["coal"] = out[coal].sum(axis=1)
    out["price"] = res.eqlin.marginals[lp.tag["balance"][1]]
    water_value = -res.ineqlin.marginals[lp.tag["kariba_water"][1]][0]      # US$ per million m3
    out["firm"] = p["firm_export_mw"]
    out["ror_avail"] = f["ror"]
    out["import_price"] = f["price"]
    out["export_price"] = f["price"]*p["export_disc"]
    out["itt_in"] = f["itt_in"]
    out["local_in"] = f["kgu_in"]
    out["release"] = out.itt*use["itt"]+out.itt_spill
    out["arrivals"] = np.r_[prior[:lag],out.release.values[:T-lag]]
    out["in_flight"] = transit_open+(out.release-out.arrivals).cumsum()
    out["kariba_mm3"] = out.kariba*use["kariba"]
    out["hydro"] = out[BIG+["ror"]].sum(axis=1)
    out["hydro_headroom"] = av*sum(p[k+"_mw"] for k in BIG)-out[BIG].sum(axis=1)
    out["served"] = out.demand-out.shed
    out["balance"] = (out.hydro+out.solar+out.coal+out.hfo+out.diesel+out["imports"]+out.discharge
                      -out.served-out.firm-out.exports-out.charge)
    out.attrs["solver_status"] = res.message
    out.attrs["open_transit"] = transit_open
    out.attrs["floor_transit"] = transit_floor
    out.attrs["kariba_shadow"] = water_value*use["kariba"]
    out.attrs["cost"] = res.fun
    return out, water_value * use["kariba"], res.fun


# Reporting and independent accounting
def ledger(o,p):
    """USD per hour. Spot revenue is positive and is deducted only once."""
    z = pd.DataFrame(index=o.index)
    z["coal_usd"] = o.coal*p["coal_cost"]
    z["hfo_usd"] = o.hfo*p["hfo_cost"]
    z["diesel_usd"] = o.diesel*p["diesel_cost"]
    z["imports_usd"] = o["imports"]*o.import_price
    z["gross_usd"] = z.sum(axis=1)
    z["hydro_usd"] = o[BIG].sum(axis=1)+o.ror*0.5
    z["storage_usd"] = 0.1*(o.charge+o.discharge)
    z["spill_usd"] = 0.01*o[SPILL].sum(axis=1)
    z["spot_usd"] = o.exports*o.export_price
    z["net_usd"] = z.gross_usd+z.hydro_usd+z.storage_usd+z.spill_usd-z.spot_usd
    z["lost_load_usd"] = sum(o[k]*p[k] for k in SHED)
    z["objective_usd"] = z.net_usd+z.lost_load_usd
    return z


def check(o,p,f,cost):
    """Reconstruct balances without relying on solver slack or Python assert."""
    if not o.index.equals(f["t"]) or not np.isfinite(o.to_numpy()).all():
        raise ArithmeticError("Missing timestamps or non-finite solution")
    stats = {}
    def near(key,value,tol=1e-5):
        err = float(np.max(np.abs(np.asarray(value)),initial=0))
        if not np.isfinite(err) or err>tol:
            raise ArithmeticError(f"{key}: discrepancy {err:.10g} above {tol}")
        stats[key] = err

    def under(key,x,y):
        near(key,np.maximum(np.asarray(x)-y,0.))
    T=len(o)
    lag=round(24*p["lag_days"])
    supply=o[BIG+COAL+["ror","solar","hfo","diesel","imports","discharge"]].sum(axis=1)
    near("balance_mw", supply+o[SHED].sum(axis=1)-f["demand"]-p["firm_export_mw"]-o.exports-o.charge)
    near("demand_mw",o.demand-f["demand"])
    near("firm_mw",o.firm-p["firm_export_mw"])
    near("shed_mw",o.shed-o[SHED].sum(axis=1))
    near("coal_mw",o.coal-o[COAL].sum(axis=1))
    near("solar_mw",o.solar_avail-f["solar"])
    near("import_tariff",o.import_price-f["price"])
    near("export_tariff",o.export_price-f["price"]*p["export_disc"])
    under("negative_dispatch",0.,o[BIG+COAL+SHED+SPILL+["ror","solar","hfo","diesel","imports",
                                              "exports","charge","discharge"]].to_numpy())
    for k in BIG:
        under(k+"_cap",o[k],p[k+"_mw"]*p["hydro_avail"])
    for k in ("solar","ror"):
        under(k+"_cap",o[k],f[k])
    for k in ("hfo","diesel"):
        under(k+"_cap",o[k],p[k+"_mw"]*p[k+"_avail"])
    under("import_cap",o["imports"],p["import_mw"])
    under("spot_cap",o.exports,p["export_mw"])
    under("trade_overlap",np.minimum(o["imports"],o.exports),0)
    under("spot_while_shedding",np.minimum(o.shed,o.exports),0)
    for k,share in zip(SHED,[.05,.1,.85]):
        under(k+"_cap",o[k],f["demand"]*share)
    for k in COAL:
        units = p[k+"_mw"]*(p["coal1_avail"] if k=="coal1" else p["newcoal_avail"])
        online = (o.index.month>=p.get(k+"_start",1))
        cap = units*online
        under(k+"_low",cap*p["coal_min"],o[k].to_numpy())
        under(k+"_high",o[k],cap)
        d=np.diff(o[k])
        limit=np.where((~online[:-1])&online[1:],units*p["coal_min"],units*p["coal_ramp"])
        under(k+"_ramp_up",d,limit)
        under(k+"_ramp_down",-d,units*p["coal_ramp"])
    room=sum(p[k+"_mw"] for k in BIG)*p["hydro_avail"]-o[BIG].sum(axis=1)
    under("reserve_mw",p["reserve_mw"],room.to_numpy())

    def turb(k):
        return o[k].to_numpy()/p[k+"_kwh_m3"]/1000
    under("kariba_mm3",turb("kariba").sum(),p["kariba_bcm"]*1000)
    rel={k:turb(k)+o[k+"_spill"].to_numpy() for k in ["itt","kgu","kgl"]}
    under("environment_mm3h",p["itt_min_m3s"]*0.0036,rel["itt"])
    arrivals=np.concatenate([np.full(lag,p["prior_release_m3s"]*0.0036),rel["itt"]])[:T]
    near("lag_mm3",arrivals-o.arrivals)
    prior=lag*p["prior_release_m3s"]*.0036
    end=rel["itt"][T-lag:].sum()
    near("in_flight_mm3",o.in_flight-(prior+np.cumsum(rel["itt"]-arrivals)))
    near("end_in_flight_mm3",o.in_flight.iloc[-1]-end)
    under("in_flight_floor_mm3",prior*p.get("transit_floor",1),end)
    kgl0=p["kgl_cap_bcm"]*500
    data=[
        ("itt",p["itt_open_bcm"]*1000,p["itt_close_bcm"]*1000,f["itt_in"]),
        ("kgu",p["kgu_open_bcm"]*1000,p["kgu_open_bcm"]*1000,f["kgu_in"]+arrivals),
        ("kgl",kgl0,kgl0,rel["kgu"])]
    for k,start,target,received in data:
        s=o[k+"_store"].to_numpy()
        near(k+"_mm3",np.diff(np.r_[start,s])-received+rel[k])
        under(k+"_store_min",0.,s)
        under(k+"_store_max",s,p[k+"_cap_bcm"]*1000)
        under(k+"_store_end",target,s[-1])
    near("system_mm3",sum(d[1] for d in data)+prior+np.sum(f["itt_in"]+f["kgu_in"])
         -sum(o[d[0]+"_store"].iloc[-1] for d in data)-end-rel["kgl"].sum(),1e-4)

    E=p["batt_hours"]*p["batt_mw"]
    eta=np.sqrt(p["batt_eff"])
    near("soc_mwh",np.diff(np.r_[E/2,o.batt_store])-eta*o.charge+o.discharge/eta)
    under("battery_low",0.,o.batt_store.to_numpy())
    under("battery_high",o.batt_store,E)
    under("inverter",o.charge+o.discharge,p["batt_mw"])
    under("battery_overlap",np.minimum(o.charge,o.discharge),0.)
    near("soc_end_mwh",o.batt_store.iloc[-1]-E/2)
    near("cost_usd",ledger(o,p).objective_usd.sum()-cost,0.05)
    return stats


FLOWS = ["demand","served","shed","kariba","kgu","kgl","itt","ror","solar","coal",
         "hfo","diesel","imports","discharge","firm","exports","charge","solar_avail","ror_avail"]
STOCKS = ["itt_store","kgu_store","kgl_store","in_flight","batt_store"]


def summarise(o,p):
    """Aggregate one-hour MW observations into GWh. Never sum hourly storage."""
    s = {k:float(o[k].sum()/1000) for k in FLOWS}
    s.update({k:float(o[k].iloc[-1]) for k in STOCKS})
    s.update({k.replace("_usd","_musd"):float(v/1e6) for k,v in ledger(o,p).sum().items()})
    s.update(hours=len(o),peak=float(o.demand.max()),ens_pct=s["shed"]/s["demand"],
             avg_shed_mw=float(o.shed.mean()),worst=float(o.shed.max()),hours_over_10=int((o.shed>10+1e-6).sum()),
             hours_short=int((o.shed>1e-5).sum()),hours_firm_during_short=int(((o.shed>1e-5)&(o.firm>0)).sum()),
             curtailed=max(0.,s["solar_avail"]-s["solar"]),ror_unused=max(0.,s["ror_avail"]-s["ror"]),
             spot_mean_mw=float(o.exports.mean()),loss_gwh=s["charge"]-s["discharge"],
             import_room_mw=max(0.,float(p["import_mw"]-o["imports"].mean())),
             oil_room_mw=max(0.,float(p["hfo_mw"]*p["hfo_avail"]+p["diesel_mw"]*p["diesel_avail"]-o.hfo.mean()-o.diesel.mean())),
             min_hydro_room=float(o.hydro_headroom.min()),kariba_mm3=float(o.kariba_mm3.sum()),
             itt_in=float(o.itt_in.sum()),local_in=float(o.local_in.sum()),itt_release=float(o.release.sum()),
             itt_arrived=float(o.arrivals.sum()),itt_spill=float(o.itt_spill.sum()),
             kgu_spill=float(o.kgu_spill.sum()),kgl_spill=float(o.kgl_spill.sum()))
    return s


def pack_case(name,p,f,o):
    checks=check(o,p,f,o.attrs["cost"])
    summary=summarise(o,p)
    summary.update(year=int(p["year"]),kariba_shadow=o.attrs["kariba_shadow"],
                   solver_musd=float(o.attrs["cost"])/1e6,
                   open_transit=o.attrs["open_transit"],floor_transit=o.attrs["floor_transit"])
    monthly=[dict(month=int(m),**summarise(q,p)) for m,q in o.groupby(o.index.month)]
    for k in FLOWS+["gross_musd","net_musd","objective_musd"]:
        if abs(sum(r[k] for r in monthly)-summary[k])>1e-6:
            raise ArithmeticError(f"Monthly reconciliation failed for {name} / {k}")
    return dict(scenario=name,inputs=p,summary=summary,monthly=monthly,checks=checks)


# Labels describe the shipped scenario definitions. Custom names pass through.
LABELS = {
    "Base_2027":"Base case", "Coal_late":"Both new thermal blocks delayed",
    "Kafue_dry":"Kafue drought", "Drought_2024_repeat":"Kafue drought",
    "High_demand":"Higher demand", "Stress":"Stress", "Stress_battery":"Stress + battery",
    "Stress_solar":"Stress + 1,000 MW solar", "Good_rains":"Good rains", "Mines_plus300":"Mines + 300 MW",
    "Stress_drawdown":"Stress, transit drawdown", "Solar_drawdown":"Solar, transit drawdown",
    "Stress_no_firm":"Stress, no firm exports", "Solar_no_firm":"Solar, no firm exports",
    "Solar_battery":"Solar + battery", "Solar_Kariba8":"Solar, 8 bcm Kariba",
    "Both_rivers_dry":"Both rivers dry", "Solar_ITT3":"Solar, 3 bcm ITT floor",
    "Solar_1300":"Stress + 1,300 MW solar","Solar_1350":"Stress + 1,350 MW solar",
    "Stress_coal_on":"Stress, thermal blocks on time"
}
DISPLAY = ["Base_2027","Coal_late","Kafue_dry","Both_rivers_dry","High_demand","Good_rains",
           "Mines_plus300","Stress","Stress_battery","Stress_solar","Solar_battery","Solar_1300",
           "Solar_1350","Stress_coal_on","Stress_no_firm","Solar_no_firm","Solar_Kariba8","Solar_ITT3",
           "Stress_drawdown","Solar_drawdown","Backcast_2024","Backcast_2025"]


def october(o):
    q=o[o.index.month==10]
    d=pd.DataFrame({"Hydro":q.hydro,"Thermal":q.coal,"Solar":q.solar,"Imports":q["imports"],
                    "Oil":q.hfo+q.diesel,"Battery":q.discharge,"Shortfall":q.shed,
                    "Required":q.demand+q.firm+q.exports+q.charge,
                    "Domestic":q.demand})
    return d.groupby(q.index.hour).mean()


def chart(records,shapes,path):
    """Plot physical output separately from the gap up to total requirements."""
    import matplotlib as mpl
    mpl.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Patch
    from matplotlib.lines import Line2D
    import matplotlib.ticker as mtick
    navy="#143947"
    ink="#193644"
    muted="#45626A"
    red="#C44232"
    colors={"Hydro":"#286FAD","Thermal":"#485667","Solar":"#ECB13C",
            "Imports":"#795CA6","Oil":"#AA7C55","Battery":"#26957D"}
    mpl.rcParams.update({"font.family":"DejaVu Sans","font.size":10,"axes.axisbelow":True,
                         "text.color":ink,"axes.labelcolor":ink,"xtick.color":muted,"ytick.color":ink})
    names=[r["scenario"] for r in records]
    forecast=[n for n in names if not n.startswith("Backcast")] or names
    tab={r["scenario"]:r for r in records}
    show=[n for n in DISPLAY if n in forecast]+[n for n in forecast if n not in DISPLAY]
    panels=[n for n in ("Base_2027","Stress") if n in forecast]
    panels=(panels+[n for n in forecast if n not in panels])[:2]
    years=sorted({tab[n]["summary"]["year"] for n in show})
    head=", ".join(map(str,years))
    h=7.35+len(show)*0.32
    fig=plt.figure(figsize=(12,h),dpi=150,facecolor="white")
    def pt(x,y,s,**kw):
        fig.text(x,1-y/h,s,**kw)
    pt(.052,.45,f"Zambia electricity dispatch   /   {head}",fontsize=20,weight="bold",color=navy)
    pt(.052,.79,"Average October day in MW. The gap below the total requirement is unserved domestic demand.",
       fontsize=10.8,color=muted)
    layers=[k for k in colors if any(shapes[n][k].max()>1e-5 for n in panels)]
    handles=[Patch(color=colors[k],label=k) for k in layers]
    handles += [Patch(color="#E47663",label="Shortfall"),Line2D([],[],color=navy,lw=1.7,label="Total required"),
                Line2D([],[],color="#14202C",lw=1.35,ls="--",label="Domestic load")]
    fig.legend(handles=handles,ncol=len(handles),frameon=False,loc="upper left",fontsize=9.2,
               bbox_to_anchor=(.045,1-1.00/h),handlelength=1.5,columnspacing=1.25)
    top=max(float(shapes[n].Required.max()) for n in panels)
    width=.405 if len(panels)>1 else .865
    for i,n in enumerate(panels):
        x=.08+.465*i
        a=fig.add_axes([x,1-4.43/h,width,2.48/h])
        d=shapes[n]
        p=np.arange(24)
        a.set_title(LABELS.get(n,n.replace("_"," ")),loc="left",fontsize=12,weight="bold",pad=11)
        a.stackplot(p,*[d[k].to_numpy() for k in layers],colors=[colors[k] for k in layers],linewidth=0.)
        a.fill_between(p,(d.Required-d.Shortfall).to_numpy(),d.Required.to_numpy(),color="#E47663",lw=0.)
        a.plot(p,d.Required,lw=1.6,color=navy)
        a.plot(p,d.Domestic,lw=1.35,ls="--",color="#14202C")
        a.set_xlim(0,23)
        a.set_ylim(0,top*1.06)
        a.set_xticks([0,4,8,12,16,20,23],[f"{t:02}:00" for t in [0,4,8,12,16,20,23]])
        a.tick_params(length=0,labelsize=8.4,pad=5)
        a.yaxis.set_major_formatter(mtick.StrMethodFormatter("{x:,.0f}"))
        a.grid(axis="y",color="#DDE6E7",lw=.6)
        for side in a.spines.values():
            side.set_visible(False)
    pt(.052,5.02,"Total required includes domestic demand, firm and spot exports, and battery charging. Capacities reflect assumed availability.",color=muted,fontsize=9.1)
    pt(.052,5.53,"Annual domestic energy shortfall",color=navy,fontsize=14,weight="bold")
    pt(.052,5.88,"Scenario",weight="bold",fontsize=9.4)
    pt(.36,5.88,"Unserved energy (GWh)",weight="bold",fontsize=9.4)
    pt(.832,5.88,"GWh",weight="bold",ha="right",fontsize=9.4)
    pt(.944,5.88,"Demand lost",weight="bold",ha="right",fontsize=9.4)
    mx=max(1.,max(tab[n]["summary"]["shed"] for n in show))
    for j,n in enumerate(show):
        y=6.0+j*.32
        s=tab[n]["summary"]
        if j%2==0:
            fig.add_artist(mpl.patches.Rectangle((.043,1-(y+.32)/h),.913,.32/h,facecolor="#F1F5F5",edgecolor="none",zorder=0))
        if s["shed"]>1e-7:
            fig.add_artist(mpl.patches.Rectangle((.36,1-(y+.245)/h),.373*s["shed"]/mx,.17/h,facecolor=red,edgecolor="none"))
        weight="bold" if n in ("Stress","Stress_solar","Base_2027") else "normal"
        pt(.052,y+.216,LABELS.get(n,n.replace("_"," ")),fontsize=9.9,weight=weight)
        pt(.832,y+.216,f"{s['shed']:,.1f}",ha="right",fontsize=10,weight=weight)
        pt(.944,y+.216,f"{s['ens_pct']:.2%}",ha="right",fontsize=10,weight=weight)
    pt(.052,h-.88,"Solar variants start from the stress case with an additional 1,000 MW unless another addition is shown. ITT means Itezhi-Tezhi.",fontsize=9.0,color=muted)
    pt(.052,h-.59,"Transit drawdown allows the year to close with less water travelling to Kafue Gorge Upper. Other supplied cases protect the opening volume.",fontsize=9.0,color=muted)
    pt(.052,h-.30,"Illustrative single-node model with perfect foresight. Load profiles, inflows and trade limits are assumptions. Zero means no modelled shortfall.",fontsize=9.0,color=muted)
    fig.savefig(path,dpi=155)
    plt.close(fig)


# The ERB comparator is aligned to the plant group used by the model.
# For Kariba, show the two reported lines and a separate combined reference.
# Do not assume either double-counting or that the scope is certainly additive.
BENCHMARKS = {
    "kgu": (4783.50,4274.57), "kgl": (2337.12,1962.58),
    "itt": (400.53,345.90), "coal": (2133.45,2078.90),
    "knb": (1730.74,3423.29), "extension": (449.86,690.77),
    "imports": (2467.02,2119.70), "all_exports": (2555.25,2235.15)
}
REPORT_HOURS = ["demand","firm","exports","charge","kariba","kgu","kgl","itt","ror","solar","coal",
                "hfo","diesel","imports","discharge","shed","served","price","itt_store","kgu_store",
                "kgl_store","in_flight","batt_store","balance"]


def save_case(name,p,f,o,destination):
    """Validate before writing files. Keep the complete hourly data, including idle plants."""
    r=pack_case(name,p,f,o)
    o.to_csv(destination/f"hourly_{name}.csv",index_label="hour",date_format="%Y-%m-%d %H:%M")
    o.index.name="hour"
    daily=october(o)
    return r,daily


def run_one(args):
    name,p,monthly,hourly,destination=args
    start=time.monotonic()
    try:
        f=build_profiles(p,monthly,hourly,int(p["year"]))
        o,_,_=solve_dispatch(p,f)
        r,daily=save_case(name,p,f,o,destination)
    except (ValueError,ArithmeticError,RuntimeError) as err:
        raise RuntimeError(f"{name}: {err}") from err
    print(f"{name:<24} {r['summary']['shed']:>10,.2f} GWh unserved, "
          f"{r['summary']['ens_pct']:>7.2%} of load, {time.monotonic()-start:.1f} s",flush=True)
    return r,daily


def finish(pairs,destination):
    records,shapes=[],{}
    for r,q in pairs:
        records.append(r)
        shapes[r["scenario"]]=q
    for key in ["inputs","summary","checks"]:
        pd.DataFrame([dict(scenario=r["scenario"],**r[key]) for r in records]).to_csv(
            destination/f"{key}.csv",index=False)
    pd.DataFrame([dict(scenario=r["scenario"],**m) for r in records for m in r["monthly"]]).to_csv(
        destination/"monthly.csv",index=False)
    pd.DataFrame(BENCHMARKS,index=[2024,2025]).to_csv(destination/"ERB_GWh.csv",index_label="year")
    with (destination/"report_data.json").open("w",encoding="utf-8") as fp:
        json.dump(dict(records=records,benchmarks=BENCHMARKS,display=DISPLAY,labels=LABELS,
                       hourly=REPORT_HOURS),fp,allow_nan=False)
    chart(records,shapes,destination/"zambia_dispatch_chart_v2.png")


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("scenarios",nargs="*",help="One or more scenario names. Omit for all.")
    ap.add_argument("--inputs",type=Path,default=INPUTS)
    ap.add_argument("--out",type=Path,default=HERE/"run")
    ap.add_argument("--jobs",type=int,default=1,help="Parallel solver processes, default 1")
    ap.add_argument("--list",action="store_true",help="List scenarios and exit")
    args=ap.parse_args()
    sc,mo,hr=load_inputs(args.inputs)
    if args.list:
        print("\n".join(sc))
        return
    chosen=args.scenarios or list(sc)
    if "Kafue_dry" in sc and "Drought_2024_repeat" not in sc:
        chosen=["Kafue_dry" if n=="Drought_2024_repeat" else n for n in chosen]
    bad=set(chosen)-set(sc)
    if bad:
        ap.error("Unknown scenario(s) "+", ".join(sorted(bad))+". See --list.")
    if len(set(chosen))!=len(chosen) or args.jobs<1:
        ap.error("Use unique cases and --jobs of at least 1.")
    # A clean run directory prevents stale case files after a partial rerun.
    destination=args.out
    if destination.exists() and any(destination.iterdir()):
        from datetime import datetime
        destination=destination/datetime.now().strftime("run_%Y%m%d_%H%M%S_%f")
    destination.mkdir(parents=True,exist_ok=True)
    tasks=[(name,sc[name],mo,hr,destination) for name in chosen]
    print(f"Writing results to {destination}",flush=True)
    if args.jobs>1:
        with ProcessPoolExecutor(min(args.jobs,len(tasks))) as pool:
            pairs=list(pool.map(run_one,tasks))
    else:
        pairs=list(map(run_one,tasks))
    finish(pairs,destination)
    print("All solver, accounting and physical checks passed.")


if __name__=="__main__":
    main()
