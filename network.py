"""Simplified transmission map. Tests every line and substation loss and prices it for the trade.

A transport model: flows respect capacity and conserve energy, but ignore voltage, stability
and impedance. It shows which assets share a path. It is not a load-flow study.
"""
from pathlib import Path
import json
import numpy as np
import pandas as pd
from scipy.optimize import linprog

HERE = Path(__file__).resolve().parent


def load_network(folder=HERE):
    lines = pd.read_csv(folder/"network_lines.csv")
    spec = json.loads((folder/"network.json").read_text(encoding="utf-8"))
    if (lines.circuits < 1).any() or (lines.rating_mva <= 0).any() or not 0 < spec["usable_share_of_rating"] <= 1:
        raise ValueError("Invalid network line data.")
    nodes = set(lines["from"])|set(lines["to"])
    for x in [*spec["generation_mw"], *spec["load_mw"], *spec["mine_nodes"],
              spec["primary_node"], spec["import_node"], spec["backup_node"]]:
        if x not in nodes:
            raise ValueError(f"Unknown network node {x}")
    return lines, spec


def reachable(edges, start):
    seen, todo = {start}, [start]
    while todo:
        x = todo.pop()
        for a, b, cap in edges:
            if cap > 0 and x in (a,b):
                y = b if x==a else a
                if y not in seen:
                    seen.add(y)
                    todo.append(y)
    return seen


def served_share(edges, spec, dead=()):
    """Largest equal share of load that can be met at every node still linked to generation."""
    gen = {k:v for k,v in spec["generation_mw"].items() if k not in dead}
    live = set().union(*[reachable(edges,g) for g in gen]) if gen else set()
    load = {k:v for k,v in spec["load_mw"].items() if k in live and k not in dead}
    nodes = sorted(live)
    use = [(a,b,c) for a,b,c in edges if c>0 and a in live]
    col = len(use)+len(gen)+1
    A = np.zeros((len(nodes), col))
    at = {x:i for i,x in enumerate(nodes)}
    for j,(a,b,_) in enumerate(use):
        A[at[a],j] -= 1
        A[at[b],j] += 1
    for j,g in enumerate(gen):
        A[at[g],len(use)+j] = 1
    for x,v in load.items():
        A[at[x],-1] = -v
    bounds = [(-c,c) for *_,c in use]+[(0,v) for v in gen.values()]+[(0,1)]
    cost = np.zeros(col)
    cost[-1] = -1
    r = linprog(cost, A_eq=A, b_eq=np.zeros(len(nodes)), bounds=bounds, method="highs")
    if not r.success:
        raise RuntimeError(r.message)
    return {x: float(r.x[-1]) if x in load else 0. for x in spec["load_mw"]}


def contingencies(deal, top_up_sale, folder=HERE):
    """Daily cost of each loss against a normal day, for firm and top-up contracts."""
    lines, spec = load_network(folder)
    share = spec["usable_share_of_rating"]
    def edges(line=None, circuits=0, node=None):
        out = []
        for i, x in lines.iterrows():
            n = x.circuits-(circuits if i==line else 0)
            if node in (x["from"], x["to"]):
                n = 0
            out.append((x["from"], x["to"], max(0,n)*x.rating_mva*share))
        return out
    tests = [("None","Normal day",{},())]
    for i, x in lines.iterrows():
        name = f"{x['from']} to {x['to']}"
        tests.append(("One circuit", name, dict(line=i,circuits=1), ()))
        if x.circuits > 1:
            tests.append(("Whole line route", name, dict(line=i,circuits=x.circuits), ()))
    for node in sorted(set(lines["from"])|set(lines["to"])):
        if node not in ("Zimbabwe",):
            tests.append(("Substation", node, dict(node=node), (node,)))
    rows = []
    mwh = deal.mw*24
    for mine in spec["mine_nodes"]:
        for kind, asset, change, dead in tests:
            e = edges(**change)
            level = served_share(e, spec, dead)[mine]
            linked = reachable(e, mine) if mine not in dead else set()
            path = {k: spec[k+"_node"] in linked and spec[k+"_node"] not in dead for k in ("primary","import","backup")}
            sent = mwh*level
            primary = sent if path["primary"] else 0.
            backup = sent-primary if path["backup"] else 0.
            short = mwh-primary-backup
            firm = primary*(deal.sale-deal.delivered_price)+backup*(deal.sale-deal.cover_price)-short*deal.penalty
            top = primary*(top_up_sale-deal.delivered_price)
            rows.append(dict(mine=mine, loss_type=kind, asset=asset, grid_share_at_mine=level,
                primary_path=path["primary"], import_path=path["import"], backup_path=path["backup"],
                undelivered_mwh_day=short, firm_margin_usd_day=firm, top_up_margin_usd_day=top))
    t = pd.DataFrame(rows)
    normal = t[t.loss_type=="None"].set_index("mine")
    t["firm_cost_usd_day"] = t.mine.map(normal.firm_margin_usd_day)-t.firm_margin_usd_day
    t["top_up_cost_usd_day"] = t.mine.map(normal.top_up_margin_usd_day)-t.top_up_margin_usd_day
    return t.sort_values(["mine","firm_cost_usd_day","undelivered_mwh_day"], ascending=[True,False,False], kind="stable").reset_index(drop=True)
