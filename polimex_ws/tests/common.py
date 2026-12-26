# Polimex Holding Ltd. - https://polimex.co
"""The connection of a device in the field, for the tests of this module and of
the apps on top of it."""

import json

from odoo.addons.bus.tests.common import WebsocketCase

SERIAL = "470001"
KEY = "9F3A"
CHANNELS = ("hr_rfid#%s#%s" % (SERIAL, KEY), "polimex_iot#%s#%s" % (SERIAL, KEY))
MARK = "end of the test"
# Odoo tells every connection, a device too, that its pages were rebuilt; the
# first login page of a new database does it.
FOR_EVERYBODY = "bundle_changed"
OPCODE_PONG = 10


class DeviceOnTheWire(WebsocketCase):
    """The connection of a device, as its firmware opens it."""

    def setUp(self):
        super().setUp()
        self._early = {}
        self._marks = 0

    def _connect(self):
        """The two requests of the firmware (modules/OdooWs): the login page
        gives it a session, the real-time connection opens with it."""
        self.opener.cookies.pop("session_id", None)  # it starts without one
        answer = self.url_open(
            "/web/login?db=%s" % self.env.cr.dbname, allow_redirects=False
        )
        # One header a cookie: a website sends its language in one more.
        given = [
            part.split(";")[0]
            for part in answer.raw.headers.getlist("Set-Cookie")
            if part.startswith("session_id=")
        ]
        self.assertTrue(given, "the device takes its session from this header")
        return self.websocket_connect(
            cookie=given[0],
            origin=self.base_url(),
            header={"User-Agent": "PolimexICON/1.0 (iCON1XX-100.1)"},
        )

    @staticmethod
    def _subscribe_text(last, channels=CHANNELS):
        """`build_subscribe` of the firmware (OdooWsProto.h), byte for byte."""
        return '{"event_name":"subscribe","data":{"channels":["%s"],"last":%d}}' % (
            '","'.join(channels),
            last,
        )

    def _publish(self, channel, mtype, payload):
        self.env["bus.bus"]._sendone(channel, mtype, payload)
        self.trigger_notification_dispatching()

    def _published(self, channel, number, seconds_ago):
        """A message waiting on ``channel``, published ``seconds_ago``."""
        self.env["bus.bus"]._sendone(channel, "hr_rfid.cmd", {"id": number})
        self.env.cr.precommit.run()
        row = self.env["bus.bus"].sudo().search([], order="id desc", limit=1)
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE bus_bus SET create_date = clock_timestamp() AT TIME ZONE 'UTC'"
            " - %s * interval '1 second'"
            " WHERE id = %s",
            [seconds_ago, row.id],
        )
        return row.id

    def _say(self, ws, text, channel):
        """The device sends ``text``; what it then hears on ``channel``, as
        (type, payload)."""
        self._send(ws, text)
        return self._hear(ws, channel)

    def _send(self, ws, text):
        """Send ``text`` and wait until Odoo has served it: the answer to a ping
        comes after it. What comes earlier is kept for `_read`."""
        self.env.flush_all()
        ws.send(text)
        ws.ping()
        while True:
            opcode, frame = ws.recv_data_frame(control_frame=True)
            if opcode == OPCODE_PONG:
                break
            self._early.setdefault(ws, []).append(frame.data.decode())
        self.env.invalidate_all()

    def _read(self, ws):
        """The next text the device reads."""
        early = self._early.get(ws)
        return early.pop(0) if early else ws.recv()

    def _hear(self, ws, channel):
        return [
            (item["message"]["type"], item["message"]["payload"])
            for item in self._heard_until_mark(ws, channel)
        ]

    def _heard_until_mark(self, ws, channel=CHANNELS[0]):
        """Every item the device reads until a message published now. An item
        of another shape fails the test: the firmware has no use for it."""
        # A mark of its own: one of an earlier connection may come again.
        self._marks += 1
        self._publish(channel, MARK, self._marks)
        items = []
        while True:
            for item in json.loads(self._read(ws)):
                self.assertEqual(set(item), {"id", "message"}, item)
                self.assertEqual(set(item["message"]), {"type", "payload"}, item)
                if item["message"] == {"type": MARK, "payload": self._marks}:
                    return items
                if item["message"]["type"] not in (MARK, FOR_EVERYBODY):
                    items.append(item)
