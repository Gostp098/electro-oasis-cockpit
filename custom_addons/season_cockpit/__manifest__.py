{
    "name": "Cockpit",
    "summary": "Stock-out, order-by, dead-stock and supplier alerts for a seasonal shop",
    "version": "17.0.0.9.0",
    "category": "Inventory/Inventory",
    "author": "Electro Oasis (PFE)",
    "license": "LGPL-3",
    "depends": ["sale_management", "purchase", "stock"],
    "data": [
        "security/season_cockpit_security.xml",
        "security/ir.model.access.csv",
        "data/season_cockpit_data.xml",
        "views/alert_views.xml",
        "views/po_wizard_views.xml",
        "views/ml_views.xml",
        "views/discount_views.xml",
        "views/settings_views.xml",
        "views/product_cover_views.xml",
        "views/menus.xml",
    ],
    "assets": {
        "web.assets_backend": [
            "season_cockpit/static/src/dashboard/*",
            "season_cockpit/static/src/stats/*",
        ],
    },
    "application": True,
    "installable": True,
}
