# Odoo 20 - what changed here, and what a module on top has to change

Ported from 19.0.1.6.5. For a device nothing changed: the address, the
messages, the signatures and the answers are the same, save for a key over 64
characters, which gets no answer since 19.0.1.6.5 - here also when the device has
an approved secure key. The texts expected in
`tests/test_wire_subscribe.py` were recorded on 19.

## Changed in this module

| Odoo 19 | Odoo 20 |
|---|---|
| `security/ir.model.access.csv` | `security/ir.access.csv`; `migrations/20.0.1.6.4/pre-migrate.py` frees the names of the old rights |
| `ir.websocket._after_subscribe_data` / `_subscribe` accept `{"channels", "last"}` | core also reads `check_outdated`, which no device sends: `models/ir_websocket.py` fills it in |
| a device that asks with `last` = 0 gets the messages of the last 50 seconds | core sends all it keeps, up to a day of old commands, and nothing old to a device whose number is above the newest one: `_ws_device_last` in the same file keeps the 50 seconds for both |
| reading `polimex.ws.endpoint` is narrowed in `_search` | in `_access_domain`. A narrower `_search` alone does not stop reading in 20: core then reads the record as the system |
| the rights to the parent of `_inherits` are not asked | they are; `polimex.ws.mixin` has `_check_inherits_access = False`, because the device decides about its connection and not the other way round |
| `ir.config_parameter.get_param` | `get_str`, `get_bool` |
| `ws_last_n` became a `Float` in 19.0.1.6.5 | the same; the core converts the column of a database made by an earlier 20 and keeps the values |
| `PG_CONCURRENCY_EXCEPTIONS_TO_RETRY` from `odoo.service.model` | from `odoo.sql_db` |

## For a module whose devices use this transport

- `migration_utils.link_host(cr, host_table)` has the same contract: called
  from `pre-migrate` with the cursor and the table of the device; the table has
  `serial`. It gives every row its `endpoint_id`, one connection per serial
  number, and copies the key and the state of the connection as they are. Rows
  that are linked already are skipped, so a second run changes nothing.
- `migration_utils.free_old_rights(cr, module)`, called from `pre-migrate`, frees
  the names of the access rights and record rules of 19 for `ir.access`.
- One connection shared by two apps (IoT and access control) is proven by tests
  that need `hr_rfid`; until it is ported they are skipped (`_co_installed_pair`
  in `polimex_iot_base/tests/common.py`). Run the suite of `polimex_iot_base` on
  a database with both when it is.
- A model that inherits `polimex.ws.mixin` gets `_check_inherits_access = False`
  with it. Do not switch it on again: the two access questions would ask each
  other without an end.
- To narrow who reads a record, override `_access_domain`, not `_search`.
- `bus.websocket` in 20: `ImDispatch` is `BusDispatcher`
  (`bus/bus_dispatcher.py`), its `subscribe` takes no database name, and
  `Websocket._send` is `send`.
- Tests can reuse `tests/common.py` (`DeviceOnTheWire`: a simulated device over
  a real websocket) and `tests/test_update_to_20.py` (`RightsOf19Case`: the
  rights left by 19 are gone after the update).
- What is refused (a key or a signature that cannot be one, a number that is none,
  a serial number the database cannot look for) is proven by the suite of
  `polimex_iot_base` (`tests/test_ws_bad_credentials.py`, `tests/test_ws_proto4.py`
  and, over a real connection, `tests/test_wire_contract.py`). Run it after a change
  of `ws_mixin.py` or `ws_proto4.py`. `polimex_iot_base` uses
  `serial_can_be_looked_up` from here: the two are updated together.
- An error that leaves a handler does not close the connection in 20: the message is
  rolled back, stays without an answer, and an error with its traceback is in the log.

## Not in 19 yet

Lines of `origin/19.0` at 44558b6.

- The length of the key is checked only in `models/ws_mixin.py:378`, after
  `models/ws_proto4.py:189` has answered a device with an approved secure key: a long
  key reaches the channel name and the log. Here `ws_proto4._ws_dispatch` checks it
  first for both protocols; the refusal names the device, once per window, and counts
  as a failed attempt.
- `models/ws_proto4.py:192` drops a serial number with a zero byte only; one with half
  a surrogate pair is an error in the log for every message.
- `migration_utils.py:120` writes both keys in the log when two records of one serial
  number hold different ones.
- `models/ws_mixin.py:605` reads the counter a second time (also in line 524).
- The module has no test of its own that the counter holds numbers above 2147483647
  (`tests/test_counter_and_keys.py` here).
