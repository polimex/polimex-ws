# Polimex Holding Ltd. - https://polimex.co
{
    "name": "Polimex Secure WebSocket Transport",
    "summary": "The real-time connection of Polimex devices to Odoo: a key of "
    "its own for each device, approved by a person, and signed messages. Shared "
    "by Access Control and IoT.",
    "version": "19.0.1.9.1",
    "category": "Technical",
    "author": "Polimex Dev Team",
    "website": "https://polimex.co",
    "license": "LGPL-3",
    "application": False,
    "installable": True,
    # Neutral shared infra: depends ONLY on core. Neither Access Control nor IoT
    # is referenced here - both domain modules depend on THIS one, never on each
    # other (two-independent-functions law).
    "depends": ["mail", "bus"],
    "data": [
        "security/ir.model.access.csv",
    ],
}
