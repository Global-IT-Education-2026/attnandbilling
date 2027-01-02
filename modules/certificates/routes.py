import datetime
# pyrefly: ignore [missing-import]
from flask import render_template, request, redirect, url_for, session, flash, jsonify, abort, current_app
from db import get_conn, get_company_profile
from services.storage import get_storage_service
from services.tenant_context import get_current_institute_id
import logging
from modules.core.utils import lms_content_manager_required, admin_required
from . import certificates_bp

logger = logging.getLogger("app.certificates")
from .services import EligibilityService, CertificateService
from .automatic import find_certificate_candidates
from services.branch_exam_grading import requires_staff_grading
from .verifier import verify_certificate_number, verify_certificate_signed
from .generator import get_certificate_render_data
from .audit import log_certificate_action
from . import fulfillment

# ---------------------------------------------------------------------------
# Student Portal Auth Helper
# ---------------------------------------------------------------------------
def _student_required():
    if "student_id" not in session:
        return True, redirect(url_for("students.login"))
    return False, None

def _get_client_info():
    ip = request.headers.get('X-Forwarded-For', request.remote_addr)
    if ip and ',' in ip:
        ip = ip.split(',')[0].strip()
    ua = request.headers.get('User-Agent', '')
    return ip, ua


def _certificate_actor(conn, institute_id):
    """Resolve current staff privileges from the account and institute membership."""
    if (not session.get("user_id") or session.get("institute_id") != institute_id
            or session.get("support_session_id") or session.get("platform_account_id")):
        return None
    actor = conn.execute(
        """SELECT u.id, u.role
           FROM users u
           JOIN institute_memberships m ON m.user_id = u.id AND m.institute_id = u.institute_id
           WHERE u.id = ? AND u.institute_id = ? AND u.is_active = 1 AND m.is_active = 1
             AND ((u.role = 'admin' AND m.membership_role = 'institute_admin')
               OR (u.role = 'staff' AND m.membership_role = 'staff'))""",
        (session["user_id"], institute_id),
    ).fetchone()
    if not actor or actor["role"] != session.get("role"):
        return None
    return actor

# ---------------------------------------------------------------------------
# Public Verification Page
# ---------------------------------------------------------------------------
@certificates_bp.route("/verify-certificate", methods=["GET"])
@certificates_bp.route("/verify-certificate/", methods=["GET"])
@certificates_bp.route("/verify-certificate/<cert_no>", methods=["GET"])
def verify_certificate(cert_no=None):
    if not cert_no:
        return render_template("certificates/verify.html", cert=None, cert_no=None)
    conn = get_conn()
    try:
        data = verify_certificate_number(conn, cert_no)
        if data:
            ip, ua = _get_client_info()
            # Log verification check in audit log
            log_certificate_action(
                conn, data["certificate_id"], "Verified",
                performed_by=None,
                ip_address=ip,
                user_agent=ua,
                reason="Public certificate verification page queried"
            )
            conn.commit()
        return render_template("certificates/verify.html", cert=data, cert_no=cert_no)
    finally:
        conn.close()


@certificates_bp.route("/verify-certificate/<int:cert_id>/<token>", methods=["GET"])
def verify_certificate_qr(cert_id, token):
    conn = get_conn()
    try:
        data = verify_certificate_signed(conn, cert_id, token)
        if data:
            ip, ua = _get_client_info()
            log_certificate_action(
                conn, data["certificate_id"], "Verified",
                performed_by=None,
                ip_address=ip,
                user_agent=ua,
                reason="Public signed certificate QR verification page queried"
            )
            conn.commit()
        return render_template(
            "certificates/verify.html",
            cert=data,
            cert_no=data["certificate_number"] if data else None
        )
    finally:
        conn.close()

# ---------------------------------------------------------------------------
# API Log Action (Downloaded/Printed)
# ---------------------------------------------------------------------------
@certificates_bp.route("/api/certificates/<int:cert_id>/log-action", methods=["POST"])
def api_log_action(cert_id):
    data = request.get_json(silent=True)
    action = data.get("action") if isinstance(data, dict) else None
    if action not in ("Downloaded", "Printed", "Viewed"):
        return jsonify({"success": False, "error": "Invalid action"}), 400

    conn = get_conn()
    try:
        institute_id = get_current_institute_id(default=1)
        cert = conn.execute(
            """SELECT c.student_id, s.portal_enabled, s.status AS student_status
               FROM certificates c
               JOIN students s ON s.id = c.student_id AND s.institute_id = c.institute_id
               WHERE c.id = ? AND c.institute_id = ?""",
            (cert_id, institute_id),
        ).fetchone()
        if not cert:
            return jsonify({"success": False, "error": "Certificate not found"}), 404

        user_id = None
        if session.get("user_id") is not None:
            actor = _certificate_actor(conn, institute_id)
            if not actor:
                return jsonify({"success": False, "error": "Unauthorized"}), 403
            user_id = actor["id"]
        elif not (session.get("student_id") == cert["student_id"]
                  and session.get("institute_id") == institute_id
                  and cert["portal_enabled"] and cert["student_status"] != "dropped"):
            return jsonify({"success": False, "error": "Unauthorized"}), 403

        ip, ua = _get_client_info()
        
        log_certificate_action(
            conn, cert_id, action,
            performed_by=user_id,
            ip_address=ip,
            user_agent=ua,
            institute_id=institute_id,
        )
        conn.commit()
        return jsonify({"success": True})
    finally:
        conn.close()

# ---------------------------------------------------------------------------
# Clean Render (A4 aspect-ratio sheet representation)
# ---------------------------------------------------------------------------
@certificates_bp.route("/student/certificates/render/<int:cert_id>", methods=["GET"])
def render_certificate(cert_id):
    conn = get_conn()
    try:
        # Fetch certificate details
        cert = conn.execute("SELECT student_id, certificate_number FROM certificates WHERE id = ?", (cert_id,)).fetchone()
        if not cert:
            abort(404)

        # Enforce security context
        is_admin = session.get("user_id") is not None and session.get("role") in ("admin", "staff")
        is_student = session.get("student_id") == cert["student_id"]

        if not is_admin and not is_student:
            abort(403)

        base_url = request.url_root
        data = get_certificate_render_data(conn.cursor(), cert_id, base_url)
        if not data:
            abort(404)

        # Fetch settings to check overrides
        settings = EligibilityService.get_settings(conn.cursor())

        return render_template(
            "certificates/view.html",
            cert=data["certificate"],
            template=data["template"],
            month=data["completion_month"],
            year=data["completion_year"],
            qr_base64=data["qr_base64"],
            overlay_styles=data["overlay_styles"],
            settings=settings,
            standalone=True
        )
    finally:
        conn.close()

# ---------------------------------------------------------------------------
# Student Portal Page
# ---------------------------------------------------------------------------
@certificates_bp.route("/student/certificates", methods=["GET"])
def student_certificates_list():
    redirect_required, response = _student_required()
    if redirect_required:
        return response

    student_id = session["student_id"]
    conn = get_conn()
    try:
        # Before showing page, execute self-healing eligibility checks on student programs
        # to auto-generate any missing eligible certificates.
        cur = conn.cursor()
        settings = EligibilityService.get_settings(cur)
        
        if settings.get("auto_generate_certificates", 1) == 1 and not requires_staff_grading(cur, student_id):
            # Exams store a program ID; resolve its invoiced course before issuance.
            pass_threshold = settings.get("default_pass_percentage", 50.0)
            invoiced_courses = find_certificate_candidates(
                cur, get_current_institute_id(default=1), pass_threshold, student_id=student_id
            )
            
            for c in invoiced_courses:
                try:
                    # Attempt transactional issuance (will skip if already exists or not eligible)
                    CertificateService.issue_certificate(
                        conn, student_id, c["course_id"],
                        performed_by=None,
                        ip_address="System Auto",
                        user_agent="System Auto-Generation Flow"
                    )
                    conn.commit()
                except ValueError:
                    # Candidate selection does not replace the full eligibility check.
                    conn.rollback()
                except Exception:
                    conn.rollback()
                    logger.exception("Automatic certificate issuance failed for student_id=%s course_id=%s",
                                     student_id, c['course_id'])

        # Fetch student's issued certificates
        certs = conn.execute(
            """
            SELECT c.*, t.background_filename, cr.course_name
            FROM certificates c
            JOIN certificate_templates t ON t.id = c.template_id
            JOIN courses cr ON cr.id = c.course_id
            WHERE c.student_id = ? AND c.institute_id = ?
            ORDER BY c.issue_date DESC, c.id DESC
            """,
            (student_id, get_current_institute_id(default=1))
        ).fetchall()
        
        # Load Company Info
        company = get_company_profile()
        
        return render_template("certificates/my_certificates.html", certs=certs, company=company)
    finally:
        conn.close()

# ---------------------------------------------------------------------------
# Student Certificate Full View
# ---------------------------------------------------------------------------
@certificates_bp.route("/student/certificates/view/<int:cert_id>", methods=["GET"])
def student_certificate_view(cert_id):
    conn = get_conn()
    try:
        cert = conn.execute("SELECT student_id, certificate_number FROM certificates WHERE id = ?", (cert_id,)).fetchone()
        if not cert:
            abort(404)

        # Enforce security context: must be admin OR the student mapped to the cert
        is_admin = session.get("user_id") is not None and session.get("role") in ("admin", "staff")
        is_student = session.get("student_id") == cert["student_id"]

        if not is_admin and not is_student:
            if "student_id" not in session and "user_id" not in session:
                return redirect(url_for("students.login"))
            abort(403)

        # Log viewing action
        ip, ua = _get_client_info()
        log_certificate_action(
            conn, cert_id, "Viewed",
            performed_by=session.get("user_id"),
            ip_address=ip,
            user_agent=ua
        )
        conn.commit()

        # Renders the download envelope template (which contains standard header/footer controls)
        base_url = request.url_root
        data = get_certificate_render_data(conn.cursor(), cert_id, base_url)
        settings = EligibilityService.get_settings(conn.cursor())
        company = get_company_profile()

        layout = "base.html" if is_admin else "students/base.html"

        return render_template(
            "certificates/view.html",
            cert=data["certificate"],
            template=data["template"],
            month=data["completion_month"],
            year=data["completion_year"],
            qr_base64=data["qr_base64"],
            overlay_styles=data["overlay_styles"],
            settings=settings,
            company=company,
            standalone=False,
            layout=layout
        )
    finally:
        conn.close()
from db import get_conn
from services.tenant_context import get_current_institute_id
from modules.core.utils import lms_content_manager_required, admin_required
from . import certificates_bp

logger = logging.getLogger("app.certificates")
from .services import EligibilityService, CertificateService
from .verifier import verify_certificate_number, verify_certificate_signed
from .generator import get_certificate_render_data
from .audit import log_certificate_action

# ---------------------------------------------------------------------------
# Student Portal Auth Helper
# ---------------------------------------------------------------------------
def _student_required():
    if "student_id" not in session:
        return True, redirect(url_for("students.login"))
    return False, None

def _get_client_info():
    ip = request.headers.get('X-Forwarded-For', request.remote_addr)
    if ip and ',' in ip:
        ip = ip.split(',')[0].strip()
    ua = request.headers.get('User-Agent', '')
    return ip, ua

# ---------------------------------------------------------------------------
# Public Verification Route
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Admin Panel - Certificate List / Search
# ---------------------------------------------------------------------------
_CERTIFICATE_LIST_FROM = """
    FROM certificates c
    JOIN students s ON s.id = c.student_id AND s.institute_id = c.institute_id
    JOIN courses cr ON cr.id = c.course_id AND cr.institute_id = c.institute_id
    LEFT JOIN branches b ON b.id = s.branch_id AND b.institute_id = c.institute_id
"""
_FULFILLMENT_JOIN = """
    LEFT JOIN certificate_fulfillment f
      ON f.certificate_id = c.id AND f.institute_id = c.institute_id
"""


def _fulfillment_counts(conn, institute_id):
    rows = conn.execute(
        f"""SELECT COALESCE(f.fulfillment_status, 'pending_print') AS physical_status,
                   COUNT(*) AS count
            {_CERTIFICATE_LIST_FROM} {_FULFILLMENT_JOIN}
            WHERE c.institute_id = ?
              AND (f.fulfillment_status IN ('printed', 'distributed') OR c.status = 'Active')
            GROUP BY COALESCE(f.fulfillment_status, 'pending_print')""",
        (institute_id,),
    ).fetchall()
    counts = dict.fromkeys(fulfillment.LABELS, 0)
    counts.update((row["physical_status"], row["count"]) for row in rows)
    return counts


@certificates_bp.route("/lms_admin/certificates", methods=["GET"])
@lms_content_manager_required
def admin_list():
    conn = get_conn()
    try:
        institute_id = get_current_institute_id(default=1)
        actor = _certificate_actor(conn, institute_id)
        if not actor:
            abort(403)
        filters = {
            name: request.args.get(name, "").strip()
            for name in ("student", "course", "branch", "status", "fulfillment")
        }
        available = fulfillment.tracking_available(conn)
        if not available or filters["fulfillment"] not in fulfillment.LABELS:
            filters["fulfillment"] = ""

        from_clause = _CERTIFICATE_LIST_FROM
        select = """
            SELECT c.*, cr.course_name, s.full_name AS student_name, s.student_code, b.branch_name
        """
        if available:
            select += """,
                COALESCE(f.fulfillment_status, 'pending_print') AS physical_status,
                f.print_count, f.printed_at, f.distributed_at, f.handover_mode,
                f.received_by, f.reference_note
            """
            from_clause += _FULFILLMENT_JOIN

        scope = "c.institute_id = ?"
        where = [scope]
        params = [institute_id]
        if filters["student"]:
            where.append("(s.full_name LIKE ? OR s.student_code LIKE ?)")
            params.extend([f"%{filters['student']}%"] * 2)
        for name, column in (("course", "cr.course_name"), ("branch", "b.branch_name")):
            if filters[name]:
                where.append(f"{column} LIKE ?")
                params.append(f"%{filters[name]}%")
        if filters["status"]:
            where.append("c.status = ?")
            params.append(filters["status"])
        if filters["fulfillment"]:
            where.append("COALESCE(f.fulfillment_status, 'pending_print') = ?")
            params.append(filters["fulfillment"])
            if filters["fulfillment"] == "pending_print":
                where.append("c.status = 'Active'")
        rows = conn.execute(
            f"{select} {from_clause} WHERE {' AND '.join(where)} ORDER BY c.issue_date DESC, c.id DESC",
            params,
        ).fetchall()
        certs = [dict(row) for row in rows]
        if available:
            for cert in certs:
                cert["print_date"] = fulfillment.display_date(cert["printed_at"])
                cert["handover_date"] = fulfillment.display_date(cert["distributed_at"])

        today = datetime.datetime.now(fulfillment.IST).date().isoformat()
        metrics = dict(conn.execute(
            f"""SELECT COUNT(*) AS total_issued,
                       COUNT(CASE WHEN c.issue_date = ? THEN 1 END) AS issued_today,
                       COUNT(CASE WHEN c.issue_date LIKE ? THEN 1 END) AS issued_month,
                       COUNT(CASE WHEN c.status = 'Revoked' THEN 1 END) AS revoked_count,
                       COUNT(CASE WHEN c.status = 'Re-issued' THEN 1 END) AS reissued_count
                {from_clause} WHERE {scope}""",
            (today, today[:7] + "%", institute_id),
        ).fetchone())
        events = conn.execute(
            f"""SELECT l.action, COUNT(*) AS count
                {from_clause}
                JOIN certificate_audit_logs l ON l.certificate_id = c.id
                WHERE {scope} AND l.action IN ('Verified', 'Downloaded', 'Printed')
                GROUP BY l.action""",
            (institute_id,),
        ).fetchall()
        audit_counts = {row["action"]: row["count"] for row in events}
        fulfillment_counts = _fulfillment_counts(conn, institute_id) if available else {}

        branches = conn.execute(
            "SELECT branch_name FROM branches WHERE is_active = 1 AND institute_id = ? ORDER BY branch_name",
            (institute_id,),
        ).fetchall()
        courses = conn.execute(
            "SELECT course_name FROM courses WHERE is_active = 1 AND institute_id = ? ORDER BY course_name",
            (institute_id,),
        ).fetchall()
        return render_template(
            "certificates/admin_list.html", certs=certs, **metrics,
            verifications=audit_counts.get("Verified", 0), downloads=audit_counts.get("Downloaded", 0),
            prints=audit_counts.get("Printed", 0), branches=branches, courses=courses, filters=filters,
            tracking_available=available, tracking_message=fulfillment.UNAVAILABLE,
            fulfillment_counts=fulfillment_counts, fulfillment_labels=fulfillment.LABELS,
            handover_modes=fulfillment.HANDOVER_MODES, can_revert=actor["role"] == "admin", today_ist=today,
            action_filters={name: value for name, value in filters.items() if value},
        )
    finally:
        conn.close()


def _fulfillment_wants_json():
    return request.endpoint == "certificates.admin_fulfillment" and (
        request.headers.get("X-Requested-With") == "fetch"
        or any(media == "application/json" and quality > 0 for media, quality in request.accept_mimetypes)
    )


@certificates_bp.errorhandler(400)
@certificates_bp.errorhandler(403)
@certificates_bp.errorhandler(404)
@certificates_bp.errorhandler(503)
def _fulfillment_error(error):
    if _fulfillment_wants_json():
        return jsonify(ok=False, error=str(error.description)), error.code
    return error


@certificates_bp.after_request
def _fulfillment_auth_response(response):
    # The LMS decorator redirects sessions without an eligible role.
    if response.status_code == 302 and _fulfillment_wants_json():
        response = jsonify(ok=False, error="Sign in with a certificate management account to continue.")
        response.status_code = 403
    return response


def _fulfillment_payload(conn, institute_id, cert_id, message):
    row = conn.execute(
        """SELECT fulfillment_status, printed_at, print_count, distributed_at,
                  handover_mode, received_by, reference_note
           FROM certificate_fulfillment WHERE institute_id = ? AND certificate_id = ?""",
        (institute_id, cert_id),
    ).fetchone()
    return jsonify(
        ok=True, message=message, cert_id=cert_id, physical_status=row["fulfillment_status"],
        print_date=fulfillment.display_date(row["printed_at"]), print_count=row["print_count"],
        handover_date=fulfillment.display_date(row["distributed_at"]), handover_mode=row["handover_mode"],
        handover_mode_label=fulfillment.HANDOVER_MODES.get(row["handover_mode"], ""),
        received_by=row["received_by"], reference_note=row["reference_note"],
        fulfillment_counts=_fulfillment_counts(conn, institute_id),
    )


@certificates_bp.route("/lms_admin/certificates/<int:cert_id>/fulfillment", methods=["POST"])
@lms_content_manager_required
def admin_fulfillment(cert_id):
    conn = get_conn()
    try:
        institute_id = get_current_institute_id(default=1)
        if not hasattr(conn, "_conn"):
            conn.execute("BEGIN IMMEDIATE")
        actor = _certificate_actor(conn, institute_id)
        if not actor:
            abort(403)
        action = request.form.get("action")
        if action == "revert" and actor["role"] != "admin":
            abort(403)
        cert = conn.execute(
            """SELECT c.id, c.institute_id, c.status, c.snapshot_student_name
               FROM certificates c
               JOIN students s ON s.id = c.student_id AND s.institute_id = c.institute_id
               JOIN courses cr ON cr.id = c.course_id AND cr.institute_id = c.institute_id
               WHERE c.id = ? AND c.institute_id = ?"""
            + (" FOR UPDATE" if hasattr(conn, "_conn") else ""),
            (cert_id, institute_id),
        ).fetchone()
        if not cert:
            abort(404)
        if action != "revert" and cert["status"] != "Active":
            abort(400, description="Only active certificates can be printed or distributed.")
        if not fulfillment.tracking_available(conn):
            abort(503, description=fulfillment.UNAVAILABLE)
        ip, agent = _get_client_info()
        try:
            message = fulfillment.update_fulfillment(conn, cert, actor, request.form, ip, agent)
        except ValueError as exc:
            abort(400, description=str(exc))
        message = f"{message}."
        if _fulfillment_wants_json():
            response = _fulfillment_payload(conn, institute_id, cert_id, message)
            conn.commit()
            return response
        conn.commit()
        flash(message, "success")
        filters = {
            name: request.args[name]
            for name in ("student", "course", "branch", "status", "fulfillment")
            if request.args.get(name)
        }
        return redirect(url_for("certificates.admin_list", _anchor=f"cert-{cert_id}", **filters), code=303)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Admin Panel - Issue Certificate Screen
# ---------------------------------------------------------------------------
@certificates_bp.route("/lms_admin/certificates/issue", methods=["GET", "POST"])
@admin_required
def admin_issue():
    conn = get_conn()
    try:
        cur = conn.cursor()
        
        if request.method == "POST":
            student_id = request.form.get("student_id", type=int)
            course_id = request.form.get("course_id", type=int)
            grade = request.form.get("grade", "").strip() or None
            completion_date = request.form.get("completion_date", "").strip() or None
            notes = request.form.get("notes", "").strip() or None
            force_issue = request.form.get("force_issue") == "1"
            
            if not student_id or not course_id:
                flash("Please select both a student and an invoiced course.", "danger")
                return redirect(url_for("certificates.admin_issue"))

            try:
                performed_by = session.get("user_id")
                ip, ua = _get_client_info()
                
                cert_no = CertificateService.issue_certificate(
                    conn, student_id, course_id,
                    grade=grade,
                    completion_date=completion_date,
                    notes=notes,
                    performed_by=performed_by,
                    ip_address=ip,
                    user_agent=ua,
                    force=force_issue
                )
                conn.commit()
                flash(f"Certificate successfully issued! Number: {cert_no}", "success")
                return redirect(url_for("certificates.admin_list"))
            except Exception as e:
                conn.rollback()
                flash(f"Error issuing certificate: {str(e)}", "danger")
                return redirect(url_for("certificates.admin_issue", student_id=student_id, course_id=course_id))

        selected_student_id = request.args.get("student_id", type=int)
        selected_course_id = request.args.get("course_id", type=int)
        current_inst = get_current_institute_id(default=1)

        # Handle GET request: list students eligible or search.
        # Include completed students because they may need manual certificate issuance.
        students = cur.execute(
            """
            SELECT id, student_code, full_name, status
            FROM students
            WHERE institute_id = ?
              AND status IN ('active', 'completed')
            ORDER BY full_name
            """,
            (current_inst,),
        ).fetchall()
        
        # Fetch invoiced courses for the selected student
        courses_list = []
        if selected_student_id:
            courses_list = cur.execute(
                """
                SELECT DISTINCT c.id, c.course_name
                FROM courses c
                JOIN invoice_items ii ON ii.course_id = c.id
                JOIN invoices i ON i.id = ii.invoice_id
                WHERE i.student_id = ?
                  AND i.status != 'cancelled'
                ORDER BY c.course_name
                """,
                (selected_student_id,)
            ).fetchall()
        
        eligibility = None
        if selected_student_id and selected_course_id:
            is_eligible, reasons, details = EligibilityService.check_eligibility(cur, selected_student_id, selected_course_id)
            eligibility = {
                "is_eligible": is_eligible,
                "reasons": reasons,
                "details": details
            }

        return render_template(
            "certificates/admin_issue.html",
            students=students,
            courses_list=courses_list,
            selected_student_id=selected_student_id,
            selected_course_id=selected_course_id,
            eligibility=eligibility
        )
    finally:
        conn.close()

# ---------------------------------------------------------------------------
# Admin Actions - Re-issue & Revoke
# ---------------------------------------------------------------------------
@certificates_bp.route("/lms_admin/certificates/<int:cert_id>/reissue", methods=["POST"])
@lms_content_manager_required
def admin_reissue(cert_id):
    reason = request.form.get("reason", "").strip()
    if not reason:
        flash("Re-issuance requires a reason.", "danger")
        return redirect(url_for("certificates.admin_list"))

    conn = get_conn()
    try:
        performed_by = session.get("user_id")
        ip, ua = _get_client_info()
        
        new_cert_no = CertificateService.reissue_certificate(
            conn, cert_id,
            reason=reason,
            performed_by=performed_by,
            ip_address=ip,
            user_agent=ua
        )
        conn.commit()
        flash(f"Certificate successfully reissued. New Number: {new_cert_no}", "success")
    except Exception as e:
        conn.rollback()
        flash(f"Error reissuing certificate: {str(e)}", "danger")
    finally:
        conn.close()
    return redirect(url_for("certificates.admin_list"))


@certificates_bp.route("/lms_admin/certificates/<int:cert_id>/revoke", methods=["POST"])
@lms_content_manager_required
def admin_revoke(cert_id):
    reason = request.form.get("reason", "").strip()
    if not reason:
        flash("Revocation requires a reason.", "danger")
        return redirect(url_for("certificates.admin_list"))

    conn = get_conn()
    try:
        performed_by = session.get("user_id")
        ip, ua = _get_client_info()
        
        CertificateService.revoke_certificate(
            conn, cert_id,
            reason=reason,
            performed_by=performed_by,
            ip_address=ip,
            user_agent=ua
        )
        conn.commit()
        flash("Certificate successfully revoked.", "warning")
    except Exception as e:
        conn.rollback()
        flash(f"Error revoking certificate: {str(e)}", "danger")
    finally:
        conn.close()
    return redirect(url_for("certificates.admin_list"))

# ---------------------------------------------------------------------------
# Admin - Manage Templates & settings
# ---------------------------------------------------------------------------
@certificates_bp.route("/lms_admin/certificates/settings", methods=["GET", "POST"])
@lms_content_manager_required
def admin_settings():
    conn = get_conn()
    try:
        cur = conn.cursor()
        
        if request.method == "POST":
            prefix = request.form.get("prefix", "GIT").strip().upper()
            default_template_id = request.form.get("default_template_id", type=int)
            pass_percentage = request.form.get("default_pass_percentage", type=float, default=50.0)
            auto_generate = 1 if request.form.get("auto_generate_certificates") else 0
            allow_manual = 1 if request.form.get("allow_manual_issue") else 0
            allow_reissue = 1 if request.form.get("allow_reissue") else 0
            show_photo = 1 if request.form.get("show_student_photo") else 0
            show_grade = 1 if request.form.get("show_grade") else 0
            enable_verification = 1 if request.form.get("enable_certificate_verification") else 0
            year_format = request.form.get("year_format", "YYYY")
            sequence_length = request.form.get("sequence_length", type=int, default=6)

            cur.execute(
                """
                UPDATE certificate_settings
                SET prefix = ?, default_template_id = ?, default_pass_percentage = ?,
                    auto_generate_certificates = ?, allow_manual_issue = ?, allow_reissue = ?,
                    show_student_photo = ?, show_grade = ?, enable_certificate_verification = ?,
                    year_format = ?, sequence_length = ?, updated_at = datetime('now')
                WHERE id = 1
                """,
                (prefix, default_template_id, pass_percentage, auto_generate, allow_manual, allow_reissue,
                 show_photo, show_grade, enable_verification, year_format, sequence_length)
            )
            conn.commit()
            flash("Settings updated successfully.", "success")
            return redirect(url_for("certificates.admin_settings"))

        settings = EligibilityService.get_settings(cur)
        templates = cur.execute("SELECT id, template_name, template_code FROM certificate_templates WHERE is_active = 1").fetchall()
        
        return render_template("certificates/admin_settings.html", settings=settings, templates=templates)
    finally:
        conn.close()


@certificates_bp.route("/lms_admin/certificates/templates", methods=["GET", "POST"])
@lms_content_manager_required
def admin_templates():
    conn = get_conn()
    try:
        cur = conn.cursor()
        institute_id = get_current_institute_id(default=1)
        
        if request.method == "POST":
            # Action: Create or edit a template or field positioning
            action = request.form.get("action_type")
            if action == "create_template":
                name = request.form.get("template_name", "").strip()
                code = request.form.get("template_code", "").strip().upper()
                sig_name = request.form.get("authorized_signature_name", "").strip()
                sig_desig = request.form.get("authorized_signature_designation", "").strip()
                
                if not name or not code or not sig_name or not sig_desig:
                    flash("All template fields are required.", "danger")
                    return redirect(url_for("certificates.admin_templates"))

                # Handle background image file upload
                bg_filename = "default.png"
                bg_file = request.files.get("background_image")
                if bg_file and bg_file.filename:
                    from werkzeug.utils import secure_filename
                    safe_name = secure_filename(bg_file.filename)
                    bg_filename = f"certificates/{safe_name}"
                    try:
                        storage_service = get_storage_service()
                        bg_filename = storage_service.upload_file(
                            bg_file, bg_filename, content_type=bg_file.content_type
                        )
                    except Exception as e:
                        logger.error(f"Failed to upload background image: {e}", exc_info=True)
                        flash(f"Failed to upload background image: {str(e)}", "danger")
                        conn.rollback()
                        conn.close()
                        return redirect(url_for("certificates.admin_templates"))

                orientation = request.form.get("orientation", "Landscape").strip()
                version_row = cur.execute("SELECT COALESCE(MAX(version), 0) + 1 AS next_ver FROM certificate_templates WHERE template_name = ?", (name,)).fetchone()
                version = version_row["next_ver"]

                cur.execute(
                    """
                    INSERT INTO certificate_templates (
                        institute_id, template_name, template_code, background_filename, version, effective_from, is_default, is_active,
                        authorized_signature_name, authorized_signature_designation, orientation, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 0, 1, ?, ?, ?, datetime('now'))
                    """,
                    (
                        institute_id, name, code, bg_filename, version,
                        datetime.date.today().isoformat(), sig_name, sig_desig,
                        orientation,
                    )
                )
                template_id = cur.lastrowid
                
                # Copy standard coordinate mapping into the new fields
                default_fields = [
                    ('student_photo', '780px', '140px', '120px', '150px', 'Arial', '14px', 'normal', '#000000', 'left'),
                    ('certificate_number', '100px', '60px', None, None, 'Courier New', '14px', 'bold', '#1e293b', 'left'),
                    ('issue_date', '150px', '620px', None, None, 'Arial', '14px', 'normal', '#1e293b', 'left'),
                    ('student_name', '50%', '320px', '80%', None, 'Georgia', '32px', 'bold', '#1e3b8b', 'center'),
                    ('student_reg', '50%', '375px', '80%', None, 'Arial', '14px', 'normal', '#475569', 'center'),
                    ('course_name', '50%', '450px', '80%', None, 'Arial', '28px', 'bold', '#b45309', 'center'),
                    ('course_duration', '50%', '500px', '80%', None, 'Arial', '16px', 'normal', '#475569', 'center'),
                    ('grade', '50%', '535px', '80%', None, 'Arial', '18px', 'bold', '#1e293b', 'center'),
                    ('completion_date', '50%', '570px', '80%', None, 'Arial', '14px', 'normal', '#475569', 'center'),
                    ('qr_code', '780px', '550px', '100px', '100px', 'Arial', '14px', 'normal', '#000000', 'left')
                ]
                for f in default_fields:
                    cur.execute(
                        """
                        INSERT INTO certificate_template_fields (
                            template_id, field_name, left_position, top_position, width, height, font_family, font_size, font_weight, font_color, text_align, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (template_id, f[0], f[1], f[2], f[3], f[4], f[5], f[6], f[7], f[8], f[9], datetime.datetime.now().isoformat())
                    )
                conn.commit()
                flash("Template created successfully.", "success")

            elif action == "edit_template":
                template_id = request.form.get("template_id", type=int)
                name = request.form.get("template_name", "").strip()
                code = request.form.get("template_code", "").strip().upper()
                sig_name = request.form.get("authorized_signature_name", "").strip()
                sig_desig = request.form.get("authorized_signature_designation", "").strip()
                
                # Check template
                template = cur.execute(
                    "SELECT * FROM certificate_templates WHERE id = ? AND institute_id = ?",
                    (template_id, institute_id),
                ).fetchone()
                if not template:
                    flash("Template not found.", "danger")
                    return redirect(url_for("certificates.admin_templates"))
                    
                bg_filename = template["background_filename"]
                bg_file = request.files.get("background_image")
                storage_service = get_storage_service()
                
                if bg_file and bg_file.filename:
                    from werkzeug.utils import secure_filename
                    safe_name = secure_filename(bg_file.filename)
                    new_bg_filename = f"certificates/{safe_name}"
                    try:
                        bg_filename = storage_service.replace_file(
                            bg_file, bg_filename, new_bg_filename,
                            content_type=bg_file.content_type,
                        )
                    except Exception as e:
                        logger.error(f"Failed to upload background image: {e}", exc_info=True)
                        flash(f"Failed to upload background image: {str(e)}", "danger")
                        conn.rollback()
                        conn.close()
                        return redirect(url_for("certificates.admin_templates"))
                        
                sig_filename = template["authorized_signature_image"]
                sig_file = request.files.get("signature_image")
                if sig_file and sig_file.filename:
                    from werkzeug.utils import secure_filename
                    safe_name = secure_filename(sig_file.filename)
                    new_sig_filename = f"certificates/{safe_name}"
                    try:
                        sig_filename = storage_service.replace_file(
                            sig_file, sig_filename, new_sig_filename,
                            content_type=sig_file.content_type,
                        )
                    except Exception as e:
                        logger.error(f"Failed to upload signature image: {e}", exc_info=True)
                        flash(f"Failed to upload signature image: {str(e)}", "danger")
                        conn.rollback()
                        conn.close()
                        return redirect(url_for("certificates.admin_templates"))
                        
                seal_filename = template["seal_image"]
                seal_file = request.files.get("seal_image")
                if seal_file and seal_file.filename:
                    from werkzeug.utils import secure_filename
                    safe_name = secure_filename(seal_file.filename)
                    new_seal_filename = f"certificates/{safe_name}"
                    try:
                        seal_filename = storage_service.replace_file(
                            seal_file, seal_filename, new_seal_filename,
                            content_type=seal_file.content_type,
                        )
                    except Exception as e:
                        logger.error(f"Failed to upload seal image: {e}", exc_info=True)
                        flash(f"Failed to upload seal image: {str(e)}", "danger")
                        conn.rollback()
                        conn.close()
                        return redirect(url_for("certificates.admin_templates"))
                    
                orientation = request.form.get("orientation", "Landscape").strip()

                cur.execute(
                    """
                    UPDATE certificate_templates
                    SET template_name = ?, template_code = ?, background_filename = ?,
                        authorized_signature_name = ?, authorized_signature_designation = ?,
                        authorized_signature_image = ?, seal_image = ?, orientation = ?, updated_at = datetime('now')
                    WHERE id = ? AND institute_id = ?
                    """,
                    (
                        name, code, bg_filename, sig_name, sig_desig,
                        sig_filename, seal_filename, orientation, template_id,
                        institute_id,
                    )
                )
                conn.commit()
                flash("Template details updated successfully.", "success")
                return redirect(url_for("certificates.admin_templates", selected_id=template_id))

            elif action == "update_coordinates":
                template_id = request.form.get("template_id", type=int)
                field_name = request.form.get("field_name")
                left_pos = request.form.get("left_position", "").strip()
                top_pos = request.form.get("top_position", "").strip()
                width = request.form.get("width", "").strip() or None
                height = request.form.get("height", "").strip() or None
                font_fam = request.form.get("font_family", "Arial").strip()
                font_size = request.form.get("font_size", "14px").strip()
                font_weight = request.form.get("font_weight", "normal").strip()
                font_color = request.form.get("font_color", "#000000").strip()
                align = request.form.get("text_align", "left").strip()
                visible = 1 if request.form.get("is_visible") else 0
                rotation = request.form.get("rotation", type=int, default=0)

                owned_template = cur.execute(
                    "SELECT 1 FROM certificate_templates WHERE id = ? AND institute_id = ?",
                    (template_id, institute_id),
                ).fetchone()
                if not owned_template:
                    flash("Template not found.", "danger")
                    return redirect(url_for("certificates.admin_templates"))

                cur.execute(
                    """
                    UPDATE certificate_template_fields
                    SET left_position = ?, top_position = ?, width = ?, height = ?,
                        font_family = ?, font_size = ?, font_weight = ?, font_color = ?,
                        text_align = ?, is_visible = ?, rotation = ?, updated_at = datetime('now')
                    WHERE template_id = ? AND field_name = ?
                    """,
                    (left_pos, top_pos, width, height, font_fam, font_size, font_weight, font_color, align, visible, rotation, template_id, field_name)
                )
                conn.commit()
                flash("Field position coordinates updated successfully.", "success")
                return redirect(url_for("certificates.admin_templates", selected_id=template_id))

        templates = cur.execute(
            """
            SELECT *
            FROM certificate_templates
            WHERE institute_id = ?
            ORDER BY template_name, version DESC
            """,
            (institute_id,),
        ).fetchall()
        
        selected_template_id = request.args.get("selected_id", type=int)
        if not selected_template_id and templates:
            selected_template_id = templates[0]["id"]
            
        selected_fields = []
        sel_template = None
        if selected_template_id:
            sel_template = cur.execute(
                "SELECT * FROM certificate_templates WHERE id = ? AND institute_id = ?",
                (selected_template_id, institute_id),
            ).fetchone()
            if sel_template:
                selected_fields = cur.execute(
                    "SELECT * FROM certificate_template_fields WHERE template_id = ?",
                    (selected_template_id,),
                ).fetchall()
            else:
                selected_template_id = templates[0]["id"] if templates else None
                if selected_template_id:
                    sel_template = templates[0]
                    selected_fields = cur.execute(
                        "SELECT * FROM certificate_template_fields WHERE template_id = ?",
                        (selected_template_id,),
                    ).fetchall()

        return render_template("certificates/admin_templates.html", templates=templates, selected_id=selected_template_id, fields=selected_fields, sel_template=sel_template)
    finally:
        conn.close()

# ---------------------------------------------------------------------------
# Admin - Audit History Viewer
# ---------------------------------------------------------------------------
@certificates_bp.route("/lms_admin/certificates/<int:cert_id>/audit", methods=["GET"])
@lms_content_manager_required
def admin_audit(cert_id):
    conn = get_conn()
    try:
        institute_id = get_current_institute_id(default=1)
        if not _certificate_actor(conn, institute_id):
            abort(403)
        cert = conn.execute(
            "SELECT * FROM certificates WHERE id = ? AND institute_id = ?",
            (cert_id, institute_id),
        ).fetchone()
        if not cert:
            abort(404)
        logs = conn.execute(
            """
            SELECT l.*, u.username AS user_name
            FROM certificate_audit_logs l
            LEFT JOIN users u ON u.id = l.performed_by
            WHERE l.certificate_id = ?
            ORDER BY l.created_at DESC, l.id DESC
            """,
            (cert_id,)
        ).fetchall()
        return render_template("certificates/admin_audit.html", cert=cert, logs=logs,
                               fulfillment_labels=fulfillment.LABELS)
    finally:
        conn.close()

# ---------------------------------------------------------------------------
# API - Drag and Drop Coordinates Auto-saving
# ---------------------------------------------------------------------------
@certificates_bp.route("/lms_admin/certificates/templates/api/save-coordinates", methods=["POST"])
@lms_content_manager_required
def api_save_coordinates():
    data = request.json
    template_id = data.get("template_id")
    field_name = data.get("field_name")
    left_pos = data.get("left_position")
    top_pos = data.get("top_position")
    width = data.get("width")
    height = data.get("height")
    font_size = data.get("font_size")
    
    if not template_id or not field_name:
        return jsonify({"success": False, "error": "Missing parameters"}), 400
        
    conn = get_conn()
    try:
        cur = conn.cursor()
        
        # Build dynamic fields updates
        update_parts = []
        params = []
        if left_pos is not None:
            update_parts.append("left_position = ?")
            params.append(left_pos)
        if top_pos is not None:
            update_parts.append("top_position = ?")
            params.append(top_pos)
        if width is not None:
            update_parts.append("width = ?")
            params.append(width)
        if height is not None:
            update_parts.append("height = ?")
            params.append(height)
        if font_size is not None:
            update_parts.append("font_size = ?")
            params.append(font_size)
            
        if not update_parts:
            return jsonify({"success": True, "info": "No fields to update"})
            
        sql = f"UPDATE certificate_template_fields SET {', '.join(update_parts)}, updated_at = datetime('now') WHERE template_id = ? AND field_name = ?"
        params.extend([template_id, field_name])
        
        cur.execute(sql, params)
        conn.commit()
        return jsonify({"success": True})
    except Exception as e:
        conn.rollback()
        return jsonify({"success": False, "error": str(e)}), 500
    finally:
        conn.close()
