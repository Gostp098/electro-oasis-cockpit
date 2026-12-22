# Usage (read-only):  python odoo-bin shell -c odoo.conf -d Electro_Oasis --no-http < tools/ml_backtest.py
# Read-only ML backtest with model choice on a validation period (Mar-May 2026), then one test (Jun-Nov 2026).
env.cr.execute("SET TRANSACTION READ ONLY")
from datetime import date
from odoo.addons.season_cockpit.core import ml_sales, ml_delay
from odoo.addons.season_cockpit.core.calendar import OpenCalendar
L = env["season.cockpit.loader"]; S = env["season.cockpit.settings"]._get()
END, TRAIN_END, TEST_START = date(2026, 11, 30), date(2026, 5, 31), date(2026, 6, 1)
VAL_TRAIN_END, VAL_START = date(2026, 2, 28), date(2026, 3, 1)
params = S._params(END); cal = OpenCalendar(params.closed_weekdays)
inputs = L._load_inputs(END)
products = [p for p in inputs.products if p.history_start]
ALPHAS = (0.1, 1.0, 10.0, 100.0)

def line(tag, res):
    a, b = ml_sales.error_summary(res, "ml"), ml_sales.error_summary(res, "rules")
    return f"{tag}: rows {a['rows']} | ML WAPE {a['wape']:.1%} bias {a['bias']:+.1%} | RULES WAPE {b['wape']:.1%} bias {b['bias']:+.1%}"

print("SALES - validation (train to 2026-02-28, validate Mar-May 2026)")
best = None
for alpha in ALPHAS:
    _m, n, res = ml_sales.backtest(products, cal, VAL_TRAIN_END, VAL_START, TRAIN_END, alpha=alpha)
    w = ml_sales.error_summary(res, "ml")["wape"]
    print("  alpha", alpha, "train", n, line("", res))
    if best is None or w < best[1]:
        best = (alpha, w)
print("  chosen alpha", best[0])
model, n, res = ml_sales.backtest(products, cal, TRAIN_END, TEST_START, END, alpha=best[0])
print("SALES - TEST (train Dec 2024 - May 2026, test Jun - Nov 2026), train rows", n)
print("  ", line("all", res))
for h in ml_sales.HORIZONS:
    print("  ", line("h=%s" % h, [r for r in res if r["h"] == h]))
groups = {}
for r in res:
    groups.setdefault(r["product"].code.split("-")[0], []).append(r)
for g, rs in sorted(groups.items()):
    print("  ", line("%-6s units %5.0f" % (g, sum(r["actual"] for r in rs)), rs))
print("  coef", [(f, round(c, 3)) for f, c in zip(ml_sales.FEATURES, model.ridge.coef)])

rows = L._order_rows()
def dline(tag, res):
    a, b = ml_delay.delay_summary(res, "ml"), ml_delay.delay_summary(res, "rules")
    return f"{tag}: n {a['rows']} | ML MAE {a['mae']:.2f} on-time {a['covered']:.0%} days-late-after {a['late_after']:.2f} avg {a['avg']:.1f} | RULES MAE {b['mae']:.2f} on-time {b['covered']:.0%} days-late-after {b['late_after']:.2f} avg {b['avg']:.1f}"
print("\nDELAY - validation")
best = None
for alpha in ALPHAS:
    _m, n, res_v = ml_delay.backtest(rows, params, date(2024, 12, 1), VAL_TRAIN_END, VAL_START, TRAIN_END, alpha=alpha)
    mae = ml_delay.delay_summary(res_v, "ml")["mae"]
    print("  alpha", alpha, "train", n, dline("", res_v))
    if best is None or mae < best[1]:
        best = (alpha, mae)
print("  chosen alpha", best[0])
dm, n, dres = ml_delay.backtest(rows, params, date(2024, 12, 1), TRAIN_END, TEST_START, END, alpha=best[0])
print("DELAY - TEST, train orders", n, "offset", round(dm.offset, 2))
print("  ", dline("all", dres))
for pid in sorted({r["order"].partner_id for r in dres}):
    print("  ", dline("%-26s" % inputs.partners.get(pid, pid)[:26], [r for r in dres if r["order"].partner_id == pid]))
print("  coef", [(f, round(c, 2)) for f, c in zip(ml_delay.FEATURES, dm.ridge.coef)])
env.cr.rollback()
