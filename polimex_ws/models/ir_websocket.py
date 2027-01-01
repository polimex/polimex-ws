# Polimex Holding Ltd. - https://polimex.co
from odoo import models

from .ws_channel import WS_UNKNOWN_KEY, WS_VERDICT_KEY


class IrWebsocket(models.AbstractModel):
    _inherit = "ir.websocket"

    def _serve_ir_websocket(self, event_name, data):
        """Each frame is judged anew. Both branches call ``super()`` first, so
        this runs before either of them - also when Odoo rolls the transaction
        back and serves the same frame once more."""
        self.env.cr.cache.pop(WS_VERDICT_KEY, None)
        self.env.cr.cache.pop(WS_UNKNOWN_KEY, None)
        return super()._serve_ir_websocket(event_name, data)
