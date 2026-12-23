# Polimex Holding Ltd. - https://polimex.co
"""Signing of protocol version 4 against worked examples made outside this code.

``proto4_vectors.json`` is made by node (its own JSON writer and hashes) and is
read by the firmware tests too. The order of names comes from the example in
RFC 8785, section 3.2.3.
"""

import json
from unittest.mock import patch

from odoo.tests import BaseCase, tagged
from odoo.tools import file_open

from odoo.addons.polimex_ws.lib import proto4


@tagged("post_install", "-at_install", "polimex_ws")
class TestProto4Signing(BaseCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with file_open("polimex_ws/tests/proto4_vectors.json") as handle:
            cls.vectors = json.load(handle)
        cls.session = cls.vectors["session_key"]
        cls.secret = cls.vectors["device_secret"]

    def test_worked_examples(self):
        self.assertTrue(self.vectors["frames"])
        for example in self.vectors["frames"]:
            with self.subTest(example["name"]):
                data = example["data"]
                self.assertEqual(
                    proto4.canonical(data), example["canonical"].encode("utf-8")
                )
                signed = proto4.sign_frame(self.session, data, data["m"])
                self.assertEqual(signed["sig"], example["sig"])
                self.assertTrue(proto4.check_frame(self.session, signed))
        session = self.vectors["session"]
        self.assertEqual(
            proto4.session_key(
                self.secret, session["s"], session["nonce"], session["snonce"]
            ),
            self.session,
        )
        self.assertTrue(self.vectors["hello"])
        for hello in self.vectors["hello"]:
            self.assertEqual(
                proto4.hello_auth(self.secret, hello["s"], hello["nonce"]),
                hello["auth"],
            )
            self.assertEqual(
                proto4.channel_key(self.secret, hello["s"], hello["nonce"]),
                hello["channel_key"],
            )

    def test_the_check_code_is_the_one_on_the_device(self):
        example = self.vectors["check_code"]
        self.assertEqual(proto4.check_code(self.secret, "463636"), example["code"])

    def test_order_of_names_is_the_one_in_the_rfc(self):
        names = ["\u20ac", "\r", "\ufb33", "1", "\U0001f600", "\u0080", "\u00f6"]
        written = proto4.canonical(dict.fromkeys(names, 0)).decode("utf-8")
        self.assertEqual(
            list(json.loads(written)),
            ["\r", "1", "\u0080", "\u00f6", "\u20ac", "\U0001f600", "\ufb33"],
        )

    def test_a_changed_frame_is_refused(self):
        frame = proto4.sign_frame(
            self.session, {"t": "tn", "s": "463636", "sid": 31}, 5
        )
        self.assertTrue(proto4.check_frame(self.session, frame))
        for change in (
            {"sid": 32},
            {"m": 6},
            {"s": "463637"},
            {"extra": 1},
            {"sig": frame["sig"][:-1]},
            {"sig": frame["sig"].upper() + " "},
            {"sig": ""},
            {"sig": None},
            {"sig": 0},
            {"sig": "\u0430" * 16},
        ):
            with self.subTest(change):
                self.assertFalse(
                    proto4.check_frame(self.session, dict(frame, **change))
                )
        without = {name: value for name, value in frame.items() if name != "sid"}
        self.assertFalse(proto4.check_frame(self.session, without))
        self.assertFalse(proto4.check_frame("0" * 64, frame), "another session's key")

    @staticmethod
    def _too_deep():
        deep = {}
        for _level in range(100000):
            deep = {"a": deep}
        return deep

    def test_what_the_two_sides_could_write_differently_is_not_signed(self):
        for name, value in (
            ("a fraction", 21.5),
            ("a whole number written as a fraction", 1.0),
            ("above the exact range", 2**53),
            ("below the exact range", -(2**53)),
            ("half of a surrogate pair", "\udead"),
            ("the same in a name", {"\udead": 1}),
            ("a name that is not text", {1: 1}),
            ("nested too deep", self._too_deep()),
            ("raw bytes", b"\x01"),
            ("the zero character", "a\0b"),
            ("the same in a name", {"a\0b": 1}),
        ):
            with self.subTest(name), self.assertRaises(ValueError):
                proto4.canonical({"value": value})

    def test_what_the_device_would_not_read_is_not_signed(self):
        """Its limits: names in ASCII, eight objects or lists in one another."""

        def nested(levels):
            value = 1
            for level in range(levels):
                value = [value] if level % 2 else {"a": value}
            return value

        sign = proto4.sign_frame
        frame = sign(self.session, {"value": nested(7)}, 1)
        self.assertTrue(proto4.check_frame(self.session, frame))
        for name, value in (
            ("nine levels", nested(8)),
            ("a name in Cyrillic", {"\u0438\u043c\u0435": 1}),
            ("the same inside a list", [{"\u0438\u043c\u0435": 1}]),
        ):
            with self.subTest(name), self.assertRaises(ValueError):
                sign(self.session, {"value": value}, 1)
        frame = sign(self.session, {"value": "\u0438\u043c\u0435"}, 1)
        self.assertTrue(proto4.check_frame(self.session, frame), "a text may be in it")

    def test_what_is_beyond_the_limits_is_not_taken_either(self):
        """However well it is signed; and it is told from a wrong signature."""
        for value in ([[[[[[[[1]]]]]]]], {"\u0438\u043c\u0435": 1}):
            with self.subTest(value):
                with patch.object(proto4, "_check_limits"):
                    frame = proto4.sign_frame(self.session, {"value": value}, 1)
                    self.assertTrue(proto4.check_frame(self.session, frame))
                self.assertFalse(proto4.within_limits(frame))
                self.assertFalse(proto4.check_frame(self.session, frame))

    def test_frames_that_no_side_takes(self):
        """Signed correctly, but one of the two sides cannot read them."""
        self.assertTrue(self.vectors["never_taken"])
        for example in self.vectors["never_taken"]:
            with self.subTest(example["name"]):
                data = json.loads(example["raw"])
                self.assertFalse(proto4.check_frame(self.session, data))

    def test_input_from_the_network_is_refused_without_an_error(self):
        deep = self._too_deep()
        for data in (
            None,
            [],
            "text",
            {},
            {"m": 1},
            {"m": 1, "sig": "0" * 16, "temp": 21.5},
            {"m": 1, "sig": "0" * 16, "big": 2**53},
            {"m": 1, "sig": "0" * 16, "text": "\udead"},
            {"m": 1, "sig": "0" * 16, "\udead": 1},
            {"m": 1, "sig": "0" * 16, "deep": deep},
            {"m": True, "sig": "0" * 16},
            {"m": "1", "sig": "0" * 16},
            {"m": 1.0, "sig": "0" * 16},
            {"m": -1, "sig": "0" * 16},
            {"m": 2**32, "sig": "0" * 16},
        ):
            self.assertFalse(proto4.check_frame(self.session, data))

    def test_a_key_of_the_wrong_form_is_our_error_not_a_bad_frame(self):
        frame = proto4.sign_frame(self.session, {"t": "hb"}, 1)
        for key in (None, "", "ab", self.session.upper(), self.session + "\n"):
            with self.subTest(key), self.assertRaises(ValueError):
                proto4.check_frame(key, frame)

    def test_a_hello_proves_only_its_own_serial_and_nonce(self):
        auth = proto4.hello_auth(self.secret, "463636", "0123456789abcdef")
        check = proto4.check_hello_auth
        self.assertTrue(check(self.secret, "463636", "0123456789abcdef", auth))
        self.assertFalse(check(self.secret, "463637", "0123456789abcdef", auth))
        self.assertFalse(check(self.secret, "463636", "0123456789abcdee", auth))
        self.assertFalse(check(self.session, "463636", "0123456789abcdef", auth))
        self.assertFalse(check(self.secret, "463636", "0123456789abcdef", None))

    def test_a_frame_is_not_signed_with_a_counter_out_of_range(self):
        for counter in (-1, 2**32, None, True, "1"):
            with self.subTest(counter), self.assertRaises(ValueError):
                proto4.sign_frame(self.session, {"t": "hb"}, counter)
