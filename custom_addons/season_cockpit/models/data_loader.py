"""Thin Odoo layer: loads what was known at the end of the "as of" day.

Rules:
* stock = done moves up to the end of the as-of day (shop time);
* a purchase line is open if its order was confirmed by then and its
  quantity was not fully received by then. A later receipt date is never used.

All queries are grouped: one query per kind of data, never per product per day.
"""
from datetime import datetime, time, timedelta

import pytz

from odoo import api, fields, models

from ..core.data import Delivery, OpenLine, Product, Season, SupplierLine

DEFAULT_TZ = "Africa/Tunis"
MOVE_FIELDS = ["state", "date", "product_qty", "location_id", "location_dest_id", "purchase_line_id"]


class SeasonCockpitLoader(models.AbstractModel):
    _name = "season.cockpit.loader"
    _description = "Season Cockpit data loader"

    # ---- time -------------------------------------------------------------
    @api.model
    def _tz(self):
        return pytz.timezone(self.env.company.partner_id.tz or DEFAULT_TZ)

    @api.model
    def _today(self):
        return datetime.now(self._tz()).date()

    @api.model
    def _as_of_date(self):
        """The "Run as of" setting; empty means today (shop time)."""
        return self.env["season.cockpit.settings"]._get().as_of_date or self._today()

    @api.model
    def _utc_start_of(self, day):
        local = self._tz().localize(datetime.combine(day, time.min))
        return local.astimezone(pytz.utc).replace(tzinfo=None)

    @api.model
    def _utc_end_of(self, day):
        """Naive UTC datetime of the end of ``day`` in shop time (exclusive bound)."""
        return self._utc_start_of(day + timedelta(days=1))

    def _flush(self):
        self.env["stock.move"].flush_model(MOVE_FIELDS)
        self.env["purchase.order"].flush_model(["state", "date_approve", "date_order", "date_planned", "partner_id"])
        self.env["purchase.order.line"].flush_model(["product_uom_qty", "date_planned", "order_id", "product_id"])

    # ---- stock and sales --------------------------------------------------
    @api.model
    def _stock_as_of(self, product_ids, as_of):
        """{product_id: on-hand qty} from done moves up to the end of ``as_of``."""
        if not product_ids:
            return {}
        self._flush()
        self.env.cr.execute(
            """
            SELECT m.product_id,
                   SUM(CASE WHEN ld.usage = 'internal' AND ls.usage <> 'internal' THEN m.product_qty
                            WHEN ls.usage = 'internal' AND ld.usage <> 'internal' THEN -m.product_qty
                            ELSE 0 END)
              FROM stock_move m
              JOIN stock_location ls ON ls.id = m.location_id
              JOIN stock_location ld ON ld.id = m.location_dest_id
             WHERE m.state = 'done' AND m.date < %s AND m.product_id IN %s
          GROUP BY m.product_id
            """,
            (self._utc_end_of(as_of), tuple(product_ids)),
        )
        return dict(self.env.cr.fetchall())

    @api.model
    def _history_start(self, product_ids, as_of):
        """{product_id: first day (shop time) with a done stock move}."""
        if not product_ids:
            return {}
        self._flush()
        self.env.cr.execute(
            """
            SELECT m.product_id, (MIN(m.date) AT TIME ZONE 'UTC' AT TIME ZONE %s)::date
              FROM stock_move m
              JOIN stock_location ls ON ls.id = m.location_id
              JOIN stock_location ld ON ld.id = m.location_dest_id
             WHERE m.state = 'done' AND m.date < %s AND m.product_id IN %s
               AND (ls.usage = 'internal' OR ld.usage = 'internal')
          GROUP BY m.product_id
            """,
            (self._tz().zone, self._utc_end_of(as_of), tuple(product_ids)),
        )
        return dict(self.env.cr.fetchall())

    @api.model
    def _daily_sales(self, product_ids, first_day, last_day):
        """{product_id: {day: units}} delivered to customers net of returns, shop-time days."""
        if not product_ids:
            return {}
        self._flush()
        self.env.cr.execute(
            """
            SELECT m.product_id,
                   (m.date AT TIME ZONE 'UTC' AT TIME ZONE %s)::date AS day,
                   SUM(CASE WHEN ld.usage = 'customer' THEN m.product_qty ELSE -m.product_qty END)
              FROM stock_move m
              JOIN stock_location ls ON ls.id = m.location_id
              JOIN stock_location ld ON ld.id = m.location_dest_id
             WHERE m.state = 'done'
               AND m.date >= %s AND m.date < %s
               AND m.product_id IN %s
               AND ((ls.usage = 'internal' AND ld.usage = 'customer')
                 OR (ls.usage = 'customer' AND ld.usage = 'internal'))
          GROUP BY m.product_id, day
            """,
            (self._tz().zone, self._utc_start_of(first_day), self._utc_end_of(last_day), tuple(product_ids)),
        )
        out = {}
        for product_id, day, qty in self.env.cr.fetchall():
            out.setdefault(product_id, {})[day] = qty
        return out

    # ---- purchases --------------------------------------------------------
    @api.model
    def _open_lines(self, as_of, product_ids=None, partner_ids=None):
        """Purchase lines still (partly) on order at the end of ``as_of``.

        Ordered = confirmed (date_approve, else date_order) by then; received =
        done receipt moves up to then, net of returns. Later receipts are ignored.
        """
        self._flush()
        cut = self._utc_end_of(as_of)
        where, args = "", {"tz": self._tz().zone, "cut": cut}
        if product_ids is not None:
            where += " AND pol.product_id IN %(pids)s"
            args["pids"] = tuple(product_ids) or (0,)
        if partner_ids is not None:
            where += " AND po.partner_id IN %(partners)s"
            args["partners"] = tuple(partner_ids) or (0,)
        self.env.cr.execute(
            """
            SELECT pol.id, po.id, po.name, po.partner_id, rp.name, pol.product_id, pol.product_uom_qty,
                   (pol.date_planned AT TIME ZONE 'UTC' AT TIME ZONE %(tz)s)::date,
                   (COALESCE(po.date_approve, po.date_order) AT TIME ZONE 'UTC' AT TIME ZONE %(tz)s)::date,
                   COALESCE(rec.qty, 0)
              FROM purchase_order_line pol
              JOIN purchase_order po ON po.id = pol.order_id
              JOIN res_partner rp ON rp.id = po.partner_id
              JOIN product_product pp ON pp.id = pol.product_id
              JOIN product_template pt ON pt.id = pp.product_tmpl_id
         LEFT JOIN (SELECT m.purchase_line_id AS line_id,
                           SUM(CASE WHEN ld.usage = 'internal' THEN m.product_qty ELSE -m.product_qty END) AS qty
                      FROM stock_move m
                      JOIN stock_location ls ON ls.id = m.location_id
                      JOIN stock_location ld ON ld.id = m.location_dest_id
                     WHERE m.state = 'done' AND m.date < %(cut)s AND m.purchase_line_id IS NOT NULL
                       AND ((ld.usage = 'internal' AND ls.usage <> 'internal')
                         OR (ls.usage = 'internal' AND ld.usage <> 'internal'))
                  GROUP BY m.purchase_line_id) rec ON rec.line_id = pol.id
             WHERE po.state IN ('purchase', 'done')
               AND COALESCE(po.date_approve, po.date_order) < %(cut)s
               AND pol.display_type IS NULL
               AND pt.type <> 'service'
            """ + where,
            args,
        )
        out = []
        for line_id, po_id, po_name, partner_id, pname, product_id, qty, promised, ordered, received in self.env.cr.fetchall():
            left = (qty or 0.0) - (received or 0.0)
            if left > 1e-6 and promised:
                out.append(OpenLine(line_id, po_id, po_name, partner_id, pname, product_id, left, promised, ordered))
        return out

    @api.model
    def _deliveries(self, partner_ids=None):
        """One row per received purchase order: promised date and first receipt date (shop time).

        The as-of filter (receipt <= as of) is applied by the calculation.
        """
        self._flush()
        where, args = "", {"tz": self._tz().zone}
        if partner_ids is not None:
            where = " AND po.partner_id IN %(partners)s"
            args["partners"] = tuple(partner_ids) or (0,)
        self.env.cr.execute(
            """
            SELECT po.id, po.name, po.partner_id,
                   (po.date_planned AT TIME ZONE 'UTC' AT TIME ZONE %(tz)s)::date,
                   (MIN(m.date) AT TIME ZONE 'UTC' AT TIME ZONE %(tz)s)::date
              FROM purchase_order po
              JOIN purchase_order_line pol ON pol.order_id = po.id
              JOIN stock_move m ON m.purchase_line_id = pol.id
              JOIN stock_location ld ON ld.id = m.location_dest_id
             WHERE po.state IN ('purchase', 'done') AND m.state = 'done' AND ld.usage = 'internal'
               AND po.date_planned IS NOT NULL
            """ + where + " GROUP BY po.id",
            args,
        )
        return [Delivery(*row) for row in self.env.cr.fetchall()]

    @api.model
    def _first_sale_day(self, as_of):
        """First day (shop time) with a delivery to a customer, up to ``as_of``; None if none."""
        self._flush()
        self.env.cr.execute(
            """
            SELECT (MIN(m.date) AT TIME ZONE 'UTC' AT TIME ZONE %s)::date
              FROM stock_move m
              JOIN stock_location ls ON ls.id = m.location_id
              JOIN stock_location ld ON ld.id = m.location_dest_id
             WHERE m.state = 'done' AND ls.usage = 'internal' AND ld.usage = 'customer' AND m.date < %s
            """,
            (self._tz().zone, self._utc_end_of(as_of)),
        )
        return self.env.cr.fetchone()[0]

    @api.model
    def _order_rows(self):
        """All confirmed purchase orders: order day, promised day, first receipt day (None if none). For ML."""
        from ..core.ml_delay import OrderRow
        self._flush()
        tz = self._tz().zone
        self.env.cr.execute(
            """
            SELECT po.id, po.name, po.partner_id,
                   (COALESCE(po.date_approve, po.date_order) AT TIME ZONE 'UTC' AT TIME ZONE %(tz)s)::date,
                   (po.date_planned AT TIME ZONE 'UTC' AT TIME ZONE %(tz)s)::date,
                   (MIN(m.date) FILTER (WHERE m.state = 'done' AND ld.usage = 'internal')
                        AT TIME ZONE 'UTC' AT TIME ZONE %(tz)s)::date
              FROM purchase_order po
         LEFT JOIN purchase_order_line pol ON pol.order_id = po.id
         LEFT JOIN stock_move m ON m.purchase_line_id = pol.id
         LEFT JOIN stock_location ld ON ld.id = m.location_dest_id
             WHERE po.state IN ('purchase', 'done') AND po.date_planned IS NOT NULL
          GROUP BY po.id
            """,
            {"tz": tz},
        )
        return [OrderRow(*row) for row in self.env.cr.fetchall()]

    # ---- master data ------------------------------------------------------
    @api.model
    def _seasons_by_category(self):
        lines = self.env["season.cockpit.season"].sudo().search([])
        return {l.category_id.id: Season(int(l.start_month), int(l.end_month)) for l in lines}

    @api.model
    def _season_for(self, category, seasons):
        while category:
            if category.id in seasons:
                return seasons[category.id]
            category = category.parent_id
        return None

    @api.model
    def _supplier_line(self, s):
        return SupplierLine(s.id, s.partner_id.id, s.partner_id.name, int(s.delay), s.min_qty,
                            s.price, s.sequence)

    @api.model
    def _storable_products(self, product_ids=None):
        domain = [("detailed_type", "=", "product")]
        if product_ids is not None:
            domain.append(("id", "in", list(product_ids)))
        return self.env["product.product"].sudo().search(domain)

    @api.model
    def _load_inputs(self, as_of, product_ids=None, partner_ids=None):
        """Build the plain-Python inputs of the calculation."""
        from ..core.alerts import Inputs

        products = self._storable_products(product_ids)
        ids = products.ids
        stock = self._stock_as_of(ids, as_of)
        starts = self._history_start(ids, as_of)
        first = min(starts.values()) if starts else as_of
        sales = self._daily_sales(ids, first, as_of)
        seasons = self._seasons_by_category()
        estimates = {e.product_id.id: e for e in self.env["season.cockpit.estimate"].sudo().search(
            [("product_id", "in", ids)])}
        all_lines = self._open_lines(as_of, partner_ids=partner_ids)
        by_product = {}
        for l in all_lines:
            by_product.setdefault(l.product_id, []).append(l)

        sinfo = self.env["product.supplierinfo"].sudo().search(
            [("product_tmpl_id", "in", products.product_tmpl_id.ids)])
        plist = []
        for p in products:
            est = estimates.get(p.id)
            sups = [self._supplier_line(s) for s in sinfo
                    if s.product_tmpl_id == p.product_tmpl_id and (not s.product_id or s.product_id == p)
                    and (partner_ids is None or s.partner_id.id in partner_ids)]
            plist.append(Product(
                id=p.id, code=p.default_code or "", name=p.display_name, price=p.lst_price,
                cost=p.standard_price, stock=stock.get(p.id, 0.0),
                season=self._season_for(p.categ_id, seasons), history_start=starts.get(p.id),
                sales=sales.get(p.id, {}),
                est_season=(est.units_season or None) if est else None,
                est_off=(est.units_off or None) if est else None,
                suppliers=sups, open_lines=by_product.get(p.id, []),
            ))
        deliveries = self._deliveries(partner_ids)
        partner_set = {d.partner_id for d in deliveries} | {l.partner_id for l in all_lines}
        partners = {r.id: r.name for r in self.env["res.partner"].sudo().browse(list(partner_set))}
        sinfo_all = self.env["product.supplierinfo"].sudo().search(
            [] if partner_ids is None else [("partner_id", "in", list(partner_ids))])
        all_sup = [(self._supplier_line(s), s.product_id.display_name or s.product_tmpl_id.display_name)
                   for s in sinfo_all]
        return Inputs(plist, deliveries, partners, all_lines, all_sup)
