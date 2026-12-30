"""Run from the project root with python -m unittest discover -v."""
from dataclasses import replace
import tempfile
from pathlib import Path
import unittest
import numpy as np
import pandas as pd
from openpyxl import load_workbook

from finance import treasury, excel_bridge, annual_accounts
from functools import partial
from grid import national_case as solve_case, ROOT, ORIGINAL_GRID, ORIGINAL_CACHE
from procurement import (nominate, actuals, settle, market_data, verify,
                         call_balance, outage_mask, merit_order, storage_plan)
from risk import simulate
from terms import load_config, load_deal, TERMS, Deal, validate_config

# These tests hold the first release fixed. test_linked.py covers the grid-linked engine.
national_case = partial(solve_case, source=ORIGINAL_GRID, cache=ORIGINAL_CACHE)
ORIGINAL_CONFIG = ROOT/"market_original.json"


def example():
    return Deal(10,100,70,.05,8,11,30,4,10,200,100,50000,30,.12)


class MerchantTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.g = national_case("Base_2027").iloc[:24*60].copy()

    def setUp(self):
        self.c=load_config(ORIGINAL_CONFIG)
        self.d=example()
        self.c.update(simulations=9,primary_type="flat",import_loss=.05,
                      import_right_mw_at_source=11,block_against_spot_exports=True,
                      outage_start_hour=17)
        self.c["battery"].update(power_mw=5,capacity_mwh=20,round_trip_efficiency=.88,
                                 wear_usd_per_mwh_out=4)
        self.m=market_data(self.g,self.d,self.c)

    def run_book(self,mode="mixed",grid=None,tape=None):
        g=self.g if grid is None else grid
        m=self.m if tape is None else tape
        p=nominate(g,m,self.d,self.c,mode)
        a=actuals(g,m,self.d,self.c,mode)
        return p,a,settle(p,a,self.d,self.c)

    def test_workbook_and_example(self):
        t=excel_bridge(example())
        self.assertAlmostEqual(t.iloc[0].before_interest_usd,131873.6842105263)
        self.assertAlmostEqual(t.iloc[1].after_interest_usd,-17799.45205479462)
        self.assertAlmostEqual(t.iloc[1].cash_before_collection_usd,780105.2631578948)
        self.assertAlmostEqual(t.iloc[2].after_interest_usd,-25493.6409516944)
        sheet=load_workbook(TERMS,data_only=True,read_only=True)
        try:
            b=excel_bridge(load_deal()).iloc[1]
            for addr,col in {"C6":"invoice_usd","C8":"before_interest_usd","C9":"interest_usd",
                          "C10":"after_interest_usd","F6":"backup_mwh","F7":"unserved_mwh",
                          "F8":"cash_before_collection_usd","F10":"break_even_usd_mwh"}.items():
                expected=sheet["Trade"][addr].value
                if isinstance(expected,(int,float)):
                    self.assertAlmostEqual(expected,b[col],places=5)
        finally:
            sheet.close()

    def test_fractional_outage_and_midnight(self):
        mask=outage_mask(np.arange(24),22,4.5)
        self.assertEqual(mask.sum(),4.5)
        self.assertEqual(mask[2],.5)
        self.assertEqual(mask[3],0)

    def test_contract_validation(self):
        for bad in [dict(loss=1),dict(gap=-1),dict(outage_hours=25),
                    dict(days=.25),dict(sale=float("nan")),dict(mw=0)]:
            with self.assertRaises(ValueError):
                replace(self.d,**bad)
        self.c["risk"]["Stress"]["route_day"]=1.05
        with self.assertRaises(ValueError):
            validate_config(self.c)

    def test_stress_limit_and_reconciliation(self):
        g=national_case("Stress")
        self.assertEqual(len(g),8760)
        self.assertAlmostEqual(g.imports.sum(),1752000,places=2)
        self.assertAlmostEqual(g.shed.sum(),2643357,places=1)
        p,a,h=self.run_book("import_only",g,market_data(g,self.d,self.c))
        self.assertEqual(h.import_source.sum(),0)
        self.assertAlmostEqual(h.unserved.sum(),87600)
        s,_,_=annual_accounts(h,self.d,self.c,"import_only")
        self.assertTrue(np.isnan(s["break_even_usd_mwh"]))
        original=pd.read_csv(ROOT/"reference_v2.csv",index_col=0)
        for name in ["Base_2027","Kafue_dry","Stress"]:
            g=national_case(name)
            for field in ["imports","shed","demand"]:
                self.assertAlmostEqual(g[field].sum()/1000,original.at[name,field],places=4)

    def test_cheap_offer_does_not_create_capacity(self):
        g=self.g.copy()
        g["headroom_mw"]=4.
        g["exports"]=0.
        self.m["import_forecast_mw"]=11.
        self.m["import_actual_mw"]=100.
        self.m["da_usd_mwh"]=1.
        p,a,h=self.run_book("import_only",g)
        self.assertAlmostEqual(h.import_source.max(),4.)
        self.assertAlmostEqual(h.delivered.min(),3.8)
        self.assertAlmostEqual(h.unserved.min(),6.2)
        g["exports"]=1.
        self.assertEqual(self.run_book("import_only",g)[2].delivered.sum(),0.)

    def test_actuals_cannot_change_orders(self):
        p,_,_=self.run_book()
        self.m["rt_usd_mwh"]=1e4
        self.m["ppa_actual_mw"]=0.
        self.m["import_actual_mw"]=0.
        self.m["cover_actual_usd_mwh"]=210.
        q,_,h=self.run_book()
        pd.testing.assert_frame_equal(p,q)
        self.assertAlmostEqual(h.backup.min(),10.)
        self.assertAlmostEqual(h.gross_usd.min(),-1100.)

    def test_solar_and_balancing(self):
        self.c["primary_type"]="solar"
        m=market_data(self.g,self.d,self.c)
        p,a,h=self.run_book("ppa_cover",tape=m)
        self.assertEqual(h.ppa.iloc[0],0.)
        self.assertGreater(h.ppa.max(),0.)
        np.testing.assert_allclose(h.delivered,10.)
        z=call_balance(np.array([10,10,10]),np.array([8,8,2]),np.array([9,9,3]),
                       np.array([30,400,60]),np.array([50,210,70]))
        np.testing.assert_allclose(z,[[8,1,2],[2,9,3],[0,0,5]])

    def test_outage_undercoverage(self):
        self.d=replace(self.d,cover_mw=4)
        self.m["ppa_actual_mw"]=0.
        h=self.run_book("ppa_cover")[2]
        self.assertAlmostEqual(h.unserved.mean(),6)
        self.assertAlmostEqual(h.invoice_usd.mean(),400)
        self.assertAlmostEqual(h.penalty_usd.mean(),600)
        self.assertAlmostEqual(h.variable_usd.mean(),1400)

    def test_storage_full_energy_ledger(self):
        self.m["import_forecast_mw"]=self.m["import_actual_mw"]=0.
        _,_,h=self.run_book("storage_outage")
        self.assertAlmostEqual(h.charge.sum()*.88,h.discharge.sum())
        self.assertAlmostEqual(h.soc_mwh.iloc[-1],0.)
        self.assertAlmostEqual(h.discharge.sum(),.45*(17+59*20)*.88,places=4)
        self.assertLessEqual(h.soc_mwh.max(),20.)
        self.assertEqual((h.charge*h.discharge>1e-7).sum(),0)
        self.m["ppa_actual_mw"]=0.
        h=self.run_book("storage_outage")[2]
        self.assertAlmostEqual(h.discharge.sum(),0.)

    def test_lp_delivery_before_cost(self):
        limit=np.zeros((24,3))
        limit[:8,0]=3.
        target=np.zeros(24)
        target[18:20]=8.
        orders=storage_plan(limit,np.full((24,3),600.),target,self.c["battery"])
        self.assertAlmostEqual(orders[:,4].sum(),10.)
        self.assertAlmostEqual(orders[-1,5],0.)
        self.assertAlmostEqual(orders[:,3].sum()*.88,10.)
        self.assertAlmostEqual(merit_order(limit,limit,target).sum(),0.)

    def test_damaged_balance_fails(self):
        h=self.run_book()[2]
        h.iloc[5,h.columns.get_loc("backup")]+=1.
        with self.assertRaises(ArithmeticError):
            verify(h,self.d,self.c)

    def test_net_cash_and_collateral(self):
        net,fee,peak,rows=treasury([600.],[750.],[0],30,100.,.12,True)
        self.assertAlmostEqual(peak[0],700.)
        self.assertAlmostEqual(fee[0],700*.12*30/365)
        self.assertAlmostEqual(net[0],150.-fee[0])
        self.assertEqual(rows.collateral_change_usd.sum(),0)
        net,fee,peak,_=treasury([600.],[750.],[0],0,100.,.12)
        self.assertEqual(fee[0],0.)
        self.assertEqual(net[0],150.)
        self.assertEqual(peak[0],0.)

    def test_break_even_reprices_cash(self):
        h=self.run_book()[2]
        s,m,_=annual_accounts(h,self.d,self.c,"mixed")
        q=replace(self.d,sale=s["break_even_usd_mwh"])
        self.d=q
        new=self.run_book()[2]
        self.assertAlmostEqual(annual_accounts(new,q,self.c,"mixed")[0]["profit_usd"],0.,places=4)

    def test_batch_invariance(self):
        p,a,_=self.run_book()
        x,_=simulate("Base_2027",p,a,self.d,self.c,batch=2)
        y,_=simulate("Base_2027",p,a,self.d,self.c,batch=6)
        pd.testing.assert_frame_equal(x,y)

    def test_zero_risk_equals_deterministic_cash(self):
        p,a,h=self.run_book()
        stats,_,_=annual_accounts(h,self.d,self.c,"mixed")
        self.c["risk"]["Base_2027"]=dict.fromkeys(self.c["risk"]["Base_2027"],0.)
        self.c["risk_terms"].update(annual_fx_log_drift=0.,annual_fx_volatility=0.,
                                     late_payment_probability=0.,one_invoice_default_probability=0.)
        rec,_=simulate("Base_2027",p,a,self.d,self.c)
        for key in ["profit_usd","interest_usd","peak_draw_usd","break_even_usd_mwh"]:
            np.testing.assert_allclose(rec[key],stats[key],atol=.00001)
        self.c["risk_terms"].update(one_invoice_default_probability=1.,loss_given_default=1.,
                                     late_payment_probability=1.)
        rec,_=simulate("Base_2027",p,a,self.d,self.c)
        self.assertTrue((rec.bad_debt_usd>0).all())
        self.assertTrue((rec.profit_usd<stats["profit_usd"]).all())

    def test_market_tape_requires_complete_timestamps(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"price.csv"
            self.m.iloc[:-1].to_csv(path)
            with self.assertRaises(ValueError):
                market_data(self.g,self.d,self.c,path)
            self.m.to_csv(path)
            rebuilt=market_data(self.g,self.d,self.c,path)
            np.testing.assert_allclose(self.m.values,rebuilt.values)


if __name__=="__main__":
    unittest.main()
