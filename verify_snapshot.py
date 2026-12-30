"""Check the saved results, the interactive report and the national dispatch inputs."""
import csv
import hashlib
import io
import json
import math
import re
from pathlib import Path

from dispatch_cache import hourly_csv, load_bundle

ROOT = Path(__file__).resolve().parent


def load(name):
    return json.loads((ROOT / name).read_text(encoding="utf-8"))


def rows(name):
    with (ROOT / name).open(encoding="utf-8", newline="") as src:
        return list(csv.DictReader(src))


def digest(name):
    raw = (ROOT / name).read_bytes()
    if name.endswith((".csv", ".json", ".py", ".md", ".html", ".txt", ".svg", ".yml")):
        raw = raw.replace(b"\r\n", b"\n")
    return hashlib.sha256(raw).hexdigest()


def check(condition, message):
    if not condition:
        raise ValueError(message)


def close(actual, expected, message, tolerance=0.05):
    check(math.isclose(float(actual), float(expected), rel_tol=1e-8, abs_tol=tolerance), message)


def verify_grid(cases, grid):
    source = digest("zambia_dispatch_fixed.py")
    for version in ("v2", "v4"):
        book = digest(f"zambia_dispatch_inputs_{version}.xlsx")
        names = cases if version == "v4" else load("market_original.json")["scenarios"]
        for case in names:
            name = f"grid_{version}_{case}"
            text = hourly_csv(name, dict(engine=source, inputs=book, case=case))
            check(text is not None, f"Missing or stale grid extract for {name}")
            records = list(csv.DictReader(io.StringIO(text)))
            check(len(records) == len({r["hour"] for r in records}) == 8760, name)
            check(max(abs(float(r["balance"])) for r in records) < 1e-5, name)
            if version == "v4":
                for col in ("imports", "shed"):
                    value = math.fsum(float(r[col]) for r in records) / 1000
                    close(value, grid[case][f"national_{col}_gwh"], name + " " + col, 1e-4)
    print(f"Checked {len(load_bundle())} hourly dispatch extracts.")


def verify_accounts(cases):
    monthly, cash, annual = rows("monthly.csv"), rows("cash.csv"), rows("strategies.csv")
    check(len(annual) == 5 * len(cases), "Missing annual accounts")
    for summary in annual:
        case, mode = summary["scenario"], summary["strategy"]
        label = f"{case} {mode}"
        months = [r for r in monthly if r["scenario"] == case and r["strategy"] == mode]
        ledger = [r for r in cash if r["scenario"] == case and r["strategy"] == mode]
        check(len(months) == len({r["month"] for r in months}) == 12, label)
        check(bool(ledger), label + " missing cash ledger")
        for col in ("target", "delivered", "unserved", "invoice_usd", "cost_usd"):
            close(math.fsum(float(r[col]) for r in months), summary[col], label + " " + col)
        close(float(summary["invoice_usd"]) - float(summary["cost_usd"])
              - float(summary["interest_usd"]), summary["profit_usd"], label + " net profit")
        close(ledger[-1]["closing_cash_usd"], summary["profit_usd"], label + " final cash")
        close(max(float(r["draw_usd"]) for r in ledger), summary["peak_draw_usd"], label + " funding")
    print(f"Reconciled {len(monthly)} settlements with {len(annual)} annual accounts and cash ledgers.")


def main():
    for name, expected in load("snapshot_hashes.json").items():
        check(digest(name) == expected, f"File changed: {name}")
    manifest = load("run.json")
    hashes = manifest["hashes"]
    for name, key in (("market.json", "settings"), ("Zambia_Power_Trade.xlsx", "terms"),
                      ("zambia_dispatch_inputs_v4.xlsx", "grid")):
        check(digest(name) == hashes[key], name)
    extra = load("study_tables.json")["linked"]
    for name in manifest["tables"]:
        check((ROOT / (name + ".csv")).is_file() or name in extra, "Missing " + name)
    cases = manifest["settings"]["scenarios"]
    risk = {r["scenario"]: r for r in rows("risk.csv")}
    grid = {r["scenario"]: r for r in rows("grid_check.csv")}
    check(set(cases) == set(risk) == set(grid), "Inconsistent cases")
    verify_grid(cases, grid)
    verify_accounts(cases)

    html = (ROOT / "report.html").read_text(encoding="utf-8")
    curves = re.findall(r'<script type="application/json">(.*?)</script>', html, re.S)
    check(len(curves) == len(cases), "Missing tariff data")
    offers = rows("customer_structures.csv")
    for case, encoded in zip(cases, curves):
        values = json.loads(encoded)
        check(len(values) == int(risk[case]["paths"]), f"Unexpected path count for {case}")
        check(sorted(values) == values, f"Unsorted tariffs for {case}")
        # Match the empirical break-even rule in risk.summarise.
        close(values[math.ceil(0.95 * len(values)) - 1],
              risk[case]["p95_break_even_usd_mwh"], case + " break-even tariff", 1e-4)
        group = [r for r in offers if r["scenario"] == case]
        check(len(group) == 3 and len({r["sale_usd_mwh"] for r in group}) == 1, case)
        print(f"{case}: checked {len(values):,} tariff thresholds and three offers.")
    print("Saved study verified. Run python run.py for fresh hourly ledgers and simulations.")


if __name__ == "__main__":
    main()
