from datetime import date, datetime, timedelta, timezone
import re
from urllib.parse import urlencode

from werkzeug.exceptions import Forbidden

from db import log_activity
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
        try:
            oldest = datetime.fromisoformat(str(row["oldest_at"])).astimezone(timezone.utc)
        except ValueError:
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
        """SELECT id, name, stage, next_followup_date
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

    cur.execute(
        """
        UPDATE leads
        SET stage = ?,
            status = ?,
            next_followup_date = ?,
            updated_at = ?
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
