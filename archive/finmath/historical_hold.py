"""Continuous corporate hold-to-maturity backtest and matched benchmark summary."""
import json
from pathlib import Path

from experiments.finmath.core.baseline import key_rate_portfolio, metrics, write_csv
from experiments.finmath.core.corporate_baseline import read_table
from experiments.finmath.core.risky_baseline import prepare, simulate

DATA = Path("data")
OUTPUT = DATA / "finmath_historical_hold"


def load_history():
    early = json.loads((DATA / "finmath_market_2018_2022/source.json").read_text())
    later = json.loads((DATA / "finmath_corporate_expanded_baseline/source.json").read_text())
    rates = {**early["rates"], **later["rates"]}
    recent = DATA / "finmath_market_benchmarks"
    closes = {
        index: {row["TRADEDATE"]: row["CLOSE"] for row in early[index]}
        for index in ("RUCBITR", "RUCBTRNS")
    }
    closes["LQDT"] = {
        row["TRADEDATE"]: row["CLOSE"] / (1000 if row["TRADEDATE"] < "2020-03-23" else 1)
        for ticker in ("VTBM", "VIMM", "LQDT") for row in early[ticker]
    }
    for label in ("LQDT", "RUCBTRNS"):
        closes[label].update({
            row["date"]: float(row["close"])
            for row in read_table(recent / f"{label.lower()}_nav.csv")
            if row["date"] >= "2023-01-01"
        })
    days = sorted({day for day in closes["RUCBITR"] if day >= "2017-12-29"}
                  | {day for day in closes["RUCBTRNS"] if day >= "2023-01-01"})
    days, panel, events = prepare({"rates": rates, "rating_proxy": "BBB"},
                                  DATA / "finmath_historical_source", calendar=days,
                                  earlier_quotes=DATA / "finmath_historical_eqob/daily_prices.csv")
    return days, panel, events, rates, closes


def main():
    days, panel, events, rates, closes = load_history()
    strategy, strategy_defaults = simulate(days, panel, events, False, hold_to_maturity=True)
    benchmark, benchmark_defaults = simulate(days, panel, events, True)
    rate_rows = key_rate_portfolio(days, rates)
    series = {"oblivion_hold": strategy, "equal_weight": benchmark, "key_rate": rate_rows}
    for label, rows in series.items():
        closes[label] = {row["date"]: row["nav"] for row in rows}
    year_ends = {day[:4]: day for day in days}
    years = list(year_ends)
    boundaries = [(year, year_ends[prior], year_ends[year]) for prior, year in zip(years, years[1:])]
    boundaries.extend([
        ("2018–2022", days[0], year_ends["2022"]),
        ("2022–2024", year_ends["2021"], days[-1]),
        ("2018–2024", days[0], days[-1]),
        ("Common fund period", "2020-01-20", days[-1]),
    ])
    summary = []
    for label, start, end in boundaries:
        row = dict(period=label, start=start, end=end)
        for name, levels in closes.items():
            entry = "2020-01-20" if name == "LQDT" and label == "2020" else start
            row[name] = levels[end] / levels[entry] - 1 if entry in levels and end in levels else None
        summary.append(row)

    OUTPUT.mkdir(parents=True, exist_ok=True)
    write_csv(OUTPUT / "summary.csv", summary)
    for label, rows in series.items():
        write_csv(OUTPUT / f"{label}_nav.csv", rows)
    daily = [dict(date=day, eligible=sum(b.liquid for b in snap.values()),
                  basket_issues=sum(b.basket_size >= 5 for b in snap.values()),
                  signals=sum(bool(b.anomaly_code) for b in snap.values())) for day, snap in panel.items()]
    write_csv(OUTPUT / "universe.csv", daily)
    report = {
        "start": days[0], "end": days[-1], "dates": len(days),
        "eligible_issues": sorted({b.secid for snap in panel.values() for b in snap.values() if b.liquid}),
        "basket_dates": sum(row["basket_issues"] > 0 for row in daily),
        "oblivion_hold": dict(metrics(strategy), default_positions=strategy_defaults,
                               coupon_cash=sum(row["coupon_cash"] for row in strategy),
                               principal_cash=sum(row["principal_cash"] for row in strategy)),
        "equal_weight": dict(metrics(benchmark), default_positions=benchmark_defaults),
    }
    (OUTPUT / "metrics.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")


if __name__ == "__main__":
    main()
