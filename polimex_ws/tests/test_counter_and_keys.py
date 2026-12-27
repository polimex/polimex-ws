# Polimex Holding Ltd. - https://polimex.co
"""The number of the last greeting, and the keys two apps keep for one device."""

from odoo.tests import TransactionCase, tagged

from odoo.addons.polimex_ws.migration_utils import _get_or_create_endpoint


@tagged("post_install", "-at_install", "polimex_ws")
class TestCounterAndKeys(TransactionCase):
    def test_the_number_of_a_greeting_is_kept_exactly(self):
        """It grows by 65536 with every restart of the device: after 32768
        restarts it no longer fits 32 bits, and a rounded one would let an old
        greeting in or keep a new one out."""
        endpoint = self.env["polimex.ws.endpoint"].create({"serial": "470101"})
        for number in (2**31 - 1, 2**31, 2**31 + 1, 2**48 - 2, 2**48 - 1):
            with self.subTest(number):
                endpoint.ws_last_n = number
                self.env.flush_all()
                self.env.invalidate_all()
                self.assertEqual(endpoint.ws_last_n, number)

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
