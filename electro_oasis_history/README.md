# Electro Oasis - simulated history (Dec 2024 - Nov 2026)

## Files
- simulate_history.py     : regenerates everything below (seed 42, identical every run)
- load_history_to_odoo.py : loads it into Odoo 17 (database Electro_Oasis)
- data/out_purchase_orders.csv       : PO lines with order, promised and real receipt dates
- data/out_sales_orders.csv          : sale lines
- data/out_opening_stock.csv         : stock on 1 Dec 2024
- data/out_daily_stock_and_sales.csv : per product per day: demand, sold, lost, stock (analysis only)
- data/out_expected_end_stock.csv    : what Odoo on-hand should equal after loading
- data/5_sim_supplier_behaviour_GROUND_TRUTH.csv : answer key, keep away from the alert logic

## Load order
1. Set the password: PowerShell  $env:ODOO_PASSWORD="..."
2. python load_history_to_odoo.py --phase opening
3. python load_history_to_odoo.py --phase purchases --limit 3   (check in Odoo, then run without --limit)
4. python load_history_to_odoo.py --phase sales --limit 3       (check, then run without --limit)
5. python load_history_to_odoo.py --phase check

Not tested against a live Odoo 17: field names and wizard behaviour may need small fixes. Send the error text.
