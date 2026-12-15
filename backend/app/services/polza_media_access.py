"""Media publication audiences for a trusted owner. Billing still uses the real account."""
from sqlite3 import Connection

PLANS = ("mini", "plus", "pro", "business")


def audiences(conn: Connection, owner: str) -> tuple[str, ...]:
    """Admin sees published customer models. No extra tariff or privilege from a client field."""
    if not owner or owner == "demo_user":
        return ()
    row = conn.execute("SELECT plan, role FROM users WHERE id=?", (owner,)).fetchone()
    if not row:
        return ()
    if str(row[1] or "").lower() == "admin":
        return PLANS
    plan = str(row[0] or "").lower()
    return (plan,) if plan in ("free", *PLANS) else ()
