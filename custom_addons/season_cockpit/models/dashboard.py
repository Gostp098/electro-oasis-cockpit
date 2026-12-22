"""Data of the one-screen dashboard (read only: nothing is saved here)."""
from datetime import timedelta

from odoo import _, api, models
from odoo.exceptions import AccessError

from .alert import format_day, format_number

WEEK = 6   # "this week" = order-by date within the next 7 days (as-of day included), or passed


class SeasonCockpitDashboard(models.AbstractModel):
    _name = "season.cockpit.dashboard"
    _description = "Season Cockpit dashboard"

    @api.model
    def set_ml(self, kind, on):
        """Dashboard switch: ML on/off for 'sales' or 'delay' (admin only; alerts are recalculated)."""
        if not self.env.user.has_group("season_cockpit.group_admin"):
            raise AccessError(_("Only a Season Cockpit administrator can switch between rules and ML."))
        field = {"sales": "sales_mode", "delay": "delay_mode"}[kind]
        self.env["season.cockpit.settings"]._get().write({field: "ml" if on else "rules"})
        return True

    @api.model
    def get_data(self):
        if not self.env.user.has_group("season_cockpit.group_owner"):
            raise AccessError(_("Only Season Cockpit users can open the dashboard."))
        lang = self.env.lang or "en_US"
        engine = self.env["season.cockpit.engine"]
        settings = self.env["season.cockpit.settings"]._get()
        out, params, inputs = engine._compute()
        as_of = params.as_of
        day = lambda v: format_day(v, lang) if v else ""
        num = lambda v, digits=0: format_number(v, lang, digits)
        cur = self.env.company.currency_id.name or ""
        sel = lambda model, field: dict(self.env[model]._fields[field]._description_selection(self.env))
        types, sevs = sel("season.cockpit.alert", "alert_type"), sel("season.cockpit.alert", "severity")
        reviews, methods = sel("season.cockpit.alert", "review_state"), sel("season.cockpit.alert", "method")

        # access is checked by this search; names of related records (purchase orders...) are read with sudo
        alerts = self.env["season.cockpit.alert"].search([("is_open", "=", True)]).sudo()   # most important first

        # ---- orders to place this week -----------------------------------
        orders = []
        for a in alerts.filtered(lambda a: a.alert_type in ("stockout", "orderby")):
            if a.date_order_by and a.date_order_by > as_of + timedelta(days=WEEK):
                continue
            now = not a.date_order_by or a.date_order_by <= as_of
            orders.append({
                "alert_id": a.id,
                "type": types.get(a.alert_type),
                "product": a.product_id.display_name,
                "supplier": a.suggested_partner_id.name or "",
                "order_by": _("Now") if now else day(a.date_order_by),
                "now": now,
                "sort": a.date_order_by.isoformat() if a.date_order_by else "",
                "qty": num(a.suggested_qty) if a.suggested_qty else "",
                "run_out": day(a.date_run_out),
                "low": a.low_confidence,
                "can_order": bool(a.suggested_qty),     # 0 = already covered by orders on the way
                "draft": a.draft_purchase_id.name if a.draft_purchase_id and a.draft_purchase_id.state != "cancel"
                else "",
            })
        orders.sort(key=lambda o: (not o["now"], o["sort"]))

        # ---- open alerts ------------------------------------------------------
        alert_rows = [{
            "id": a.id,
            "type": types.get(a.alert_type),
            "target": a.product_id.display_name or a.purchase_id.name or a.partner_id.name or "",
            "severity": a.severity,
            "severity_label": sevs.get(a.severity),
            "score": num(a.score) if a.score else "",
            "score_unit": ("%s" % cur) if a.alert_type in ("stockout", "orderby", "dead_stock")
            else (_("pts") if a.alert_type == "supplier_drop" else ""),
            "explanation": a.explanation or "",
            "low": a.low_confidence,
            "review": a.review_state,
            "review_label": reviews.get(a.review_state),
            "method": methods.get(a.method, ""),
            "dead_stock": a.alert_type == "dead_stock",
            "discount": a.discount_id.name if a.discount_active else "",
        } for a in alerts]

        # ---- stock cover, lowest first --------------------------------------
        cover = []
        for p in inputs.products:
            info = out.products[p.id]
            cover.append({
                "product_id": p.id,
                "product": p.name,
                "stock": num(p.stock),
                "on_order": num(info.on_order) if info.on_order else "",
                "rate": num(info.rate, 2) if info.method else "",
                "cover": num(info.cover, 0) if info.cover is not None else "",
                "cover_value": info.cover,
                "level": ("danger" if info.cover is not None and info.cover < params.horizon_days * 6 / 7
                          else "warning" if info.cover is not None and info.cover < 28 else ""),
                "method": methods.get(info.method, "") if info.method else _("Missing estimate"),
                "missing": info.method is None,
            })
        cover.sort(key=lambda c: (c["cover_value"] is None, c["cover_value"] or 0.0, c["product"]))

        # ---- supplier reliability --------------------------------------------
        arrival = engine._arrival_model(inputs, params)
        drop = set(alerts.filtered(lambda a: a.alert_type == "supplier_drop").partner_id.ids)
        partner_ids = {sl.partner_id for sl, _label in inputs.all_supplier_lines} | {d.partner_id for d in inputs.deliveries}
        suppliers = []
        for partner in self.env["res.partner"].sudo().browse(sorted(partner_ids)):
            h = arrival.history(partner.id, as_of)
            late = sum(1 for d in h if d.delay > params.late_threshold_days)
            delay = arrival.usual_delay(partner.id, as_of)
            suppliers.append({
                "partner_id": partner.id,
                "name": partner.name,
                "deliveries": len(h),
                "late_share": num(100.0 * late / len(h)) + " %" if h else "",
                "usual_delay": delay.days,
                "low": delay.low_confidence,
                "drop": partner.id in drop,
            })
        suppliers.sort(key=lambda s: (-s["deliveries"], s["name"]))

        modes = sel("season.cockpit.settings", "sales_mode")
        mode = _("Sales: %(sales)s · Delays: %(delays)s", sales=modes.get(settings.sales_mode, ""),
                 delays=modes.get(settings.delay_mode, ""))
        return {
            "as_of": day(as_of),
            "as_of_is_today": not settings.as_of_date,
            "mode": mode,
            "last_run": day(settings.last_run_as_of) if settings.last_run_as_of else "",
            "last_run_stale": settings.last_run_as_of != as_of,
            "is_admin": self.env.user.has_group("season_cockpit.group_admin"),
            "ml_sales": settings.sales_mode == "ml",
            "ml_delay": settings.delay_mode == "ml",
            "ml_sales_ready": bool(settings.ml_offered and settings.ml_sales_version),
            "ml_delay_ready": bool(settings.ml_offered and settings.ml_delay_version),
            "horizon": params.horizon_days,
            "orders": orders,
            "alerts": alert_rows,
            "cover": cover,
            "suppliers": suppliers,
            "missing_count": sum(1 for c in cover if c["missing"]),
        }
