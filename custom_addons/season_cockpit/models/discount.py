"""Discount action for dead-stock alerts.

A discount is a real, dated price rule (product.pricelist.item) in the shop's
standard price list: "-20 % on this product from day A to day B". It is created
only when the owner confirms, can be cancelled at any time (the rule is then
deleted), and its effect is measured afterwards from real sales.

The suggested percentage is a stated rule of thumb: the simulated data has no
price changes, so the effect of a discount on sales cannot be learned from it.
"""
import math
from datetime import timedelta

from markupsafe import Markup, escape

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.osv import expression

from ..core.calendar import OpenCalendar
from .alert import format_day, format_number

LEVELS = (10, 20, 30, 40, 50)
BEFORE_DAYS = 28          # calendar days before the discount used as the "before" sales rate


def suggested_percent(avail, expected, price, cost, max_pct, allow_below_cost):
    """Rule of thumb: the more overstock (stock + on order / expected sales), the deeper the discount.

    under 2x -> 10 %, under 3x -> 20 %, otherwise 30 %; never above the maximum and, unless
    allowed, never below cost. Returns (percent, cost_cap) where cost_cap is the deepest
    discount that keeps the price at or above cost.
    """
    ratio = avail / expected if expected > 0 else float("inf")
    pct = 10 if ratio < 2 else 20 if ratio < 3 else 30
    cost_cap = math.floor(100 * (1 - cost / price) + 1e-9) if price > 0 else 0    # 1e-9: 1 - 0.8 = 0.1999...
    cap = max_pct if allow_below_cost else min(max_pct, max(cost_cap, 0))
    return min(pct, cap), cost_cap


class SeasonCockpitDiscount(models.Model):
    _name = "season.cockpit.discount"
    _description = "Cockpit discount"
    _order = "date_start desc, id desc"

    name = fields.Char(compute="_compute_name", store=True)
    product_id = fields.Many2one("product.product", "Product", required=True, readonly=True, ondelete="cascade")
    alert_id = fields.Many2one("season.cockpit.alert", "Alert", readonly=True, ondelete="set null")
    percent = fields.Float("Discount (%)", readonly=True, digits=(16, 1))
    date_start = fields.Date("From", required=True, readonly=True)
    date_end = fields.Date("To (included)", required=True, readonly=True)
    list_price = fields.Float("Normal price", readonly=True, digits="Product Price")
    new_price = fields.Float("Discounted price", readonly=True, digits="Product Price")
    cost = fields.Float("Cost", readonly=True, digits="Product Price")
    excess_units = fields.Float("Extra units when created", readonly=True,
                                help="Units of stock above the expected sales when the discount was created.")
    pricelist_item_id = fields.Many2one("product.pricelist.item", "Price rule", readonly=True, ondelete="set null")
    cancelled = fields.Boolean(readonly=True)
    date_cancelled = fields.Date("Cancelled on", readonly=True)
    currency_id = fields.Many2one(related="product_id.currency_id")
    state = fields.Selection([("planned", "Planned"), ("running", "Running"), ("ended", "Ended"),
                              ("cancelled", "Cancelled")], "Status", compute="_compute_effect",
                             search="_search_state")
    # effect, measured from real sales up to the as-of date
    rate_before = fields.Float("Sold per open day before (units)", compute="_compute_effect", digits=(16, 2),
                               help="Average units sold per open day over the dead-stock period before the discount.")
    rate_during = fields.Float("Sold per open day during (units)", compute="_compute_effect", digits=(16, 2),
                               help="Average units sold per open day since the discount started, up to the as-of date.")
    units_during = fields.Float("Sold during the discount (units)", compute="_compute_effect")
    days_during = fields.Integer("Open days measured", compute="_compute_effect")
    change_pct = fields.Float("Change in sales (%)", compute="_compute_effect", digits=(16, 0),
                              help="(sold per open day during − before) ÷ before × 100.")
    stock_now = fields.Float("In stock now (units)", compute="_compute_effect")
    effect_note = fields.Char("Effect", compute="_compute_effect")

    @api.depends("percent", "product_id")
    def _compute_name(self):
        for rec in self:
            rec.name = "-%s %% %s" % (format_number(rec.percent, "en_US", 0), rec.product_id.default_code
                                      or rec.product_id.name or "")

    def _search_state(self, operator, value):
        """Same rule as _compute_effect, at the "Run as of date", so the list filters match what is shown."""
        as_of = self.env["season.cockpit.loader"]._as_of_date()
        by_state = {
            "cancelled": [("cancelled", "=", True)],
            "planned": [("cancelled", "=", False), ("date_start", ">", as_of)],
            "running": [("cancelled", "=", False), ("date_start", "<=", as_of), ("date_end", ">=", as_of)],
            "ended": [("cancelled", "=", False), ("date_end", "<", as_of)],
        }
        if operator not in ("=", "!=", "in", "not in"):
            raise UserError(_("This filter is not supported on the discount status."))
        states = [value] if isinstance(value, str) else list(value or [])
        domain = expression.OR([by_state[st] for st in states if st in by_state]) if states else expression.FALSE_DOMAIN
        if operator in ("!=", "not in"):
            domain = ["!"] + expression.normalize_domain(domain)
        return domain

    def _compute_effect(self):
        loader = self.env["season.cockpit.loader"]
        as_of = loader._as_of_date()
        cal = OpenCalendar(self.env["season.cockpit.settings"]._get().closed_weekdays())
        lang = self.env.lang or "en_US"
        for rec in self:
            last = min(rec.date_end, rec.date_cancelled or rec.date_end, as_of)
            rec.state = ("cancelled" if rec.cancelled else "planned" if as_of < rec.date_start
                         else "running" if as_of <= rec.date_end else "ended")
            before_first, before_last = rec.date_start - timedelta(days=BEFORE_DAYS), rec.date_start - timedelta(days=1)
            sales = loader._daily_sales([rec.product_id.id], before_first, max(last, before_last)).get(rec.product_id.id, {})
            before_days = cal.between(before_first, before_last)
            rec.rate_before = sum(sales.get(d, 0.0) for d in before_days) / len(before_days) if before_days else 0.0
            during = cal.between(rec.date_start, last) if last >= rec.date_start else []
            rec.days_during = len(during)
            rec.units_during = sum(sales.get(d, 0.0) for d in during)
            rec.rate_during = rec.units_during / len(during) if during else 0.0
            rec.change_pct = (100.0 * (rec.rate_during / rec.rate_before - 1)) if during and rec.rate_before else 0.0
            rec.stock_now = loader._stock_as_of([rec.product_id.id], as_of).get(rec.product_id.id, 0.0)
            if not during:
                rec.effect_note = _("Not started yet on %(day)s: nothing to measure.", day=format_day(as_of, lang))
            elif not rec.rate_before:
                rec.effect_note = _("%(units)s units sold in %(days)s open days (no sales in the %(before)s days before).",
                                    units=format_number(rec.units_during, lang), days=len(during), before=BEFORE_DAYS)
            else:
                rec.effect_note = _("%(during)s sold per open day during the discount against %(before)s before "
                                    "(%(change)s %%), over %(days)s open days.",
                                    during=format_number(rec.rate_during, lang, 2),
                                    before=format_number(rec.rate_before, lang, 2),
                                    change=("+" if rec.change_pct >= 0 else "") + format_number(rec.change_pct, lang),
                                    days=len(during))

    def action_cancel(self):
        """End the discount now: the price rule is deleted, the record is kept for the history."""
        if not self.env.user.has_group("season_cockpit.group_owner"):
            raise AccessError(_("Only Cockpit users can cancel a discount."))
        as_of = self.env["season.cockpit.loader"]._as_of_date()
        for rec in self.filtered(lambda r: not r.cancelled):
            rec.pricelist_item_id.sudo().unlink()
            rec.sudo().write({"cancelled": True, "date_cancelled": as_of})
        return True

    def action_open_pricelist(self):
        self.ensure_one()
        pricelist = self.env["season.cockpit.settings"]._get().pricelist_id
        return {"type": "ir.actions.act_window", "res_model": "product.pricelist", "res_id": pricelist.id,
                "view_mode": "form", "views": [(False, "form")], "target": "current"}


class SeasonCockpitDiscountWizard(models.TransientModel):
    _name = "season.cockpit.discount.wizard"
    _description = "Cockpit: propose a discount"

    alert_id = fields.Many2one("season.cockpit.alert", required=True, ondelete="cascade")
    product_id = fields.Many2one("product.product", related="alert_id.product_id")
    currency_id = fields.Many2one(related="product_id.currency_id")
    list_price = fields.Float("Normal price", readonly=True, digits="Product Price")
    cost = fields.Float("Cost", readonly=True, digits="Product Price")
    excess = fields.Float("Extra units", readonly=True,
                          help="Units of stock above the expected sales over the dead-stock period.")
    proposed_percent = fields.Float("Suggested discount (%)", readonly=True, digits=(16, 0))
    percent = fields.Float("Discount (%)", digits=(16, 0))
    new_price = fields.Float("Discounted price", compute="_compute_new_price", digits="Product Price")
    date_start = fields.Date("From", required=True)
    date_end = fields.Date("To (included)", required=True)
    options_html = fields.Html("Discounts compared", compute="_compute_options_html", sanitize=False)
    note = fields.Char(compute="_compute_options_html")

    @api.model
    def _defaults_for(self, alert):
        settings = self.env["season.cockpit.settings"]._get()
        as_of = self.env["season.cockpit.loader"]._as_of_date()
        cal = OpenCalendar(settings.closed_weekdays())
        x = alert._data()
        product = alert.product_id
        price, cost = product.lst_price, product.standard_price
        pct, _cap = suggested_percent(x.get("stock", 0) + x.get("on_order", 0), x.get("expected", 0), price, cost,
                                      settings.discount_max_pct, settings.discount_allow_below_cost)
        start = cal.next_open(as_of + timedelta(days=1))
        return {"list_price": price, "cost": cost, "excess": x.get("excess", 0.0), "proposed_percent": pct,
                "percent": pct, "date_start": start, "date_end": start + timedelta(days=settings.discount_days - 1)}

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            alert = self.env["season.cockpit.alert"].browse(vals["alert_id"])
            vals.update({k: v for k, v in self._defaults_for(alert).items() if k not in vals})
        return super().create(vals_list)

    @api.depends("percent", "list_price")
    def _compute_new_price(self):
        for wiz in self:
            wiz.new_price = round(wiz.list_price * (1 - wiz.percent / 100.0), 3)

    @api.depends("list_price", "cost", "excess", "percent")
    def _compute_options_html(self):
        lang = self.env.lang or "en_US"
        settings = self.env["season.cockpit.settings"]._get()
        cur = self.env.company.currency_id.name or ""
        for wiz in self:
            head = [_("Discount"), _("Price"), _("Margin per unit"), _("If the extra units sell"), _("Allowed")]
            html = Markup('<table class="table table-sm mb-1"><thead><tr>%s</tr></thead><tbody>') % Markup("").join(
                Markup("<th>%s</th>") % h for h in head)
            for level in [lv for lv in LEVELS if lv <= settings.discount_max_pct]:
                price = wiz.list_price * (1 - level / 100.0)
                margin = price - wiz.cost
                ok = margin >= 0 or settings.discount_allow_below_cost
                cells = ["-%s %%" % level, "%s %s" % (format_number(price, lang, 2), cur),
                         "%s %s" % (format_number(margin, lang, 2), cur),
                         "%s %s" % (format_number(wiz.excess * price, lang), cur),
                         _("yes") if ok else _("no: below cost")]
                cls = "table-success fw-bold" if level == wiz.proposed_percent else ("text-muted" if not ok else "")
                html += Markup('<tr class="%s">%s</tr>') % (cls, Markup("").join(
                    Markup("<td>%s</td>") % escape(c) for c in cells))
            html += Markup("</tbody></table>")
            wiz.options_html = html
            wiz.note = _(
                "Suggested by a rule of thumb, not learned from data (the history has no price changes): "
                "stock + on order under 2 times the expected sales -> 10 %%, under 3 times -> 20 %%, more -> 30 %%; "
                "at most %(max)s %%, never below cost unless allowed in the settings. The effect will be measured "
                "from real sales while the discount runs.", max=format_number(settings.discount_max_pct, lang))

    def _check(self):
        self.ensure_one()
        settings = self.env["season.cockpit.settings"]._get()
        if not 0 < self.percent <= settings.discount_max_pct:
            raise UserError(_("The discount must be between 0 and %s %%.", format_number(settings.discount_max_pct,
                                                                                         self.env.lang)))
        if self.date_end < self.date_start:
            raise UserError(_("The end date must be on or after the start date."))
        if self.new_price < self.cost and not settings.discount_allow_below_cost:
            raise UserError(_("At %(pct)s %% the price (%(price)s) would be below cost (%(cost)s). Choose a smaller "
                              "discount, or allow selling below cost in Cockpit settings.",
                              pct=format_number(self.percent, self.env.lang),
                              price=format_number(self.new_price, self.env.lang, 2),
                              cost=format_number(self.cost, self.env.lang, 2)))
        clash = self.env["season.cockpit.discount"].sudo().search([
            ("product_id", "=", self.product_id.id), ("cancelled", "=", False),
            ("date_start", "<=", self.date_end), ("date_end", ">=", self.date_start)], limit=1)
        if clash:
            raise UserError(_("This product already has a discount over these dates (%(name)s, %(start)s - %(end)s).",
                              name=clash.name, start=format_day(clash.date_start, self.env.lang),
                              end=format_day(clash.date_end, self.env.lang)))

    def action_create(self):
        """Create the dated price rule in the standard price list, and the discount record."""
        self.ensure_one()
        if not self.env.user.has_group("season_cockpit.group_owner"):
            raise AccessError(_("Only Cockpit users can create a discount."))
        self._check()
        settings = self.env["season.cockpit.settings"]._get()
        pricelist = settings._ensure_pricelist()
        loader = self.env["season.cockpit.loader"]
        item = self.env["product.pricelist.item"].sudo().create({
            "pricelist_id": pricelist.id,
            "applied_on": "0_product_variant",
            "product_id": self.product_id.id,
            "product_tmpl_id": self.product_id.product_tmpl_id.id,
            "compute_price": "percentage",
            "percent_price": self.percent,
            "date_start": loader._utc_start_of(self.date_start),
            "date_end": loader._utc_end_of(self.date_end) - timedelta(seconds=1),
        })
        discount = self.env["season.cockpit.discount"].sudo().create({
            "product_id": self.product_id.id, "alert_id": self.alert_id.id, "percent": self.percent,
            "date_start": self.date_start, "date_end": self.date_end, "list_price": self.list_price,
            "new_price": self.new_price, "cost": self.cost, "excess_units": self.excess,
            "pricelist_item_id": item.id,
        })
        self.alert_id.sudo().discount_id = discount
        return {"type": "ir.actions.act_window", "res_model": discount._name, "res_id": discount.id,
                "view_mode": "form", "views": [(False, "form")], "target": "current"}
