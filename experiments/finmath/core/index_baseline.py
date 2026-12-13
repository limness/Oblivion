"""Compare hold-to-maturity Oblivion signals with corporate total-return indices."""
import argparse
from bisect import bisect_left
from collections import defaultdict
from datetime import date
import json
from math import sqrt
from pathlib import Path
from statistics import mean, median, stdev

import pyarrow as pa
import pyarrow.parquet as pq
import requests
from scipy import stats

from app.services.valuation import compute_all_valuations, compute_discount_rate
from app.utils import rating_to_group, rating_to_score

from experiments.finmath.core.baseline import key_rate_portfolio, signal, write_csv
from experiments.finmath.core.corporate_baseline import read_table
from experiments.finmath.core.market_benchmarks import INDEX, closes
from experiments.finmath.core.risky_baseline import MIN_BASKET, prepare, simulate

DATA = Path("data")
RATING_FILES = tuple(Path(__file__).with_name(name) for name in (
    "verified_rating_history.csv", "portfolio_rating_updates.csv",
))
INDEX_BY_SEGMENT = {
    "BBB": "RUCBTRBBBNS", "BB": "RUCBITRBB", "B": "RUCBITRB",
}
SHORT_INDEX = {"BBB": "RUCBITRBBB3Y", "BB": "RUCBITRBB3Y"}
MIN_MONTHS = 6
TICKET = 1_000


def index_history(session, ticker, first, last, output, cached):
    path = output / f"{ticker}.parquet"
    if cached:
        rows = pq.read_table(path).to_pylist()
    else:
        rows = sorted(closes(session, f"{INDEX}{ticker}.json", first, last),
                      key=lambda row: row["TRADEDATE"])
        if not rows:
            raise ValueError(f"No MOEX ISS data for {ticker} in the requested period")
        pq.write_table(pa.Table.from_pylist(rows), path)
    levels = {row["TRADEDATE"]: row["CLOSE"] for row in rows
              if first <= row["TRADEDATE"] <= last}
    if not levels:
        raise ValueError(f"No {ticker} closing levels in {first}–{last}")
    if len({row["TRADEDATE"] for row in rows}) != len(rows):
        raise ValueError(f"Duplicate closing dates for {ticker}")
    return levels


def monthly_comparison(nav, index_levels, weights):
    ends = {}
    for row in nav:
        ends[row["date"][:7]] = row
    rows = []
    for previous, current in zip(list(ends.values()), list(ends.values())[1:]):
        first, last = previous["date"], current["date"]
        if any(first not in levels or last not in levels for levels in index_levels.values()):
            continue
        portfolio = current["twr_nav"] / previous["twr_nav"] - 1
        benchmark = sum(weights[seg] * (levels[last] / levels[first] - 1)
                        for seg, levels in index_levels.items())
        rows.append(dict(month=last[:7], start=first, end=last, portfolio_return=portfolio,
                         benchmark_return=benchmark, excess_return=portfolio - benchmark))
    return rows


def annual_comparison(nav, index_levels, benchmark_tickers, rates, market_dir, treatment_nav=None):
    days = [row["date"] for row in nav]
    series = {"oblivion_twr": {row["date"]: row["twr_nav"] for row in nav}}
    if treatment_nav is not None:
        series["treatment_twr"] = {row["date"]: row["twr_nav"] for row in treatment_nav}
    series.update({ticker: index_levels[segment] for segment, ticker in benchmark_tickers.items()})
    for ticker in ("RUCBTRNS", "LQDT"):
        path = market_dir / f"{ticker.lower()}_nav.csv"
        series[ticker] = {row["date"]: float(row["close"]) for row in read_table(path)} if path.exists() else {}
    series["key_rate"] = {row["date"]: row["nav"] for row in key_rate_portfolio(days, rates)}
    year_ends = {day[:4]: day for day in days}
    boundaries = []
    first = start = days[0]
    for year, end in year_ends.items():
        boundaries.append((year, start, end))
        start = end
    boundaries.append(("total", first, days[-1]))
    return [
        {"period": period, "start": start, "end": end,
         **{label: values[end] / values[start] - 1 if start in values and end in values else None
            for label, values in series.items()}}
        for period, start, end in boundaries
    ]


def compute_ir(rows):
    excess = [row["excess_return"] for row in rows]
    if len(excess) < MIN_MONTHS:
        return dict(n_months=len(excess), status="insufficient_overlap")
    avg, te = mean(excess), stdev(excess)
    t_stat = avg * sqrt(len(excess)) / te if te else None
    return dict(n_months=len(excess), first_month=rows[0]["month"], last_month=rows[-1]["month"],
                mean_excess_monthly=avg, te_monthly=te, te_annual=te * sqrt(12),
                ir_monthly=avg / te if te else None, ir_annual=avg / te * sqrt(12) if te else None,
                t_stat=t_stat, p_value=float(2 * stats.t.sf(abs(t_stat), len(excess) - 1)) if te else None,
                status="ok" if te else "zero_tracking_error")


def rating_history(*paths):
    history = defaultdict(dict)
    for path in paths:
        for row in read_table(path):
            if row.get("scope", "issue") != "issue":
                continue
            day = date.fromisoformat(row["published"]).isoformat()
            rating = row["rating"] or None
            if rating is not None and rating_to_score(rating) is None:
                raise ValueError(f"Unknown normalized rating: {rating}")
            entries = history[row["isin"]]
            if day in entries and entries[day] != rating:
                raise ValueError(f"Conflicting issue ratings for {row['isin']} on {day}")
            entries[day] = rating
    return {isin: (sorted(entries), entries) for isin, entries in history.items()}


def apply_ratings(panel, raw, dataset, history):
    quotes = {(isin, row["TRADEDATE"]): (row["COUPONVALUE"], raw["coupon_frequencies"][isin])
              for isin, rows in raw["prices"].items() for row in rows}
    schedule = defaultdict(set)
    for row in read_table(dataset / "cashflows.csv"):
        if row["event"] == "coupons":
            schedule[row["isin"]].add(date.fromisoformat(row["payment_date"]))
    frequencies = {}
    for isin, dates in schedule.items():
        ordered = sorted(dates)
        if len(ordered) > 1:
            frequencies[isin] = round(365.25 / median((b - a).days for a, b in zip(ordered, ordered[1:])))
    for row in read_table(dataset / "daily_prices.csv"):
        if row["isin"] in frequencies:
            quotes[row["isin"], row["TRADEDATE"]] = (row["COUPONVALUE"], frequencies[row["isin"]])
    for day, snapshot in panel.items():
        for bond in snapshot.values():
            dates, entries = history.get(bond.secid, ([], {}))
            index = bisect_left(dates, day) - 1
            bond.rating = entries[dates[index]] if index >= 0 else None
            bond.rating_group = rating_to_group(bond.rating)
            bond.anomaly_code = None
            if bond.rating is None:
                continue
            coupon, frequency = quotes[bond.secid, day]
            bond.coupon_frequency = frequency
            bond.coupon_annual = float(coupon or 0) * frequency
            discount, _ = compute_discount_rate(bond.key_rate, bond.rating)
            bond.calc_primary = compute_all_valuations(bond.coupon_annual, bond.nominal_rub,
                                                         bond.years_to_maturity, frequency,
                                                         discount)["calc_primary"]


def configure_signals(panel, segments, minimum, maximum, treatment=None):
    for snapshot in panel.values():
        members = []
        for bond in snapshot.values():
            bond.anomaly_code = bond.delta_yield = bond.delta_curve = bond.delta_curve_zscore = None
            bond.basket_size = 0
            duration = bond.duration_years
            bond.benchmark_eligible = (bond.liquid and bond.rating_group in segments
                                       and duration is not None and minimum <= duration <= maximum)
            if bond.benchmark_eligible:
                members.append(bond)
        if treatment is None:
            signal(members, MIN_BASKET)
        else:
            for bond in members:
                if (bond.date, bond.secid) in treatment:
                    bond.anomaly_code = "treatment"


def portfolio(days, panel, events, *, marked_positions=None):
    purchases, concentrations = [], []
    nav, losses = simulate(days, panel, events, False, decisions=purchases, fixed_buy_rub=TICKET,
                           concentrations=concentrations, marked_positions=marked_positions)
    twr_nav, contributed = 1.0, 0.0
    for row in nav:
        deposit = row["contribution"]
        if deposit and not contributed:
            twr_nav *= row["nav"] / deposit
        else:
            twr_nav *= 1 + row["daily_return"]
        contributed += deposit
        row.update(twr_nav=twr_nav, cumulative_contribution=contributed)
    return nav, losses, purchases, max(concentrations, default=0.0)


def decide(baseline, treatment, largest_segment_weight):
    if baseline["ir_annual"] is None or treatment["ir_annual"] is None:
        return "insufficient_statistics"
    if (treatment["ir_annual"] <= baseline["ir_annual"] or treatment["p_value"] >= 0.05
            or treatment["te_annual"] > 2 * baseline["te_annual"]):
        return "rejected"
    return "review_concentration" if largest_segment_weight > 0.50 else "accepted"


def main(session=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DATA / "finmath_corporate_expanded_baseline/source.json")
    parser.add_argument("--dataset", type=Path, default=DATA / "finmath_risky")
    parser.add_argument("--output", type=Path, default=DATA / "finmath_index_baseline")
    parser.add_argument("--segment", choices=INDEX_BY_SEGMENT, default="BBB")
    parser.add_argument("--short-duration", action="store_true", help="Use a matching 1–3 year index")
    parser.add_argument("--ratings", type=Path, help="CSV: isin,published,rating; empty rating means withdrawn")
    parser.add_argument("--proxy-rating", action="store_true", help="Explicitly replay the old proxy scenario")
    parser.add_argument("--weights", help="JSON fixed benchmark weights by segment")
    parser.add_argument("--treatment", type=Path, help="CSV of positive treatment signals: date,secid")
    parser.add_argument("--market-dir", type=Path, default=DATA / "finmath_market_benchmarks")
    parser.add_argument("--cached", action="store_true", help="Replay downloaded index Parquet files")
    args = parser.parse_args()
    weights = json.loads(args.weights) if args.weights else {args.segment: 1.0}
    mapping = SHORT_INDEX if args.short_duration else INDEX_BY_SEGMENT
    if (not weights or any(k not in mapping or not 0 < w <= 1 for k, w in weights.items())
            or abs(sum(weights.values()) - 1) > 1e-9 or (args.weights and args.proxy_rating)):
        parser.error("Choose compatible segments and positive weights summing to one; composite requires actual ratings")
    raw = json.loads(args.source.read_text(encoding="utf-8"))
    days, panel, events = prepare(raw, args.dataset, rating_proxy=args.segment)
    rating_files = (args.ratings,) if args.ratings else RATING_FILES
    if not args.proxy_rating:
        apply_ratings(panel, raw, args.dataset, rating_history(*rating_files))
    configure_signals(panel, weights, 1, 3 if args.short_duration else float("inf"))
    nav, losses, positions, concentration = portfolio(days, panel, events)
    args.output.mkdir(parents=True, exist_ok=True)
    index_dir = args.output / "indices"
    index_dir.mkdir(exist_ok=True)
    with session or requests.Session() as client:
        levels = {seg: index_history(client, mapping[seg], days[0], days[-1], index_dir, args.cached)
                  for seg in weights}
    rows = monthly_comparison(nav, levels, weights)
    write_csv(args.output / "baseline_nav.csv", nav)
    if positions:
        write_csv(args.output / "baseline_positions.csv", positions)
    if rows:
        write_csv(args.output / "baseline_monthly.csv", rows)
    report = dict(benchmark={seg: dict(ticker=mapping[seg], weight=weights[seg],
                                      first_date=min(levels[seg]), last_date=max(levels[seg])) for seg in weights},
                  rating_source=("uniform proxy " + args.segment if args.proxy_rating
                                 else [str(path) for path in rating_files]),
                  duration_range_years=[1, 3 if args.short_duration else None], baseline=compute_ir(rows),
                  largest_segment_weight=concentration, default_positions=losses,
                  portfolio_start=days[0], portfolio_end=days[-1],
                  execution="next close after a new anomaly; hold to redemption or default",
                  order_notional_rub=TICKET, purchases=len(positions),
                  portfolio_total_return=nav[-1]["twr_nav"] - 1, final_nav_rub=nav[-1]["nav"],
                  contributed_rub=nav[-1]["cumulative_contribution"],
                  coupons_rub=sum(row["coupon_cash"] for row in nav))
    new_nav = None
    if args.treatment:
        treatment_signals = {(row["date"], row["secid"]) for row in read_table(args.treatment)}
        configure_signals(panel, weights, 1, 3 if args.short_duration else float("inf"), treatment_signals)
        new_nav, _, new_positions, largest = portfolio(days, panel, events)
        new_rows = monthly_comparison(new_nav, levels, weights)
        write_csv(args.output / "treatment_nav.csv", new_nav)
        if new_positions:
            write_csv(args.output / "treatment_positions.csv", new_positions)
        if new_rows:
            write_csv(args.output / "treatment_monthly.csv", new_rows)
        old_metrics, new_metrics = report["baseline"], compute_ir(new_rows)
        report["treatment"] = new_metrics
        report["treatment_largest_segment_weight"] = largest
        report["decision"] = (decide(old_metrics, new_metrics, largest)
                              if old_metrics["status"] == new_metrics["status"] == "ok"
                              else "insufficient_statistics")
    write_csv(args.output / "annual_returns.csv", annual_comparison(
        nav, levels, {segment: mapping[segment] for segment in weights},
        raw["rates"], args.market_dir, treatment_nav=new_nav,
    ))
    write_csv(args.output / "comparison.csv", [
        {"variant": name, **report[name]} for name in ("baseline", "treatment") if name in report
    ])
    content = json.dumps(report, indent=2, allow_nan=False)
    (args.output / "metrics.json").write_text(content + "\n", encoding="utf-8")
    print(content)


if __name__ == "__main__":
    main()
