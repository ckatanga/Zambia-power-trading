"""Run integrated Zambia merchant power cases and an auditable settlement report."""
import argparse
import json
from pathlib import Path
from dataclasses import asdict, replace
import platform
import numpy as np
import pandas as pd
import scipy
from grid import (ROOT, GRID_FILE, ORIGINAL_GRID, ORIGINAL_CACHE, CACHE, digest,
                  national_case, plant_facts)
from terms import TERMS, CONFIG, load_deal, load_config, validate_config
from finance import excel_bridge, annual_accounts
from procurement import nominate, actuals, settle, market_data, STRATEGIES
from risk import simulate
from linked_risk import simulate_linked
from decisions import answer_questions, battery_break_even_lease


def write(table,path,index=False):
    table.to_csv(path,index=index,float_format="%.10g",date_format="%Y-%m-%d %H:%M")


def book(g,m,d,c,mode,name=None):
    p=nominate(g,m,d,c,mode,name)
    a=actuals(g,m,d,c,mode)
    h=settle(p,a,d,c)
    s,monthly,cash=annual_accounts(h,d,c,mode)
    return h,s,monthly,cash


def annual_case(case,grid,market,d,c,folder,custom,facts=None):
    folder.mkdir(parents=True,exist_ok=True)
    write(market,folder/"market.csv",True)
    write(grid,folder/"dispatch.csv",True)
    rows,months,ledgers,limits=[],[],[],[]
    for mode in STRATEGIES:
        h,s,monthly,cash=book(grid,market,d,c,mode,case)
        # The route constraint acts on injection MW, not post-loss delivery.
        if (h.import_source-grid.headroom_mw).max()>1e-6:
            raise ArithmeticError("Merchant exceeded the national import envelope.")
        s["scenario"]=case
        rows.append(s)
        months.append(monthly.assign(strategy=mode).reset_index())
        ledgers.append(cash.assign(strategy=mode))
        write(h,folder/(mode+".csv"),True)
        if mode=="mixed":
            mix=h
        if mode=="ppa_cover":
            firm=h
        if mode=="storage_outage":
            base=s
    write(pd.concat(months,ignore_index=True),folder/"monthly.csv")
    write(pd.concat(ledgers,ignore_index=True),folder/"cash.csv")
    if not custom and c["primary_type"]=="flat":
        for extra in (0.,.5,1.,2.):
            alt=replace(d,source_mw=d.source_mw+extra)
            data=base if extra==0 else book(grid,market_data(grid,alt,c),alt,c,"storage_outage",case)[1]
            limits.append(dict(scenario=case,source_limit_mw=alt.source_mw,
                    spare_delivered_mw=max(0.,alt.source_mw*(1-d.loss)-d.mw),
                    backup_mwh=data["backup"],battery_output_mwh=data["discharge"],
                    peak_soc_mwh=data["peak_soc_mwh"],profit_usd=data["profit_usd"],
                    incremental_profit_before_extra_capacity_fee_usd=data["profit_usd"]-base["profit_usd"],
                    break_even_usd_mwh=data["break_even_usd_mwh"]))
    risk={}
    if c["simulations"]:
        print(f"  {c['simulations']:,} paired paths, with and without regional imports",flush=True)
        act=actuals(grid,market,d,c,"mixed")
        if "linked" in c:
            route=act.import_available.values
            paths,risk,_=simulate_linked(case,grid,market,route,d,c,facts)
            fixed,alternative,_=simulate_linked(case,grid,market,route,d,c,facts,
                                                use={"ppa":1,"cover":1,"import":0})
        else:
            paths,risk=simulate(case,mix,act,d,c)
            fixed,alternative=simulate(case,firm,actuals(grid,market,d,c,"ppa_cover"),d,c)
        if not fixed[["gap_days","invoice_default","outage_days","shock_days"]].equals(
                paths[["gap_days","invoice_default","outage_days","shock_days"]]):
            raise ArithmeticError("Paired risk drivers differ.")
        for field,value in alternative.items():
            if field not in ("scenario","paths"):
                risk["ppa_cover_"+field]=value
        delta=paths.profit_usd-fixed.profit_usd
        risk["incremental_mean_usd"]=delta.mean()
        risk["incremental_score_usd"]=risk["risk_adjusted_usd"]-alternative["risk_adjusted_usd"]
        risk["mixed_earns_more_probability"]=(delta>0.005).mean()
        paths["ppa_cover_profit_usd"]=fixed.profit_usd
        paths["incremental_profit_usd"]=delta
        write(fixed,folder/"ppa_cover_paths.csv")
        write(paths,folder/"annual_paths.csv")
    facts=dict(scenario=case,year=int(grid.index.year[0]),hours=len(grid),
               import_limit_mw=grid.import_limit_mw.iloc[0],national_imports_gwh=grid.imports.sum()/1000,
               national_shed_gwh=grid.shed.sum()/1000,full_import_hours=int((grid.headroom_mw<1e-6).sum()),
               closed_export_hours=int((grid.exports>1e-6).sum()) if c["block_against_spot_exports"] else 0,
               no_import_hours=int((mix.import_available<1e-6).sum()),
               max_meter_error_mwh=float(abs(mix.ppa+mix.da_import+mix.rt_import+mix.backup-
                                              mix.delivered).max()))
    return rows,risk,facts,limits


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--terms",type=Path,default=TERMS)
    parser.add_argument("--config",type=Path,default=CONFIG)
    parser.add_argument("--grid",type=Path)
    parser.add_argument("--original",action="store_true",help="Reproduce the first release: original prices and unlinked risks")
    parser.add_argument("--scenario",nargs="+",help="Scenario names from the national workbook and risk settings")
    parser.add_argument("--market",type=Path,help="One hourly market CSV for one named scenario")
    parser.add_argument("--paths",type=int,help="Annual draws per grid case. 0 for deterministic results only.")
    parser.add_argument("--seed",type=int)
    parser.add_argument("--refresh",action="store_true",help="Re-solve full national dispatch")
    parser.add_argument("--out",type=Path,help="Results directory. Default is a separate run folder.")
    args=parser.parse_args()
    if args.original and args.config==CONFIG:
        args.config=ROOT/"market_original.json"
    deal,cfg=load_deal(args.terms),load_config(args.config)
    linked="linked" in cfg
    args.grid=args.grid or (ORIGINAL_GRID if args.original else GRID_FILE)
    cache=ORIGINAL_CACHE if digest(args.grid)==digest(ORIGINAL_GRID) else CACHE
    if args.scenario:
        cfg["scenarios"]=args.scenario
    if args.paths is not None:
        cfg["simulations"]=args.paths
    if args.seed is not None:
        cfg["seed"]=args.seed
    validate_config(cfg)
    if args.market and len(cfg["scenarios"])!=1:
        parser.error("Supply --scenario with exactly one case when using --market.")
    output=args.out or ROOT/("run_output" if cfg["simulations"] else "quick_output")
    if not cfg["simulations"] and (output/"risk.csv").exists():
        parser.error("Use a different --out directory for the run without risk paths to keep past results separate.")
    if args.market and args.market.resolve()==(output/cfg["scenarios"][0]/"market.csv").resolve():
        parser.error("Choose a different --out directory so that the source price file is preserved.")
    output.mkdir(parents=True,exist_ok=True)
    rows,risk,gridfacts,limits=[],[],[],[]
    bridge,workbook_price=excel_bridge(deal),deal.cover_price
    write(bridge,output/"excel_bridge.csv")
    print("Single trade after financing, USD",round(bridge.iloc[1].after_interest_usd,2),flush=True)
    answers,grids={},{}
    for name in cfg["scenarios"]:
        print(f"Running {name}",flush=True)
        g=national_case(name,refresh=args.refresh,source=args.grid,cache=cache)
        facts=plant_facts(name,args.grid)
        if linked and cfg["linked"]["backup_price_from"]!="workbook":
            # The trader cannot buy backup below what the grid model says it costs to run and deliver.
            fuel=facts[cfg["linked"]["backup_price_from"]+"_cost"]
            deal=replace(deal,cover_price=fuel/(1-deal.loss)+deal.wheel)
        m=market_data(g,deal,cfg,args.market)
        a,b,stats,e=annual_case(name,g,m,deal,cfg,output/name,args.market is not None,facts)
        grids[name]=(g,m,facts)
        rows.extend(a)
        if b:
            risk.append(b)
        gridfacts.append(stats)
        limits.extend(e)
    summary=pd.DataFrame(rows)
    write(summary,output/"strategies.csv")
    write(pd.DataFrame(gridfacts),output/"grid_check.csv")
    if risk:
        write(pd.DataFrame(risk),output/"risk.csv")
    if limits:
        write(pd.DataFrame(limits),output/"source_capacity.csv")
    if linked and cfg["simulations"] and not args.market:
        print("Contract terms, joint-event capital and customer structures",flush=True)
        answers=answer_questions(grids,deal,cfg)
        answers["battery_lease"]=battery_break_even_lease(grids,deal,cfg)
        for key,frame in answers.items():
            write(frame,output/(key+".csv"))
    from report import report
    manifest=dict(inputs=asdict(deal),workbook_backup_price=workbook_price,settings=cfg,
                  version=dict(python=platform.python_version(),numpy=np.__version__,
                               scipy=scipy.__version__,pandas=pd.__version__),
                  hashes=dict(terms=digest(args.terms),grid=digest(args.grid),settings=digest(args.config),
                              market=digest(args.market) if args.market else None,
                              code={p.name:digest(p) for p in ROOT.glob("*.py")}),
                  tables=["grid_check","excel_bridge","strategies"]+
                         (["risk"] if risk else [])+(["source_capacity"] if limits else [])+list(answers))
    (output/"run.json").write_text(json.dumps(manifest,indent=2,allow_nan=False)+"\n",encoding="utf-8")
    report(output,manifest,bridge,gridfacts,rows,risk,limits,answers)
    print(summary[["scenario","strategy","profit_usd","break_even_usd_mwh","peak_draw_usd","delivery_share"]].round(3).to_string(index=False))
    print("Hourly physical checks and cash reconciliations passed.")
    print("Open",output.resolve()/"report.html")


if __name__=="__main__":
    main()
