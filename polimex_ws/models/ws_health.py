# Polimex Holding Ltd. - https://polimex.co
"""What a device says about its own health, kept once per device.

The device sends the same ``health`` object with its hello, with its heartbeat
and with the heartbeat over HTTP. A value it does not know is left out, and a
message without the object is a good one. What a hello says holds for the whole
start of the device; a heartbeat over the channel brings only what has changed
since, so what it leaves out stays as it was.

It is written to the shared row of the device and not through the record of an
app, which may refresh a screen at each of its changes.
"""

import logging
import re
from datetime import timedelta

from odoo import api, fields, models

_logger = logging.getLogger(__name__)

INT4_MAX = 2**31 - 1
# What is said once for a start of the device. Over HTTP there is no hello: an
# object with any of them speaks for the whole start, as a hello does.
OF_THE_START = ("rst", "cnt", "img", "elf")
# The start is worked out from "running for N seconds"; the time a message
# travels moves it back and forth.
SAME_START = timedelta(minutes=2)
# The device repeats an event until it knows it was taken, and sends it over
# HTTP as well.
SAME_EVENT = timedelta(minutes=2)
EVENT_STALL = 1
EVENT_ROLLBACK = 2

_IMAGE_RE = re.compile(r"[\x20-\x7e]{1,31}")
_BUILD_RE = re.compile(r"[0-9a-f]{8}")

# The numbers of esp_reset_reason() in ESP-IDF (esp_system.h). 7 is left to
# "other": the button of the device after a firmware load by cable gives it too.
RESTART_REASONS = {
    1: "power",
    3: "asked",
    4: "fault",
    5: "fault",
    6: "fault",
    9: "low_voltage",
    14: "low_voltage",
    15: "fault",
}


def _number(values, name):
    """A whole number the database can hold, otherwise None."""
    value = values.get(name)
    return value if type(value) is int and 0 <= value <= INT4_MAX else None


def _text(values, name, pattern):
    value = values.get(name)
    return value if isinstance(value, str) and pattern.fullmatch(value) else None


class PolimexWsEndpoint(models.Model):
    _inherit = "polimex.ws.endpoint"

    ws_health_at = fields.Datetime(
        string="Status Received",
        readonly=True,
        copy=False,
        help="When the device last told about its own status. Empty when its "
        "firmware does not send it.",
    )
    ws_started_at = fields.Datetime(
        string="Running Since",
        readonly=True,
        copy=False,
        help="When the device last started, worked out from how long it says it "
        "has been running.",
    )
    ws_restart_code = fields.Integer(
        string="Restart Code",
        readonly=True,
        copy=False,
        help="The number the device gives for its last restart (the reset reason of "
        "ESP-IDF), for the technical support. 0 when it does not know it.",
    )
    ws_restart_reason = fields.Selection(
        [
            ("power", "Power was switched on"),
            ("asked", "Restarted by command or by its own program"),
            ("fault", "Fault in the program"),
            ("low_voltage", "Supply voltage too low"),
            ("other", "Another reason"),
        ],
        string="Last Restart",
        compute="_compute_ws_restart_reason",
        help="Why the device last started. Supply voltage too low points to its power "
        "supply; a fault in the program is for the technical support. Computed from "
        "the restart code, not stored.",
    )
    # One more than the restarts the device counts: no restart yet is a known
    # value, and a number field cannot tell it from an unknown one.
    ws_start_count = fields.Integer(
        string="Starts Since Power-On",
        readonly=True,
        copy=False,
        help="How many times the device has started since its power was switched on. "
        "1 means it has not restarted. 0 when it does not know the number.",
    )
    ws_image = fields.Char(
        string="Firmware Build",
        readonly=True,
        copy=False,
        help="The exact firmware that runs on the device, e.g. "
        "iCON1XX-100.1 v2.0 (g1f8c3f8).",
    )
    ws_image_code = fields.Char(
        string="Build Code",
        readonly=True,
        copy=False,
        help="Short code of the firmware file. Two devices with the same code run the "
        "very same firmware.",
    )
    ws_memory_lowest = fields.Integer(
        string="Lowest Free Memory (bytes)",
        readonly=True,
        copy=False,
        help="The least free memory the device has had since it started, in bytes. 0 "
        "when it does not know it.",
    )
    ws_memory_block = fields.Integer(
        string="Largest Free Block (bytes)",
        readonly=True,
        copy=False,
        help="The smallest size the largest free piece of memory has had since the "
        "device started, in bytes. It is measured at certain moments only, so it "
        "may be above the lowest free memory. 0 when it does not know it.",
    )
    ws_stall_at = fields.Datetime(
        string="Restarted by Itself",
        readonly=True,
        copy=False,
        help="When the device last restarted by itself because it had stopped asking "
        "its controllers.",
    )
    ws_stall_seconds = fields.Integer(
        string="Without Asking Controllers (seconds)",
        readonly=True,
        copy=False,
        help="How long the device had not been asking its controllers before it "
        "restarted by itself, in seconds.",
    )
    ws_stall_number = fields.Integer(
        string="Restarts by Itself",
        readonly=True,
        copy=False,
        help="Which restart of this kind in a row the last one was.",
    )
    ws_rollback_at = fields.Datetime(
        string="Returned to Previous Firmware",
        readonly=True,
        copy=False,
        help="When the device last went back to its previous firmware by itself, after "
        "the newer one had failed several times.",
    )
    ws_rollback_image_code = fields.Char(
        string="Build Code It Left",
        readonly=True,
        copy=False,
        help="Short code of the firmware the device left when it went back to the "
        "previous one.",
    )

    @api.depends("ws_restart_code")
    def _compute_ws_restart_reason(self):
        for rec in self:
            code = rec.ws_restart_code
            # Never the number 0 itself: Odoo 20 takes no such value for a selection.
            rec.ws_restart_reason = (
                RESTART_REASONS.get(code, "other") if code else False
            )

    def _ws_keep_health(self, health, hello):
        """Write down the object; the event in it when it is a new one."""
        self.ensure_one()
        now = fields.Datetime.now()
        restarts = _number(health, "cnt")
        starts = None if restarts is None else min(restarts + 1, INT4_MAX)
        said = {
            "ws_restart_code": _number(health, "rst"),
            "ws_start_count": starts,
            "ws_image": _text(health, "img", _IMAGE_RE),
            "ws_image_code": _text(health, "elf", _BUILD_RE),
            "ws_memory_lowest": _number(health, "mem"),
            "ws_memory_block": _number(health, "blk"),
            "ws_started_at": self._ws_start_of(health, starts, now, hello),
        }
        event = self._ws_event_of(health, now)
        if all(value is None for value in said.values()) and event is None:
            # Nothing of it is known. An app may have keys of its own in it.
            if not hello or not self.ws_health_at:
                return {}
            now = False
        whole = hello or any(name in health for name in OF_THE_START)
        vals = {
            field: value or False
            for field, value in said.items()
            if whole or value is not None
        }
        event = event or {}
        self.write({"ws_health_at": now, **vals, **event})
        return event

    def _ws_start_of(self, health, starts, now, hello):
        """When the device started; None when it does not say. Between two
        hellos it stays as it is while it is the same start."""
        running = _number(health, "up")
        if running is None:
            return None
        started, known = now - timedelta(seconds=running), self.ws_started_at
        same_count = starts is None or starts == self.ws_start_count
        if hello or not known or not same_count or abs(known - started) > SAME_START:
            return started
        return known

    def _ws_event_of(self, health, now):
        """The values of the event in the object: empty when it is written down
        already, None when there is none."""
        event = health.get("evt")
        if event is None:
            return None
        event = event if isinstance(event, dict) else {}
        kind, ago = _number(event, "c"), _number(event, "a")
        if kind not in (EVENT_STALL, EVENT_ROLLBACK) or ago is None:
            _logger.debug(
                "WS: %s tells of an event of kind %s that is not read",
                self.serial,
                kind,
            )
            return None
        happened = now - timedelta(seconds=ago)
        known = self.ws_stall_at if kind == EVENT_STALL else self.ws_rollback_at
        if known and abs(known - happened) <= SAME_EVENT:
            return {}
        if kind == EVENT_STALL:
            return {
                "ws_stall_at": happened,
                "ws_stall_seconds": _number(event, "s") or 0,
                "ws_stall_number": _number(event, "n") or 0,
            }
        return {
            "ws_rollback_at": happened,
            "ws_rollback_image_code": _text(event, "fw", _BUILD_RE) or False,
        }
