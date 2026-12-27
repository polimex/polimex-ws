# Polimex Holding Ltd. - https://polimex.co
"""The compare of a key or a signature that came from the network.

It answers yes or no for whatever came, and never raises: the compare in
constant time refuses to work on letters outside ASCII, and an error there is
outside the place that takes care of a bad message: it would be neither
answered nor counted, with a traceback in the log for each."""

from odoo.tests import BaseCase, tagged

from odoo.addons.polimex_ws.models.ws_mixin import (
    same_credential,
    serial_can_be_looked_up,
)


@tagged("post_install", "-at_install", "polimex_ws")
class TestSameCredential(BaseCase):
    def test_letters_of_either_case_are_the_same_key(self):
        self.assertTrue(same_credential("9F3A", "9f3a"))
        self.assertTrue(same_credential("9f3a", "9F3A"))

    def test_another_key_is_another_key(self):
        for received in ("9F3B", "9F3", "9F3A0", ""):
            with self.subTest(received):
                self.assertFalse(same_credential("9F3A", received))

    def test_letters_no_key_has_are_never_the_key(self):
        """Also where their upper case is a plain letter: the dotless i
        becomes I."""
        for stored, received in (
            ("9F3A", "\u00e9"),
            ("9F3A", "\ud800"),
            ("I", "\u0131"),
            ("SS", "\u00df"),
            ("\u00e9", "\u00e9"),
            ("\u00e9", "9F3A"),
        ):
            with self.subTest(stored=stored, received=received):
                self.assertFalse(same_credential(stored, received))

    def test_a_serial_number_the_database_cannot_look_for(self):
        for serial, usable in (
            ("470001", True),
            (470001, True),
            ("A0B1", True),
            ("470\x00001", False),
            ("\ud800", False),
            ("\u00e9", False),
        ):
            with self.subTest(serial=serial):
                self.assertEqual(serial_can_be_looked_up(serial), usable)
