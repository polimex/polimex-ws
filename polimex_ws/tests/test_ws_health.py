# Polimex Holding Ltd. - https://polimex.co
"""What a device says about its own health is kept so that a person can see why
it drops out: since when it runs, why it restarted, which firmware it has."""

from datetime import timedelta

from freezegun import freeze_time

from odoo import fields
from odoo.tests import TransactionCase, tagged

NOW = fields.Datetime.to_datetime("2027-01-01 12:00:00")
HELLO = {
    "rst": 4,
    "cnt": 3,
    "img": "iCON1XX-100.1 v2.0 (g1f8c3f8)",
    "elf": "0123abcd",
    "up": 3600,
    "mem": 21800,
    "blk": 13800,
}


@tagged("post_install", "-at_install", "polimex_ws")
class TestWsHealth(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.device = cls.env["polimex.ws.endpoint"].create({"serial": "464900"})

    def _take(self, health, seconds=0, hello=False):
        with freeze_time(NOW + timedelta(seconds=seconds)):
            self.device._ws_take_health(health, hello=hello)

    def test_all_that_a_start_says_is_kept(self):
        self._take(HELLO)
        self.assertRecordValues(
            self.device,
            [
                {
                    "ws_health_at": NOW,
                    "ws_started_at": NOW - timedelta(hours=1),
                    "ws_restart_code": 4,
                    "ws_restart_reason": "fault",
                    "ws_start_count": 4,
                    "ws_image": "iCON1XX-100.1 v2.0 (g1f8c3f8)",
                    "ws_image_code": "0123abcd",
                    "ws_memory_lowest": 21800,
                    "ws_memory_block": 13800,
                }
            ],
        )

    def test_a_heartbeat_changes_only_what_it_brings(self):
        self._take(HELLO)
        self._take({"up": 3661, "mem": 20000, "blk": 12000}, 60)
        self.assertEqual(self.device.ws_memory_lowest, 20000)
        self.assertEqual(self.device.ws_memory_block, 12000)
        self.assertEqual(self.device.ws_health_at, NOW + timedelta(seconds=60))
        self.assertEqual(self.device.ws_restart_code, 4)
        self.assertEqual(self.device.ws_image_code, "0123abcd")
        self.assertEqual(
            self.device.ws_started_at,
            NOW - timedelta(hours=1),
            "one second on the way is not a new start",
        )

    def test_a_new_start_forgets_what_it_does_not_know(self):
        self._take(HELLO)
        self._take({"rst": 1, "cnt": 0, "up": 5}, 600)
        self.assertEqual(self.device.ws_restart_reason, "power")
        self.assertEqual(self.device.ws_start_count, 1, "no restart is known, not 0")
        self.assertEqual(self.device.ws_started_at, NOW + timedelta(seconds=595))
        self.assertFalse(self.device.ws_image)
        self.assertFalse(self.device.ws_memory_lowest)
        self._take({"rst": 3}, 700)
        self.assertFalse(self.device.ws_started_at, "not said, so not known")
        self.assertEqual(self.device.ws_start_count, 0)

    def test_a_restart_soon_after_the_last_one_is_seen(self):
        self._take({**HELLO, "up": 5})
        self._take({**HELLO, "cnt": 4, "up": 5}, 60)
        self.assertEqual(self.device.ws_started_at, NOW + timedelta(seconds=55))

    def test_what_a_hello_leaves_out_is_not_known(self):
        """Nothing of the last start is shown as if it were of this one, also
        when the hello has no status at all (older firmware)."""
        said = {"up": 5, "mem": 20000}
        for health, started, memory in (
            (said, NOW + timedelta(seconds=595), 20000),
            (None, False, 0),
            ("text", False, 0),
            ({"no_password": ["sdk"]}, False, 0),
        ):
            with self.subTest(health):
                self._take({**HELLO, "evt": {"c": 1, "a": 9}}, hello=True)
                self._take(health, 600, hello=True)
                self.assertFalse(self.device.ws_restart_reason)
                self.assertFalse(self.device.ws_start_count)
                self.assertFalse(self.device.ws_image)
                self.assertEqual(self.device.ws_started_at, started)
                self.assertEqual(self.device.ws_memory_lowest, memory)
                self.assertEqual(bool(self.device.ws_health_at), bool(started))
                self.assertTrue(self.device.ws_stall_at, "what it did stays")

    def test_power_lost_twice_in_two_minutes(self):
        """The count of restarts is the same after each: only the hello says
        that it is another start."""
        said = {"rst": 1, "cnt": 0, "up": 5}
        self._take(said, hello=True)
        self._take(said, 60, hello=True)
        self.assertEqual(self.device.ws_started_at, NOW + timedelta(seconds=55))

    def test_an_object_with_nothing_of_this_is_no_status(self):
        """Access control has keys of its own in the same object."""
        for health in ({"no_password": ["sdk"]}, {"foo": 1}, {"rst": "x"}):
            with self.subTest(health):
                self._take(health)
                self._take(health, hello=True)
                self.assertFalse(self.device.ws_health_at)

    def test_why_it_restarted_in_words(self):
        for code, reason in (
            (1, "power"),
            (3, "asked"),
            (4, "fault"),
            (5, "fault"),
            (6, "fault"),
            (7, "other"),
            (9, "low_voltage"),
            (14, "low_voltage"),
            (15, "fault"),
            (77, "other"),
            (0, False),
        ):
            with self.subTest(code):
                self._take({"rst": code})
                self.assertEqual(self.device.ws_restart_reason, reason)

    def test_what_is_not_a_health_object_is_passed_over(self):
        self._take(HELLO)
        for health in (None, {}, [], "text", 7, True):
            with self.subTest(health):
                self._take(health, 900)
                self.assertEqual(self.device.ws_health_at, NOW)

    def test_a_value_of_the_wrong_kind_is_one_not_known(self):
        for name, field in (
            ("rst", "ws_restart_code"),
            ("cnt", "ws_start_count"),
            ("up", "ws_started_at"),
            ("mem", "ws_memory_lowest"),
            ("blk", "ws_memory_block"),
        ):
            for value in (-1, 2**31, 1.5, "7", True, None, [1]):
                with self.subTest(name=name, value=value):
                    self._take(HELLO)
                    self._take({**HELLO, name: value})
                    self.env.flush_all()
                    self.assertFalse(self.device[field])
        for name, field, values in (
            ("img", "ws_image", ("", "x" * 32, "a\x00b", "\u0436", 5, None)),
            ("elf", "ws_image_code", ("", "0123ABCD", "0123abc", "0123abcd1", 5)),
        ):
            for value in values:
                with self.subTest(name=name, value=value):
                    self._take({**HELLO, name: value})
                    self.env.flush_all()
                    self.assertFalse(self.device[field])

    def test_the_largest_numbers_fit(self):
        top = 2**31 - 1
        self._take({"rst": top, "cnt": top - 1, "up": top, "mem": top, "blk": top})
        self.env.flush_all()
        self.assertEqual(self.device.ws_start_count, top)
        self._take({"cnt": top})
        self.env.flush_all()
        self.assertEqual(self.device.ws_start_count, top, "one more does not fit")

    def test_a_restart_by_itself_is_written_once(self):
        event = {"c": 1, "a": 40, "s": 300, "n": 2}
        self._take({**HELLO, "evt": event})
        self._take({**HELLO, "evt": {**event, "a": 100}}, 62)
        self.assertEqual(self.device.ws_stall_at, NOW - timedelta(seconds=40))
        self.assertEqual(self.device.ws_stall_seconds, 300)
        self.assertEqual(self.device.ws_stall_number, 2)
        self._take({**HELLO, "evt": {"c": 1, "a": 10}}, 900)
        self.assertEqual(self.device.ws_stall_at, NOW + timedelta(seconds=890))
        self.assertEqual(self.device.ws_stall_seconds, 0, "not said this time")
        self.assertEqual(self.device.ws_stall_number, 0)

    def test_where_the_same_event_ends(self):
        self._take({**HELLO, "evt": {"c": 1, "a": 0, "n": 1}})
        self._take({**HELLO, "evt": {"c": 1, "a": 0, "n": 2}}, 120)
        self.assertEqual(self.device.ws_stall_number, 1)
        self._take({**HELLO, "evt": {"c": 1, "a": 0, "n": 2}}, 121)
        self.assertEqual(self.device.ws_stall_number, 2)

    def test_the_two_kinds_of_events_do_not_hide_each_other(self):
        self._take({**HELLO, "evt": {"c": 2, "a": 30, "fw": "89abcdef"}})
        self._take({**HELLO, "evt": {"c": 1, "a": 30, "s": 300}})
        self._take({**HELLO, "evt": {"c": 1, "a": 0, "s": 200}}, 900)
        self._take({**HELLO, "evt": {"c": 2, "a": 92, "fw": "0000000a"}}, 60)
        self.assertEqual(self.device.ws_rollback_at, NOW - timedelta(seconds=30))
        self.assertEqual(self.device.ws_rollback_image_code, "89abcdef")
        self.assertEqual(self.device.ws_stall_at, NOW + timedelta(seconds=900))
        self.assertEqual(self.device.ws_stall_seconds, 200)

    def test_a_return_to_the_previous_firmware(self):
        self._take({**HELLO, "evt": {"c": 2, "a": 30, "fw": "89abcdef"}})
        self.assertEqual(self.device.ws_rollback_at, NOW - timedelta(seconds=30))
        self.assertEqual(self.device.ws_rollback_image_code, "89abcdef")
        self.assertFalse(self.device.ws_stall_at)
        self._take(HELLO, 60)
        self.assertEqual(
            self.device.ws_rollback_image_code, "89abcdef", "it stays written down"
        )

    def test_only_an_event_that_is_not_read_leaves_a_line_in_the_log(self):
        log = "odoo.addons.polimex_ws.models"
        with self.assertNoLogs(log, "DEBUG"):
            self._take(HELLO)
        with self.assertLogs(log, "DEBUG") as lines:
            self._take({**HELLO, "evt": {"c": 3, "a": 1}})
            self._take("text")
        self.assertEqual(len(lines.output), 2)
        for line in lines.output:
            self.assertIn("464900", line)

    def test_an_event_nobody_can_read_leaves_the_rest_good(self):
        for event in (None, 5, [], {}, {"c": 1}, {"c": 3, "a": 1}, {"c": 1, "a": -1}):
            with self.subTest(event):
                self._take({**HELLO, "evt": event})
                self.assertEqual(self.device.ws_restart_code, 4)
                self.assertFalse(self.device.ws_stall_at)
                self.assertFalse(self.device.ws_rollback_at)
