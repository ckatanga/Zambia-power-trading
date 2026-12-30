"""Tests for the grid-linked engine. Run with python -m unittest discover -v."""
import copy
import unittest
from dataclasses import replace
import numpy as np
import pandas as pd
from decisions import joint_event, producer_terms
from finance import annual_accounts
from grid import national_case, plant_facts
from linked_risk import simulate_linked, outage_chain, build_plans, curtailment
from network import contingencies, load_network, served_share
from procurement import market_data, actuals, nominate, settle, failure_hurdle
from terms import load_config, load_deal, validate_config

NAME = "Base_2027"


class LinkedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.g, cls.stress = national_case(NAME), national_case("Stress")
        cls.f = plant_facts(NAME)

    def setUp(self):
        self.d = replace(load_deal(), cover_price=218.5)
        self.c = load_config()
        self.c["simulations"] = 40
        self.m = market_data(self.g, self.d, self.c)

    def perfect(self):
        c = self.c
        c["linked"].update(primary_availability_override=1., backup_availability=1., import_dayahead_curtailment=0.)
        c["linked"]["shared_failure"].update(major_per_year=0., disturbances_per_year=0.)
        c["risk"][NAME] = dict.fromkeys(c["risk"][NAME], 0.)
        c["risk_terms"].update(annual_fx_log_drift=0., annual_fx_volatility=0., late_payment_probability=0.,
                               one_invoice_default_probability=0.)

    def run_it(self, g=None, **kw):
        g = self.g if g is None else g
        m = market_data(g, self.d, self.c)
        return simulate_linked(NAME, g, m, actuals(g,m,self.d,self.c,"mixed").import_available.values,
                               self.d, self.c, self.f, **kw)

    def test_perfect_plant_matches_deterministic_ledger(self):
        self.perfect()
        h = settle(nominate(self.g,self.m,self.d,self.c,"mixed",NAME), actuals(self.g,self.m,self.d,self.c,"mixed"), self.d, self.c)
        s = annual_accounts(h, self.d, self.c, "mixed")[0]
        rec = self.run_it()[0]
        for key in ["profit_usd","interest_usd","peak_draw_usd","break_even_usd_mwh"]:
            np.testing.assert_allclose(rec[key], s[key], atol=1e-4)

    def test_outage_chain_mean_and_length(self):
        u = np.random.default_rng(1).random((3000,365))
        x = outage_chain(u, .8, 10)
        self.assertAlmostEqual(x.mean(), .2, delta=.006)
        starts = (x[:,1:] & ~x[:,:-1]).sum()
        self.assertAlmostEqual(x[:,1:].sum()/starts, 10, delta=.6)
        self.assertFalse(outage_chain(u, 1., 10).any())

    def test_plant_reliability_comes_from_grid_workbook(self):
        self.assertAlmostEqual(self.run_it()[1]["primary_availability"], .8)
        self.c["linked"]["primary_source"] = "new_coal"
        self.assertAlmostEqual(self.run_it()[1]["primary_availability"], .7)

    def test_national_shortage_reaches_trade(self):
        full = self.run_it(self.stress)[0].backup_mwh.mean()
        self.c["linked"]["shed_exposure"] = 0.
        self.assertGreater(full, self.run_it(self.stress)[0].backup_mwh.mean()+1000)

    def test_plans_use_only_known_state(self):
        plans, _ = build_plans(self.g, self.m, self.d, self.c, NAME, {"ppa":1,"import":1,"cover":1}, True)
        self.assertEqual(plans[1,1][:,:2].sum(), 0)
        self.assertEqual(plans[0,1][:,1].sum(), 0)
        np.testing.assert_allclose(plans[1,0].sum(1), 10.)

    def test_hurdle_blocks_thin_savings(self):
        x = failure_hurdle(self.c, NAME, 218.5, 81.68)
        self.assertAlmostEqual(x, (1-.97*.999)/(.97*.999)*(218.5-81.68))
        self.m["da_usd_mwh"] = (81.68-9-x/2)*.95
        p = nominate(self.g, self.m, self.d, self.c, "mixed", NAME)
        self.assertEqual(p.da_order.sum(), 0)
        self.c["linked"]["import_failure_hurdle"] = False
        self.assertGreater(nominate(self.g, self.m, self.d, self.c, "mixed", NAME).da_order.sum(), 0)

    def test_compensation_cap_and_guarantee(self):
        base = self.run_it()[0]
        self.c["linked"]["contract"].update(outage_compensation_usd_mwh=100., guaranteed_availability=.95, compensation_cap_share=.05)
        rec = self.run_it()[0]
        value = 87600*70/.95
        np.testing.assert_allclose(rec.compensation_usd, np.minimum(100*np.maximum(0,rec.primary_missed_mwh-.05*87600), .05*value))
        np.testing.assert_allclose(base.cost_before_interest_usd-rec.cost_before_interest_usd, rec.compensation_usd, atol=1e-6)

    def test_take_or_pay_limits_imports(self):
        free = self.run_it()[1]["mean_import_mwh"]
        self.c["linked"]["contract"]["take_or_pay_share"] = 1.
        plans, _ = build_plans(self.g, self.m, self.d, self.c, NAME, {"ppa":1,"import":1,"cover":1}, True)
        self.assertAlmostEqual(plans[0,0][:,1].sum(), 0)
        self.assertLess(self.run_it()[1]["mean_import_mwh"], free)

    def test_as_available_never_pays_penalty_or_sells_at_a_loss(self):
        rec, s, _ = self.run_it(use={"ppa":0,"cover":0,"import":1}, firm=False)
        self.assertEqual(rec.backup_mwh.sum(), 0)
        cost = (rec.cost_before_interest_usd-60000)/rec.delivered_mwh
        self.assertTrue((cost < self.d.sale).all())

    def test_joint_event_needs_more_cash_when_longer_or_late(self):
        t = joint_event(NAME, self.g, self.d, self.c)
        full = t[t.backup_share==1].sort_values("event_days")
        self.assertTrue((np.diff(full.peak_funding_usd)>0).all())
        self.assertTrue((t.peak_funding_late_payment_usd>=t.peak_funding_usd).all())
        # 30 days at 10 MW: replacement margin plus funding.
        gap = full.event_loss_usd.iloc[1]-7200*(self.d.cover_price-self.d.delivered_price)
        self.assertTrue(0 < gap < 150000)

    def test_batches_do_not_change_draws(self):
        pd.testing.assert_frame_equal(self.run_it(batch=7)[0], self.run_it(batch=40)[0])

    def test_solved_sale_price_meets_target(self):
        self.c["simulations"] = 200
        t = producer_terms(NAME, self.g, self.m, self.f, self.d, self.c).iloc[0]
        self.d = replace(self.d, sale=t.sale_price_for_5pct_loss_usd_mwh)
        rec = simulate_linked(NAME, self.g, self.m, actuals(self.g,self.m,self.d,self.c,"mixed").import_available.values,
                              self.d, self.c, self.f)[0]
        self.assertLessEqual((rec.profit_usd<0).mean(), .05)

    def test_shared_failure_stops_every_source(self):
        self.perfect()
        self.c["linked"]["shared_failure"].update(disturbances_per_year=100., disturbance_hours=24)
        self.c["linked"]["shared_failure"]["penalty_applies"] = True
        rec = self.run_it()[0]
        np.testing.assert_allclose(rec.short_mwh, rec.disturbance_days*240)
        self.assertGreater(rec.disturbance_days.min(), 0)
        paid = rec.cost_before_interest_usd.copy()
        self.c["linked"]["shared_failure"]["penalty_applies"] = False
        relief = self.run_it()[0]
        np.testing.assert_allclose(paid-relief.cost_before_interest_usd, rec.short_mwh*self.d.penalty)
        self.c["linked"]["shared_failure"]["backup_on_site"] = True
        self.assertEqual(self.run_it()[0].short_mwh.sum(), 0)

    def test_solar_balances_and_leaves_evening_gap(self):
        sun = np.minimum(10*self.g.solar_cf.values*.95, 10)
        plain, lit = self.run_it()[0], self.run_it(sun=sun, sun_price=90.)[0]
        self.assertGreater(lit.solar_mwh.min(), 0)
        np.testing.assert_allclose(plain.evening_gap_mwh, lit.evening_gap_mwh, rtol=.01)
        self.assertLess(lit.daytime_gap_mwh.mean(), plain.daytime_gap_mwh.mean())

    def test_drought_prices_and_access_are_case_specific(self):
        dry = national_case("Both_rivers_dry")
        self.assertAlmostEqual(dry.import_price.mean(), 150, places=6)
        self.assertAlmostEqual(self.g.import_price.mean(), 77.5, places=6)
        self.assertEqual(curtailment(self.c,"Both_rivers_dry"), .05)
        self.assertEqual(curtailment(self.c,NAME), .40)

    def test_network_paths(self):
        t = contingencies(self.d, 88.6)
        k = t[t.mine=="Kalumbila"].set_index(["loss_type","asset"])
        self.assertAlmostEqual(k.loc[("None","Normal day"),"grid_share_at_mine"], 1)
        self.assertEqual(k.loc[("Substation","Kalumbila"),"undelivered_mwh_day"], 240)
        self.assertFalse(k.loc[("One circuit","Muzuma to Kafue West"),"primary_path"])
        self.assertTrue(k.loc[("Whole line route","Mumbwa to Kalumbila"),"primary_path"])
        lines, spec = load_network()
        no_lines = [(a,b,0.) for a,b in zip(lines["from"],lines["to"])]
        self.assertEqual(max(served_share(no_lines, spec).values()), 0)

    def test_bad_settings_rejected(self):
        for key, bad in [("primary_source","wind"),("backup_availability",1.2),("primary_mean_outage_days",.5)]:
            c = copy.deepcopy(self.c)
            c["linked"][key] = bad
            with self.assertRaises(ValueError):
                validate_config(c)


if __name__ == "__main__":
    unittest.main()
