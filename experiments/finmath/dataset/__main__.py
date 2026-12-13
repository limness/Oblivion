"""Validate the report dataset or download its missing market snapshots."""

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

import pyarrow as pa
import pyarrow.parquet as pq
import requests

from experiments.finmath.core.baseline import write_csv
from experiments.finmath.core.corporate_baseline import read_table
from experiments.finmath.core.corporate_dataset import collect, download_issue
from experiments.finmath.core.half_index_hold import DATA, SOURCE
from experiments.finmath.core.market_benchmarks import FUND, INDEX, closes
from experiments.finmath.core.sources import download
from experiments.finmath.hypotheses.math_validation import OUT, import_ofz

FIXTURES = Path(__file__).with_name("fixtures")
MARKET = DATA / "finmath_market_benchmarks"
INDICES = DATA / "finmath_index_baseline" / "indices"
RATES = DATA / "finmath_corporate_expanded_baseline" / "source.json"
EARLY_RATES = DATA / "finmath_market_2018_2022" / "source.json"
TICKERS = ("RUCBTRAAANS", "RUCBTRAANS", "RUCBTRANS")
PRICES = ("daily_prices.csv", "cashflows.csv", "coverage.csv")
CURVES = {
    OUT / "ofz_spot.json": ("01.01.2022", "31.12.2024"),
    OUT / "pre_2022" / "ofz_spot.json": ("01.12.2019", "31.12.2021"),
}


def fetch_issue_bundle(directory, isins, board, start, end):
    missing = [name for name in PRICES if not (directory / name).is_file()]
    if not missing:
        return
    fetch = partial(download_issue, board=board, start=start, end=end)
    with (
        TemporaryDirectory() as temporary,
        ThreadPoolExecutor(max_workers=4) as executor,
    ):
        collect(executor.map(fetch, isins), Path(temporary))
        directory.mkdir(parents=True, exist_ok=True)
        for name in missing:
            copyfile(Path(temporary) / name, directory / name)


def write_market(destination, quotes):
    ordered = sorted(quotes, key=lambda row: row["TRADEDATE"])
    if not ordered:
        raise ValueError(f"No quotes for {destination.name}")
    first = ordered[0]["CLOSE"]
    write_csv(
        destination,
        [
            {
                "date": row["TRADEDATE"],
                "nav": row["CLOSE"] / first,
                "ticker": row["SECID"],
                "close": row["CLOSE"],
            }
            for row in ordered
        ],
    )


def fetch_market(session):
    start, end = "2022-01-03", "2024-12-30"
    MARKET.mkdir(parents=True, exist_ok=True)
    INDICES.mkdir(parents=True, exist_ok=True)
    broad_path = MARKET / "rucbtrns_nav.csv"
    if not broad_path.is_file():
        write_market(broad_path, closes(session, f"{INDEX}RUCBTRNS.json", start, end))
    lqdt = MARKET / "lqdt_nav.csv"
    if not lqdt.is_file():
        calendar = {row["date"] for row in read_table(broad_path)}
        series = [
            row
            for ticker in ("VTBM", "VIMM", "LQDT")
            for row in closes(session, f"{FUND}{ticker}.json", start, end)
            if row["TRADEDATE"] in calendar
        ]
        write_market(lqdt, series)
    for ticker in TICKERS:
        file = INDICES / f"{ticker}.parquet"
        if not file.is_file():
            rows = closes(session, f"{INDEX}{ticker}.json", start, end)
            if not rows:
                raise ValueError(f"No quotes for {ticker}")
            pq.write_table(pa.Table.from_pylist(rows), file)


def fetch_curves(session):
    for target, (start, end) in CURVES.items():
        if target.is_file():
            continue
        response = session.get(
            "https://www.cbr.ru/hd_base/zcyc_params/",
            params={
                "UniDbQuery.Posted": "True",
                "UniDbQuery.From": start,
                "UniDbQuery.To": end,
            },
            timeout=30,
        )
        response.raise_for_status()
        target.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory() as directory:
            html = Path(directory) / "curve.html"
            html.write_text(response.text)
            import_ofz(html, target)


def prepare_download():
    from datetime import date

    with requests.Session() as session:
        fetch_market(session)
        fetch_curves(session)
    for target, start, end in (
        (RATES, date(2022, 1, 3), date(2024, 12, 30)),
        (EARLY_RATES, date(2021, 1, 4), date(2021, 12, 30)),
    ):
        if not target.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(download([], start, end)) + "\n")

    selected = tuple(
        dict.fromkeys(row["isin"] for row in read_table(SOURCE / "selection.csv"))
    )
    historical = (FIXTURES / "historical_isins.txt").read_text().split()
    fetch_issue_bundle(SOURCE, selected, "TQCB", "2021-12-01", "2024-12-31")
    fetch_issue_bundle(
        DATA / "finmath_historical_source",
        historical,
        "TQCB",
        "2017-12-29",
        "2024-12-31",
    )
    fetch_issue_bundle(
        DATA / "finmath_historical_eqob", historical, "EQOB", "2017-12-29", "2019-12-31"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--download",
        action="store_true",
        help="Download missing snapshots from MOEX and CBR",
    )
    args = parser.parse_args()
    SOURCE.mkdir(parents=True, exist_ok=True)
    for name in ("selection.csv", "acra_issue_ratings.csv"):
        if not (SOURCE / name).is_file():
            copyfile(FIXTURES / name, SOURCE / name)
    if args.download:
        try:
            prepare_download()
        except requests.exceptions.SSLError as error:
            parser.exit(
                1,
                f"Market-data TLS verification failed: {error}\n"
                "Configure REQUESTS_CA_BUNDLE with your trusted CA bundle, "
                "or run without --download to use the cached snapshots.\n",
            )
    required = [
        RATES,
        EARLY_RATES,
        *CURVES,
        MARKET / "lqdt_nav.csv",
        MARKET / "rucbtrns_nav.csv",
        *(INDICES / f"{ticker}.parquet" for ticker in TICKERS),
        *(
            directory / name
            for directory in (
                SOURCE,
                DATA / "finmath_historical_source",
                DATA / "finmath_historical_eqob",
            )
            for name in PRICES[:2]
        ),
    ]
    missing = [
        str(file) for file in required if not file.is_file() or file.stat().st_size == 0
    ]
    if missing:
        parser.exit(
            1, "Missing snapshots. Rerun with --download.\n" + "\n".join(missing) + "\n"
        )
    print(f"Dataset ready: {len(required)} market snapshots and two frozen manifests.")


if __name__ == "__main__":
    main()
