# Season Cockpit (Odoo 17 Community)

Tells a small seasonal shop what will run out, what will not sell, and what to
order. Built for the Electro Oasis final-year project (PFE).

> **Honesty note.** The Electro Oasis data is *simulated*. The results on it
> show that the logic works as designed and matches the reference scripts.
> They do **not** show how accurate the alerts would be in a real shop.

## Modes

* **Rules** (default, the only mode built so far). Expected sales come from
  last year's sales when about 13 months of history exist, otherwise from the
  owner's starter estimates. Expected arrival = promised date + the supplier's
  usual delay (80th percentile of past delays).
* **ML** (later). Same alerts and screens. Only the two predictions change.
  Plug-in points: `season.cockpit.engine._sales_model` / `_arrival_model`,
  interfaces `core/sales.py::ExpectedSales` and `core/arrival.py::ExpectedArrival`.

## Structure

| Path | Role |
| --- | --- |
| `core/` | Plain Python, no Odoo: calendar, statistics, the two predictions, the five alerts |
| `models/data_loader.py` | Loads data **as of** a date, with grouped SQL queries |
| `models/engine.py` | Runs the calculation, then creates, updates and closes alerts |
| `models/alert.py` | Alert record, review, French or English explanation |
| `models/settings.py` | Settings, season calendar, starter estimates |
| `tests/` | `test_core.py` (pure calculation), `test_engine.py` (through Odoo) |

## "As of" rule

Everything uses only what was known at the end of the as-of day, in shop time
(company timezone, else Africa/Tunis):

* stock = done stock moves up to then;
* an order is *open* if it was confirmed by then and not fully received by
  then. An order received later still counts as open, and its later receipt
  date is never used;
* a supplier's delay history = orders whose first receipt was on or before
  that day.

## Alerts and their scores

| Alert | Source of the logic | Score |
| --- | --- | --- |
| Stock running out | `replay_alerts.py` (projection over 24 open days, horizon in calendar days) | Estimated **sales** at risk in TND (units short until the next expected arrival × sale price; with no order on the way, until the end of the horizon) |
| Order-by date | `fix_alerts_2_and_4.py` + specification | Sales at risk in TND (season need − stock − on order) × sale price |
| Dead stock | `fix_alerts_2_and_4.py` (counts stock on order) | Stock left over at cost in TND: (stock + on order − expected sales) × cost |
| Supplier reliability drop | `replay_other_alerts.py` | Increase of the late share, in points |
| Data quality | specification (no script) | none (0) |

## Choices that are assumptions (not in the scripts or the specification)

* Dead stock is applied to **all** products, but seasonal products are only
  judged **during** their season (otherwise every heater would be "dead" in July).
* Order-by date with several suppliers: one alert per product and season. The
  supplier is the cheapest one whose minimum quantity fits the shortfall and
  whose order-by date has not passed; else the one with the latest date. The
  other suppliers' dates are listed in the explanation.
* A starter estimate counts as "missing" when both numbers are 0 or empty.
* The 28-day correction of starter estimates starts once the product has 28
  open days since its first stock move.
* Sales are deliveries to customers net of returns, on the day of the move.
* Data-quality "overdue order" means: promised date before the as-of date and
  still not fully received.
* The 80th percentile copies numpy's default (linear) method, so that rounding
  up gives the same days as the scripts.

## Reference comparison (simulated data, run as of each date)

All seven reference checks match: stock-outs on 2026-06-01, 2026-07-15 and
2026-09-01; usual delays on 2026-09-01; order-by dates for 1 May 2026 as of
2026-01-15; dead stock of air conditioners and fans on 2026-09-01; supplier
reliability drops.

## Running the tests

```
odoo-bin -c odoo.conf -d <db> -u season_cockpit --test-enable --test-tags season_cockpit --stop-after-init
```
