import json
from datetime import date

from babel.dates import format_date
from babel.numbers import format_decimal

from odoo import _, api, fields, models
from odoo.exceptions import AccessError

ALERT_TYPES = [
    ("stockout", "Stock running out"),
    ("orderby", "Order-by date"),
    ("dead_stock", "Dead stock"),
    ("supplier_drop", "Supplier reliability drop"),
    ("data_quality", "Data quality"),
]
SEVERITY = [("low", "Low"), ("medium", "Medium"), ("high", "High")]
SEVERITY_RANK = {"low": 1, "medium": 2, "high": 3}
METHODS = [("rule_starter", "Rules: starter estimate"), ("rule_history", "Rules: last year's sales"), ("ml", "ML")]
REVIEW_FIELDS = {"review_state", "review_comment", "reviewer_id", "review_date"}


def format_day(value, lang):
    """'19 juin 2026' / '1er décembre 2026' (French) or 'June 19, 2026' style per locale."""
    if not value:
        return "?"
    if (lang or "").startswith("fr"):
        text = format_date(value, "d MMMM yyyy", locale=lang)
        return "1er" + text[1:] if value.day == 1 else text
    return format_date(value, "d MMMM yyyy", locale=lang or "en_US")


def format_number(value, lang, digits=0):
    pattern = "#,##0" + ("." + "0" * digits if digits else "")
    return format_decimal(round(value or 0.0, digits), format=pattern, locale=lang or "en_US")


def _json_default(value):
    if isinstance(value, date):
        return value.isoformat()
    raise TypeError(value)


class SeasonCockpitAlert(models.Model):
    _name = "season.cockpit.alert"
    _description = "Season Cockpit alert"
    _order = "is_open desc, severity_rank desc, score desc, id desc"
    _rec_name = "name"

    name = fields.Char(compute="_compute_name", store=True)
    key = fields.Char(required=True, index=True, readonly=True,
                      help="Identifies the problem: one problem = one open alert.")
    alert_type = fields.Selection(ALERT_TYPES, "Type", required=True, readonly=True)
    product_id = fields.Many2one("product.product", "Product", readonly=True, ondelete="cascade")
    partner_id = fields.Many2one("res.partner", "Supplier", readonly=True)
    purchase_id = fields.Many2one("purchase.order", "Purchase order", readonly=True)
    supplierinfo_id = fields.Many2one("product.supplierinfo", "Supplier line", readonly=True, ondelete="set null")
    as_of_date = fields.Date("As of", readonly=True)
    severity = fields.Selection(SEVERITY, readonly=True)
    severity_rank = fields.Integer(compute="_compute_severity_rank", store=True)
    method = fields.Selection(METHODS, readonly=True)
    score = fields.Float(readonly=True, digits=(16, 1))
    score_label = fields.Char("Score means", compute="_compute_score_label")
    model_version = fields.Char("Model version", readonly=True, help="Empty for rules.")
    low_confidence = fields.Boolean("Low confidence", readonly=True)
    explanation = fields.Text(readonly=True)
    date_run_out = fields.Date("Runs out on", readonly=True)
    date_order_by = fields.Date("Order by", readonly=True)
    suggested_partner_id = fields.Many2one("res.partner", "Suggested supplier", readonly=True)
    suggested_qty = fields.Float("Suggested quantity", readonly=True, digits="Product Unit of Measure")
    draft_purchase_id = fields.Many2one("purchase.order", "Draft purchase order", readonly=True, copy=False)
    discount_id = fields.Many2one("season.cockpit.discount", "Discount", readonly=True, copy=False)
    discount_active = fields.Boolean(compute="_compute_discount_active")
    data_json = fields.Text("Calculation details", readonly=True)
    review_state = fields.Selection([("new", "New"), ("relevant", "Relevant"), ("not_relevant", "Not relevant")],
                                    "Review", default="new", required=True)
    review_comment = fields.Text("Comment")
    reviewer_id = fields.Many2one("res.users", "Reviewer", readonly=True)
    review_date = fields.Datetime("Review date", readonly=True)
    is_open = fields.Boolean("Still open", default=True, readonly=True)
    date_opened = fields.Date("First seen", readonly=True)
    date_closed = fields.Date("Closed on", readonly=True)
    company_currency_id = fields.Many2one(related="product_id.currency_id")

    @api.depends("alert_type", "product_id", "partner_id", "purchase_id")
    def _compute_name(self):
        types = dict(self._fields["alert_type"]._description_selection(self.env))
        for a in self:
            target = a.product_id.display_name or a.purchase_id.name or a.partner_id.name or ""
            a.name = "%s: %s" % (types.get(a.alert_type, ""), target)

    @api.depends("severity")
    def _compute_severity_rank(self):
        for a in self:
            a.severity_rank = SEVERITY_RANK.get(a.severity, 0)

    def _compute_score_label(self):
        cur = self.env.company.currency_id.name
        for a in self:
            if a.alert_type in ("stockout", "orderby"):
                a.score_label = _("Estimated sales at risk (%s), not profit", cur)
            elif a.alert_type == "dead_stock":
                a.score_label = _("Stock left over, at cost (%s)", cur)
            elif a.alert_type == "supplier_drop":
                a.score_label = _("Increase in late share (points)")
            else:
                a.score_label = _("No score")

    # ---- access: owners may only review ------------------------------------
    def write(self, vals):
        if not self.env.su and not self.env.user.has_group("season_cockpit.group_admin"):
            if set(vals) - REVIEW_FIELDS:
                raise AccessError(_("You can only review alerts."))
        return super().write(vals)

    def _review(self, state):
        self.write({"review_state": state, "reviewer_id": self.env.uid, "review_date": fields.Datetime.now()})
        return True

    def action_relevant(self):
        return self._review("relevant")

    def action_not_relevant(self):
        return self._review("not_relevant")

    def action_reset_review(self):
        self.write({"review_state": "new", "reviewer_id": False, "review_date": False})
        return True

    # ---- built by the engine ----------------------------------------------
    @api.model
    def _vals_from_result(self, r, as_of, lang):
        return {
            "key": r.key,
            "alert_type": r.type,
            "product_id": r.product_id or False,
            "partner_id": r.partner_id or False,
            "purchase_id": r.po_id or False,
            "supplierinfo_id": r.supplierinfo_id or False,
            "as_of_date": as_of,
            "severity": r.severity,
            "method": r.method or False,
            "score": r.score,
            "model_version": r.model_version or False,
            "low_confidence": r.low_confidence,
            "date_run_out": r.date_run_out or False,
            "date_order_by": r.date_order_by or False,
            "suggested_partner_id": r.suggested_partner_id or False,
            "suggested_qty": r.suggested_qty or 0.0,
            "explanation": self.with_context(lang=lang)._explain(r),
            "data_json": json.dumps(r.data, default=_json_default, ensure_ascii=False, sort_keys=True),
        }

    def _explain(self, r):
        """Plain explanation with its numbers, in the language of the context (``_`` uses it)."""
        lang = self.env.lang or "en_US"
        cur = self.env.company.currency_id.name or ""

        def d(value):
            return format_day(value, lang)

        def n(value, digits=0):
            return format_number(value, lang, digits)

        product = self.env["product.product"].browse(r.product_id).display_name if r.product_id else ""
        x = r.data
        if r.type == "stockout":
            if x["days_left"] == 1:
                text = _("%(product)s: stock for 1 day (%(stock)s units, about %(rate)s sold per open day), "
                         "runs out around %(run_out)s.",
                         product=product, stock=n(x["stock"]), rate=n(x["rate"], 2), run_out=d(x["run_out"]))
            else:
                text = _("%(product)s: stock for %(days)s days (%(stock)s units, about %(rate)s sold per open day), "
                         "runs out around %(run_out)s.",
                         product=product, days=x["days_left"], stock=n(x["stock"]), rate=n(x["rate"], 2),
                         run_out=d(x["run_out"]))
            if x.get("next_po"):
                text += " " + _("Supplier order %(po)s (%(partner)s) expected on %(date)s "
                                "(promised %(promised)s + usual delay of this supplier: %(delay)s days).",
                                po=x["next_po"], partner=x["next_partner"], date=d(x["next_date"]),
                                promised=d(x["next_promised"]), delay=x["next_delay"])
                if x.get("next_low"):
                    text += " " + _("Low confidence: this supplier has few past deliveries, a default delay is used.")
            else:
                text += " " + _("No supplier order on the way.")
            text += " " + _("Sales at risk: about %(amount)s %(currency)s.", amount=n(r.score), currency=cur)
            return text
        if r.type == "orderby":
            text = _("%(product)s: the season starts on %(start)s. Expected sales in its first %(cover)s open days: "
                     "about %(need)s units; stock + on order: %(avail)s.",
                     product=product, start=d(x["season_start"]), cover=x["cover_days"], need=n(x["need"]),
                     avail=n(x["stock"] + x["on_order"]))
            text += " " + _("Order from %(partner)s by %(date)s (lead time %(lead)s days + usual delay %(delay)s days).",
                            partner=x["partner"], date=d(x["order_by"]), lead=x["lead"], delay=x["delay"])
            if r.low_confidence:
                text += " " + _("Low confidence: only %(n)s past deliveries, the delay is %(pct)s%% of the lead time.",
                                n=x["deliveries"],
                                pct=n(self.env["season.cockpit.settings"]._get().default_delay_orderby_pct))
            if x.get("passed"):
                text += " " + _("This date has passed: order now.")
            if x.get("others"):
                text += " " + _("Other suppliers: %s.", ", ".join(
                    "%s (%s)" % (name, d(date.fromisoformat(ob) if isinstance(ob, str) else ob))
                    for name, ob in x["others"]))
            text += " " + _("Sales at risk: about %(amount)s %(currency)s.", amount=n(r.score), currency=cur)
            return text
        if r.type == "dead_stock":
            return _("%(product)s: stock + on order = %(avail)s units (%(stock)s in stock, %(on_order)s on order), "
                     "but expected sales over the next %(period)s days are only about %(expected)s units "
                     "(threshold: %(factor)s times). About %(amount)s %(currency)s of stock at cost would be left over.",
                     product=product, avail=n(x["stock"] + x["on_order"]), stock=n(x["stock"]),
                     on_order=n(x["on_order"]), period=x["period"], expected=n(x["expected"], 1),
                     factor=n(x["factor"], 1), amount=n(r.score), currency=cur)
        if r.type == "supplier_drop":
            return _("%(partner)s: %(recent)s%% of the last %(window)s deliveries were late (more than %(threshold)s "
                     "days), against %(earlier)s%% before. Deliveries known: %(n)s, the last one on %(last)s.",
                     partner=x["partner"], recent=n(x["recent"] * 100), window=x["window"],
                     threshold=x["threshold"], earlier=n(x["earlier"] * 100), n=x["deliveries"],
                     last=d(x["last_receipt"]))
        kind = x.get("kind")
        if kind == "negative_stock":
            return _("%(product)s: negative stock (%(stock)s units). Check the stock moves.",
                     product=product, stock=n(x["stock"]))
        if kind == "overdue_order":
            return _("Purchase order %(po)s (%(partner)s) was promised for %(promised)s, %(days)s days ago, "
                     "and %(qty)s units are still not received.",
                     po=x["po"], partner=x["partner"], promised=d(x["promised"]), days=x["days"], qty=n(x["qty"]))
        if kind == "no_lead_time":
            return _("Supplier line %(partner)s / %(product)s has no lead time.",
                     partner=x["partner"], product=x["product"])
        return ""

    # ---- draft purchase order (phase 4) ------------------------------------
    def _order_deadline(self):
        """Goods should arrive by the run-out date (stock-out) or the season start (order-by)."""
        self.ensure_one()
        if self.alert_type == "stockout":
            return self.date_run_out
        start = json.loads(self.data_json or "{}").get("season_start")
        return date.fromisoformat(start) if start else None

    def action_draft_po(self):
        """Open the draft order made for this alert, or propose one (nothing is created yet)."""
        self.ensure_one()
        if self.alert_type not in ("stockout", "orderby"):
            return False
        if self.draft_purchase_id and self.draft_purchase_id.state != "cancel":
            return {"type": "ir.actions.act_window", "res_model": "purchase.order",
                    "res_id": self.draft_purchase_id.id, "view_mode": "form", "views": [(False, "form")], "target": "current"}
        wizard = self.env["season.cockpit.po.wizard"].create({"alert_id": self.id})
        return {"type": "ir.actions.act_window", "res_model": wizard._name, "res_id": wizard.id,
                "view_mode": "form", "views": [(False, "form")], "target": "new", "name": _("Draft purchase order")}

    # ---- discount (dead stock) ---------------------------------------------
    def _data(self):
        self.ensure_one()
        return json.loads(self.data_json or "{}")

    @api.depends("discount_id.cancelled")
    def _compute_discount_active(self):
        for alert in self:
            alert.discount_active = bool(alert.discount_id) and not alert.discount_id.cancelled

    def action_discount(self):
        """Open the discount made for this alert, or propose one (nothing is created yet)."""
        self.ensure_one()
        if self.alert_type != "dead_stock":
            return False
        if self.discount_active:
            return {"type": "ir.actions.act_window", "res_model": "season.cockpit.discount",
                    "res_id": self.discount_id.id, "view_mode": "form", "views": [(False, "form")], "target": "current"}
        wizard = self.env["season.cockpit.discount.wizard"].create({"alert_id": self.id})
        return {"type": "ir.actions.act_window", "res_model": wizard._name, "res_id": wizard.id,
                "view_mode": "form", "views": [(False, "form")], "target": "new", "name": _("Propose a discount")}

    # ---- open the related record ------------------------------------------
    def action_open_target(self):
        self.ensure_one()
        target = self.purchase_id or self.product_id or self.partner_id
        if not target:
            return False
        return {"type": "ir.actions.act_window", "res_model": target._name, "res_id": target.id,
                "view_mode": "form", "views": [(False, "form")], "target": "current"}
