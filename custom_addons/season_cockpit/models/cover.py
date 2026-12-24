"""Stock cover: one shared definition for the dashboard and the "Stock" screen.

The screen lists rows of a transient model, filled from the engine when the
screen is opened, so that the list can be sorted, filtered and grouped (the
engine results are not stored on the products).
"""
from odoo import _, api, fields, models
from odoo.exceptions import AccessError

from .alert import METHODS

# status of a product's stock, most urgent first; colour: red, red, orange, green, grey
LEVELS = [("out", "Out of stock"), ("act", "Act now"), ("watch", "To watch"), ("ok", "Fine"),
          ("none", "No sales expected")]
LEVEL_RANK = {code: rank for rank, (code, _label) in enumerate(LEVELS)}
WATCH_OPEN_DAYS = 28          # under this many open days of stock: "to watch"


def cover_level(stock, cover, horizon_days):
    """Same rule everywhere. ``cover`` = open days of stock (None: nothing expected to sell)."""
    if cover is None:
        return "none"
    if stock <= 0:
        return "out"
    if cover < horizon_days * 6 / 7:       # less than the watch period (in open days)
        return "act"
    if cover < WATCH_OPEN_DAYS:
        return "watch"
    return "ok"


def cover_rows(out, params, inputs):
    """[{product_id, stock, on_order, rate, cover, level, method}] from one engine run, most urgent first."""
    rows = []
    for p in inputs.products:
        info = out.products[p.id]
        rows.append({
            "product_id": p.id, "product": p.name, "stock": p.stock, "on_order": info.on_order or 0.0,
            "rate": info.rate if info.method else 0.0, "cover": info.cover, "method": info.method,
            "level": cover_level(p.stock, info.cover, params.horizon_days),
        })
    rows.sort(key=lambda r: (LEVEL_RANK[r["level"]], r["cover"] if r["cover"] is not None else 0.0, r["product"]))
    return rows


class SeasonCockpitCoverLine(models.TransientModel):
    _name = "season.cockpit.cover.line"
    _description = "Cockpit: stock cover line"
    _order = "level_rank, cover_days, id"

    product_id = fields.Many2one("product.product", "Product", readonly=True, ondelete="cascade")
    default_code = fields.Char(related="product_id.default_code", string="Reference")
    categ_id = fields.Many2one(related="product_id.categ_id", string="Category", store=True)
    level = fields.Selection(LEVELS, "Status", readonly=True,
                             help="Out of stock: nothing left. Act now: less stock than the watch period "
                                  "(14 days by default). To watch: less than 28 open days. Fine: 28 open days or more. "
                                  "No sales expected: no forecast for this product.")
    level_rank = fields.Integer("Urgency order", readonly=True)
    cover_days = fields.Float("Days of stock left", readonly=True, digits=(16, 0),
                              help="In open days, at the expected sales rate. Empty when no sale is expected.")
    stock = fields.Float("In stock (units)", readonly=True, digits=(16, 0))
    on_order = fields.Float("On order (units)", readonly=True, digits=(16, 0),
                            help="Ordered from suppliers and not received yet.")
    rate = fields.Float("Expected sales per open day (units)", readonly=True, digits=(16, 2))
    method = fields.Selection(METHODS, "Forecast source", readonly=True)
    missing = fields.Boolean("Estimate missing", readonly=True,
                             help="No history and no estimate entered: nothing can be forecast for this product.")
    as_of_date = fields.Date("Calculated as of", readonly=True)

    @api.model
    def action_open(self):
        """Fill the lines from one engine run and open the list (owners and admins)."""
        if not self.env.user.has_group("season_cockpit.group_owner"):
            raise AccessError(_("Only Cockpit users can open this screen."))
        out, params, inputs = self.env["season.cockpit.engine"]._compute()
        self.search([("create_uid", "=", self.env.uid)]).unlink()
        lines = self.create([{
            "product_id": r["product_id"], "level": r["level"], "level_rank": LEVEL_RANK[r["level"]],
            "cover_days": r["cover"] if r["cover"] is not None else 0.0, "stock": r["stock"],
            "on_order": r["on_order"], "rate": r["rate"], "method": r["method"] or False,
            "missing": r["method"] is None, "as_of_date": params.as_of,
        } for r in cover_rows(out, params, inputs)])
        return {
            "type": "ir.actions.act_window", "res_model": self._name, "name": _("Stock"),
            "view_mode": "tree,form", "views": [(self.env.ref("season_cockpit.view_cover_line_tree").id, "tree"),
                                                (self.env.ref("season_cockpit.view_cover_line_form").id, "form")],
            "domain": [("id", "in", lines.ids)], "target": "current",
            "context": {"create": False},
        }

    def action_open_product(self):
        self.ensure_one()
        return {"type": "ir.actions.act_window", "res_model": "product.product", "res_id": self.product_id.id,
                "view_mode": "form", "views": [(False, "form")], "target": "current"}

    def action_open_alerts(self):
        self.ensure_one()
        action = self.env["ir.actions.act_window"]._for_xml_id("season_cockpit.action_alert")
        action["domain"] = [("product_id", "=", self.product_id.id)]
        return action
