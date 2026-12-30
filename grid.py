"""Read the original v2 scenarios and validate or recompute the national dispatch."""
from pathlib import Path
import hashlib
from io import StringIO
from dispatch_cache import hourly_csv
import json
import numpy as np
import pandas as pd
import zambia_dispatch_fixed as engine

ROOT = Path(__file__).resolve().parent
GRID_FILE = ROOT / "zambia_dispatch_inputs_v4.xlsx"
CACHE = ROOT / "grid_v4"
ORIGINAL_GRID = ROOT / "zambia_dispatch_inputs_v2.xlsx"
ORIGINAL_CACHE = ROOT / "grid_v2"
COLS = ["demand", "shed", "imports", "exports", "firm", "import_price",
        "solar_avail", "hydro", "balance"]


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def national_case(case, refresh=False, source=GRID_FILE, cache=CACHE):
    """Cache a small hourly extract only after the upstream physical checks pass."""
    cases, months, hours = engine.load_inputs(source)
    if case not in cases:
        raise ValueError(f"Unknown scenario {case}. Choose from {list(cases)}")
    p = cases[case]
    features = engine.build_profiles(p, months, hours, int(p["year"]))
    cache = Path(cache)
    if cache in (CACHE, ORIGINAL_CACHE):
        prefix = cache.name + "_" + case
        path, info = ROOT / (prefix + ".csv"), ROOT / (prefix + ".json")
    else:
        path, info = cache / (case + ".csv"), cache / (case + ".json")
    hashes = dict(engine=digest(engine.__file__), inputs=digest(source), case=case)
    meta = json.loads(info.read_text(encoding="utf-8")) if info.exists() else {}
    saved = None
    if cache in (CACHE, ORIGINAL_CACHE) and not refresh and not path.exists():
        saved = hourly_csv(prefix, hashes)
    if saved is None and (refresh or not path.exists() or any(meta.get(k) != v for k, v in hashes.items())
            or meta.get("extract") != digest(path)):
        print(f"Solving and checking national dispatch for {case} ...", flush=True)
        out, _, cost = engine.solve_dispatch(p, features)
        checks = engine.check(out, p, features, cost)
        path.parent.mkdir(parents=True, exist_ok=True)
        out[COLS].to_csv(path, index_label="hour", float_format="%.12g", lineterminator="\n")
        meta = dict(**hashes, extract=digest(path), checks=checks,
                    annual_import_gwh=float(out.imports.sum()/1000),
                    annual_unserved_gwh=float(out.shed.sum()/1000))
        info.write_text(json.dumps(meta, indent=2, allow_nan=False)+"\n", encoding="utf-8")
    data = pd.read_csv(StringIO(saved) if saved is not None else path, parse_dates=["hour"], index_col="hour")
    if (list(data) != COLS or not data.index.equals(features["t"]) or
            not np.isfinite(data.values).all() or abs(data.balance).max() > 1e-5 or
            data.imports.min() < -1e-6 or data.imports.max() > p["import_mw"]+1e-6 or
            not np.allclose(data.import_price, features["price"], rtol=1e-9)):
        raise ValueError("National dispatch extract failed validation. Run with --refresh.")
    data["import_limit_mw"] = p["import_mw"]
    data["headroom_mw"] = (p["import_mw"]-data.imports).clip(lower=0)
    # One gross pool of capacity. Fixed exports are already committed in this scenario.
    data["solar_cf"] = data.solar_avail / max(p["solar_mw"], 1e-9)
    return data


def plant_facts(case, source=GRID_FILE):
    """Plant availability and running costs the national model already assumes."""
    p = engine.load_inputs(source)[0][case]
    return dict(coal1=p["coal1_avail"], new_coal=p["newcoal_avail"],
                hfo_cost=p["hfo_cost"], diesel_cost=p["diesel_cost"])


if __name__ == "__main__":
    import sys
    for name in sys.argv[1:] or ["Base_2027", "Kafue_dry", "Stress"]:
        d = national_case(name, refresh=True)
        print(name, len(d), d.imports.sum()/1000, d.shed.sum()/1000)
