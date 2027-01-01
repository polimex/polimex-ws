# Polimex Holding Ltd. - https://polimex.co
"""Who a device is, and how its messages are signed and checked.

* Every device has a secret of its own, and a person approves it once.
* Each connection has its own key, worked out on both sides - it is never sent
  (``lib/signing.py`` says why).
* Every frame, in both directions, is signed with that key and numbered.

A frame is checked ONCE. On a system with access control and IoT both branches
receive the same frame; a second check would take it for a repeated one. The
first branch leaves the verdict on the cursor, the second reads it. The verdict
belongs to the frame object itself and to the connection it was checked against,
never to anything the frame says, and the
ingress (``ir_websocket.py``) clears it before each frame is served - also when
Odoo serves the same frame again after a clash between transactions.
"""

import logging
import re

from psycopg2.errors import UniqueViolation

from odoo import api, fields, models
from odoo.exceptions import ConcurrencyError, UserError
from odoo.tools import str2bool

from odoo.addons.bus.websocket import wsrequest

from ..lib import signing
from .ws_mixin import HELLO_ACK, SYNC, WS_PROTO_VERSION

_logger = logging.getLogger(__name__)

WS_VERDICT_KEY = "polimex_ws.frame_verdict"
# What was answered to a device without a record. Kept apart from the verdict:
# there "None" means a good frame, here it means "not mine to answer" - read as
# the verdict by the branch that has the device, it would let any hello in.
WS_UNKNOWN_KEY = "polimex_ws.unknown_device"
WS_TRUSTED_LAN_PARAM = "polimex_ws.trusted_lan"

# Why a hello is refused, as the device reads it.
REFUSED_AUTH = {"err": "auth"}
WAITS_FOR_PERSON = {"err": "inactive", "state": "pending_enable"}
SEND_YOUR_KEY = {"err": "inactive", "state": "enroll"}
NOT_PRIVATE = {"err": "inactive", "state": "insecure"}
SWITCHED_OFF = {"err": "inactive", "state": "disabled"}

# The short key, last in the name of the channel anybody may listen on.
_LABEL_RE = re.compile(r"[0-9A-Fa-f]{4}")
# A serial number as the firmware holds it (FlashConfig.h, convertor[7]).
_SERIAL_RE = re.compile(r"[0-9A-Za-z]{1,6}")


def serial_can_be_looked_up(serial):
    """Whether the database can be asked about a serial number that came from
    the network. It fails on a zero character and on half of a surrogate pair
    (both valid in JSON), and no device has a number with other letters than
    those of ASCII."""
    return isinstance(serial, str) and "\x00" not in serial and serial.isascii()


class PolimexWsMixin(models.AbstractModel):
    _inherit = "polimex.ws.mixin"

    # ------------------------------------------------------------------
    # The device's identity
    # ------------------------------------------------------------------
    def _ws_endpoint(self):
        self.ensure_one()
        rec = self.sudo()
        return rec.endpoint_id if "endpoint_id" in rec._fields else rec

    def _ws_identity(self):
        """The key record of this device; empty for one that never sent a key."""
        return (
            self.env["polimex.ws.identity"]
            .sudo()
            .search([("endpoint_id", "=", self._ws_endpoint().id)])
        )

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        if "endpoint_id" in self._fields:
            for rec in records:
                rec._ws_drop_old_approval()
        return records

    def _ws_drop_old_approval(self):
        """A key approved for a record that is gone was approved for that
        record: one that takes the serial number after it starts without."""
        identity = self._ws_identity()
        if (
            identity.device_secret
            and sum(map(len, self._ws_endpoint()._ws_hosts())) == 1
        ):
            identity._forget()

    def write(self, vals):
        """The device learns which apps serve it from the answer to its hello.
        One whose record is archived would go on sending on the channel what
        nobody takes there any more; one whose record is back would not be
        served until its next hello."""
        changed = self.browse()
        if "active" in vals:
            changed = self.filtered(lambda rec: rec.active != bool(vals["active"]))
        res = super().write(vals)
        changed._ws_ask_for_new_hello()
        return res

    def unlink(self):
        """With its record gone a connected device would stay on the line
        unheard, instead of waiting to be added."""
        if "endpoint_id" in self._fields:
            self._ws_ask_for_new_hello()
        return super().unlink()

    def _ws_ask_for_new_hello(self):
        """Ask connected devices with an approved key to say hello again."""
        for rec in self:
            if rec._ws_identity().device_secret:
                rec._ws_send(SYNC, {"pending_cmds": 0})

    def _ws_tell_people(self, text):
        """A note on every record of the device in use: the people of each app
        look at their own. ``text`` gives the note for an environment."""
        for host in self._ws_endpoint()._ws_hosts_in_use():
            rec = host._ws_for_people()
            rec.message_post(body=text(rec.env))

    def action_ws_allow(self):
        """Approve the key the device sent. The code the person saw comes in
        the context, from the screen that showed it."""
        self.ensure_one()
        self.check_access("write")
        self._ws_endpoint()._ws_check_companies()
        identity = self._ws_identity()
        if not identity:
            raise UserError(self.env._("The device has not sent a key yet."))
        identity._allow(self.env.context.get("ws_check_code"))
        self.sudo().write({"ws_enabled": True, "ws_provision_pending": True})
        self.message_post(body=self.env._("The secure key of the device was approved."))
        return True

    def action_ws_rekey(self):
        """Ask for a new key. The short one is forgotten with the approved one:
        a device that was reset comes with other ones."""
        self.check_access("write")
        for rec in self:
            rec._ws_endpoint()._ws_check_companies()
            rec._ws_identity()._forget()
            rec.sudo().write({"key": False, "ws_provision_pending": True})
            rec.message_post(
                body=self.env._(
                    "A new key was asked for. The device works again in real time "
                    "after it sends its key and a person approves it."
                )
            )
        return True

    # ------------------------------------------------------------------
    # Odoo -> device
    # ------------------------------------------------------------------
    @api.model
    def _ws_channel_name(self, serial, last):
        """The only place that knows how the channel of a device is named."""
        return "%s#%s#%s" % (self._ws_channel_prefix(), serial, last)

    def _ws_channel(self):
        """The channel only this device can name."""
        return self._ws_channel_name(
            self.sudo().serial, self._ws_identity().channel_key
        )

    def _ws_is_set_up(self):
        """Whether the device has what a real-time connection needs."""
        return bool(self.sudo().ws_enabled and self._ws_identity().device_secret)

    def _ws_send(self, mtype, payload):
        """Send ``payload`` to the device, signed. False when it has no live
        connection: nothing left Odoo. Elevated rights only for the keys: they
        are closed to whoever started the work, and never in the message."""
        identity = self._ws_identity()
        if not (self.sudo().ws_enabled and identity.session_key):
            return False
        self.env["bus.bus"]._sendone(
            self._ws_channel(), mtype, identity._sign(mtype, payload)
        )
        return True

    @api.model
    def _ws_send_public(self, serial, label, mtype, payload):
        """To the channel anybody may listen on: a refusal or a request for a
        hello, never anything about the device or its work."""
        self.env["bus.bus"]._sendone(
            self._ws_channel_name(serial, label), mtype, payload
        )

    # ------------------------------------------------------------------
    # Device -> Odoo
    # ------------------------------------------------------------------
    @api.model
    def _ws_dispatch(self, data):
        """Entry point of every message of a device. The connection itself is
        anonymous: who speaks is known only from the signature."""
        if not isinstance(data, dict):
            return
        serial, label, mtype = data.get("s"), data.get("k"), data.get("t")
        if not (
            serial_can_be_looked_up(serial)
            and isinstance(label, str)
            and _LABEL_RE.fullmatch(label)
            and isinstance(mtype, str)
        ):
            # The names only: what they hold may be a key.
            _logger.info(
                "WS: malformed frame with %s", [name[:20] for name in list(data)[:20]]
            )
            return
        version = data.get("v")
        if type(version) is not int or version != WS_PROTO_VERSION:
            if mtype == "hello":
                self._ws_refuse_version(data)
            else:
                _logger.debug("WS: %r from %s of another version", mtype, serial)
            return
        device = self._ws_find_device(serial)
        if not device:
            refusal = self._ws_meet_unknown(data) if mtype == "hello" else None
            if refusal:
                self._ws_refuse_hello(data, refusal)
            elif mtype != "hello":
                _logger.debug("WS: %r from %s, which has no record", mtype, serial)
            return
        refusal = device._ws_frame_refusal(data)
        if refusal is None:
            if not device.active:
                # This branch does not serve the device; the other one may,
                # and a refusal from here would send it away from there.
                return
            device._ws_touch()
            if mtype == "hello":
                # Before the handler and outside its savepoint: whatever goes
                # wrong there, the device has its answer and can work.
                device._ws_accept_hello(data)
            device._ws_run_handler(data)
            # A handler that fails is rolled back, and the rollback empties the
            # cursor's cache: without its verdict the other branch would check
            # the frame again and take it for a repeated one.
            device._ws_keep_verdict(data, None)
        elif mtype == "hello":
            self._ws_refuse_hello(data, refusal)
        elif refusal is REFUSED_AUTH and device._ws_may_ask_for_hello():
            self._ws_send_public(serial, label, SYNC, {"pending_cmds": 0})

    @api.model
    def _ws_refuse_version(self, data):
        """Tell a device which version this server speaks. It works over HTTP
        until its firmware and the server speak the same one."""
        serial = data["s"]
        if not _SERIAL_RE.fullmatch(serial):
            return
        _logger.info(
            "WS: hello of %s refused - it speaks version %.20r of the protocol, "
            "this server speaks %s. Update the firmware of the device or Odoo.",
            serial,
            data.get("v"),
            WS_PROTO_VERSION,
        )
        self._ws_send_public(
            serial,
            data["k"],
            HELLO_ACK,
            {"ok": False, "err": "proto", "proto": WS_PROTO_VERSION},
        )
        device = self._ws_find_device(serial)
        # Nobody signs a hello of another version. While the device is online it
        # is a stranger's, or the device says it again when it is not.
        if (
            device
            and not device.ws_online
            and any(device._ws_endpoint()._ws_hosts_in_use())
        ):
            device._ws_note_other_version()

    @api.model
    def _ws_find_device(self, serial):
        devices = self.sudo().with_context(active_test=False)
        return devices.search([("serial", "=", serial)], limit=1)

    @api.model
    def _ws_refuse_hello(self, data, refusal):
        """The refusal names the hello it answers. The real device listens on
        the same public channel, and without that number a stranger's hello
        with its serial would send it away."""
        nonce = data.get("nonce")
        self._ws_send_public(
            data["s"],
            data["k"],
            HELLO_ACK,
            {
                "ok": False,
                "proto": WS_PROTO_VERSION,
                "nonce": nonce if signing.valid_nonce(nonce) else None,
                **refusal,
            },
        )

    @api.model
    def _ws_meet_unknown(self, data):
        """A hello from a serial number this branch has no record of. When no
        other branch has one either, write the device down with its key, for a
        person to add. None: say nothing."""
        known = self.env.cr.cache.get(WS_UNKNOWN_KEY)
        if known and known[0] is data:
            return known[1]
        refusal = self._ws_write_down_unknown(data)
        self.env.cr.cache[WS_UNKNOWN_KEY] = (data, refusal)
        return refusal

    @api.model
    def _ws_write_down_unknown(self, data):
        serial = data["s"]
        if not _SERIAL_RE.fullmatch(serial):
            _logger.info("WS: hello from %.20r, not a serial number of ours", serial)
            return None
        Endpoint = self.env["polimex.ws.endpoint"].sudo()
        Identity = self.env["polimex.ws.identity"].sudo()
        endpoint = Endpoint.search([("serial", "=", serial)])
        identity = Identity.search([("endpoint_id", "=", endpoint.id)])
        if endpoint and endpoint.id in Identity._claimed_endpoint_ids():
            # The other branch has it and answers.
            return None
        secret, refusal = self._ws_offered_key(data)
        if refusal:
            return refusal
        address = wsrequest.httprequest.remote_addr if wsrequest else False
        if not identity:
            if not Identity._room_for(address):
                _logger.warning(
                    "WS: device %s from %s was not written down - too many devices "
                    "wait to be added",
                    serial,
                    address,
                )
                return None
            endpoint = endpoint or Endpoint._ws_get_or_create(serial)
            identity = self._ws_new_identity(endpoint)
        elif identity.device_secret:
            # Its record was deleted: what was approved then is over.
            identity._forget()
        identity._offer(secret)
        # The database keeps neither a zero character nor half of a surrogate
        # pair, both valid in JSON; no version has letters outside ASCII.
        hw_version = str(data.get("hw") or "").encode("ascii", "ignore").decode()
        identity.write(
            {
                "last_heard": fields.Datetime.now(),
                "address": address,
                "hw_version": hw_version.replace("\x00", "")[:6],
            }
        )
        return WAITS_FOR_PERSON

    def _ws_may_ask_for_hello(self):
        """Ask only a device without a live connection. Anybody can send a bad
        frame with this serial number; if each made Odoo ask, a stranger could
        keep the real device saying hello instead of working."""
        self.ensure_one()
        return bool(self.active and self.sudo().ws_enabled and not self.ws_online)

    def _ws_frame_refusal(self, data):
        """None for a good frame, otherwise why it is refused. Worked out once
        per frame and connection, see the top of this file."""
        self.ensure_one()
        endpoint_id = self._ws_endpoint().id
        known = self.env.cr.cache.get(WS_VERDICT_KEY)
        if known and known[0] is data and known[1] == endpoint_id:
            return known[2]
        hello = data["t"] == "hello"
        refusal = (self._ws_check_hello if hello else self._ws_check_frame)(data)
        if refusal is REFUSED_AUTH:
            self._ws_auth_failed(data["t"])
        self._ws_keep_verdict(data, refusal)
        return refusal

    def _ws_keep_verdict(self, data, refusal):
        self.env.cr.cache[WS_VERDICT_KEY] = (data, self._ws_endpoint().id, refusal)

    def _ws_check_frame(self, data):
        identity = self._ws_identity()
        if not self.sudo().ws_enabled:
            return SWITCHED_OFF
        fault = identity._take_frame(data) if identity else "it has no key"
        if not fault:
            return None
        self._ws_warn_refused(
            "WS: %r of %s refused - %s", data["t"], self.sudo().serial, fault
        )
        return REFUSED_AUTH

    def _ws_warn_refused(self, text, *args):
        """Anybody can send a bad message: one warning in each window of the count
        of bad messages, which this one is about to open. The others in it are
        logged below a warning, so that a refusal is never silent."""
        again = self.sudo()._ws_auth_fail_window_is_open()
        _logger.log(logging.INFO if again else logging.WARNING, text, *args)

    def _ws_check_hello(self, data):
        nonce, serial = data.get("nonce"), self.sudo().serial
        if not signing.valid_nonce(nonce):
            self._ws_warn_refused("WS: hello of %s refused - no valid nonce", serial)
            return REFUSED_AUTH
        if not any(self._ws_endpoint()._ws_hosts_in_use()):
            _logger.info("WS: hello of %s refused - its record is archived", serial)
            return SWITCHED_OFF
        identity = self._ws_identity()
        if not identity.device_secret:
            return self._ws_take_offered_key(data)
        if not signing.check_hello_auth(
            identity.device_secret, serial, nonce, data.get("auth")
        ):
            self._ws_warn_refused(
                "WS: hello of %s refused - it does not hold the approved key. The "
                "device was reset to factory settings, or something else uses its "
                "serial number. For a reset device ask for a new key on its record.",
                serial,
            )
            self._ws_note_wrong_key()
            return REFUSED_AUTH
        identity._refusal_is_over()
        if not self.sudo().ws_enabled:
            _logger.info("WS: hello of %s refused - its channel is off", serial)
            return SWITCHED_OFF
        if not identity._start_session(nonce):
            self._ws_warn_refused(
                "WS: hello of %s refused - it was sent before", serial
            )
            return REFUSED_AUTH
        return None

    # Why a device is not let in. It calls every few minutes, and only people can
    # help it: they are told once, until it connects again.
    def _ws_is_first_refusal(self, reason):
        identity = self._ws_identity() or self._ws_new_identity(self._ws_endpoint())
        return identity._note_refused(reason)

    def _ws_note_wrong_key(self):
        if not self._ws_is_first_refusal("wrong_key"):
            return
        self._ws_tell_people(
            lambda env: env._(
                "A device with this serial number calls without the approved key "
                "and is not let in. If the device was reset or replaced, ask for a "
                "new key here. Otherwise something else uses its number."
            )
        )

    def _ws_note_other_version(self):
        if not self._ws_is_first_refusal("other_version"):
            return
        self._ws_tell_people(
            lambda env: env._(
                "The firmware of the device does not match this Odoo, so it is not "
                "let in. Update the firmware of the device. If it is already the "
                "newest one, the administrator of the server has to update Odoo."
            )
        )

    def _ws_note_open_connection(self):
        if not self._ws_is_first_refusal("open_connection"):
            return
        _logger.warning(
            "WS: %s calls over an unprotected connection. If its address starts "
            "with https, Odoo is behind a proxy and needs proxy_mode.",
            self.sudo().serial,
        )
        self._ws_tell_people(
            lambda env: env._(
                "The device calls over an unprotected connection, so its secure key "
                "was not taken. Set an address that starts with https in the device. "
                "If it already does, the administrator of the server has to turn on "
                "the proxy mode of Odoo."
            )
        )

    @api.model
    def _ws_offered_key(self, data):
        """``(key, None)`` for a key the device offers over a connection nobody
        can read, otherwise ``(None, refusal)``. The connection comes first: a
        device must not be asked to send its key in the open."""
        if not self._ws_connection_is_private():
            _logger.info(
                "WS: %s was not asked for its key - it calls over an unprotected "
                "connection. Connect it over https; if it is, Odoo is behind a "
                "proxy and needs proxy_mode. For a closed network set %s.",
                data["s"],
                WS_TRUSTED_LAN_PARAM,
            )
            return None, NOT_PRIVATE
        offer = data.get("enroll")
        secret = offer.get("secret") if isinstance(offer, dict) else None
        if not signing.valid_key(secret):
            return None, SEND_YOUR_KEY
        return secret, None

    @api.model
    def _ws_new_identity(self, endpoint):
        """Two first hellos of one device may come at once. The later one
        cannot see the record of the first; Odoo then serves it again."""
        try:
            with self.env.cr.savepoint():
                identity = self.env["polimex.ws.identity"].sudo()
                return identity.create({"endpoint_id": endpoint.id})
        except UniqueViolation as exc:
            raise ConcurrencyError("the device just got its key record") from exc

    def _ws_take_offered_key(self, data):
        """A device without an approved key: keep the one it sends for a person
        to approve. No key is ever accepted without one."""
        secret, refusal = self._ws_offered_key(data)
        if refusal is NOT_PRIVATE:
            self._ws_note_open_connection()
            return refusal
        self._ws_identity()._refusal_is_over()
        if refusal:
            return refusal
        identity = self._ws_identity() or self._ws_new_identity(self._ws_endpoint())
        if identity._offer(secret):
            _logger.info("WS: a key of %s waits for approval", self.sudo().serial)
            self._ws_tell_people(
                lambda env: env._(
                    "The device sent its secure key. It works after a person "
                    "approves it here."
                )
            )
        return WAITS_FOR_PERSON

    @api.model
    def _ws_connection_is_private(self):
        """By the request itself, not by what the device says. Behind a proxy
        Odoo knows the scheme only with ``proxy_mode``."""
        if wsrequest and wsrequest.httprequest.scheme == "https":
            return True
        params = self.env["ir.config_parameter"].sudo()
        return str2bool(params.get_param(WS_TRUSTED_LAN_PARAM, "False"), False)

    # ------------------------------------------------------------------
    # Answer to a hello
    # ------------------------------------------------------------------
    def _ws_accept_hello(self, data):
        """The answer goes out FIRST: until the device has it, it has no key
        and cannot check anything the branch sends after it. The device then
        does not repeat what it said, so that is kept here and not with the work
        of the branch, which may fail and be taken back."""
        self._ws_send(
            HELLO_ACK,
            {
                **self._ws_hello_ack(data),
                "snonce": self._ws_identity().server_nonce,
            },
        )
        self._ws_shielded(self._ws_record_hello, data, self._ws_text_not_processed)
