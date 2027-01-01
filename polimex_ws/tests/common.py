# Polimex Holding Ltd. - https://polimex.co
"""The connection of a device in the field, for the tests of this module and of
the apps on top of it."""

import json
import secrets
from types import SimpleNamespace
from unittest.mock import patch

from odoo.addons.bus.tests.common import WebsocketCase

from ..lib import signing
from ..models.ws_mixin import HELLO_ACK, SYNC, WS_PROTO_VERSION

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


WSREQUEST = "odoo.addons.polimex_ws.models.ws_channel.wsrequest"


def approve(device):
    """A person approves the key that waits on the record ``device``."""
    device.with_context(ws_check_code=device.ws_check_code).action_ws_allow()
    device.env.invalidate_all()


class Module:
    """The firmware's side of the connection of the device ``serial``."""

    address = "192.0.2.10"

    def __init__(self, env, serial, label="9F3A", scheme="https"):
        self.env, self.serial, self.label, self.scheme = env, serial, label, scheme
        self.secret = secrets.token_hex(32)
        self.nonce = self.session = self.own_channel = None
        self.counter = 0
        self.heard = []

    @classmethod
    def connected(cls, device, label="9F3A"):
        """The module of the record ``device``, approved and with a live
        connection. Without the calls and the notes on the way there, for tests
        of what comes after it."""
        module = cls(device.env, device.serial, label)
        identity = device._ws_identity() or device._ws_new_identity(
            device._ws_endpoint()
        )
        identity._offer(module.secret)
        identity._allow(identity._check_code())
        module._start()
        identity._start_session(module.nonce)
        module.session = identity.session_key
        device._ws_touch()
        return module

    def _start(self):
        self.nonce = secrets.token_hex(16)
        self.own_channel = signing.channel_key(self.secret, self.serial, self.nonce)
        self.counter = 0

    def serve(self, data):
        """Send a message; hand what Odoo publishes to the module."""
        published = self.serve_raw(data)
        # What goes to a person (a notification to a user) is not for the module.
        self.heard = [
            self.take(*message) for message in published if isinstance(message[0], str)
        ]
        return published

    def serve_raw(self, data):
        """Send a message; what Odoo publishes, as it is."""
        request = SimpleNamespace(
            httprequest=SimpleNamespace(scheme=self.scheme, remote_addr=self.address)
        )
        bus = type(self.env["bus.bus"])
        with patch.object(bus, "_sendone") as sendone, patch(WSREQUEST, request):
            self.env["ir.websocket"]._serve_ir_websocket("hr_rfid", data)
        self.env.invalidate_all()
        return [call.args[-3:] for call in sendone.call_args_list]

    def take(self, channel, mtype, payload):
        """What the module makes of a message: its type and content, with
        "ignored" for the type of one it passes by."""
        _app, serial, last = channel.split("#")
        assert serial == self.serial, "a message for another device"
        if last == self.label:
            assert mtype in (HELLO_ACK, SYNC) and not payload.get("ok"), (
                "only a refusal or a request for a hello may come in public"
            )
            if mtype == HELLO_ACK and payload.get("nonce") != self.nonce:
                # The answer to somebody else's hello.
                return "ignored", payload
            return mtype, payload
        assert last == self.own_channel, "a channel this module does not listen on"
        if mtype == HELLO_ACK and payload.get("ok"):
            self.session = signing.session_key(
                self.secret, self.serial, self.nonce, payload["snonce"]
            )
        assert signing.check_frame(self.session, payload), "the signature is wrong"
        assert payload["t"] == mtype, "the signed type is not the one of the message"
        return mtype, payload

    def hello_frame(self, enroll=False, **said):
        self._start()
        frame = {
            "v": WS_PROTO_VERSION,
            "t": "hello",
            "s": self.serial,
            "k": self.label,
            "nonce": self.nonce,
            "auth": signing.hello_auth(self.secret, self.serial, self.nonce),
            "fw": "2.1",
            "hw": "100.1",
            "ctrl": [],
            "cap": {"tun_ports": [2]},
            "ch": ["hr_rfid", "polimex_iot"],
            **said,
        }
        if enroll:
            frame["enroll"] = {"secret": self.secret}
        return frame

    def hello(self, enroll=False, **said):
        """Introduce itself; the answers the module believes, one per app."""
        self.serve(self.hello_frame(enroll, **said))
        return [payload for mtype, payload in self.heard if mtype == HELLO_ACK]

    def frame(self, mtype, **values):
        """The next signed message of the live connection."""
        frame = {
            "v": WS_PROTO_VERSION,
            "t": mtype,
            "s": self.serial,
            "k": self.label,
            **values,
        }
        frame = signing.sign_frame(self.session, frame, self.counter)
        self.counter += 1
        return frame
