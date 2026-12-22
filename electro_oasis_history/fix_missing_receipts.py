"""Receive purchase orders SIM-P0001 and SIM-P0002 with their simulated dates.

They exist in Odoo but their receipts were never validated, so the normal
loader skips them. Run from the electro_oasis_history folder (same .env as the loader).

  python fix_missing_receipts.py           -> dry run: only shows what it would change
  python fix_missing_receipts.py --apply   -> validates the receipts and rewrites the dates

Untested against your Odoo: send the full output if anything looks off.
"""
import argparse, os, sys, xmlrpc.client
import pandas as pd
from dotenv import load_dotenv

load_dotenv()
ap = argparse.ArgumentParser()
ap.add_argument("--apply", action="store_true", help="really write to Odoo")
ap.add_argument("--refs", default="P0001,P0002")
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

po_csv = pd.read_csv("data/out_purchase_orders.csv")
mode = "APPLY" if a.apply else "DRY RUN (nothing is written; add --apply to do it)"
print(f"Mode: {mode}\n")

for ref in a.refs.split(","):
    rows = po_csv[po_csv.po_ref == ref]
    if rows.empty:
        print(f"{ref}: not in the CSV, skipped"); continue
    first = rows.iloc[0]
    order_ts = f"{first.order_date} 09:00:00"
    recv_ts = f"{first.receipt_date} 10:00:00"

    found = call("purchase.order", "search_read", [("partner_ref", "=", "SIM-" + ref)],
                 fields=["name", "state", "picking_ids"])
    if len(found) != 1:
        print(f"{ref}: found {len(found)} orders in Odoo with SIM-{ref}, expected 1. Skipped, tell Claude.")
        continue
    po = found[0]
    print(f"{ref} = Odoo {po['name']}, state '{po['state']}', vendor {first.vendor}")
    print(f"   CSV lines: {dict(zip(rows.code, rows.qty))}")

    if po["state"] in ("draft", "sent"):
        print(f"   would confirm the order and set its date to {order_ts}")
        if a.apply:
            call("purchase.order", "button_confirm", [po["id"]])
            call("purchase.order", "write", [po["id"]], {"date_order": order_ts, "date_approve": order_ts})
            po = call("purchase.order", "read", [po["id"]], fields=["name", "state", "picking_ids"])[0]
    elif po["state"] == "cancel":
        print("   order is cancelled. Skipped, tell Claude."); continue

    pickings = call("stock.picking", "read", po["picking_ids"], fields=["name", "state"]) if po["picking_ids"] else []
    todo = [p for p in pickings if p["state"] not in ("done", "cancel")]
    for p in pickings:
        print(f"   receipt {p['name']}: state '{p['state']}'")
    if not todo:
        print("   nothing to receive" + ("" if pickings or not a.apply else " (no receipt found, tell Claude)"))
    for p in todo:
        print(f"   would validate {p['name']} and date it {recv_ts}")
        if not a.apply:
            continue
        moves = call("stock.move", "search_read", [("picking_id", "=", p["id"])], fields=["product_uom_qty"])
        for mv in moves:
            call("stock.move", "write", [mv["id"]], {"quantity": mv["product_uom_qty"], "picked": True})
        res = call("stock.picking", "button_validate", [p["id"]])
        if isinstance(res, dict) and res.get("res_model"):
            wiz_model, ctx = res["res_model"], res.get("context", {})
            wiz = call(wiz_model, "create", {}, ctx=ctx)
            call(wiz_model, "process", [wiz], ctx=ctx)
        state = call("stock.picking", "read", [p["id"]], fields=["state"])[0]["state"]
        if state != "done":
            print(f"   ! {p['name']} is still '{state}'. Stopped, send this output to Claude."); sys.exit(1)
        call("stock.picking", "write", [p["id"]], {"date_done": recv_ts})
        mv_ids = [m["id"] for m in moves]
        call("stock.move", "write", mv_ids, {"date": recv_ts})
        ml = call("stock.move.line", "search", [("move_id", "in", mv_ids)])
        if ml:
            call("stock.move.line", "write", ml, {"date": recv_ts})
        print(f"   done: {p['name']} received, dated {recv_ts}")
    print()

print("Finished." if a.apply else "Dry run finished. If this looks right, run again with --apply.")
