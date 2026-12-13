"""Run Oblivion with 1% NAV tickets and remaining capital in LQDT."""

import argparse
import itertools
from bisect import bisect_right

from app.config import (
    CURVE_ANOMALY_ZSCORE,
    PRICE_ANOMALY_BY_RATING,
    YIELD_ANOMALY_BY_RATING,
)
from experiments.finmath.core.baseline import write_csv
from experiments.finmath.core.corporate_baseline import read_table
from experiments.finmath.core.half_index_hold import DATA, SOURCE, load_panel
from experiments.finmath.core.risky_baseline import simulate

CAPITAL = 1_000_000
TICKET_FRACTION = 0.01
BASELINE_MIN_ANOMALIES = 2


def anomaly_count(bond):
    if not bond.anomaly_code:
        return 0
    price_threshold = PRICE_ANOMALY_BY_RATING.get(
        bond.rating, PRICE_ANOMALY_BY_RATING["B"]
    )
    yield_threshold = YIELD_ANOMALY_BY_RATING.get(
        bond.rating, YIELD_ANOMALY_BY_RATING["B"]
    )
    return sum(
        (
            bond.calc_primary is not None
            and bond.calc_primary > bond.market_price_rub
            and bond.delta_price is not None
            and bond.delta_price > price_threshold,
            bond.delta_yield is not None and bond.delta_yield > yield_threshold,
            bond.delta_curve_zscore is not None
            and bond.delta_curve_zscore > CURVE_ANOMALY_ZSCORE,
        )
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--bond-cap", type=float, help="Maximum bond weight after a new purchase"
    )
    parser.add_argument(
        "--min-anomalies", type=int, choices=(1, 2, 3), default=BASELINE_MIN_ANOMALIES
    )
    args = parser.parse_args()
    if args.bond_cap is not None and not 0 < args.bond_cap <= 1:
        parser.error("--bond-cap must be in (0, 1]")
    _, _, _, _, _, days, panel, events = load_panel()
    if args.min_anomalies > 1:
        for day in days:
            for bond in panel[day].values():
                if anomaly_count(bond) < args.min_anomalies:
                    bond.anomaly_code = None
    closes = {
        r["date"]: float(r["close"])
        for r in read_table(DATA / "finmath_market_benchmarks/lqdt_nav.csv")
    }
    quote_dates = sorted(closes)
    marks = [closes[quote_dates[bisect_right(quote_dates, day) - 1]] for day in days]
    returns = dict(
        zip(
            days,
            [0, *(last / first - 1 for first, last in itertools.pairwise(marks))],
            strict=True,
        )
    )
    orders = []
    nav, _ = simulate(
        days,
        panel,
        events,
        False,
        cash_fraction=TICKET_FRACTION,
        starting_cash=CAPITAL,
        cash_returns=returns,
        decisions=orders,
        fraction_of_nav=True,
        bond_weight_cap=args.bond_cap,
    )
    for row, mark in zip(nav, marks, strict=True):
        row["vim_only_nav"] = CAPITAL * mark / marks[0]
        row["vim_quote_available"] = row["date"] in closes
    missing_order_days = {r["date"] for r in orders if r["date"] not in closes}
    if missing_order_days:
        raise ValueError(
            f"No LQDT execution price on bond order dates: {sorted(missing_order_days)}"
        )
    suffix = "" if args.bond_cap is None else f"_cap_{args.bond_cap:g}"
    if args.min_anomalies > 1:
        suffix += f"_min_anomalies_{args.min_anomalies}"
    write_csv(SOURCE / f"vim_funded_1pct{suffix}_nav.csv", nav)
    if orders:
        write_csv(SOURCE / f"vim_funded_1pct{suffix}_purchases.csv", orders)
    previous = nav[0]
    for year, row in {r["date"][:4]: r for r in nav}.items():
        print(
            year,
            row["nav"],
            row["nav"] / previous["nav"] - 1,
            row["vim_only_nav"] / previous["vim_only_nav"] - 1,
        )
        previous = row
    print(
        nav[-1],
        len(orders),
        sum(r["coupon_cash"] for r in nav),
        sum(r["principal_cash"] for r in nav),
        min(r["cash"] for r in nav),
    )


if __name__ == "__main__":
    main()
