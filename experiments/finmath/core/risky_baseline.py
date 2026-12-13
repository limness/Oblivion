"""Corporate stress backtest with staggered trading histories and default write-offs."""
import argparse
from bisect import bisect_left, bisect_right
from collections import defaultdict, deque
from datetime import date
import json
from pathlib import Path
from statistics import median
from types import SimpleNamespace

from app.services.valuation import compute_all_valuations, compute_discount_rate
from app.utils import maturity_to_group, rating_to_group

from experiments.finmath.core.baseline import key_rate_portfolio, make_panel, metrics, signal, trade, write_csv
from experiments.finmath.core.corporate_baseline import read_table

# First missed-payment dates. Only include cases verified against disclosures.
DEFAULTS = {
    "RU000A1014A1": ("2022-08-31", "https://www.finmarket.ru/bonds/news/5791125"),
    "RU000A102AB8": ("2024-07-25", "https://solidbroker.ru/upload/iblock/da4/iauludr0v9svk4fbnfe29pti5pkr4e0f/Monitor-rynka-obligatsiy-26-iyulya-_-1-avgusta.pdf"),
    "RU000A1050X7": ("2024-07-30", "https://bonds.finam.ru/news/item/-nika-dopustila-tekhdefolt-po-obligatsiam/"),
    "RU000A103SV6": ("2024-09-26", "https://www.rbc.ru/quote/news/article/66f5751f9a79475e69b2ee72"),
    "RU000A103X74": ("2024-10-10", "https://unilinecm.ru/news11102024.html"),
}
# Other flagged candidates have no verified first missed-payment date in this run.
UNVERIFIED = set(
    "RU000A103FD1 RU000A1013C9 RU000A100CG7 RU000A1006B5 RU000A101KJ2 "
    "RU000A1023L9 RU000A100VY0 RU000A102ZS9 RU000A100V61 RU000A1015P6 RU000A1021B4".split()
)
PAID_ON_DEFAULT = {("RU000A103SV6", "coupons")}
FEE = 0.001
MIN_BASKET = 5


def prepare(raw, dataset, *, excluded=frozenset(), rating_proxy=None, calendar=None, earlier_quotes=None):
    if rating_proxy is not None:
        raw = {**raw, "rating_proxy": rating_proxy}
    if calendar is None:
        days, panel = make_panel({**raw, "min_basket_size": len(raw["prices"]) + 1})
    else:
        days = calendar
        panel = {day: {} for day in days}
    rate_dates = sorted(raw["rates"])
    for snapshot in panel.values():
        for isin in excluded:
            snapshot.pop(isin, None)
    prices = defaultdict(dict)
    quote_paths = [dataset / "daily_prices.csv"]
    if earlier_quotes is not None:
        quote_paths.insert(0, earlier_quotes)
    for path in quote_paths:
        for row in read_table(path):
            isin, day = row["isin"], row["TRADEDATE"]
            if isin not in UNVERIFIED and isin not in excluded and day < DEFAULTS.get(isin, ("9999", ""))[0]:
                prices[isin][day] = row
    events = defaultdict(lambda: defaultdict(list))
    schedules = defaultdict(list)
    principal_dates = defaultdict(list)
    for row in read_table(dataset / "cashflows.csv"):
        isin, day, kind = row["isin"], row["payment_date"], row["event"]
        if isin not in prices:
            continue
        if kind == "coupons":
            schedules[isin].append(day)
        elif kind == "amortizations":
            principal_dates[isin].append(day)
        cutoff = DEFAULTS.get(isin, ("9999", ""))[0]
        if day > cutoff or (day == cutoff and (isin, kind) not in PAID_ON_DEFAULT):
            continue
        if days[0] < day <= days[-1]:
            if not row["amount_rub"]:
                raise ValueError(f"Unknown amount for {isin} on {day}")
            events[days[bisect_left(days, day)]][isin].append(
                (kind, float(row["amount_rub"]))
            )
    for isin, (day, _) in DEFAULTS.items():
        if isin in prices and days[0] < day <= days[-1]:
            events[days[bisect_left(days, day)]][isin].append(("default", 0.0))

    for isin, schedule in principal_dates.items():
        maturity = prices[isin][max(prices[isin])]["MATDATE"]
        if isin not in DEFAULTS and days[0] < maturity <= days[-1] and max(schedule) == maturity:
            settlement = days[bisect_left(days, maturity)]
            events[settlement][isin].append(("maturity", 0.0))
            prices[isin] = {day: row for day, row in prices[isin].items() if day < maturity}

    quote_windows = {isin: deque(maxlen=20) for isin in prices}
    for day in days:
        snapshot = panel[day]
        key_rate = raw["rates"][rate_dates[bisect_right(rate_dates, day) - 1]]
        for isin, history in prices.items():
            row = history.get(day)
            quote_windows[isin].append(bool(row))
            if not row:
                continue
            snapshot[isin] = risky_bond(row, key_rate, schedules[isin], raw.get("rating_proxy", "BBB"))
            snapshot[isin].liquid = sum(quote_windows[isin]) >= 10
        for bond in snapshot.values():
            bond.date = day
            bond.key_rate = key_rate
            if bond.secid not in prices:
                bond.liquid = True
        signal([bond for bond in snapshot.values() if bond.liquid], MIN_BASKET)
    return days, panel, events


def risky_bond(row, key_rate, schedule, rating):
    day = date.fromisoformat(row["TRADEDATE"])
    maturity = (date.fromisoformat(row["MATDATE"]) - day).days / 365.25
    # Use the contractual coupon interval, independent of subsequent payment status.
    periods = [date.fromisoformat(x) for x in sorted(schedule)]
    frequency = round(365.25 / median((b - a).days for a, b in zip(periods, periods[1:])))
    price = float(row["clean_price_rub"])
    nominal = float(row["FACEVALUE"])
    discount, _ = compute_discount_rate(key_rate, rating)
    valuation = compute_all_valuations(float(row["COUPONVALUE"] or 0) * frequency,
                                       nominal, maturity, frequency, discount)
    return SimpleNamespace(
        secid=row["isin"], rating=rating, rating_group=rating_to_group(rating),
        maturity_group=maturity_to_group(maturity), years_to_maturity=maturity,
        duration_years=float(row["DURATION"]) / 365.25 if row["DURATION"] else None,
        ytm_percent=float(row["YIELDCLOSE"]) if row["YIELDCLOSE"] else None,
        market_price_rub=price, price_percent=float(row["CLOSE"]), nominal_rub=nominal,
        dirty_price_rub=float(row["dirty_price_rub"]), coupon_cashflow_rub=0.0,
        calc_primary=valuation["calc_primary"], delta_price=None, delta_curve=None,
        delta_curve_zscore=None, basket_size=0, anomaly_code=None,
        offer_date=None, is_floating_coupon=False, is_amortizing=False,
    )


def capped_trade(tradable, locked, cash, target, issuers, cap):
    """Allocate equal bond weights subject to a shared cap for each issuer."""
    target = sorted(target)
    counts, locked_by_issuer = defaultdict(int), defaultdict(float)
    for isin in target:
        counts[issuers[isin]] += 1
    for isin, position in locked.items():
        locked_by_issuer[issuers[isin]] += position
    locked_nav = sum(locked.values())
    equity = cash + sum(tradable.values()) + locked_nav
    traded_secids = sorted(tradable.keys() | set(target))
    low, high = locked_nav, equity
    for _ in range(45):
        nav = (low + high) / 2
        desired = {
            isin: min((nav - locked_nav) / len(target),
                      max(0.0, cap * nav - locked_by_issuer[issuers[isin]]) / counts[issuers[isin]])
            for isin in target
        }
        traded = sum(abs(desired.get(isin, 0) - tradable.get(isin, 0)) for isin in traded_secids)
        if nav + FEE * traded > equity:
            high = nav
        else:
            low = nav
    cash = equity - locked_nav - sum(desired.values()) - FEE * traded
    return {isin: position for isin, position in desired.items() if position > 0}, cash, traded / equity


def simulate(days, panel, events, benchmark, *, credit_filter=None, issuer_cap=None,
             issuers=None, decisions=None, hold_to_maturity=False, fixed_buy_rub=None,
             concentrations=None, marked_positions=None, cash_fraction=None,
             starting_cash=1.0, cash_returns=None, fraction_of_nav=False, bond_weight_cap=None,
             execution_sessions=None, execution_fee=FEE):
    if execution_fee < 0:
        raise ValueError("Execution fee cannot be negative")
    if cash_fraction is not None and (fixed_buy_rub is not None or not 0 < cash_fraction <= 1 / (1 + execution_fee)):
        raise ValueError("Invalid cash-funded purchase fraction")
    if bond_weight_cap is not None and (cash_fraction is None or not 0 < bond_weight_cap <= 1):
        raise ValueError("Bond weight cap requires cash-funded purchases and a cap in (0, 1]")
    cash = 0.0 if fixed_buy_rub is not None else starting_cash
    units, marks, rows, losses = {}, {}, [], []
    active, pending = set(), set()
    known_groups = {}
    for index, day in enumerate(days):
        snapshot = panel[day]
        if cash_returns is not None:
            cash *= 1 + cash_returns[day]
        coupons = principal = default_loss = turnover = 0.0
        for isin, quantity in list(units.items()):
            quote = snapshot.get(isin)
            if quote:
                marks[isin] = quote.dirty_price_rub
                coupons += quantity * quote.coupon_cashflow_rub
            for kind, amount in events[day].get(isin, ()):
                if kind == "coupons":
                    coupons += quantity * amount
                elif kind == "amortizations":
                    principal += quantity * amount
                elif kind == "default":
                    loss = quantity * marks.pop(isin)
                    default_loss += loss
                    losses.append(dict(date=day, isin=isin, loss=loss, quantity=quantity))
                    del units[isin]
                elif kind == "maturity":
                    del units[isin]
                    del marks[isin]
                if kind in {"coupons", "amortizations"} and not quote:
                    marks[isin] = max(0.0, marks[isin] - amount)
        cash += coupons + principal
        contribution = 0.0
        if fixed_buy_rub is not None or cash_fraction is not None:
            orders = (sorted(pending & snapshot.keys())
                      if execution_sessions is None or day in execution_sessions else [])
            invested = (sum(quantity * marks[isin] for isin, quantity in units.items())
                        if fraction_of_nav or bond_weight_cap is not None else 0)
            sizing_nav = cash + invested
            for isin in orders:
                sizing_base = sizing_nav if fraction_of_nav else cash
                notional = fixed_buy_rub if cash_fraction is None else cash_fraction * sizing_base
                fee = notional * execution_fee
                if cash_fraction is not None:
                    if notional <= 0 or notional + fee > cash:
                        continue
                    if bond_weight_cap is not None:
                        if invested + notional > bond_weight_cap * (cash + invested - fee):
                            continue
                        invested += notional
                    cash -= notional + fee
                marks[isin] = snapshot[isin].dirty_price_rub
                units[isin] = units.get(isin, 0) + notional / marks[isin]
                if decisions is not None:
                    decisions.append(dict(date=day, signal_date=days[index - 1], isin=isin,
                                          notional_rub=notional, fee_rub=fee))
            if fixed_buy_rub is not None:
                contribution = len(orders) * fixed_buy_rub * (1 + execution_fee)
            flagged = {isin for isin, bond in snapshot.items() if bond.anomaly_code}
            pending = flagged - active
            active = (active - snapshot.keys()) | flagged
        elif index and (index == 1 or day[:7] != days[index - 1][:7]):
            prior = panel[days[index - 1]]
            eligible = {isin for isin, bond in prior.items() if bond.liquid and isin in snapshot}
            target = {isin for isin in eligible if benchmark or prior[isin].anomaly_code}
            tradable = {isin: quantity * marks[isin] for isin, quantity in units.items()
                        if isin in snapshot}
            if credit_filter is not None:
                target = {isin for isin in target if credit_filter(prior[isin])}
            locked = {isin: quantity * marks[isin] for isin, quantity in units.items()
                      if isin not in snapshot}
            if hold_to_maturity:
                target -= units.keys()
                invested = cash / (1 + FEE) if target else 0.0
                equity = cash + sum(quantity * marks[isin] for isin, quantity in units.items())
                positions = dict.fromkeys(sorted(target), invested / len(target)) if invested else {}
                if invested:
                    cash = 0.0
                turnover = invested / equity if equity else 0.0
                tradable = {}
                locked = {isin: quantity * marks[isin] for isin, quantity in units.items()}
            elif issuer_cap is None:
                liquid_nav = cash + sum(tradable.values())
                positions, cash, liquid_turnover = trade(tradable, cash, target, FEE) if liquid_nav else ({}, cash, 0)
                turnover = liquid_turnover * liquid_nav / (liquid_nav + sum(locked.values()))
            else:
                positions, cash, turnover = capped_trade(tradable, locked, cash, target, issuers, issuer_cap)
            if decisions is not None:
                post_nav = cash + sum(positions.values()) + sum(locked.values())
                for isin, position in sorted((positions | locked).items()):
                    decisions.append(dict(date=day, signal_date=days[index - 1], isin=isin,
                                          issuer=issuers[isin], weight=position / post_nav,
                                          locked=isin in locked))
            for isin in tradable:
                del units[isin]
            for isin, position in positions.items():
                marks[isin] = snapshot[isin].dirty_price_rub
                units[isin] = position / marks[isin]
        nav = cash + sum(quantity * marks[isin] for isin, quantity in units.items())
        if marked_positions is not None:
            marked_positions[day] = {isin: quantity * marks[isin] for isin, quantity in units.items()}
        if concentrations is not None:
            known_groups.update((isin, bond.rating_group or "unknown") for isin, bond in snapshot.items())
            by_group = defaultdict(float)
            for isin, quantity in units.items():
                by_group[known_groups.get(isin, "unknown")] += quantity * marks[isin]
            invested_nav = sum(by_group.values())
            concentrations.append(max(by_group.values()) / invested_nav if invested_nav else 0.0)
        previous_nav = rows[-1]["nav"] if rows else 0
        daily_return = (nav - contribution) / previous_nav - 1 if previous_nav else 0
        row = dict(date=day, nav=nav, daily_return=daily_return, turnover=turnover,
                   holdings=len(units), coupon_cash=coupons,
                   principal_cash=principal, default_loss=default_loss)
        if fixed_buy_rub is not None or cash_fraction is not None:
            row.update(contribution=contribution, cash=cash)
        rows.append(row)
    return rows, losses


def run(raw, dataset, output, *, compare_hold=False):
    days, panel, events = prepare(raw, dataset)
    strategy, strategy_losses = simulate(days, panel, events, False)
    benchmark, benchmark_losses = simulate(days, panel, events, True)
    series = dict(baseline=strategy, benchmark=benchmark, key_rate=key_rate_portfolio(days, raw["rates"]))
    losses_by_label = {"baseline": strategy_losses, "benchmark": benchmark_losses}
    if compare_hold:
        series["hold_to_maturity"], losses_by_label["hold_to_maturity"] = simulate(
            days, panel, events, False, hold_to_maturity=True,
        )
    daily_universe = [dict(date=day, issues=sum(b.liquid for b in panel[day].values()),
                           basket_issues=sum(b.basket_size >= MIN_BASKET for b in panel[day].values()),
                           signals=sum(bool(b.anomaly_code) for b in panel[day].values())) for day in days]
    included = {b.secid for snapshot in panel.values() for b in snapshot.values() if b.liquid}
    summary = {k: metrics(v) for k, v in series.items()}
    for label, losses in losses_by_label.items():
        summary[label].update(coupon_cash=sum(r["coupon_cash"] for r in series[label]),
                              principal_cash=sum(r["principal_cash"] for r in series[label]),
                              default_loss=sum(row["loss"] for row in losses), default_positions=losses)
    summary["assumptions"] = dict(recovery=0, commission_bps=10, rating_proxy="BBB",
                                  min_basket_size=MIN_BASKET, minimum_recent_quotes=10,
                                  quote_lookback=20)
    summary.update(issues=sorted(included), added_issues=sorted(included - set(raw["prices"])),
                   defaults={isin: dict(date=day, source=url) for isin, (day, url) in DEFAULTS.items()
                             if isin in included}, basket_days=sum(r["basket_issues"] > 0 for r in daily_universe),
                   dates=len(days), signals=sum(r["signals"] for r in daily_universe))
    output.mkdir(parents=True, exist_ok=True)
    for label, values in series.items():
        write_csv(output / f"{label}_nav.csv", values)
    write_csv(output / "universe.csv", daily_universe)
    write_csv(output / "annual_returns.csv", [
        {"year": year, **{label: summary[label]["calendar_year_returns"][year] for label in series}}
        for year in summary["baseline"]["calendar_year_returns"]
    ])
    report = json.dumps(summary, indent=2, sort_keys=True, allow_nan=False)
    (output / "metrics.json").write_text(report + "\n", encoding="utf-8")
    print(report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("data/finmath_corporate_expanded_baseline/source.json"))
    parser.add_argument("--dataset", type=Path, default=Path("data/finmath_risky"))
    parser.add_argument("--output", type=Path, default=Path("data/finmath_risky_baseline"))
    parser.add_argument("--compare-hold", action="store_true", help="Include the hold-to-maturity strategy")
    args = parser.parse_args()
    run(json.loads(args.source.read_text(encoding="utf-8")), args.dataset, args.output, compare_hold=args.compare_hold)


if __name__ == "__main__":
    main()
