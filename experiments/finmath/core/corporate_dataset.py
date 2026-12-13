"""Build the corporate-only pilot from Excel-selected ISINs and MOEX ISS."""
import argparse
import csv
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from experiments.finmath.core.sources import HISTORY_COLUMNS, MARKET, paginated

# RUB candidates from final_result.xlsx, one issue per corporate issuer.
ISINS = (
    "RU000A0JX132", "RU000A0JTU85", "RU000A101CQ4", "RU000A101GZ6",
    "RU000A0ZYDD9", "RU000A100Z91", "RU000A101LJ0", "RU000A103943",
    "RU000A1017J5", "RU000A0JVVB5", "RU000A0JWTN2", "RU000A100HU7",
)
START, END = "2022-01-01", "2024-12-31"
BOARD = "TQCB"


def write_table(path, rows):
    fields = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fields)
        writer.writeheader()
        writer.writerows(rows)


def fetch_issue(session, isin, *, board=BOARD, start=START, end=END):
    prices, payments = [], []
    history = paginated(
        session, f"/history{MARKET}/boards/{board}/securities/{isin}.json",
        "history", **{"from": start, "till": end, "tradingsession": 3,
                      "history.columns": "SECID,SHORTNAME,BOARDID," + HISTORY_COLUMNS},
    )
    usable = [row for row in history if row["CLOSE"] and row["NUMTRADES"]
              and row["ACCINT"] is not None and row["FACEVALUE"]
              and row["FACEUNIT"] in {"RUB", "SUR"}]
    days = {row["TRADEDATE"] for row in usable}
    if len(days) != len(usable):
        raise ValueError(f"{isin}: duplicate trade dates")
    coverage = dict(isin=isin, board=board, raw_rows=len(history),
                         usable_rows=len(days), first=min(days, default=""),
                         last=max(days, default=""))
    for row in usable:
        clean = row["CLOSE"] * row["FACEVALUE"] / 100
        prices.append(dict(isin=isin, **row, clean_price_rub=clean,
                           dirty_price_rub=clean + row["ACCINT"]))
    path = f"/statistics{MARKET}/bondization/{isin}.json"
    for block, date_field in (("coupons", "coupondate"), ("amortizations", "amortdate")):
        for row in paginated(session, path, block):
            payments.append(dict(isin=isin, event=block, payment_date=row[date_field],
                                 amount_rub=row["value_rub"], face_unit=row["faceunit"]))
    print(f"{isin}: {len(days)} sessions", flush=True)
    return prices, payments, coverage


def collect(issues, output):
    prices, payments, coverage = [], [], []
    for issue_prices, issue_payments, issue_coverage in issues:
        prices.extend(issue_prices)
        payments.extend(issue_payments)
        coverage.append(issue_coverage)
    if not prices or not payments:
        raise ValueError("MOEX returned no usable prices or cash-flow schedules")
    output.mkdir(parents=True, exist_ok=True)
    for name, rows in (("daily_prices", prices), ("cashflows", payments), ("coverage", coverage)):
        write_table(output / f"{name}.csv", rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("data/finmath_corporate"))
    parser.add_argument("--isins", type=Path, help="Whitespace-separated corporate ISIN list")
    parser.add_argument("--board", choices=("TQCB", "EQOB"), default=BOARD)
    parser.add_argument("--start", default=START)
    parser.add_argument("--end", default=END)
    args = parser.parse_args()
    isins = tuple(dict.fromkeys(args.isins.read_text().split())) if args.isins else ISINS
    with ThreadPoolExecutor(max_workers=4) as executor:
        fetch = partial(download_issue, board=args.board, start=args.start, end=args.end)
        collect(executor.map(fetch, isins), args.output)


def download_issue(isin, *, board, start, end):
    with requests.Session() as session:
        retry = Retry(total=3, backoff_factor=0.5, status_forcelist=(429, 500, 502, 503, 504))
        session.mount("https://", HTTPAdapter(max_retries=retry))
        return fetch_issue(session, isin, board=board, start=start, end=end)


if __name__ == "__main__":
    main()
