"""Run Oblivion with published issue ratings and a composition-matched benchmark."""
from bisect import bisect_left
from collections import defaultdict
import json
from pathlib import Path
from statistics import mean

import pyarrow.parquet as pq

from app.utils import rating_to_group
from experiments.finmath.core.baseline import key_rate_portfolio, write_csv
from experiments.finmath.core.corporate_baseline import read_table
from experiments.finmath.core.index_baseline import (RATING_FILES, apply_ratings, configure_signals, compute_ir,
                             monthly_comparison, portfolio, rating_history)
from experiments.finmath.core.risky_baseline import prepare

DATA = Path("data")
OUTPUT = DATA / "finmath_portfolio_actual_ratings"
INDEXES = {"AAA": "RUCBTRAAANS", "AA": "RUCBTRAANS", "A": "RUCBTRANS", "BBB": "RUCBTRBBBNS", "BB_B": "RUCBTRB2B3B"}
BROAD = "RUCBTRNS"


def rating_at(day, isin, history):
    dates, actions = history.get(isin, ([], {}))
    index = bisect_left(dates, day) - 1
    return actions[dates[index]] if index >= 0 else None


def weights(day, positions, nav, history):
    result = dict.fromkeys((*INDEXES, "unmapped", "cash"), 0.0)
    if not nav:
        result["cash"] = 1.0
        return result
    for isin, mark in positions.items():
        group = rating_to_group(rating_at(day, isin, history))
        sleeve = "BB_B" if group in {"BB", "B"} else group
        result[sleeve if sleeve in INDEXES else "unmapped"] += mark / nav
    result["cash"] = max(0.0, 1 - sum(result.values()))
    return result


def annual(daily, series):
    boundaries = {row["date"][:4]: row["date"] for row in daily}
    first = start = daily[0]["date"]
    report = []
    for period, end in [*boundaries.items(), ("total", daily[-1]["date"])]:
        if period == "total":
            start = first
        values = {label: levels[end] / levels[start] - 1 if start in levels and end in levels else None
                  for label, levels in series.items()}
        report.append(dict(period=period, start=start, end=end, **values))
        start = end
    return report


def main():
    raw = json.loads((DATA / "finmath_corporate_expanded_baseline/source.json").read_text())
    dataset = DATA / "finmath_risky"
    days, panel, events = prepare(raw, dataset)
    history = rating_history(*RATING_FILES)
    apply_ratings(panel, raw, dataset, history)
    configure_signals(panel, set(INDEXES) | {"BB", "B"}, 1, float("inf"))
    positions = {}
    nav, _, purchases, _ = portfolio(days, panel, events, marked_positions=positions)
    directory = DATA / "finmath_index_baseline/indices"
    series = {ticker: {row["TRADEDATE"]: row["CLOSE"]
                       for row in pq.read_table(directory / f"{ticker}.parquet").to_pylist()}
              for ticker in INDEXES.values()}
    market = DATA / "finmath_market_benchmarks"
    for ticker in (BROAD, "LQDT"):
        series[ticker] = {row["date"]: float(row["close"])
                          for row in read_table(market / f"{ticker.lower()}_nav.csv")}
    series["key_rate"] = {row["date"]: row["nav"] for row in key_rate_portfolio(days, raw["rates"])}
    series["oblivion"] = {row["date"]: row["twr_nav"] for row in nav}
    series["portfolio_mix"] = {days[0]: 1.0}
    allocation = [dict(date=row["date"], **weights(row["date"], positions[row["date"]], row["nav"], history))
                  for row in nav]
    for prior, current in zip(allocation, allocation[1:]):
        first, last = prior["date"], current["date"]
        portfolio_return = 0.0
        for group, ticker in (*INDEXES.items(), ("unmapped", BROAD)):
            levels = series[ticker]
            if prior[group]:
                if group == "BB_B" and first < min(levels):
                    levels = series[BROAD]
                if first not in levels or last not in levels:
                    raise ValueError(f"Missing comparison close for {ticker}: {first} or {last}")
                portfolio_return += prior[group] * (levels[last] / levels[first] - 1)
        # Match the strategy's cash sleeve, which earns 0%. The key rate is a separate alternative.
        series["portfolio_mix"][last] = series["portfolio_mix"][first] * (1 + portfolio_return)
    monthly = monthly_comparison(nav, {"mix": series["portfolio_mix"]}, {"mix": 1.0})
    invested = [row for row in allocation if row["cash"] < 1 - 1e-8]
    averages = {group: mean(row[group] for row in invested) if invested else None
                for group in (*INDEXES, "unmapped", "cash")}
    OUTPUT.mkdir(parents=True, exist_ok=True)
    daily = [dict(date=day, oblivion=series["oblivion"][day], mix=series["portfolio_mix"][day]) for day in days]
    write_csv(OUTPUT / "annual_returns.csv", annual(daily, series))
    write_csv(OUTPUT / "daily_weights.csv", allocation)
    write_csv(OUTPUT / "monthly_comparison.csv", monthly)
    if purchases:
        write_csv(OUTPUT / "purchases.csv", purchases)
    unrated = defaultdict(float)
    for row in nav:
        if row["nav"]:
            for isin, value in positions[row["date"]].items():
                if rating_at(row["date"], isin, history) is None:
                    unrated[isin] += value / row["nav"] / len(invested)
    report = dict(purchases=len(purchases), signal_dates=sum(
                      any(b.anomaly_code for b in snap.values()) for snap in panel.values()),
                  verified_available_issues=sorted({
                      b.secid for snap in panel.values() for b in snap.values()
                      if b.benchmark_eligible
                  }), average_unrated_weights=dict(sorted(
                      unrated.items(), key=lambda item: -item[1])), average_weights_after_first_investment=averages,
                  closing_weights=allocation[-1], **compute_ir(monthly))
    (OUTPUT / "metrics.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
