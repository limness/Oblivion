"""Compare ex-ante yield screening and issuer position limits on the stress sample."""
import argparse
from hashlib import sha256
import json
from pathlib import Path

from experiments.finmath.core.baseline import key_rate_portfolio, metrics, write_csv
from experiments.finmath.core.corporate_baseline import read_table
from experiments.finmath.core.risky_baseline import prepare, simulate

MAX_SPREAD_PP = 5.0
ISSUER_CAP = 0.10
ISSUERS = Path(__file__).with_name("risky_issuers.csv")


def credit_filter(bond):
    """Exclude missing YTM and YTM more than 5 pp above the observed CBR rate."""
    return bond.ytm_percent is not None and 0 < bond.ytm_percent <= bond.key_rate * 100 + MAX_SPREAD_PP


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("data/finmath_corporate_expanded_baseline/source.json"))
    parser.add_argument("--dataset", type=Path, default=Path("data/finmath_risky"))
    parser.add_argument("--output", type=Path, default=Path("data/finmath_risk_controls"))
    parser.add_argument("--exclude-isin", action="append", default=[], help="Remove a bond before forming baskets")
    parser.add_argument("--rating-proxy", choices=("BBB", "B"), default="BBB")
    args = parser.parse_args()
    raw = json.loads(args.source.read_text(encoding="utf-8"))
    days, panel, events = prepare(raw, args.dataset, excluded=frozenset(args.exclude_isin),
                                  rating_proxy=args.rating_proxy)
    issuers = {row["isin"]: row["issuer"] for row in read_table(ISSUERS)}
    summary = {}
    signal_counts = {year: sum(bool(bond.anomaly_code) for day, snapshot in panel.items()
                               if day.startswith(year) for bond in snapshot.values())
                     for year in sorted({day[:4] for day in days})}
    args.output.mkdir(parents=True, exist_ok=True)
    for label, credit, cap in (
        ("baseline", None, None),
        ("credit_filter", credit_filter, None),
        ("issuer_cap", None, ISSUER_CAP),
        ("both", credit_filter, ISSUER_CAP),
        ("benchmark", None, None),
    ):
        decisions = []
        rows, losses = simulate(days, panel, events, label == "benchmark", credit_filter=credit,
                                issuer_cap=cap, issuers=issuers, decisions=decisions)
        summary[label] = dict(**metrics(rows), default_positions=losses,
                              default_loss=sum(row["loss"] for row in losses),
                              coupon_cash=sum(row["coupon_cash"] for row in rows))
        write_csv(args.output / f"{label}_nav.csv", rows)
        if decisions:
            write_csv(args.output / f"{label}_positions.csv", decisions)
    rate_rows = key_rate_portfolio(days, raw["rates"])
    summary["key_rate"] = metrics(rate_rows)
    write_csv(args.output / "key_rate_nav.csv", rate_rows)
    write_csv(args.output / "annual_returns.csv", [
        {"year": year, **{label: values["calendar_year_returns"][year] for label, values in summary.items()}}
        for year in summary["baseline"]["calendar_year_returns"]
    ])
    summary["signals_by_year"] = signal_counts
    summary["config"] = dict(max_spread_pp=MAX_SPREAD_PP, issuer_cap=ISSUER_CAP,
                             excluded_isins=sorted(set(args.exclude_isin)), rating_proxy=args.rating_proxy,
                             spread_reference="prior close yield minus prior CBR key rate")
    input_files = (args.source, ISSUERS, args.dataset / "daily_prices.csv", args.dataset / "cashflows.csv")
    summary["input_sha256"] = {path.name: sha256(path.read_bytes()).hexdigest() for path in input_files}
    report = json.dumps(summary, indent=2, sort_keys=True, allow_nan=False)
    (args.output / "metrics.json").write_text(report + "\n", encoding="utf-8")
    print(report)


if __name__ == "__main__":
    main()
