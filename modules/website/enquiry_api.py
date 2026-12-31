"""Bearer-only intake endpoint for the website delivery worker."""
from contextlib import closing
from hashlib import sha256
import hmac
import json
import os
import re

from flask import current_app, jsonify, request
from werkzeug.exceptions import BadRequest, RequestEntityTooLarge

from db import get_conn
from extensions import csrf, limiter
from modules.core.sms import send_sms
from modules.website import website_bp
from services import website_enquiries as intake

MAX_BODY_BYTES = 16 * 1024
BEARER = re.compile(r'Bearer (' + intake.KEY_FORMAT.pattern + r')', re.IGNORECASE | re.ASCII)
ALERT_MESSAGE = 'New website enquiry received in ERP. Open Leads to follow up.'


def rate_limit_key():
    # ProxyFix supplies the trusted client address. Keep even that address out of limiter logs.
    address = request.remote_addr or ''
    secret = current_app.secret_key
    if isinstance(secret, str):
        secret = secret.encode()
    return hmac.new(secret, ('website-enquiries:' + address).encode(), sha256).hexdigest()


def rate_limited(_limit):
    response = jsonify(error='rate_limited')
    response.status_code = 429
    return response


def strict_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def invalid_constant(_value):
    raise ValueError


def unauthorized():
    return jsonify(error='unauthorized'), 401, {'WWW-Authenticate': 'Bearer'}


@website_bp.post('/api/v1/website-enquiries', provide_automatic_options=False)
@csrf.exempt
@limiter.limit('30 per minute', key_func=rate_limit_key, on_breach=rate_limited)
def website_enquiries():
    if current_app.config.get('APP_ENV') == 'production' and not request.is_secure:
        return jsonify(error='https_required'), 400
    bearer = BEARER.fullmatch(request.headers.get('Authorization', ''))
    if not bearer:
        return unauthorized()
    digest = intake.hash_key(bearer[1])
    try:
        with closing(get_conn()) as conn:
            if intake.authenticate(conn, digest) is None:
                return unauthorized()
            if request.mimetype != 'application/json':
                return jsonify(error='unsupported_media_type'), 415
            if request.content_length is not None and request.content_length > MAX_BODY_BYTES:
                return jsonify(error='payload_too_large'), 413
            try:
                body = request.stream.read(MAX_BODY_BYTES + 1)
                if len(body) > MAX_BODY_BYTES:
                    return jsonify(error='payload_too_large'), 413
                payload = json.loads(body.decode('utf-8'), object_pairs_hook=strict_object,
                                     parse_constant=invalid_constant)
            except RequestEntityTooLarge:
                return jsonify(error='payload_too_large'), 413
            except (ValueError, RecursionError, BadRequest):
                return jsonify(error='invalid_request', fields={'body': 'Expected valid JSON.'}), 400
            data, errors = intake.validate(payload)
            if errors:
                return jsonify(error='invalid_request', fields=errors), 400
            status, created_institute_id = intake.receive(conn, digest, data)
    except Exception:
        # Driver and connector errors can contain connection details or bound values.
        current_app.logger.warning('Website enquiry intake operation failed.')
        return jsonify(error='unavailable'), 503

    if status == 'unauthorized':
        return unauthorized()
    if status == 'unavailable':
        current_app.logger.warning('Website enquiry intake has no eligible administrator.')
        return jsonify(error='unavailable'), 503
    if status == 'created':
        try:
            phone = os.environ.get(f'WEBSITE_ENQUIRY_ALERT_PHONES_INST_{created_institute_id}', '').strip()
            if phone and (
                not re.fullmatch(r'\+[1-9][0-9]{7,14}', phone)
                or not send_sms(phone, ALERT_MESSAGE, quiet=True)['success']
            ):
                current_app.logger.warning('Website enquiry SMS alert failed.')
        except Exception:
            current_app.logger.warning('Website enquiry SMS alert failed.')
        return jsonify(status='created'), 201
    return jsonify(status=status), 200
