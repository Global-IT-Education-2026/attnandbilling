"""Summarize historical demand, recorded teaching and planned end dates."""
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

from db import get_conn
from services.batch_syllabus_progress import batch_syllabus_progress


AS_OF = date(2026, 11, 22)
ROOT = Path(__file__).resolve().parent


def summarize(conn):
    cur = conn.cursor()
    cur.execute("START TRANSACTION READ ONLY")

    def rows(sql):
        return cur.execute(sql).fetchall()

    batches = rows("""
        SELECT b.id, b.batch_name, b.branch_id, b.course_id, c.course_name, b.status,
               DATE(b.start_date) AS started, DATE(b.end_date) AS due, u.full_name AS trainer,
               b.start_time, b.end_time,
               (SELECT COUNT(*) FROM student_batches sb JOIN students s ON s.id=sb.student_id AND s.institute_id=1
                WHERE sb.batch_id=b.id AND sb.status='active') AS roster
        FROM batches b JOIN branches br ON br.id=b.branch_id AND br.institute_id=1
        LEFT JOIN courses c ON c.id=b.course_id AND c.institute_id=1
        LEFT JOIN users u ON u.id=b.trainer_id AND u.institute_id=1
        WHERE b.branch_id IN (1,2) ORDER BY b.branch_id,b.end_date,b.id
    """)
    progress = batch_syllabus_progress(conn, 1, [b["id"] for b in batches])
    enrolments = rows("""
        SELECT b.branch_id,b.course_id,COALESCE(c.course_name,'Unmapped') AS course,
               LEFT(sb.joined_on,7) AS month,sb.student_id,sb.status
        FROM student_batches sb JOIN batches b ON b.id=sb.batch_id
        JOIN branches br ON br.id=b.branch_id AND br.institute_id=1
        JOIN students s ON s.id=sb.student_id AND s.institute_id=1
        LEFT JOIN courses c ON c.id=b.course_id AND c.institute_id=1
        WHERE b.branch_id IN(1,2) AND b.status<>'cancelled'
          AND sb.joined_on >= '2026-09-01' AND sb.joined_on < '2026-11-22'
    """)
    attendance = {r["batch_id"]:r for r in rows("""
        SELECT b.id AS batch_id, COUNT(DISTINCT CASE WHEN ar.status IN('present','late') THEN DATE(ar.attendance_date) END) AS attended_days,
               COUNT(DISTINCT DATE(ar.attendance_date)) AS marked_days,
               MAX(CASE WHEN ar.status IN('present','late') THEN DATE(ar.attendance_date) END) AS last_attended
        FROM attendance_records ar JOIN batches b ON b.id=ar.batch_id AND b.branch_id=ar.branch_id
        JOIN branches br ON br.id=b.branch_id AND br.institute_id=1
        JOIN students s ON s.id=ar.student_id AND s.institute_id=1
        WHERE b.branch_id IN (1,2) AND ar.attendance_date < '2026-11-22' GROUP BY b.id
    """)}
    taught = {r["batch_id"]:r for r in rows("""
        SELECT b.id AS batch_id,COUNT(DISTINCT DATE(DATE_ADD(t.taught_at, INTERVAL 330 MINUTE))) AS teaching_days,
               MAX(DATE(DATE_ADD(t.taught_at, INTERVAL 330 MINUTE))) AS last_taught
        FROM lms_batch_topic_progress t JOIN batches b ON b.id=t.batch_id
        JOIN branches br ON br.id=b.branch_id AND br.institute_id=1
        WHERE b.branch_id IN (1,2) AND t.taught_at<'2026-11-21 18:30:00' GROUP BY b.id
    """)}
    holidays = rows("""SELECT holiday_date,title FROM attendance_holidays
                        WHERE holiday_date BETWEEN '2026-12-01' AND '2027-02-28' ORDER BY holiday_date""")
    return batches,progress,enrolments,attendance,taught,holidays


def day(value):
    return date.fromisoformat(str(value)[:10]) if value else None


def render(data):
    batches, progress, enrolments, attendance, taught, holidays = data
    course_sets, month_sets = defaultdict(set), defaultdict(set)
    for e in enrolments:
        if e["status"] != "dropped":
            key = (e["branch_id"], e["course_id"], e["course"])
            course_sets[key].add(e["student_id"])
            month_sets[(*key, e["month"])].add(e["student_id"])
    course_order = sorted(course_sets, key=lambda k: (k[0], -len(course_sets[k]), k[2]))
    print("ENROLMENTS",len(enrolments),"dropped records",sum(e["status"]=="dropped" for e in enrolments))
    lines = [
        "# Head Office and Hoskote · Historical batch review",
        "",
        "Snapshot through 21 November 2026 IST. Course demand is unique students per branch/course with a non-dropped enrolment joined since 1 September, excluding cancelled batches. November is month-to-date. A student can appear in more than one course or month.",
        "",
        "ERP batch status can auto-close after the end date. Teaching and attendance dates show logged activity, and syllabus progress compares recorded topics with today's mapped syllabus.",
        "",
        "## Enrolment by course",
        "",
        "| Branch | Course | Sep | Oct | Nov 1–21 | Unique in period |",
        "|---|---|---:|---:|---:|---:|",
    ]
    for key in course_order:
        bid, cid, name = key
        counts = [len(month_sets[(*key,m)]) for m in ("2026-09","2026-10","2026-11")]
        branches = {1:"Head Office",2:"Hoskote"}
        lines.append(f"| {branches[bid]} | {name} | {' | '.join(map(str,counts))} | {len(course_sets[key])} |")
        print("DEMAND",bid,cid,name,counts,len(course_sets[key]))
    print("HOLIDAYS", holidays)
    totals = defaultdict(Counter)
    runway = defaultdict(Counter)
    lines.extend(["", "## Batch evidence", "",
        "| Branch | Batch | ERP status | Planned end | Trainer | Active enrolments | Attended days | LMS teaching days | Topics recorded | Latest attended | Latest teaching log | Review |",
        "|---|---|---|---|---|---:|---:|---:|---:|---|---|---|"])
    for b in batches:
        branch, bid = b["branch_id"], b["id"]
        p, a, t = progress[bid], attendance.get(bid,{}), taught.get(bid,{})
        due = day(b["due"])
        last_teaching, last_attended = day(t.get("last_taught")), day(a.get("last_attended"))
        flags = []
        key = (branch,b["status"])
        totals[key]["batches"] += 1
        totals[key]["teaching_evidence"] += bool(t)
        totals[key]["attendance_evidence"] += bool(a.get("attended_days"))
        totals[key]["any_evidence"] += bool(t or a.get("attended_days"))
        totals[key]["full_syllabus_now"] += bool(p["total_topics"] and p["completed_topics"] == p["total_topics"])
        totals[key]["mapped"] += bool(p["total_topics"])
        totals[key]["unverified_syllabus"] += bool(p["total_topics"] and p["completed_topics"] < p["total_topics"])
        if b["status"] != "cancelled" and due and due < AS_OF:
            if b["status"] == "active":
                totals[key]["past_due"] += 1
                flags.append("Active beyond planned end")
            if last_teaching and last_teaching > due:
                totals[key]["late_teaching_log"] += 1
                flags.append("Teaching logged after planned end")
            if last_attended and last_attended > due:
                totals[key]["late_attendance"] += 1
                flags.append("Attendance after planned end")
            if flags:
                totals[key]["late_signal"] += 1
                print("LATE",bid,b["batch_name"],b["status"],due,last_teaching,last_attended,p,flags)
        if b["status"] == "active" and due:
            month = due.isoformat()[:7]
            runway[(branch,month)]["batches"] += 1
            runway[(branch,month)]["enrolments"] += b["roster"]
            runway[(branch,month)]["partial_mapped"] += bool(p["total_topics"] and p["completed_topics"] < p["total_topics"])
            if due <= date(2026,12,7):
                print("NEAR",bid,branch,b["batch_name"],due,b["roster"],p["completed_topics"],p["total_topics"],b["trainer"])
        if not t and not a.get("attended_days"):
            flags.append("No positive attendance or teaching log")
        if b["status"]=="completed" and p["total_topics"] and p["completed_topics"] < p["total_topics"]:
            flags.append("ERP closed with incomplete LMS coverage")
        topics = f'{p["completed_topics"]}/{p["total_topics"]}' if p["total_topics"] else "No mapped syllabus"
        values = [branches[branch], f'{bid} · {b["batch_name"]}', b["status"], due or "—", b["trainer"] or "—",
                  b["roster"],a.get("attended_days",0),t.get("teaching_days",0),topics,last_attended or "—",last_teaching or "—",
                  "; ".join(flags) or "—"]
        lines.append("| " + " | ".join(str(v).replace("|","&#124;").replace("\n"," ") for v in values) + " |")
    for key,counts in totals.items():
        print("TOTAL",key,dict(counts))
    for key,counts in sorted(runway.items()):
        print("RUNWAY",key,dict(counts))
    (ROOT / "historical-batch-review.md").write_text("\n".join(lines)+"\n",encoding="utf-8")


if __name__ == "__main__":
    conn = get_conn()
    try:
        render(summarize(conn))
    finally:
        conn.rollback()
        conn.close()
