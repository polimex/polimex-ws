# Polimex Holding Ltd. - https://polimex.co
"""Signing of the device real-time channel, protocol version 4.

Pure functions, no Odoo and no database: what is signed, how it is written
before signing, and how a signature is checked. The firmware implements the
same functions; the two are held together by one file of worked examples
(``tests/proto4_vectors.json``) that both test suites read.

Specification: ``ODOO_BUS_PROTO4_SPEC_DRAFT.md`` in the firmware repository,
sections S4 (hello) and S5 (frames, channel).

No key ever travels to the device. Anybody may listen on a bus channel whose
name they know (core ``ir.websocket._prepare_subscribe_data`` checks only that
the name is text), and the first channel of a device is made of its serial and
its short key. So the session key and the name of the device's own channel are
worked out on both sides from the secret only they hold.

Keys travel as 64 lowercase hex characters and are used as the 32 BYTES those
characters stand for - never as the text itself. A key that is not exactly
that is refused, so the two sides cannot disagree about it silently.

The device signs one more input with its secret, for itself only: its random
number, from a text that starts with ``polimex-nonce|``. Nothing here may be
signed with that secret from a text that starts so.
"""

import hashlib
import hmac
import json
import re

KEY_HEX_LEN = 64
SIG_HEX_LEN = 16
CHANNEL_KEY_HEX_LEN = 16
CHECK_CODE_LEN = 8
# Random numbers of a connection: the device's own and the server's answer.
NONCE_HEX_LEN = 32
SERVER_NONCE_HEX_LEN = 32
# The frame counter is an unsigned 32-bit number on the device.
COUNTER_MAX = 2**32 - 1
# Whole numbers both sides hold exactly (RFC 8785, Appendix B).
SAFE_INTEGER_MAX = 2**53 - 1
# Objects and lists inside one another in a signed frame, the frame included.
# The device reads no deeper and drops such a frame without a word.
DEPTH_MAX = 8

_KEY_RE = re.compile(r"[0-9a-f]{%d}" % KEY_HEX_LEN)
_NONCE_RE = re.compile(r"[0-9a-f]{%d}" % NONCE_HEX_LEN)


def valid_key(value):
    """Whether ``value`` is written the way a key travels."""
    return isinstance(value, str) and bool(_KEY_RE.fullmatch(value))


def valid_nonce(value):
    """Whether ``value`` is written the way a device writes its random number."""
    return isinstance(value, str) and bool(_NONCE_RE.fullmatch(value))


def key_bytes(key_hex):
    """The 32 bytes behind a key written as 64 lowercase hex characters."""
    if not valid_key(key_hex):
        raise ValueError("a key is exactly 64 lowercase hex characters")
    return bytes.fromhex(key_hex)


def _write_text(text):
    # The device keeps text the way C does and would silently lose what comes
    # after a zero character, so a signed frame has none.
    if "\0" in text:
        raise ValueError("a signed frame cannot carry the zero character")
    # json.dumps escapes exactly what RFC 8785 section 3.2.2.2 asks for once
    # it is told to leave the other characters as they are.
    return json.dumps(text, ensure_ascii=False)


def _write(value, out):
    if value is None:
        out.append("null")
    elif value is True:
        out.append("true")
    elif value is False:
        out.append("false")
    elif isinstance(value, int):
        if abs(value) > SAFE_INTEGER_MAX:
            raise ValueError("number out of the range both sides hold exactly")
        out.append(str(value))
    elif isinstance(value, str):
        out.append(_write_text(value))
    elif isinstance(value, list | tuple):
        out.append("[")
        for index, item in enumerate(value):
            if index:
                out.append(",")
            _write(item, out)
        out.append("]")
    elif isinstance(value, dict):
        if not all(isinstance(name, str) for name in value):
            raise ValueError("a property name must be text")
        out.append("{")
        # By UTF-16 code units (RFC 8785 section 3.2.3), which is not the order
        # Python sorts text in once a name has a character above U+FFFF.
        # "surrogatepass": a broken name reaches the one refusal in canonical().
        names = sorted(value, key=lambda n: n.encode("utf-16-be", "surrogatepass"))
        for index, name in enumerate(names):
            if index:
                out.append(",")
            out.append(_write_text(name))
            out.append(":")
            _write(value[name], out)
        out.append("}")
    else:
        # A fraction is written differently by Python and by the device, so a
        # signed frame carries whole numbers only (specification S5).
        raise ValueError(
            "a signed frame cannot carry a value of type %s" % type(value).__name__
        )


def canonical(value):
    """The one byte form of ``value`` that both sides sign (RFC 8785).

    Raises ``ValueError`` for what has no such form here: a fraction, a number
    beyond the exact range, half of a surrogate pair, the zero character,
    nesting too deep.
    """
    out = []
    try:
        _write(value, out)
        return "".join(out).encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("the text is not valid Unicode") from exc
    except RecursionError as exc:
        raise ValueError("the frame is nested too deep") from exc


def _hmac_hex(key_hex, message):
    return hmac.new(key_bytes(key_hex), message, hashlib.sha256).hexdigest()


def hello_auth(device_secret, serial, nonce):
    """Proof of the device's own secret in a hello (S4)."""
    return _hmac_hex(device_secret, ("%s|%s" % (serial, nonce)).encode("utf-8"))


def check_hello_auth(device_secret, serial, nonce, auth):
    """Whether ``auth`` proves ``device_secret`` for this serial and nonce."""
    return _same(hello_auth(device_secret, serial, nonce), auth)


def channel_key(device_secret, serial, nonce):
    """Last part of the name of the channel only this device can name.

    Made from the device's own random number, so the device knows it before it
    says hello and subscribes once.
    """
    message = "channel|%s|%s" % (serial, nonce)
    return _hmac_hex(device_secret, message.encode("utf-8"))[:CHANNEL_KEY_HEX_LEN]


def session_key(device_secret, serial, nonce, server_nonce):
    """The key of one connection, from both random numbers.

    A recorded hello sent again gets a new server number, and without the
    secret nobody can work out the key that goes with it.
    """
    message = "session|%s|%s|%s" % (serial, nonce, server_nonce)
    return _hmac_hex(device_secret, message.encode("utf-8"))


def check_code(device_secret, serial):
    """Short code of a key, the same on the screen of Odoo and on the device's
    own page. It does not reveal the key, which enters it as text."""
    text = "polimex-enroll|%s|%s" % (serial, device_secret)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:CHECK_CODE_LEN]


def _check_limits(value, depth=1):
    """Refuse what the device would not read: it takes names in ASCII only and
    a limited depth, and drops the rest without a word."""
    if not isinstance(value, dict | list | tuple):
        return
    if depth > DEPTH_MAX:
        raise ValueError("the frame is nested too deep")
    if isinstance(value, dict):
        if not all(isinstance(name, str) and name.isascii() for name in value):
            raise ValueError("a property name must be ASCII text")
        value = value.values()
    for item in value:
        _check_limits(item, depth + 1)


def within_limits(data):
    """Whether a received frame keeps the limits both sides agreed on."""
    try:
        _check_limits(data)
    except ValueError:
        return False
    return True


def frame_sig(session_key, data):
    """Signature of a frame: everything in ``data`` except ``sig`` itself."""
    unsigned = {name: value for name, value in data.items() if name != "sig"}
    _check_limits(unsigned)
    return _hmac_hex(session_key, canonical(unsigned))[:SIG_HEX_LEN]


def valid_counter(value):
    """Whether ``value`` can be a frame counter (``True`` is not a number)."""
    return type(value) is int and 0 <= value <= COUNTER_MAX


def sign_frame(session_key, data, counter):
    """A copy of ``data`` with its counter and signature added."""
    if not valid_counter(counter):
        raise ValueError("the frame counter is out of range")
    frame = dict(data, m=counter)
    frame["sig"] = frame_sig(session_key, frame)
    return frame


def check_frame(session_key, data):
    """Whether a received frame is signed with ``session_key``.

    Never raises for what the frame holds: it comes from the network. Says
    nothing about the frame being repeated - that is the counter's part, kept
    by the caller.
    """
    if not isinstance(data, dict) or not valid_counter(data.get("m")):
        return False
    try:
        expected = frame_sig(session_key, data)
    except ValueError:
        # Checked here and not left to the frame: a stored key of the wrong
        # form is our defect and must not read as a badly signed frame.
        key_bytes(session_key)
        return False
    return _same(expected, data.get("sig"))


def _same(expected, received):
    if not isinstance(received, str) or not received.isascii():
        return False
    return hmac.compare_digest(expected, received)
