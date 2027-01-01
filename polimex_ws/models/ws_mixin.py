# Polimex Holding Ltd. - https://polimex.co
"""Shared secure-websocket transport + auth mixin (``polimex.ws.mixin``).

The transport-generic half of the device real-time channel: the anonymous
``/websocket`` ingress dispatch, the secure hello (firmware HMAC over ``s|k|n``
with a build-wide ``FW_SECRET`` + strictly-monotonic anti-replay counter + TOFU
key adoption), the per-frame constant-time key auth, presence, the channel
lifecycle and the single bus-publish helper.

Both host models mix this in and keep their own domain layer:

* ``hr.rfid.webstack`` (Access Control) - controllers, command delivery, event
  batches, HTTP provisioning.
* ``polimex.iot.gateway`` (IoT) - the frame-aware tunnel to serial devices.

The wire contract (SSOT) is ``docs/odoo-bus/ODOO_BUS_PROTOCOL_SPEC.md`` in the
iCON1XX firmware repo (proto 3, owner 2026-07-14). The per-branch differences
(channel prefix, key casing, handler map, hello capture, system-event sink,
disable semantics) are expressed as small overridable hooks - see the
``# --- hooks ---`` section; everything else is byte-behaviour-identical to the
two copies this mixin replaces.
"""

import hashlib
import hmac
import logging
from datetime import timedelta

from odoo import api, fields, models
from odoo.exceptions import AccessError, ConcurrencyError
from odoo.service.model import PG_CONCURRENCY_EXCEPTIONS_TO_RETRY
from odoo.tools import consteq

from ..lib import proto4

_logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Wire-contract constants (proto 3; SPEC §6.1). Values are UNCHANGED from the
# two branches this mixin unifies - do not tune them here without a wire review.
# ---------------------------------------------------------------------------
WS_PROTO_VERSION = 3
WS_PROTO_SUPPORTED = (3,)
# The newest version of this server (ws_proto4.py); named to a device that
# speaks one it does not know. Never 3: a device that knows version 4 takes
# "3" for an older server and goes back to the old protocol, and a stranger
# can call for this answer with nothing but the serial number and short key.
WS_PROTO_4 = 4

# HMAC secret shared with the firmware build (out-of-band; NOT in any spec).
# FW_SECRET is a build-time global #define - ONE shared value for every device
# (FW answer Q5, 2026-07-16). The canonical parameter lives in this neutral
# module; the two legacy per-app names are read as a documented fallback so an
# existing single-app install keeps working and a co-installed system configures
# the secret only once. This is a DATA-level lookup (get_param returns None when
# a row is absent), NOT a module dependency.
WS_FW_SECRET_PARAM = "polimex_ws.ws_fw_secret"
WS_FW_SECRET_PARAM_FALLBACKS = (
    "polimex_iot.ws_fw_secret",
    "hr_rfid.ws_fw_secret",
)

# Heartbeat interval advertised in hello_ack (SPEC §6.1); tunable per install.
# Same canonical-then-fallback lookup as the secret so a pre-set legacy param is
# honoured after the extraction.
WS_HB_INTERVAL_DEFAULT_S = 60
WS_HB_INTERVAL_PARAM = "polimex_ws.ws_hb_interval"
WS_HB_INTERVAL_PARAM_FALLBACKS = (
    "polimex_iot.ws_hb_interval",
    "hr_rfid.ws_hb_interval",
)

# hello_ack settings advertised to the device (SPEC §6.1).
WS_ACK_TIMEOUT_S = 10
WS_RL = {"rate": 5, "burst": 8}

# Anti-flood on invalid tokens (SPEC §9.2): after this many failures within the
# window, ONE operator notification is raised.
WS_AUTH_FAIL_THRESHOLD = 5
WS_AUTH_FAIL_WINDOW_S = 60
# The longest key a message may come with. A real one has 4 characters; the
# refusal is sent on a channel named after the key as it came, and a database
# notification takes 8000 bytes (`_ws_refuse_impossible_key`).
WS_CLAIMED_KEY_MAX = 64

# Transaction-scoped dedup of the per-frame secure-hello validation. On a
# co-installed system (AC + IoT) BOTH ir.websocket ingress overrides claim the
# SAME wire hello (hr_rfid by event_name, polimex_iot by the ``ch`` list) and
# both host models dispatch it against ONE shared endpoint whose delegated
# ``ws_last_n`` watermark the FIRST branch's validation advances - so a naive
# re-validation by the SECOND branch false-rejects (n <= last) and auth-nacks a
# valid hello; the device, subscribed to both prefixes, receives ok + nack and
# parks to HTTP (live 463636 bench bug, 2026-07-24). The verdict of a frame's
# crypto validation therefore lives under this key in ``cr.precommit.data``
# (server-side transaction scratch - NEVER derived from the wire dict: a device
# able to pre-set a marker would skip the HMAC entirely), holding a set of
# ``(endpoint_id, n, auth)`` tuples so a marker can never match a different
# frame. "Validate once, handle N times."
WS_HELLO_VALIDATED_KEY = "polimex_ws.hello_validated"

# ---------------------------------------------------------------------------
# FW-pinned wire TYPE literals. INV-1 (FW answer Q2, PERMANENT): the FW
# down_type() map (esp32 modules/OdooWs) knows ONLY the hr_rfid.* type literals
# and DROPS + watermarks any unknown type, so a renamed alias silently reproduces
# the burned "stuck at tn_open" symptom with no error anywhere. Channel = routing
# (per-branch prefix); type = the hr_rfid.* literal, UNCHANGED. These are WIRE
# CONSTANTS, not a code dependency on the AC app.
# ---------------------------------------------------------------------------
HELLO_ACK = "hr_rfid.hello_ack"
BYE = "hr_rfid.bye"
# SPEC §6.7: the firmware answers a sync with a fresh hello on the open socket
# (esp32 modules/OdooWs OdooWsService.cpp on_sync, debounced 5 s; payload
# parsed by OdooWsProto.h parse_sync - only the optional pending_cmds).
SYNC = "hr_rfid.sync"
TN_OPEN = "hr_rfid.tn_open"
TN_TX = "hr_rfid.tn_tx"
TN_CLOSE = "hr_rfid.tn_close"
TN_ACK = "hr_rfid.tn_ack"


def serial_can_be_looked_up(serial):
    """Whether the database can be asked about a serial number that came from
    the network. It fails on a zero character and on half of a surrogate pair
    (both valid in JSON), and no device has a number with other letters than
    those of ASCII."""
    text = str(serial)
    return "\x00" not in text and text.isascii()


def key_can_name_a_channel(key):
    """Whether a key that came from the network may stand in the name of a
    channel. The name goes to every Odoo process on the database server, of
    every database: one that cannot read it (orjson refuses half of a surrogate
    pair, the reader of a server without orjson lets it in) stops handing out
    notifications for 50 seconds (`ImDispatch.run` in bus)."""
    text = str(key)
    return len(text) <= WS_CLAIMED_KEY_MAX and text.isascii()


def same_credential(expected, received):
    """Whether a key or a hexadecimal signature that came from the network is
    ``expected``, in letters of either case; compared in constant time.

    Never raises for what was received: `consteq` refuses to work on letters
    outside ASCII, and the frame is checked outside the place that keeps a bad
    message from closing the socket (`_ws_run_handler`). Such a text is no
    credential of ours - asked before the case is changed, because the upper
    case of some of those letters is a plain one."""
    return (
        expected.isascii()
        and received.isascii()
        and consteq(expected.upper(), received.upper())
    )


class PolimexWsMixin(models.AbstractModel):
    _name = "polimex.ws.mixin"
    _description = "Polimex Secure WebSocket Transport (shared base)"

    # ------------------------------------------------------------------
    # Presence
    # ------------------------------------------------------------------
    @api.model
    def _ws_get_param(self, primary, fallbacks, default):
        """Read a config parameter by the canonical name, then the legacy
        per-app fallbacks, then a static default. One place so the secret and
        the heartbeat interval share the same canonical-then-fallback rule."""
        icp = self.env["ir.config_parameter"].sudo()
        for name in (primary,) + tuple(fallbacks):
            value = icp.get_param(name)
            if value:
                return value
        return default

    @api.model
    def _ws_hb_interval(self):
        """Heartbeat interval (seconds) advertised to devices (SPEC §6.1)."""
        param = self._ws_get_param(
            WS_HB_INTERVAL_PARAM,
            WS_HB_INTERVAL_PARAM_FALLBACKS,
            WS_HB_INTERVAL_DEFAULT_S,
        )
        try:
            return max(10, int(param))
        except (TypeError, ValueError):
            return WS_HB_INTERVAL_DEFAULT_S

    def _ws_online_threshold(self):
        """Online if seen within 2 heartbeat intervals (timestamp-based
        presence, no connection tracking)."""
        return fields.Datetime.now() - timedelta(seconds=2 * self._ws_hb_interval())

    @api.depends("ws_enabled", "ws_last_seen")
    def _compute_ws_online(self):
        threshold = self._ws_online_threshold()
        for rec in self:
            rec.ws_online = bool(
                rec.ws_enabled and rec.ws_last_seen and rec.ws_last_seen >= threshold
            )

    def _search_ws_online(self, operator, value):
        if operator not in ("=", "!=") or not isinstance(value, bool):
            return NotImplemented
        online = (operator == "=") == value
        threshold = self._ws_online_threshold()
        if online:
            return ["&", ("ws_enabled", "=", True), ("ws_last_seen", ">=", threshold)]
        return [
            "|",
            ("ws_enabled", "=", False),
            "|",
            ("ws_last_seen", "=", False),
            ("ws_last_seen", "<", threshold),
        ]

    def _ws_touch(self):
        """Record upstream activity (any device message updates presence)."""
        self.sudo().write({"ws_last_seen": fields.Datetime.now()})

    # ------------------------------------------------------------------
    # Shared-endpoint delegation (host models only). A host (webstack /
    # gateway) delegates its credential + presence to ONE polimex.ws.endpoint
    # per serial, so a device that is both an AC webstack and an IoT gateway
    # shares ONE key (the double-key fix). The endpoint model has no
    # ``endpoint_id`` field, so these overrides are inert on it.
    # ------------------------------------------------------------------
    @api.model_create_multi
    def create(self, vals_list):
        if "endpoint_id" in self._fields:
            Endpoint = self.env["polimex.ws.endpoint"].sudo()
            # Delegated writable fields (key, ws_enabled, ...) minus serial (the
            # host keeps its own) and the computed/magic ones. When we pre-set
            # endpoint_id, Odoo no longer auto-writes these delegated values from
            # the host vals (it only does that when IT auto-creates the delegate),
            # so we move them onto the shared endpoint ourselves.
            deleg = {
                name
                for name, f in Endpoint._fields.items()
                if getattr(f, "store", False)
                and not f.compute
                and not f.related
                and name
                not in (
                    "id",
                    "serial",
                    "display_name",
                    "create_uid",
                    "create_date",
                    "write_uid",
                    "write_date",
                    "__last_update",
                )
            }
            for vals in vals_list:
                if vals.get("endpoint_id"):
                    self._ws_refuse_chosen_endpoint()
                    continue
                serial = vals.get("serial")
                if not serial:
                    # No serial yet (rare manual create) -> _inherits will
                    # auto-create a fresh, private endpoint for this host.
                    continue
                endpoint = Endpoint._ws_get_or_create(str(serial))
                endpoint._ws_check_companies()
                ep_vals = {k: vals.pop(k) for k in list(vals) if k in deleg}
                if ep_vals:
                    endpoint.write(ep_vals)
                vals["endpoint_id"] = endpoint.id
        return super().create(vals_list)

    def _ws_refuse_chosen_endpoint(self):
        """The connection follows the serial number. Chosen by hand it would
        join the record to somebody else's device."""
        if not self.env.su:
            raise AccessError(
                self.env._("The connection of a device follows its serial number.")
            )

    def write(self, vals):
        if "endpoint_id" in self._fields and "endpoint_id" in vals:
            self._ws_refuse_chosen_endpoint()
        res = super().write(vals)
        # Serial assigned/changed after create (e.g. discovery fills it in on a
        # placeholder record): dedup onto the shared endpoint for that serial.
        # Rare (serial is readonly + the real flows create WITH a serial), so
        # this only repoints; the orphaned serial-less placeholder endpoint
        # stays behind, harmless: nothing deletes it.
        if "endpoint_id" in self._fields and vals.get("serial"):
            Endpoint = self.env["polimex.ws.endpoint"].sudo()
            for rec in self:
                if not rec.serial:
                    continue
                shared = Endpoint._ws_get_or_create(str(rec.serial))
                if rec.endpoint_id.id != shared.id:
                    shared._ws_check_companies()
                    rec.sudo().endpoint_id = shared.id
                    rec._ws_drop_old_approval()
        return res

    # ------------------------------------------------------------------
    # Channel lifecycle
    # ------------------------------------------------------------------
    def action_ws_enable(self):
        """Enable the real-time channel. proto 3 has no server-issued token: the
        channel credential is the device ``key`` it already holds. A device with
        no key yet adopts it on the first authenticated hello (TOFU,
        :meth:`_ws_check_hello`)."""
        self.check_access("write")
        for rec in self:
            rec.sudo().write({"ws_enabled": True, "ws_provision_pending": True})
            rec.message_post(body=self.env._("Real-time channel enabled."))
        return True

    def action_ws_disable(self):
        """Disable the real-time channel. The branch decides whether to also
        signal a connected device (AC sends a ``bye`` + kicks the socket so it
        parks on HTTP; IoT flips local state only, because on a co-installed
        system the socket is shared with the AC channel - Q3, FW 2026-07-16)."""
        self.check_access("write")
        for rec in self:
            rec._ws_before_disable()
            rec.sudo().write({"ws_enabled": False, "ws_provision_pending": True})
            rec.message_post(body=self.env._("Real-time channel disabled."))
        self._ws_after_disable()
        return True

    def action_ws_rekey(self):
        """Re-key by TOFU (SPEC §6.6): clear the stored key; the next
        authenticated hello presents the device's current ``k``, which Odoo
        adopts (:meth:`_ws_check_hello`). No server-issued token to rotate."""
        for rec in self:
            rec.sudo().write({"key": False, "ws_provision_pending": True})
            rec.message_post(
                body=self.env._(
                    "Real-time channel re-key armed: the next device check-in "
                    "sets the new key."
                )
            )
        return True

    # ------------------------------------------------------------------
    # Publish helper - the ONLY place that knows the channel name
    # ------------------------------------------------------------------
    def _ws_channel(self):
        """The device's bus channel: ``<prefix>#<serial>#<key>`` (proto 3).

        ``prefix`` and the key formatting are branch hooks; the shape is fixed
        so the naming lives in exactly ONE place per install.
        """
        self.ensure_one()
        rec = self.sudo()
        return self._ws_channel_name(rec.serial, self._ws_channel_key())

    @api.model
    def _ws_channel_name(self, serial, last):
        return "%s#%s#%s" % (self._ws_channel_prefix(), serial, last)

    def _ws_is_set_up(self):
        """Whether the device has what a real-time connection needs."""
        self.ensure_one()
        rec = self.sudo()
        return bool(rec.ws_enabled and rec.key)

    def _ws_send(self, mtype, payload):
        """Publish ``mtype``/``payload`` on this device's bus channel.

        Returns True when a publish happened. sudo() is deliberate and narrow:
        reading the group-protected key to build the channel name is a system
        operation on behalf of whatever flow produced the message; the payload
        itself never contains the key. No key -> silent no-op.
        """
        self.ensure_one()
        if not self._ws_is_set_up():
            return False
        # bus.bus._sendone defers the row insert to a precommit callback that
        # always runs sudo().create(); no create right is needed here.
        self.env["bus.bus"]._sendone(self._ws_channel(), mtype, payload)
        return True

    # ------------------------------------------------------------------
    # Inbound dispatch (device -> Odoo over the websocket)
    # ------------------------------------------------------------------
    @api.model
    def _ws_dispatch(self, data):
        """Entry point for device websocket messages (SPEC §4.1).

        Called by the ``ir.websocket`` ingress for every frame routed to this
        branch. The connection is anonymous (public user); every message carries
        the channel token and is re-authenticated with a constant-time compare -
        the token IS the device identity.
        """
        if not isinstance(data, dict):
            return
        serial, k, mtype = data.get("s"), data.get("k"), data.get("t")
        if not (serial and k and isinstance(mtype, str)):
            # The names only: the frame may hold the key of the device.
            _logger.debug("WS: malformed frame (missing s/k/t): %s", list(data))
            return
        device = (
            self.sudo()
            .with_context(active_test=False)
            .search([("serial", "=", str(serial))], limit=1)
        )
        # proto 3 auth: the channel credential is the device `key` (`k`). Every
        # frame must key-match the stored key, EXCEPT a hello from a keyless
        # device (never-contacted or re-keyed) - a TOFU candidate whose key is
        # adopted inside _ws_check_hello, but ONLY after the firmware HMAC over
        # s|k|n verifies (so a network peer cannot seed a key without FW_SECRET).
        key_ok = device and device.key and same_credential(device.key, str(k))
        tofu_hello = bool(mtype == "hello" and device and not device.key)
        # G1 heal: a device whose STORED key is the insecure '0000' placeholder
        # may send a hello even with a DIFFERENT key - the secure hello then
        # either re-keys it (firmware healed 0000 -> MAC key; HMAC-gated inside
        # _ws_check_hello) or keeps it 0000. A REAL stored key is never
        # overridable this way (a key mismatch on a provisioned device stays
        # refused). This lets the firmware auto-heal land with no per-device step.
        heal_hello = bool(
            mtype == "hello" and device and str(device.key or "") == "0000"
        )
        if not device or not (key_ok or tofu_hello or heal_hello):
            self._ws_auth_failed(device, mtype)
            if mtype == "hello":
                self._ws_nack_hello(serial, k, device)
            else:
                self._ws_ask_for_hello(serial, k, device)
            return
        if not device.active or not device.ws_enabled:
            # The key is right; the device is only switched off here (an
            # archived module, a channel nobody turned on). It is refused, but
            # it is not a wrong key: counted as one, every heartbeat of a
            # module that is merely off ran up the count and ended in a
            # "wrong key" warning about a key that was right.
            _logger.debug(
                "WS: frame (type %r) for switched-off device %s", mtype, serial
            )
            if mtype == "hello":
                self._ws_nack_hello(serial, k, device)
            return
        # A KEY-MATCHED frame is already authenticated -> stamp presence now (this
        # covers non-hello frames + a proto-mismatch or replayed hello from a
        # known device). A hello that only passed the gate via tofu/heal is
        # UNVERIFIED until _ws_check_hello, so it must NOT touch presence yet - an
        # unproven key (incl. a heal_hello whose HMAC fails) would otherwise stamp
        # a device it never authenticated (SPEC §9.2: auth failure = no presence).
        if key_ok:
            device._ws_touch()
        proto = data.get("v")
        if proto not in WS_PROTO_SUPPORTED:
            # Unsupported protocol: answer only a hello (SPEC §9.2), drop
            # anything else silently.
            if mtype == "hello":
                device._ws_send(
                    HELLO_ACK, {"ok": False, "err": "proto", "proto": WS_PROTO_4}
                )
            return
        if mtype == "hello" and not device._ws_check_hello(data):
            # The secure-hello identity (firmware HMAC + counter, + key adoption
            # on TOFU / 0000 heal) did not hold - same refusal shape as a bad key.
            self._ws_auth_failed(device, mtype)
            self._ws_nack_hello(serial, k, device)
            return
        if not key_ok:
            # a tofu/heal hello whose secure identity just held -> stamp presence.
            device._ws_touch()
        if not device._ws_run_handler(data):
            return
        if mtype == "hello" and self._ws_fw_secret():
            # Re-arm the per-frame validation marker for the SIBLING branch of
            # a co-installed system: the handler savepoint above just wiped
            # precommit.data (exit flush runs the queued bus precommit
            # callback; a rollback runs cr.clear()). Reaching this point means
            # the hello VALIDATED; gated on the secret so an unverified
            # no-secret hello never mints a marker (whose short-circuit path
            # would advance the watermark from an unproven n).
            device._ws_hello_mark_validated(data)

    def _ws_run_handler(self, data):
        """Hand an accepted frame to its handler. False when there is none for
        this type of message."""
        self.ensure_one()
        mtype = data.get("t")
        handler = self._ws_handlers().get(mtype)
        if handler is None:
            _logger.debug("WS: unknown message type %r from %s", mtype, self.serial)
            return False
        self._ws_shielded(handler, data, "Real-time message could not be processed")
        return True

    def _ws_shielded(self, work, data, failure):
        """What ``work(data)`` brings back; None when it fails, and then nothing
        it did stays and the device has the note ``failure``."""
        self.ensure_one()
        mtype = data.get("t")
        # Isolate the transport from malformed device input. A parse error in a
        # handler must NOT escape to the bus frame loop: there it would close the
        # socket with 1011 SERVER_ERROR and log a full traceback, letting a
        # device with a valid token churn connections and flood the ERROR log.
        # Roll the partial work back in a savepoint, log a warning, note it.
        # SPEC §9.2.
        # What the transport itself has written (the presence stamp) goes to
        # the database first: a savepoint sends the pending writes as it
        # begins, and inside the "try" a failure of THOSE would be taken for
        # a message the device got wrong.
        self.env.cr.flush()
        try:
            with self.env.cr.savepoint():
                return work(data)
        except (*PG_CONCURRENCY_EXCEPTIONS_TO_RETRY, ConcurrencyError):
            # Not the device's doing: another transaction wrote the same row
            # at the same moment (the module's HTTP heartbeat stamps the row
            # this message stamps too). Odoo replays the whole message
            # (odoo/service/model.py, retrying), and only if the clash reaches
            # it. Caught here, the transaction stays aborted, the note below
            # fails in it and the socket is closed on a message that was fine.
            raise
        except Exception:
            _logger.warning(
                "WS: %r from device %s: %s", mtype, self.serial, failure, exc_info=True
            )
            self._ws_report_sys_ev(self, failure, {"t": mtype})
        return None

    def _ws_fw_secret(self):
        """The build-wide FW_SECRET (canonical param, then legacy fallbacks)."""
        return self._ws_get_param(
            WS_FW_SECRET_PARAM, WS_FW_SECRET_PARAM_FALLBACKS, False
        )

    def _ws_hello_frame_id(self, data):
        """Identity of a hello wire frame for the transaction-scoped validation
        dedup (WS_HELLO_VALIDATED_KEY): ``(shared endpoint id, n, auth)``. The
        endpoint id is SERVER-resolved (never the wire serial - and never the
        host record id: the two hosts of one serial have different ids but
        delegate the watermark to ONE endpoint); n + auth bind the marker to
        the exact signed frame so it can never match a different one. Returns
        None when the frame has no parseable counter (nothing to dedup - the
        malformed-counter guard rejects such a frame)."""
        self.ensure_one()
        rec = self.sudo()
        endpoint_id = rec.endpoint_id.id if "endpoint_id" in rec._fields else rec.id
        try:
            n = int(data.get("n"))
        except (TypeError, ValueError, OverflowError):
            return None
        return (endpoint_id, n, str(data.get("auth") or "").lower())

    def _ws_hello_mark_validated(self, data):
        """Record this frame's successful secure validation for the rest of
        the transaction (see WS_HELLO_VALIDATED_KEY). Called on the genuine
        success path of :meth:`_ws_check_hello` AND re-armed by the dispatcher
        after the handler savepoint: the savepoint's exit flush runs queued
        precommit callbacks (``bus._sendone`` defers the ack row insert to
        one) and ``Callbacks.run()``/``clear()`` wipe ``precommit.data`` with
        them - as does a failed handler's rollback (``cr.clear()``). Without
        the re-arm the sibling branch would false-nack again on exactly those
        paths (odoo/sql_db.py ``_FlushingSavepoint``, tools/misc.py
        ``Callbacks``)."""
        frame_id = self._ws_hello_frame_id(data)
        if frame_id:
            self.env.cr.precommit.data.setdefault(WS_HELLO_VALIDATED_KEY, set()).add(
                frame_id
            )

    def _ws_check_hello(self, data):
        """Secure-hello identity for proto 3 (SPEC §5.1).

        The channel credential ``k`` IS the device key; there is no separate
        token. The hello proves ``auth`` (firmware authenticity:
        ``lowercase_hex(HMAC_SHA256(FW_SECRET, s|k|n))`` over the wire values
        verbatim) and ``n`` (strictly-monotonic anti-replay counter). A keyless
        device that presents an HMAC-verified hello has its ``k`` ADOPTED (TOFU),
        the only way a keyless device comes online - gated by the HMAC, so not a
        network-triggerable key seed. A missing FW_SECRET skips only the HMAC
        with a loud WARNING (resilience over fleet lockout); adoption is then NOT
        performed - a keyless device cannot pass without a proof to trust.
        """
        self.ensure_one()
        rec = self.sudo()
        wire_s = str(data.get("s"))
        wire_k = str(data.get("k"))
        secret = self._ws_fw_secret()
        if not secret:
            _logger.warning(
                "WS: %s is not set - accepting hello from %s WITHOUT the "
                "firmware authenticity check. Set the parameter in "
                "production.",
                WS_FW_SECRET_PARAM,
                rec.serial,
            )
            # No proof to verify a key adoption/heal: pass ONLY when the presented
            # key already MATCHES the stored one (an established device). A keyless
            # TOFU adoption OR a legacy-0000 -> new-key HEAL is a key CHANGE and
            # must NOT proceed without the HMAC (a 0000 device is reachable via
            # heal_hello even with a different key, so bool(rec.key) alone would
            # wrongly accept an unproven re-key).
            return bool(rec.key) and same_credential(str(rec.key), wire_k)
        frame_id = self._ws_hello_frame_id(data)
        if frame_id and frame_id in self.env.cr.precommit.data.get(
            WS_HELLO_VALIDATED_KEY, ()
        ):
            # This exact frame (same endpoint, n AND auth) was already
            # crypto-verified by the OTHER branch of a co-installed system in
            # THIS transaction; the shared watermark already covers its n, so
            # a re-validation would false-reject (n <= last) and nack a valid
            # hello (the 463636 double-branch park bug). Validation is
            # per-FRAME; the per-branch hello handling still runs. Adoption
            # (TOFU/heal) already happened endpoint-level on the first pass.
            # Belt-and-braces: re-assert the watermark idempotently in case a
            # desync path left it behind the marker.
            if rec.ws_last_n < frame_id[1]:
                rec.ws_last_n = frame_id[1]
            return True
        # Every hello REJECTION below is logged LOUDLY (WARNING) with the exact
        # reason + the values needed to diagnose it. A refused hello of a
        # provisioned device is actionable (a secret/key/watermark mismatch, not
        # random network noise - rec is an already-resolved device), and the
        # device retries only on its reprobe cadence, so this does not flood.
        # Rationale (2026-07-22, bench): a silent INFO here sent BOTH sides
        # chasing "the WS closes before hello" for hours while the real cause was
        # an anti-replay reject; the firmware only ever sees a generic
        # "hello_ack auth-fail", so Odoo MUST name the true reason.
        if frame_id is None:
            _logger.warning(
                "WS: hello REJECTED for %s - malformed counter %r "
                "(expected an integer 'n').",
                rec.serial,
                data.get("n"),
            )
            return False
        n = frame_id[1]
        if n <= rec.ws_last_n:
            _logger.warning(
                "WS: hello REJECTED for %s - ANTI-REPLAY: n=%s <= last_seen_n=%s. "
                "The device's counter is at or behind the stored watermark (a "
                "prior/higher n was recorded, or the device rebooted to a lower "
                "counter). NOT an auth failure. To recover on the bench, clear "
                "ws_last_n on this endpoint (re-key or reset it below the "
                "device's n).",
                rec.serial,
                n,
                int(rec.ws_last_n),
            )
            return False
        expected = hmac.new(
            secret.encode(),
            ("%s|%s|%s" % (wire_s, wire_k, n)).encode(),
            hashlib.sha256,
        ).hexdigest()
        auth = data.get("auth")
        if not (auth and same_credential(expected, str(auth))):
            # `k` is a credential: told apart from the stored one, never named.
            _logger.warning(
                "WS: hello REJECTED for %s - AUTH MISMATCH (HMAC over s|k|n did "
                "not verify). Almost always the firmware's ODOO_WS_FW_SECRET "
                "differs from Odoo's (%s), OR the 'k' term differs from the "
                "stored key. s=%s k=(%s characters, %s) n=%s. NOT a "
                "dropped/missing hello.",
                rec.serial,
                WS_FW_SECRET_PARAM,
                wire_s,
                len(wire_k),
                "the stored key"
                if rec.key and same_credential(str(rec.key), wire_k)
                else "not the stored key",
                n,
            )
            return False
        # Adopt / TOFU / HEAL. A device with NO stored key (never provisioned) OR
        # the insecure '0000' placeholder adopts the HMAC-proven NON-zero key it
        # presents - onto the SAME endpoint, preserving the serial mapping + the
        # advancing anti-replay watermark. This is how the firmware G1 auto-heal
        # (0000 -> MAC key) lands with no per-device cloud step: the healed device
        # just presents its new key. NEVER adopt '0000' (owner + FW-Q26/27): a
        # device still presenting '0000' stays unprovisioned (flagged); a keyless
        # device presenting '0000' cannot come online and is refused.
        if not rec.key or str(rec.key) == "0000":
            if not wire_k or str(wire_k) == "0000":
                if not rec.key:
                    _logger.warning(
                        "WS: device %s presented the insecure key %r on an "
                        "authenticated hello - NOT adopting; the device needs "
                        "provisioning with a real generated key.",
                        rec.serial,
                        wire_k,
                    )
                    return False
                # legacy '0000' device still presenting '0000' (not yet healed):
                # keep it working, still flagged needs-provisioning.
            elif rec.key:
                _logger.info(
                    "WS: healed device %s from the insecure 0000 to a "
                    "real key on an authenticated hello (G1)",
                    rec.serial,
                )
                rec.key = wire_k
            else:
                _logger.info(
                    "WS: adopted key for device %s on an authenticated hello (TOFU)",
                    rec.serial,
                )
                rec.key = wire_k
        rec.ws_last_n = n
        self._ws_hello_mark_validated(data)
        return True

    @api.model
    def _ws_nack_hello(self, serial, k, device):
        """Explicit auth refusal for a hello - and ONLY a hello. Without it a
        refused device sits deaf-mute on a live socket and never falls back to
        HTTP. Sent to the claimed channel (_ws_send_claimed); an unknown serial
        gets no nack (never a nack for a device that is not ours)."""
        self._ws_send_claimed(
            serial,
            k,
            device,
            HELLO_ACK,
            {"ok": False, "err": "auth", "proto": WS_PROTO_VERSION},
        )

    @api.model
    def _ws_ask_for_hello(self, serial, k, device):
        """Ask a device that talks on an open socket to say hello again - only
        when that hello can succeed: the record is ours and switched on, it
        needs provisioning (no key yet, or the insecure '0000' placeholder),
        the device presents a real key, and the firmware secret is set - so
        _ws_check_hello can prove the presented key and adopt it (TOFU / G1
        heal). Without the secret a keyless record never adopts a key, and a
        record with a real key of its own refuses a different one anyway.

        Why: when the record is made anew (a test database recreated from
        production, an administrator deleting and re-adding the device) the
        device keeps its socket and sends only heartbeats, which carry no reply
        in proto 3. It never learns they are refused and stays deaf until the
        socket drops by itself. The firmware answers a sync with a hello (SPEC
        §6.7), so nothing in the protocol changes.

        Bounded per open socket: if that hello is refused all the same, its
        nack makes the firmware leave the socket and dial again later
        (OdooWsService.cpp on_hello_ack, OdooWsFsm.h Mode::WS on AUTH_FAIL:
        stop_client + schedule_reprobe), and a
        new socket starts with a hello of its own."""
        if not device:
            return
        rec = device.sudo()
        if not (rec.active and rec.ws_enabled and rec.ws_needs_provisioning):
            return
        if not k or str(k) == "0000" or not self._ws_fw_secret():
            return
        self._ws_send_claimed(serial, k, device, SYNC, {"pending_cmds": 0})

    @api.model
    def _ws_send_claimed(self, serial, k, device, mtype, payload):
        """Publish to the CLAIMED channel (serial + key exactly as presented) -
        the only channel a device whose frame was refused listens on.
        Rate-limited by the shared auth-fail window; nothing for an unknown
        serial."""
        if not device:
            return
        if device.sudo().ws_auth_fail_count >= WS_AUTH_FAIL_THRESHOLD:
            return
        self.env["bus.bus"]._sendone(device._ws_channel_name(serial, k), mtype, payload)

    @api.model
    def _ws_report_sys_ev(self, device, description, post_data):
        """Record a diagnostic through the branch's sink - never raises into the
        caller: the websocket paths stay isolated even from a logging failure."""
        try:
            with self.env.cr.savepoint():
                device._ws_sys_ev_record(description, post_data)
        except (*PG_CONCURRENCY_EXCEPTIONS_TO_RETRY, ConcurrencyError):
            raise
        except Exception:
            _logger.exception("WS: could not record system note: %s", description)

    def _ws_auth_fail_window_is_open(self):
        since = fields.Datetime.now() - timedelta(seconds=WS_AUTH_FAIL_WINDOW_S)
        return bool(self.ws_auth_fail_since and self.ws_auth_fail_since >= since)

    @api.model
    def _ws_auth_failed(self, device, mtype):
        """Count invalid-token messages; notify ONCE at the threshold (SPEC §9.2
        anti-flood - never per message)."""
        if not device:
            _logger.debug("WS: message for unknown device (type %r)", mtype)
            return
        rec = device.sudo()
        now = fields.Datetime.now()
        window_start = now - timedelta(seconds=WS_AUTH_FAIL_WINDOW_S)
        if not rec.ws_auth_fail_since or rec.ws_auth_fail_since < window_start:
            rec.write({"ws_auth_fail_count": 1, "ws_auth_fail_since": now})
            return
        # Bound the pre-auth writes. The serial is enumerable (not secret), so an
        # attacker who guessed a valid one could otherwise force one UPDATE on
        # that row for EVERY frame. Once the window's single note has fired, stop
        # counting: writes are capped at THRESHOLD per window per serial.
        if rec.ws_auth_fail_count >= WS_AUTH_FAIL_THRESHOLD:
            return
        rec.ws_auth_fail_count += 1
        if rec.ws_auth_fail_count == WS_AUTH_FAIL_THRESHOLD:
            rec._ws_auth_fail_notify(rec.ws_auth_fail_count, mtype)

    # ------------------------------------------------------------------
    # Shared hello / heartbeat handlers
    # ------------------------------------------------------------------
    def _ws_on_hello(self, data):
        """Common secure-hello handling: capture fw/hw + proto, run the branch
        capture hook, clear the pending flag, run the branch after-hello hook,
        then answer hello_ack with the shared settings plus any branch extras."""
        self.ensure_one()
        rec = self.sudo()
        self._ws_record_hello(data)
        rec._ws_after_hello()
        self._ws_send(HELLO_ACK, self._ws_hello_ack(WS_PROTO_VERSION, data))

    def _ws_hello_ack(self, proto, data):
        """The settings a device gets when its hello ``data`` is accepted."""
        rec = self.sudo()
        # Read apart: in version 4 the answer is made outside the savepoint of
        # the handler, and a device without an answer cannot work at all.
        by_hello = rec._ws_shielded(
            rec._ws_checked_ack_from, data, "Connected without its additional settings"
        )
        return {
            "ok": True,
            "proto": proto,
            "srv_ts": fields.Datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "hb_interval": self._ws_hb_interval(),
            "ack_timeout": WS_ACK_TIMEOUT_S,
            "rl": dict(WS_RL),
            "err": None,
            **rec._ws_hello_ack_extra(),
            **(by_hello or {}),
        }

    def _ws_checked_ack_from(self, data):
        """The keys of the branch, known to be such that version 4 can sign
        them: one taken from the hello may be a fraction, and the signing comes
        too late to leave it out."""
        added = dict(self._ws_hello_ack_from(data) or {})
        proto4.canonical(added)
        return added

    def _ws_record_hello(self, data):
        """Keep what the device says about itself."""
        rec = self.sudo()
        if data.get("fw"):
            rec.version = str(data["fw"])[:6]
        if data.get("hw"):
            rec.hw_version = str(data["hw"])[:6]
        rec.ws_proto = data.get("v") or WS_PROTO_VERSION
        rec._ws_take_health(data.get("health"), hello=True)
        rec._ws_on_hello_extra(data)
        rec.ws_provision_pending = False

    def _ws_on_hb(self, data):
        """Heartbeat: presence is already stamped by the dispatcher's
        _ws_touch(); the branch may pre-provision from the body."""
        self.ensure_one()
        self._ws_take_health(data.get("health"))
        self.sudo()._ws_on_hb_extra(data)

    def _ws_take_health(self, health, hello=False):
        """Keep the ``health`` object of a message of this device. Anything that
        is not one is passed over: the message it came with is still good.
        With ``hello`` what is left out is not known for this start, the whole
        object too; what the device did by itself stays written down."""
        self.ensure_one()
        endpoint = self._ws_endpoint()
        if not isinstance(health, dict):
            if health is not None:
                _logger.debug(
                    "WS: %s tells of its health with a %s that is not read",
                    endpoint.serial,
                    type(health).__name__,
                )
            health = {}
        event = endpoint._ws_keep_health(health, hello)
        if event:
            # Every app of the device, whichever of them got the message: the
            # others will find the event written down already.
            for host in endpoint._ws_hosts_in_use():
                # One that fails does not take away what is written down.
                host._ws_shielded(
                    lambda _data, host=host: host._ws_on_health_event(event),
                    {"t": "health"},
                    "What the device did by itself could not be processed",
                )

    def _ws_on_health_event(self, event):
        """Branch action for something the device did by itself: the values
        just written down (``ws_stall_*`` or ``ws_rollback_*``). Called once
        for an event, however many times the device repeats it."""
        return

    # ------------------------------------------------------------------
    # --- hooks --- (per-branch; base defaults are the IoT-lean behaviour,
    # AC overrides the ones it needs). ``_ws_channel_prefix`` has no sensible
    # default and MUST be overridden.
    # ------------------------------------------------------------------
    def _ws_channel_prefix(self):
        """Bus-channel prefix for this branch (``hr_rfid`` / ``polimex_iot``)."""
        raise NotImplementedError(
            "a polimex.ws.mixin host must define _ws_channel_prefix()"
        )

    def _ws_channel_key(self):
        """The key segment of the channel name. Base: the stored key verbatim.
        A branch that normalises casing overrides this."""
        return self.sudo().key or ""

    def _ws_handlers(self):
        """Message-type -> bound-handler map. Base serves the shared presence
        frames; a branch overrides with super() + its own domain frames."""
        self.ensure_one()
        return {"hello": self._ws_on_hello, "hb": self._ws_on_hb}

    def _ws_on_hello_extra(self, data):
        """Branch capture from the hello body (controllers / tunnel ports)."""
        return

    def _ws_after_hello(self):
        """Branch action after the hello is recorded (e.g. AC command sync)."""
        return

    def _ws_hello_ack_extra(self):
        """Branch-specific extra keys for the hello_ack settings block."""
        return {}

    def _ws_hello_ack_from(self, data):
        """Extra keys of the hello_ack that depend on what the hello ``data``
        says, e.g. a setting for the devices that named it in ``cap``. Only
        reads: in version 4 the hello is not recorded yet at this point. When it
        fails, the device gets the answer without these keys."""
        return {}

    def _ws_on_hb_extra(self, data):
        """Branch pre-provisioning from a heartbeat body."""
        return

    def _ws_sys_ev_record(self, description, post_data):
        """Persist a diagnostic in the branch's own sink. Base: post it on the
        record's chatter (mail.thread). AC overrides to use its event.system."""
        self.ensure_one()
        self.message_post(
            body=self.env._(
                "%(desc)s (%(data)s)", desc=description, data=repr(post_data)[:200]
            )
        )

    def _ws_auth_fail_notify(self, count, mtype):
        """Notify the operator once the auth-fail threshold is hit. Base: chatter
        note. AC overrides to use its event.system."""
        self.ensure_one()
        self.message_post(
            body=self.env._(
                "Real-time messages with an invalid channel key "
                "(%(n)d in the last minute).",
                n=count,
            )
        )

    def _ws_before_disable(self):
        """Branch action before the disable flag is written (AC: send bye)."""
        return

    def _ws_after_disable(self):
        """Branch action after disabling (AC: kick the live socket)."""
        return
