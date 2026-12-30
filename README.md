# ustrade: US-stock strategy lab and paper-trading system (showcase snapshot)

> 한국어: [README.ko.md](README.ko.md)

## What this is

This is my personal system for developing, validating, and running US-equity
trading strategies. It has two parts. The first is a backtest lab: a strategy
is defined once (`generate_signals`/`generate_weights`) and run through three
independent engines (a vectorized runner, `backtrader`, `vectorbt`), so I can
cross-check results between implementations. The second is a live loop
(selection → risk overlay → guardrail → execution) that runs unattended
against a paper broker. It also has a real broker adapter for Toss Securities'
Open API (US stocks), in case live trading is ever enabled. Real-money trading
is **not** enabled in this build. Since 2026-08-09 the system has run
unattended paper trading on a VM. I published this repo to show how I work
with Claude Code on a multi-month project, and I am not selling a strategy.

## Performance caveat: lower your expectations

The Sharpe/MDD/return numbers that appear in [README.ko.md](README.ko.md) and
in the backtest tooling are **hypothetical, in-sample backtest results**. They
are not a live track record or a promise of future returns.

- The numbers are biased upward. Universes are static lists of *today's*
  constituents, so delisted/failed tickers are silently absent (survivorship
  bias). Slippage, bid/ask spread, and taxes (Korean tax on overseas
  stock gains, US dividend withholding) are not modeled. Realized net returns would be materially lower
  than reported figures.
- Selection bias makes this worse, especially for the `sp100` universe.
  Today's index members are the stocks that already won, so a momentum
  backtest over that list leaks future information into the past.
  Concentrated portfolios (top-3) amplify this into non-repeatable numbers.
- Paper/small-size verification is required before any real trade. The system
  treats "unattended automation + a bug" as equivalent to a real loss, and the
  guardrail layer (below) is only the last line of defense.

What I got out of the project is mostly methodology: parameter overfitting is
measurable via train/test rank correlation, volatility targeting is the
cheapest way to cut drawdown, and stop-losses hurt a momentum strategy. I make
no claim about absolute returns.

## How Claude Code is used

I am a chemical engineering undergraduate, not a professional developer. I
designed and iterated on this whole system with Claude Code as the primary
development partner. That covers architecture decisions, implementation, test
suites (34 suite files plus 6 pytest files under `tests/`), the "desk" memory
structure described below, adversarial dual-team code reviews before merging
risk-relevant changes, deploy scripts, and VM operations for the unattended
paper-trading run. It also covers debugging production incidents. In one case,
a Windows Task Scheduler env-variable caching bug silently disabled a
fundamentals filter for three days (documented in `README.ko.md`). Commits
carry `Co-Authored-By: Claude` trailers.

`archive/reviews/20260622_122457_dualteam/FINAL_SYNTHESIS.md` is one example of
the review process. Two adversarial review teams (one framed as a red team
hunting for order-path, guardrail, and silent-failure bugs) audit a change
independently, and their findings are synthesized before anything ships to the
live-trading path.

## Architecture

```
data.py                 yfinance download + CSV cache
universe.py              stock baskets (megacap/tech/diversified/sp100/sp500/growth)
strategies/              generate_signals(df) [single-ticker] or
                         generate_weights(panel) [portfolio] — one definition
engines/
  simple_runner.py       lightweight vectorized backtest
  bt_runner.py            backtrader (event-driven, closest to live)
  vbt_runner.py            vectorbt (fast parameter sweeps)
  portfolio_runner.py     multi-asset: drift, turnover, fees, benchmark
  risk_runner.py          risk overlay: regime filter, vol targeting, stop-loss
broker/
  base.py                 BaseBroker ABC + data models (Order/Position/Quote)
  paper.py                 PaperBroker — simulated fills, exercises the live path
  toss.py                  TossBroker — Toss Securities Open API adapter (US-only)
  managed.py               ManagedBroker — a "managed sleeve" that keeps the bot's
                            trades from touching pre-existing holdings in the account
  guardrail.py             KillSwitch — unattended safety limits (persisted state)
live_engine.py             run_once(): selection -> risk -> guardrail -> execution
run_live.py                 daily entry point (cron/Task Scheduler), journals + alerts
run_exit.py                 intraday exit checks (trend-break / stop-loss rules)
personas.py                 12 paper-trading personas (strategy presets, see below)
llm/                        `opus` persona: Claude reads a data packet + charts and picks
                            names, weights and total exposure; caps, regime
                            and kill switch stay in code
experiment.py               experiment identity: hashes code + config, one folder per version
paper_workflow.py           paper v3: immutable decision first, fill on a later observable minute
paper_observation.py        valuation snapshots with data-quality flags
paper_comparison.py         refuses persona comparisons whose data is not comparable
sweep.py / walkforward.py   overfitting diagnostics (train/test grid, rolling OOS)
backtest_risk.py            risk-layer ablation studies
eval_factor.py               cross-sectional factor IC validation
tools/                       deploy scripts, VM watchdogs, sp500 refresh
dashboard/                   local web dashboard for run history / NAV
```

`personas.py` defines 12 paper-trading configurations for comparing investing
philosophies from the same starting capital. There are base personas
(`buffett`, `wood`, `oneil`, `canslim_rdcf`, `livermore`, `chartist`,
`livermore_swing`), an LLM persona (`opus`, added 2026-10-29), and
controlled-comparison variants (`buffett_v2`, `oneil_daily`, `livermore_ctl`,
`chartist_ctl`) that isolate a rule change or a curation-bias effect from the
base persona.

The `opus` persona decides what to hold, the weights, and total exposure
(0.30 to 1.00). During the session it can also trim, exit or add. The SPY
200-day regime gate, the kill switch and the guarded broker are the same code
every other persona runs through. If a model call fails or goes over budget,
the persona keeps its current holdings, unless the regime gate is off, in which
case the code still moves it to cash.

## The house/desk structure

Skills and scripts are stateless: after a screener has run 100 times, the
101st run still knows nothing about what the first 100 learned. To keep those
lessons, this repo is organized as one operating "house" with five desks
(`desks/research`, `strategy`, `risk`, `execution`, `performance`). Each desk
has a `soul.md` (what it owns, what counts as done, what escalates to a
human), and an append-only `memory.md`. Quarterly goals for all five are in
`desks/GOALS.md`.

No desk grades its own work. Research output is reviewed by strategy, strategy
by risk, and risk by performance. A rejection is written back to the author
desk's `memory.md` with a reason, because unrecorded rejections get repeated.
See `desks/README.md` for the full rationale and the review-pair table.
`HOUSE.md` is the compiled operating rulebook (universe definitions, risk
limits, kill-switch rules, current experiment status). It is read before every
trading session so that limits don't have to be re-derived from code each time.

`docs/paper-trading-dod.md` is a finite, checkable definition-of-done list
that the paper-trading environment had to clear before the first 12-week experiment
was allowed to start. A completion claim is not enough for an item;
each one needs a stated verification method. Adding an item to the list counts
as delaying completion.

## Status

The system currently does paper trading only, on a VM. The Toss adapter has
placed real orders once: on 2026-06-22 I bought one share as a manual test and
sold it the same day. It has not traded real money since.

The first experiment to run on the VM (`HOUSE.md` §B v2.2, the fourth
registration of the same plan: canslim over sp100,
top_n = 5, 2026-08-09 → 2026-11-01) was superseded before its window closed.
Since 2026-09-09 the fleet runs as **paper v3**: any change to the code that
affects trading starts a new experiment folder with a fresh $100,000 book, and
results from different versions are never joined. The version current in this
snapshot is `paper-v3-12`; `HOUSE.md` records why each version was cut,
and some versions also have a `docs/paper-v3-*-update.md`. Under that rule, frequent fixes
kept resetting the clock, so no 12-week window has completed and this repo
makes no performance claim.

An hourly "deadman" watch (`tools/paper_watch.py`) pages if the daily run
doesn't show up within its window. The judgment framework has an operating gate
(no-show rate, kill-switch trips, journal integrity), a risk gate (max drawdown
≤ 20%), and a performance verdict (t-statistic vs. SPY, with an "undecided,
extend the window" branch). It says explicitly that this experiment cannot
establish statistical significance for the strategy's edge in any practical
timeframe.

This repo is a periodic snapshot of a private repository (244 commits,
2026-06-24 → 2026-12-30) and does not include the full history. Secrets were
never committed (`.gitignore` excludes `*.key`/`.env`/`*.pem`, plus runtime
state/log/cache dirs), and operational identifiers (the VM's hostname and
Tailscale IP, PC names, usernames) are replaced with placeholders such as
`<vm-host>`. The snapshot leaves out raw deployment logs from the 2026-10-28
audit, weekly market notes after July (three from July are
included), trained models, the sibling project whose `engine/funda.py` the
`canslim` strategies import, proprietary data feeds, account
credentials, a working FMP API key (historical fundamentals backtesting needs
one), and point-in-time index constituent data (removing survivorship/selection
bias would need a paid data source, which is out of scope for a personal
project).

## Running it

```bash
python -m venv .venv && .venv/Scripts/activate   # or source .venv/bin/activate
pip install -r requirements.txt

python backtest.py --ticker AAPL --strategy ma_cross --engine simple
python backtest.py --ticker NVDA --strategy momentum --engine all --start 2018-01-01
```

34 test suite files live under `tests/` (`tests_stage1.py` … `tests_stage8.py`,
plus feature suites like `tests_canslim.py`, `tests_opus.py`,
`tests_paper_integrity.py`), next to 6 plain pytest files (`test_*.py`).
`tools/run_tests.py` runs the 22 suites that gate a deploy. A fresh clone does
not have the private fundamentals engine, so the `canslim` strategies and their
tests cannot run there; set `USTRADE_CI=1` to run the other 21. The dashboard
tests also need `fastapi` and `uvicorn`.

```bash
pip install -e ".[dev]" fastapi uvicorn
USTRADE_CI=1 python tools/run_tests.py
```

`pytest -q` only collects `test_suites.py`, which wraps the backtest and feature
suites and includes `canslim`, so it reports a failure without that engine. The
6 `test_*.py` files have to be passed to pytest by path.

## Korean documentation

The full design rationale, a walkthrough of the backtest tooling, and the Toss
live-trading checklist are in [README.ko.md](README.ko.md).

## License

MIT, see [LICENSE](LICENSE).
