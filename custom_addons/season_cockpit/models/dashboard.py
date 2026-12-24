"""Data of the one-screen dashboard (read only: nothing is saved here)."""
from datetime import timedelta

from odoo import _, api, models
from odoo.exceptions import AccessError

from .alert import format_number, format_short
from .cover import cover_rows

WEEK = 6   # "this week" = order-by date within the next 7 days (as-of day included), or passed


class SeasonCockpitDashboard(models.AbstractModel):
    _name = "season.cockpit.dashboard"
    _description = "Cockpit dashboard"

    @api.model
    def set_ml(self, kind, on):
        """Dashboard switch: ML on/off for 'sales' or 'delay' (admin only; alerts are recalculated)."""
        if not self.env.user.has_group("season_cockpit.group_admin"):
            raise AccessError(_("Only a Cockpit administrator can switch between rules and ML."))
        field = {"sales": "sales_mode", "delay": "delay_mode"}[kind]
        self.env["season.cockpit.settings"]._get().write({field: "ml" if on else "rules"})
        return True

    @api.model
    def _supplier_rows(self):
        """Supplier reliability as of the as-of date (shown on the Statistics page)."""
        engine = self.env["season.cockpit.engine"]
        settings = self.env["season.cockpit.settings"]._get()
        loader = self.env["season.cockpit.loader"]
        params = settings._params(loader._as_of_date())
        inputs = loader._load_inputs(params.as_of)
        as_of = params.as_of
        num = lambda v, digits=0: format_number(v, self.env.lang or "en_US", digits)
        alerts = self.env["season.cockpit.alert"].search([("is_open", "=", True)]).sudo()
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
                "late_pct": round(100.0 * late / len(h), 1) if h else 0.0,
                "usual_delay": delay.days,
                "low": delay.low_confidence,
                "drop": partner.id in drop,
            })
        suppliers.sort(key=lambda s: (not s["drop"], -s["deliveries"], s["name"]))

        return suppliers

    @api.model
    def get_data(self):
        if not self.env.user.has_group("season_cockpit.group_owner"):
            raise AccessError(_("Only Cockpit users can open the dashboard."))
        lang = self.env.lang or "en_US"
        engine = self.env["season.cockpit.engine"]
        settings = self.env["season.cockpit.settings"]._get()
        out, params, inputs = engine._compute()
        as_of = params.as_of
        day = lambda v: format_short(v, self.env)
        num = lambda v, digits=0: format_number(v, lang, digits)
        cur = self.env.company.currency_id.name or ""
        sel = lambda model, field: dict(self.env[model]._fields[field]._description_selection(self.env))
        types, sevs = sel("season.cockpit.alert", "alert_type"), sel("season.cockpit.alert", "severity")
        reviews, methods = sel("season.cockpit.alert", "review_state"), sel("season.cockpit.alert", "method")
        levels = sel("season.cockpit.cover.line", "level")

        # access is checked by this search; names of related records (purchase orders...) are read with sudo
        alerts = self.env["season.cockpit.alert"].search([("is_open", "=", True)]).sudo()   # most important first

        def order_label(po):
            if not po or po.state == "cancel":
                return ""
            return (_("Draft %s", po.name) if po.state in ("draft", "sent") else _("Order %s", po.name))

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
                "order_by": _("Today") if now else day(a.date_order_by),
                "now": now,
                "sort": a.date_order_by.isoformat() if a.date_order_by else "",
                "qty": num(a.suggested_qty) if a.suggested_qty else "",
                "run_out": day(a.date_run_out),
                "low": a.low_confidence,
                "can_order": bool(a.suggested_qty),     # 0 = already covered by orders on the way
                "draft": order_label(a.draft_purchase_id),
                "confirmed": bool(a.draft_purchase_id) and a.draft_purchase_id.state in ("purchase", "done"),
                "severity": a.severity, "severity_label": sevs.get(a.severity), "at_stake": a.score_label or "",
            })
        orders.sort(key=lambda o: (not o["now"], o["sort"]))

        # ---- what to do today: orders, then dead stock to sell off -------
        todo = []
        a_name = lambda o: alerts.browse(o["alert_id"]).draft_purchase_id.name
        for o in orders:
            if o["draft"]:
                what = (_("Already ordered: %(order)s", order=a_name(o)) if o["confirmed"] else
                        _("Draft order %(order)s created: check it and confirm it", order=a_name(o)))
            elif o["can_order"]:
                what = (_("Order %(qty)s units from %(supplier)s today", qty=o["qty"], supplier=o["supplier"])
                        if o["now"] else
                        _("Order %(qty)s units from %(supplier)s by %(day)s", qty=o["qty"], supplier=o["supplier"],
                          day=o["order_by"]))
            else:
                what = _("Nothing to order: covered by the orders on the way")
            todo.append(dict(o, kind="order", what=what, low=o["low"]))
        for a in alerts.filtered(lambda a: a.alert_type == "dead_stock"):
            todo.append({
                "alert_id": a.id, "kind": "discount", "product": a.product_id.display_name,
                "severity": a.severity, "severity_label": sevs.get(a.severity), "at_stake": a.score_label or "",
                "what": _("%(units)s units more than expected sales: sell them off",
                          units=num(a._data().get("excess", 0))),
                "discount": a.discount_id.name if a.discount_active else "", "low": False,
            })
        rank = {"high": 0, "medium": 1, "low": 2}
        todo.sort(key=lambda t: rank.get(t["severity"], 3))   # stable: orders keep their date order

        # ---- all open alerts (the weekly email lists them) -----------------
        alert_rows = [{
            "id": a.id,
            "type": types.get(a.alert_type),
            "target": a.subject or "",
            "at_stake": a.score_label or "",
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

        # ---- stock cover: same rows and colours as the Stock screen ----------
        cover = [{
            "product_id": r["product_id"], "product": r["product"],
            "stock": num(r["stock"]), "on_order": num(r["on_order"]),
            "rate": num(r["rate"], 2) if r["method"] else "",
            "cover": num(r["cover"]) if r["cover"] is not None else "",
            "level": r["level"], "level_label": levels.get(r["level"]),
            "method": methods.get(r["method"], "") if r["method"] else _("Estimate missing"),
            "missing": r["method"] is None,
        } for r in cover_rows(out, params, inputs)]

        # ---- to check: supplier and data alerts, products with no forecast ---------
        # one sentence per item and the record to open
        kinds = [  # (alert type or key prefix, icon, button, what opens)
            ("supplier_drop", "fa-truck", _("Open the alert"), "alert"),
            ("dq_negative", "fa-minus-circle", _("Open the alert"), "alert"),
            ("dq_overdue", "fa-clock-o", _("Open the order"), "order"),
            ("dq_nolead", "fa-question-circle", _("Open the alert"), "alert"),
        ]
        rank_of = {k: n for n, (k, *_rest) in enumerate(kinds)}
        to_check = []
        for a in alerts.filtered(lambda a: a.alert_type in ("supplier_drop", "data_quality")):
            kind = a.alert_type if a.alert_type == "supplier_drop" else a.key.split(":")[0]
            icon, button, target = next(((i, b, t) for k, i, b, t in kinds if k == kind),
                                        ("fa-info-circle", _("Open the alert"), "alert"))
            to_check.append({
                "key": a.key, "rank": rank_of.get(kind, 9),
                "icon": icon, "text": a.explanation or a.name, "button": button,
                "severity": a.severity, "severity_label": sevs.get(a.severity),
                "model": "purchase.order" if target == "order" and a.purchase_id else "season.cockpit.alert",
                "res_id": a.purchase_id.id if target == "order" and a.purchase_id else a.id,
            })
        missing = [c["product"] for c in cover if c["missing"]]
        if missing:
            to_check.append({
                "key": "estimates", "rank": 8, "icon": "fa-pencil", "severity": "medium",
                "severity_label": sevs.get("medium"),
                "text": _("%(products)s: no sales history and no estimate, so no stock alert can be raised.",
                          products=", ".join(missing)),
                "button": _("Enter an estimate"), "action": "season_cockpit.action_estimate_missing_open",
            })
        to_check.sort(key=lambda r: (r["rank"], r["key"]))

        modes = sel("season.cockpit.settings", "sales_mode")
        mode = _("Forecasts: sales %(sales)s · delays %(delays)s", sales=modes.get(settings.sales_mode, ""),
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
            "todo": todo,
            "to_check": to_check,
            "orders": orders,
            "alerts": alert_rows,
            "cover": cover,
            "cover_top": cover[:5],
            "missing_count": sum(1 for c in cover if c["missing"]),
        }
