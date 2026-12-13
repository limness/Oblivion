"""Public inputs for the historical pilot."""
from datetime import date, datetime, timedelta

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from app.config import CBR_KEY_RATE_URL

ISS = "https://iss.moex.com/iss"
MARKET = "/engines/stock/markets/bonds"
HISTORY_COLUMNS = (
    "TRADEDATE,OPEN,HIGH,LOW,CLOSE,VOLUME,ACCINT,YIELDCLOSE,DURATION,"
    "FACEVALUE,FACEUNIT,MATDATE,COUPONVALUE,VALUE,NUMTRADES,TRADINGSESSION"
)


def paginated(session, path, block, **params):
    rows = []
    cursor_name = f"{block}.cursor"
    while True:
        response = session.get(ISS + path, params={
            "iss.meta": "off", "iss.only": f"{block},{cursor_name}",
            "start": len(rows), **params,
        }, timeout=25)
        response.raise_for_status()
        payload = response.json()
        page = payload[block]
        batch = [dict(zip(page["columns"], row, strict=True)) for row in page["data"]]
        rows.extend(batch)
        cursor = payload.get(cursor_name)
        if cursor and cursor["data"]:
            index, total = (
                dict(zip(cursor["columns"], cursor["data"][0]))[key]
                for key in ("INDEX", "TOTAL")
            )
            if len(rows) >= total:
                return rows
            if index != len(rows) - len(batch) or not batch:
                raise ValueError(f"ISS pagination stalled for {path}")
        elif not batch:
            return rows


def download(secids, start, end):
    before = start - timedelta(days=31)
    retry = Retry(total=3, backoff_factor=0.5, status_forcelist=(429, 500, 502, 503, 504))
    with requests.Session() as session:
        session.mount("https://", HTTPAdapter(max_retries=retry))
        prices, coupons = {}, {}
        for secid in secids:
            prices[secid] = paginated(
                session, f"/history{MARKET}/boards/TQOB/securities/{secid}.json",
                "history", **{"from": start, "till": end, "history.columns": HISTORY_COLUMNS,
                              "tradingsession": 3},
            )
            coupons[secid] = paginated(
                session, f"/statistics{MARKET}/bondization/{secid}.json", "coupons",
            )
        response = session.get(CBR_KEY_RATE_URL, params={
            "UniDbQuery.Posted": "True", "UniDbQuery.From": before.strftime("%d.%m.%Y"),
            "UniDbQuery.To": end.strftime("%d.%m.%Y"),
        }, timeout=25)
        response.raise_for_status()
    rates = {}
    table = BeautifulSoup(response.content, "html.parser").select_one("table.data")
    if table is None:
        raise ValueError("CBR key rate table missing")
    for row in table.select("tr"):
        cells = row.select("td")
        if len(cells) >= 2:
            day = datetime.strptime(cells[0].get_text(strip=True), "%d.%m.%Y").date()
            rates[day.isoformat()] = float(cells[1].get_text(strip=True).replace(",", ".")) / 100
    if not rates or date.fromisoformat(min(rates)) > start or date.fromisoformat(max(rates)) < end - timedelta(days=10):
        raise ValueError("CBR key rate data do not cover the requested period")
    return {"start": str(start), "end": str(end), "prices": prices, "coupons": coupons, "rates": rates}
