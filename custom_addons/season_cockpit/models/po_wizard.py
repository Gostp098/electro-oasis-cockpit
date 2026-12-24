"""Proposes a draft purchase order for a stock-out or order-by alert, or for a product
(the "Order" button of the Statistics page).

The owner sees, and can change, the supplier and the quantity. Confirming
creates a *draft* purchase order only: it is never confirmed or sent.
"""
import json
import math

from markupsafe import Markup, escape

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .alert import format_day, format_number


class SeasonCockpitPoWizard(models.TransientModel):
    _name = "season.cockpit.po.wizard"
    _description = "Cockpit: draft purchase order"

    alert_id = fields.Many2one("season.cockpit.alert", ondelete="cascade")
    product_id = fields.Many2one("product.product", "Product", required=True, readonly=True, ondelete="cascade")
    allowed_partner_ids = fields.Many2many("res.partner", compute="_compute_allowed_partners")
    partner_id = fields.Many2one("res.partner", "Supplier", domain="[('id', 'in', allowed_partner_ids)]")
    quantity = fields.Float("Quantity (units)", digits="Product Unit of Measure")
    proposed_partner_id = fields.Many2one("res.partner", "Proposed supplier", readonly=True)
    proposed_qty = fields.Float("Proposed quantity (units)", readonly=True, digits="Product Unit of Measure",
                                help="Covers the expected sales until the delivery plus the coverage set in the settings, minus the stock and the orders on the way; at least the supplier's minimum quantity.")
    options_json = fields.Text(readonly=True)
    options_html = fields.Html("Suppliers compared", compute="_compute_options_html", sanitize=False)
    note = fields.Char(compute="_compute_note")

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get("alert_id") and not vals.get("product_id"):
                vals["product_id"] = self.env["season.cockpit.alert"].browse(vals["alert_id"]).product_id.id
        records = super().create(vals_list)
        for wiz in records:
            wiz._propose()
        return records

    def _propose(self):
        self.ensure_one()
        alert = self.alert_id
        deadline = alert._order_deadline() if alert else None
        best, opts, params = self.env["season.cockpit.engine"]._order_proposal(self.product_id.id, deadline)
        rows = [{
            "partner_id": o["line"].partner_id, "partner": o["line"].partner_name, "lead": o["line"].delay,
            "delay": o["delay"].days, "low": o["delay"].low_confidence, "arrive": o["arrive"].isoformat(),
            "need": o["need"], "min_qty": o["line"].min_qty, "price": o["line"].price, "qty": o["qty"],
            "best": best is not None and o is best,
        } for o in opts]
        self.write({
            "options_json": json.dumps({"rows": rows, "as_of": params.as_of.isoformat(),
                                        "cover": params.order_cover_open_days,
                                        "deadline": deadline.isoformat() if deadline else None}),
            "partner_id": best["line"].partner_id if best else False,
            "proposed_partner_id": best["line"].partner_id if best else False,
            "quantity": best["qty"] if best else 0.0,
            "proposed_qty": best["qty"] if best else 0.0,
        })

    def _rows(self):
        return json.loads(self.options_json or "{}").get("rows", [])

    @api.depends("options_json")
    def _compute_allowed_partners(self):
        for wiz in self:
            wiz.allowed_partner_ids = [(6, 0, [r["partner_id"] for r in wiz._rows()])]

    @api.onchange("partner_id")
    def _onchange_partner_id(self):
        """Switching supplier: use the quantity proposed for that supplier (its minimum quantity may differ)."""
        row = next((r for r in self._rows() if r["partner_id"] == self.partner_id.id), None)
        if row:
            self.quantity = row["qty"]

    @api.depends("options_json")
    def _compute_options_html(self):
        lang = self.env.lang or "en_US"
        for wiz in self:
            data = json.loads(wiz.options_json or "{}")
            rows = data.get("rows", [])
            if not rows:
                wiz.options_html = Markup("<p>%s</p>") % _("No supplier line for this product.")
                continue
            head = [_("Supplier"), _("Lead time"), _("Usual delay"), _("Arrives about"), _("Need"),
                    _("Min. qty"), _("Price"), _("Proposed qty")]
            html = Markup('<table class="table table-sm mb-1"><thead><tr>%s</tr></thead><tbody>') % Markup("").join(
                Markup("<th>%s</th>") % h for h in head)
            for r in rows:
                cells = [r["partner"], r["lead"], "%s%s" % (r["delay"], " (?)" if r["low"] else ""),
                         format_day(fields.Date.to_date(r["arrive"]), lang), format_number(r["need"], lang),
                         format_number(r["min_qty"], lang), format_number(r["price"], lang, 2),
                         format_number(r["qty"], lang)]
                html += Markup('<tr class="%s">%s</tr>') % ("table-success fw-bold" if r["best"] else "",
                                                           Markup("").join(Markup("<td>%s</td>") % escape(c)
                                                                           for c in cells))
            html += Markup("</tbody></table>")
            wiz.options_html = html

    @api.depends("options_json")
    def _compute_note(self):
        lang = self.env.lang or "en_US"
        for wiz in self:
            data = json.loads(wiz.options_json or "{}")
            deadline = data.get("deadline")
            wiz.note = _(
                "Quantity = expected sales from %(as_of)s until the goods arrive + %(cover)s open days, "
                "minus stock and on order, rounded up, at least the supplier's minimum. "
                "Proposed supplier: the cheapest that can deliver by %(deadline)s, else the fastest. "
                "(?) = low confidence.",
                as_of=format_day(fields.Date.to_date(data["as_of"]), lang) if data.get("as_of") else "?",
                cover=data.get("cover", ""),
                deadline=format_day(fields.Date.to_date(deadline), lang) if deadline else "?",
            )

    @api.model
    def _existing_draft(self, product):
        """A draft (or sent, not confirmed) purchase order that already contains this product."""
        return self.env["purchase.order"].search(
            [("state", "in", ("draft", "sent")), ("order_line.product_id", "=", product.id)],
            order="id desc", limit=1)

    @api.model
    def _open_order(self, po):
        return {"type": "ir.actions.act_window", "res_model": "purchase.order", "res_id": po.id,
                "view_mode": "form", "views": [(False, "form")], "target": "current"}

    @api.model
    def _open_for_product(self, product_id):
        """Open the existing draft order for this product, or propose one (nothing is created yet)."""
        product = self.env["product.product"].browse(product_id).exists()
        if not product:
            raise UserError(_("This product no longer exists."))
        draft = self._existing_draft(product)
        if draft:
            return self._open_order(draft)
        wizard = self.create({"product_id": product.id})
        return {"type": "ir.actions.act_window", "res_model": self._name, "res_id": wizard.id,
                "view_mode": "form", "views": [(False, "form")], "target": "new", "name": _("Draft purchase order")}

    def action_create(self):
        """Create the draft purchase order (never confirmed nor sent) and open it.

        Never a second draft: an existing draft for the alert, or for the product, is opened instead.
        """
        self.ensure_one()
        alert = self.alert_id
        if alert and alert.draft_purchase_id and alert.draft_purchase_id.state != "cancel":
            return alert.action_draft_po()
        draft = self._existing_draft(self.product_id)
        if draft:
            if alert:
                alert.sudo().draft_purchase_id = draft
            return self._open_order(draft)
        if not self.partner_id:
            raise UserError(_("Choose a supplier."))
        if self.quantity <= 0:
            raise UserError(_("The quantity must be positive."))
        row = next((r for r in self._rows() if r["partner_id"] == self.partner_id.id), None)
        line = {"product_id": self.product_id.id, "product_qty": math.ceil(self.quantity)}
        if row:
            line["price_unit"] = row["price"]
        po = self.env["purchase.order"].create({
            "partner_id": self.partner_id.id,
            "origin": alert.name if alert else _("Cockpit statistics"),
            "order_line": [(0, 0, line)],
        })
        if alert:
            alert.sudo().draft_purchase_id = po
        return self._open_order(po)
