"""Weekly summary sent to n8n. The HTTP call is replaced by a fake: nothing leaves the machine."""
from datetime import datetime
from unittest.mock import patch

import pytz
import requests

from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, new_test_user, tagged

POST = "odoo.addons.season_cockpit.models.digest.requests.post"
URL = "http://127.0.0.1:5678/webhook/season-cockpit-digest"


class FakeResponse:
    def __init__(self, status):
        self.status_code = status


@tagged("post_install", "-at_install", "season_cockpit")
class TestDigest(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["ir.config_parameter"].sudo().set_param("ir_attachment.location", "db")
        cls.admin = new_test_user(cls.env, "sc_dg_admin", groups="base.group_user,season_cockpit.group_admin",
                                  email="sc_dg_admin@example.com")
        cls.owner = new_test_user(cls.env, "sc_dg_owner", groups="base.group_user,season_cockpit.group_owner",
                                  email="sc_dg_owner@example.com")
        cls.settings = cls.env["season.cockpit.settings"]._get()
        cls.settings.write({"notify_user_ids": [(6, 0, cls.owner.ids)], "digest_webhook_url": URL,
                            "digest_token": "test-token", "digest_auto": False, "lang": "fr_FR",
                            # forget the shop's real sending history (rolled back at the end)
                            "digest_last_sent": False, "digest_last_ok": False, "digest_last_status": False})
        cls.Digest = cls.env["season.cockpit.digest"]

    def test_send_now(self):
        with patch(POST, return_value=FakeResponse(200)) as post:
            action = self.Digest.with_user(self.admin).action_send_now()
        self.assertEqual(action["params"]["type"], "success")
        (url,), kw = post.call_args
        self.assertEqual(url, URL)
        self.assertEqual(kw["headers"], {"X-Season-Cockpit-Token": "test-token"})
        payload = kw["json"]
        self.assertEqual(payload["to"], "sc_dg_owner@example.com")
        self.assertEqual(payload["lang"], "fr_FR")
        self.assertIn("Season Cockpit", payload["subject"])
        self.assertIn("<h2", payload["html"])
        self.assertEqual(len(payload["alerts"]), self.env["season.cockpit.alert"].search_count([("is_open", "=", True)]))
        self.assertTrue(self.settings.digest_last_ok)

    def test_errors_are_explained(self):
        for status, words in ((404, "/webhook-test/"), (403, "secret"), (500, "500")):
            with patch(POST, return_value=FakeResponse(status)), self.assertRaises(UserError) as err:
                self.Digest.with_user(self.admin).action_send_now()
            self.assertIn(words, str(err.exception))
        with patch(POST, side_effect=requests.ConnectionError()), self.assertRaises(UserError):
            self.Digest.with_user(self.admin).action_send_now()
        with self.assertRaises(AccessError):
            self.Digest.with_user(self.owner).action_send_now()
        self.settings.notify_user_ids = False
        with patch(POST) as post, self.assertRaises(UserError):
            self.Digest.with_user(self.admin).action_send_now()
        post.assert_not_called()
        self.settings.digest_webhook_url = "ftp://x"
        with self.assertRaises(UserError):
            self.Digest.with_user(self.admin).action_send_now()

    def test_weekly_cron_sends_once(self):
        tz = self.env["season.cockpit.loader"]._tz()
        today = datetime.now(pytz.utc).astimezone(tz)
        with patch(POST, return_value=FakeResponse(200)) as post:
            self.Digest._cron_send()                       # automatic sending is off
            post.assert_not_called()
            self.settings.write({"digest_auto": True, "digest_weekday": str((today.weekday() + 1) % 7),
                                 "digest_time": 0.0})
            self.Digest._cron_send()                       # not the digest day
            post.assert_not_called()
            self.settings.digest_weekday = str(today.weekday())
            self.Digest._cron_send()
            self.Digest._cron_send()                       # second check the same day: already sent
            self.assertEqual(post.call_count, 1)
