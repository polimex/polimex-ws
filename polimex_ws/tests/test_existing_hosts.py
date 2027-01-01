# Polimex Holding Ltd. - https://polimex.co
"""The records of devices made before they shared one connection."""

from odoo.tests import TransactionCase, tagged

from ..migration_utils import link_host


@tagged("standard", "post_install", "-at_install", "polimex_ws")
class TestEndpointsForExistingHosts(TransactionCase):
    """polimex_ws.migration_utils.link_host: the upgrade that gives every
    existing host row a shared endpoint (one per serial), read from the host's
    own old columns."""

    def test_one_endpoint_per_serial_and_a_second_run_changes_nothing(self):
        cr = self.env.cr
        cr.execute(
            "CREATE TABLE probe_host (id serial PRIMARY KEY, serial varchar,"
            " key varchar, ws_enabled boolean)"
        )
        cr.execute(
            "INSERT INTO probe_host (serial, key, ws_enabled) VALUES"
            " ('PRB001', 'AB12', NULL), ('PRB001', 'CD34', true),"
            " (NULL, '0000', false)"
        )
        with self.assertLogs("odoo.addons.polimex_ws.migration_utils") as logs:
            link_host(cr, "probe_host")
        cr.execute("SELECT endpoint_id FROM probe_host ORDER BY id")
        first, second, serial_less = (row[0] for row in cr.fetchall())
        self.assertEqual(first, second, "one endpoint per serial")
        self.assertTrue(serial_less)
        self.assertNotEqual(serial_less, first, "a row without serial gets its own")
        cr.execute(
            "SELECT serial, key, ws_enabled FROM polimex_ws_endpoint WHERE id = %s",
            (first,),
        )
        self.assertEqual(
            cr.fetchone(),
            ("PRB001", "AB12", True),
            "the first row's values win; an empty one is filled by the next row",
        )
        self.assertTrue(
            any("divergent keys" in line for line in logs.output),
            "two keys for one serial are reported",
        )
        self.assertNotIn("AB12", "".join(logs.output), "the log holds no keys")
        self.assertNotIn("CD34", "".join(logs.output))
        self.assertTrue(
            any(
                "linked 3 probe_host row(s) to 2 endpoint(s)" in line
                for line in logs.output
            ),
            logs.output,
        )
        with self.assertLogs("odoo.addons.polimex_ws.migration_utils"):
            link_host(cr, "probe_host")
        cr.execute("SELECT count(*) FROM probe_host WHERE endpoint_id IS NULL")
        self.assertEqual(cr.fetchone()[0], 0)
        cr.execute("SELECT endpoint_id FROM probe_host ORDER BY id")
        self.assertEqual(
            [row[0] for row in cr.fetchall()], [first, second, serial_less], "unchanged"
        )
