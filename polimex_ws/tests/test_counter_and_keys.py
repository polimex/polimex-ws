# Polimex Holding Ltd. - https://polimex.co
"""The keys two apps keep for one device."""

from odoo.tests import TransactionCase, tagged

from odoo.addons.polimex_ws.migration_utils import _get_or_create_endpoint


@tagged("post_install", "-at_install", "polimex_ws")
class TestCounterAndKeys(TransactionCase):
    def test_different_keys_of_one_device_are_not_in_the_log(self):
        """Two apps with one device and different keys are joined: the first
        key stays, and the warning names the device and neither key."""
        endpoint = self.env["polimex.ws.endpoint"].create(
            {"serial": "470102", "key": "9F3A"}
        )
        self.env.flush_all()
        with self.assertLogs("odoo.addons.polimex_ws", "WARNING") as log:
            _id, created = _get_or_create_endpoint(
                self.env.cr, "470102", {"key": "C0DE"}
            )
        self.assertFalse(created)
        self.env.invalidate_all()
        self.assertEqual(endpoint.key, "9F3A")
        text = "".join(log.output)
        self.assertIn("470102", text)
        self.assertNotIn("9F3A", text)
        self.assertNotIn("C0DE", text)
