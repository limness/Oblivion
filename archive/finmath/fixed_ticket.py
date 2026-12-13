"""Buy every new anomaly with a fixed external cash contribution."""
from datetime import date
import json
from pathlib import Path

from experiments.finmath.core.baseline import calendar_year_returns, key_rate_portfolio, write_csv
from archive.finmath.historical_hold import load_history
from experiments.finmath.core.risky_baseline import simulate

TICKET = 1000
OUTPUT = Path("data/finmath_fixed_ticket")


def xirr(rows):
    end = date.fromisoformat(rows[-1]["date"])
    deposits = [(row["contribution"], (end - date.fromisoformat(row["date"])).days / 365.25)
                for row in rows if row["contribution"]]
    low, high = 0.001, 4.0
    for _ in range(60):
        factor = (low + high) / 2
        if sum(amount * factor ** years for amount, years in deposits) > rows[-1]["nav"]:
            high = factor
        else:
            low = factor
    return (low + high) / 2 - 1


def main():
    days, panel, events, rates, _ = load_history()
    purchases = []
    rows, losses = simulate(days, panel, events, False, decisions=purchases, fixed_buy_rub=TICKET)
    rate = key_rate_portfolio(days, rates)
    benchmark_nav = 0.0
    strategy_index = benchmark_index = 1.0
    contributed = 0.0
    annual = {}
    for row, rate_row in zip(rows, rate, strict=True):
        deposit = row["contribution"]
        benchmark_nav = benchmark_nav * (1 + rate_row["daily_return"]) + deposit
        contributed += deposit
        # The first purchase has no previous NAV. Measure its fee against the first contribution.
        first_purchase = deposit and contributed == deposit
        strategy_index *= row["nav"] / deposit if first_purchase else 1 + row["daily_return"]
        benchmark_index *= 1 + rate_row["daily_return"] if benchmark_nav > deposit else 1
        row.update(cumulative_contribution=contributed, cash_profit=row["nav"] - contributed,
                   key_rate_nav=benchmark_nav, twr_nav=strategy_index, key_rate_twr_nav=benchmark_index)
        year = row["date"][:4]
        if year not in annual:
            annual[year] = dict(year=year, contributed_rub=0.0, coupons_rub=0.0, default_loss_rub=0.0)
        year_row = annual[year]
        year_row["contributed_rub"] += deposit
        year_row["coupons_rub"] += row["coupon_cash"]
        year_row["default_loss_rub"] += row["default_loss"]
        year_row.update(end_nav_rub=row["nav"], key_rate_end_nav_rub=benchmark_nav)
    twr = calendar_year_returns([dict(date=r["date"], nav=r["twr_nav"]) for r in rows])
    key_twr = calendar_year_returns([dict(date=r["date"], nav=r["key_rate_twr_nav"]) for r in rows])
    reporting_years = [y for y in annual if y != "2017"]
    for year in reporting_years:
        annual[year].update(twr=twr[year], key_rate_twr=key_twr[year])
    last = rows[-1]
    summary = dict(purchases=len(purchases), issues_bought=len({r["isin"] for r in purchases}),
                   contributed_rub=contributed, final_nav_rub=last["nav"], profit_rub=last["cash_profit"],
                   coupons_rub=sum(r["coupon_cash"] for r in rows),
                   default_loss_rub=sum(loss["loss"] for loss in losses), default_positions=losses,
                   nominal_ticket_rub=TICKET, key_rate_final_nav_rub=benchmark_nav,
                   twr=strategy_index - 1, key_rate_twr=benchmark_index - 1,
                   xirr=xirr(rows), key_rate_xirr=xirr([dict(r, nav=r["key_rate_nav"]) for r in rows]))
    OUTPUT.mkdir(parents=True, exist_ok=True)
    write_csv(OUTPUT / "annual_returns.csv", [annual[y] for y in reporting_years])
    write_csv(OUTPUT / "nav.csv", rows)
    write_csv(OUTPUT / "purchases.csv", purchases)
    (OUTPUT / "metrics.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps({k: v for k, v in summary.items() if k != "default_positions"}, indent=2))


if __name__ == "__main__":
    main()
