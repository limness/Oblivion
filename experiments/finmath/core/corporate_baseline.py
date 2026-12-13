"""Run the historical baseline on liquid, fixed-coupon corporate bonds."""
import argparse
from collections import Counter, defaultdict
import csv
import json
from pathlib import Path

from experiments.finmath.core.baseline import run
from experiments.finmath.core.corporate_dataset import START, END

MIN_COVERAGE = 0.95
RATING_PROXY = "BBB"
NUMERIC_COLUMNS = (
    "CLOSE", "NUMTRADES", "ACCINT", "FACEVALUE", "COUPONVALUE",
    "DURATION", "YIELDCLOSE", "VALUE",
)


def read_table(path):
    with path.open(newline="", encoding="utf-8") as file:
        return list(csv.DictReader(file))


def make_source(dataset, rates):
    prices, coupons, principal = defaultdict(list), defaultdict(list), defaultdict(list)
    for row in read_table(dataset / "daily_prices.csv"):
        for key in NUMERIC_COLUMNS:
            row[key] = float(row[key]) if row[key] else None
        prices[row["isin"]].append(row)
    for row in read_table(dataset / "cashflows.csv"):
        isin, day = row["isin"], row["payment_date"]
        if row["event"] == "amortizations":
            principal[isin].append(day)
        elif row["event"] == "coupons":
            coupons[isin].append(dict(coupondate=day, value_rub=float(row["amount_rub"])
                                      if row["amount_rub"] else None))

    coverage = read_table(dataset / "coverage.csv")
    calendar = {row["TRADEDATE"] for history in prices.values() for row in history}
    if not calendar:
        raise ValueError("Corporate dataset has no valid trade dates")
    selected, selected_coupons, frequencies, excluded = {}, {}, {}, {}
    for isin in (row["isin"] for row in coverage):
        history = prices[isin]
        window = [row for row in coupons[isin] if START <= row["coupondate"] <= END]
        counts = Counter(row["coupondate"][:4] for row in window)
        if len(history) / len(calendar) < MIN_COVERAGE:
            excluded[isin] = "insufficient daily coverage"
        elif not principal[isin] or len(principal[isin]) != 1 or principal[isin][0] <= END:
            excluded[isin] = "non-bullet or principal payments in sample"
        elif len({row["COUPONVALUE"] for row in history}) != 1:
            excluded[isin] = "coupon amount varies in sample"
        elif (len(counts) != 3 or len(set(counts.values())) != 1
              or any(row["value_rub"] is None for row in window)):
            excluded[isin] = "incomplete or irregular coupon schedule"
        else:
            selected[isin] = history
            selected_coupons[isin] = window
            frequencies[isin] = counts["2023"]
    if not selected:
        raise ValueError("No corporate issues passed the baseline filters")
    return dict(start=START, end=END, prices=selected, coupons=selected_coupons, rates=rates,
                rating_proxy=RATING_PROXY, coupon_frequencies=frequencies,
                selection=dict(min_coverage=MIN_COVERAGE, dataset_dates=len(calendar),
                               excluded=excluded))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=Path("data/finmath_corporate"))
    parser.add_argument("--rates-source", type=Path, default=Path("data/finmath_baseline/source.json"),
                        help="Saved historical CBR key rate snapshot")
    parser.add_argument("--output", type=Path, default=Path("data/finmath_corporate_baseline"))
    parser.add_argument("--min-basket-size", type=int, choices=(3, 5), default=3)
    args = parser.parse_args()
    rates = json.loads(args.rates_source.read_text(encoding="utf-8"))["rates"]
    raw = make_source(args.dataset, rates)
    raw["min_basket_size"] = args.min_basket_size
    run(raw, args.output, fee_bps=10)


if __name__ == "__main__":
    main()
