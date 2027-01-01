# Polimex Holding Ltd. - https://polimex.co
"""The connection of one device (``polimex.ws.endpoint``).

ONE row per serial number. Both host models (``hr.rfid.webstack`` and
``polimex.iot.gateway``) hand their connection over to it with ``_inherits``, so
a device that serves access control AND a tunnel to serial devices is online, or
not, for both.

What the device is for people (name, company, controllers, wired devices) stays on
the host records; its secret is in ``polimex.ws.identity``. The row inherits
``polimex.ws.mixin`` for the presence; the messages are served by the hosts.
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

    # Not required: a host made by hand may have no serial number yet and gets a
    # connection of its own. The constraint below is the index too.
    serial = fields.Char(
        string="Serial number",
        help="The physical device serial this credential belongs to.",
    )
    _serial_uniq = models.Constraint(
        "UNIQUE(serial)", "A websocket endpoint for this serial already exists."
    )

    # Empty, never 0000, for a new device: 0000 is no key. The short key names the
    # public channel of the device and is its key over HTTP (Access Control).
    key = fields.Char(
        size=4,
        index=True,
        default=False,
        help="Short key the device gives when it reports without a real-time "
        "connection. Blank or 0000 = the device is not protected yet. The "
        "real-time connection has a key of its own, which a person approves.",
    )
    ws_needs_provisioning = fields.Boolean(
        string="Needs provisioning",
        compute="_compute_ws_needs_provisioning",
        search="_search_ws_needs_provisioning",
        help="The device has no short key yet (blank or 0000), so what it reports "
        "without a real-time connection is not protected. Computed from the short "
        "key, not stored.",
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
        help="Whether a person approved the device's own key. The device works "
        "in real time only after that. Computed from the key record of the "
        "device, not stored.",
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
    ws_other_version = fields.Boolean(
        string="Firmware Does Not Match",
        compute="_compute_ws_key_state",
        compute_sudo=True,
        help="The device calls with a firmware that does not match this Odoo and is "
        "not let in: update its firmware, or Odoo when the firmware is already the "
        "newest one. Computed from the key record of the device, not stored.",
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
            reason = identity._refused_now_for()
            rec.ws_wrong_key = reason == "wrong_key"
            # A key that waits for approval is what the device needs now.
            rec.ws_open_connection = reason == "open_connection" and not waiting
            rec.ws_other_version = reason == "other_version" and not waiting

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
        elevated rights for them. A record the system wrote down by itself, for
        a device whose key nobody has approved, belongs to no company's people."""
        if not is_person(self.env.user):
            return
        companies = self.env["res.company"].sudo()
        approved = bool(self._ws_identity().device_secret)
        for hosts in self._ws_hosts():
            if "company_id" in hosts._fields:
                taken = hosts.filtered(
                    lambda h: approved or h.active or is_person(h.create_uid)
                )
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
    def _access_domain(self, operation):
        """A person finds and reads the connections of the devices they may
        open. Creating and changing are open to every employee here, see
        `_ws_check_writer`; only an administrator deletes. A device being added is not there yet when Odoo asks
        about its connection: `polimex.ws.mixin.create` answers for it."""
        domain = super()._access_domain(operation)
        if operation != "read":
            return domain
        # Not Domain.FALSE: whoever works with no devices finds none, and is not
        # stopped with an error on the page of something else.
        readable = Domain("id", "in", [0])
        for model in self._ws_host_models():
            hosts = model.sudo(False)
            if hosts.has_access("read"):
                query = hosts._search([])
                link = hosts._field_to_sql(hosts._table, "endpoint_id", query)
                readable |= Domain("id", "in", query.subselect(link))
        return domain & readable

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
    # Presence and refused messages, shared by the hosts.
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
        help="Version of the real-time protocol the device last connected with.",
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

    @api.model
    def _ws_get_or_create(self, serial):
        """Return the single endpoint for ``serial``, creating it if absent.
        When another transaction creates it at the same moment, that one is
        taken."""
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
