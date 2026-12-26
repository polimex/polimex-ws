# Polimex Holding Ltd. - https://polimex.co
"""The access rights and record rules of Odoo 19 give way to ``ir.access``."""

from odoo.addons.polimex_ws.migration_utils import free_old_rights


def migrate(cr, version):
    free_old_rights(cr, "polimex_ws")
