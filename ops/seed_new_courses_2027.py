"""Preview the 2027 Institute 1 catalogue, or seed a pinned MySQL target.

Run from the repository root with python -m ops.seed_new_courses_2027.
With no target arguments this prints the catalogue without connecting.
To preview a database, supply --instance, --server-uuid and --user.
Use COURSE_SEED_MYSQL_PASSWORD for the database credential.
"""

import argparse
from contextlib import closing
from datetime import datetime
import json
import os
from uuid import UUID

from services.course_fee_components import component_values, money

DATABASE = "global_it_erp_production"
INSTITUTE_ID = 1
LOCK_NAME = "attnandbilling:seed_new_courses_2027"
COURSES = (
    ("GIT - 101", "Digital & Office Readiness with AI Essentials", 45, 5500, (1000, 500, 4000)),
    ("GIT - 102", "TallyPrime Accounting & GST Foundation", 45, 6500, (1000, 1500, 4000)),
    ("GIT - 103", "Payroll, TDS & Income Tax Compliance", 45, 5500, (1000, 1500, 3000)),
    ("GIT - 104", "Advanced Excel for Office & Finance", 45, 5500, (1000, 1500, 3000)),
    ("GIT - 105", "GST Returns, E-Way Bill & E-Invoicing Specialist", 45, 6000, (1000, 1500, 3500)),
    ("GIT - 106", "MIS Reporting & Dashboarding with Excel", 45, 5500, (1000, 1000, 3500)),
    ("GIT - 201", "Job-Ready Accounts & GST Executive", 150, 13000, (2000, 2000, 9000)),
    ("GIT - 202", "Python & Flask Web Application Developer", 120, 15000, (2000, 1000, 12000)),
    ("GIT - 203", "Business & Data Analytics (Excel, SQL & Power BI)", 120, 16000, (2000, 2000, 12000)),
    ("GIT - 204", "Office Management, MIS & AI Productivity Executive", 120, 12500, (2000, 1000, 9500)),
    ("GIT - 205", "HR Operations, Statutory Payroll & MIS Executive", 106, 14000, (2000, 2000, 10000)),
    ("GIT - 301", "Full-Stack Web Developer (Python / React & SQL)", 240, 30000, (3000, 2000, 25000)),
    ("GIT - 302", "Master Diploma in Accounting, Taxation & MIS", 200, 24000, (3000, 2500, 18500)),
)


def seed(conn, *, apply=False):
    """Plan or insert missing rows in the caller's transaction."""
    return _seed_rows(conn.cursor(), apply, "?")


def _seed_rows(cur, apply, placeholder):
    def execute(sql, args):
        cur.execute(sql.replace("?", placeholder), args)
        return cur

    report = {"courses_to_insert": 0, "components_to_insert": 0}
    now = datetime.now().isoformat(sep=" ", timespec="seconds")
    for code, name, hours, total, amounts in COURSES:
        if total != sum(amounts):
            raise ValueError(f"Manifest amounts do not match {code}.")

        coded_ids = {row["course_id"] for row in execute("""
            SELECT course_id FROM course_fee_components WHERE institute_id = ? AND course_code = ?
        """, (INSTITUTE_ID, code)).fetchall()}
        matching = execute("""
            SELECT id, course_name, duration, duration_hours, fee
            FROM courses WHERE institute_id = ? AND LOWER(course_name) = LOWER(?)
        """, (INSTITUTE_ID, name)).fetchall()
        course_id = None
        if matching or coded_ids:
            if len(matching) != 1 or coded_ids != {matching[0]["id"]}:
                raise ValueError(f"{code} conflicts with an existing course name or code.")
            course = matching[0]
            if (course["course_name"], course["duration"], course["duration_hours"], money(course["fee"])) != (
                name, f"{hours} Hours", hours, total,
            ):
                raise ValueError(f"The course record for {code} differs from the catalogue.")
            course_id = course["id"]
        else:
            report["courses_to_insert"] += 1
            if apply:
                execute("""
                    INSERT INTO courses
                        (institute_id, course_name, duration, duration_hours, fee,
                         is_active, show_on_website, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, 1, 0, ?, ?)
                """, (INSTITUTE_ID, name, f"{hours} Hours", hours, total, now, now))
                course_id = cur.lastrowid

        recorded = {
            row["component_key"]: row
            for row in execute("""
                SELECT course_code, component_key, label, amount, sort_order, is_refundable, allow_discount
                FROM course_fee_components WHERE institute_id = ? AND course_id = ?
            """, (INSTITUTE_ID, course_id)).fetchall()
        }
        expected = component_values(amounts)
        if recorded.keys() - {row[0] for row in expected}:
            raise ValueError(f"{code} has unexpected fee components.")
        for key, label, amount, order, refundable, discount in expected:
            row = recorded.get(key)
            if row:
                if (row["course_code"], row["label"], money(row["amount"]), row["sort_order"],
                    row["is_refundable"], row["allow_discount"]) != (
                    code, label, money(amount), order, refundable, discount,
                ):
                    raise ValueError(f"The {key} component for {code} differs from the catalogue.")
                continue
            report["components_to_insert"] += 1
            if apply:
                execute("""
                    INSERT INTO course_fee_components
                        (institute_id, course_id, course_code, component_key, label, amount,
                         sort_order, is_refundable, allow_discount)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (INSTITUTE_ID, course_id, code, key, label, amount, order, refundable, discount))
    return report


def transact(raw, expected_uuid, apply):
    with raw.cursor() as cur:
        cur.execute("SET SESSION max_execution_time = 5000")
        cur.execute("SELECT DATABASE() AS db, @@server_uuid AS server_uuid")
        identity = cur.fetchone()
        if (identity["db"], identity["server_uuid"].lower()) != (DATABASE, expected_uuid):
            raise ValueError("The connected MySQL database or server UUID differs from the pinned target.")
        raw.rollback()
        if apply:
            cur.execute("SELECT GET_LOCK(%s, 5) AS acquired", (LOCK_NAME,))
            if cur.fetchone()["acquired"] != 1:
                raise ValueError("Another catalogue seed is in progress.")
        try:
            if not apply:
                cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("START TRANSACTION")
            result = _seed_rows(cur, apply, "%s")
            if apply:
                raw.commit()
            else:
                raw.rollback()
            return result
        except Exception:
            raw.rollback()
            raise
        finally:
            if apply:
                cur.execute("SELECT RELEASE_LOCK(%s)", (LOCK_NAME,))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="Insert the missing catalogue rows.")
    mode.add_argument("--dry-run", action="store_true", help="Preview only (the default).")
    parser.add_argument("--instance", help="Cloud SQL project:region:instance connection name.")
    parser.add_argument("--server-uuid", type=UUID, help="Expected MySQL server UUID.")
    parser.add_argument("--user", help="MySQL database user.")
    parser.add_argument("--ip-type", choices=("private", "public"), default="private")
    args = parser.parse_args(argv)

    target = (args.instance, args.server_uuid, args.user)
    if not args.apply and not any(target):
        preview = [
            dict(code=code, name=name, duration=f"{hours} Hours", total=total,
                 components=dict(zip((row[0] for row in component_values(amounts)), amounts, strict=True)))
            for code, name, hours, total, amounts in COURSES
        ]
        print(json.dumps(preview, indent=2))
        return
    if not all(target):
        parser.error("A database run requires --instance, --server-uuid and --user.")
    password = os.environ.get("COURSE_SEED_MYSQL_PASSWORD")
    if not password:
        parser.error("Set COURSE_SEED_MYSQL_PASSWORD before connecting.")

    from google.cloud.sql.connector import Connector, IPTypes
    from pymysql.cursors import DictCursor

    ip_type = IPTypes.PRIVATE if args.ip_type == "private" else IPTypes.PUBLIC
    try:
        with Connector(ip_type=ip_type, refresh_strategy="LAZY", timeout=15) as connector:
            with closing(connector.connect(
                args.instance, "pymysql", user=args.user, password=password, db=DATABASE,
                cursorclass=DictCursor, autocommit=False, read_timeout=20, write_timeout=20,
            )) as raw:
                report = transact(raw, str(args.server_uuid), args.apply)
    except ValueError as exc:
        parser.exit(2, f"Catalogue seed refused: {exc}\n")
    except Exception:
        parser.exit(2, "Catalogue seed outcome could not be confirmed. Check the target with a dry run.\n")
    print(json.dumps({"mode": "apply" if args.apply else "dry-run", **report}))


if __name__ == "__main__":
    main()
