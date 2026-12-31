from datetime import date, datetime, timedelta, timezone
from collections import Counter, defaultdict
import json
import re
from urllib.parse import urlencode

from werkzeug.exceptions import Forbidden

from db import _get_table_columns_set, log_activity
from services.billing_scope import require_actor
from services.tenant_context import get_current_institute_id, get_current_tenant

EDITABLE_STAGES = [
    "New Lead",
    "Contacted",
    "Interested",
    "Visit Scheduled",
    "Demo",
    "Counseling Done",
    "Follow-up",
]

VALID_STAGES = [*EDITABLE_STAGES, "Converted", "Lost"]
TERMINAL_STAGES = {"Converted", "Lost"}
IST = timezone(timedelta(hours=5, minutes=30))
ACCOUNTABILITY_LABELS = {
    "untouched": "Untouched 24h+",
    "response": "Avg First Response Time",
    "overdue": "Overdue",
    "calls": "Calls / Follow-ups Logged Today",
    "rescheduled": "Rescheduled 3+×",
}
FOLLOWUP_SLOTS = {
    "morning": "Morning (10–12)",
    "afternoon": "Afternoon (12–3)",
    "evening": "Evening (3–6)",
}


def crm_timestamp(value):
    try:
        # Legacy CRM timestamps use server local time, as in the website alert.
        return datetime.fromisoformat(str(value)).astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def owner_accountability(conn, institute_id, now):
    """Return the underlying lead IDs and values shared by KPIs and drilldowns."""
    if require_actor(conn, institute_id)["role"] != "admin":
        raise Forbidden()
    today = now.astimezone(IST).date()
    leads = conn.execute("""
        SELECT id, assigned_to_id, stage, status, is_deleted, created_at,
               followup_count, next_followup_date
        FROM leads WHERE institute_id = ?
    """, (institute_id,)).fetchall()
    followups = conn.execute("""
        SELECT f.lead_id, f.user_id, f.created_at, f.outcome
        FROM followups f JOIN leads l ON l.id = f.lead_id AND l.institute_id = f.institute_id
        WHERE f.institute_id = ?
    """, (institute_id,)).fetchall()

    queues = {metric: defaultdict(list) for metric in ACCOUNTABILITY_LABELS}
    first_response = {}
    reschedules = Counter()
    for followup in followups:
        lead_id = followup["lead_id"]
        timestamp = crm_timestamp(followup["created_at"])
        if timestamp is not None:
            first_response[lead_id] = min(timestamp, first_response.get(lead_id, timestamp))
            if timestamp.astimezone(IST).date() == today:
                queues["calls"][followup["user_id"]].append((lead_id, 1))
        if followup["outcome"] == "Call Later":
            reschedules[lead_id] += 1

    for lead in leads:
        if lead["is_deleted"]:
            continue
        lead_id, owner = lead["id"], lead["assigned_to_id"]
        created = crm_timestamp(lead["created_at"])
        first = first_response.get(lead_id)
        if created is not None and first is not None and first >= created:
            queues["response"][owner].append((lead_id, (first - created).total_seconds() / 60))
        if lead["status"] != "active":
            continue
        if (lead["stage"] == "New Lead" and not lead["followup_count"]
                and created is not None and now - created >= timedelta(hours=24)):
            queues["untouched"][owner].append((lead_id, 1))
        due = _parse_yyyy_mm_dd(lead["next_followup_date"])
        if due is not None and due < today:
            queues["overdue"][owner].append((lead_id, 1))
        if reschedules[lead_id] >= 3:
            queues["rescheduled"][owner].append((lead_id, 1))
    return queues


def accountability_panel(conn, institute_id, now, selected_user=None):
    queues = owner_accountability(conn, institute_id, now)

    def summary(owner=None):
        values = {}
        for metric, grouped in queues.items():
            entries = grouped.get(owner, []) if owner is not None else [
                entry for group in grouped.values() for entry in group
            ]
            if metric == "response":
                values[metric] = round(sum(value for _, value in entries) / len(entries), 1) if entries else None
            else:
                values[metric] = len(entries)
        return values

    users = conn.execute("""
        SELECT id, full_name, username FROM users
        WHERE institute_id = ? ORDER BY full_name, username
    """, (institute_id,)).fetchall()
    return {
        "labels": ACCOUNTABILITY_LABELS,
        "totals": summary() if selected_user is None else None,
        "users": [
            (user["id"], user["full_name"] or user["username"], summary(user["id"]))
            for user in users if selected_user is None or user["id"] == selected_user
        ],
    }


def has_followup_time(conn, table):
    return "next_followup_time" in _get_table_columns_set(conn.cursor(), table)


def parse_followup_time(value):
    value = (value or "").strip()
    if not value:
        return None
    if value in FOLLOWUP_SLOTS or re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
        return value
    raise ValueError("Choose a follow-up slot or enter a valid time.")


def followup_time_label(value):
    return FOLLOWUP_SLOTS.get(value, value or "")


def log_lead_changes(conn, lead, actor, action, changes, *, allowed_values=None):
    """Write the audit and its lead mutation in the same transaction."""
    diff = {}
    safe_values = {"stage": VALID_STAGES, "status": ("active", "lost", "converted"),
                   **(allowed_values or {})}
    for field, new in changes.items():
        old = lead.get(field)
        if old == new:
            continue
        if field in safe_values:
            diff[field] = {"old": old if old in safe_values[field] else None,
                           "new": new if new in safe_values[field] else None}
        elif field in {"last_contact_date", "next_followup_date"}:
            dates = [_parse_yyyy_mm_dd(value) for value in (old, new)]
            diff[field] = dict(zip(("old", "new"), (value.isoformat() if value else None for value in dates)))
        elif field in {"assigned_to_id", "branch_id"}:
            label_query = (
                "SELECT COALESCE(full_name, username) AS label FROM users WHERE id = ? AND institute_id = ?"
                if field == "assigned_to_id" else
                "SELECT branch_name AS label FROM branches WHERE id = ? AND institute_id = ?"
            )
            labels = []
            for identifier in (old, new):
                row = (conn.execute(label_query, (identifier, lead["institute_id"])).fetchone()
                       if identifier is not None else None)
                labels.append(row["label"] if row else None)
            diff[field] = dict(zip(("old", "new"), labels))
        else:
            # Free text can contain credentials or contact information.
            diff[field] = {"old": "[redacted]" if old is not None else None,
                           "new": "[redacted]" if new is not None else None}
    if diff:
        conn.execute("""
            INSERT INTO activity_logs
                (institute_id, user_id, branch_id, action_type, module_name, record_id, description, created_at)
            VALUES (?, ?, ?, ?, 'leads', ?, ?, ?)
        """, (lead["institute_id"], actor["id"], actor["branch_id"], action, lead["id"],
              json.dumps({"changes": diff}), datetime.now(IST).isoformat(timespec="seconds")))


def _activity_changes(description):
    try:
        value = json.loads(description or "")
    except ValueError:
        return {}
    changes = value.get("changes") if isinstance(value, dict) else None
    if not isinstance(changes, dict):
        return {}
    return {
        field: values for field, values in changes.items()
        if isinstance(values, dict) and values.keys() == {"old", "new"}
    }


def activity_description(description, action):
    if action not in {"lead_edited", "lead_reassigned", "lead_unassigned", "lead_marked_lost", "stage_changed"}:
        return description
    changes = _activity_changes(description)
    if not changes:
        return description
    return " · ".join(
        f"{field.replace('_', ' ').capitalize()}: {values['old'] or '—'} → {values['new'] or '—'}"
        for field, values in changes.items()
    )


def stage_rolled_back(old, new):
    return (old in VALID_STAGES and new in EDITABLE_STAGES
            and VALID_STAGES.index(old) > VALID_STAGES.index(new))


def lead_exceptions(conn, institute_id, now):
    if require_actor(conn, institute_id)["role"] != "admin":
        raise Forbidden()
    rows = conn.execute("""
        SELECT al.action_type, al.description, al.created_at,
               l.id AS lead_id, l.name, l.is_deleted
        FROM activity_logs al
        LEFT JOIN leads l ON l.id = al.record_id AND l.institute_id = al.institute_id
        WHERE al.institute_id = ? AND al.module_name = 'leads'
          AND al.action_type IN ('lead_deleted', 'lead_restored', 'lead_reassigned',
              'lead_unassigned', 'lead_lost', 'lead_marked_lost', 'lead_edited', 'stage_changed')
          AND al.created_at >= ?
        ORDER BY al.id DESC
    """, (institute_id, (now - timedelta(days=8)).date().isoformat())).fetchall()
    labels = {
        "lead_deleted": "Lead deleted", "lead_restored": "Lead restored",
        "lead_reassigned": "Lead reassigned", "lead_unassigned": "Lead unassigned",
        "lead_lost": "Lead marked lost", "lead_marked_lost": "Lead marked lost",
    }
    events = []
    for row in rows:
        timestamp = crm_timestamp(row["created_at"])
        if timestamp is None or not now - timedelta(days=7) <= timestamp <= now:
            continue
        label = labels.get(row["action_type"])
        if label is None:
            changes = _activity_changes(row["description"])
            stage = changes.get("stage", {})
            old, new = stage.get("old"), stage.get("new")
            if row["action_type"] == "stage_changed" and not stage:
                old, _, new = (row["description"] or "").rsplit(" - ", 1)[-1].partition(" -> ")
            labels_for_edit = []
            if "notes" in changes:
                labels_for_edit.append("Initial notes edited")
            if stage_rolled_back(old, new):
                labels_for_edit.append("Stage rolled back")
            if not labels_for_edit:
                continue
            label = " · ".join(labels_for_edit)
        events.append({
            "lead_id": row["lead_id"], "name": row["name"], "is_deleted": row["is_deleted"],
            "label": label, "timestamp": timestamp.astimezone(IST),
        })
    return sorted(events, key=lambda event: event["timestamp"], reverse=True)[:12]


def whatsapp_link(lead):
    """Build a click-to-chat link using the current institute's branding."""
    number = re.sub(r"[^0-9]", "", lead.get("whatsapp") or lead.get("phone") or "")
    if not re.fullmatch(r"(?:91|0)?[6-9][0-9]{9}", number):
        return ""

    tenant = get_current_tenant()
    sender = tenant.short_name if tenant and tenant.short_name else "the admissions team"
    course = lead.get("interested_courses") or "your course"
    messages = {
        "New Lead": f"Thanks for your interest in {course}. How can we help?",
        "Contacted": f"I'm following up on our conversation about {course}. Any questions?",
        "Visit Scheduled": f"I'm confirming your visit about {course}. Does the scheduled time still work?",
    }
    greeting = messages.get(lead.get("stage"), f"Can we help with next steps for {course}?")
    message = f"Hi! This is {sender}. {greeting}"
    return f"https://wa.me/91{number[-10:]}?{urlencode({'text': message})}"


def _parse_yyyy_mm_dd(value):
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        return None


def _parse_updated_at_date(value):
    text = (value or "").strip()
    if not text:
        return None
    # updated_at is ISO datetime text in this codebase.
    day_part = text.split("T", 1)[0]
    return _parse_yyyy_mm_dd(day_part)


def compute_lead_score(lead_data):
    lead_source = (lead_data.get("lead_source") or "").strip()
    start_timeframe = (lead_data.get("start_timeframe") or "").strip()
    education_status = (lead_data.get("education_status") or "").strip()
    career_goal = (lead_data.get("career_goal") or "").strip()

    score = 0

    if lead_source in ["Walk-in", "Referral"]:
        score += 25
    elif lead_source in ["Instagram", "WhatsApp", "College Campaign"]:
        score += 15
    elif lead_source:
        score += 10

    if start_timeframe == "Immediately":
        score += 25
    elif start_timeframe == "Within 1 Week":
        score += 20
    elif start_timeframe == "Within 1 Month":
        score += 10
    elif start_timeframe == "Exploring":
        score += 5

    if education_status in ["Degree Student", "Graduate", "Job Seeker", "Working Professional"]:
        score += 20
    elif education_status:
        score += 10

    if career_goal in ["Job", "Skill Development", "Career Switch"]:
        score += 20
    elif career_goal:
        score += 10

    return min(score, 100)


def map_stage_to_status(stage):
    if stage == "Converted":
        return "converted"
    if stage == "Lost":
        return "lost"
    return "active"


def get_followup_status(next_followup_date, today=None):
    due_date = _parse_yyyy_mm_dd(next_followup_date)
    if not due_date:
        return "none"

    current_day = today or date.today()
    if due_date < current_day:
        return "overdue"
    if due_date == current_day:
        return "today"
    return "upcoming"


def get_inactive_days(last_contact_date, updated_at, today=None):
    current_day = today or date.today()
    contact_day = _parse_yyyy_mm_dd(last_contact_date)
    base_day = contact_day or _parse_updated_at_date(updated_at)
    if not base_day:
        return None
    return max((current_day - base_day).days, 0)


def get_lead_temperature(score, followup_status, stage):
    stage_name = (stage or "").strip()
    if stage_name == "Converted":
        return "Converted"
    if stage_name == "Lost":
        return "Lost"

    if score is None:
        score = 0
    try:
        numeric_score = int(score)
    except (TypeError, ValueError):
        numeric_score = 0

    if numeric_score >= 60:
        return "Hot"
    if numeric_score >= 40:
        return "Warm"
    return "Cold"


def get_next_action(lead):
    stage = (lead.get("stage") or "").strip()
    followup_status = get_followup_status(lead.get("next_followup_date"))

    if stage == "Converted":
        return "Converted"
    if stage == "Lost":
        return "Closed as lost"
    if followup_status == "overdue":
        return "Call immediately"
    if stage == "New Lead":
        return "Call and qualify"
    if stage == "Contacted":
        return "Understand course interest"
    if stage == "Interested":
        return "Schedule counseling"
    if stage == "Counseling Done":
        return "Discuss fees/parents"
    if stage == "Follow-up":
        return "Complete follow-up"
    return "Review and follow up"


def enrich_lead_for_crm(lead, today=None):
    lead_dict = dict(lead)
    today = today or datetime.now(IST).date()
    followup_status = get_followup_status(lead_dict.get("next_followup_date"), today=today)
    score = lead_dict.get("lead_score")
    stage = lead_dict.get("stage")

    lead_dict["followup_status"] = followup_status
    if stage in TERMINAL_STAGES or lead_dict.get("status") in ("converted", "lost"):
        lead_dict["followup_status"] = "none"
        followup_status = "none"
    due_date = _parse_yyyy_mm_dd(lead_dict.get("next_followup_date"))
    lead_dict["overdue_days"] = (today - due_date).days if followup_status == "overdue" else 0
    lead_dict["inactive_days"] = get_inactive_days(
        lead_dict.get("last_contact_date"),
        lead_dict.get("updated_at"),
        today=today,
    )
    lead_dict["temperature"] = get_lead_temperature(score, followup_status, stage)
    lead_dict["next_action"] = get_next_action(lead_dict)

    return lead_dict


def get_next_stages(current_stage):
    stage_flow = {
        "New Lead": [{"name": "Contacted", "color": "primary"}],
        "Contacted": [{"name": "Interested", "color": "info"}],
        "Interested": [{"name": "Counseling Done", "color": "warning"},
                       {"name": "Visit Scheduled", "color": "info"}],
        "Visit Scheduled": [{"name": "Demo", "color": "info"}],
        "Demo": [{"name": "Counseling Done", "color": "warning"}],
        "Counseling Done": [{"name": "Follow-up", "color": "secondary"}],
        "Follow-up": [
            {"name": "Converted", "color": "success"},
            {"name": "Lost", "color": "danger"},
        ],
        "Converted": [],
        "Lost": [],
    }
    return stage_flow.get(current_stage, [])


def followup_reminder_counts(conn, institute_id, actor, today):
    """Match the CRM follow-up view: admins see the institute, staff their own leads."""
    scope = "" if actor["role"] == "admin" else " AND assigned_to_id = ?"
    params = [today, today, institute_id, today]
    if scope:
        params.append(actor["id"])
    row = conn.execute(f"""
        SELECT COALESCE(SUM(CASE WHEN parse_date(next_followup_date) < ? THEN 1 ELSE 0 END), 0) AS overdue,
               COALESCE(SUM(CASE WHEN parse_date(next_followup_date) = ? THEN 1 ELSE 0 END), 0) AS due_today
        FROM leads WHERE institute_id = ? AND status = 'active' AND is_deleted = 0
          AND parse_date(next_followup_date) <= ? {scope}
    """, params).fetchone()
    return {"overdue": int(row["overdue"]), "due_today": int(row["due_today"])}


def website_enquiry_counts(conn):
    """Return the aggregate for the current, freshly authorized CRM actor."""
    institute_id = get_current_institute_id()
    empty = {"count": 0, "latest_id": 0, "oldest_minutes": 0}
    try:
        actor = require_actor(conn, institute_id)
    except Forbidden:
        return empty

    scope = "" if actor["role"] == "admin" else " AND assigned_to_id = ?"
    params = [institute_id]
    if scope:
        params.append(actor["id"])
    # Compare the oldest timestamp per offset so server-local manual entries
    # and offset-bearing website intake entries are ordered by their actual age.
    rows = conn.execute(f"""
        SELECT COUNT(*) AS enquiry_count, MAX(id) AS latest_id,
               MIN(REPLACE(created_at, ' ', 'T')) AS oldest_at
        FROM leads
        WHERE institute_id = ? AND status = 'active' AND is_deleted = 0
          AND lead_source = 'Website' AND stage = 'New Lead'
          AND COALESCE(followup_count, 0) = 0 {scope}
        GROUP BY CASE
            WHEN substr(created_at, -6, 1) IN ('+', '-') AND substr(created_at, -3, 1) = ':'
            THEN substr(created_at, -6)
            WHEN substr(created_at, -1) = 'Z' THEN 'Z'
            ELSE ''
        END
    """, params).fetchall()
    if not rows:
        return empty

    now = datetime.now(timezone.utc)
    oldest_minutes = 0
    for row in rows:
        oldest = crm_timestamp(row["oldest_at"])
        if oldest is None:
            continue
        oldest_minutes = max(oldest_minutes, int((now - oldest).total_seconds() // 60))
    return {
        "count": sum(int(row["enquiry_count"]) for row in rows),
        "latest_id": max(int(row["latest_id"]) for row in rows),
        "oldest_minutes": oldest_minutes,
    }


def log_lead_activity(conn, lead_id, user_id, action_type, description):
    from services.tenant_context import get_current_institute_id

    current_inst = get_current_institute_id(default=1)
    cur = conn.cursor()
    cur.execute(
        "SELECT branch_id FROM users WHERE id = ? AND institute_id = ?",
        (user_id, current_inst),
    )
    user_row = cur.fetchone()
    branch_id = user_row["branch_id"] if user_row else None

    log_activity(
        user_id=user_id,
        branch_id=branch_id,
        action_type=action_type,
        module_name="leads",
        record_id=lead_id,
        description=description,
        conn=conn,
        institute_id=current_inst,
    )


def update_lead_stage(conn, lead_id, new_stage, user_id):
    from services.tenant_context import get_current_institute_id

    if new_stage not in VALID_STAGES:
        raise ValueError("Invalid stage selected.")

    cur = conn.cursor()
    current_inst = get_current_institute_id(default=1)
    cur.execute(
        """SELECT *
           FROM leads WHERE id = ? AND institute_id = ?""",
        (lead_id, current_inst),
    )
    lead = cur.fetchone()
    if not lead:
        return None

    old_stage = lead["stage"]
    status = map_stage_to_status(new_stage)
    next_followup_date = None if status in ("converted", "lost") else lead["next_followup_date"]
    now = datetime.now().isoformat(timespec="seconds")

    clear_time = (", next_followup_time = NULL" if next_followup_date is None
                  and "next_followup_time" in lead.keys() else "")
    cur.execute(
        f"""
        UPDATE leads
        SET stage = ?,
            status = ?,
            next_followup_date = ?,
            updated_at = ? {clear_time}
        WHERE id = ? AND institute_id = ?
        """,
        (new_stage, status, next_followup_date, now, lead_id, current_inst),
    )

    log_lead_activity(
        conn=conn,
        lead_id=lead_id,
        user_id=user_id,
        action_type="stage_changed",
        description=f"Lead stage changed: {lead['name']} - {old_stage} -> {new_stage}",
    )

    return {
        "old_stage": old_stage,
        "new_stage": new_stage,
        "status": status,
        "updated_at": now,
    }
