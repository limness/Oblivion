"""Hold-to-maturity experiment with a dated minimum credit rating for new buys."""
from collections import defaultdict
import json
from pathlib import Path

from app.utils import rating_to_score

from experiments.finmath.core.baseline import metrics, write_csv
from experiments.finmath.core.corporate_baseline import read_table
from experiments.finmath.core.risky_baseline import prepare, simulate

RATINGS = Path("experiments/finmath/core/verified_rating_history.csv")
OUTPUT = Path("data/finmath_rating_floor")


def make_filter():
    history = defaultdict(list)
    for row in read_table(RATINGS):
        history[row["isin"]].append((row["published"], rating_to_score(row["rating"])))
    for entries in history.values():
        entries.sort()

    def eligible(bond):
        score = next((score for published, score in reversed(history[bond.secid])
                      if published < bond.date), None)
        return score is not None and score >= rating_to_score("A")

    return eligible


def main():
    raw = json.loads(Path("data/finmath_corporate_expanded_baseline/source.json").read_text())
    days, panel, events = prepare(raw, Path("data/finmath_risky"))
    eligible = make_filter()
    issuers = {row["isin"]: row["issuer"] for row in read_table(RATINGS.with_name("risky_issuers.csv"))}
    previous = json.loads(Path("data/finmath_hold_to_maturity/metrics.json").read_text())
    summary = {k: previous[k] for k in ("hold_to_maturity", "benchmark", "key_rate")}
    OUTPUT.mkdir(parents=True, exist_ok=True)
    for label, benchmark in (("rated_signals", False), ("rated_equal_weight", True)):
        decisions = []
        rows, losses = simulate(days, panel, events, benchmark, hold_to_maturity=True,
                                credit_filter=eligible, issuers=issuers, decisions=decisions)
        summary[label] = dict(metrics(rows), default_positions=losses,
                              coupon_cash=sum(row["coupon_cash"] for row in rows),
                              principal_cash=sum(row["principal_cash"] for row in rows))
        write_csv(OUTPUT / f"{label}_nav.csv", rows)
        if decisions:
            write_csv(OUTPUT / f"{label}_positions.csv", decisions)
    write_csv(OUTPUT / "annual_returns.csv", [
        {"year": year, **{label: values["calendar_year_returns"][year] for label, values in summary.items()}}
        for year in summary["hold_to_maturity"]["calendar_year_returns"]
    ])
    summary["verified_issues"] = sorted({bond.secid for snapshot in panel.values()
                                         for bond in snapshot.values() if eligible(bond)})
    report = json.dumps(summary, indent=2, sort_keys=True, allow_nan=False)
    (OUTPUT / "metrics.json").write_text(report + "\n")
    print(report)


if __name__ == "__main__":
    main()
