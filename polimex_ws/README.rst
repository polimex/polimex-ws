==================================
Polimex Secure WebSocket Transport
==================================

Shared secure-websocket transport base for Polimex devices that hold a permanent
real-time connection to Odoo over the bus (``/websocket``).

Overview
========

Both the ``hr_rfid`` Access Control application and the ``polimex_iot`` gateway
app talk to the same class of iCON1XX firmware over the same secure-websocket
wire contract (proto 3): the device holds one anonymous websocket, subscribes to
a per-device string channel whose credential is the device ``key``, and proves
firmware authenticity with an HMAC over ``s|k|n`` using a build-wide
``FW_SECRET``. Historically each app carried its own near-verbatim copy of the
ingress + auth layer (hello / HMAC / anti-replay / TOFU re-key / bus publish),
which drifted and produced a double-credential bug when both apps saw the same
physical serial.

This module extracts that transport layer into one neutral place so both apps
reuse a single implementation and a single credential per serial.

Architecture
============

* ``polimex.ws.mixin`` (AbstractModel) - the shared transport + auth methods
  (secure hello with HMAC / anti-replay / TOFU key adoption, inbound dispatch,
  bus publish, presence, channel lifecycle). Each host model adds it to
  ``_inherit`` and implements a small set of domain hooks.
* ``polimex.ws.endpoint`` - the one credential/presence row per physical serial;
  both host models delegate to it via ``_inherits`` so a serial maps to exactly
  one key.
* ``polimex.ws.identity`` - the device's own approved key and the keys of its
  current connection (protocol version 4). The keys are closed to every user, and
  nothing on the records people edit leads to them.
* ``lib/proto4.py`` - how version 4 signs a message; pure functions, checked
  against ``tests/proto4_vectors.json``, which the firmware tests read too.
* ``ir.websocket`` - each app takes its own messages from the connection; this
  module makes sure that every message is judged anew, and only once.

Configuration
=============

The module has no screen of its own. It is installed with the Access Control
or the IoT app, which need it. Three system parameters (Settings > Technical >
System Parameters, developer mode) set it up for the whole database:

#. ``polimex_ws.ws_fw_secret`` - the firmware secret of the Polimex build. While
   it is empty, a device is accepted without the check that its firmware is
   genuine, and a warning is written to the log at every connection; set it on
   every production database.
#. ``polimex_ws.ws_hb_interval`` - how often, in seconds, a device reports that it
   is alive over the real-time connection (60 when not set).

#. ``polimex_ws.trusted_lan`` - set it to ``True`` only when the devices reach
   Odoo without https inside a closed network. Otherwise a device's key that
   comes over an unprotected connection is not taken.

Behind a proxy Odoo sees that a connection is https only with ``proxy_mode``
switched on in its configuration file.

The older names ``hr_rfid.*`` and ``polimex_iot.*`` of the first two parameters
are still read, so a database set up before this module keeps working.

Usage
=====

Nothing is done here by hand. A module or an IoT gateway with the real-time
channel switched on (on its record in the Access Control or the IoT app)
connects by itself; its record there shows whether it is online and when it
was last heard. A device with newer firmware also says since when it has been
running, why it last restarted, which exact firmware it has and how much memory it
has left; this is shown on its record. A device whose
messages keep coming with a wrong key is refused, and the administrators are
told once.

When a device record is made anew - an administrator deletes it and adds it
again, or a test database is recreated from production - the new record has no
key yet while the device may still be connected. Odoo then asks the device to
introduce itself again; the device proves itself with its firmware secret, its
key is taken over and it is back online within seconds, without anyone
restarting it.

Devices with newer firmware (protocol version 4) have a key of their own. A
person approves it once, on the device's record; until then the device is
refused and tries again every few minutes. From then on it works only with that
key: neither another device with the same serial number nor the same device
taken back to older firmware is let in, until a person asks for a new key. A
device with newer firmware then waits for approval again; one with older firmware
connects as before.

One device has one key for the whole database. When it has records in more than
one company, only a person who works in all of them may approve or change the key.

The connection of a device can be changed only by a person who may change the
device itself, on its record in the Access Control or the IoT app. The
connection, with the key of a device with older firmware, is seen only by people
who may open the record of the device.

When the record of a connected device with newer firmware is archived, or taken
back from the archive, Odoo asks the device to introduce itself again. If the
other app still uses the device, it stays connected for that app.

A device that calls without the approved key, or without https, is not let in; its
record says why, and what to do about it.

A device nobody has added yet waits to be added for a week after its last call.
At most 200 such devices are kept, 20 from one internet address.

Independence
============

This module depends only on Odoo core (``mail``, ``bus``). It references neither
Access Control nor IoT. Both domain modules depend on this one; neither depends
on the other - the two remain fully independent functions sharing only transport.

Credits
=======

* Polimex Holding Ltd. <https://polimex.co>
