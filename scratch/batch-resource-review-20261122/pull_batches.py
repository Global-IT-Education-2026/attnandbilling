"""Read-only, batch-level production extract and scheduling analysis."""
import json
import os
import sys
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path

import pymysql


AS_OF = date(2026, 11, 22)
START = AS_OF - timedelta(days=28)
FORWARD = AS_OF + timedelta(days=14)
ROOT = Path(__file__).resolve().parent


def minutes(value):
    if value is None:
        return None
    if isinstance(value, timedelta):
        return int(value.total_seconds() // 60)
    hour, minute, *_ = str(value).split(":")
    return int(hour) * 60 + int(minute)


def extract():
    conn = pymysql.connect(host="127.0.0.1", port=3318, user="attn_app",
                           password=os.environ["MYSQL_PASSWORD"], database="global_it_erp_production",
                           cursorclass=pymysql.cursors.DictCursor, connect_timeout=8)
    with conn, conn.cursor() as cur:
        cur.execute("START TRANSACTION READ ONLY")

        def rows(query, params=()):
            cur.execute(query, params)
            return cur.fetchall()

        return {
            "branches": rows("""SELECT id, institute_id, branch_name, no_of_computers, opening_time, closing_time
                FROM branches WHERE institute_id IN (1,2) ORDER BY id"""),
            "batches": rows("""SELECT b.id, b.batch_name, b.branch_id, br.institute_id, c.course_name,
                       b.status, b.start_date, b.end_date, b.start_time, b.end_time, b.trainer_id,
                       u.full_name AS trainer, u.is_active AS trainer_active,
                       COUNT(sb.id) AS enrolments,
                       SUM(CASE WHEN sb.status='active' THEN 1 ELSE 0 END) AS active_enrolments,
                       SUM(CASE WHEN sb.status='active' AND sb.uses_own_laptop=1 THEN 1 ELSE 0 END) AS own_laptop,
                       SUM(CASE WHEN sb.status='active' AND COALESCE(sb.uses_own_laptop,0)=0 THEN 1 ELSE 0 END) AS pc_demand
                FROM batches b JOIN branches br ON br.id=b.branch_id AND br.institute_id IN (1,2)
                LEFT JOIN courses c ON c.id=b.course_id AND c.institute_id=br.institute_id
                LEFT JOIN users u ON u.id=b.trainer_id AND u.institute_id=br.institute_id
                LEFT JOIN student_batches sb ON sb.batch_id=b.id
                    AND EXISTS (SELECT 1 FROM students s WHERE s.id=sb.student_id AND s.institute_id=br.institute_id)
                GROUP BY b.id, b.batch_name, b.branch_id, br.institute_id, c.course_name,
                         b.status, b.start_date, b.end_date, b.start_time, b.end_time,
                         b.trainer_id, u.full_name, u.is_active ORDER BY br.institute_id,b.branch_id,b.id"""),
            "attendance_recent": rows("""SELECT r.batch_id, DATE(r.attendance_date) AS day, COUNT(*) AS marked,
                       SUM(r.status IN ('present','late')) AS present_or_late,
                       SUM(r.status='absent') AS absent, SUM(r.status='leave') AS on_leave,
                       SUM(CASE WHEN r.status IN ('present','late') AND sb.uses_own_laptop=0 THEN 1 ELSE 0 END) AS pc_proxy,
                       SUM(CASE WHEN r.status IN ('present','late') AND sb.uses_own_laptop IS NULL THEN 1 ELSE 0 END) AS unknown_device
                FROM attendance_records r JOIN batches b ON b.id=r.batch_id AND b.branch_id=r.branch_id
                JOIN branches br ON br.id=b.branch_id AND br.institute_id IN (1,2)
                JOIN students s ON s.id=r.student_id AND s.institute_id=br.institute_id
                LEFT JOIN student_batches sb ON sb.batch_id=r.batch_id AND sb.student_id=r.student_id
                WHERE r.attendance_date >= %s AND r.attendance_date < %s
                GROUP BY r.batch_id,DATE(r.attendance_date)""", (START, AS_OF)),
            "teaching_recent": rows("""SELECT t.batch_id, DATE(DATE_ADD(t.taught_at, INTERVAL 330 MINUTE)) AS day,
                       t.taught_by_user_id AS trainer_id, u.full_name AS trainer, COUNT(*) AS topic_marks
                FROM lms_batch_topic_progress t JOIN batches b ON b.id=t.batch_id
                JOIN branches br ON br.id=b.branch_id AND br.institute_id IN (1,2)
                LEFT JOIN users u ON u.id=t.taught_by_user_id AND u.institute_id=br.institute_id
                WHERE t.taught_at >= DATE_SUB(%s, INTERVAL 330 MINUTE)
                  AND t.taught_at < DATE_SUB(%s, INTERVAL 330 MINUTE)
                GROUP BY t.batch_id,DATE(DATE_ADD(t.taught_at, INTERVAL 330 MINUTE)),t.taught_by_user_id,u.full_name""",
                (START.isoformat() + " 00:00:00", AS_OF.isoformat() + " 00:00:00")),
            "inventory": rows("""SELECT br.id AS branch_id, a.category, a.status, a.`condition`, COUNT(*) AS assets
                FROM assets a JOIN branches br ON br.id=a.branch_id AND br.institute_id=a.institute_id
                WHERE br.institute_id IN (1,2) GROUP BY br.id,a.category,a.status,a.`condition`"""),
            "staff": rows("""SELECT id,full_name,institute_id,branch_id,role,is_active FROM users
                          WHERE institute_id IN (1,2) AND role IN ('admin','staff') ORDER BY institute_id,id"""),
            "calendar": rows("SELECT working_days FROM attendance_calendar_settings ORDER BY id"),
            "holidays": rows("SELECT holiday_date FROM attendance_holidays WHERE holiday_date >= %s AND holiday_date <= %s",
                             (AS_OF, FORWARD)),
        }


def analyse(data):
    calendar = data["calendar"]
    working_days = {int(day.strip()) for day in calendar[0]["working_days"].split(",")} if calendar else set(range(6))
    holidays = {str(row["holiday_date"])[:10] for row in data["holidays"]}
    recent = defaultdict(Counter)
    batch_index = {row["id"]: row for row in data["batches"]}
    staff = defaultdict(Counter)
    taught = defaultdict(set)
    for row in data["attendance_recent"]:
        for key in ("marked", "present_or_late", "absent", "on_leave", "pc_proxy", "unknown_device"):
            recent[row["batch_id"]][key] += int(row[key])
        recent[row["batch_id"]]["attendance_days"] += 1
    for row in data["teaching_recent"]:
        recent[row["batch_id"]]["topic_marks"] += row["topic_marks"]
        taught[row["batch_id"]].add(str(row["day"]))
        staff[row["trainer_id"]]["topic_marks"] += row["topic_marks"]
    for row in data["teaching_recent"]:
        staff[row["trainer_id"]]["teaching_batch_days"] += 1

    schedule = defaultdict(list)
    issues = []
    for batch in data["batches"]:
        for key in ("active_enrolments", "own_laptop", "pc_demand"):
            batch[key] = int(batch[key])
        batch["recent"] = dict(recent[batch["id"]])
        batch["recent"]["teaching_days"] = len(taught[batch["id"]])
        if batch["status"] != "active":
            continue
        starts = str(batch["start_date"] or "")[:10]
        ends = str(batch["end_date"] or "")[:10]
        if ends and ends < AS_OF.isoformat():
            issues.append({"batch": batch["id"], "issue": "active past end date"})
            continue
        begin, end = minutes(batch["start_time"]), minutes(batch["end_time"])
        if begin is None or end is None or end <= begin:
            issues.append({"batch": batch["id"], "issue": "missing or invalid time"})
            continue
        if not batch["trainer"] or not batch["trainer_active"]:
            issues.append({"batch": batch["id"], "issue": "missing or inactive trainer"})
        if batch["active_enrolments"] == 0:
            issues.append({"batch": batch["id"], "issue": "zero active enrolments"})
        for offset in range(1, 15):
            day = AS_OF + timedelta(days=offset)
            day_key = day.isoformat()
            if day.weekday() not in working_days or day_key in holidays:
                continue
            if (starts and starts > day_key) or (ends and ends < day_key):
                continue
            schedule[day_key].append((begin, end, batch))

    peaks = {}
    overlaps = {}
    for day, slots in schedule.items():
        points = sorted({minute for begin, end, _ in slots for minute in (begin, end)})
        for begin, end in zip(points, points[1:]):
            concurrent = [batch for start, stop, batch in slots if start <= begin < stop]
            by_branch, by_trainer = defaultdict(list), defaultdict(list)
            for batch in concurrent:
                by_branch[batch["branch_id"]].append(batch)
                if batch["trainer"] and batch["trainer_active"]:
                    by_trainer[batch["trainer_id"]].append(batch)
            for branch, batches in by_branch.items():
                demand = sum(batch["pc_demand"] for batch in batches)
                if branch not in peaks or demand > peaks[branch]["demand"]:
                    peaks[branch] = dict(demand=demand, day=day, begin=begin, end=end,
                                         batches=[batch["id"] for batch in batches])
            for trainer, batches in by_trainer.items():
                if len(batches) > 1:
                    key = tuple(sorted(batch["id"] for batch in batches))
                    overlaps.setdefault(key, dict(trainer=trainer, sample_day=day, begin=begin, end=end, batches=key))
        for begin, end, batch in slots:
            if batch["trainer"] and batch["trainer_active"]:
                staff[batch["trainer_id"]]["scheduled_minutes_including_overlaps"] += end - begin
        for begin, end in zip(points, points[1:]):
            for trainer in {batch["trainer_id"] for start, stop, batch in slots
                            if start <= begin < stop and batch["trainer"] and batch["trainer_active"]}:
                staff[trainer]["scheduled_unique_minutes"] += end - begin

    data.update({
        "as_of_ist": AS_OF.isoformat(),
        "history": [START.isoformat(), (AS_OF - timedelta(days=1)).isoformat()],
        "forecast": [(AS_OF + timedelta(days=1)).isoformat(), FORWARD.isoformat()],
        "working_days_monday_zero": sorted(working_days),
        "peaks": peaks, "trainer_overlap_patterns": list(overlaps.values()),
        "staff_metrics": dict(staff), "batch_issues": issues,
    })
    print("calendar", calendar, "holidays", holidays)
    for branch in data["branches"]:
        bid = branch["id"]
        batches = [row for row in data["batches"] if row["branch_id"] == bid]
        horizon = {batch["id"] for slots in schedule.values() for _, _, batch in slots if batch["branch_id"] == bid}
        history = Counter()
        for item in batches:
            history.update(item["recent"])
        print(branch, Counter(row["status"] for row in batches), "scheduled", len(horizon),
              "history", dict(history), "peak", peaks.get(bid), "issues",
              Counter(item["issue"] for item in issues if batch_index[item["batch"]]["branch_id"] == bid))
    for person in data["staff"]:
        metrics = staff.get(person["id"])
        if metrics:
            print("staff", person["id"], person["full_name"], person["branch_id"], dict(metrics))
    print("overlap patterns", len(overlaps), "cross branch", sum(
        len({batch_index[bid]["branch_id"] for bid in pair}) > 1 for pair in overlaps))
    for branch, peak in peaks.items():
        print("peak batches", branch, [(bid, batch_index[bid]["batch_name"], batch_index[bid]["pc_demand"]) for bid in peak["batches"]])
    print("inventory", data["inventory"])
    return data


def write_roster(data, filename="batch-roster.md"):
    def text(value):
        return str(value or "—").replace("|", "&#124;").replace("\n", " ").replace("\r", " ")

    lines = [
        "# ERP batch roster",
        "",
        "Snapshot: 22 November 2026 (IST). Recent activity: 25 October–21 November.",
        "Active enrolments and PC demand describe the current roster. Attendance counts are individual marks.",
        "PC demand assumes one shared computer per active enrolment without a personal laptop.",
    ]
    for branch in data["branches"]:
        lines.extend([
            "", f"## {branch['branch_name']} (Branch {branch['id']})", "",
            "| ID | Batch | Status | Start–end | Time | Trainer | Active enrolments | PC demand | Marked | Present/late | Teaching days |",
            "|---|---|---|---|---|---|---:|---:|---:|---:|---:|",
        ])
        for batch in data["batches"]:
            if batch["branch_id"] != branch["id"]:
                continue
            recent = batch["recent"]
            values = [batch["id"], text(batch["batch_name"]), text(batch["status"]),
                      f'{text(batch["start_date"])} – {text(batch["end_date"])}',
                      f'{text(batch["start_time"])} – {text(batch["end_time"])}', text(batch["trainer"]),
                      batch["active_enrolments"], batch["pc_demand"], recent.get("marked", 0),
                      recent.get("present_or_late", 0), recent["teaching_days"]]
            lines.append("| " + " | ".join(map(str, values)) + " |")
    (ROOT / filename).write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    if "--global-it-only" in sys.argv:
        snapshot = json.loads((ROOT / "batch-resource-data.json").read_text(encoding="utf-8"))
        snapshot["branches"] = [row for row in snapshot["branches"] if row["id"] in (1, 2)]
        snapshot["batches"] = [row for row in snapshot["batches"] if row["branch_id"] in (1, 2)]
        batch_ids = {row["id"] for row in snapshot["batches"]}
        for key in ("attendance_recent", "teaching_recent"):
            snapshot[key] = [row for row in snapshot[key] if row["batch_id"] in batch_ids]
        snapshot["inventory"] = [row for row in snapshot["inventory"] if row["branch_id"] in (1, 2)]
        snapshot["staff"] = [row for row in snapshot["staff"] if row["institute_id"] == 1]
        data = analyse(snapshot)
        (ROOT / "head-office-hoskote-data.json").write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
        write_roster(data, "head-office-hoskote-roster.md")
    else:
        data = analyse(extract())
        (ROOT / "batch-resource-data.json").write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
        write_roster(data)
