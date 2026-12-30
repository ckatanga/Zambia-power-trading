"""Commercial terms. Read the earlier trade workbook without saving any edits to it."""
from dataclasses import dataclass, fields
from pathlib import Path
import json
import math
from numbers import Real
from openpyxl import load_workbook

HERE = Path(__file__).resolve().parent
TERMS = HERE/"Zambia_Power_Trade.xlsx"
CONFIG = HERE/"market.json"


def number(value, label, upper=None, whole=False, positive=False, signed=False):
    if (isinstance(value, bool) or not isinstance(value, Real) or
            not math.isfinite(value) or (not signed and value < 0) or
            (positive and value <= 0) or (whole and int(value) != value) or
            (upper is not None and value > upper)):
        raise ValueError(f"Invalid {label}: {value!r}")
    return value


@dataclass(frozen=True)
class Deal:
    mw: float
    sale: float
    purchase: float
    loss: float
    wheel: float
    source_mw: float
    days: int
    outage_hours: float
    cover_mw: float
    cover_price: float
    penalty: float
    collateral: float
    gap: int
    rate: float

    def __post_init__(self):
        for key in fields(self):
            name = key.name
            number(getattr(self,name), name, whole=name in ("gap","days"),
                   positive=name in ("mw","days"))
        if self.loss >= 1 or self.outage_hours > 24:
            raise ValueError("Use loss below 100% and outages of 0 to 24 hours.")

    @property
    def delivered_price(self):
        return self.purchase/(1-self.loss)+self.wheel


def load_deal(path=TERMS):
    book = load_workbook(path, read_only=True, data_only=False)
    try:
        sheet = book["Trade"]
        cells = [f"{c}{r}" for c in ("C","F") for r in range(13,20)]
        vals = [sheet[addr].value for addr in cells]
        for addr, val in zip(cells, vals):
            number(val, "Trade!"+addr)
        if sheet["C20"].value != 24:
            raise ValueError("Expected 24 hours per day in Trade!C20.")
        return Deal(*vals)
    finally:
        book.close()


def validate_config(c):
    if not c["scenarios"] or len(c["scenarios"]) != len(set(c["scenarios"])):
        raise ValueError("Set a nonempty list of unique dispatch scenarios.")
    for key in ["simulations","seed","outage_start_hour"]:
        number(c[key], key, whole=True, upper=23 if key=="outage_start_hour" else None)
    for key in ["import_right_mw_at_source","import_wheeling_per_delivered_mwh",
                "balancing_premium_per_source_mwh","cover_reservation_usd_kw_month",
                "overhead_usd_month","credit_limit_usd","initial_zmw_per_usd"]:
        number(c[key], key, positive=key=="initial_zmw_per_usd")
    number(c["fixed_zmw_share"],"fixed ZMW share",upper=1)
    number(c["downside_weight"],"downside weight",upper=1)
    if number(c["import_loss"], "import_loss") >= 1:
        raise ValueError("Import losses must be below 100%.")
    if c["primary_type"] not in ("flat","solar") or type(c["block_against_spot_exports"]) is not bool:
        raise ValueError("Set primary_type to flat or solar and the export restriction to true or false.")
    b = c["battery"]
    for k in ["power_mw","capacity_mwh","round_trip_efficiency",
              "wear_usd_per_mwh_out","lease_usd_per_month"]:
        number(b[k], k, upper=1 if k=="round_trip_efficiency" else None,
               positive=k=="round_trip_efficiency")
    if (b["power_mw"]==0) != (b["capacity_mwh"]==0):
        raise ValueError("Set both battery capacities to positive values or both to zero.")
    for name in c["scenarios"]:
        if name not in c["risk"]:
            raise ValueError(f"Add explicit risk assumptions for {name} in market.json.")
        risk = c["risk"][name]
        for k in ["outage_day","route_day","backup_failure_day","supply_shock_day"]:
            number(risk[k], k, upper=1)
        number(risk["regional_price_sigma"], "regional_price_sigma")
    rt = c["risk_terms"]
    for k in ["late_payment_probability","one_invoice_default_probability",
              "loss_given_default","shock_backup_available_fraction"]:
        number(rt[k], k, upper=1)
    number(rt["annual_fx_log_drift"], "annual_fx_log_drift", signed=True)
    number(rt["annual_fx_volatility"], "annual_fx_volatility")
    number(rt["extra_collection_days"], "extra_collection_days", whole=True)
    number(rt["shock_price_multiplier"], "shock_price_multiplier", positive=True)
    if "linked" in c:
        k = c["linked"]
        if k["primary_source"] not in ("coal1","new_coal") or k["backup_price_from"] not in ("hfo","diesel","workbook"):
            raise ValueError("Unknown linked primary source or backup price basis.")
        for q in ["backup_availability","import_dayahead_curtailment","shed_exposure"]:
            number(k[q], q, upper=1)
        if k["primary_availability_override"] is not None:
            number(k["primary_availability_override"], "primary availability", upper=1)
        for q in ["primary_mean_outage_days","backup_mean_outage_days"]:
            if number(k[q], q) < 1:
                raise ValueError(q+" must be at least one day.")
        number(k["reference_tariff_usd_mwh"], "reference tariff", positive=True)
        number(k["customer_discount"], "customer discount", upper=1)
        for q in k.get("import_dayahead_curtailment_by_case", {}).values():
            number(q, "import curtailment", upper=1)
        number(k["solar_purchase_usd_mwh"], "solar price")
        z = k["shared_failure"]
        for q in ["major_per_year","disturbances_per_year"]:
            number(z[q], q, upper=100)
        if number(z["major_mean_days"], "major_mean_days") < 1:
            raise ValueError("major_mean_days must be at least one day.")
        number(z["disturbance_hours"], "disturbance_hours", upper=24)
        number(z["disturbance_start_hour"], "disturbance_start_hour", upper=23, whole=True)
        if any(type(z[q]) is not bool for q in ("backup_on_site","penalty_applies")):
            raise ValueError("Shared failure switches must be true or false.")
        t = k["contract"]
        for q in ["take_or_pay_share","guaranteed_availability","customer_tolerance_share"]:
            number(t[q], q, upper=1)
        for q in ["outage_compensation_usd_mwh","compensation_cap_share"]:
            number(t[q], q)
    return c


def load_config(path=CONFIG):
    return validate_config(json.loads(Path(path).read_text(encoding="utf-8-sig")))
