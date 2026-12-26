# Polimex Holding Ltd. - https://polimex.co
from odoo.modules.module import load_script
from odoo.tests import TransactionCase, tagged
from odoo.tools.misc import file_path


def run_pre_migrate(cr, module, version):
    """The script Odoo runs before it updates ``module`` to ``version``."""
    script = load_script(
        file_path("%s/migrations/%s/pre-migrate.py" % (module, version)),
        "odoo.upgrade.%s.%s.pre-migrate" % (module, version),
    )
    script.migrate(cr, "19.0.0.0.0")


class RightsOf19Case(TransactionCase):
    """A database of Odoo 19 is updated: the ids of its rights are free for the
    rights of Odoo 20, and nothing else is touched."""

    def _assert_ids_are_freed(self, module, version, names):
        ids = self.env["ir.model.data"]
        kept = ids.search([("module", "=", module), ("name", "not in", names)])
        others = [
            ids.create(
                {"module": owner, "name": name, "model": model, "res_id": number}
            )
            for owner, name, model, number in (
                ("another_module", "a_rule", "ir.rule", 1),
                (module, "a_partner", "res.partner", 1),
            )
        ]
        old = ids.search([("module", "=", module), ("name", "in", names)])
        self.assertEqual(set(old.mapped("name")), set(names))
        self.assertEqual(set(old.mapped("model")), {"ir.access"}, "in Odoo 20")
        for row, model in zip(old, ("ir.rule", "ir.model.access") * 99, strict=False):
            row.model = model
        self.env.flush_all()
        run_pre_migrate(self.env.cr, module, version)
        self.env.invalidate_all()
        self.assertFalse(old.exists())
        self.assertEqual(kept.exists(), kept)
        self.assertTrue(all(other.exists() for other in others))


@tagged("post_install", "-at_install", "polimex_ws")
class TestUpdateTo20(RightsOf19Case):
    def test_the_rights_of_19_give_way(self):
        self._assert_ids_are_freed(
            "polimex_ws",
            "20.0.1.6.4",
            [
                "access_polimex_ws_endpoint_user",
                "access_polimex_ws_endpoint_system",
                "access_polimex_ws_identity_system",
            ],
        )
