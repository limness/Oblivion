# FinMath runners

Run from the repository root.

| Step | Command | Output |
| --- | --- | --- |
| Dataset | `python -m experiments.finmath.dataset --download` | Downloads missing MOEX quotes, bond payments, CBR rates and OFZ curves. Omit `--download` to check the cache. |
| Baseline | `python -m experiments.finmath.portfolio` | Daily NAV and purchases in `data/finmath_half_indices/`. |
| Hypotheses | `python -m experiments.finmath.hypotheses` | H1–H3, joint Holm-adjusted tests, trajectories and figures. |

Install dependencies with `python -m pip install -r requirements.txt -r experiments/finmath/requirements-research.txt`. On macOS, the XGBoost wheel may require `brew install libomp`.

Historical constituent selections, dated issue ratings and calibration ISINs are in [dataset/fixtures](dataset/fixtures/). The downloader reuses cached files and fills missing inputs. Provider revisions can affect re-created snapshots. If your network uses a custom TLS CA, set `REQUESTS_CA_BUNDLE` to the trusted bundle before downloading.

Hypothesis outputs are in `data/finmath_half_indices/math_experiments/pre_2022/`. Read `results.json` for H1/H2, `h3_results.json` for H3 and `finmath_joint_tests.json` for the joint test results. Figures are generated under `data/figures/` and `output/charts/`.

Shared code lives in [core](core/). Earlier optional experiments are in [archive/finmath](../../archive/finmath/). The individual commands printed in the PDF still work.

[Results and decisions](../../README.md#5-results)

## Live app

Install the app dependencies and the brokerage SDK:

```sh
python -m pip install -r requirements.txt
python -m pip install t-tech-investments --index-url https://opensource.tbank.ru/api/v4/projects/238/packages/pypi/simple
```

Set `TINKOFF_TOKEN` in a local `app_secrets.py`. Run `python main.py` and open [localhost:8000](http://127.0.0.1:8000).
