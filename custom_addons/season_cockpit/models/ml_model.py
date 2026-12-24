"""Stored ML models (one record per trained version) and their rules-vs-ML comparison."""
import json
import logging
from datetime import timedelta

from dateutil.relativedelta import relativedelta
from markupsafe import Markup, escape

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

from ..core import ml_delay, ml_sales
from ..core.calendar import OpenCalendar
from .alert import format_day, format_number

_logger = logging.getLogger(__name__)
ALPHAS = (0.1, 1.0, 10.0, 100.0)
TEST_MONTHS = 6
VALIDATION_MONTHS = 3


class SeasonCockpitMlModel(models.Model):
    _name = "season.cockpit.ml.model"
    _description = "Cockpit ML model"
    _order = "id desc"

    name = fields.Char("Version", required=True, readonly=True)
    kind = fields.Selection([("sales", "Expected sales (weekly)"), ("delay", "Expected arrival (delay)")],
                            required=True, readonly=True)
    in_use = fields.Boolean("Latest version", readonly=True,
                            help="Used when ML is switched on for this prediction in the settings.")
    trained_at = fields.Datetime("Trained on", readonly=True)
    as_of_date = fields.Date("Data as of", readonly=True)
    train_end = fields.Date("Trained on data up to", readonly=True)
    test_start = fields.Date("Test from", readonly=True)
    test_end = fields.Date("Test to", readonly=True)
    alpha = fields.Float("Regularisation (chosen on validation)", readonly=True,
                         help="How strongly the model is kept simple: a higher value gives smoother, more cautious forecasts. "
                              "Chosen automatically on months kept aside for validation.")
    n_train = fields.Integer("Training rows", readonly=True)
    n_test = fields.Integer("Test rows", readonly=True)
    model_json = fields.Text(readonly=True)
    metrics_json = fields.Text(readonly=True)
    ml_error = fields.Float("ML error", readonly=True, digits=(16, 2),
                            help="Sales: WAPE in % (sum of absolute errors / units sold). Delay: mean absolute error in days.")
    rules_error = fields.Float("Rules error", readonly=True, digits=(16, 2),
                               help="Same error measure as for ML, for the rules on the same test period. Lower is better.")
    ml_bias = fields.Float("ML bias / on time", readonly=True, digits=(16, 1),
                           help="Sales: bias in % (negative = predicts too low). Delay: % of orders arrived by the predicted day.")
    rules_bias = fields.Float("Rules bias / on time", readonly=True, digits=(16, 1),
                              help="Same measure as for ML, for the rules on the same test period.")
    comparison_html = fields.Html("Rules vs ML", compute="_compute_comparison_html", sanitize=False)

    # ---- display -----------------------------------------------------------
    @api.depends("metrics_json")
    def _compute_comparison_html(self):
        lang = self.env.lang or "en_US"
        num = lambda v, d=1: format_number(v, lang, d)
        for rec in self:
            m = json.loads(rec.metrics_json or "{}")
            if not m:
                rec.comparison_html = False
                continue
            if rec.kind == "sales":
                head = [_("Group"), _("Rows"), _("Units sold"), _("ML error (WAPE)"), _("Rules error (WAPE)"),
                        _("ML bias"), _("Rules bias")]
                fmt = lambda g: [g["label"], g["rows"], num(g["units"], 0), num(100 * g["ml"]["wape"]) + " %",
                                 num(100 * g["rules"]["wape"]) + " %", num(100 * g["ml"]["bias"]) + " %",
                                 num(100 * g["rules"]["bias"]) + " %"]
                better = lambda g: g["ml"]["wape"] < g["rules"]["wape"]
            else:
                head = [_("Group"), _("Orders"), _("ML error (days)"), _("Rules error (days)"),
                        _("ML: arrived by predicted day"), _("Rules: arrived by predicted day"),
                        _("ML: days late after prediction"), _("Rules: days late after prediction")]
                fmt = lambda g: [g["label"], g["rows"], num(g["ml"]["mae"], 2), num(g["rules"]["mae"], 2),
                                 num(100 * g["ml"]["covered"], 0) + " %", num(100 * g["rules"]["covered"], 0) + " %",
                                 num(g["ml"]["late_after"], 2), num(g["rules"]["late_after"], 2)]
                better = lambda g: g["ml"]["mae"] < g["rules"]["mae"]
            html = Markup('<table class="table table-sm"><thead><tr>%s</tr></thead><tbody>') % Markup("").join(
                Markup("<th>%s</th>") % h for h in head)
            for g in m.get("groups", []):
                cls = "fw-bold" if g.get("total") else ""
                cells = Markup("").join(Markup("<td>%s</td>") % escape(c) for c in fmt(g))
                mark = Markup(' <span class="badge text-bg-success">%s</span>') % _("ML better") if better(g) else ""
                html += Markup('<tr class="%s">%s</tr>') % (cls, cells + Markup("<td>%s</td>") % mark)
            html += Markup("</tbody></table>")
            html += Markup('<p class="text-muted small">%s</p>') % _(
                "Trained on data up to %(train_end)s, tested from %(start)s to %(end)s. The regularisation was chosen "
                "on the last %(val)s months of the training period, before looking at the test. Simulated data: this "
                "shows how the methods compare on it, not how accurate they would be in a real shop.",
                train_end=format_day(rec.train_end, lang), start=format_day(rec.test_start, lang),
                end=format_day(rec.test_end, lang), val=VALIDATION_MONTHS)
            rec.comparison_html = html

    # ---- training -----------------------------------------------------------
    @api.model
    def _next_version(self, kind):
        return "%s-%s" % (kind, self.search_count([("kind", "=", kind)]) + 1)

    @api.model
    def _split(self, as_of):
        test_start = as_of - relativedelta(months=TEST_MONTHS) + timedelta(days=1)
        train_end = test_start - timedelta(days=1)
        val_start = train_end - relativedelta(months=VALIDATION_MONTHS) + timedelta(days=1)
        return dict(test_end=as_of, test_start=test_start, train_end=train_end,
                    val_start=val_start, val_train_end=val_start - timedelta(days=1))

    def action_train(self):
        """Train both models as of the as-of date; the new versions become the latest ones.

        Never switches ML on: that stays the administrator's choice in the settings.
        Not @api.model: the list-header button passes the selected ids (ignored here).
        """
        if not self.env.user.has_group("season_cockpit.group_admin"):
            raise AccessError(_("Only a Cockpit administrator can train the models."))
        Model = self.browse().sudo()
        Model._train_sales()
        Model._train_delay()
        return {
            "type": "ir.actions.act_window", "res_model": self._name, "view_mode": "tree,form", "views": [(False, "tree"), (False, "form")],
            "name": _("Rules vs ML"), "target": "current",
        }

    @api.model
    def _train_sales(self):
        settings = self.env["season.cockpit.settings"]._get()
        loader = self.env["season.cockpit.loader"]
        as_of = loader._as_of_date()
        sp = self._split(as_of)
        params = settings._params(as_of)
        cal = OpenCalendar(params.closed_weekdays)
        inputs = loader._load_inputs(as_of)
        products = [p for p in inputs.products if p.history_start]
        try:
            scores = []
            for alpha in ALPHAS:
                _m, _n, res = ml_sales.backtest(products, cal, sp["val_train_end"], sp["val_start"], sp["train_end"], alpha)
                scores.append((ml_sales.error_summary(res, "ml")["wape"], alpha))
            alpha = min(scores)[1]
            model, n_train, res = ml_sales.backtest(products, cal, sp["train_end"], sp["test_start"], sp["test_end"], alpha)
        except ValueError as e:
            raise UserError(_("Not enough sales history to train the sales model (%s).", e)) from e
        categ = {p.id: p.categ_id.display_name for p in self.env["product.product"].sudo().browse([x.id for x in products])}
        groups = [self._sales_group(_("All products"), res, total=True)]
        for name in sorted({categ[r["product"].id] for r in res}):
            groups.append(self._sales_group(name, [r for r in res if categ[r["product"].id] == name]))
        for h in ml_sales.HORIZONS:
            groups.append(self._sales_group(_("%s week(s) ahead", h), [r for r in res if r["h"] == h]))
        return self._store("sales", as_of, sp, alpha, n_train, len(res), model.to_dict(), groups,
                           groups[0]["ml"]["wape"] * 100, groups[0]["rules"]["wape"] * 100,
                           groups[0]["ml"]["bias"] * 100, groups[0]["rules"]["bias"] * 100)

    @staticmethod
    def _sales_group(label, res, total=False):
        return dict(label=label, total=total, rows=len(res), units=sum(r["actual"] for r in res),
                    ml=ml_sales.error_summary(res, "ml"), rules=ml_sales.error_summary(res, "rules"))

    @api.model
    def _train_delay(self):
        settings = self.env["season.cockpit.settings"]._get()
        loader = self.env["season.cockpit.loader"]
        as_of = loader._as_of_date()
        sp = self._split(as_of)
        params = settings._params(as_of)
        rows = [r for r in loader._order_rows() if r.ordered <= as_of]
        rows = [r if r.receipt is None or r.receipt <= as_of
                else ml_delay.OrderRow(r.po_id, r.po_name, r.partner_id, r.ordered, r.promised, None) for r in rows]
        first = min((r.ordered for r in rows), default=as_of)
        try:
            scores = []
            for alpha in ALPHAS:
                _m, _n, res = ml_delay.backtest(rows, params, first, sp["val_train_end"], sp["val_start"], sp["train_end"], alpha)
                scores.append((ml_delay.delay_summary(res, "ml")["mae"] if res else 0.0, alpha))
            alpha = min(scores)[1]
            model, n_train, res = ml_delay.backtest(rows, params, first, sp["train_end"], sp["test_start"], sp["test_end"], alpha)
        except ValueError as e:
            raise UserError(_("Not enough deliveries to train the delay model (%s).", e)) from e
        names = {p.id: p.name for p in self.env["res.partner"].sudo().browse(list({r["order"].partner_id for r in res}))}
        groups = [self._delay_group(_("All suppliers"), res, total=True)]
        for pid in sorted(names, key=lambda i: names[i]):
            groups.append(self._delay_group(names[pid], [r for r in res if r["order"].partner_id == pid]))
        return self._store("delay", as_of, sp, alpha, n_train, len(res), model.to_dict(), groups,
                           groups[0]["ml"]["mae"], groups[0]["rules"]["mae"],
                           groups[0]["ml"]["covered"] * 100, groups[0]["rules"]["covered"] * 100)

    @staticmethod
    def _delay_group(label, res, total=False):
        return dict(label=label, total=total, rows=len(res),
                    ml=ml_delay.delay_summary(res, "ml"), rules=ml_delay.delay_summary(res, "rules"))

    @api.model
    def _store(self, kind, as_of, sp, alpha, n_train, n_test, model_dict, groups, ml_err, rules_err, ml_b, rules_b):
        self.search([("kind", "=", kind), ("in_use", "=", True)]).write({"in_use": False})
        rec = self.create({
            "name": self._next_version(kind), "kind": kind, "in_use": True, "trained_at": fields.Datetime.now(),
            "as_of_date": as_of, "train_end": sp["train_end"], "test_start": sp["test_start"],
            "test_end": sp["test_end"], "alpha": alpha, "n_train": n_train, "n_test": n_test,
            "model_json": json.dumps(model_dict), "metrics_json": json.dumps({"groups": groups}),
            "ml_error": ml_err, "rules_error": rules_err, "ml_bias": ml_b, "rules_bias": rules_b,
        })
        _logger.info("Cockpit: trained %s (alpha %s, %s training rows, %s test rows)", rec.name, alpha,
                     n_train, n_test)
        return rec

    @api.model
    def _latest(self, kind):
        return self.sudo().search([("kind", "=", kind), ("in_use", "=", True)], limit=1)
