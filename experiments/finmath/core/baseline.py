"""Historical Oblivion signals and a monthly portfolio for fixed-rate bullet OFZ."""
import argparse
from bisect import bisect_right
from collections import defaultdict
import csv
from datetime import date, timedelta
from hashlib import sha256
import json
from math import sqrt
from pathlib import Path
from statistics import mean, stdev
from types import SimpleNamespace

import numpy as np
import requests

from app.services.baskets import MIN_BASKET_SIZE, _compute_stats
from app.services.comparison import _classify_anomaly, _classify_color, _fit_yield_curve
from app.services.valuation import compute_all_valuations, compute_discount_rate
from app.utils import maturity_to_group, rating_to_group

from experiments.finmath.core.sources import download

SECIDS = ("SU26235RMFS0", "SU26236RMFS8", "SU26237RMFS6",
          "SU26238RMFS4", "SU26239RMFS2", "SU26240RMFS0")
RATING = "AAA"  # Fixed sovereign grouping proxy.
FREQUENCY = 2
HORIZON = 20


def make_panel(raw):
    prices = {}
    rating = raw.get("rating_proxy", RATING)
    frequencies = raw.get("coupon_frequencies", {})
    start, end = raw["start"], raw["end"]
    for secid, history in sorted(raw["prices"].items()):
        by_day = {}
        for row in history:
            day = row["TRADEDATE"]
            if not start <= day <= end or not row["CLOSE"] or not row["NUMTRADES"]:
                continue
            if day in by_day:
                raise ValueError(f"Duplicate ISS session for {secid} on {day}")
            if row["FACEUNIT"] not in ("RUB", "SUR") or date.fromisoformat(row["MATDATE"]) <= date.fromisoformat(end):
                raise ValueError(f"{secid} must be a RUB bullet bond maturing after the sample")
            by_day[day] = row
        if not by_day:
            raise ValueError(f"No valid closes for {secid}")
        prices[secid] = by_day
    if not prices:
        raise ValueError("No securities in the source snapshot")
    days = sorted(set.intersection(*(set(rows) for rows in prices.values())))
    if len(days) <= HORIZON + 1:
        raise ValueError("Insufficient common trading dates")

    rates = sorted(raw["rates"])
    events = {}
    for secid in prices:
        schedule = raw["coupons"][secid]
        if not schedule:
            raise ValueError(f"Empty coupon schedule for {secid}")
        events[secid] = defaultdict(float)
        for coupon in schedule:
            paid = coupon["coupondate"]
            if days[0] < paid <= days[-1]:
                value = coupon["value_rub"]
                if value is None:
                    raise ValueError(f"Missing coupon amount for {secid} on {paid}")
                events[secid][paid] += value

    panel = {}
    previous_day = days[0]
    for day in days:
        rate_index = bisect_right(rates, day) - 1
        if rate_index < 0:
            raise ValueError(f"No prior CBR key rate for {day}")
        rate = raw["rates"][rates[rate_index]]
        snapshot = {}
        for secid, history in prices.items():
            row = history[day]
            nominal, accint, coupon = row["FACEVALUE"], row["ACCINT"], row["COUPONVALUE"]
            if not nominal or nominal <= 0 or accint is None or coupon is None:
                raise ValueError(f"Missing face value, accrued interest or coupon for {secid} on {day}")
            maturity = (date.fromisoformat(row["MATDATE"]) - date.fromisoformat(day)).days / 365.25
            duration = row["DURATION"] / 365.25 if row["DURATION"] else None
            clean = row["CLOSE"] * nominal / 100
            dirty = clean + accint
            cashflow = sum(value for event, value in events[secid].items() if previous_day < event <= day)
            frequency = frequencies.get(secid, FREQUENCY)
            discount_rate, rho = compute_discount_rate(rate, rating)
            value = compute_all_valuations(coupon * frequency, nominal, maturity, frequency, discount_rate)
            bond = SimpleNamespace(
                date=day, secid=secid, rating=rating, rating_group=rating_to_group(rating),
                maturity_group=maturity_to_group(maturity), years_to_maturity=maturity,
                duration_years=duration, market_price_rub=clean, price_percent=row["CLOSE"],
                nominal_rub=nominal, ytm_percent=row["YIELDCLOSE"], key_rate=rate,
                dirty_price_rub=dirty, accrued_rub=accint, coupon_cashflow_rub=cashflow,
                turnover_rub=row["VALUE"], trades=row["NUMTRADES"],
                discount_rate=discount_rate, rho=rho, calc_primary=value["calc_primary"],
                formula_used=value["formula_used"], basket_size=0, avg_ytm=None,
                delta_price=None, delta_yield=None, delta_curve=None, delta_curve_zscore=None,
                anomaly_code=None, color=None, offer_date=None,
                is_floating_coupon=False, is_amortizing=False,
                fwd_return_20d=None, fwd_outperformance_20d=None,
            )
            if day != days[0]:
                previous = panel[previous_day][secid]
                bond.bond_return = (dirty + cashflow) / previous.dirty_price_rub - 1
            else:
                bond.bond_return = None
            snapshot[secid] = bond
        signal(snapshot.values(), raw.get("min_basket_size", MIN_BASKET_SIZE))
        panel[day] = snapshot
        previous_day = day
    return days, panel


def signal(bonds, min_basket_size=MIN_BASKET_SIZE):
    groups = defaultdict(list)
    for bond in bonds:
        if bond.years_to_maturity >= 0.1 and (bond.duration_years is None or bond.duration_years >= 0.1):
            groups[bond.rating_group, bond.maturity_group].append(bond)
    for members in groups.values():
        if len(members) < min_basket_size:
            continue
        curve = _fit_yield_curve(members)
        if min_basket_size >= 5 and curve is None:
            continue
        basket = SimpleNamespace()
        _compute_stats(basket, members)
        for bond in members:
            bond.basket_size = basket.bond_count
            bond.avg_ytm = basket.avg_ytm
            if bond.calc_primary is not None:
                bond.delta_price = abs(bond.calc_primary - bond.market_price_rub) / bond.market_price_rub * 100
            if bond.ytm_percent is not None and basket.avg_ytm is not None:
                bond.delta_yield = bond.ytm_percent - basket.avg_ytm
            if curve is not None and bond.ytm_percent is not None and bond.duration_years is not None:
                bond.delta_curve = bond.ytm_percent - float(np.polyval(curve["coeffs"], bond.duration_years))
                if curve["std"] > 0:
                    bond.delta_curve_zscore = bond.delta_curve / curve["std"]
            bond.anomaly_code = _classify_anomaly(bond, bond.rating, bond.ytm_percent)
            bond.color = _classify_color(bond, bond)


def add_targets(days, panel, fee):
    for index, day in enumerate(days[:-HORIZON - 1]):
        entry = panel[days[index + 1]]
        exit_ = panel[days[index + HORIZON + 1]]
        holding_days = days[index + 2:index + HORIZON + 2]
        returns = {}
        for secid in entry:
            coupons = sum(panel[d][secid].coupon_cashflow_rub for d in holding_days)
            proceeds = exit_[secid].dirty_price_rub * (1 - fee) + coupons
            cost = entry[secid].dirty_price_rub * (1 + fee)
            returns[secid] = proceeds / cost - 1
        for secid, bond in panel[day].items():
            peers = [returns[other] for other, candidate in panel[day].items()
                     if other != secid and candidate.maturity_group == bond.maturity_group]
            bond.fwd_return_20d = returns[secid]
            if peers:
                bond.fwd_outperformance_20d = returns[secid] - mean(peers)


def trade(positions, cash, target, fee):
    equity = cash + sum(positions.values())
    if not target:
        traded = sum(positions.values())
        return {}, equity - fee * traded, traded / equity
    # Solve post-fee NAV before buying equal weights. Fees apply to buys and sells.
    traded_secids = sorted(positions.keys() | target)
    low, high = 0.0, equity
    for _ in range(45):
        nav = (low + high) / 2
        desired = nav / len(target)
        traded = sum(abs((desired if secid in target else 0) - positions.get(secid, 0))
                     for secid in traded_secids)
        if nav + fee * traded > equity:
            high = nav
        else:
            low = nav
    return dict.fromkeys(sorted(target), low / len(target)), 0.0, traded / equity


def portfolio(days, panel, benchmark, fee):
    positions, cash, rows = {}, 1.0, []
    for index, day in enumerate(days):
        snapshot = panel[day]
        for secid, position in positions.items():
            bond = snapshot[secid]
            previous = panel[days[index - 1]][secid]
            units = position / previous.dirty_price_rub
            cash += units * bond.coupon_cashflow_rub
            positions[secid] = units * bond.dirty_price_rub
        turnover = 0.0
        # First close of each new month uses only the prior close's signals.
        if index and (index == 1 or day[:7] != days[index - 1][:7]):
            prior = panel[days[index - 1]]
            target = {secid for secid, bond in prior.items() if benchmark or bond.anomaly_code}
            positions, cash, turnover = trade(positions, cash, target, fee)
        nav = cash + sum(positions.values())
        daily = nav / rows[-1]["nav"] - 1 if rows else 0.0
        rows.append(dict(date=day, nav=nav, daily_return=daily, turnover=turnover,
                         holdings=len(positions), cash_weight=cash / nav))
    return rows


def key_rate_portfolio(days, rates):
    rate_dates = sorted(rates)
    session_dates = set(days)
    current = date.fromisoformat(days[0])
    end = date.fromisoformat(days[-1])
    nav = 1.0
    rows = [dict(date=days[0], nav=nav, daily_return=0.0, turnover=0.0)]
    while current < end:
        rate_index = bisect_right(rate_dates, current.isoformat()) - 1
        if rate_index < 0:
            raise ValueError(f"No CBR key rate for {current}")
        nav *= 1 + rates[rate_dates[rate_index]] / 365
        current += timedelta(days=1)
        day = current.isoformat()
        if day in session_dates:
            rows.append(dict(date=day, nav=nav, daily_return=nav / rows[-1]["nav"] - 1, turnover=0.0))
    return rows


def calendar_year_returns(rows):
    year_end_nav = {row["date"][:4]: row["nav"] for row in rows}
    previous_nav = rows[0]["nav"]
    returns = {}
    for year, nav in year_end_nav.items():
        returns[year] = nav / previous_nav - 1
        previous_nav = nav
    return returns


def metrics(rows):
    returns = [row["daily_return"] for row in rows[1:]]
    elapsed = (date.fromisoformat(rows[-1]["date"]) - date.fromisoformat(rows[0]["date"])).days
    nav = rows[-1]["nav"]
    cagr = nav ** (365.25 / elapsed) - 1
    high, drawdown = 1.0, 0.0
    for row in rows:
        high = max(high, row["nav"])
        drawdown = max(drawdown, 1 - row["nav"] / high)
    volatility = stdev(returns)
    downside = sqrt(mean(min(0, value) ** 2 for value in returns))
    return dict(total_return=nav - 1, calendar_year_returns=calendar_year_returns(rows),
                cagr=cagr, max_drawdown=drawdown,
                sharpe=mean(returns) / volatility * sqrt(252) if volatility else None,
                sortino=mean(returns) / downside * sqrt(252) if downside else None,
                calmar=cagr / drawdown if drawdown else None,
                turnover=sum(row["turnover"] for row in rows))


def write_csv(path, rows):
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def run(raw, output, fee_bps):
    days, panel = make_panel(raw)
    fee = fee_bps / 10_000
    add_targets(days, panel, fee)
    rows = [vars(bond) for snapshot in panel.values() for bond in snapshot.values()]
    flagged = [row for row in rows if row["anomaly_code"]]
    scored = [row["fwd_outperformance_20d"] for row in flagged if row["fwd_outperformance_20d"] is not None]
    errors = [row["calc_primary"] - row["market_price_rub"] for row in rows if row["calc_primary"] is not None]
    snapshot = json.dumps(raw, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    config = dict(fee_bps=fee_bps, horizon=HORIZON, rating=raw.get("rating_proxy", RATING),
                  frequency=raw.get("coupon_frequencies", FREQUENCY),
                  min_basket_size=raw.get("min_basket_size", MIN_BASKET_SIZE),
                  key_rate_benchmark="daily capitalization, ACT/365 fixed")
    summary = dict(source_sha256=sha256(snapshot).hexdigest(),
                   config_sha256=sha256(json.dumps(config, sort_keys=True).encode()).hexdigest(),
                   config=config, first_day=days[0], last_day=days[-1], common_dates=len(days),
                   secids=sorted(raw["prices"]), rows=len(rows), flagged=len(flagged),
                   raw_history_rows={key: len(value) for key, value in raw["prices"].items()},
                   coverage=len(flagged) / len(rows), forward_scored=len(scored),
                   basket_dates=len({row["date"] for row in rows if row["basket_size"]}),
                   basket_rows=sum(bool(row["basket_size"]) for row in rows),
                   curve_rows=sum(row["delta_curve"] is not None for row in rows),
                   forward_hit_rate=mean(value > 0 for value in scored) if scored else None,
                   mae_rub=mean(abs(error) for error in errors) if errors else None,
                   rmse_rub=sqrt(mean(error ** 2 for error in errors)) if errors else None)
    if "selection" in raw:
        summary["selection"] = raw["selection"]
    output.mkdir(parents=True, exist_ok=True)
    (output / "source.json").write_bytes(snapshot)
    panel_path = output / "panel.csv"
    write_csv(panel_path, rows)
    summary["panel_sha256"] = sha256(panel_path.read_bytes()).hexdigest()
    root = Path(__file__).resolve().parents[2]
    code_files = (
        "experiments/finmath/baseline.py", "experiments/finmath/sources.py",
        "app/config.py", "app/utils.py", "app/services/baskets.py",
        "app/services/comparison.py", "app/services/valuation.py",
    )
    summary["code_sha256"] = {
        file: sha256((root / file).read_bytes()).hexdigest() for file in code_files
    }
    results_by_label = {
        "baseline": portfolio(days, panel, False, fee),
        "benchmark": portfolio(days, panel, True, fee),
        "key_rate": key_rate_portfolio(days, raw["rates"]),
    }
    for label, results in results_by_label.items():
        write_csv(output / f"{label}_nav.csv", results)
        summary[label] = metrics(results)
    write_csv(output / "annual_returns.csv", [
        {"year": year, **{label: summary[label]["calendar_year_returns"][year]
                          for label in results_by_label}}
        for year in summary["baseline"]["calendar_year_returns"]
    ])
    serialized = json.dumps(summary, indent=2, sort_keys=True, allow_nan=False)
    (output / "metrics.json").write_text(serialized + "\n", encoding="utf-8")
    print(serialized)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=date.fromisoformat, default=date(2022, 1, 1))
    parser.add_argument("--end", type=date.fromisoformat, default=date(2024, 12, 31))
    parser.add_argument("--source", type=Path, help="Replay a previously downloaded source.json")
    parser.add_argument("--output", type=Path, default=Path("data/finmath_baseline"))
    parser.add_argument("--fee-bps", type=float, default=10)
    args = parser.parse_args()
    if args.start >= args.end or not 0 <= args.fee_bps < 10_000:
        parser.error("Expected start < end and 0 <= fee-bps < 10000")
    try:
        raw = json.loads(args.source.read_text(encoding="utf-8")) if args.source else download(SECIDS, args.start, args.end)
        run(raw, args.output, args.fee_bps)
    except (OSError, ValueError, KeyError, requests.RequestException) as exc:
        parser.exit(1, f"Baseline: {exc}\n")


if __name__ == "__main__":
    main()
