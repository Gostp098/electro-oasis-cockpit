# Cockpit (Odoo 17 Community)

Tells a small seasonal shop what will run out, what will not sell, and what to
order. Built for the Electro Oasis final-year project (PFE).

> **Honesty note.** The Electro Oasis data is *simulated*. The results on it
> show that the logic works as designed and matches the reference scripts.
> They do **not** show how accurate the alerts would be in a real shop.

## Modes

* **Rules** (default). Expected sales come from
  last year's sales when about 13 months of history exist, otherwise from the
  owner's starter estimates. Expected arrival = promised date + the supplier's
  usual delay (80th percentile of past delays).
* **ML** (optional, off by default). Same alerts and screens. Only the two predictions change.
  Plug-in points: `season.cockpit.engine._sales_model` / `_arrival_model`,
  interfaces `core/sales.py::ExpectedSales` and `core/arrival.py::ExpectedArrival`.

## ML mode

* **Pure Python, no extra library** (Odoo's Python has no numpy/scikit-learn):
  ridge regression solved with the normal equations (`core/ml.py`).
* **Weekly sales** (`core/ml_sales.py`): one model shared by all products, each
  product's numbers divided by its own average week. 13 features: last year's
  same week and neighbours (when known), the last 4 and 8 weeks, a trend, season
  flag, month, weeks ahead. Predicts the next 4 weeks; after that, and for
  products with fewer than 8 full weeks of history, the rules are used.
* **Delay of each order** (`core/ml_delay.py`): ridge on the supplier's past
  delays (average, 80th percentile, share late, last 3, last 10, number of
  deliveries), plus the 80th percentile of the training errors so it stays
  cautious, rounded up. Suppliers with fewer than 5 deliveries stay on rules.
* **Training** (Configuration → Rules vs ML → *Train ML models now*, admin only):
  training uses everything up to 6 months before the as-of date, and the test
  uses those last 6 months. The regularisation is chosen on the last 3 months of
  the training period before the test is looked at. The stored model is the one
  that was tested (it has not seen the last 6 months). Every training run creates
  a new version (`sales-N`, `delay-N`); the alerts record the version they used.
* **Switching on**: two on/off switches in Settings (administrators), one for
  sales and one for delays. Alerts are recalculated as
  soon as a switch changes. The administrator chooses Rules or ML for sales and for
  delays separately in the settings. ML can be chosen only if a model has been
  trained and the shop has at least *ML minimum months* (default 24) of sales.
  Nothing ever switches on its own.

### Results on the simulated data (as of 2026-11-30, test 2026-05-31 → 2026-11-30)

| | ML | Rules |
| --- | --- | --- |
| Weekly sales, WAPE (lower is better) | 73.7 % | 89.1 % |
| Weekly sales, bias | −35.1 % (too low) | +13.7 % |
| Delay, mean absolute error | 3.65 days | 3.57 days |
| Delay, orders arrived by the predicted day | 75 % | 78 % |

ML sales error is lower for every category, but ML **predicts too low**,
mostly for slow all-year products (bias −60 to −70 % for small appliances and
heaters). With ML switched on as of 2026-11-30, two heater stock-out alerts
disappear and three dead-stock alerts appear for slow products: these changes
come from the under-forecast. ML delays are no better than the rules. The
validation bias had the opposite sign (+28 %), so the model is not stable. On
this data, **I recommend staying on rules**. These numbers say how the methods
compare on simulated data, not how they would do in a real shop.

## Structure

| Path | Role |
| --- | --- |
| `core/` | Plain Python, no Odoo: calendar, numeric helpers (`stats.py`), the two predictions, the five alerts, the Statistics page calculations (`shop_stats.py`) |
| `models/data_loader.py` | Loads data **as of** a date, with grouped SQL queries |
| `models/engine.py` | Runs the calculation, then creates, updates and closes alerts |
| `models/alert.py` | Alert record, review, French or English explanation |
| `models/settings.py` | Settings, season calendar, starter estimates |
| `models/ml_model.py` | Trained ML versions, training, rules-vs-ML comparison |
| `models/dashboard.py` | Dashboard data ("what to do today") and supplier reliability |
| `models/cover.py` | Stock screen: one status rule and colours shared with the dashboard |
| `models/stats.py` | Statistics page: grouped SQL queries, calls `core/shop_stats.py` |
| `models/po_wizard.py` | Draft purchase order window, from an alert or from a product |
| `tests/` | `test_core.py` (pure calculation), `test_engine.py` (through Odoo), `test_ml.py` and `test_ml_runtime.py` (ML), `test_digest.py`, `test_discount.py`, `test_stats.py` (Statistics page) |

## Screens

Visible name **Cockpit** (technical name `season_cockpit`, unchanged). Same rules on
every screen: product or supplier first, then status, key numbers, dates, actions
last; red = act now, orange = to watch, green = fine, grey = information, always
with a word; most urgent first; one main button, starting with a verb.

* **Dashboard**: *To do today* (orders to place and stock to sell off, with
  urgency, amount at stake and one button), shortest stock (5), other alerts.
* **Alerts**: Urgency (Act now / To watch / For information), At stake, Your opinion.
* **Stock**: status of every stored product (Out of stock, Act now = less stock
  than the watch period, To watch = under 28 open days, Fine, No sales expected),
  days of stock left in open days, units in stock and on order.
* The dashboard card *To check* lists, one sentence each, the supplier and data
  alerts (with the order or alert to open) and the products with no history and
  no estimate; the estimates list opens from there (it has no menu item of its own).
* **Statistics**, **Discounts**;
  Configuration: Settings, Season calendar, Rules vs ML (administrators).

## Statistics page

Period: this month, last 3 or 12 months, or custom; it always ends at the "as of"
date at the latest. Category filter (sub-categories included). Compared with the
same dates one year earlier when the data covers that period (the data starts on
2 December 2024). Each number opens the records behind it when the user may read
them: owners have no Sales rights, so for them sales figures are not links.

| Figure | Formula |
| --- | --- |
| Orders counted | Sales orders in state *sale* or *done*, dated in the period (shop time). Purchase orders in state *purchase* or *done*, by confirmation date (else order date) |
| Sales | Σ line subtotal, **tax excluded**, after line discounts, minus returns at their sale price |
| Units sold | Units ordered − units returned |
| Cost | Cost recorded on the stock valuation of each delivery (up to the as-of date). Units with no recorded cost use today's product cost: margin labelled **estimated** |
| Gross margin | Sales − cost. Products with cost 0: **cost missing**, left out of the margin and of the margin ranking |
| Margin rate | Margin ÷ sales × 100 |
| Purchases | Σ purchase line subtotal, tax excluded |
| Stock value | Stock at the end of the period (same figure as the Stock screen) × product cost |
| Change | (period − same period last year) ÷ last year × 100 |
| Hero products | Top 5 by margin (default), sales or units, with one sentence on the first |
| Sold below cost | Σ (cost − sale) on the lines sold below cost: the only real loss |
| Unsold stock | The open dead-stock alerts and their money tied up (same figures as Alerts) |
| Missed sales (stock-outs) | Open days that started with no stock × units sold per in-stock open day in the same period × average sale price. Seasonal products: in season and off season separately. Only with at least 20 in-stock open days. An estimate |
| Orders on the way | Confirmed, not fully received by the as-of date; late if the planned date has passed |

The three "losing money" figures are never added together. *Order* buttons open
the draft purchase order window for the product (supplier and quantity
suggested, editable, draft only); if a draft for that product exists it is opened
instead.

**Limits.** Simulated data: every real product is sold at its list price, costs
80 % of it and is never sold below cost, so every margin is 20 % and the rankings
by margin and by sales look alike; nothing is returned and nothing is invoiced.
In this data each delivery happens on its order day, so "sales by order date"
(this page) and "sales by delivery date" (the alerts) give the same numbers; in a
real shop they could differ by a few days at month ends. Missed sales assume
demand was the same on out-of-stock days as on in-stock days of the same season.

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
* Sales (for the forecasts and alerts) are deliveries to customers net of returns,
  on the day of the move. The Statistics page counts confirmed orders by order date.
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

52 tests. Each test creates its own small data inside a transaction that is
rolled back: nothing is left in the database. (Odoo's purchase order numbers are
not rolled back, so a test that creates an order uses up one number.)

## Weekly summary by email (n8n)

Odoo prepares the whole email (recipients, French subject, HTML and text body)
and POSTs it as JSON to an n8n webhook; n8n only sends it.

* **Button** "Envoyer le résumé maintenant": settings (administrators).
* **Every week** (optional): switch on "Send every week automatically"; an hourly
  job sends once on the digest day from the digest time (shop time).
* **Settings**: users to notify (they need an email address), language,
  n8n webhook URL, optional secret sent in the `X-Season-Cockpit-Token` header.
  The URL and secret are typed in Odoo by the administrator, never in the code.
* **n8n workflow**: import `tools/n8n/season_cockpit_digest.json`
  (Webhook → Send Email → Respond to Webhook). In n8n: create a *Header Auth*
  credential (name `X-Season-Cockpit-Token`, value = the secret) for the Webhook
  node, an SMTP credential and a sender address for the Send Email node, then
  activate the workflow and copy its **production** URL into the Odoo settings.
* **n8n in Docker**: `electro_oasis_automation/docker-compose.yml` runs n8n (port 5678)
  and Mailpit (fake mailbox, http://localhost:8025; SMTP host `mailpit`, port 1025).
  n8n 2+ "publishes" workflows instead of activating them; use the production
  URL (`/webhook/...`), not the test URL (`/webhook-test/...`).
* **Tested**: Odoo side with automated tests (HTTP call replaced by a fake) and
  end to end with n8n 3.4.4 in Docker + Mailpit on 2026-12-22 (email received). Not
  tested with Gmail (SMTP smtp.gmail.com:465 SSL, Google app password typed in the
  n8n credential, sender = the Gmail address): email received. Other n8n versions may need the node versions
  in the workflow file adjusted.

## Discount action (dead stock)

* **Setup at install** (user decision 2026-12-22): Odoo's *Pricelists* feature is
  switched on and one standard price list "Prix public" is created. All customers
  use it by default for **new** sales orders; existing orders are not touched.
  Outside a discount, prices are unchanged.
* **"Proposer une remise"** on a dead-stock alert (alert form, dashboard and Statistics): a
  window shows the normal price, the cost, the extra units, a suggested discount
  and a comparison of 10-50 % (price, margin per unit, money if the extra units
  sell). Nothing is created before "Créer la remise".
* **Created for real**: a dated price rule (product.pricelist.item, -X % on the
  product, from day A to day B included, shop time) in the standard price list.
  Sales orders dated in the period get the discounted price automatically.
  "Annuler la remise" deletes the rule; the discount record stays for history.
* **Guards**: at most *Maximum discount* (default 40 %), never below cost unless
  allowed in the settings, no two discounts on the same product over the same days.
* **Suggested percentage = a stated rule of thumb, not a prediction**: stock + on
  order under 2x expected sales -> 10 %, under 3x -> 20 %, more -> 30 %, then
  capped. The simulated history has no price changes, so the effect of a
  discount on sales **cannot be learned** from it. On this data every product
  costs 80 % of its price, so 20 % is the deepest discount at or above cost.
* **Effect measured afterwards** from real sales: units per open day during the
  discount against the 28 days before, change in %, stock now (menu Remises).
  The dead-stock alert itself still uses the normal expected sales.
