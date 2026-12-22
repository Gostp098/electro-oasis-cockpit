# Electro Oasis - seed data (fictive shop)

Inspired by the RedSea appliance sales file (classes, price spread, AC seasonality).
All names, prices, vendors and behaviours are FICTIVE placeholders.

## Import into Odoo 17 (Inventory > Products > Favorites > Import records), in this order
1. 1_categories.csv   -> model: Product Category
2. 2_vendors.csv      -> model: Contact (Settings > Contacts > Import)
3. 3_products.csv     -> model: Product Template
4. 4_vendor_lines.csv -> model: Vendor Pricelist (product.supplierinfo)
   (open a product > Purchase tab > ... or import from the technical menu in developer mode)

Always click "Test" first and check the column mapping; field labels can differ slightly.

## Not for import
5_sim_* files are inputs for the NEXT step (generating 2 years of sales and purchase history).
5_sim_supplier_behaviour_GROUND_TRUTH.csv is the hidden truth about each supplier.
The alert logic must never read it, only the generated history.

## Assumptions to review
- Sales prices are placeholders; cost = 80% of price. Replace with real Tunisian shop prices.
- Seasonality curves are my assumptions, anchored on RedSea (AC sales fall from August to October).
