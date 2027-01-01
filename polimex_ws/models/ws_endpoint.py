# Polimex Holding Ltd. - https://polimex.co
"""The shared per-serial credential + presence row (``polimex.ws.endpoint``).

ONE row per physical device serial. Both host models (``hr.rfid.webstack`` and
``polimex.iot.gateway``) delegate their real-time credential and presence to it
via ``_inherits`` and a get-or-create-by-serial ``create`` override, so a single
physical device that serves BOTH access-control controllers AND an IoT tunnel has
exactly ONE key and ONE presence watermark - fixing the double-credential drift
that a per-host key produced when the two diverged.

The row carries only the transport credential/presence (key + ws_* state); the
device's business identity (name, company, controllers, wired serial devices)
stays on the host records. It inherits ``polimex.ws.mixin`` purely to reuse the
presence compute/search + the config-parameter helpers - the transport dispatch
methods on the mixin are never called on an endpoint (they run on the hosts).
"""

from psycopg2.errors import UniqueViolation

from odoo import SUPERUSER_ID, api, fields, models
from odoo.exceptions import AccessError, ConcurrencyError
from odoo.fields import Domain


def is_person(user):
    """An employee, not the system or a device that calls."""
    return bool(user) and user.id != SUPERUSER_ID and user.sudo()._is_internal()


class PolimexWsEndpoint(models.Model):
    _name = "polimex.ws.endpoint"
    _inherit = ["polimex.ws.mixin"]
    _description = "Polimex WebSocket Endpoint (per-serial shared credential)"
    _order = "serial"

    # serial is the dedup key: one endpoint per physical serial. NOT required -
    # a host created without a serial yet (rare manual case) gets its own fresh
    # endpoint (serial NULL; Postgres UNIQUE permits many NULLs); the real
    # register/discovery flows always create the host WITH a serial, so they
    # dedup through the create override. UNIQUE guarantees one row per serial.
    # No index=True: the UNIQUE(serial) constraint below already provides the
    # btree index (core convention - cf. ir_config_parameter.key); index=True
    # would build a second redundant index on the same column.
    serial = fields.Char(
        string="Serial number",
        help="The physical device serial this credential belongs to.",
    )
    _serial_uniq = models.Constraint(
        "UNIQUE(serial)", "A websocket endpoint for this serial already exists."
    )

    # default=False (UNPROVISIONED) - NOT '0000' (owner + FW-Q26, 2026-07-19).
    # '0000' is a legacy/insecure placeholder, never a valid minted credential
    # (the firmware derives a NON-zero MAC key on reset). A fresh endpoint is
    # therefore keyless: it adopts the device's presented key on the first
    # authenticated hello (TOFU) - but ONLY a NON-zero key (a device presenting
    # '0000' is left unprovisioned, never adopted; see the mixin _ws_check_hello /
    # the AC HTTP auth). An EXISTING '0000' credential still auth-matches (a
    # legacy field device keeps working) but is flagged needs-provisioning.
    # No tracking= here: the endpoint is not a mail.thread; the hosts post audit
    # notes through the mixin's action_ws_* / _ws_check_hello.
    key = fields.Char(
        size=4,
        index=True,
        default=False,
        help="Security key for device authentication - the channel credential "
        "the device presents on the real-time connection. Blank or 0000 = "
        "not securely provisioned.",
    )
    ws_needs_provisioning = fields.Boolean(
        string="Needs provisioning",
        compute="_compute_ws_needs_provisioning",
        search="_search_ws_needs_provisioning",
        help="The device has no secure key yet (blank or the insecure 0000 "
        "placeholder). Re-key it so it presents a real generated credential. "
        "Computed from the key of the connection, not stored.",
    )

    # The keys themselves are in polimex.ws.identity. There is no field here
    # that leads to them: the hosts take over every field of this model, and a
    # value given while adding a gateway is written here with elevated rights.
    ws_key_state = fields.Selection(
        [
            ("none", "No Secure Key"),
            ("waiting", "Waiting for Approval"),
            ("allowed", "Approved"),
        ],
        string="Secure Key",
        compute="_compute_ws_key_state",
        search="_search_ws_key_state",
        compute_sudo=True,
        help="Whether a person approved the device's own key. A device with newer "
        "firmware works only after that; one with older firmware has no key of "
        "its own. Computed from the key record of the device, not stored.",
    )
    ws_check_code = fields.Char(
        string="Check Code",
        compute="_compute_ws_key_state",
        compute_sudo=True,
        help="Short code of the key that waits for approval. A device "
        "that shows a check code on its own page must show this one. Computed from the waiting key, not stored.",
    )
    ws_key_conflict = fields.Boolean(
        string="Different Keys Received",
        compute="_compute_ws_key_state",
        compute_sudo=True,
        help="More than one key came for this serial number while the first was "
        "waiting for approval. Check the device before you approve it. "
        "Computed from the key record of the device, not stored.",
    )

    ws_wrong_key = fields.Boolean(
        string="Calls With a Wrong Key",
        compute="_compute_ws_key_state",
        compute_sudo=True,
        help="Something calls with this serial number but without the approved key, "
        "and is not let in: the device was reset or replaced, or something else "
        "uses its number. Computed from the key record of the device, not stored.",
    )
    ws_open_connection = fields.Boolean(
        string="Unprotected Connection",
        compute="_compute_ws_key_state",
        compute_sudo=True,
        help="The device calls without https, so its secure key cannot be taken. "
        "Computed from the key record of the device, not stored.",
    )

    @api.depends("serial", "ws_last_seen")
    def _compute_ws_key_state(self):
        identities = self.env["polimex.ws.identity"]._by_endpoint(self)
        for rec in self:
            identity = identities[rec.id]
            waiting = bool(identity.pending_secret and not identity.device_secret)
            if identity.device_secret:
                rec.ws_key_state = "allowed"
            else:
                rec.ws_key_state = "waiting" if waiting else "none"
            rec.ws_check_code = identity._check_code() if waiting else False
            rec.ws_key_conflict = waiting and identity.pending_conflict
            refused = identity._is_refused()
            rec.ws_wrong_key = bool(
                refused and identity.device_secret and identity.wrong_key_since
            )
            rec.ws_open_connection = bool(
                refused
                and rec.ws_key_state == "none"
                and identity.open_connection_since
            )

    def _search_ws_key_state(self, operator, value):
        if operator != "in":
            return NotImplemented
        Identity = self.env["polimex.ws.identity"].sudo()
        allowed = Domain("device_secret", "!=", False)
        waiting = ~allowed & Domain("pending_secret", "!=", False)
        found = Domain.FALSE
        for state, domain in (("allowed", allowed), ("waiting", waiting)):
            if state in value:
                found |= Domain("id", "in", Identity.search(domain).endpoint_id.ids)
        if "none" in value:
            keyed = Identity.search(allowed | waiting).endpoint_id
            found |= Domain("id", "not in", keyed.ids)
        return found

    @api.model
    def _ws_host_models(self):
        """The installed models whose records are devices with a connection
        here. Core keeps their names (``_inherits_children``)."""
        for name in self.env.registry[self._name]._inherits_children:
            yield self.env[name].sudo().with_context(active_test=False)

    def _ws_hosts(self):
        """The device records behind these connections, one set per app."""
        for hosts in self._ws_host_models():
            yield hosts.search([("endpoint_id", "in", self.ids)])

    def _ws_hosts_in_use(self):
        """Each record of the device that is not archived, in every app."""
        for hosts in self._ws_hosts():
            yield from hosts.filtered("active")

    def _ws_check_companies(self):
        """One device has one key and one connection for the whole database. A
        person may take part in it only when every record of the device is in
        their companies. Asked about the person also when the code works with
        elevated rights for them. A record the system wrote down by itself and
        nobody has switched on yet belongs to no company's people."""
        if not is_person(self.env.user):
            return
        companies = self.env["res.company"].sudo()
        for hosts in self._ws_hosts():
            if "company_id" in hosts._fields:
                taken = hosts.filtered(lambda h: h.active or is_person(h.create_uid))
                companies |= taken.company_id
        if companies - self.env.user.sudo().company_ids:
            raise AccessError(
                self.env._(
                    "The device with this serial number belongs to another company."
                )
            )

    def _ws_refuse_chosen_serial(self, vals_list):
        """The serial number says whose device this is. It comes from the
        device record; changed here it would cut one device off and free its
        number for another record."""
        if not self.env.su and any(vals.get("serial") for vals in vals_list):
            raise AccessError(
                self.env._("The serial number is set on the record of the device.")
            )

    @api.model
    def _search(self, domain, *args, bypass_access=False, **kwargs):
        """A person finds and reads the connections of the devices they may
        open, as core does with messages and attachments. Core reads fields
        through here too. A check of access to the record is not enough and not
        used: it is asked before a new device is saved, when the device behind
        the connection is not there yet."""
        if not (self.env.su or bypass_access):
            readable = Domain.FALSE
            for model in self._ws_host_models():
                hosts = model.sudo(False)
                if hosts.has_access("read"):
                    query = hosts._search([])
                    link = hosts._field_to_sql(hosts._table, "endpoint_id", query)
                    readable |= Domain("id", "in", query.subselect(link))
            domain = Domain(domain) & readable
        return super()._search(domain, *args, bypass_access=bypass_access, **kwargs)

    def _ws_check_writer(self):
        """Odoo writes the fields a device record shares with its connection as
        the person who changes that record, so every employee has to be able to
        write here. What decides is the record of the device: whoever may not
        change it does not change its connection either. Asked for all companies
        of the person: when a device moves to another one, its record is there
        already."""
        if self.env.su:
            return
        companies = list(self.env.user._get_company_ids())
        may_add = any(
            hosts.sudo(False).has_access("create") for hosts in self._ws_host_models()
        )
        for endpoint in self:
            devices = [
                hosts.sudo(False).with_context(allowed_company_ids=companies)
                for hosts in endpoint._ws_hosts()
                if hosts
            ]
            if not devices and may_add:
                raise AccessError(
                    self.env._(
                        "The device with serial number %s is not added yet. Add it "
                        "first.",
                        endpoint.sudo().serial,
                    )
                )
            if not any(hosts._filtered_access("write") for hosts in devices):
                raise AccessError(
                    self.env._(
                        "Only a person who may change the device can change its "
                        "connection. Ask a person who manages the devices."
                    )
                )

    @api.model_create_multi
    def create(self, vals_list):
        self._ws_refuse_chosen_serial(vals_list)
        return super().create(vals_list)

    def write(self, vals):
        if "serial" in vals:
            self._ws_refuse_chosen_serial([{"serial": True}])
        self._ws_check_writer()
        return super().write(vals)

    # The buttons work with elevated rights, which _ws_check_writer lets through.
    # So they work only on the record of the device, with its own access rights.
    def _ws_refuse_button(self):
        raise AccessError(
            self.env._("Open the record of the device and use the button there.")
        )

    def action_ws_enable(self):
        self._ws_refuse_button()

    def action_ws_disable(self):
        self._ws_refuse_button()

    def action_ws_allow(self):
        self._ws_refuse_button()

    def action_ws_rekey(self):
        self._ws_refuse_button()

    def unlink(self):
        self.env["polimex.ws.identity"].sudo().search(
            [("endpoint_id", "in", self.ids)]
        ).unlink()
        return super().unlink()

    @api.depends("key")
    def _compute_ws_needs_provisioning(self):
        for rec in self:
            rec.ws_needs_provisioning = rec.key in (False, "", "0000")

    def _search_ws_needs_provisioning(self, operator, value):
        if operator not in ("=", "!=") or not isinstance(value, bool):
            return NotImplemented
        insecure = [("key", "in", [False, "", "0000"])]
        needs = (operator == "=") == value
        return insecure if needs else (["!"] + insecure)

    # ------------------------------------------------------------------
    # Real-time presence / anti-replay / anti-flood (shared across the hosts).
    # The compute/search behind ws_online lives in polimex.ws.mixin.
    # ------------------------------------------------------------------
    ws_enabled = fields.Boolean(
        string="Real-time Channel",
        help="Whether the permanent real-time connection is enabled for this device.",
        default=False,
    )
    ws_proto = fields.Integer(
        string="Protocol Version",
        readonly=True,
        copy=False,
        help="Real-time protocol version negotiated on the last connection.",
    )
    ws_last_seen = fields.Datetime(
        string="Last Real-time Activity",
        readonly=True,
        copy=False,
        help="Last time the device sent anything over the real-time link.",
    )
    ws_online = fields.Boolean(
        string="Real-time Online",
        compute="_compute_ws_online",
        search="_search_ws_online",
        # Also asked for a person who opens a door and not the module's record.
        compute_sudo=True,
        help="The device is currently connected in real time (activity within "
        "the last two heartbeat intervals). Computed from the time of the last "
        "real-time activity, not stored.",
    )
    ws_provision_pending = fields.Boolean(
        string="Settings Pending Delivery",
        copy=False,
        help="The real-time settings changed and will be delivered on the next "
        "check-in.",
    )
    ws_auth_fail_count = fields.Integer(
        string="Refused Messages (Wrong Key)",
        copy=False,
        help="How many real-time messages came with a wrong key within one "
        "minute of the time below; after that minute the count starts "
        "again. The administrators are told once when there are too many.",
    )
    ws_auth_fail_since = fields.Datetime(
        string="Refused Since",
        copy=False,
        help="When the first message with a wrong key of the current count came.",
    )
    # Anti-replay watermark for the secure hello: the highest `n`
    # (boot_count*65536 + seq) this device has proven; a hello with
    # n <= ws_last_n is a replay and is refused.
    # Whole numbers kept as a Float: an Integer column ends at 2^31, which a
    # device passes at its 32768th restart; a double is exact up to 2^53 and
    # the largest n is 2^48.
    ws_last_n = fields.Float(
        string="Last Proven Connection Number",
        copy=False,
        default=0,
        help="Number of the last connection the device proved with its "
        "firmware. A connection with this number or a lower one is a "
        "replay and is refused.",
    )

    @api.model
    def _ws_get_or_create(self, serial):
        """Return the single endpoint for ``serial``, creating it if absent.
        Race-safe: a concurrent create that wins the UNIQUE(serial) is caught
        and the winner is re-read. Called from the host create/write overrides
        so one serial maps to exactly one endpoint (the double-key fix)."""
        endpoint = self.sudo().search([("serial", "=", serial)], limit=1)
        if endpoint:
            return endpoint
        try:
            with self.env.cr.savepoint():
                return self.sudo().create({"serial": serial})
        except UniqueViolation as exc:  # a concurrent create won
            endpoint = self.sudo().search([("serial", "=", serial)], limit=1)
            if not endpoint:
                # Not visible in this transaction; Odoo runs it again.
                raise ConcurrencyError("the device was just written down") from exc
            return endpoint
