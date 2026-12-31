"""Bearer-only read endpoint for the public batch schedule."""
from contextlib import closing
from datetime import datetime
from hashlib import sha256
import hmac
import re

from flask import current_app, jsonify, request

from db import get_conn
from extensions import csrf, limiter
from modules.website import website_bp
from services import website_batches as batches
from services.website_enquiries import KEY_FORMAT, hash_key

ROUTE = 'website.website_batches'
BEARER = re.compile(r'Bearer (' + KEY_FORMAT.pattern + r')', re.IGNORECASE | re.ASCII)


def _rate_limit_key():
    address = request.remote_addr or ''
    secret = current_app.secret_key
    if isinstance(secret, str):
        secret = secret.encode()
    return hmac.new(secret, ('website-batches:' + address).encode(), sha256).hexdigest()


def _rate_limited(_limit):
    response = jsonify(error='rate_limited')
    response.status_code = 429
    return response


@website_bp.after_request
def _batch_cache_control(response):
    if request.endpoint == ROUTE:
        response.headers['Cache-Control'] = 'no-store'
    return response


@website_bp.get('/api/v1/website-batches', provide_automatic_options=False)
@csrf.exempt
@limiter.limit('30 per minute', key_func=_rate_limit_key, on_breach=_rate_limited)
def website_batches():
    if current_app.config.get('APP_ENV') == 'production' and not request.is_secure:
        return jsonify(error='https_required'), 400
    bearer = BEARER.fullmatch(request.headers.get('Authorization', ''))
    if not bearer:
        return jsonify(error='unauthorized'), 401, {'WWW-Authenticate': 'Bearer'}
    try:
        with closing(get_conn()) as conn:
            institute_id = batches.authenticate(conn, hash_key(bearer[1]))
            if institute_id is None:
                return jsonify(error='unauthorized'), 401, {'WWW-Authenticate': 'Bearer'}
            now = datetime.now(batches.IST)
            schedule = batches.public_schedule(conn, institute_id, now.date())
    except Exception:
        current_app.logger.warning('Website batch schedule could not be read.')
        return jsonify(error='unavailable'), 503
    return jsonify(generated_at=now.isoformat(timespec='seconds'), batches=schedule)
