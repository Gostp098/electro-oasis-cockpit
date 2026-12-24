from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from ..core.data import Params

MONTHS = [(str(i), name) for i, name in enumerate(
    ["January", "February", "March", "April", "May", "June", "July", "August",
     "September", "October", "November", "December"], start=1)]
WEEKDAYS = [("0", "Monday"), ("1", "Tuesday"), ("2", "Wednesday"), ("3", "Thursday"),
            ("4", "Friday"), ("5", "Saturday"), ("6", "Sunday")]
DAY_FIELDS = ["closed_mon", "closed_tue", "closed_wed", "closed_thu", "closed_fri", "closed_sat", "closed_sun"]


class SeasonCockpitSettings(models.Model):
    _name = "season.cockpit.settings"
    _description = "Cockpit settings"

    name = fields.Char(default="Cockpit settings", readonly=True)
    as_of_date = fields.Date("Run as of date",
                             help="Calculations use only what was known at the end of this day (shop time). "
                                  "Empty means today.")
    horizon_days = fields.Integer("Watch period (days)", default=14,
                                  help="A stock-out alert is raised when the stock will run out within this many calendar days.")
    closed_mon = fields.Boolean("Monday")
    closed_tue = fields.Boolean("Tuesday")
    closed_wed = fields.Boolean("Wednesday")
    closed_thu = fields.Boolean("Thursday")
    closed_fri = fields.Boolean("Friday")
    closed_sat = fields.Boolean("Saturday")
    closed_sun = fields.Boolean("Sunday", default=True)
    dead_factor = fields.Float("Dead stock: stock above expected sales (×)", default=1.5,
                               help="Dead stock = stock and orders on the way above this many times the sales expected over the dead-stock period. 1.5 = 50 % more than needed.")
    dead_period_days = fields.Integer("Dead stock: period (days)", default=60,
                                      help="Expected sales over this many calendar days are compared with the stock.")
    late_threshold_days = fields.Integer("Late delivery: more than (days)", default=3,
                                         help="A delivery that arrives more than this many days after the planned date counts as late.")
    min_deliveries = fields.Integer("Deliveries needed to trust a supplier", default=5,
                                    help="Below this number, the default delays below are used and the forecast is marked uncertain.")
    default_delay_open = fields.Integer("Default delay of orders on the way (days)", default=3,
                                        help="Used when the supplier has too few deliveries.")
    default_delay_orderby_pct = fields.Float("Default delay for order-by dates (% of lead time)",
                                             default=25.0)
    drop_points = fields.Float("Supplier getting worse: rise in late deliveries (points)", default=25.0,
                               help="Alert when the share of late deliveries over the last deliveries is this many percentage points above the earlier ones.")
    drop_window = fields.Integer("Supplier getting worse: last deliveries compared", default=10)
    orderby_window_days = fields.Integer("Warn before the order-by date (days)", default=7,
                                         help="An order-by alert is raised this many days before the last day to order.")
    order_cover_open_days = fields.Integer("Suggested order covers (open days)", default=48,
                                           help="The suggested quantity covers the expected sales of this many open days (days the shop is open).")
    ml_min_months = fields.Integer("Months of sales needed for ML", default=24)
    notify_user_ids = fields.Many2many("res.users", string="Users to notify")
    lang = fields.Selection("_lang_get", string="Language", default=lambda self: self._default_lang())
    digest_weekday = fields.Selection(WEEKDAYS, string="Day of the summary", default="0")
    digest_time = fields.Float("Time of the summary", default=8.0, help="Shop time.")
    digest_webhook_url = fields.Char("n8n webhook URL", groups="season_cockpit.group_admin",
                                     help="Production URL of the n8n Webhook node, e.g. http://localhost:5678/webhook/season-cockpit-digest")
    digest_token = fields.Char("Webhook secret (optional)", groups="season_cockpit.group_admin",
                               help="Sent in the X-Season-Cockpit-Token header. Type the same value in the n8n Webhook node "
                                    "(Header Auth). Leave empty if the webhook has no authentication.")
    digest_auto = fields.Boolean("Send every week automatically", default=False,
                                 help="On the day of the summary, from its time (shop time). Off: only the button sends.")
    digest_last_sent = fields.Datetime("Last summary attempt", readonly=True)
    digest_last_ok = fields.Boolean("Last summary sent", readonly=True)
    digest_last_status = fields.Char("Last summary result", readonly=True)
    sales_mode = fields.Selection([("rules", "Rules"), ("ml", "ML")], string="Expected sales", default="rules",
                                  required=True,
                                  help="ML is used only for products with enough history; the others stay on rules.")
    delay_mode = fields.Selection([("rules", "Rules"), ("ml", "ML")], string="Expected arrival", default="rules",
                                  required=True,
                                  help="ML is used only for suppliers with enough deliveries; the others stay on rules.")
    pricelist_id = fields.Many2one("product.pricelist", "Standard price list", readonly=True,
                                   help="Created by Cockpit; discounts are dated rules in this price list.")
    discount_max_pct = fields.Float("Maximum discount (%)", default=40.0)
    discount_allow_below_cost = fields.Boolean("Allow discounts below cost", default=False)
    discount_days = fields.Integer("Default discount length (days)", default=28)
    use_ml_sales = fields.Boolean("Use ML for expected sales", compute="_compute_use_ml", inverse="_inverse_use_ml_sales",
                                  help="Off: rules. On: ML for products with enough history. Alerts are recalculated at once.")
    use_ml_delay = fields.Boolean("Use ML for expected arrival", compute="_compute_use_ml", inverse="_inverse_use_ml_delay",
                                  help="Off: rules. On: ML for suppliers with enough deliveries. Alerts are recalculated at once.")
    ml_months = fields.Integer("Months of sales available", compute="_compute_ml_offer")
    ml_offered = fields.Boolean("Enough history for ML", compute="_compute_ml_offer")
    ml_sales_version = fields.Char("Sales model", compute="_compute_ml_offer")
    ml_delay_version = fields.Char("Delay model", compute="_compute_ml_offer")
    last_run = fields.Datetime("Last calculation", readonly=True)
    last_run_as_of = fields.Date("Last calculation as of", readonly=True)
    seasons_seeded = fields.Boolean(readonly=True)

    @api.model
    def _lang_get(self):
        return self.env["res.lang"].get_installed()

    @api.model
    def _default_lang(self):
        codes = [code for code, _name in self._lang_get()]
        return "fr_FR" if "fr_FR" in codes else (codes[0] if codes else False)

    @api.model
    def _get(self):
        rec = self.sudo().search([], limit=1)
        return rec or self.sudo().create({})

    @api.constrains(*DAY_FIELDS)
    def _check_open_days(self):
        for rec in self:
            if all(rec[f] for f in DAY_FIELDS):
                raise ValidationError(_("The shop must be open at least one day a week."))

    @api.constrains("horizon_days", "dead_period_days", "min_deliveries", "drop_window", "order_cover_open_days",
                    "dead_factor")
    def _check_positive(self):
        for rec in self:
            if min(rec.horizon_days, rec.dead_period_days, rec.min_deliveries, rec.drop_window,
                   rec.order_cover_open_days) < 1 or rec.dead_factor <= 0:
                raise ValidationError(_("Days, counts and the dead-stock factor must be positive."))

    @api.depends("ml_min_months", "as_of_date")
    def _compute_ml_offer(self):
        loader = self.env["season.cockpit.loader"]
        Model = self.env["season.cockpit.ml.model"]
        for rec in self:
            as_of = rec.as_of_date or loader._today()
            first = loader._first_sale_day(as_of)
            rec.ml_months = ((as_of.year - first.year) * 12 + as_of.month - first.month + 1) if first else 0
            rec.ml_offered = rec.ml_months >= rec.ml_min_months
            rec.ml_sales_version = Model._latest("sales").name or False
            rec.ml_delay_version = Model._latest("delay").name or False

    @api.depends("sales_mode", "delay_mode")
    def _compute_use_ml(self):
        for rec in self:
            rec.use_ml_sales = rec.sales_mode == "ml"
            rec.use_ml_delay = rec.delay_mode == "ml"

    def _inverse_use_ml_sales(self):
        for rec in self:
            rec.sales_mode = "ml" if rec.use_ml_sales else "rules"

    def _inverse_use_ml_delay(self):
        for rec in self:
            rec.delay_mode = "ml" if rec.use_ml_delay else "rules"

    def write(self, vals):
        before = {rec.id: (rec.sales_mode, rec.delay_mode) for rec in self}
        res = super().write(vals)
        # the switches (use_ml_*) write the modes through a nested write: recalculate only there, once
        if ({"sales_mode", "delay_mode"} & set(vals)
                and any(before[rec.id] != (rec.sales_mode, rec.delay_mode) for rec in self)):
            # switching Rules <-> ML: recalculate now so every screen shows the chosen mode
            self.env["season.cockpit.engine"]._run()
        return res

    @api.constrains("sales_mode", "delay_mode")
    def _check_ml_mode(self):
        for rec in self:
            for mode, kind, label in ((rec.sales_mode, "sales", _("expected sales")),
                                      (rec.delay_mode, "delay", _("expected arrival"))):
                if mode != "ml":
                    continue
                if not rec.ml_offered:
                    raise ValidationError(_("ML needs at least %(n)s months of sales; there are %(have)s.",
                                            n=rec.ml_min_months, have=rec.ml_months))
                if not self.env["season.cockpit.ml.model"]._latest(kind):
                    raise ValidationError(_("Train the models first (no model for %s).", label))

    @api.constrains("discount_max_pct", "discount_days")
    def _check_discount_settings(self):
        for rec in self:
            if not 0 < rec.discount_max_pct <= 90 or rec.discount_days < 1:
                raise ValidationError(_("The maximum discount must be between 0 and 90 %, the length at least 1 day."))

    def _ensure_pricelist(self):
        """The shop's standard price list (normal prices; discounts are dated rules in it). Created once."""
        self.ensure_one()
        if self.pricelist_id:
            return self.pricelist_id
        company = self.env.company
        pricelist = self.env["product.pricelist"].sudo().create({
            "name": "Prix public",          # Odoo shows the currency next to it
            "currency_id": company.currency_id.id,
            "company_id": company.id,
            "sequence": 1,
        })
        self.sudo().pricelist_id = pricelist
        return pricelist

    @api.model
    def _setup_pricelists(self):
        """Install step (user decision 2026-12-22): turn on Odoo's Pricelists feature and create the
        standard price list, so that discounts can be real dated price rules. Existing orders are untouched."""
        group = self.env.ref("product.group_product_pricelist")
        self.env.ref("base.group_user").sudo().write({"implied_ids": [(4, group.id)]})
        pricelist = self._get()._ensure_pricelist()
        if pricelist.name == "Public price (%s)" % pricelist.currency_id.name:     # first version's name
            pricelist.sudo().name = "Prix public"

    def action_send_digest(self):
        return self.env["season.cockpit.digest"].action_send_now()

    def action_train_ml(self):
        return self.env["season.cockpit.ml.model"].action_train()

    def closed_weekdays(self):
        self.ensure_one()
        return tuple(i for i, f in enumerate(DAY_FIELDS) if self[f])

    def _params(self, as_of):
        self.ensure_one()
        return Params(
            as_of=as_of, horizon_days=self.horizon_days, closed_weekdays=self.closed_weekdays(),
            dead_factor=self.dead_factor, dead_period_days=self.dead_period_days,
            late_threshold_days=self.late_threshold_days, min_deliveries=self.min_deliveries,
            default_delay_open=self.default_delay_open, default_delay_orderby_pct=self.default_delay_orderby_pct,
            drop_points=self.drop_points, drop_window=self.drop_window,
            orderby_window_days=self.orderby_window_days, order_cover_open_days=self.order_cover_open_days,
        )

    @api.model
    def action_open(self):
        return {
            "type": "ir.actions.act_window",
            "name": _("Settings"),
            "res_model": self._name,
            "res_id": self._get().id,
            "view_mode": "form",
            "views": [(False, "form")],
            "target": "current",
        }

    def action_recalculate(self):
        return self.env["season.cockpit.engine"].action_recalculate()


class SeasonCockpitSeason(models.Model):
    _name = "season.cockpit.season"
    _description = "Season calendar per product category"
    _order = "category_id"

    category_id = fields.Many2one("product.category", "Product category", required=True, ondelete="cascade")
    start_month = fields.Selection(MONTHS, "Season starts", required=True)
    end_month = fields.Selection(MONTHS, "Season ends", required=True)

    _sql_constraints = [("category_uniq", "unique(category_id)", "This category already has a season.")]

    @api.model
    def _seed_defaults(self):
        """Run at each install/update; does its work only once.

        Season calendar: air conditioning and ventilation May-September,
        heating November-February, everything else all year. Also moves the
        phase-1 "as of" parameter into the settings.
        """
        settings = self.env["season.cockpit.settings"]._get()
        if settings.seasons_seeded:
            return
        Category = self.env["product.category"].sudo()
        for name, start, end in (("Climatisation", "5", "9"), ("Ventilation", "5", "9"), ("Chauffage", "11", "2")):
            cat = Category.search([("name", "=", name)], limit=1)
            if cat and not self.sudo().search([("category_id", "=", cat.id)]):
                self.sudo().create({"category_id": cat.id, "start_month": start, "end_month": end})
        param = self.env["ir.config_parameter"].sudo().search([("key", "=", "season_cockpit.as_of_date")])
        vals = {"seasons_seeded": True}
        if param and not settings.as_of_date:
            vals["as_of_date"] = param.value
        param.unlink()
        settings.write(vals)

    @api.depends("category_id", "start_month", "end_month")
    def _compute_display_name(self):
        for rec in self:
            rec.display_name = rec.category_id.display_name or ""


class SeasonCockpitEstimate(models.Model):
    _name = "season.cockpit.estimate"
    _description = "Starter sales estimate per product"
    _order = "categ_id, product_id"

    product_id = fields.Many2one("product.product", "Product", required=True, ondelete="cascade",
                                 domain=[("detailed_type", "=", "product")])
    default_code = fields.Char(related="product_id.default_code", string="Reference")
    categ_id = fields.Many2one(related="product_id.categ_id", store=True, string="Category")
    is_seasonal = fields.Boolean("Seasonal", compute="_compute_season")
    season_label = fields.Char("Season", compute="_compute_season")
    units_season = fields.Float("Units in a season month",
                                help="Expected units sold in one month of the season. "
                                     "For an all-year product: expected units in any month.")
    units_off = fields.Float("Units in an off-season month",
                             help="Expected units sold in one month outside the season (seasonal products only).")
    method = fields.Selection([("rule_history", "Last year's sales"), ("rule_starter", "Estimate entered"),
                               ("ml", "Machine learning (ML)")], string="Forecast source", readonly=True)
    missing = fields.Boolean("Estimate missing", readonly=True,
                             help="No estimate and not enough history: no sales-based alert for this product.")
    last_run_as_of = fields.Date("Checked as of", readonly=True)

    _sql_constraints = [("product_uniq", "unique(product_id)", "There is already an estimate for this product.")]

    @api.depends("product_id.categ_id")
    def _compute_season(self):
        loader = self.env["season.cockpit.loader"]
        seasons = loader._seasons_by_category()
        names = dict(self.env["season.cockpit.season"]._fields["start_month"]._description_selection(self.env))
        for rec in self:
            s = loader._season_for(rec.product_id.categ_id, seasons)
            rec.is_seasonal = bool(s)
            if s:
                rec.season_label = "%s - %s" % (names[str(s.start_month)], names[str(s.end_month)])
            else:
                rec.season_label = _("All year")

    @api.model
    def _sync_products(self):
        """Make sure every storable product has a row."""
        have = set(self.sudo().search([]).mapped("product_id").ids)
        todo = self.env["season.cockpit.loader"]._storable_products().filtered(lambda p: p.id not in have)
        if todo:
            self.sudo().create([{"product_id": p.id} for p in todo])

    @api.model
    def action_open_list(self, missing_only=False):
        self._sync_products()
        action = self.env["ir.actions.act_window"]._for_xml_id(
            "season_cockpit.action_estimate_missing" if missing_only else "season_cockpit.action_estimate")
        return action
