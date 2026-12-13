"""Add two MOEX benchmarks to the existing rating-floor comparison."""
from pathlib import Path

import requests

from experiments.finmath.core.baseline import calendar_year_returns, write_csv
from experiments.finmath.core.corporate_baseline import read_table
from experiments.finmath.core.sources import paginated

BASE = Path("data/finmath_rating_floor")
FUND = "/history/engines/stock/markets/shares/boards/TQTF/securities/"
INDEX = "/history/engines/stock/markets/index/securities/"


def closes(session, path, start, end):
    return [row for row in paginated(session, path, "history", **{
        "from": start, "till": end, "tradingsession": 3,
        "history.columns": "TRADEDATE,SECID,CLOSE",
    }) if row["CLOSE"] is not None and row["CLOSE"] > 0]


def compute(session, output):
    dates = [row["date"] for row in read_table(BASE / "rated_signals_nav.csv")]
    first, last = dates[0], dates[-1]
    quotes = {
        "lqdt": [row for ticker in ("VTBM", "VIMM", "LQDT")
                 for row in closes(session, f"{FUND}{ticker}.json", first, last)],
        "rucbtrns": closes(session, f"{INDEX}RUCBTRNS.json", first, last),
    }
    reference = read_table(BASE / "annual_returns.csv")
    boundaries = [first, *{day[:4]: day for day in dates}.values()]
    output.mkdir(parents=True, exist_ok=True)
    for label, rows in quotes.items():
        by_date = {row["TRADEDATE"]: row for row in rows}
        if len(by_date) != len(rows):
            raise ValueError(f"{label}: conflicting quotes for the same date")
        if missing := set(boundaries) - by_date.keys():
            raise ValueError(f"{label}: missing comparison boundaries {sorted(missing)}")
        initial = by_date[first]["CLOSE"]
        nav = [dict(date=day, nav=by_date[day]["CLOSE"] / initial,
                    ticker=by_date[day]["SECID"], close=by_date[day]["CLOSE"])
               for day in dates if day in by_date]
        annual = calendar_year_returns(nav)
        for row in reference:
            row[label] = annual[row["year"]]
        write_csv(output / f"{label}_nav.csv", nav)
        print(label, len(nav), [(day, by_date[day]["SECID"], by_date[day]["CLOSE"]) for day in boundaries])
    total = {"year": "total"}
    for label in reference[0].keys() - {"year"}:
        factor = 1.0
        for row in reference:
            factor *= 1 + float(row[label])
        total[label] = factor - 1
    legacy = {row["TRADEDATE"]: row["CLOSE"]
              for row in closes(session, f"{INDEX}RUCBITR.json", first, last)}
    if first in legacy and boundaries[1] in legacy:
        reference[0]["rucbitr_discontinued"] = legacy[boundaries[1]] / legacy[first] - 1
        print("RUCBITR last date", max(legacy))
    write_csv(output / "annual_returns.csv", [*reference, total])


if __name__ == "__main__":
    with requests.Session() as session:
        compute(session, Path("data/finmath_market_benchmarks"))
