"""Statistics page: loads the rows with grouped queries, calculations in core/shop_stats.py.

Nothing is written. Every period ends at the "Run as of" date at the latest; moves and
receipts after that date are ignored, like everywhere else in the module.
"""
from datetime import date, timedelta

from babel.dates import format_date

from odoo import _, api, models
from odoo.exceptions import AccessError, UserError

from ..core import shop_stats as S
from ..core.calendar import OpenCalendar
from .alert import format_number, format_short

PERIODS = ("month", "3m", "12m", "custom")
RANKS = ("margin", "sales", "units")


class SeasonCockpitStats(models.AbstractModel):
    _name = "season.cockpit.stats"
    _description = "Cockpit statistics"

    # ---- loading -------------------------------------------------------------
    def _product_ids(self, categ_id):
        domain = [("type", "!=", "service")]
        if categ_id:
            domain.append(("categ_id", "child_of", categ_id))
        return self.env["product.product"].sudo().with_context(active_test=False).search(domain).ids

    def _sale_lines(self, start, end, as_of, product_ids):
        """SaleLine rows: confirmed orders dated in [start, end]; moves up to the as-of date."""
        if not product_ids:
            return []
        loader = self.env["season.cockpit.loader"]
        loader._flush()
        self.env["sale.order"].flush_model(["state", "date_order"])
        self.env["sale.order.line"].flush_model(["product_uom_qty", "price_subtotal", "product_id", "order_id"])
        self.env.cr.execute(
            """
            SELECT sol.id, sol.product_id, (so.date_order AT TIME ZONE 'UTC' AT TIME ZONE %(tz)s)::date,
                   sol.product_uom_qty, sol.price_subtotal,
                   COALESCE(SUM(CASE WHEN ls.usage = 'customer' THEN m.product_qty END), 0),
                   COALESCE(-SUM(v.value), 0),
                   COALESCE(SUM(CASE WHEN v.move_id IS NULL AND m.id IS NOT NULL THEN
                                CASE WHEN ld.usage = 'customer' THEN m.product_qty ELSE -m.product_qty END END), 0),
                   COALESCE(SUM(CASE WHEN ld.usage = 'customer' THEN m.product_qty
                                     WHEN ls.usage = 'customer' THEN -m.product_qty END), 0)
              FROM sale_order_line sol
              JOIN sale_order so ON so.id = sol.order_id
         LEFT JOIN stock_move m ON m.sale_line_id = sol.id AND m.state = 'done' AND m.date < %(cut)s
         LEFT JOIN stock_location ls ON ls.id = m.location_id
         LEFT JOIN stock_location ld ON ld.id = m.location_dest_id
         LEFT JOIN (SELECT stock_move_id AS move_id, SUM(value) AS value
                      FROM stock_valuation_layer GROUP BY stock_move_id) v ON v.move_id = m.id
             WHERE so.state IN ('sale', 'done')
               AND so.date_order >= %(start)s AND so.date_order < %(end)s
               AND sol.display_type IS NULL
               AND sol.product_id IN %(pids)s
          GROUP BY sol.id, so.date_order
            """,
            {"tz": loader._tz().zone, "cut": loader._utc_end_of(as_of), "start": loader._utc_start_of(start),
             "end": loader._utc_end_of(end), "pids": tuple(product_ids)},
        )
        rows = self.env.cr.fetchall()
        products = self.env["product.product"].sudo().with_context(active_test=False).browse({r[1] for r in rows})
        std = {p.id: p.standard_price for p in products}          # today's cost, for units with no recorded cost
        return [S.SaleLine(line_id=r[0], product_id=r[1], day=r[2], ordered=r[3] or 0.0, subtotal=r[4] or 0.0,
                           returned=r[5], layer_cost=r[6], unvalued_qty=r[7], delivered=r[8], std_cost=std.get(r[1], 0.0))
                for r in rows]

    def _purchase_lines(self, start, end, product_ids):
        """[(line id, po id, partner id, product id, confirmation day, units, amount)], tax excluded."""
        if not product_ids:
            return []
        loader = self.env["season.cockpit.loader"]
        loader._flush()
        self.env["purchase.order.line"].flush_model(["price_subtotal"])
        self.env.cr.execute(
            """
            SELECT pol.id, po.id, po.partner_id, pol.product_id,
                   (COALESCE(po.date_approve, po.date_order) AT TIME ZONE 'UTC' AT TIME ZONE %(tz)s)::date,
                   pol.product_qty, pol.price_subtotal
              FROM purchase_order_line pol
              JOIN purchase_order po ON po.id = pol.order_id
             WHERE po.state IN ('purchase', 'done')
               AND COALESCE(po.date_approve, po.date_order) >= %(start)s
               AND COALESCE(po.date_approve, po.date_order) < %(end)s
               AND pol.display_type IS NULL AND pol.product_id IN %(pids)s
            """,
            {"tz": loader._tz().zone, "start": loader._utc_start_of(start), "end": loader._utc_end_of(end),
             "pids": tuple(product_ids)},
        )
        return self.env.cr.fetchall()

    def _stock_moves_by_day(self, product_ids, start, end):
        """{product_id: {day: net change of the stock}} from done moves in [start, end] (shop time)."""
        if not product_ids:
            return {}
        loader = self.env["season.cockpit.loader"]
        self.env.cr.execute(
            """
            SELECT m.product_id, (m.date AT TIME ZONE 'UTC' AT TIME ZONE %s)::date,
                   SUM(CASE WHEN ld.usage = 'internal' AND ls.usage <> 'internal' THEN m.product_qty
                            WHEN ls.usage = 'internal' AND ld.usage <> 'internal' THEN -m.product_qty
                            ELSE 0 END)
              FROM stock_move m
              JOIN stock_location ls ON ls.id = m.location_id
              JOIN stock_location ld ON ld.id = m.location_dest_id
             WHERE m.state = 'done' AND m.date >= %s AND m.date < %s AND m.product_id IN %s
          GROUP BY 1, 2
            """,
            (loader._tz().zone, loader._utc_start_of(start), loader._utc_end_of(end), tuple(product_ids)),
        )
        out = {}
        for pid, day, qty in self.env.cr.fetchall():
            out.setdefault(pid, {})[day] = qty
        return out

    # ---- page ------------------------------------------------------------------
    @api.model
    def get_data(self, period="12m", date_from=None, date_to=None, categ_id=False, rank_by="margin"):
        if not self.env.user.has_group("season_cockpit.group_owner"):
            raise AccessError(_("Only Cockpit users can open the statistics."))
        if period not in PERIODS or rank_by not in RANKS:
            raise UserError(_("Unknown period or ranking."))
        lang = self.env.lang or "en_US"
        loader = self.env["season.cockpit.loader"]
        settings = self.env["season.cockpit.settings"]._get()
        as_of = loader._as_of_date()
        cal = OpenCalendar(settings.closed_weekdays())
        to_date = lambda v: date.fromisoformat(v) if v else None
        start, end = S.period_bounds(period, as_of, to_date(date_from), to_date(date_to))
        ly_start, ly_end = S.shift_year(start), S.shift_year(end)
        first_sale = loader._first_sale_day(as_of)
        has_ly = bool(first_sale and first_sale <= cal.next_open(ly_start))
        categ_id = int(categ_id or 0) or False

        cur = self.env.company.currency_id.name or ""
        num = lambda v, d=0: format_number(v, lang, d)
        money = lambda v: "%s %s" % (num(v), cur)
        pct = lambda v: (("+" if v > 0 else "") + num(v) + " %") if v is not None else ""
        day = lambda v: format_short(v, self.env)
        can = lambda model: self.env[model].check_access_rights("read", raise_exception=False)
        can_sales, can_purchase = can("sale.order.line"), can("purchase.order.line")
        Product = self.env["product.product"].sudo().with_context(active_test=False)

        product_ids = self._product_ids(categ_id)
        lines = self._sale_lines(start, end, as_of, product_ids)
        totals = S.by_product(lines)
        summ = S.summary(lines)
        ly_summ = S.summary(self._sale_lines(ly_start, ly_end, as_of, product_ids)) if has_ly else None
        purchases = self._purchase_lines(start, end, product_ids)
        ly_purchases = self._purchase_lines(ly_start, ly_end, product_ids) if has_ly else None
        stock_now = loader._stock_as_of(product_ids, end)
        stock_ly = loader._stock_as_of(product_ids, ly_end) if has_ly else None
        products = {p.id: p for p in Product.browse(
            set(product_ids) & (set(totals) | {k for k, v in stock_now.items() if v}
                                | {r[3] for r in purchases}))}
        cost_of = lambda pid: products[pid].standard_price if pid in products else 0.0
        stock_value = lambda stock: sum(q * cost_of(pid) for pid, q in stock.items() if q > 0)
        name = lambda pid: products[pid].display_name if pid in products else Product.browse(pid).display_name

        def sales_open(ids, title):
            if not can_sales or not ids:
                return None
            return {"model": "sale.order.line", "domain": [["id", "in", list(ids)]], "name": title}

        def purchase_open(ids, title):
            if not can_purchase or not ids:
                return None
            return {"model": "purchase.order.line", "domain": [["id", "in", list(ids)]], "name": title}

        # ---- 1. summary ---------------------------------------------------------
        all_ids = [ln.line_id for ln in lines]
        buy = sum(r[6] for r in purchases)
        tiles = [
            ("sales", _("Sales"), summ["sales"], ly_summ and ly_summ["sales"], money, False,
             sales_open(all_ids, _("Sales lines"))),
            ("units", _("Units sold"), summ["units"], ly_summ and ly_summ["units"], num, False,
             sales_open(all_ids, _("Sales lines"))),
            ("margin", _("Gross margin"), summ["margin"], ly_summ and ly_summ["margin"], money, summ["estimated"],
             sales_open(all_ids, _("Sales lines"))),
            ("purchases", _("Purchases"), buy, ly_purchases and sum(r[6] for r in ly_purchases), money, False,
             purchase_open([r[0] for r in purchases], _("Purchase lines"))),
            ("stock", _("Stock value"), stock_value(stock_now), stock_ly and stock_value(stock_ly), money, False,
             {"action": "season_cockpit.action_cover_open"}),
        ]
        summary = [{
            "key": key, "label": label, "value": fn(value), "estimated": est,
            "change": pct(S.change_pct(value, before)) if has_ly and before is not None else "",
            "up": (S.change_pct(value, before) or 0) >= 0 if has_ly and before is not None else None,
            "open": open_,
        } for key, label, value, before, fn, est, open_ in tiles]
        margin_rate = summ["margin"] / summ["margin_sales"] * 100.0 if summ["margin_sales"] else None

        has_supplier = lambda pid: bool(products[pid].seller_ids) if pid in products else False

        def product_row(t):
            return {
                "product_id": t.product_id, "product": name(t.product_id),
                "sales": money(t.sales), "units": num(t.units),
                "margin": "" if t.cost_missing else money(t.margin),
                "rate": "" if t.cost_missing or t.margin_rate is None else num(t.margin_rate, 1) + " %",
                "estimated": t.estimated and not t.cost_missing, "cost_missing": t.cost_missing,
                "can_order": has_supplier(t.product_id),
                "open": sales_open(t.line_ids, name(t.product_id)),
            }

        # ---- 2. hero products --------------------------------------------------
        hero_rows = S.heroes(totals, rank_by)
        reason = ""
        if hero_rows:
            t = hero_rows[0]
            what = {"margin": _("the highest margin"), "sales": _("the highest sales"),
                    "units": _("the most units sold")}[rank_by]
            if t.cost_missing:
                reason = _("%(product)s comes first: %(what)s, %(sales)s from %(units)s units (cost missing).",
                           product=name(t.product_id), what=what, sales=money(t.sales), units=num(t.units))
            else:
                reason = _("%(product)s comes first: %(what)s, %(margin)s margin on %(sales)s of sales "
                           "from %(units)s units (%(rate)s %%).",
                           product=name(t.product_id), what=what, margin=money(t.margin), sales=money(t.sales),
                           units=num(t.units), rate=num(t.margin_rate or 0, 1))
        heroes = {"rows": [product_row(t) for t in hero_rows], "reason": reason}

        # ---- 3. products making us lose money (three separate figures) ----------
        below = S.below_cost(totals)
        below_rows = [dict(product_row(t), loss=money(t.loss),
                           open=sales_open(t.loss_line_ids, name(t.product_id))) for t in below]
        lowest_rows = [] if below else [product_row(t) for t in S.lowest_margins(totals)]

        dead_alerts = self.env["season.cockpit.alert"].search(
            [("is_open", "=", True), ("alert_type", "=", "dead_stock")]).sudo()
        if categ_id:
            dead_alerts = dead_alerts.filtered(lambda a: a.product_id.id in set(product_ids))
        dead_rows = [{"alert_id": a.id, "product": a.product_id.display_name, "at_stake": a.score_label or "",
                      "amount": money(a.score), "discount": a.discount_id.name if a.discount_active else ""}
                     for a in dead_alerts]

        missed_rows = []
        stock_before = loader._stock_as_of(product_ids, start - timedelta(days=1))
        moves = self._stock_moves_by_day(product_ids, start, end)
        daily = loader._daily_sales(product_ids, start, end)
        first_moves = loader._history_start(product_ids, end)
        seasons = loader._seasons_by_category()
        for pid in product_ids:
            if pid not in first_moves:
                continue
            t = totals.get(pid)
            if t and t.units > 0:
                price = t.sales / t.units
            else:
                price = Product.browse(pid).list_price
            season = loader._season_for(Product.browse(pid).categ_id, seasons)
            m = S.missed_sales(pid, start, end, stock_before.get(pid, 0.0), moves.get(pid, {}), daily.get(pid, {}),
                               cal.is_open, price, first_day=first_moves.get(pid),
                               in_season=season.contains if season else None)
            if m:
                missed_rows.append(m)
        missed_rows.sort(key=lambda m: (-m.amount, m.product_id))
        loader_tz_start, loader_tz_end = loader._utc_start_of(start), loader._utc_end_of(end)
        missed = [{
            "product_id": m.product_id, "product": name(m.product_id), "out_days": m.out_days,
            "rate": num(m.rate, 2), "units": num(m.units), "amount": money(m.amount),
            "can_order": has_supplier(m.product_id),
            "open": {"model": "stock.move", "name": name(m.product_id),
                     "domain": [["product_id", "=", m.product_id], ["state", "=", "done"],
                                ["date", ">=", str(loader_tz_start)], ["date", "<", str(loader_tz_end)]]}
            if can("stock.move") else None,
        } for m in missed_rows[:S.TOP]]

        # ---- 4. purchases -------------------------------------------------------------
        month_keys = S.months_between(start, end)
        month_label = lambda ym: format_date(date(ym[0], ym[1], 1), "MMM yyyy", locale=lang)
        by_month = {ym: 0.0 for ym in month_keys}
        by_month_ids = {ym: [] for ym in month_keys}
        by_supplier, by_product = {}, {}
        for line_id, po_id, partner_id, pid, d, qty, amount in purchases:
            ym = (d.year, d.month)
            by_month[ym] = by_month.get(ym, 0.0) + amount
            by_month_ids.setdefault(ym, []).append(line_id)
            s = by_supplier.setdefault(partner_id, [0.0, []])
            s[0] += amount
            s[1].append(line_id)
            p = by_product.setdefault(pid, [0.0, 0.0, []])
            p[0] += qty
            p[1] += amount
            p[2].append(line_id)
        partners = self.env["res.partner"].sudo().browse(list(by_supplier))
        pname = {p.id: p.name for p in partners}
        purchase_months = [{"label": month_label(ym), "amount": money(by_month[ym]), "value": by_month[ym],
                            "open": purchase_open(by_month_ids[ym], month_label(ym))} for ym in month_keys]
        suppliers = sorted(({"partner_id": k, "name": pname.get(k, ""), "value": v[0], "amount": money(v[0]),
                             "open": purchase_open(v[1], pname.get(k, ""))} for k, v in by_supplier.items()),
                           key=lambda r: -r["value"])
        top_bought = sorted(({"product_id": k, "product": name(k), "units": num(v[0]), "qty": v[0],
                              "amount": money(v[1]), "open": purchase_open(v[2], name(k))}
                             for k, v in by_product.items()), key=lambda r: (-r["qty"], r["product"]))[:S.TOP]

        open_lines = [ol for ol in loader._open_lines(as_of, product_ids)]
        orders = {}
        for ol in open_lines:
            o = orders.setdefault(ol.po_id, {"po_id": ol.po_id, "name": ol.po_name, "partner": ol.partner_name,
                                             "promised": ol.promised, "units": 0.0, "late": False})
            o["units"] += ol.qty
            o["promised"] = min(o["promised"], ol.promised)
            o["late"] = o["late"] or ol.promised < as_of
        open_orders = sorted(orders.values(), key=lambda o: (not o["late"], o["promised"], o["name"]))
        open_orders = [dict(o, promised=day(o["promised"]), units=num(o["units"])) for o in open_orders]

        # supplier reliability (moved from the dashboard)
        reliability = self.env["season.cockpit.dashboard"]._supplier_rows()
        for r in reliability:
            r["level"] = S.lateness_level(r["late_pct"], r["low"])
        reliability.sort(key=lambda r: (not r["drop"], S.LATE_RANK[r["level"]], -r["late_pct"], r["name"]))

        # ---- 5. sales trend ---------------------------------------------------------
        categ_of = {pid: (p.categ_id.id, p.categ_id.display_name) for pid, p in products.items()}
        series, month_totals = {}, {ym: 0.0 for ym in month_keys}
        for ln in lines:
            ym = (ln.day.year, ln.day.month)
            cid, cname = categ_of.get(ln.product_id, (0, _("No category")))
            row = series.setdefault(cid, {"name": cname, "data": {k: 0.0 for k in month_keys}})
            row["data"][ym] = row["data"].get(ym, 0.0) + ln.sales
            month_totals[ym] = month_totals.get(ym, 0.0) + ln.sales
        trend = {
            "labels": [month_label(ym) for ym in month_keys],
            "series": sorted(({"name": s["name"], "data": [round(s["data"][ym], 2) for ym in month_keys],
                               "total": money(sum(s["data"].values())), "value": sum(s["data"].values())}
                              for s in series.values()), key=lambda s: -s["value"]),
            "months": [{"label": month_label(ym), "amount": money(month_totals[ym])} for ym in month_keys],
        }

        categories = self.env["product.category"].sudo().search([])
        return {
            "as_of": day(as_of), "start": start.isoformat(), "end": end.isoformat(),
            "start_label": day(start), "end_label": day(end),
            "ly_label": _("%(start)s – %(end)s", start=day(ly_start), end=day(ly_end)) if has_ly else "",
            "has_ly": has_ly, "period": period, "categ_id": categ_id or 0, "rank_by": rank_by,
            "categories": [{"id": c.id, "name": c.display_name} for c in categories],
            "currency": cur, "can_sales": can_sales, "can_purchase": can_purchase,
            "summary": summary,
            "margin_rate": num(margin_rate, 1) + " %" if margin_rate is not None else "",
            "cost_missing_count": summ["cost_missing"],
            "heroes": heroes,
            "below": below_rows, "lowest": lowest_rows, "dead": dead_rows, "missed": missed,
            "min_in_days": S.MIN_IN_STOCK_DAYS,
            "scope_note": (_("From %(start)s to %(end)s. Tax excluded, confirmed orders only. "
                             "Compared with %(ly)s.", start=day(start), end=day(end),
                             ly=_("%(start)s – %(end)s", start=day(ly_start), end=day(ly_end)))
                           if has_ly else
                           _("From %(start)s to %(end)s. Tax excluded, confirmed orders only. No comparison: "
                             "the data does not cover the same period last year.", start=day(start), end=day(end))),
            "missed_note": _("Estimate = open days out of stock × units sold per in-stock open day in the same "
                             "period × average price. Seasonal products: in season and off season separately. "
                             "Only with at least %(days)s in-stock open days.", days=S.MIN_IN_STOCK_DAYS),
            "cost_missing_note": _("%(n)s product(s) with no cost: left out of the margin and of the margin ranking.",
                                   n=summ["cost_missing"]),
            "purchase_months": purchase_months, "suppliers": suppliers[:S.TOP], "top_bought": top_bought,
            "open_orders": open_orders, "late_count": sum(1 for o in open_orders if o["late"]),
            "reliability": reliability,
            "reliability_counts": {level: sum(1 for r in reliability if r["level"] == level) for level in S.LATE_RANK},
            "drop_count": sum(1 for r in reliability if r["drop"]),
            "reliability_note": _("Late = delivered more than %(days)s days after the planned date. Often late: "
                                  "%(often)s %% of deliveries or more; sometimes late: %(some)s %% or more. Usual delay = days "
                                  "after the planned date expected by the forecast in use (rules: 80 %% of the past "
                                  "deliveries arrived within it). Calculated as of %(day)s.",
                                  days=settings.late_threshold_days, day=day(as_of), often=num(S.OFTEN_LATE_PCT),
                                  some=num(S.SOMETIMES_LATE_PCT)),
            "trend": trend,
        }

    # ---- buying from this page ------------------------------------------------------
    @api.model
    def action_order_product(self, product_id):
        """'Order' button: open the existing draft order for this product, or propose one."""
        if not self.env.user.has_group("season_cockpit.group_owner"):
            raise AccessError(_("Only Cockpit users can open the statistics."))
        return self.env["season.cockpit.po.wizard"]._open_for_product(int(product_id))
