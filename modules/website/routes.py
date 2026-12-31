import os
from urllib.parse import urlsplit

from flask import abort, redirect, render_template, url_for

from db import get_conn
from extensions import public_form_limit
from modules.website import website_bp
from services.tenant_context import get_current_institute_id


@website_bp.app_template_filter("public_website_url")
def public_website_url(value):
    """Return a safe, absolute HTTP(S) link from the institute profile."""
    value = (value or "").strip()
    if not value.lower().startswith(("https://", "http://")):
        return ""
    if "\\" in value or any(char.isspace() or ord(char) < 32 for char in value):
        return ""
    try:
        if urlsplit(value).hostname:
            return value
    except ValueError:
        pass
    return ""


@website_bp.route("/")
def home():
    return render_template("website/home.html")


@website_bp.route("/enquire", methods=["POST"])
@public_form_limit()
def enquire():
    # The public form has moved to the institute website. Discard legacy submissions.
    return redirect(url_for("website.home"), code=303)


@website_bp.route("/courses/<slug>")
def course_page(slug):
    # Security: allow only alphanumeric, hyphens, underscores
    import re
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,60}", slug):
        abort(404)
    current_inst = get_current_institute_id(default=1)
    conn = get_conn()
    try:
        course = conn.execute(
            """SELECT id FROM courses
               WHERE institute_id = ? AND course_slug = ?
                 AND is_active = 1 AND show_on_website = 1
               LIMIT 1""",
            (current_inst, slug),
        ).fetchone()
    finally:
        conn.close()
    if not course:
        abort(404)
    template_path = f"website/courses/{slug}.html"
    # Verify the file actually exists before rendering
    from flask import current_app
    full_path = os.path.join(current_app.template_folder, template_path)
    if not os.path.isfile(full_path):
        abort(404)
    return render_template(template_path)
