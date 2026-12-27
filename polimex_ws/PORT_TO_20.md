# polimex_ws - what moves in Odoo 20

`scan_19_to_20.sh` was run on the module on 27.12.2026; every hit is in this
table. The code of 19 stays as it is until the port.

| What this module uses in 19 | Where | In Odoo 20 |
|---|---|---|
| `from odoo.service.model import PG_CONCURRENCY_EXCEPTIONS_TO_RETRY` | `models/ws_mixin.py` | `from odoo.sql_db import PG_CONCURRENCY_EXCEPTIONS_TO_RETRY` |
| `ir.config_parameter.get_param` in `_ws_get_param` (the firmware secret, the heartbeat interval) | `models/ws_mixin.py` | `get_str`; the interval is still turned into a number by its caller, which also takes the default of a missing one |
| `str2bool(params.get_param(...))` for the trusted local network | `models/ws_proto4.py` | `get_bool` |
| `ir.model.access.csv` | `security/` | one `ir.access` record per group and model |
| version `19.0.x.y.z` | `__manifest__.py` | `20.0.x.y.z` |
