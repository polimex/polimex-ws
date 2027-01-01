---
id: polimex_ws
title: Polimex Secure WebSocket Transport
module: polimex_ws
module_version: 20.0.1.9.1
odoo_version: '20.0'
odoo_edition: custom
doc_type: technical_reference
audience:
- administrator
- developer
companion_doc: llms.txt
summary: 'The real-time connection of Polimex devices to Odoo: a key of its own for each device, approved
  by a person, and signed messages. Shared by Access Control and IoT.'
last_updated: '2027-01-01'
source_digest: sha256:66264293f94855ecb5210119fafb3b12eeedcda55962ab0f9f4cac313d40cba7
depends:
- mail
- bus
entities:
  primary: polimex.ws.mixin
  related:
  - ir.websocket
  - polimex.ws.endpoint
  - polimex.ws.identity
keywords:
- access
- approved
- connection
- control
- device
- devices
- each
- endpoint
- identity
- messages
- mixin
- odoo
- person
- polimex
- shared
- signed
- websocket
license: LGPL-3
author: Polimex Dev Team
category: Technical
installable: true
application: false
auto_install: false
counts:
  models: 6
  views: 0
  access_rules: 3
  record_rules: 0
  crons: 0
  images: 0
images: []
chunking:
  target_tokens: 500
  overlap_tokens: 75
  contextual_prefix_template: This chunk belongs to section '{section_title}' in Odoo module '{module}'
    v{module_version} (Odoo {odoo_version}), documenting {entities_primary}.
---


# Polimex Secure WebSocket Transport - `polimex_ws` v20.0.1.9.1

The real-time connection of Polimex devices to Odoo: a key of its own for each device, approved by a person, and signed messages. Shared by Access Control and IoT.

> **Audience: system administrators and developers.** End users who only configure and use the module should read [`llms.txt`](llms.txt) instead.


## Overview <a id='overview'></a>

Technical overview - module identity, license, dependencies and entry points. The matching end-user guide lives in `llms.txt`; anything below this section is sysadmin / developer territory.

- **Technical name**: `polimex_ws`
- **Version**: `20.0.1.9.1`
- **Category**: Technical
- **License**: LGPL-3
- **Author**: Polimex Dev Team
- **Application**: no
- **Auto-install**: no
- **Installable**: yes
- **Depends on**: `mail`, `bus`

### README (verbatim)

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


## Installation & Configuration <a id='install'></a>

Installation requirements and configuration entry points. Use this section to answer 'why won't the module install' questions.

```bash
./venv/bin/python odoo/odoo-bin -d DATABASE -i polimex_ws --stop-after-init
```


## Models <a id='models'></a>
Each model below is an atomic concept: one H3 per model. Inherited models (extending core) are marked explicitly.

### `ir.websocket` <a id='model-ir-websocket'></a>
Python class `IrWebsocket` in `models/ir_websocket.py:14`.  AbstractModel.  Inherits: `ir.websocket`.

#### Notable methods

- **`_ws_device_last(self, last)`** - decorators: `@api.model`
  - The number after which a device is told everything. 0 (it just started), a number this database has not reached (it remembers another one) and anything that is not a number mean the last…
  - touches: `bus.bus`

### `polimex.ws.mixin` <a id='model-polimex-ws-mixin'></a>
Python class `PolimexWsMixin` in `models/ws_channel.py:61`.  AbstractModel.  Inherits: `polimex.ws.mixin`.

#### Notable methods

- **`create(self, vals_list)`** - decorators: `@api.model_create_multi`
  - calls `super() `create``
- **`write(self, vals)`** - decorators: -
  - The device learns which apps serve it from the answer to its hello. One whose record is archived would go on sending on the channel what nobody takes there any more; one whose record is back would…
  - calls `super() `write``
- **`unlink(self)`** - decorators: -
  - With its record gone a connected device would stay on the line unheard, instead of waiting to be added.
  - calls `super() `unlink``
- **`action_ws_allow(self)`** - decorators: -
  - Approve the key the device sent. The code the person saw comes in the context, from the screen that showed it.
  - effects: `message_post`, `raise:UserError`, `sudo`
- **`action_ws_rekey(self)`** - decorators: -
  - Ask for a new key. The short one is forgotten with the approved one: a device that was reset comes with other ones.
  - effects: `message_post`, `sudo`
- **`_ws_channel_name(self, serial, last)`** - decorators: `@api.model`
  - The only place that knows how the channel of a device is named.
- **`_ws_send_public(self, serial, label, mtype, payload)`** - decorators: `@api.model`
  - To the channel anybody may listen on: a refusal or a request for a hello, never anything about the device or its work.
  - touches: `bus.bus`
- **`_ws_dispatch(self, data)`** - decorators: `@api.model`
  - Entry point of every message of a device. The connection itself is anonymous: who speaks is known only from the signature.
  - effects: `log_debug`, `log_info`
- **`_ws_refuse_version(self, data)`** - decorators: `@api.model`
  - Tell a device which version this server speaks. It works over HTTP until its firmware and the server speak the same one.
  - effects: `log_info`
- **`_ws_find_device(self, serial)`** - decorators: `@api.model`
  - effects: `with_context`
- **`_ws_refuse_hello(self, data, refusal)`** - decorators: `@api.model`
  - The refusal names the hello it answers. The real device listens on the same public channel, and without that number a stranger's hello with its serial would send it away.
- **`_ws_meet_unknown(self, data)`** - decorators: `@api.model`
  - A hello from a serial number this branch has no record of. When no other branch has one either, write the device down with its key, for a person to add. None: say nothing.
- **`_ws_write_down_unknown(self, data)`** - decorators: `@api.model`
  - effects: `log_info`, `log_warn`
  - touches: `polimex.ws.endpoint`, `polimex.ws.identity`
- **`_ws_offered_key(self, data)`** - decorators: `@api.model`
  - ``(key, None)`` for a key the device offers over a connection nobody can read, otherwise ``(None, refusal)``. The connection comes first: a device must not be asked to send its key in the open.
  - effects: `log_info`
- **`_ws_new_identity(self, endpoint)`** - decorators: `@api.model`
  - Two first hellos of one device may come at once. The later one cannot see the record of the first; Odoo then serves it again.
  - touches: `polimex.ws.identity`
- **`_ws_connection_is_private(self)`** - decorators: `@api.model`
  - By the request itself, not by what the device says. Behind a proxy Odoo knows the scheme only with ``proxy_mode``.
  - touches: `ir.config_parameter`

### `polimex.ws.endpoint` <a id='model-polimex-ws-endpoint'></a>
Python class `PolimexWsEndpoint` in `models/ws_endpoint.py:26`.  Model.  Inherits: `polimex.ws.mixin`.  Description: *Polimex WebSocket Endpoint (per-serial shared credential)*.  Default order: `serial`.

#### Fields

| Name | Type | Label | Required | Store | Help |
|---|---|---|---|---|---|
| `serial` | Char | Serial number |  | ✓ | The physical device serial this credential belongs to. |
| `key` | Char | Key |  | ✓ | Short key the device gives when it reports without a real-time connection. Blank or 0000 = the device is not protected yet. The real-time connection has a key of its own, which a person approves. |
| `ws_needs_provisioning` | Boolean | Needs provisioning |  | - | The device has no short key yet (blank or 0000), so what it reports without a real-time connection is not protected. Computed from the short key, not stored. |
| `ws_key_state` | Selection | Secure Key |  | - | Whether a person approved the device's own key. The device works in real time only after that. Computed from the key record of the device, not stored. |
| `ws_check_code` | Char | Check Code |  | - | Short code of the key that waits for approval. A device that shows a check code on its own page must show this one. Computed from the waiting key, not stored. |
| `ws_key_conflict` | Boolean | Different Keys Received |  | - | More than one key came for this serial number while the first was waiting for approval. Check the device before you approve it. Computed from the key record of the device, not stored. |
| `ws_wrong_key` | Boolean | Calls With a Wrong Key |  | - | Something calls with this serial number but without the approved key, and is not let in: the device was reset or replaced, or something else uses its number. Computed from the key record of the device, not stored. |
| `ws_open_connection` | Boolean | Unprotected Connection |  | - | The device calls without https, so its secure key cannot be taken. Computed from the key record of the device, not stored. |
| `ws_other_version` | Boolean | Firmware Does Not Match |  | - | The device calls with a firmware that does not match this Odoo and is not let in: update its firmware, or Odoo when the firmware is already the newest one. Computed from the key record of the device, not stored. |
| `ws_enabled` | Boolean | Real-time Channel |  | ✓ | Whether the permanent real-time connection is enabled for this device. |
| `ws_proto` | Integer | Protocol Version |  | ✓ | Version of the real-time protocol the device last connected with. |
| `ws_last_seen` | Datetime | Last Real-time Activity |  | ✓ | Last time the device sent anything over the real-time link. |
| `ws_online` | Boolean | Real-time Online |  | - | The device is currently connected in real time (activity within the last two heartbeat intervals). Computed from the time of the last real-time activity, not stored. |
| `ws_provision_pending` | Boolean | Settings Pending Delivery |  | ✓ | The real-time settings changed and will be delivered on the next check-in. |
| `ws_auth_fail_count` | Integer | Refused Messages (Wrong Key) |  | ✓ | How many real-time messages came with a wrong key within one minute of the time below; after that minute the count starts again. The administrators are told once when there are too many. |
| `ws_auth_fail_since` | Datetime | Refused Since |  | ✓ | When the first message with a wrong key of the current count came. |

#### Notable methods

- **`_compute_ws_key_state(self)`** - decorators: `@api.depends`
  - touches: `polimex.ws.identity`
- **`_ws_host_models(self)`** - decorators: `@api.model`
  - The installed models whose records are devices with a connection here. Core keeps their names (``_inherits_children``).
  - effects: `with_context`
- **`_access_domain(self, operation)`** - decorators: `@api.model`
  - A person finds and reads the connections of the devices they may open. Creating and changing are open to every employee here, see `_ws_check_writer`; only an administrator deletes. A device being…
  - calls `super() `_access_domain``
- **`create(self, vals_list)`** - decorators: `@api.model_create_multi`
  - calls `super() `create``
- **`write(self, vals)`** - decorators: -
  - calls `super() `write``
- **`action_ws_enable(self)`** - decorators: -
- **`action_ws_disable(self)`** - decorators: -
- **`action_ws_allow(self)`** - decorators: -
- **`action_ws_rekey(self)`** - decorators: -
- **`unlink(self)`** - decorators: -
  - super-split (super `unlink`): pre=`sudo` · post=-
  - effects: `sudo`
  - touches: `polimex.ws.identity`
- **`_compute_ws_needs_provisioning(self)`** - decorators: `@api.depends`
- **`_ws_get_or_create(self, serial)`** - decorators: `@api.model`
  - Return the single endpoint for ``serial``, creating it if absent. When another transaction creates it at the same moment, that one is taken.
  - effects: `sudo`

### `polimex.ws.endpoint` <a id='model-polimex-ws-endpoint'></a>
Python class `PolimexWsEndpoint` in `models/ws_health.py:63`.  Model.  Inherits: `polimex.ws.endpoint`.

#### Fields

| Name | Type | Label | Required | Store | Help |
|---|---|---|---|---|---|
| `ws_health_at` | Datetime | Status Received |  | ✓ | When the device last told about its own status. Empty when its firmware does not send it. |
| `ws_started_at` | Datetime | Running Since |  | ✓ | When the device last started, worked out from how long it says it has been running. |
| `ws_restart_code` | Integer | Restart Code |  | ✓ | The number the device gives for its last restart (the reset reason of ESP-IDF), for the technical support. 0 when it does not know it. |
| `ws_restart_reason` | Selection | Last Restart |  | - | Why the device last started. Supply voltage too low points to its power supply; a fault in the program is for the technical support. Computed from the restart code, not stored. |
| `ws_start_count` | Integer | Starts Since Power-On |  | ✓ | How many times the device has started since its power was switched on. 1 means it has not restarted. 0 when it does not know the number. |
| `ws_image` | Char | Firmware Build |  | ✓ | The exact firmware that runs on the device, e.g. iCON1XX-100.1 v2.0 (g1f8c3f8). |
| `ws_image_code` | Char | Build Code |  | ✓ | Short code of the firmware file. Two devices with the same code run the very same firmware. |
| `ws_memory_lowest` | Integer | Lowest Free Memory (bytes) |  | ✓ | The least free memory the device has had since it started, in bytes. 0 when it does not know it. |
| `ws_memory_block` | Integer | Largest Free Block (bytes) |  | ✓ | The smallest size the largest free piece of memory has had since the device started, in bytes. It is measured at certain moments only, so it may be above the lowest free memory. 0 when it does not know it. |
| `ws_stall_at` | Datetime | Restarted by Itself |  | ✓ | When the device last restarted by itself because it had stopped asking its controllers. |
| `ws_stall_seconds` | Integer | Without Asking Controllers (seconds) |  | ✓ | How long the device had not been asking its controllers before it restarted by itself, in seconds. |
| `ws_stall_number` | Integer | Restarts by Itself |  | ✓ | Which restart of this kind in a row the last one was. |
| `ws_rollback_at` | Datetime | Returned to Previous Firmware |  | ✓ | When the device last went back to its previous firmware by itself, after the newer one had failed several times. |
| `ws_rollback_image_code` | Char | Build Code It Left |  | ✓ | Short code of the firmware the device left when it went back to the previous one. |

#### Notable methods

- **`_compute_ws_restart_reason(self)`** - decorators: `@api.depends`

### `polimex.ws.identity` <a id='model-polimex-ws-identity'></a>
Python class `PolimexWsIdentity` in `models/ws_identity.py:39`.  Model.  Description: *Secure Key of a Real-time Device*.

#### Fields

| Name | Type | Label | Required | Store | Help |
|---|---|---|---|---|---|
| `endpoint_id` | Many2one → \`polimex.ws.endpoint\` | Device Connection | ✓ | ✓ | The device this key belongs to, by its serial number. |
| `serial` | Char | *from endpoint_id.serial* |  | - | Serial number the device gave. It is printed on the device. |
| `unclaimed` | Boolean | Not Added Yet |  | - | Nobody has added a device with this serial number to Odoo. Computed from the devices of every installed app, not stored. |
| `last_heard` | Datetime | Last Heard |  | ✓ | When a device that is not added yet last called Odoo. One that stays silent for a week leaves the list. |
| `address` | Char | Internet Address |  | ✓ | Address the device called from, as Odoo sees it. Behind an office router it is the address of the office. |
| `hw_version` | Char | Model |  | ✓ | Hardware model the device gave, e.g. 100.1. |
| `device_secret` | Char | Device Secret |  | ✓ | The approved key of the device. Closed to everyone; only the real-time connection reads it. |
| `allowed_at` | Datetime | Approved On |  | ✓ | When a person approved the key this device connects with. |
| `allowed_by_id` | Many2one → \`res.users\` | Approved By |  | ✓ | The person who approved the key this device connects with. |
| `pending_secret` | Char | Pending Secret |  | ✓ | The key the device sent, until a person approves it. Closed to everyone. |
| `pending_since` | Datetime | Waiting Since |  | ✓ | When the device sent the key that waits for approval. |
| `pending_conflict` | Boolean | Different Keys Received |  | ✓ | More than one key came for this serial number while the first was waiting for approval. Either the device was reset, or something else uses its serial number. |
| `session_key` | Char | Session Key |  | ✓ | Signs the messages of the current connection. New for every connection; closed to everyone. |
| `channel_key` | Char | Channel Key |  | ✓ | Last part of the name of the device's own message channel. New for every connection; closed to everyone. |
| `server_nonce` | Char | Server Nonce |  | ✓ | Random number Odoo gave the device for the current connection. |
| `used_nonces` | Char | Used Nonces |  | ✓ | Random numbers of the last connections, so that a recorded one is not accepted again. |
| `wrong_key_since` | Datetime | Wrong Key Since |  | ✓ | Since when something calls with this serial number but without the approved key: the device was reset or replaced, or something else uses its number. Empty again once the device connects. |
| `open_connection_since` | Datetime | Open Connection Since |  | ✓ | Since when the device calls without https, so that its key cannot be taken. Empty again once its key is approved, a new key is asked for or it connects. |
| `other_version_since` | Datetime | Other Version Since |  | ✓ | Since when the device calls with a firmware that does not match this Odoo and is not let in. Empty again once it connects. |
| `refused_at` | Datetime | Refused At |  | ✓ | When a call with this serial number was last refused for its key, for a connection without https or for its firmware; repeated calls within a minute are not counted. A later message from the device itself means that it works. |
| `refused_for` | Selection | Refused For |  | ✓ | Why the last refused call with this serial number was refused. Empty when a later call showed that this trouble is over. |
| `last_counter` | Integer | Last Counter |  | ✓ | Number of the last message accepted on the current connection; one with this number or a lower one is refused. |

#### Notable methods

- **`_by_endpoint(self, endpoints)`** - decorators: `@api.model`
  - ``{endpoint id: its key record}``, empty for one without a key.
- **`_claimed_endpoint_ids(self)`** - decorators: `@api.model`
  - Connections some app has a device record for, archived ones too. Core keeps the list of those models (``_inherits_children``).
  - touches: `polimex.ws.endpoint`
- **`_compute_unclaimed(self)`** - decorators: `@api.depends`
- **`_room_for(self, address)`** - decorators: `@api.model`
  - Whether one more unknown device may be written down.

### `polimex.ws.mixin` <a id='model-polimex-ws-mixin'></a>
Python class `PolimexWsMixin` in `models/ws_mixin.py:62`.  AbstractModel.  Description: *Polimex Secure WebSocket Transport (shared base)*.

#### Notable methods

- **`_ws_hb_interval(self)`** - decorators: `@api.model`
  - How often, in seconds, a device reports that it is there. Within the limits the firmware keeps (SPEC §6.1): with a shorter time here a connected device would read offline between two reports.
- **`_ws_hb_interval_set(self)`** - decorators: `@api.model`
  - The parameter the administrator has set and its value, as it is written.
  - touches: `ir.config_parameter`
- **`_compute_ws_online(self)`** - decorators: `@api.depends`
- **`create(self, vals_list)`** - decorators: `@api.model_create_multi`
  - calls `super() `create``
  - touches: `polimex.ws.endpoint`
- **`write(self, vals)`** - decorators: -
  - calls `super() `write``
  - touches: `polimex.ws.endpoint`
- **`action_ws_enable(self)`** - decorators: -
  - Switch the real-time channel on. The device works over it once a person has approved its key (``action_ws_allow``).
  - effects: `message_post`, `sudo`
- **`action_ws_disable(self)`** - decorators: -
  - Disable the real-time channel. The branch decides whether to also signal a connected device: Access Control sends a ``bye`` and closes the socket, so that the device goes back to HTTP; IoT does not…
  - effects: `message_post`, `sudo`
- **`_ws_report_sys_ev(self, device, description, post_data)`** - decorators: `@api.model`
  - Record a diagnostic through the branch's sink - never raises into the caller: the websocket paths stay isolated even from a logging failure.
  - effects: `log_exception`


## Module Constants <a id='constants'></a>

UPPER_CASE module-level assignments - rates, mappings, priority tables, status maps. Answer 'what values does the module hard-code?' here.


### `lib/signing.py`

- **`KEY_HEX_LEN`** *(scalar)* = `64`  - line 32
- **`SIG_HEX_LEN`** *(scalar)* = `16`  - line 33
- **`CHANNEL_KEY_HEX_LEN`** *(scalar)* = `16`  - line 34
- **`CHECK_CODE_LEN`** *(scalar)* = `8`  - line 35
- **`NONCE_HEX_LEN`** *(scalar)* = `32`  - line 37
- **`SERVER_NONCE_HEX_LEN`** *(scalar)* = `32`  - line 38
- **`COUNTER_MAX`** *(expression)* = `2 ** 32 - 1`  - line 40
- **`SAFE_INTEGER_MAX`** *(expression)* = `2 ** 53 - 1`  - line 42
- **`DEPTH_MAX`** *(scalar)* = `8`  - line 45
- **`_KEY_RE`** *(expression)* = `re.compile('[0-9a-f]{%d}' % KEY_HEX_LEN)`  - line 47
- **`_NONCE_RE`** *(expression)* = `re.compile('[0-9a-f]{%d}' % NONCE_HEX_LEN)`  - line 48

### `models/ir_websocket.py`

- **`WS_TAIL_S`** *(scalar)* = `50`  - line 11

### `models/ws_channel.py`

- **`WS_VERDICT_KEY`** *(scalar)* = `'polimex_ws.frame_verdict'`  - line 33
- **`WS_UNKNOWN_KEY`** *(scalar)* = `'polimex_ws.unknown_device'`  - line 37
- **`WS_TRUSTED_LAN_PARAM`** *(scalar)* = `'polimex_ws.trusted_lan'`  - line 38
- **`REFUSED_AUTH`** *(collection)* = `{'err': 'auth'}`  - line 41
- **`WAITS_FOR_PERSON`** *(collection)* = `{'err': 'inactive', 'state': 'pending_enable'}`  - line 42
- **`SEND_YOUR_KEY`** *(collection)* = `{'err': 'inactive', 'state': 'enroll'}`  - line 43
- **`NOT_PRIVATE`** *(collection)* = `{'err': 'inactive', 'state': 'insecure'}`  - line 44
- **`SWITCHED_OFF`** *(collection)* = `{'err': 'inactive', 'state': 'disabled'}`  - line 45
- **`_LABEL_RE`** *(expression)* = `re.compile('[0-9A-Fa-f]{4}')`  - line 48
- **`_SERIAL_RE`** *(expression)* = `re.compile('[0-9A-Za-z]{1,6}')`  - line 50

### `models/ws_health.py`

- **`INT4_MAX`** *(expression)* = `2 ** 31 - 1`  - line 22
- **`OF_THE_START`** *(collection)* = `('rst', 'cnt', 'img', 'elf')`  - line 25
- **`SAME_START`** *(expression)* = `timedelta(minutes=2)`  - line 28
- **`SAME_EVENT`** *(expression)* = `timedelta(minutes=2)`  - line 31
- **`EVENT_STALL`** *(scalar)* = `1`  - line 32
- **`EVENT_ROLLBACK`** *(scalar)* = `2`  - line 33
- **`_IMAGE_RE`** *(expression)* = `re.compile('[\\x20-\\x7e]{1,31}')`  - line 35
- **`_BUILD_RE`** *(expression)* = `re.compile('[0-9a-f]{8}')`  - line 36
- **`RESTART_REASONS`** *(collection)* = `{1: 'power', 3: 'asked', 4: 'fault', 5: 'fault', 6: 'fault', 9: 'low_voltage', 14: 'low_voltage', 15: 'fault'}`  - line 40

### `models/ws_identity.py`

- **`REMEMBERED_NONCES`** *(scalar)* = `256`  - line 31
- **`MAX_UNCLAIMED`** *(scalar)* = `200`  - line 34
- **`MAX_UNCLAIMED_PER_ADDRESS`** *(scalar)* = `20`  - line 35
- **`UNCLAIMED_DAYS`** *(scalar)* = `7`  - line 36

### `models/ws_mixin.py`

- **`WS_PROTO_VERSION`** *(scalar)* = `1`  - line 30
- **`WS_HB_INTERVAL_DEFAULT_S`** *(scalar)* = `60`  - line 34
- **`WS_HB_INTERVAL_PARAM`** *(scalar)* = `'polimex_ws.ws_hb_interval'`  - line 36
- **`WS_HB_INTERVAL_PARAM_FALLBACKS`** *(collection)* = `('polimex_iot.ws_hb_interval', 'hr_rfid.ws_hb_interval')`  - line 37
- **`WS_ACK_TIMEOUT_S`** *(scalar)* = `10`  - line 43
- **`WS_AUTH_FAIL_THRESHOLD`** *(scalar)* = `5`  - line 47
- **`WS_AUTH_FAIL_WINDOW_S`** *(scalar)* = `60`  - line 48
- **`HELLO_ACK`** *(scalar)* = `'hr_rfid.hello_ack'`  - line 52
- **`BYE`** *(scalar)* = `'hr_rfid.bye'`  - line 53
- **`SYNC`** *(scalar)* = `'hr_rfid.sync'`  - line 55
- **`TN_OPEN`** *(scalar)* = `'hr_rfid.tn_open'`  - line 56
- **`TN_TX`** *(scalar)* = `'hr_rfid.tn_tx'`  - line 57
- **`TN_CLOSE`** *(scalar)* = `'hr_rfid.tn_close'`  - line 58
- **`TN_ACK`** *(scalar)* = `'hr_rfid.tn_ack'`  - line 59


## Module Helpers & Hooks <a id='helpers'></a>

Top-level functions that sit outside any Odoo model class. Use this section to answer 'how do I call this programmatically' and 'what happens at install/uninstall'.


### Public helpers

- **`valid_key(value)`** - `lib/signing.py:51`
  - Whether ``value`` is written the way a key travels.
- **`valid_nonce(value)`** - `lib/signing.py:56`
  - Whether ``value`` is written the way a device writes its random number.
- **`key_bytes(key_hex)`** - `lib/signing.py:61`
  - The 32 bytes behind a key written as 64 lowercase hex characters.
- **`canonical(value)`** - `lib/signing.py:121`
  - The one byte form of ``value`` that both sides sign (RFC 8785).
- **`hello_auth(device_secret, serial, nonce)`** - `lib/signing.py:142`
  - Proof of the device's own secret in a hello (specification, section 15).
- **`check_hello_auth(device_secret, serial, nonce, auth)`** - `lib/signing.py:147`
  - Whether ``auth`` proves ``device_secret`` for this serial and nonce.
- **`channel_key(device_secret, serial, nonce)`** - `lib/signing.py:152`
  - Last part of the name of the channel only this device can name.
- **`session_key(device_secret, serial, nonce, server_nonce)`** - `lib/signing.py:162`
  - The key of one connection, from both random numbers.
- **`check_code(device_secret, serial)`** - `lib/signing.py:172`
  - Short code of a key, the same on the screen of Odoo and on the device's own page. It does not reveal the key, which enters it as text.
- **`within_limits(data)`** - `lib/signing.py:194`
  - Whether a received frame keeps the limits both sides agreed on.
- **`frame_sig(session_key, data)`** - `lib/signing.py:203`
  - Signature of a frame: everything in ``data`` except ``sig`` itself.
- **`valid_counter(value)`** - `lib/signing.py:210`
  - Whether ``value`` can be a frame counter (``True`` is not a number).
- **`sign_frame(session_key, data, counter)`** - `lib/signing.py:215`
  - A copy of ``data`` with its counter and signature added.
- **`check_frame(session_key, data)`** - `lib/signing.py:224`
  - Whether a received frame is signed with ``session_key``.
- **`serial_can_be_looked_up(serial)`** - `models/ws_channel.py:53`
  - Whether the database can be asked about a serial number that came from the network. It fails on a zero character and on half of a surrogate pair (both valid in JSON), and no device has a number with other letters than…
- **`is_person(user)`** - `models/ws_endpoint.py:21`
  - An employee, not the system or a device that calls.
  - effects: `sudo`

### Private helpers

- **`_write_text(text)`** - `lib/signing.py:68`
- **`_write(value, out)`** - `lib/signing.py:78`
- **`_hmac_hex(key_hex, message)`** - `lib/signing.py:138`
- **`_check_limits(value, depth=1)`** - `lib/signing.py:179`
  - Refuse what the device would not read: it takes names in ASCII only and a limited depth, and drops the rest without a word.
- **`_same(expected, received)`** - `lib/signing.py:243`
- **`_number(values, name)`** - `models/ws_health.py:52`
  - A whole number the database can hold, otherwise None.
- **`_text(values, name, pattern)`** - `models/ws_health.py:58`


## Views & Inheritance <a id='views'></a>

This module does not create or extend any `ir.ui.view` records.


## Security <a id='security'></a>

Who can do what. Answer access-related questions from this section.


### Access (ir.access)

A grant allows the operations to a group, on the records its condition matches; several grants add up. A restriction applies to everyone on top of the grants and gives no right by itself: the operations stay possible only on the records its condition matches.

#### `polimex.ws.endpoint`

- **Grant** to `base.group_user`: create, read, update, all records (`access_polimex_ws_endpoint_user`)
- **Grant** to `base.group_system`: create, read, update, delete, all records (`access_polimex_ws_endpoint_system`)

#### `polimex.ws.identity`

- **Grant** to `base.group_system`: read, all records (`access_polimex_ws_identity_system`)



## Data & Automation <a id='data'></a>

No XML data records or cron jobs are declared by this module.


## UI & Frontend <a id='assets'></a>

This module ships no frontend assets (no JavaScript, SCSS, OWL components or QWeb templates).


## Diagrams & Screenshots <a id='images'></a>

No images, diagrams or screenshots are shipped with this module.


## FAQ & Troubleshooting <a id='faq'></a>
Candidate entries collected automatically from the module's own code comments and bug-fix commit history. Nobody has reviewed them: treat each as a lead to check, not as a confirmed problem of the module.

### From `git_log` (10)

#### Fix: [FIX] polimex_ws 20.0.1.6.7: ключ, какъвто устройство няма, не ...

Commit `5c61056114` (2026-12-27): [FIX] polimex_ws 20.0.1.6.7: ключ, какъвто устройство няма, не стига до известията на базата

#### Fix: [FIX] polimex_ws 20.0.1.6.6: поправките от 19 за връзката с устройствата

Commit `3793441710` (2026-12-27): [FIX] polimex_ws 20.0.1.6.6: поправките от 19 за връзката с устройствата

#### Fix: [FIX] polimex_ws 20.0.1.6.5: стандартните права остават ...

Commit `013239b352` (2026-12-27): [FIX] polimex_ws 20.0.1.6.5: стандартните права остават разпознаваеми след OpenUpgrade

#### Fix: [FIX] polimex_ws 19.0.1.6.2: връзката на устройство се променя и ...

Commit `b4e4209696` (2026-12-23): [FIX] polimex_ws 19.0.1.6.2: връзката на устройство се променя и вижда само от хора с права върху самото устройство

#### Fix: [FIX] polimex_ws 19.0.1.6.1: протокол 4 - присъдата за съобщение се ...

Commit `5632952329` (2026-12-23): [FIX] polimex_ws 19.0.1.6.1: протокол 4 - присъдата за съобщение се пази и когато обработката му падне, а човекът вижда защо модул не се свързва

#### Fix: [FIX] polimex_ws 19.0.1.5.0: устройство, чийто запис в Odoo е ...

Commit `cf008b9fdb` (2026-12-18): [FIX] polimex_ws 19.0.1.5.0: устройство, чийто запис в Odoo е създаден наново без ключ, получава от Odoo покана да се представи отново

#### Fix: fix(polimex_ws): per-frame hello-validation dedup - kill the ...

Commit `873fe186ab` (2026-07-24): fix(polimex_ws): per-frame hello-validation dedup - kill the double-branch watermark false-nack

#### Fix: fix(polimex_ws): loud WARNING (not INFO) on every hello reject ...

Commit `b44e724198` (2026-07-24): fix(polimex_ws): loud WARNING (not INFO) on every hello reject reason (OD-BOR6)

#### Fix: fix(polimex_ws): drop redundant index on endpoint.serial (precommit nit)

Commit `f7eccde3d2` (2026-07-19): fix(polimex_ws): drop redundant index on endpoint.serial (precommit nit)

#### Fix: feat(polimex_ws): P2 - per-serial shared credential endpoint ...

Commit `5ff3c60548` (2026-07-18): feat(polimex_ws): P2 - per-serial shared credential endpoint (double-key fix)


## Source provenance <a id='provenance'></a>

- Module: `polimex_ws`
- Source digest: `sha256:66264293f94855ecb5210119fafb3b12eeedcda55962ab0f9f4cac313d40cba7`
- Generated at: `2027-01-01T13:39:32+00:00`
- Generator: `polimex_module_knowledge`
