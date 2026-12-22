"""Find and finish SIM-S sales orders whose delivery is missing or incomplete.

Run from the electro_oasis_history folder (same .env and data/ as the loader),
AFTER fix_missing_receipts.py --apply and after the sales load has been rerun.

  python fix_incomplete_sales.py           -> preview: lists problem orders, writes nothing
  python fix_incomplete_sales.py --apply   -> confirms / delivers them, dated sale date 17:00

It refuses --apply while P0001 or P0002 is not received.
Untested against your Odoo: send the full output if anything looks off.
"""
import argparse, os, sys, xmlrpc.client
from collections import defaultdict
import pandas as pd
from dotenv import load_dotenv

load_dotenv()
ap = argparse.ArgumentParser()
ap.add_argument("--apply", action="store_true", help="really write to Odoo")
a = ap.parse_args()

URL = os.getenv("ODOO_URL", "http://localhost:8069")
DB = os.getenv("ODOO_DB", "Electro_Oasis")
USER = os.getenv("ODOO_USER", "admin")
PWD = os.getenv("ODOO_PASSWORD") or sys.exit("ODOO_PASSWORD not found in .env file.")

uid = xmlrpc.client.ServerProxy(f"{URL}/xmlrpc/2/common").authenticate(DB, USER, PWD, {})
if not uid:
    sys.exit("Login failed.")
_m = xmlrpc.client.ServerProxy(f"{URL}/xmlrpc/2/object", allow_none=True)

def call(model, method, *args, ctx=None, **kw):
    if ctx:
        kw["context"] = ctx
    try:
        return _m.execute_kw(DB, uid, PWD, model, method, list(args), kw)
    except xmlrpc.client.Fault as e:
        if "cannot marshal None" in str(e):
            return None
        raise

print("Mode:", "APPLY" if a.apply else "PREVIEW (nothing is written; add --apply to do it)", "\n")

# ---- 1. safety check: P0001 / P0002 must be received ----------------------
receipts_ok = True
for ref in ("P0001", "P0002"):
    po = call("purchase.order", "search_read", [("partner_ref", "=", "SIM-" + ref)], fields=["name", "picking_ids"])
    states = [p["state"] for p in call("stock.picking", "read", po[0]["picking_ids"], fields=["state"])] if po and po[0]["picking_ids"] else []
    ok = bool(states) and all(s in ("done", "cancel") for s in states) and "done" in states
    print(f"Receipt check {ref}: {'received' if ok else 'NOT received ' + str(states)}")
    receipts_ok &= ok
print()
if a.apply and not receipts_ok:
    sys.exit("Refusing to write: run  python fix_missing_receipts.py --apply  first.")

# ---- 2. expected quantities from the CSV ----------------------------------
so_csv = pd.read_csv("data/out_sales_orders.csv")
expected = defaultdict(dict)   # ref -> {code: qty}
sale_date = {}
for r in so_csv.itertuples():
    expected[r.so_ref][r.code] = expected[r.so_ref].get(r.code, 0) + float(r.qty)
    sale_date[r.so_ref] = r.date

# ---- 3. what Odoo has ------------------------------------------------------
code_of = {p["id"]: p["default_code"] for p in
           call("product.product", "search_read", [("default_code", "!=", False)], fields=["default_code"])}
orders = call("sale.order", "search_read", [("client_order_ref", "like", "SIM-S")],
              fields=["name", "client_order_ref", "state", "picking_ids"])
lines = call("sale.order.line", "search_read", [("order_id.client_order_ref", "like", "SIM-S")],
             fields=["order_id", "product_id", "qty_delivered"])
delivered = defaultdict(lambda: defaultdict(float))
for l in lines:
    delivered[l["order_id"][0]][code_of.get(l["product_id"][0])] += l["qty_delivered"]
all_pick_ids = [pid for o in orders for pid in o["picking_ids"]]
pick_state = {p["id"]: (p["name"], p["state"]) for p in
              call("stock.picking", "read", all_pick_ids, fields=["name", "state"])} if all_pick_ids else {}

in_odoo = {o["client_order_ref"][4:] for o in orders}
missing = sorted(set(expected) - in_odoo)
print(f"{len(orders)} SIM-S orders in Odoo, {len(expected)} in the CSV, {len(missing)} not in Odoo yet.")
if missing:
    print(f"   Not created yet (first: {missing[0]}). Run the loader's sales phase again for those.")
dups = [ref for ref in in_odoo if sum(o["client_order_ref"] == "SIM-" + ref for o in orders) > 1]
if dups:
    print(f"   ! duplicates in Odoo for {sorted(dups)[:10]}. Those are skipped, tell Claude.")
print()

# ---- 4. find and fix problem orders ---------------------------------------
problems = 0
for o in sorted(orders, key=lambda o: o["client_order_ref"]):
    ref = o["client_order_ref"][4:]
    if ref not in expected or ref in dups:
        continue
    exp = expected[ref]
    got = delivered[o["id"]]
    open_picks = [p for p in o["picking_ids"] if pick_state[p][1] not in ("done", "cancel")]
    short = {c: (got.get(c, 0), q) for c, q in exp.items() if got.get(c, 0) < q}
    over = {c: (got.get(c, 0), q) for c, q in exp.items() if got.get(c, 0) > q}
    if o["state"] in ("sale", "done") and not open_picks and not short and not over:
        continue
    problems += 1
    when = f"{sale_date[ref]} 17:00:00"
    print(f"{ref} = {o['name']}, state '{o['state']}', date {sale_date[ref]}")
    for c, (g, q) in short.items():
        print(f"   {c}: delivered {g:g} of {q:g}")
    for c, (g, q) in over.items():
        print(f"   ! {c}: delivered {g:g} but CSV says {q:g} (left as is, tell Claude)")
    for p in o["picking_ids"]:
        print(f"   delivery {pick_state[p][0]}: '{pick_state[p][1]}'")

    if o["state"] in ("draft", "sent"):
        print(f"   would confirm the order, date {sale_date[ref]} 09:00")
        if a.apply:
            call("sale.order", "action_confirm", [o["id"]])
            call("sale.order", "write", [o["id"]], {"date_order": f"{sale_date[ref]} 09:00:00"})
            new_picks = call("sale.order", "read", [o["id"]], fields=["picking_ids"])[0]["picking_ids"]
            open_picks = [p["id"] for p in call("stock.picking", "read", new_picks, fields=["state"])
                          if p["state"] not in ("done", "cancel")]
    elif o["state"] == "cancel":
        print("   order is cancelled, skipped (tell Claude)")
        continue

    for pk in open_picks:
        print(f"   would deliver {pick_state.get(pk, ('new delivery',))[0]} in full, dated {when}")
        if not a.apply:
            continue
        moves = call("stock.move", "search_read", [("picking_id", "=", pk)], fields=["product_uom_qty"])
        for mv in moves:
            call("stock.move", "write", [mv["id"]], {"quantity": mv["product_uom_qty"], "picked": True})
        res = call("stock.picking", "button_validate", [pk])
        if isinstance(res, dict) and res.get("res_model"):
            wiz_model, ctx = res["res_model"], res.get("context", {})
            wiz = call(wiz_model, "create", {}, ctx=ctx)
            call(wiz_model, "process", [wiz], ctx=ctx)
        state = call("stock.picking", "read", [pk], fields=["state"])[0]["state"]
        if state != "done":
            sys.exit(f"   ! delivery {pk} is still '{state}'. Stopped, send this output to Claude.")
        call("stock.picking", "write", [pk], {"date_done": when})
        mv_ids = [m["id"] for m in moves]
        call("stock.move", "write", mv_ids, {"date": when})
        ml = call("stock.move.line", "search", [("move_id", "in", mv_ids)])
        if ml:
            call("stock.move.line", "write", ml, {"date": when})
        print("   done")
    print()

print(f"{problems} problem orders found.")
if not a.apply and problems:
    print("Preview finished. If this looks right, run again with --apply, then --phase check.")
