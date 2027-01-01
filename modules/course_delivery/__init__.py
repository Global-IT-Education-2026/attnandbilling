from flask import Blueprint

course_delivery_bp = Blueprint('course_delivery', __name__)

from . import routes  # noqa: E402,F401
