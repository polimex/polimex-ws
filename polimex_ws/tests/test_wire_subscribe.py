# Polimex Holding Ltd. - https://polimex.co
"""What a device in the field sends and reads on ``/websocket``, over a real
connection. Its firmware is not updated together with the server, so every
expected text here is what Odoo 19 answers: the same tests pass there."""

import json

from odoo.tests import tagged
from odoo.tools import file_open

from odoo.addons.polimex_ws.tests.common import CHANNELS, DeviceOnTheWire


@tagged("post_install", "-at_install", "polimex_ws")
class TestWireSubscribe(DeviceOnTheWire):
    def _numbers(self, items):
        return [item["message"]["payload"]["id"] for item in items]

    def test_a_device_hears_what_odoo_sends_it(self):
        """Byte for byte, on both of its channels."""
        ws = self._connect()
        self._reset_bus()
        self._send(ws, self._subscribe_text(0))
        for channel in CHANNELS:
            self._publish(channel, "hr_rfid.sync", {"pending_cmds": 0})
            number = self.env["bus.bus"].sudo()._bus_last_id()
            self.assertEqual(
                self._read(ws),
                '[{"id":%d,"message":{"type":"hr_rfid.sync",'
                '"payload":{"pending_cmds":0}}}]' % number,
            )

    def test_a_device_that_starts_gets_the_last_minute_and_no_old_command(self):
        """A command of an hour ago must not open a door when the power of the
        module comes back; one sent while it was connecting must arrive."""
        self._published(CHANNELS[0], 1, 3600)
        self._published(CHANNELS[0], 2, 60)
        self._published(CHANNELS[0], 3, 40)
        ws = self._connect()
        self._send(ws, self._subscribe_text(0))
        self.assertEqual(self._numbers(self._heard_until_mark(ws)), [3])

    def test_a_device_that_starts_after_a_silence_gets_nothing_old(self):
        self._published(CHANNELS[0], 1, 3600)
        ws = self._connect()
        self._send(ws, self._subscribe_text(0))
        self.assertEqual(self._heard_until_mark(ws), [])

    def test_a_device_that_comes_back_gets_all_it_missed(self):
        last = self._published(CHANNELS[0], 1, 3600)
        self._published(CHANNELS[0], 2, 1800)
        self._published(CHANNELS[0], 3, 5)
        ws = self._connect()
        self._send(ws, self._subscribe_text(last))
        self.assertEqual(self._numbers(self._heard_until_mark(ws)), [2, 3])

    def test_a_device_that_heard_everything_gets_nothing_twice(self):
        last = self._published(CHANNELS[0], 1, 5)
        ws = self._connect()
        self._send(ws, self._subscribe_text(last))
        self.assertEqual(self._heard_until_mark(ws), [])

    def test_a_device_that_remembers_another_database_gets_the_last_minute(self):
        """Its number is above every number here (a restored or a new
        database). It is not told about it: it knows no such message."""
        self._published(CHANNELS[0], 1, 3600)
        self._published(CHANNELS[0], 2, 40)
        ws = self._connect()
        self._send(ws, self._subscribe_text(4294967295))
        self.assertEqual(self._numbers(self._heard_until_mark(ws)), [2])

    def test_a_number_that_is_not_one_is_a_device_that_just_started(self):
        """The address is public: a text or a sign in place of the number does not
        end the connection with an error."""
        self._published(CHANNELS[0], 1, 3600)
        self._published(CHANNELS[0], 2, 40)
        for last in ('"5"', "true", "null", "-1"):
            with self.subTest(last):
                ws = self._connect()
                text = self._subscribe_text(0).replace('"last":0', '"last":' + last)
                self._send(ws, text)
                self.assertEqual(self._numbers(self._heard_until_mark(ws)), [2])

    def test_the_recorded_subscribe_of_newer_firmware(self):
        """Four channels in one request; the file is written by the tests of
        the firmware and never edited."""
        with file_open("polimex_ws/tests/proto4_frames_fw.json") as handle:
            texts = [f["text"] for f in json.load(handle)["frames"] if "text" in f]
        text = next(t for t in texts if '"event_name":"subscribe"' in t)
        channels = json.loads(text)["data"]["channels"]
        self.assertEqual(len(channels), 4)
        ws = self._connect()
        self._send(ws, text)
        for channel in channels:
            self.assertEqual(self._heard_until_mark(ws, channel), [])

    def test_a_browser_is_served_by_odoo_alone(self):
        """A page of Odoo 20 says ``check_outdated``: it reads the message Odoo
        has for it, and all the messages from the number it names."""
        self._published("a-page", 1, 3600)
        ws = self.websocket_connect()
        self.subscribe(ws, ["a-page"], 0)
        (item,) = json.loads(ws.recv())
        self.assertEqual(item["message"]["payload"], {"id": 1})
        ws = self.websocket_connect()
        self.subscribe(ws, ["a-page"], 4294967295, wait_for_dispatch=False)
        (item,) = json.loads(ws.recv())
        self.assertEqual(item["type"], "bus/last_id_reset")
