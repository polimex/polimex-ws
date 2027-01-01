# Polimex Holding Ltd. - https://polimex.co
from datetime import timedelta

from odoo import api, fields, models

from .ws_channel import WS_UNKNOWN_KEY, WS_VERDICT_KEY

# How far back a device that starts now is told what it missed (the ``TIMEOUT``
# of ``bus.bus._poll`` in Odoo 19, which its firmware was built for). An older
# command is not carried out late: it may open a door.
WS_TAIL_S = 50


class IrWebsocket(models.AbstractModel):
    _inherit = "ir.websocket"

    def _serve_ir_websocket(self, event_name, data):
        """Each frame is judged anew. Both branches call ``super()`` first, so
        this runs before either of them - also when Odoo rolls the transaction
        back and serves the same frame once more."""
        self.env.cr.cache.pop(WS_VERDICT_KEY, None)
        self.env.cr.cache.pop(WS_UNKNOWN_KEY, None)
        return super()._serve_ir_websocket(event_name, data)

    def _subscribe(self, og_data):
        """A device in the field subscribes as Odoo 19 taught it: without
        ``check_outdated``, which a page of Odoo 20 always sends. It gets the
        same answer as before, and none of the messages Odoo 20 has for its
        own pages (``bus/last_id_reset``), which it could not read."""
        if "check_outdated" not in og_data:
            og_data = {
                **og_data,
                "check_outdated": False,
                "last": self._ws_device_last(og_data["last"]),
            }
        return super()._subscribe(og_data)

    @api.model
    def _ws_device_last(self, last):
        """The number after which a device is told everything. 0 (it just
        started), a number this database has not reached (it remembers another
        one) and anything that is not a number mean the last ``WS_TAIL_S``
        seconds; Odoo 20 would send all it keeps for the first, a day of old
        commands, and nothing for the others. A message that is being published
        in this very moment, with a smaller number than one already published,
        is not among them."""
        # sudo: the connection is anonymous; only a number is read.
        bus = self.env["bus.bus"].sudo()
        newest = bus._bus_last_id()
        if type(last) is int and 0 < last <= newest:
            return last
        since = fields.Datetime.now() - timedelta(seconds=WS_TAIL_S)
        first = bus.search([("create_date", ">", since)], order="id", limit=1)
        return first.id - 1 if first else newest
