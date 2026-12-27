# Polimex Holding Ltd. - https://polimex.co
"""Shared migration helper: back-fill polimex.ws.endpoint for an existing host.

Called from each host module's ``pre-migrate`` (hr_rfid, polimex_iot_base) when
the P2 endpoint-delegation lands on a DB that already has host rows. It runs
BEFORE the ORM schema sync so the required ``endpoint_id`` is populated by the
time Odoo tries to enforce NOT NULL - the canonical "add a required FK to
existing data" pattern.

Raw SQL is deliberate: at pre-migrate time the models are not loaded, AND the
host's OLD credential/presence columns (``key``, ``ws_*``) are exactly what we
must read - once the P2 code loads, those field names delegate to the (still
empty) endpoint, so the ORM can no longer see the legacy values. The columns
themselves survive (Odoo never drops a removed field's column), so we read them
directly here.

One endpoint per serial (get-or-create); a device that is BOTH a webstack and a
gateway converges on ONE endpoint. The credential/presence is copied VERBATIM
(including a legacy ``0000`` - the device keeps working; the 0000-is-insecure
handling is a separate app-level concern, not a data drop). On a shared serial
the first host to migrate seeds the endpoint; a later host only fills fields the
endpoint still has NULL, and logs a warning if it holds a DIFFERENT non-empty
key (the rare genuine double-key divergence).
"""

import logging

from psycopg2 import sql

_logger = logging.getLogger(__name__)


def free_old_rights(cr, module):
    """Free the external ids of the access rights and record rules of Odoo 19.

    ``ir.model.access`` and ``ir.rule`` are one model since Odoo 20, ``ir.access``,
    and ``security/ir.access.csv`` keeps their external ids: an id that still points
    to the old model stops the update with "found record of different model"."""
    cr.execute(
        """
        DELETE FROM ir_model_data
              WHERE module = %s
                AND model IN ('ir.model.access', 'ir.rule')
                -- OpenUpgrade tells the module's rights from custom ones by these
                AND name !~ '_(ir_rule|ir_model_access)$'
        """,
        [module],
    )


# Endpoint credential/presence columns that may exist on a host table and must
# be carried over. serial is handled separately (the dedup key).
_EP_COLS = (
    "key",
    "ws_enabled",
    "ws_proto",
    "ws_last_seen",
    "ws_provision_pending",
    "ws_auth_fail_count",
    "ws_auth_fail_since",
    "ws_last_n",
)


def _col_exists(cr, table, column):
    cr.execute(
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_name = %s AND column_name = %s",
        (table, column),
    )
    return bool(cr.fetchone())


def link_host(cr, host_table):
    """Create/reuse one endpoint per serial for every host row and set
    endpoint_id. Idempotent: rows already linked are skipped."""
    if not _col_exists(cr, host_table, "serial"):
        _logger.warning(
            "polimex_ws migration: %s has no serial column - skip", host_table
        )
        return
    # The endpoint_id column is added by the ORM schema sync AFTER pre-migrate;
    # create it early so we can populate it now.
    table = sql.Identifier(host_table)
    cr.execute(
        sql.SQL("ALTER TABLE {} ADD COLUMN IF NOT EXISTS endpoint_id integer").format(
            table
        )
    )
    present = [c for c in _EP_COLS if _col_exists(cr, host_table, c)]
    cr.execute(
        sql.SQL("SELECT {} FROM {} WHERE endpoint_id IS NULL").format(
            sql.SQL(", ").join(map(sql.Identifier, ["id", "serial", *present])),
            table,
        )
    )
    rows = cr.fetchall()
    linked = created = 0
    endpoints = set()
    for row in rows:
        host_id, serial = row[0], row[1]
        vals = dict(zip(present, row[2:], strict=True))
        if serial:
            ep_id = _get_or_create_endpoint(cr, serial, vals)
            created += ep_id[1]
            ep_id = ep_id[0]
        else:
            # serial-less placeholder (rare manual row): its own private endpoint.
            ep_id = _insert_endpoint(cr, None, vals)
            created += 1
        cr.execute(
            sql.SQL("UPDATE {} SET endpoint_id = %s WHERE id = %s").format(table),
            (ep_id, host_id),
        )
        linked += 1
        endpoints.add(ep_id)
    _logger.info(
        "polimex_ws migration: linked %s %s row(s) to %s endpoint(s) "
        "(%s newly created)",
        linked,
        host_table,
        len(endpoints),
        created,
    )


def _get_or_create_endpoint(cr, serial, vals):
    """Return (endpoint_id, created_flag). On a pre-existing endpoint (shared
    serial), fill any NULL column from vals and warn on a divergent key."""
    cr.execute(
        "SELECT id, key FROM polimex_ws_endpoint WHERE serial = %s", (str(serial),)
    )
    found = cr.fetchone()
    if not found:
        return _insert_endpoint(cr, serial, vals), 1
    ep_id, ep_key = found
    incoming_key = vals.get("key")
    if incoming_key and ep_key and incoming_key != ep_key:
        _logger.warning(
            "polimex_ws migration: serial %s has divergent keys across hosts "
            "(endpoint=%r, host=%r); keeping the first (endpoint) value. Review "
            "and re-key if needed.",
            serial,
            ep_key,
            incoming_key,
        )
    # Fill only columns the endpoint still has NULL (first-writer wins otherwise).
    fill = {c: v for c, v in vals.items() if v is not None}
    if fill:
        sets = sql.SQL(", ").join(
            sql.SQL("{column} = COALESCE({column}, %s)").format(
                column=sql.Identifier(c)
            )
            for c in fill
        )
        cr.execute(
            sql.SQL("UPDATE polimex_ws_endpoint SET {} WHERE id = %s").format(sets),
            [*fill.values(), ep_id],
        )
    return ep_id, 0


def _insert_endpoint(cr, serial, vals):
    cols = ["serial", *vals]
    params = [str(serial) if serial is not None else None, *vals.values()]
    cr.execute(
        sql.SQL(
            "INSERT INTO polimex_ws_endpoint ({}, create_uid, create_date, "
            "write_uid, write_date) VALUES ({}, 1, now(), 1, now()) RETURNING id"
        ).format(
            sql.SQL(", ").join(map(sql.Identifier, cols)),
            sql.SQL(", ").join(sql.Placeholder() * len(cols)),
        ),
        params,
    )
    return cr.fetchone()[0]
