# Polimex Holding Ltd. - https://polimex.co
"""The device on the other end of the real-time connection, for the tests of
every app that serves one.

It behaves as the firmware does: it keeps a secret of its own, listens on two
channels (the public one and its own), works out the key of the connection from
the answer to its hello and believes nothing it cannot check. Its messages go in
through the real ingress, so every installed app takes part."""

import secrets
from types import SimpleNamespace
from unittest.mock import patch

from ..lib import signing
from ..models.ws_mixin import HELLO_ACK, SYNC, WS_PROTO_VERSION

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
        self.heard = [self.take(*message) for message in published]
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
