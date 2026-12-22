"""Load the simulated 24-month history into Odoo 17 (database Electro_Oasis) over XML-RPC.

Password is read from an environment variable, never typed in a file:
  Windows (PowerShell):  $env:ODOO_PASSWORD="your_password"
  Linux / macOS:         export ODOO_PASSWORD="your_password"

Usage (always start small):
  python load_history_to_odoo.py --phase opening
  python load_history_to_odoo.py --phase purchases --limit 3
  python load_history_to_odoo.py --phase sales --limit 3
  python load_history_to_odoo.py --phase check
Then re-run purchases and sales without --limit (already loaded orders are skipped).
"""
import argparse, os, sys, time, xmlrpc.client
import pandas as pd

D = "data/"
ap = argparse.ArgumentParser()
ap.add_argument("--url", default="http://localhost:8069")
ap.add_argument("--db", default="Electro_Oasis")
ap.add_argument("--user", default="admin")
ap.add_argument("--phase", required=True, choices=["opening", "purchases", "sales", "check"])
ap.add_argument("--limit", type=int, default=0, help="only load the first N orders (for testing)")
ap.add_argument("--continue-on-error", action="store_true")
a = ap.parse_args()

pwd = os.environ.get("ODOO_PASSWORD")
if not pwd:
    sys.exit("Set the ODOO_PASSWORD environment variable first.")
uid = xmlrpc.client.ServerProxy(f"{a.url}/xmlrpc/2/common").authenticate(a.db, a.user, pwd, {})
if not uid:
    sys.exit("Login failed: check URL, database name, user and password.")
_m = xmlrpc.client.ServerProxy(f"{a.url}/xmlrpc/2/object", allow_none=True)

def call(model, method, *args, ctx=None, **kw):
    if ctx: kw["context"] = ctx
    return _m.execute_kw(a.db, uid, pwd, model, method, list(args), kw)

def ts(d, hour="09:00:00"):
    return f"{d} {hour}"

# ---- lookups -------------------------------------------------------------
prod_tbl = pd.read_csv(D + "3_products.csv")
code2name = dict(zip(prod_tbl["Internal Reference"], prod_tbl["Name"]))
pid = {}
for code in code2name:
    r = call("product.product", "search", [("default_code", "=", code)], limit=1)
    if not r: sys.exit(f"Product {code} not found in Odoo. Import 3_products.csv first.")
    pid[code] = r[0]
wh = call("stock.warehouse", "search_read", [], fields=["lot_stock_id"], limit=1)[0]
stock_loc = wh["lot_stock_id"][0]

def fix_dates(picking_id, when, planned=None):
    vals = {"date_done": when}
    call("stock.picking", "write", [picking_id], vals)
    moves = call("stock.move", "search", [("picking_id", "=", picking_id)])
    call("stock.move", "write", moves, {"date": when})
    lines = call("stock.move.line", "search", [("picking_id", "=", picking_id)])
    if lines: call("stock.move.line", "write", lines, {"date": when})

def validate(picking_id):
    res = call("stock.picking", "button_validate", [picking_id])
    if isinstance(res, dict):   # a wizard was returned (backorder / immediate transfer)
        print(f"   ! picking {picking_id}: validation returned a wizard {res.get('res_model')} - not handled")
        return False
    return True

def run(items, fn, label):
    t0 = time.time()
    for n, item in enumerate(items, 1):
        try:
            fn(item)
        except Exception as e:
            print(f"ERROR on {item[0] if isinstance(item, tuple) else item}: {str(e)[:300]}")
            if not a.continue_on_error: sys.exit("Stopped. Fix the error or use --continue-on-error.")
        if n % 25 == 0: print(f"{label}: {n}/{len(items)}  ({int(time.time()-t0)}s)")
    print(f"{label}: done, {len(items)} processed")

# ---- phases --------------------------------------------------------------
if a.phase == "opening":
    op = pd.read_csv(D + "out_opening_stock.csv")
    quants = []
    for r in op.itertuples():
        q = call("stock.quant", "create",
                 {"product_id": pid[r.code], "location_id": stock_loc, "inventory_quantity": float(r.opening_qty)},
                 ctx={"inventory_mode": True})
        quants.append(q)
    call("stock.quant", "action_apply_inventory", quants, ctx={"inventory_mode": True})
    mv = call("stock.move", "search", [("is_inventory", "=", True)])
    call("stock.move", "write", mv, {"date": "2024-12-01 08:00:00"})
    ml = call("stock.move.line", "search", [("move_id", "in", mv)])
    if ml: call("stock.move.line", "write", ml, {"date": "2024-12-01 08:00:00"})
    print(f"Opening stock set for {len(quants)} products.")

elif a.phase == "purchases":
    po = pd.read_csv(D + "out_purchase_orders.csv")
    vend = {}
    for v in po["vendor"].unique():
        r = call("res.partner", "search", [("name", "=", v)], limit=1)
        if not r: sys.exit(f"Vendor '{v}' not found. Import 2_vendors.csv first.")
        vend[v] = r[0]
    done_refs = {x["partner_ref"] for x in call("purchase.order", "search_read",
                 [("partner_ref", "like", "SIM-P")], fields=["partner_ref"])}
    groups = [(ref, g) for ref, g in po.groupby("po_ref", sort=True) if "SIM-" + ref not in done_refs]
    if a.limit: groups = groups[:a.limit]
    print(f"{len(groups)} purchase orders to load")

    def load_po(item):
        ref, g = item
        first = g.iloc[0]
        lines = [(0, 0, {"product_id": pid[r.code], "name": code2name[r.code], "product_qty": float(r.qty),
                         "price_unit": float(r.unit_price), "date_planned": ts(r.promised_date)})
                 for r in g.itertuples()]
        po_id = call("purchase.order", "create", {"partner_id": vend[first.vendor], "partner_ref": "SIM-" + ref,
                     "date_order": ts(first.order_date), "order_line": lines})
        call("purchase.order", "button_confirm", [po_id])
        call("purchase.order", "write", [po_id], {"date_order": ts(first.order_date), "date_approve": ts(first.order_date)})
        if bool(first.received):
            for pk in call("purchase.order", "read", [po_id], fields=["picking_ids"])[0]["picking_ids"]:
                if validate(pk): fix_dates(pk, ts(first.receipt_date, "10:00:00"))
    run(groups, load_po, "purchases")

elif a.phase == "sales":
    so = pd.read_csv(D + "out_sales_orders.csv")
    cust = {}
    for name in so["customer"].unique():
        r = call("res.partner", "search", [("name", "=", name)], limit=1)
        cust[name] = r[0] if r else call("res.partner", "create", {"name": name})
    done_refs = {x["client_order_ref"] for x in call("sale.order", "search_read",
                 [("client_order_ref", "like", "SIM-S")], fields=["client_order_ref"])}
    groups = [(ref, g) for ref, g in so.groupby("so_ref", sort=True) if "SIM-" + ref not in done_refs]
    if a.limit: groups = groups[:a.limit]
    print(f"{len(groups)} sales orders to load")

    def load_so(item):
        ref, g = item
        first = g.iloc[0]
        lines = [(0, 0, {"product_id": pid[r.code], "product_uom_qty": float(r.qty), "price_unit": float(r.unit_price)})
                 for r in g.itertuples()]
        so_id = call("sale.order", "create", {"partner_id": cust[first.customer], "client_order_ref": "SIM-" + ref,
                     "date_order": ts(first.date), "order_line": lines})
        call("sale.order", "action_confirm", [so_id])
        call("sale.order", "write", [so_id], {"date_order": ts(first.date)})
        for pk in call("sale.order", "read", [so_id], fields=["picking_ids"])[0]["picking_ids"]:
            if validate(pk): fix_dates(pk, ts(first.date, "17:00:00"))
    run(groups, load_so, "sales")

elif a.phase == "check":
    exp = pd.read_csv(D + "out_expected_end_stock.csv")
    bad = 0
    for r in exp.itertuples():
        q = call("product.product", "read", [pid[r.code]], fields=["qty_available"])[0]["qty_available"]
        if abs(q - r.expected_on_hand_end) > 0.01:
            bad += 1; print(f"MISMATCH {r.code}: Odoo {q} vs expected {r.expected_on_hand_end}")
    print("All 24 products match the simulation." if not bad else f"{bad} products differ.")
