"""Course fee configuration and invoice line descriptions."""
from decimal import Decimal, DecimalException
from sqlite3 import OperationalError

COMPONENTS = (
    ("registration", "Non-Refundable Registration Fee", 0),
    ("materials_vouchers", "Study Materials, Software Licenses & Certification Vouchers Fee", 0),
    ("tuition", "Tuition Fee", 1),
)
TUITION = "tuition"
CENT = Decimal("0.01")


class FeeSchemaUnavailable(ValueError):
    pass


def _table_missing(exc):
    return exc.args[:1] == (1146,) or (
        isinstance(exc, OperationalError) and str(exc) == "no such table: course_fee_components"
    )


def init_sqlite_schema(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS course_fee_components (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            institute_id INTEGER NOT NULL,
            course_id INTEGER NOT NULL,
            course_code VARCHAR(32),
            component_key VARCHAR(40) NOT NULL,
            label VARCHAR(120) NOT NULL,
            amount DECIMAL(12,2) NOT NULL,
            sort_order INTEGER NOT NULL DEFAULT 1,
            is_refundable INTEGER NOT NULL DEFAULT 1,
            allow_discount INTEGER NOT NULL DEFAULT 1,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (institute_id, course_id, component_key)
        )
    """)


def money(value):
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or not 0 <= amount <= Decimal("9999999999.99"):
            raise ValueError
        if amount != amount.quantize(CENT):
            raise ValueError
        return amount.quantize(CENT)
    except (ValueError, DecimalException) as exc:
        raise ValueError("Enter non-negative fee amounts with at most two decimal places.") from exc


def component_values(amounts):
    return [
        (key, label, str(money(amount)), order, flag, flag)
        for order, ((key, label, flag), amount) in enumerate(zip(COMPONENTS, amounts, strict=True), 1)
    ]


def parse_form(form, fee):
    course_code = form.get("fee_course_code", "").strip()
    amounts = [form.get(f"fee_{key}", "").strip() for key, _, _ in COMPONENTS]
    if not course_code and not any(amounts):
        return None, []
    if len(course_code) > 32:
        raise ValueError("Course code must be 32 characters or fewer.")
    if not all(amounts):
        raise ValueError("Enter all three Fee Breakup amounts. Enter 0 for any zero fee.")
    rows = component_values(amounts)
    if sum(Decimal(row[2]) for row in rows) != money(fee):
        raise ValueError("The Fee Breakup must add up to the Course Fee.")
    return course_code or None, rows


def load(cur, institute_id, course_id=None, *, include_inactive=False):
    sql = """
        SELECT f.*, c.course_name
        FROM course_fee_components f
        JOIN courses c ON c.id = f.course_id AND c.institute_id = f.institute_id
        WHERE f.institute_id = ?
    """
    params = [institute_id]
    if course_id is not None:
        sql += " AND f.course_id = ?"
        params.append(course_id)
    elif not include_inactive:
        sql += " AND c.is_active = 1"
    try:
        cur.execute(sql + " ORDER BY f.course_id, f.sort_order, f.id", params)
        return cur.fetchall()
    except Exception as exc:
        # The manual migration can be rolled out independently of the web app.
        if _table_missing(exc):
            return []
        raise


def replace(cur, institute_id, course_id, code, rows):
    try:
        cur.execute(
            "DELETE FROM course_fee_components WHERE institute_id = ? AND course_id = ?",
            (institute_id, course_id),
        )
    except Exception as exc:
        if _table_missing(exc):
            raise FeeSchemaUnavailable("Fee Breakup needs the course fee components database migration.") from exc
        raise
    for row in rows:
        cur.execute("""
            INSERT INTO course_fee_components
                (institute_id, course_id, course_code, component_key, label, amount,
                 sort_order, is_refundable, allow_discount)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (institute_id, course_id, code, *row))


def line_description(course_name, label):
    suffix = f" — {label}"
    return course_name[:255 - len(suffix)].rstrip() + suffix


def split_description(description):
    course_name, separator, suffix = (description or "").rpartition(" — ")
    if separator:
        for key, label, flag in COMPONENTS:
            if suffix == label:
                return course_name, key, bool(flag)
    return description, None, True


def invoice_options(cur, institute_id):
    courses = {}
    for row in load(cur, institute_id):
        key = row["component_key"]
        courses.setdefault(row["course_id"], {})[key] = {
            "component_key": key,
            "label": row["label"],
            "description": line_description(row["course_name"], row["label"]),
            "amount": str(money(row["amount"])),
            "allow_discount": key == TUITION and bool(row["allow_discount"]),
        }
    return courses


def validate_invoice_line(options, course_id, description, rate, discount, historical=()):
    components = options.get(course_id, {})
    _, key, historical_discount = split_description(description)
    component = components.get(key)
    is_historical = (course_id, description, rate) in historical
    if key and not historical_discount and discount > 0:
        label = next(label for component_key, label, _ in COMPONENTS if component_key == key)
        raise ValueError(f"Discounts are not allowed on {label}.")
    if components and not is_historical:
        if not component or component["description"] != description:
            raise ValueError("Select the course again to add its Fee Breakup.")
        if money(rate) != Decimal(component["amount"]):
            raise ValueError(f"The rate for {component['label']} must match the course Fee Breakup.")
    if component and not component["allow_discount"] and discount > 0:
        raise ValueError(f"Discounts are not allowed on {component['label']}.")
    return key if components and not is_historical else None
