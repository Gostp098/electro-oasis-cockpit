import json
import logging

from odoo import _, api, fields, models
from odoo.exceptions import AccessError

from ..core.alerts import run_alerts
from ..core.arrival import RuleArrival
from ..core.ml_delay import DelayModel
from ..core.ml_runtime import MLArrival, MLSales
from ..core.ml_sales import WeeklySalesModel
from ..core.sales import RuleSales

_logger = logging.getLogger(__name__)


class SeasonCockpitEngine(models.AbstractModel):
    _name = "season.cockpit.engine"
    _description = "Season Cockpit calculation"

    # ---- the models used for the two predictions (ML can be plugged in here later)
    @api.model
    def _sales_model(self, inputs, params):
        """Rules, or ML when the administrator switched it on (ML falls back to rules per product)."""
        if self.env["season.cockpit.settings"]._get().sales_mode == "ml":
            rec = self.env["season.cockpit.ml.model"]._latest("sales")
            if rec:
                return MLSales(WeeklySalesModel.from_dict(json.loads(rec.model_json)), rec.name)
        return RuleSales()

    @api.model
    def _arrival_model(self, inputs, params):
        """Rules, or ML when switched on (ML falls back to rules per supplier)."""
        if self.env["season.cockpit.settings"]._get().delay_mode == "ml":
            rec = self.env["season.cockpit.ml.model"]._latest("delay")
            if rec:
                return MLArrival(inputs.deliveries, params, DelayModel.from_dict(json.loads(rec.model_json)), rec.name)
        return RuleArrival(inputs.deliveries, params)

    # ---- calculation without saving ---------------------------------------
    @api.model
    def _compute(self, as_of=None, product_ids=None, partner_ids=None, overrides=None):
        """Load data, run the calculation, return (RunOutput, Params, Inputs). Writes nothing."""
        settings = self.env["season.cockpit.settings"]._get()
        loader = self.env["season.cockpit.loader"]
        as_of = as_of or loader._as_of_date()
        params = settings._params(as_of)
        for k, v in (overrides or {}).items():
            setattr(params, k, v)
        inputs = loader._load_inputs(as_of, product_ids, partner_ids)
        out = run_alerts(inputs, params, self._sales_model(inputs, params), self._arrival_model(inputs, params))
        return out, params, inputs

    # ---- calculation and saving -------------------------------------------
    @api.model
    def _run(self, as_of=None, product_ids=None, partner_ids=None):
        """Update the alerts: one problem = one open alert; reviews are never erased."""
        out, params, inputs = self._compute(as_of, product_ids, partner_ids)
        settings = self.env["season.cockpit.settings"]._get()
        Alert = self.env["season.cockpit.alert"].sudo()
        lang = settings.lang or "en_US"

        scope = [("is_open", "=", True)]
        if product_ids is not None or partner_ids is not None:
            pids = [p.id for p in inputs.products]
            parts = list(partner_ids or [])
            scope += ["|", ("product_id", "in", pids), "&", ("product_id", "=", False), ("partner_id", "in", parts)]
        existing = {a.key: a for a in Alert.search(scope)}
        seen, created, updated = set(), 0, 0
        for r in out.alerts:
            vals = Alert._vals_from_result(r, params.as_of, lang)
            seen.add(r.key)
            alert = existing.get(r.key)
            if alert:
                alert.write(vals)
                updated += 1
            else:
                vals.update(is_open=True, date_opened=params.as_of)
                Alert.create(vals)
                created += 1
        gone = Alert.browse([a.id for k, a in existing.items() if k not in seen])
        gone.write({"is_open": False, "date_closed": params.as_of})

        # methods per product, for the estimates list and the "missing estimates" list
        Estimate = self.env["season.cockpit.estimate"].sudo()
        Estimate._sync_products()
        for e in Estimate.search([("product_id", "in", list(out.products))]):
            info = out.products[e.product_id.id]
            e.write({"method": info.method or False, "missing": info.method is None,
                     "last_run_as_of": params.as_of})
        if product_ids is None and partner_ids is None:
            settings.write({"last_run": fields.Datetime.now(), "last_run_as_of": params.as_of})
        _logger.info("Season Cockpit as of %s: %s alerts created, %s updated, %s closed",
                     params.as_of, created, updated, len(gone))
        return {"created": created, "updated": updated, "closed": len(gone)}

    @api.model
    def _order_proposal(self, product_id, deadline=None):
        """Draft-order proposal for one product, as of the as-of date. Writes nothing.

        Returns (best option or None, all options, Params); see core.alerts.new_order_options.
        """
        from ..core.alerts import new_order_options
        from ..core.calendar import OpenCalendar
        settings = self.env["season.cockpit.settings"]._get()
        loader = self.env["season.cockpit.loader"]
        params = settings._params(loader._as_of_date())
        inputs = loader._load_inputs(params.as_of, [product_id])
        if not inputs.products:
            return None, [], params
        product = inputs.products[0]
        cal = OpenCalendar(params.closed_weekdays)
        fc = self._sales_model(inputs, params).forecast(product, cal, params.as_of)
        if fc is None:
            return None, [], params
        best, opts = new_order_options(product, fc, params, cal, self._arrival_model(inputs, params), deadline)
        return best, opts, params

    @api.model
    def _cron_run(self):
        self._run()

    @api.model
    def action_recalculate(self):
        if not self.env.user.has_group("season_cockpit.group_admin"):
            raise AccessError(_("Only a Season Cockpit administrator can recalculate."))
        res = self._run()
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": _("Alerts recalculated"),
                "message": _("%(created)s new, %(updated)s updated, %(closed)s closed.", **res),
                "type": "success",
            },
        }
