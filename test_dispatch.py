"""Deterministic regression tests. Run python -m unittest -v test_dispatch.py."""
import unittest
import numpy as np
import pandas as pd
from unittest.mock import patch
if __package__:
    from . import zambia_dispatch_fixed as d
else:
    import zambia_dispatch_fixed as d


class DispatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sc,cls.mo,cls.hr=d.load_inputs()
        cls.b=cls.sc["Base_2027"].copy()

    def small(self,demand,sun=None,dates=None,**options):
        """A small insulated system, with only the assets switched on by each test."""
        p=self.b.copy()
        for k in p:
            if k.endswith("_mw") and k!="peak_mw":
                p[k]=0.
        p.update(lag_days=0.,itt_min_m3s=0.,prior_release_m3s=0.,itt_open_bcm=0.,
                 itt_close_bcm=0.,kgu_open_bcm=0.,kgl_cap_bcm=0.,itt_inflow_bcm=0.,
                 kgu_local_bcm=0.,kariba_bcm=0.)
        p.update(options)
        n=len(demand)
        t=pd.date_range("2027-01-01",periods=n,freq="h") if dates is None else dates
        f=dict(t=t,m=t.month.to_numpy()-1,demand=np.array(demand,float),price=np.full(n,90.),
               solar=np.zeros(n) if sun is None else np.array(sun,float),
               ror=np.zeros(n),itt_in=np.zeros(n),kgu_in=np.zeros(n))
        o,w,cost=d.solve_dispatch(p,f)
        d.check(o,p,f,cost)
        return o,p,f,cost

    def test_calendar_and_demand(self):
        f=d.build_profiles(self.b,self.mo,self.hr,2024)
        self.assertEqual(len(f["t"]),8784)
        self.assertEqual(int((f["t"].month==2).sum()),696)
        self.assertAlmostEqual(f["demand"].max(),2500)
        self.assertAlmostEqual(f["demand"].mean(),2000)
        self.assertAlmostEqual(f["solar"].mean()/self.b["solar_mw"],.23)
        self.assertAlmostEqual(f["ror"].mean()/self.b["ror_mw"],.6)
        self.assertAlmostEqual(f["itt_in"].sum(),5000.)
        self.assertAlmostEqual(f["price"].mean(),90.)

    def test_mine_share_changes_shape(self):
        a=d.build_profiles(self.b,self.mo,self.hr,2027)["demand"]
        b=d.build_profiles(dict(self.b,mining_share=.70),self.mo,self.hr,2027)["demand"]
        self.assertGreater(np.abs(b-a).max(),1.)
        self.assertAlmostEqual(a.max(),b.max())
        self.assertAlmostEqual(a.mean(),b.mean())
        self.assertGreaterEqual(b.min(),1400.)
        c=d.build_profiles(dict(self.b,extra_flat_mw=300.),self.mo,self.hr,2027)["demand"]
        np.testing.assert_allclose(c-a,300.,atol=1e-7)

    def test_capacity_factor(self):
        self.assertTrue((d.capped_cf([1,0,2],0.,1.,"fixture")==0).all())
        v=d.capped_cf([.2,3.,1.],.8,1.,"fixture")
        self.assertAlmostEqual(v.mean(),.8)
        self.assertLessEqual(v.max(),1.)
        with self.assertRaises(ValueError):
            d.capped_cf([0.,1.,0.],.5,.95,"fixture")
        with self.assertRaises(ValueError):
            d.build_profiles(dict(self.b,solar_cf=.7),self.mo,self.hr,2027)

    def test_bounds(self):
        for bad in [dict(coal3_start=13),dict(batt_eff=0),dict(itt_open_bcm=7),
                    dict(kariba_kwh_m3=0),dict(shed2=99),dict(lag_days=.011),
                    dict(mining_share=1.1),dict(solar_mw=-1),dict(transit_floor=1.1),
                    dict(reserve_mw=3500),dict(import_mw=float('nan'))]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                d.validate(dict(self.b,**bad))
        with self.assertRaises(ValueError):
            d.build_profiles(dict(self.b,mining_share=1.),self.mo,self.hr,2027)
        with self.assertRaises(ValueError):
            self.small([1.,2.],lag_days=1.)

    def test_rejected_missing_base_and_duplicate_keys(self):
        original=pd.ExcelFile.parse
        for pos,v in [((2,5),""),((2,0),"mining_share"),((0,7),"Stress")]:
            def fake(xf,name,*args,**kwargs):
                raw=original(xf,name,*args,**kwargs)
                if name=="Parameters":
                    raw.iat[pos]=v
                return raw
            with patch.object(pd.ExcelFile,"parse",fake),self.assertRaises(ValueError):
                d.load_inputs()

    def test_inheritance_and_zero(self):
        self.assertEqual(self.sc["Stress_battery"]["coal3_mw"],0)
        self.assertEqual(self.sc["Stress_solar"]["solar_mw"],2127.5)
        self.assertEqual(self.sc["Solar_no_firm"]["firm_export_mw"],0.)
        self.assertEqual(self.sc["Stress_drawdown"]["transit_floor"],0.)
        self.assertEqual(self.sc["Solar_drawdown"]["peak_mw"],2750.)
        self.assertEqual(self.sc["Stress_battery"]["import_mw"],200.)

    def test_charge_discharge_and_losses(self):
        # At 81% round-trip efficiency, 10 MWh of surplus can serve 8.1 MWh.
        o,p,f,cost=self.small([1,9],[11,0],batt_mw=10.,batt_hours=2.,batt_eff=.81)
        self.assertAlmostEqual(o.charge.sum(),10.)
        self.assertAlmostEqual(o.discharge.sum(),8.1)
        self.assertAlmostEqual(o.shed.sum(),.9)
        self.assertAlmostEqual(o.batt_store.iloc[-1],10.)
        self.assertAlmostEqual(d.summarise(o,p)["loss_gwh"],.0019)
        o.loc[o.index[0],"batt_store"]+=.1
        with self.assertRaises(ArithmeticError):
            d.check(o,p,f,cost)

    def test_storage_cannot_create_energy(self):
        o,_,_,_=self.small([100]*24,batt_mw=100.,batt_hours=4.)
        self.assertAlmostEqual(o.shed.sum(),2400.)
        self.assertAlmostEqual(o.discharge.sum(),0.)

    def test_start_minimum_then_ramp(self):
        t=pd.date_range("2027-03-31 23:00",periods=5,freq="h")
        o,_,_,_=self.small([200.]*5,dates=t,coal3_mw=100.,newcoal_avail=1.,coal3_start=4)
        np.testing.assert_allclose(o.coal3,[0.,50.,70.,90.,100.],atol=1e-7)

    def test_import_firm_export_costs(self):
        o,p,f,cost=self.small([50,50],import_mw=60.,firm_export_mw=10.,export_mw=100.)
        self.assertAlmostEqual(o["imports"].sum(),120.)
        self.assertAlmostEqual(o.exports.sum(),0.)
        self.assertAlmostEqual(cost,10800.)
        self.assertAlmostEqual(d.ledger(o,p).gross_usd.sum(),10800.)
        o,p,_,cost=self.small([0,0],[70,70],export_mw=10.,export_disc=.8)
        self.assertAlmostEqual(d.ledger(o,p).gross_usd.sum(),0.)
        self.assertAlmostEqual(cost,-1440.)

    def test_transit_boundary(self):
        common=dict(itt_open_bcm=.001,kgu_mw=1000.,kgl_mw=1000.,hydro_avail=1.,
                    lag_days=1/24,prior_release_m3s=1/.0036,itt_mw=120.)
        a,p,f,cost=self.small([5000]*3,**common)
        b,_,_,_=self.small([5000]*3,transit_floor=0.,**common)
        self.assertAlmostEqual(a.in_flight.iloc[-1],1.)
        self.assertAlmostEqual(b.in_flight.iloc[-1],0.)
        self.assertAlmostEqual(a.shed.sum()-b.shed.sum(),1379.,places=5)
        a.loc[a.index[1],"kgl_store"]=.2
        with self.assertRaises(ArithmeticError):
            d.check(a,p,f,cost)

    def test_water_limit_and_reserve(self):
        o,_,_,_=self.small([200,200],kariba_mw=100.,kariba_bcm=.01,reserve_mw=25.,hydro_avail=1.)
        np.testing.assert_allclose(o.kariba,[75.,75.])
        o,_,_,_=self.small([200,200],kariba_mw=150.,kariba_bcm=.0005,hydro_avail=1.)
        self.assertAlmostEqual(o.kariba.sum(),108.)
        with self.assertRaises(ValueError):
            self.small([100,100],itt_min_m3s=40.)

if __name__=="__main__":
    unittest.main()
