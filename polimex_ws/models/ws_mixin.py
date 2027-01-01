# Polimex Holding Ltd. - https://polimex.co
"""The real-time connection of a device (``polimex.ws.mixin``).

The part every app shares: presence, one connection per serial number, switching
the channel on and off, and what is done with an accepted message. Who the device
is and how a message is signed and checked is in ``ws_channel.py``.

Both host models mix this in and keep their own domain layer:

* ``hr.rfid.webstack`` (Access Control) - controllers, commands, events.
* ``polimex.iot.gateway`` (IoT) - the tunnel to serial and network devices.

What differs between them (channel prefix, handlers, what is kept of a hello,
where a diagnostic goes) is in small hooks at the end of this file. The contract
with the firmware is ``docs/odoo-bus/ODOO_BUS_PROTOCOL_SPEC.md`` in its repository.
"""

import logging
from datetime import timedelta

from odoo import api, fields, models
from odoo.exceptions import AccessError, ConcurrencyError
from odoo.sql_db import PG_CONCURRENCY_EXCEPTIONS_TO_RETRY

from ..lib import signing

_logger = logging.getLogger(__name__)

# The one version of the protocol; the firmware says it in ``v`` of every message.
WS_PROTO_VERSION = 1

# How often a device reports, said in the hello_ack (SPEC §6.1). The names of the
# apps are read too: a database may have the parameter set under one of them.
WS_HB_INTERVAL_DEFAULT_S = 60
WS_HB_INTERVAL_MIN_S, WS_HB_INTERVAL_MAX_S = 30, 240
WS_HB_INTERVAL_PARAM = "polimex_ws.ws_hb_interval"
WS_HB_INTERVAL_PARAM_FALLBACKS = (
    "polimex_iot.ws_hb_interval",
    "hr_rfid.ws_hb_interval",
)

# hello_ack settings advertised to the device (SPEC §6.1).
WS_ACK_TIMEOUT_S = 10

# Messages with a wrong key (SPEC §9.2): after this many failures within the
# window, ONE operator notification is raised.
WS_AUTH_FAIL_THRESHOLD = 5
WS_AUTH_FAIL_WINDOW_S = 60

# Types of the messages to a device. They start with ``hr_rfid.`` on the channel
# of every app: the firmware knows only these names and passes by any other.
HELLO_ACK = "hr_rfid.hello_ack"
BYE = "hr_rfid.bye"
# The firmware answers it with a new hello on the open socket (SPEC §6.7).
SYNC = "hr_rfid.sync"
TN_OPEN = "hr_rfid.tn_open"
TN_TX = "hr_rfid.tn_tx"
TN_CLOSE = "hr_rfid.tn_close"
TN_ACK = "hr_rfid.tn_ack"


class PolimexWsMixin(models.AbstractModel):
    _name = "polimex.ws.mixin"
    _description = "Polimex Secure WebSocket Transport (shared base)"
    # The record of the device decides about its connection, not the other way
    # round (`polimex.ws.endpoint._access_domain`): asked both ways, neither
    # question would ever end.
    _check_inherits_access = False

    # ------------------------------------------------------------------
    # Presence
    # ------------------------------------------------------------------
    @api.model
    def _ws_hb_interval(self):
        """How often, in seconds, a device reports that it is there. Within
        the limits the firmware keeps (SPEC §6.1): with a shorter time here a
        connected device would read offline between two reports."""
        try:
            seconds = int(self._ws_hb_interval_set()[1] or WS_HB_INTERVAL_DEFAULT_S)
        except ValueError:
            return WS_HB_INTERVAL_DEFAULT_S
        return min(WS_HB_INTERVAL_MAX_S, max(WS_HB_INTERVAL_MIN_S, seconds))

    @api.model
    def _ws_hb_interval_set(self):
        """The parameter the administrator has set and its value, as it is
        written."""
        params = self.env["ir.config_parameter"].sudo()
        for name in (WS_HB_INTERVAL_PARAM, *WS_HB_INTERVAL_PARAM_FALLBACKS):
            if value := params.get_str(name):
                return name, value
        return None, None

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
    # gateway) delegates its key and presence to ONE polimex.ws.endpoint per
    # serial number, so a device in both apps has one connection. The endpoint
    # model has no ``endpoint_id`` field, so these overrides do nothing on it.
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
                # Odoo asks whether the person may read the connection before
                # the device, which gives them that right, is saved.
                self.env._add_to_access_cache(endpoint)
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
        """Switch the real-time channel on. The device works over it once a
        person has approved its key (``action_ws_allow``)."""
        self.check_access("write")
        for rec in self:
            rec.sudo().write({"ws_enabled": True, "ws_provision_pending": True})
            rec.message_post(body=self.env._("Real-time channel enabled."))
        return True

    def action_ws_disable(self):
        """Disable the real-time channel. The branch decides whether to also
        signal a connected device: Access Control sends a ``bye`` and closes the
        socket, so that the device goes back to HTTP; IoT does not, because the
        device may have the same socket for Access Control."""
        self.check_access("write")
        for rec in self:
            rec._ws_before_disable()
            rec.sudo().write({"ws_enabled": False, "ws_provision_pending": True})
            rec.message_post(body=self.env._("Real-time channel disabled."))
        self._ws_after_disable()
        return True

    # ------------------------------------------------------------------
    # An accepted message
    # ------------------------------------------------------------------
    def _ws_run_handler(self, data):
        """Hand an accepted frame to its handler."""
        self.ensure_one()
        mtype = data.get("t")
        handler = self._ws_handlers().get(mtype)
        if handler is None:
            _logger.debug("WS: unknown message type %r from %s", mtype, self.serial)
            return
        self._ws_shielded(handler, data, self._ws_text_not_processed)

    def _ws_shielded(self, work, data, failure):
        """What ``work(data)`` brings back; None when it fails, and then nothing
        it did stays and the record has the note ``failure``, which gives the
        text for an environment."""
        self.ensure_one()
        mtype = data.get("t")
        # Isolate the transport from malformed device input. A parse error in a
        # handler must NOT escape to the bus frame loop: there it would close the
        # socket with 1011 SERVER_ERROR and log a full traceback, letting a
        # device with an approved key churn connections and flood the ERROR log.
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
            # (odoo/http/retrying.py), and only if the clash reaches
            # it. Caught here, the transaction stays aborted, the note below
            # fails in it and a message that was fine is lost.
            raise
        except Exception:
            _logger.warning(
                "WS: %r from device %s could not be processed",
                mtype,
                self.serial,
                exc_info=True,
            )
            note = failure(self._ws_for_people().env)
            self._ws_report_sys_ev(self, note, {"t": mtype})
        return None

    @staticmethod
    def _ws_text_not_processed(env):
        return env._(
            "A message of the device could not be processed. If this happens "
            "again, tell the administrator of the server: the reason is in its log."
        )

    def _ws_for_people(self):
        """This record in the language of its company: what arrives over the
        connection has none."""
        return self.with_context(lang=self.company_id.partner_id.lang)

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

    def _ws_auth_failed(self, mtype):
        """Count the messages with a wrong key; tell the people once, when
        there are too many, never for each (SPEC §9.2)."""
        rec = self.sudo()
        if not rec._ws_auth_fail_window_is_open():
            rec.write(
                {"ws_auth_fail_count": 1, "ws_auth_fail_since": fields.Datetime.now()}
            )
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
        """What a branch does with an accepted hello. The device has its answer
        and is written down already (``_ws_accept_hello``)."""
        self.ensure_one()
        self.sudo()._ws_on_hello_extra(data)
        self.sudo()._ws_after_hello()

    def _ws_hello_ack(self, data):
        """The settings a device gets when its hello ``data`` is accepted."""
        rec = self.sudo()
        # Read apart: the answer is made outside the savepoint of the handler,
        # and a device without an answer cannot work at all.
        by_hello = rec._ws_shielded(
            rec._ws_checked_ack_from,
            data,
            lambda env: env._(
                "The device is connected, but without some of its settings. If "
                "this happens again, tell the administrator of the server: the "
                "reason is in its log."
            ),
        )
        (name, wanted), interval = self._ws_hb_interval_set(), self._ws_hb_interval()
        if wanted and wanted.strip() != str(interval):
            _logger.warning(
                "WS: %s is %.20r, which a device cannot keep; %s seconds are used. "
                "Set a number from %s to %s.",
                name,
                wanted,
                interval,
                WS_HB_INTERVAL_MIN_S,
                WS_HB_INTERVAL_MAX_S,
            )
        return {
            "ok": True,
            "proto": WS_PROTO_VERSION,
            "srv_ts": fields.Datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "hb_interval": interval,
            "ack_timeout": WS_ACK_TIMEOUT_S,
            "err": None,
            **rec._ws_hello_ack_extra(),
            **(by_hello or {}),
        }

    def _ws_checked_ack_from(self, data):
        """The keys of the branch, known to be such that they can be signed:
        one taken from the hello may be a fraction, and the signing comes
        too late to leave it out."""
        added = dict(self._ws_hello_ack_from(data) or {})
        signing.canonical(added)
        return added

    def _ws_record_hello(self, data):
        """Keep what the device says about itself."""
        rec = self.sudo()
        if data.get("fw"):
            rec.version = str(data["fw"])[:6]
        if data.get("hw"):
            rec.hw_version = str(data["hw"])[:6]
        rec.ws_proto = WS_PROTO_VERSION
        rec._ws_take_health(data.get("health"), hello=True)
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
                    self._ws_text_rollback_not_passed_on
                    if "ws_rollback_at" in event
                    else self._ws_text_restart_not_passed_on,
                )

    @staticmethod
    def _ws_text_restart_not_passed_on(env):
        return env._(
            "The device restarted by itself, because it had stopped asking its "
            "controllers. When it did is written on its record, but something that "
            "depends on it was not done. Tell the administrator of the server: the "
            "reason is in its log."
        )

    @staticmethod
    def _ws_text_rollback_not_passed_on(env):
        return env._(
            "The device went back to its previous firmware by itself. When it did is "
            "written on its record, but something that depends on it was not done. "
            "Tell the administrator of the server: the reason is in its log."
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
        reads: the hello is not recorded yet at this point. When it
        fails, the device gets the answer without these keys."""
        return {}

    def _ws_on_hb_extra(self, data):
        """Branch pre-provisioning from a heartbeat body."""
        return

    def _ws_sys_ev_record(self, description, post_data):
        """Keep a diagnostic where the people of the branch look. Base: a note
        on the record. Access Control has its own list and keeps ``post_data``
        too."""
        self.ensure_one()
        self.message_post(body=description)

    def _ws_auth_fail_notify(self, count, mtype):
        """Tell the people that too many messages came with a wrong key. Base: a
        note on the record."""
        self.ensure_one()
        rec = self._ws_for_people()
        rec.message_post(
            body=rec.env._(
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
