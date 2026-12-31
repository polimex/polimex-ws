# Polimex Holding Ltd. - https://polimex.co
"""Protocol version 4 of the device channel, beside version 3.

What is different from version 3:

* every device has a secret of its own, and a person approves it once;
* each connection has its own key, worked out on both sides - it is never sent
  (``lib/proto4.py`` says why);
* every frame, in both directions, is signed with that key and numbered;
* a device with an approved secret is no longer heard on version 3, or the new
  protection could be walked around with the old one.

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

from ..lib import proto4
from .ws_mixin import (
    HELLO_ACK,
    SYNC,
    WS_PROTO_4,
    key_can_name_a_channel,
    serial_can_be_looked_up,
)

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

_LABEL_RE = re.compile(r"[0-9A-Fa-f]{4}")
# A serial number as the firmware holds it (FlashConfig.h, convertor[7]).
_SERIAL_RE = re.compile(r"[0-9A-Za-z]{1,6}")


def is_proto4(data):
    return type(data.get("v")) is int and data["v"] == WS_PROTO_4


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
        if identity.device_secret and sum(map(len, self._ws_hosts())) == 1:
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
        look at their own. In the language of its company - what arrives over
        the connection has none. ``text`` gives the note for an environment."""
        for hosts in self._ws_hosts():
            for rec in hosts.filtered("active"):
                company = rec.company_id if "company_id" in rec._fields else None
                lang = company.partner_id.lang if company else None
                rec = rec.with_context(lang=lang)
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
        self.check_access("write")
        for rec in self:
            rec._ws_endpoint()._ws_check_companies()
            rec._ws_identity()._forget()
        return super().action_ws_rekey()

    # ------------------------------------------------------------------
    # Odoo -> device
    # ------------------------------------------------------------------
    def _ws_channel(self):
        identity = self._ws_identity()
        if not identity.device_secret:
            return super()._ws_channel()
        return self._ws_channel_name(self.sudo().serial, identity.channel_key)

    def _ws_is_set_up(self):
        if self._ws_identity().device_secret:
            return self.sudo().ws_enabled
        return super()._ws_is_set_up()

    def _ws_send(self, mtype, payload):
        identity = self._ws_identity()
        if not identity.device_secret:
            return super()._ws_send(mtype, payload)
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
        if not isinstance(data, dict):
            return None
        if not serial_can_be_looked_up(data.get("s")):
            _logger.debug("WS: a serial number with letters no device has")
            return None
        if self._ws_refuse_impossible_key(data):
            return None
        if is_proto4(data):
            return self._ws_dispatch_proto4(data)
        device = self._ws_find_device(data.get("s"))
        if device and device._ws_identity().device_secret:
            # Said once per connection, not on every heartbeat.
            if data.get("t") == "hello" and data.get("k"):
                device._ws_warn_refused(
                    "WS: %s has an approved secure key but speaks the old protocol "
                    "(version %r) - refused. If its firmware was taken back to an "
                    "older one on purpose, ask for a new key on its record.",
                    device.sudo().serial,
                    data.get("v"),
                )
                device._ws_note_wrong_key()
                self._ws_auth_failed(device, data["t"])
                self._ws_nack_hello(data["s"], data["k"], device)
            return None
        return super()._ws_dispatch(data)

    @api.model
    def _ws_refuse_impossible_key(self, data):
        """True for a message with a key no device has, which cannot stand in
        the name of a channel. Asked here, before either protocol: every refusal
        further on may be sent to a channel named after that key. Not answered,
        but counted as any other wrong key."""
        key = data.get("k")
        if key_can_name_a_channel(key):
            return False
        device = self._ws_find_device(data.get("s"))
        if device:
            device._ws_warn_refused(
                "WS: message of %s refused - no key is like the one it came with "
                "(%s characters)",
                device.sudo().serial,
                len(str(key)),
            )
        self._ws_auth_failed(device, data.get("t"))
        return True

    @api.model
    def _ws_find_device(self, serial):
        if not serial:
            return self.browse()
        devices = self.sudo().with_context(active_test=False)
        return devices.search([("serial", "=", str(serial))], limit=1)

    @api.model
    def _ws_dispatch_proto4(self, data):
        serial, label, mtype = data.get("s"), data.get("k"), data.get("t")
        if not (
            isinstance(serial, str)
            and isinstance(label, str)
            and _LABEL_RE.fullmatch(label)
            and isinstance(mtype, str)
        ):
            _logger.debug("WS: malformed version 4 frame")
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
                "proto": WS_PROTO_4,
                "nonce": nonce if proto4.valid_nonce(nonce) else None,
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
        check = (
            self._ws_check_hello_proto4
            if data["t"] == "hello"
            else self._ws_check_frame
        )
        refusal = check(data)
        if refusal is REFUSED_AUTH:
            self._ws_auth_failed(self, data["t"])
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

    def _ws_check_hello_proto4(self, data):
        nonce, serial = data.get("nonce"), self.sudo().serial
        if not proto4.valid_nonce(nonce):
            self._ws_warn_refused("WS: hello of %s refused - no valid nonce", serial)
            return REFUSED_AUTH
        if not any(True in hosts.mapped("active") for hosts in self._ws_hosts()):
            _logger.info("WS: hello of %s refused - its record is archived", serial)
            return SWITCHED_OFF
        identity = self._ws_identity()
        if not identity.device_secret:
            return self._ws_take_offered_key(data)
        if not proto4.check_hello_auth(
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
        if not self.sudo().ws_enabled:
            _logger.info("WS: hello of %s refused - its channel is off", serial)
            return SWITCHED_OFF
        if not identity._start_session(nonce):
            self._ws_warn_refused(
                "WS: hello of %s refused - it was sent before", serial
            )
            return REFUSED_AUTH
        return None

    def _ws_hosts(self):
        return self._ws_endpoint()._ws_hosts()

    def _ws_note_wrong_key(self):
        """Tell the people once, until the device connects again: it calls
        every few minutes, and only they can help it."""
        identity = self._ws_identity()
        identity._note_refused()
        if identity.wrong_key_since:
            return
        identity.wrong_key_since = fields.Datetime.now()
        self._ws_tell_people(
            lambda env: env._(
                "A device with this serial number calls without the approved key "
                "and is not let in. If the device was reset, replaced or taken back "
                "to older firmware, ask for a new key here. Otherwise something "
                "else uses its number."
            )
        )

    def _ws_note_open_connection(self):
        """Tell the people once that the device cannot give its key: only they
        can change the address it calls."""
        identity = self._ws_identity() or self._ws_new_identity(self._ws_endpoint())
        identity._note_refused()
        if identity.open_connection_since:
            return
        identity.open_connection_since = fields.Datetime.now()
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
        if not proto4.valid_key(secret):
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
        self._ws_identity().open_connection_since = False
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
        and cannot check anything the branch sends after it."""
        self._ws_send(
            HELLO_ACK,
            {
                **self._ws_hello_ack(WS_PROTO_4, data),
                "snonce": self._ws_identity().server_nonce,
            },
        )

    def _ws_on_hello(self, data):
        if not is_proto4(data):
            return super()._ws_on_hello(data)
        self.ensure_one()
        self._ws_record_hello(data)
        self.sudo()._ws_after_hello()
        return None
