# Polimex Holding Ltd. - https://polimex.co
"""The secret of one device and the keys of its live connection.

Kept apart from ``polimex.ws.endpoint`` on purpose. The hosts (a gateway, an
access control module) take over every field of the endpoint through
``_inherits`` and hand the values given on create to it with elevated rights,
and every internal user may write an endpoint. A key there could be set by
whoever may add a gateway. Here nothing is inherited, and the keys are closed
to every user, the administrator included: only the transport reads them.
"""

import secrets
from collections import defaultdict
from datetime import timedelta

from psycopg2 import sql

from odoo import api, fields, models
from odoo.exceptions import LockError, UserError
from odoo.fields import NO_ACCESS, Domain
from odoo.tools import SQL

from odoo.addons.base.models.ir_sequence import _drop_sequences, _select_nextval

from ..lib import signing

# How many connection numbers of a device are remembered, so that a recorded
# hello sent again does not end the live connection. One older than these would
# end it, and the device then connects anew. Whoever recorded it gets nothing to
# send; over a connection without https they also know the channel and could read.
REMEMBERED_NONCES = 256
# Devices nobody has added yet. Anybody can knock on the real-time address, so
# they are bounded: in all, from one address, and in time.
MAX_UNCLAIMED = 200
MAX_UNCLAIMED_PER_ADDRESS = 20
UNCLAIMED_DAYS = 7


class PolimexWsIdentity(models.Model):
    _name = "polimex.ws.identity"
    _description = "Secure Key of a Real-time Device"
    _rec_name = "endpoint_id"

    endpoint_id = fields.Many2one(
        "polimex.ws.endpoint",
        string="Device Connection",
        required=True,
        readonly=True,
        ondelete="restrict",
        help="The device this key belongs to, by its serial number.",
    )
    serial = fields.Char(
        related="endpoint_id.serial",
        help="Serial number the device gave. It is printed on the device.",
    )
    unclaimed = fields.Boolean(
        string="Not Added Yet",
        compute="_compute_unclaimed",
        search="_search_unclaimed",
        compute_sudo=True,
        help="Nobody has added a device with this serial number to Odoo. Computed "
        "from the devices of every installed app, not stored.",
    )
    last_heard = fields.Datetime(
        readonly=True,
        index=True,
        help="When a device that is not added yet last called Odoo. One that "
        "stays silent for a week leaves the list.",
    )
    address = fields.Char(
        string="Internet Address",
        readonly=True,
        help="Address the device called from, as Odoo sees it. Behind an office "
        "router it is the address of the office.",
    )
    hw_version = fields.Char(
        string="Model",
        readonly=True,
        help="Hardware model the device gave, e.g. 100.1.",
    )
    _endpoint_uniq = models.Constraint(
        "UNIQUE(endpoint_id)", "This device already has a secure key record."
    )

    device_secret = fields.Char(
        groups=NO_ACCESS,
        copy=False,
        help="The approved key of the device. Closed to everyone; only the real-time connection reads it.",
    )
    allowed_at = fields.Datetime(
        string="Approved On",
        readonly=True,
        help="When a person approved the key this device connects with.",
    )
    allowed_by_id = fields.Many2one(
        "res.users",
        string="Approved By",
        readonly=True,
        ondelete="set null",
        help="The person who approved the key this device connects with.",
    )

    pending_secret = fields.Char(
        groups=NO_ACCESS,
        copy=False,
        help="The key the device sent, until a person approves it. Closed to everyone.",
    )
    pending_since = fields.Datetime(
        string="Waiting Since",
        readonly=True,
        help="When the device sent the key that waits for approval.",
    )
    pending_conflict = fields.Boolean(
        string="Different Keys Received",
        readonly=True,
        help="More than one key came for this serial number while the first was "
        "waiting for approval. Either the device was reset, or something else "
        "uses its serial number.",
    )

    session_key = fields.Char(
        groups=NO_ACCESS,
        copy=False,
        help="Signs the messages of the current connection. New for every connection; closed to everyone.",
    )
    channel_key = fields.Char(
        groups=NO_ACCESS,
        copy=False,
        help="Last part of the name of the device's own message channel. New for every connection; closed to everyone.",
    )
    server_nonce = fields.Char(
        groups=NO_ACCESS,
        copy=False,
        help="Random number Odoo gave the device for the current connection.",
    )
    used_nonces = fields.Char(
        groups=NO_ACCESS,
        copy=False,
        help="Random numbers of the last connections, so that a recorded one is not accepted again.",
    )
    wrong_key_since = fields.Datetime(
        readonly=True,
        help="Since when something calls with this serial number but without the "
        "approved key: the device was reset or replaced, or something else uses "
        "its number. Empty again once the device connects.",
    )
    open_connection_since = fields.Datetime(
        readonly=True,
        help="Since when the device calls without https, so that its key cannot be "
        "taken. Empty again once its key is approved, a new key is asked for or it "
        "connects.",
    )
    other_version_since = fields.Datetime(
        readonly=True,
        help="Since when the device calls with a firmware that does not match this "
        "Odoo and is not let in. Empty again once it connects.",
    )
    refused_at = fields.Datetime(
        readonly=True,
        help="When a call with this serial number was last refused for its key, for "
        "a connection without https or for its firmware; repeated calls within a "
        "minute are not counted. A later message from the device itself means that "
        "it works.",
    )
    refused_for = fields.Selection(
        [
            ("wrong_key", "Wrong Key"),
            ("open_connection", "Unprotected Connection"),
            ("other_version", "Firmware Does Not Match"),
        ],
        readonly=True,
        help="Why the last refused call with this serial number was refused. Empty "
        "when a later call showed that this trouble is over.",
    )
    last_counter = fields.Integer(
        groups=NO_ACCESS,
        default=-1,
        copy=False,
        help="Number of the last message accepted on the current connection; one with this number or a lower one is refused.",
    )

    @api.model
    def _by_endpoint(self, endpoints):
        """``{endpoint id: its key record}``, empty for one without a key."""
        found = defaultdict(self.browse)
        for identity in self.search([("endpoint_id", "in", endpoints.ids)]):
            found[identity.endpoint_id.id] = identity
        return found

    # ------------------------------------------------------------------
    # Devices nobody has added yet
    # ------------------------------------------------------------------
    @api.model
    def _claimed_endpoint_ids(self):
        """Connections some app has a device record for, archived ones too.
        Core keeps the list of those models (``_inherits_children``)."""
        claimed = set()
        for hosts in self.env["polimex.ws.endpoint"]._ws_host_models():
            for (endpoint,) in hosts._read_group([], ["endpoint_id"]):
                claimed.add(endpoint.id)
        return claimed

    @api.depends("endpoint_id")
    def _compute_unclaimed(self):
        claimed = self._claimed_endpoint_ids()
        for identity in self:
            identity.unclaimed = identity.endpoint_id.id not in claimed

    def _search_unclaimed(self, operator, value):
        if operator != "in":
            return NotImplemented
        # Core hands over only {True}; the rest it works out from that.
        return [("endpoint_id", "not in", list(self._claimed_endpoint_ids()))]

    @api.model
    def _room_for(self, address):
        """Whether one more unknown device may be written down."""
        waiting = Domain("unclaimed", "=", True)
        return (
            self.search_count(waiting, limit=MAX_UNCLAIMED) < MAX_UNCLAIMED
            and self.search_count(
                waiting & Domain("address", "=", address),
                limit=MAX_UNCLAIMED_PER_ADDRESS,
            )
            < MAX_UNCLAIMED_PER_ADDRESS
        )

    @api.autovacuum
    def _gc_unclaimed(self):
        """A device whose record was deleted has no call on it yet; it is
        silent since then."""
        limit = fields.Datetime.now() - timedelta(UNCLAIMED_DAYS)
        silent = Domain("last_heard", "<", limit) | (
            Domain("last_heard", "=", False) & Domain("write_date", "<", limit)
        )
        self.search(silent & Domain("unclaimed", "=", True)).endpoint_id.unlink()

    def _note_refused(self, reason):
        """Keep the last reason why a call was refused. True when it is new since
        the device was last connected, so that people are told of it once. Anybody
        can call with a serial number: the same reason is written once a minute."""
        now, since = fields.Datetime.now(), "%s_since" % reason
        is_new = not self[since]
        if (
            is_new
            or self.refused_for != reason
            or self.refused_at < now - timedelta(minutes=1)
        ):
            self.write(
                {
                    "refused_at": now,
                    "refused_for": reason,
                    since: self[since] or now,
                }
            )
        return is_new

    def _refusal_is_over(self):
        """The device came the right way: with its key, or over a connection on
        which it can be asked for one."""
        if self.refused_for:
            self.refused_for = False

    def _refused_now_for(self):
        """Why the last thing heard with this serial number was refused, if it was. A
        stranger's call, after which the device went on working, is not the
        reason why the device is silent now."""
        heard = self.endpoint_id.ws_last_seen
        if self.refused_at and (not heard or self.refused_at > heard):
            return self.refused_for
        return False

    def _wait_for_row(self):
        """Take the row before a key is written in it. When another transaction
        has changed it meanwhile, Odoo serves the message again - and logs the
        query that failed: this one, not an UPDATE with the key in it."""
        self.ensure_one()
        self.env.cr.execute(
            SQL(
                "SELECT id FROM %s WHERE id = %s FOR UPDATE",
                SQL.identifier(self._table),
                self.id,
            )
        )

    # ------------------------------------------------------------------
    # The key waiting for a person
    # ------------------------------------------------------------------
    def _check_code(self):
        """Short code of the waiting key, for the person to compare."""
        self.ensure_one()
        if not self.pending_secret:
            return False
        return signing.check_code(self.pending_secret, self.endpoint_id.serial)

    def _offer(self, secret):
        """Keep the key a device sent until a person approves it. True when
        there is something new to tell that person: a first key, or the first
        one that differs from it."""
        self._wait_for_row()
        if self.pending_secret == secret:
            return False
        news = not self.pending_conflict
        self.write(
            {
                "pending_conflict": bool(self.pending_secret),
                "pending_secret": secret,
                "pending_since": fields.Datetime.now(),
            }
        )
        return news

    def _allow(self, check_code):
        """Accept the waiting key - the one the person saw, not one that came
        after the screen was opened."""
        self.ensure_one()
        # Another connection may be replacing the waiting key right now.
        try:
            self.lock_for_update()
        except LockError as exc:
            raise UserError(
                self.env._("The device is calling right now. Try again in a moment.")
            ) from exc
        self.invalidate_recordset(["pending_secret"])
        if not self.pending_secret:
            raise UserError(self.env._("The device has not sent a key yet."))
        if self._check_code() != check_code:
            raise UserError(
                self.env._(
                    "The device sent a different key after you opened this page. "
                    "Reload the page and compare the code again."
                )
            )
        self._create_counter()
        self._end_session()
        self.write(
            {
                "device_secret": self.pending_secret,
                "allowed_at": fields.Datetime.now(),
                "allowed_by_id": self.env.uid,
                "pending_secret": False,
                "pending_since": False,
                "pending_conflict": False,
                "wrong_key_since": False,
                "open_connection_since": False,
                "other_version_since": False,
                "refused_for": False,
            }
        )

    def _forget(self):
        """The device needs a new key: the approved one stops working now."""
        self._end_session()
        self.write(
            {
                "device_secret": False,
                "allowed_at": False,
                "allowed_by_id": False,
                "pending_secret": False,
                "pending_since": False,
                "pending_conflict": False,
                "wrong_key_since": False,
                "open_connection_since": False,
                "other_version_since": False,
                "refused_for": False,
            }
        )

    # ------------------------------------------------------------------
    # The live connection
    # ------------------------------------------------------------------
    def _start_session(self, nonce):
        """New keys for a proven hello. False when this hello was seen before."""
        self._wait_for_row()
        used = self.used_nonces.split(",") if self.used_nonces else []
        if nonce in used:
            return False
        serial = self.endpoint_id.serial
        server_nonce = secrets.token_hex(signing.SERVER_NONCE_HEX_LEN // 2)
        self.write(
            {
                "server_nonce": server_nonce,
                "session_key": signing.session_key(
                    self.device_secret, serial, nonce, server_nonce
                ),
                "channel_key": signing.channel_key(self.device_secret, serial, nonce),
                "last_counter": -1,
                "wrong_key_since": False,
                "open_connection_since": False,
                "other_version_since": False,
                "refused_for": False,
                "used_nonces": ",".join([*used, nonce][-REMEMBERED_NONCES:]),
            }
        )
        return True

    def _end_session(self):
        """Without its session the device is not online: it is asked to connect
        again, and nothing is sent to it in the meantime."""
        self.endpoint_id.ws_last_seen = False
        self.write({"session_key": False, "channel_key": False, "server_nonce": False})

    def _take_frame(self, data):
        """Take a new frame of the live connection; otherwise say what is wrong
        with it. One socket delivers in order, so upwards the counter only
        grows."""
        self.ensure_one()
        if not self.session_key:
            return "it has no live connection"
        if not signing.within_limits(data):
            return "it is nested too deep or has a name that is not in ASCII"
        if not signing.check_frame(self.session_key, data):
            return "its signature does not match what arrived"
        counter = data["m"]
        # The column holds 31 bits: at one frame a second a connection would
        # need 68 years to get there.
        if counter <= self.last_counter or counter > 2**31 - 1:
            return "its number is not above the last one"
        self.last_counter = counter
        return None

    def _sign(self, mtype, payload):
        """The type of the message travels beside the payload, so it is signed
        as ``t``: nobody on the way can turn one message into another."""
        self.ensure_one()
        return signing.sign_frame(
            self.session_key, dict(payload, t=mtype), self._next_counter()
        )

    # ------------------------------------------------------------------
    # Counter of the messages to the device: a PostgreSQL sequence of its own.
    # Messages to one device come from several transactions at once (a person,
    # a scheduled job, an answer to a frame); a counter in the row would make
    # them wait for each other. One for all devices would leave gaps wider
    # than the window in which the device accepts a late message. It belongs to
    # a column, so that it goes away with the table.
    # ------------------------------------------------------------------
    def _counter_name(self):
        self.ensure_one()
        return "polimex_ws_identity_%d_counter" % self.id

    def _create_counter(self):
        self.env.cr.execute(
            sql.SQL(
                "CREATE SEQUENCE IF NOT EXISTS {} MINVALUE 0 START 0 OWNED BY {}"
            ).format(
                sql.Identifier(self._counter_name()),
                sql.Identifier(self._table, "last_counter"),
            )
        )

    def _next_counter(self):
        number = _select_nextval(self.env.cr, self._counter_name())[0]
        return number % (signing.COUNTER_MAX + 1)

    @api.ondelete(at_uninstall=True)
    def _unlink_drop_counter(self):
        _drop_sequences(self.env.cr, [rec._counter_name() for rec in self])
