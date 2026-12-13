"""Test Oblivion on the top-weight half of each historical A/AA/AAA index."""
from collections import Counter, defaultdict
from datetime import date
import json
from pathlib import Path

import pyarrow.parquet as pq

from experiments.finmath.core.baseline import key_rate_portfolio, write_csv
from experiments.finmath.core.corporate_baseline import read_table
from experiments.finmath.core.index_baseline import (MIN_BASKET, RATING_FILES, apply_ratings, compute_ir, configure_signals,
                             monthly_comparison, portfolio, rating_history)
from experiments.finmath.core.portfolio_index_mix import INDEXES, annual, weights
from experiments.finmath.core.risky_baseline import DEFAULTS, prepare

DATA = Path("data")
SOURCE = DATA / "finmath_half_indices"
GROUPS = {label: INDEXES[label] for label in ("AAA", "AA", "A")}


def usable_issues(dataset, start, end):
    prices = defaultdict(list)
    for row in read_table(dataset / "daily_prices.csv"):
        prices[row["isin"]].append(row)
    events = defaultdict(list)
    for row in read_table(dataset / "cashflows.csv"):
        events[row["isin"]].append(row)
    excluded = {}
    for isin, rows in prices.items():
        maturity = rows[-1]["MATDATE"]
        principal = [r["payment_date"] for r in events[isin] if r["event"] == "amortizations"]
        cutoff = DEFAULTS.get(isin, ("9999", ""))[0]
        coupons = {r["payment_date"] for r in events[isin] if r["event"] == "coupons"}
        if len(coupons) < 2:
            excluded[isin] = "missing coupon schedule"
        elif not principal or (maturity <= end and isin not in DEFAULTS and max(principal) != maturity):
            excluded[isin] = "redemption not reconciled"
        elif any(not r["amount_rub"] for r in events[isin] if start < r["payment_date"] <= end
                 and r["payment_date"] < cutoff):
            excluded[isin] = "missing cash flow amount within the run"
    return prices, excluded


def load_panel():
    raw = json.loads((DATA / "finmath_corporate_expanded_baseline/source.json").read_text())
    market = DATA / "finmath_market_benchmarks"
    dates = [r["date"] for r in read_table(market / "rucbtrns_nav.csv")]
    selection = read_table(SOURCE / "selection.csv")
    chosen = defaultdict(set)
    for row in selection:
        if date.fromisoformat(row["selection_date"]) >= date(int(row["year"]), 1, 1):
            raise ValueError(f"Selection was not available at the start of {row['year']}")
        chosen[row["year"]].add(row["isin"])
    quoted, excluded = usable_issues(SOURCE, dates[0], dates[-1])
    history = rating_history(*RATING_FILES, SOURCE / "acra_issue_ratings.csv")
    days, panel, events = prepare(raw, SOURCE, excluded=frozenset(excluded), calendar=dates)
    apply_ratings(panel, raw, SOURCE, history)
    for day, snapshot in panel.items():
        for bond in snapshot.values():
            if bond.secid not in chosen[day[:4]]:
                bond.liquid = False
    configure_signals(panel, GROUPS, 1, float("inf"))
    return raw, chosen, quoted, excluded, history, days, panel, events


def main():
    raw, chosen, quoted, excluded, history, days, panel, events = load_panel()
    market = DATA / "finmath_market_benchmarks"
    marked = {}
    nav, losses, entries, _ = portfolio(days, panel, events, marked_positions=marked)
    directory = DATA / "finmath_index_baseline/indices"
    series = {ticker: {row["TRADEDATE"]: row["CLOSE"]
                       for row in pq.read_table(directory / f"{ticker}.parquet").to_pylist()}
              for ticker in INDEXES.values()}
    for ticker in ("RUCBTRNS", "LQDT"):
        series[ticker] = {r["date"]: float(r["close"])
                          for r in read_table(market / f"{ticker.lower()}_nav.csv")}
    series["key_rate"] = {r["date"]: r["nav"] for r in key_rate_portfolio(days, raw["rates"])}
    series["oblivion"] = {r["date"]: r["twr_nav"] for r in nav}
    series["portfolio_mix"] = {days[0]: 1.0}
    allocation = [weights(r["date"], marked[r["date"]], r["nav"], history) for r in nav]
    first_bb_close = min(series[INDEXES["BB_B"]])
    for first, last, w in zip(days[:-1], days[1:], allocation[:-1], strict=True):
        changes = 0.0
        for group, ticker in (*INDEXES.items(), ("unmapped", "RUCBTRNS")):
            if w[group]:
                levels = series["RUCBTRNS"] if group == "BB_B" and first < first_bb_close else series[ticker]
                changes += w[group] * (levels[last] / levels[first] - 1)
        series["portfolio_mix"][last] = series["portfolio_mix"][first] * (1 + changes)
    score = compute_ir(monthly_comparison(nav, {"mix": series["portfolio_mix"]}, {"mix": 1.0}))
    tested_by_year = {year: set() for year in chosen}
    dates_with_baskets = 0
    for day, snapshot in panel.items():
        members = {b.secid for b in snapshot.values() if b.basket_size >= MIN_BASKET}
        tested_by_year[day[:4]].update(members)
        dates_with_baskets += bool(members)
    tested = set.union(*tested_by_year.values())
    eligible = {b.secid for snap in panel.values() for b in snap.values() if b.benchmark_eligible}
    counts = dict(selected_unique=len(set.union(*chosen.values())), with_quotes=len(quoted),
                  with_published_issue_rating=len(set.union(*chosen.values()) & history.keys()),
                  eligible_unique=len(eligible), tested_in_working_basket_unique=len(tested),
                  tested_unique_by_year={year: len(members) for year, members in tested_by_year.items()},
                  issues_bought=len({row["isin"] for row in entries}), purchases=len(entries),
                  purchases_by_year=dict(Counter(row["date"][:4] for row in entries)),
                  dates_with_baskets=dates_with_baskets)
    write_csv(SOURCE / "annual_returns.csv", annual(nav, series))
    if entries:
        write_csv(SOURCE / "purchases.csv", entries)
    else:
        (SOURCE / "purchases.csv").write_text("date,signal_date,isin,notional_rub,fee_rub\n")
    write_csv(SOURCE / "nav.csv", nav)
    report = dict(counts=counts, excluded=excluded, metrics=score, default_positions=losses,
                  contributed_rub=nav[-1]["cumulative_contribution"], final_nav_rub=nav[-1]["nav"],
                  coupons_rub=sum(r["coupon_cash"] for r in nav), tested_isins=sorted(tested))
    (SOURCE / "metrics.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    print(json.dumps(counts, indent=2))


if __name__ == "__main__":
    main()
