==================================
Polimex Secure WebSocket Transport
==================================

Shared secure-websocket transport base for Polimex devices that hold a permanent
real-time connection to Odoo over the bus (``/websocket``).

Overview
========

The ``hr_rfid`` Access Control application and the ``polimex_iot`` gateway app talk
to the same iCON1XX devices over the same connection. A device holds one websocket
and has a secret of its own. It proves that secret when it introduces itself, and
every message after that is signed and numbered, in both directions. A device that
serves both apps has one connection and one key.

The messages are described in ``docs/odoo-bus/ODOO_BUS_PROTOCOL_SPEC.md`` of the
firmware repository (version 1). A device that introduces itself with another
version is told which one this server speaks.

Architecture
============

* ``polimex.ws.mixin`` (AbstractModel) - the shared transport + auth methods
  (the hello, inbound dispatch, bus publish, presence, channel lifecycle). Each
  host model adds it to
  ``_inherit`` and implements a small set of domain hooks.
* ``polimex.ws.endpoint`` - the one connection row per physical serial;
  both host models delegate to it via ``_inherits``.
* ``polimex.ws.identity`` - the device's own approved key and the keys of its
  current connection. The keys are closed to every user, and
  nothing on the records people edit leads to them.
* ``lib/signing.py`` - how a message is signed; pure functions, checked against
  ``tests/wire_vectors.json``, which the firmware tests read too.
* ``tests/common.py`` - the device on the other end, for the tests of the apps.
* ``ir.websocket`` - each app takes its own messages from the connection; this
  module makes sure that every message is judged anew, and only once.

Configuration
=============

The module has no screen of its own. It is installed with the Access Control
or the IoT app, which need it. Two system parameters (Settings > Technical >
System Parameters, developer mode) set it up for the whole database:

#. ``polimex_ws.ws_hb_interval`` - how often, in seconds, a device reports that it
   is alive over the real-time connection: from 30 to 240, 60 when not set.
#. ``polimex_ws.trusted_lan`` - set it to ``True`` only when the devices reach
   Odoo without https inside a closed network. Otherwise a device's key that
   comes over an unprotected connection is not taken.

Behind a proxy Odoo sees that a connection is https only with ``proxy_mode``
switched on in its configuration file.

Usage
=====

Nothing is done here by hand. A module or an IoT gateway with the real-time
channel switched on (on its record in the Access Control or the IoT app)
connects by itself; its record there shows whether it is online and when it
was last heard. It also says since when it has been running, why it last restarted, which exact firmware it has and how much memory it
has left; this is shown on its record. A device whose
messages keep coming with a wrong key is refused, and the administrators are
told once.

Each device has a key of its own. A person approves it once, on the device's
record; until then the device is refused and tries again every few minutes. From
then on it works only with that key: another device with the same serial number is
not let in, until a person asks for a new key. The device then waits for approval
again. The same happens when its record is deleted and added again.

One device has one key for the whole database. When it has records in more than
one company, only a person who works in all of them may approve or change the key.

The connection of a device can be changed only by a person who may change the
device itself, on its record in the Access Control or the IoT app. The
connection is seen only by people who may open the record of the device.

When the record of a connected device is archived, or taken back
from the archive, Odoo asks the device to introduce itself again. If the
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
