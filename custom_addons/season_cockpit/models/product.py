from odoo import fields, models


class ProductProduct(models.Model):
    _inherit = "product.product"

    sc_as_of_date = fields.Date("As of", compute="_compute_sc_cover")
    sc_qty_as_of = fields.Float("Stock on hand (as of)", compute="_compute_sc_cover",
                                digits="Product Unit of Measure")
    sc_on_order = fields.Float("On order (as of)", compute="_compute_sc_cover", digits="Product Unit of Measure")
    sc_rate = fields.Float("Expected sales per open day", compute="_compute_sc_cover", digits=(16, 2))
    sc_cover_days = fields.Float("Stock cover (open days)", compute="_compute_sc_cover", digits=(16, 1))
    sc_no_sales = fields.Boolean("Nothing expected to sell", compute="_compute_sc_cover")
    sc_method = fields.Selection([("rule_history", "Last year's sales"), ("rule_starter", "Estimate entered"),
                                  ("ml", "Machine learning (ML)")], string="Forecast source", compute="_compute_sc_cover")

    def _compute_sc_cover(self):
        storable = self.filtered(lambda p: p.detailed_type == "product" and p.id)
        (self - storable).update({"sc_as_of_date": False, "sc_qty_as_of": 0.0, "sc_on_order": 0.0, "sc_rate": 0.0,
                                  "sc_cover_days": 0.0, "sc_no_sales": True, "sc_method": False})
        if not storable:
            return
        out, params, inputs = self.env["season.cockpit.engine"]._compute(product_ids=storable.ids)
        stock = {p.id: p.stock for p in inputs.products}
        for product in storable:
            info = out.products.get(product.id)
            product.sc_as_of_date = params.as_of
            product.sc_qty_as_of = stock.get(product.id, 0.0)
            product.sc_on_order = info.on_order if info else 0.0
            product.sc_rate = info.rate if info else 0.0
            product.sc_cover_days = (info.cover or 0.0) if info else 0.0
            product.sc_no_sales = not info or info.cover is None
            product.sc_method = info.method if info else False
