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

from .alert import format_day

_logger = logging.getLogger(__name__)
TIMEOUT = 20            # seconds
TOKEN_HEADER = "X-Season-Cockpit-Token"
MAX_ALERTS = 30         # alerts listed in the email (most important first); the dashboard has all of them

TD = 'style="padding:4px 8px;border-bottom:1px solid #ddd;text-align:left;vertical-align:top"'
TH = 'style="padding:4px 8px;border-bottom:2px solid #999;text-align:left;background:#f3f3f3"'
SEV_COLOR = {"high": "#c0392b", "medium": "#d68910", "low": "#7f8c8d"}


class SeasonCockpitDigest(models.AbstractModel):
    _name = "season.cockpit.digest"
    _description = "Season Cockpit weekly summary"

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
    def _build(self):
        """The JSON payload sent to n8n."""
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
        subject = _("Season Cockpit – summary as of %(day)s (%(n)s open alerts)", day=data["as_of"], n=len(alerts))
        return {
            "source": "season_cockpit",
            "format": 1,
            "shop": shop,
            "as_of": as_of.isoformat(),
            "as_of_label": data["as_of"],
            "lang": lang,
            "mode": data["mode"],
            "recipients": recipients,
            "recipients_without_email": no_email,
            "to": ", ".join(r["email"] for r in recipients),
            "subject": subject,
            "html": self._html(shop, data, counts, url),
            "text": self._text(shop, data, counts, url),
            "dashboard_url": url,
            "counts": counts,
            "orders": [{k: o[k] for k in ("product", "supplier", "order_by", "qty", "run_out", "type")}
                       for o in data["orders"]],
            "alerts": [{k: a[k] for k in ("type", "target", "severity", "severity_label", "score", "score_unit", "at_stake",
                                          "explanation", "review_label")} for a in alerts],
        }

    @api.model
    def _html(self, shop, data, counts, url):
        e = escape
        h = Markup('<div style="font-family:Arial,sans-serif;font-size:14px;color:#222;max-width:760px">')
        h += Markup("<h2 style=\"margin:0 0 4px\">%s</h2>") % _("Season Cockpit – %(shop)s", shop=shop)
        h += Markup('<p style="margin:0 0 12px;color:#555">%s · %s</p>') % (
            _("As of %(day)s", day=data["as_of"]), data["mode"])
        if counts:
            h += Markup("<p>%s</p>") % _("Open alerts: %(list)s.", list=", ".join(
                "%s %s" % (n, t) for t, n in sorted(counts.items(), key=lambda x: -x[1])))
        else:
            h += Markup("<p>%s</p>") % _("No open alert this week.")

        h += Markup('<h3 style="margin:18px 0 6px">%s</h3>') % _("Orders to place this week")
        if data["orders"]:
            h += Markup('<table style="border-collapse:collapse;width:100%%"><tr>%s</tr>') % Markup("").join(
                Markup("<th %s>%s</th>") % (Markup(TH), c)
                for c in (_("Product"), _("Supplier"), _("Order by"), _("Suggested qty"), _("Runs out")))
            for o in data["orders"]:
                cells = (o["product"], o["supplier"], o["order_by"], o["qty"] or _("Covered by orders on the way"),
                         o["run_out"])
                h += Markup("<tr>%s</tr>") % Markup("").join(Markup("<td %s>%s</td>") % (Markup(TD), e(c)) for c in cells)
            h += Markup("</table>")
        else:
            h += Markup("<p>%s</p>") % _("Nothing to order this week.")

        others = [a for a in data["alerts"]]
        if others:
            h += Markup('<h3 style="margin:18px 0 6px">%s</h3>') % _("Open alerts (most important first)")
            h += Markup('<ul style="padding-left:18px;margin:0">')
            for a in others[:MAX_ALERTS]:
                h += Markup('<li style="margin-bottom:6px"><b style="color:%s">%s</b> · %s · <b>%s</b><br/>%s</li>') % (
                    SEV_COLOR.get(a["severity"], "#222"), e(a["severity_label"]), e(a["type"]), e(a["target"]),
                    e(a["explanation"]))
            h += Markup("</ul>")
            if len(others) > MAX_ALERTS:
                h += Markup("<p>%s</p>") % _("…and %(n)s more on the dashboard.", n=len(others) - MAX_ALERTS)
        if data["missing_count"]:
            h += Markup('<p style="color:#c0392b">%s</p>') % _(
                "%(n)s product(s) have no sales estimate: no alert can be calculated for them.", n=data["missing_count"])
        h += Markup('<p style="margin-top:18px"><a href="%s">%s</a></p>') % (url, _("Open the dashboard"))
        h += Markup('<p style="color:#888;font-size:12px">%s</p></div>') % _(
            "Sent by Season Cockpit (Odoo). Forecasts are estimates: check before ordering.")
        return str(h)

    @api.model
    def _text(self, shop, data, counts, url):
        lines = [_("Season Cockpit – %(shop)s", shop=shop), _("As of %(day)s", day=data["as_of"]), ""]
        lines.append(_("Orders to place this week"))
        for o in data["orders"] or []:
            lines.append("- %s / %s / %s / %s" % (o["product"], o["supplier"], o["order_by"],
                                                  o["qty"] or _("Covered by orders on the way")))
        if not data["orders"]:
            lines.append("- " + _("Nothing to order this week."))
        lines += ["", _("Open alerts (most important first)")]
        for a in data["alerts"][:MAX_ALERTS]:
            lines.append("- [%s] %s: %s" % (a["severity_label"], a["type"], a["explanation"]))
        if not data["alerts"]:
            lines.append("- " + _("No open alert this week."))
        lines += ["", url]
        return "\n".join(lines)

    # ---- sending -----------------------------------------------------------
    @api.model
    def _send(self):
        """Build and POST the summary. Returns the payload. Raises UserError with a clear message."""
        settings = self.env["season.cockpit.settings"]._get()
        url = (settings.digest_webhook_url or "").strip()
        if not url:
            raise UserError(_("Set the n8n webhook URL in Season Cockpit settings first."))
        if not url.lower().startswith(("http://", "https://")):
            raise UserError(_("The n8n webhook URL must start with http:// or https://."))
        payload = self._build()
        if not payload["recipients"]:
            raise UserError(_("Choose at least one user to notify who has an email address (Season Cockpit settings)."))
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
            raise UserError(_("n8n refused the webhook secret (HTTP %(code)s). The secret in Season Cockpit settings "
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
        (_logger.info if ok else _logger.warning)("Season Cockpit summary: %s", message)

    @api.model
    def action_send_now(self):
        """'Envoyer le résumé maintenant' (administrators)."""
        if not self.env.user.has_group("season_cockpit.group_admin"):
            raise AccessError(_("Only a Season Cockpit administrator can send the summary."))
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
            _logger.exception("Season Cockpit: weekly summary not sent")
