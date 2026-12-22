"""Load the simulated 24-month history into Odoo 17 (database Electro_Oasis)."""
import argparse, os, sys, time, xmlrpc.client
import pandas as pd
from dotenv import load_dotenv

# Load the .env file!
load_dotenv()

D = "data/"
ap = argparse.ArgumentParser()
ap.add_argument("--url", default=os.getenv("ODOO_URL", "http://localhost:8069"))
ap.add_argument("--db", default=os.getenv("ODOO_DB", "Electro_Oasis"))
ap.add_argument("--user", default=os.getenv("ODOO_USER", "admin"))
ap.add_argument("--phase", required=True, choices=["opening", "purchases", "sales", "check"])
ap.add_argument("--limit", type=int, default=0, help="only load the first N orders (for testing)")
ap.add_argument("--continue-on-error", action="store_true")
a = ap.parse_args()

pwd = os.getenv("ODOO_PASSWORD")
if not pwd:
    sys.exit("ODOO_PASSWORD not found in .env file.")

print(f"Connecting to {a.url} (DB: {a.db}) as {a.user}...")

uid = xmlrpc.client.ServerProxy(f"{a.url}/xmlrpc/2/common").authenticate(a.db, a.user, pwd, {})
if not uid:
    sys.exit("❌ Login failed: check URL, database name, user and password in your .env file.")
print("✅ Login successful!")
_m = xmlrpc.client.ServerProxy(f"{a.url}/xmlrpc/2/object", allow_none=True)

def call(model, method, *args, ctx=None, **kw):
    if ctx: kw["context"] = ctx
    try:
        return _m.execute_kw(a.db, uid, pwd, model, method, list(args), kw)
    except xmlrpc.client.Fault as e:
        if "cannot marshal None unless allow_none is enabled" in str(e):
            return None
        raise e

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
    # Odoo 17 Fix: Set quantities correctly
    line_ids = call("stock.move.line", "search", [("picking_id", "=", picking_id)])
    for ml in line_ids:
        ml_data = call("stock.move.line", "read", [ml], fields=["move_id"])[0]
        move_id = ml_data["move_id"][0]
        demand = call("stock.move", "read", [move_id], fields=["product_uom_qty"])[0]["product_uom_qty"]
        call("stock.move.line", "write", [ml], {"quantity": demand})

    # Mark the moves as picked
    move_ids = call("stock.move", "search", [("picking_id", "=", picking_id)])
    call("stock.move", "write", move_ids, {"picked": True})

    # Now validate
    res = call("stock.picking", "button_validate", [picking_id])

    if isinstance(res, dict):
        model = res.get("res_model")
        ctx = res.get("context", {})
        if model == "stock.immediate.transfer":
            wiz = call("stock.immediate.transfer", "create", {}, ctx=ctx)
            call("stock.immediate.transfer", "process", [wiz], ctx=ctx)
        elif model == "stock.backorder.confirmation":
            wiz = call("stock.backorder.confirmation", "create", {}, ctx=ctx)
            call("stock.backorder.confirmation", "process", [wiz], ctx=ctx)
        else:
            print(f"   ! picking {picking_id}: unexpected wizard {model}")
            return False

    state = call("stock.picking", "read", [picking_id], fields=["state"])[0]["state"]
    return state == "done"

def run(items, fn, label):
    t0 = time.time()
    for n, item in enumerate(items, 1):
        try:
            fn(item)
        except Exception as e:
            print(f"\n❌ ERROR on {item[0] if isinstance(item, tuple) else item}:\n{e}\n")
            if not a.continue_on_error: sys.exit("Stopped. Fix the error or use --continue-on-error.")
        if n % 25 == 0: print(f"{label}: {n}/{len(items)}  ({int(time.time()-t0)}s)")
    print(f"{label}: done, {len(items)} processed")

# ---- phases --------------------------------------------------------------
if a.phase == "opening":
    op = pd.read_csv(D + "out_opening_stock.csv")
    quants = []
    for r in op.itertuples():
        existing = call("stock.quant", "search", [("product_id", "=", pid[r.code]), ("location_id", "=", stock_loc)])
        if existing:
            call("stock.quant", "write", existing, {"inventory_quantity": float(r.opening_qty)}, ctx={"inventory_mode": True})
            quants.extend(existing)
        else:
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

        lines = []
        for r in g.itertuples():
            uom = call("product.product", "read", [pid[r.code]], fields=["uom_id"])[0]["uom_id"][0]
            lines.append((0, 0, {
                "product_id": pid[r.code],
                "name": code2name[r.code],
                "product_qty": float(r.qty),
                "product_uom": uom,
                "price_unit": float(r.unit_price),
                "date_planned": ts(r.promised_date)
            }))

        po_id = call("purchase.order", "create", {
            "partner_id": vend[first.vendor],
            "partner_ref": "SIM-" + ref,
            "date_order": ts(first.order_date),
            "order_line": lines
        })

        call("purchase.order", "button_confirm", [po_id])

        try:
            call("purchase.order", "write", [po_id], {"date_order": ts(first.order_date), "date_approve": ts(first.order_date)})
        except Exception:
            pass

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

        lines = []
        for r in g.itertuples():
            uom = call("product.product", "read", [pid[r.code]], fields=["uom_id"])[0]["uom_id"][0]
            lines.append((0, 0, {
                "product_id": pid[r.code],
                "product_uom_qty": float(r.qty),
                "product_uom": uom,
                "price_unit": float(r.unit_price)
            }))

        so_id = call("sale.order", "create", {
            "partner_id": cust[first.customer],
            "client_order_ref": "SIM-" + ref,
            "date_order": ts(first.date),
            "order_line": lines
        })

        call("sale.order", "action_confirm", [so_id])
        try:
            call("sale.order", "write", [so_id], {"date_order": ts(first.date)})
        except Exception:
            pass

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
    sys.exit(0 if bad == 0 else 1)