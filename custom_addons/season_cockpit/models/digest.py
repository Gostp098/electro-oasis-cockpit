"""Weekly summary ("résumé"): built in Odoo, sent as JSON to an n8n webhook that emails it.

Odoo prepares everything (recipients, subject, HTML and plain-text body in the
settings language), so the n8n workflow only has to receive and send it.
The webhook address and the optional secret are typed by the administrator in
the settings; nothing secret is stored in the code.
"""
import logging
from datetime import datetime, timedelta

import pytz
import requests
from markupsafe import Markup, escape

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

from .alert import format_number

_logger = logging.getLogger(__name__)
TIMEOUT = 20            # seconds
TOKEN_HEADER = "X-Season-Cockpit-Token"
MAX_ROWS = 10           # rows per section in the email; the dashboard has all of them

# colours: red = act now, orange = to watch, green = fine, grey = information (same as the screens)
SEV_COLOR = {"high": "#c0392b", "medium": "#d68910", "ok": "#1e8449", "low": "#7f8c8d"}
GREY, INK, MUTED, LINE, BG, BRAND = "#7f8c8d", "#222222", "#6b7280", "#e5e7eb", "#f4f5f7", "#714B67"


class SeasonCockpitDigest(models.AbstractModel):
    _name = "season.cockpit.digest"
    _description = "Cockpit weekly summary"

    # ---- content ------------------------------------------------------------
    @api.model
    def _recipients(self, settings):
        users = settings.notify_user_ids
        with_mail = [u for u in users if u.email]
        return ([{"name": u.name, "email": u.email} for u in with_mail],
                [u.name for u in users if not u.email])

    @api.model
    def _dashboard_url(self):
        base = self.env["ir.config_parameter"].sudo().get_param("web.base.url", "")
        action = self.env.ref("season_cockpit.action_dashboard", raise_if_not_found=False)
        return "%s/web#action=%s" % (base, action.id) if action else base

    @api.model
    def _figures(self, data, as_of, lang):
        """Key figures of the email: actions now, sales at risk, money tied up, last 7 days' sales."""
        alerts = self.env["season.cockpit.alert"].search([("is_open", "=", True)]).sudo()
        cur = self.env.company.currency_id.name or ""
        money = lambda v: "%s %s" % (format_number(v, lang), cur)
        at_risk = sum(a.score for a in alerts if a.alert_type in ("stockout", "orderby"))
        tied = sum(a.score for a in alerts if a.alert_type == "dead_stock")
        week = self.env["season.cockpit.stats"].with_context(lang=lang).get_data(
            period="custom", date_from=(as_of - timedelta(days=6)).isoformat(), date_to=as_of.isoformat())
        sales = next(s for s in week["summary"] if s["key"] == "sales")
        return [
            {"key": "now", "label": _("To act on now"), "value": str(sum(1 for t in data["todo"] if t["severity"] == "high")),
             "note": _("of %(n)s actions this week", n=len(data["todo"])), "color": SEV_COLOR["high"]},
            {"key": "risk", "label": _("Sales at risk"), "value": money(at_risk),
             "note": _("in the stock-out and order-by alerts"), "color": SEV_COLOR["high"] if at_risk else GREY},
            {"key": "tied", "label": _("Money tied up"), "value": money(tied),
             "note": _("in stock that does not sell"), "color": SEV_COLOR["medium"] if tied else GREY},
            {"key": "sales", "label": _("Sales, last 7 days"), "value": sales["value"],
             "note": (_("%(change)s vs the same week last year", change=sales["change"]) if sales["change"]
                      else _("tax excluded")), "color": INK},
        ]

    @api.model
    def _build(self):
        """The JSON payload sent to n8n (n8n uses to, subject, html and text)."""
        settings = self.env["season.cockpit.settings"]._get()
        lang = settings.lang or "fr_FR"
        engine = self.env["season.cockpit.engine"]
        as_of = self.env["season.cockpit.loader"]._as_of_date()
        if settings.last_run_as_of != as_of:
            engine._run()                    # alerts must be up to date for the as-of date
        self = self.with_context(lang=lang)
        data = self.env["season.cockpit.dashboard"].with_context(lang=lang).get_data()
        recipients, no_email = self._recipients(settings)
        shop = self.env.company.name
        url = self._dashboard_url()
        alerts = data["alerts"]
        counts = {}
        for a in alerts:
            counts[a["type"]] = counts.get(a["type"], 0) + 1
        figures = self._figures(data, as_of, lang)
        now = sum(1 for t in data["todo"] if t["severity"] == "high")
        if now:
            subject = _("Cockpit – %(n)s action(s) to take now, as of %(day)s", n=now, day=data["as_of"])
        elif data["todo"]:
            subject = _("Cockpit – %(n)s thing(s) to watch this week, as of %(day)s", n=len(data["todo"]), day=data["as_of"])
        else:
            subject = _("Cockpit – nothing urgent this week, as of %(day)s", day=data["as_of"])
        return {
            "source": "season_cockpit",
            "format": 2,
            "shop": shop,
            "as_of": as_of.isoformat(),
            "as_of_label": data["as_of"],
            "lang": lang,
            "mode": data["mode"],
            "recipients": recipients,
            "recipients_without_email": no_email,
            "to": ", ".join(r["email"] for r in recipients),
            "subject": subject,
            "html": self._html(shop, data, figures, url),
            "text": self._text(shop, data, figures, url),
            "dashboard_url": url,
            "counts": counts,
            "figures": [{k: f[k] for k in ("key", "label", "value", "note")} for f in figures],
            "todo": [{k: t.get(k, "") for k in ("product", "severity", "severity_label", "what", "at_stake")}
                     for t in data["todo"]],
            "to_check": [c["text"] for c in data["to_check"]],
            "orders": [{k: o[k] for k in ("product", "supplier", "order_by", "qty", "run_out", "type")}
                       for o in data["orders"]],
            "alerts": [{k: a[k] for k in ("type", "target", "severity", "severity_label", "score", "score_unit", "at_stake",
                                          "explanation", "review_label")} for a in alerts],
        }

    # ---- email layout: tables and inline styles, so that Gmail and Outlook show it as designed -----
    @staticmethod
    def _pill(label, severity):
        color = SEV_COLOR.get(severity, GREY)
        return Markup('<span style="display:inline-block;padding:2px 8px;border-radius:10px;background:%s;'
                      'color:#fff;font-size:12px;font-weight:bold;white-space:nowrap">%s</span>') % (color, label)

    @staticmethod
    def _section(title, count=None):
        badge = (Markup(' <span style="color:%s;font-weight:normal">(%s)</span>') % (MUTED, count)
                 if count is not None else Markup(""))
        return Markup('<tr><td style="padding:24px 24px 8px"><h3 style="margin:0;font-size:17px;color:%s">%s%s</h3>'
                      '</td></tr>') % (INK, title, badge)

    @api.model
    def _html(self, shop, data, figures, url):
        e = escape
        h = Markup('<div style="background:%s;padding:24px 0;font-family:Arial,Helvetica,sans-serif;color:%s">') % (BG, INK)
        h += Markup('<table role="presentation" width="100%%" cellpadding="0" cellspacing="0" style="max-width:680px;'
                    'margin:0 auto;background:#fff;border-radius:8px;border:1px solid %s;border-collapse:separate">') % LINE
        # header
        h += Markup('<tr><td style="padding:20px 24px;background:%s;border-radius:8px 8px 0 0;color:#fff">'
                    '<h2 style="margin:0;font-size:22px">%s</h2>'
                    '<div style="margin-top:4px;font-size:14px;opacity:.9">%s</div></td></tr>') % (
            BRAND, _("Cockpit – %(shop)s", shop=shop), _("Weekly summary as of %(day)s", day=data["as_of"]))
        # key figures
        h += Markup('<tr><td style="padding:20px 16px 4px"><table role="presentation" width="100%%" cellpadding="0" '
                    'cellspacing="8"><tr>')
        for f in figures:
            h += Markup('<td width="25%%" valign="top" style="border:1px solid %s;border-radius:6px;padding:12px">'
                        '<div style="font-size:12px;color:%s">%s</div>'
                        '<div style="font-size:20px;font-weight:bold;color:%s;margin:4px 0;white-space:nowrap">%s</div>'
                        '<div style="font-size:12px;color:%s">%s</div></td>') % (
                LINE, MUTED, f["label"], f["color"], f["value"], MUTED, f["note"])
        h += Markup("</tr></table></td></tr>")
        # to do this week
        h += self._section(_("To do this week"), len(data["todo"]))
        if data["todo"]:
            h += Markup('<tr><td style="padding:0 24px"><table role="presentation" width="100%%" cellpadding="0" '
                        'cellspacing="0" style="border-collapse:collapse">')
            for t in data["todo"][:MAX_ROWS]:
                h += Markup('<tr><td style="padding:10px 0;border-top:1px solid %s;width:92px" valign="top">%s</td>'
                            '<td style="padding:10px 8px;border-top:1px solid %s" valign="top">'
                            '<div style="font-weight:bold">%s</div><div style="color:%s;font-size:14px">%s</div></td>'
                            '<td style="padding:10px 0;border-top:1px solid %s;text-align:right;white-space:nowrap;'
                            'font-size:13px;color:%s" valign="top">%s</td></tr>') % (
                    LINE, self._pill(e(t["severity_label"]), t["severity"]), LINE, e(t["product"]), INK, e(t["what"]),
                    LINE, MUTED, e(t["at_stake"]))
            h += Markup("</table></td></tr>")
            if len(data["todo"]) > MAX_ROWS:
                h += Markup('<tr><td style="padding:6px 24px;color:%s;font-size:13px">%s</td></tr>') % (
                    MUTED, _("…and %(n)s more on the dashboard.", n=len(data["todo"]) - MAX_ROWS))
        else:
            h += Markup('<tr><td style="padding:0 24px;color:%s">%s</td></tr>') % (
                MUTED, _("Nothing to order and no stock to sell off this week."))
        # to check
        if data["to_check"]:
            h += self._section(_("To check"), len(data["to_check"]))
            h += Markup('<tr><td style="padding:0 24px"><ul style="margin:0;padding-left:18px">')
            for c in data["to_check"][:MAX_ROWS]:
                h += Markup('<li style="margin:0 0 6px;font-size:14px">%s</li>') % e(c["text"])
            h += Markup("</ul></td></tr>")
        # shortest stock
        if data["cover_top"]:
            h += self._section(_("Shortest stock"))
            h += Markup('<tr><td style="padding:0 24px"><table role="presentation" width="100%%" cellpadding="0" '
                        'cellspacing="0" style="border-collapse:collapse;font-size:14px"><tr>')
            for head, align in ((_("Product"), "left"), (_("Status"), "left"), (_("Days of stock left"), "right"),
                                (_("In stock (units)"), "right")):
                h += Markup('<th style="padding:6px 0;text-align:%s;font-size:12px;color:%s;border-bottom:1px solid %s">'
                            '%s</th>') % (align, MUTED, LINE, head)
            h += Markup("</tr>")
            level_sev = {"out": "high", "act": "high", "watch": "medium", "ok": "ok", "none": "low"}
            for c in data["cover_top"]:
                h += Markup('<tr><td style="padding:8px 8px 8px 0;border-bottom:1px solid %s">%s</td>'
                            '<td style="padding:8px 0;border-bottom:1px solid %s">%s</td>'
                            '<td style="padding:8px 0;border-bottom:1px solid %s;text-align:right">%s</td>'
                            '<td style="padding:8px 0;border-bottom:1px solid %s;text-align:right">%s</td></tr>') % (
                    LINE, e(c["product"]), LINE, self._pill(e(c["level_label"]), level_sev.get(c["level"])),
                    LINE, e(c["cover"]), LINE, e(c["stock"]))
            h += Markup("</table></td></tr>")
        # button and footer
        h += Markup('<tr><td style="padding:28px 24px 8px" align="center"><table role="presentation" cellpadding="0" '
                    'cellspacing="0"><tr><td style="background:%s;border-radius:6px">'
                    '<a href="%s" style="display:inline-block;padding:12px 24px;color:#fff;text-decoration:none;'
                    'font-weight:bold">%s</a></td></tr></table></td></tr>') % (BRAND, url, _("Open the dashboard"))
        h += Markup('<tr><td style="padding:16px 24px 20px;font-size:12px;color:%s;border-top:1px solid %s">%s<br/>%s'
                    '</td></tr>') % (MUTED, LINE, _("Forecasts are estimates: check before ordering. Amounts tax excluded."),
                                     _("You receive this email because you are in the users to notify (Cockpit settings)."))
        h += Markup("</table></div>")
        return str(h)

    @api.model
    def _text(self, shop, data, figures, url):
        lines = [_("Cockpit – %(shop)s", shop=shop), _("Weekly summary as of %(day)s", day=data["as_of"]), ""]
        for f in figures:
            lines.append(_("%(label)s: %(value)s (%(note)s)", label=f["label"], value=f["value"], note=f["note"]))
        lines += ["", _("To do this week")]
        for t in data["todo"][:MAX_ROWS]:
            lines.append("- [%s] %s: %s%s" % (t["severity_label"], t["product"], t["what"],
                                              (" (%s)" % t["at_stake"]) if t["at_stake"] else ""))
        if not data["todo"]:
            lines.append("- " + _("Nothing to order and no stock to sell off this week."))
        if data["to_check"]:
            lines += ["", _("To check")]
            lines += ["- " + c["text"] for c in data["to_check"][:MAX_ROWS]]
        if data["cover_top"]:
            lines += ["", _("Shortest stock")]
            lines += ["- %s: %s, %s" % (c["product"], c["level_label"], _("%(days)s days left", days=c["cover"] or "0"))
                      for c in data["cover_top"]]
        lines += ["", _("Open the dashboard") + ": " + url, "",
                  _("Forecasts are estimates: check before ordering. Amounts tax excluded.")]
        return "\n".join(lines)

    # ---- sending -----------------------------------------------------------
    @api.model
    def _send(self):
        """Build and POST the summary. Returns the payload. Raises UserError with a clear message."""
        settings = self.env["season.cockpit.settings"]._get()
        url = (settings.digest_webhook_url or "").strip()
        if not url:
            raise UserError(_("Set the n8n webhook URL in Cockpit settings first."))
        if not url.lower().startswith(("http://", "https://")):
            raise UserError(_("The n8n webhook URL must start with http:// or https://."))
        payload = self._build()
        if not payload["recipients"]:
            raise UserError(_("Choose at least one user to notify who has an email address (Cockpit settings)."))
        token = (settings.digest_token or "").strip()
        headers = {TOKEN_HEADER: token} if token else {}
        try:
            resp = requests.post(url, json=payload, headers=headers, timeout=TIMEOUT)
        except requests.RequestException as e:
            self._log(settings, False, _("n8n could not be reached: %s", e.__class__.__name__))
            raise UserError(_("n8n could not be reached (%(err)s). Check that n8n is running and the URL is right.",
                              err=e.__class__.__name__)) from e
        if resp.status_code in (401, 403):
            self._log(settings, False, _("n8n answered HTTP %s", resp.status_code))
            raise UserError(_("n8n refused the webhook secret (HTTP %(code)s). The secret in Cockpit settings "
                              "must be exactly the value of the Header Auth credential of the n8n Webhook node.",
                              code=resp.status_code))
        if resp.status_code == 404:
            self._log(settings, False, _("n8n answered HTTP %s", resp.status_code))
            raise UserError(_("n8n does not know this URL (HTTP 404). Use the Production URL (/webhook/, not "
                              "/webhook-test/) and publish the workflow."))
        if resp.status_code >= 300:
            self._log(settings, False, _("n8n answered HTTP %s", resp.status_code))
            raise UserError(_("n8n answered with an error (HTTP %(code)s). Check that the workflow is active.",
                              code=resp.status_code))
        self._log(settings, True, _("Sent to %(n)s recipient(s)", n=len(payload["recipients"])))
        return payload

    @api.model
    def _log(self, settings, ok, message):
        settings.sudo().write({"digest_last_sent": fields.Datetime.now(), "digest_last_ok": ok,
                               "digest_last_status": message})
        (_logger.info if ok else _logger.warning)("Cockpit summary: %s", message)

    @api.model
    def action_send_now(self):
        """'Envoyer le résumé maintenant' (administrators)."""
        if not self.env.user.has_group("season_cockpit.group_admin"):
            raise AccessError(_("Only a Cockpit administrator can send the summary."))
        payload = self._send()
        msg = _("Summary sent to n8n for %(to)s.", to=payload["to"])
        if payload["recipients_without_email"]:
            msg += " " + _("No email address for: %s.", ", ".join(payload["recipients_without_email"]))
        return {"type": "ir.actions.client", "tag": "display_notification",
                "params": {"title": _("Summary sent"), "message": msg, "type": "success", "sticky": False}}

    # ---- weekly sending ----------------------------------------------------
    @api.model
    def _cron_send(self):
        """Hourly check: send once a week, on the digest day, from the digest time (shop time)."""
        settings = self.env["season.cockpit.settings"]._get()
        if not settings.digest_auto or not settings.digest_webhook_url:
            return
        tz = self.env["season.cockpit.loader"]._tz()
        now = datetime.now(pytz.utc).astimezone(tz)
        if now.weekday() != int(settings.digest_weekday or 0) or now.hour + now.minute / 60 < settings.digest_time:
            return
        if settings.digest_last_sent and settings.digest_last_ok:
            last = pytz.utc.localize(settings.digest_last_sent).astimezone(tz)
            if now - last < timedelta(days=6):
                return                          # already sent this week
        try:
            self._send()
        except Exception:                       # logged in the settings; the cron must not fail
            _logger.exception("Cockpit: weekly summary not sent")
