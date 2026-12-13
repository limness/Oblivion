"""Illustrative rolling European puts on the clean quotes of purchased bonds."""
import argparse
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
import json
from math import exp, log, sqrt

from scipy.special import ndtr

from experiments.finmath.core.baseline import write_csv
from experiments.finmath.core.corporate_baseline import read_table
from experiments.finmath.core.half_index_hold import DATA, SOURCE

RESERVE = 100_000
PREMIUM_MARKUP = .10
TERM = 63


@dataclass
class Hedge:
    isin: str
    units: float
    strike: float
    expiry: int


def put(price, strike, t, rate, vol):
    if t <= 0 or price <= 0:
        return max(strike - price, 0)
    deviation = vol * sqrt(t)
    d1 = (log(price / strike) + (rate + vol * vol / 2) * t) / deviation
    return float(strike * exp(-rate * t) * ndtr(-d1 + deviation) - price * ndtr(-d1))


def overlay(nav, orders, quotes, repayments, defaults, rates, vol, reserve=RESERVE):
    scale = 1 - reserve / 1_000_000
    rate_dates = sorted(rates)
    active, waiting, latest, output = [], [], {}, []
    cash, premiums, settlements, missed = reserve, 0., 0., 0
    previous_vim = nav[0]["vim_only_nav"]
    for i, row in enumerate(nav):
        day = row["date"]
        vim = row["vim_only_nav"]
        cash *= vim / previous_vim
        previous_vim = vim
        latest.update(quotes[day])
        rate = rates[rate_dates[bisect_right(rate_dates, day) - 1]]
        continuing = []
        for hedge in active:
            price, face, _ = latest[hedge.isin]
            terminal = defaults.get(hedge.isin) == day or repayments.get(hedge.isin) == day
            if terminal or i == hedge.expiry:
                if terminal:
                    price = 0 if defaults.get(hedge.isin) == day else 100
                payoff = max(hedge.strike - price, 0) * face * hedge.units / 100
                cash += payoff
                settlements += payoff
                if not terminal:
                    waiting.append((hedge.isin, hedge.units))
            else:
                continuing.append(hedge)
        active = continuing
        for order in orders[day]:
            isin = order["isin"]
            waiting.append((isin, scale * float(order["notional_rub"]) / latest[isin][2]))
        later = []
        for isin, units in waiting:
            if repayments.get(isin, "9999") <= day or defaults.get(isin, "9999") <= day:
                continue
            if isin not in quotes[day]:
                later.append((isin, units))
                continue
            price, face, _ = latest[isin]
            premium = put(price, price, TERM / 252, rate, vol) * face * units / 100
            premium *= 1 + PREMIUM_MARKUP
            available = cash if reserve else row["cash"] + cash
            if premium > available:
                later.append((isin, units))
                missed += 1
                continue
            cash -= premium
            premiums += premium
            active.append(Hedge(isin, units, price, i + TERM))
        waiting = later
        mark = 0.
        for hedge in active:
            price, face, _ = latest[hedge.isin]
            mark += put(price, hedge.strike, (hedge.expiry - i) / 252, rate, vol) * face * hedge.units / 100
        if not reserve and row["cash"] + cash < 0:
            raise ValueError(f"Fixed bond trades and option costs exceed available cash on {day}")
        output.append(dict(date=day, hedged_nav=scale * row["nav"] + cash + mark,
                           control_nav=scale * row["nav"] + reserve * vim / nav[0]["vim_only_nav"],
                           overlay_cash=cash, put_value=mark))
    return output, dict(premiums=premiums, payouts=settlements, deferred_roll_attempts=missed)


def main():
    from experiments.finmath.core.risky_baseline import DEFAULTS

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--two-anomalies", action="store_true", help="Hedge the two-anomaly trade tape using its existing LQDT balance")
    args = parser.parse_args()
    suffix = "_min_anomalies_2" if args.two_anomalies else ""
    nav = [{k: row[k] if k == "date" else float(row[k]) for k in ("date", "nav", "vim_only_nav", "cash")}
           for row in read_table(SOURCE / f"vim_funded_1pct{suffix}_nav.csv")]
    trades = read_table(SOURCE / f"vim_funded_1pct{suffix}_purchases.csv")
    held = {r["isin"] for r in trades}
    days = {r["date"] for r in nav}
    orders, quotes = defaultdict(list), defaultdict(dict)
    for r in trades:
        orders[r["date"]].append(r)
    for r in read_table(SOURCE / "daily_prices.csv"):
        if r["isin"] in held and r["TRADEDATE"] in days:
            quotes[r["TRADEDATE"]][r["isin"]] = tuple(float(r[k]) for k in ("CLOSE", "FACEVALUE", "dirty_price_rub"))
    repayments = {}
    for r in read_table(SOURCE / "cashflows.csv"):
        if r["isin"] in held and r["event"] == "amortizations":
            repayments[r["isin"]] = max(repayments.get(r["isin"], ""), r["payment_date"])
    # Match the close event convention of the bond simulator for non-session dates.
    trade_dates = sorted(days)
    def settle_day(value):
        return next((d for d in trade_dates if d >= value), value)
    repayments = {isin: settle_day(d) for isin, d in repayments.items()}
    defaults = {isin: settle_day(DEFAULTS[isin][0]) for isin in held if isin in DEFAULTS}
    rates = json.loads((DATA / "finmath_corporate_expanded_baseline/source.json").read_text())["rates"]
    def drawdown(values):
        peak, worst = values[0], 0.
        for value in values:
            peak = max(peak, value)
            worst = min(worst, value / peak - 1)
        return worst
    for vol in (.06, .12, .20):
        reserve = 0 if args.two_anomalies else RESERVE
        rows, metrics = overlay(nav, orders, quotes, repayments, defaults, rates, vol, reserve)
        for key in ("hedged_nav", "control_nav"):
            metrics[key] = rows[-1][key]
            metrics[key + "_max_drawdown"] = drawdown([r[key] for r in rows])
        print(vol, metrics, flush=True)
        if vol == .12:
            write_csv(SOURCE / f"bond_put_overlay{suffix}.csv", rows)
            prior = rows[0]
            for year, row in {r["date"][:4]: r for r in rows}.items():
                print(year, *(row[k] / prior[k] - 1 for k in ("hedged_nav", "control_nav")))
                prior = row


if __name__ == "__main__":
    main()
