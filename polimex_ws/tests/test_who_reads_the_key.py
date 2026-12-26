# Polimex Holding Ltd. - https://polimex.co
"""The key of a connection lets a device with older firmware in."""

from odoo.exceptions import AccessError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged("post_install", "-at_install", "polimex_ws")
class TestWhoReadsTheKey(TransactionCase):
    def test_an_employee_without_devices_does_not_read_it(self):
        """No screen, no export and no search gives the key to whoever works with
        no devices; the administrator of the database reads it."""
        connection = self.env["polimex.ws.endpoint"]._ws_get_or_create("470090")
        connection.key = "F20E"
        self.env.flush_all()
        staff = connection.with_user(
            new_test_user(
                self.env, "ws_staff", "base.group_user,base.group_allow_export"
            )
        )
        for way, ask in (
            ("read", lambda: staff.read(["key"])),
            ("field", lambda: staff.key),
            ("screen", lambda: staff.web_read({"key": {}})),
            ("export", lambda: staff.export_data(["key"])),
        ):
            with self.subTest(way):
                self.env.invalidate_all()
                with self.assertRaises(AccessError):
                    ask()
        self.assertFalse(staff.search([("serial", "=", "470090")]))
        self.assertFalse(staff.search_count([("key", "=", "F20E")]))
        self.env.invalidate_all()
        self.assertEqual(connection.key, "F20E")
