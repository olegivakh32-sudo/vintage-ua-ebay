"""Owner sessions backed by the private P115 PostgreSQL schema."""
from hashlib import sha256
from hmac import compare_digest, digest as hmac_digest
import re
from urllib.parse import urlsplit
from secrets import token_urlsafe

from flask import abort, g, make_response, redirect, render_template_string, request

from p115_cloud_queue import CloudQueue

COOKIE = '__Host-lotnexo-session'
LOGIN_COOKIE = '__Host-lotnexo-login'
LIFETIME = 86400

LOGIN = """<!doctype html><html lang="uk"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Вхід · LOTNEXO</title><style>
body{font:18px system-ui,sans-serif;max-width:28rem;margin:2rem auto;padding:1rem;color:#18241c}
input,button{font:inherit;min-height:48px;box-sizing:border-box;width:100%;margin:.5rem 0}
button{color:white;background:#184533;border:0;border-radius:.4rem}
</style><h1>Вхід до LOTNEXO</h1>
{% if message %}<p role="alert">{{ message }}</p>{% endif %}
<form method="post" action="/login">
<input type="hidden" name="login_token" value="{{ token }}">
<label>Пароль власника <input type="password" name="password" autocomplete="current-password" required></label>
<button>Увійти</button></form></html>"""


class CloudSessions(CloudQueue):
    rpc = 'session_command'


def matches(actual, expected):
    return bool(expected) and compare_digest(actual.encode(), expected.encode())


def digest(token):
    return sha256(token.encode()).hexdigest()


def reject(app, reason):
    app.logger.warning('P115 owner access rejected: %s', reason)
    return 'Запит відхилено. Відкрийте LOTNEXO за офіційною HTTPS-адресою.', 403, {
        'X-LOTNEXO-Auth-Reason': reason,
    }


def install_sessions(app, backend, origin, password):
    def login_secret():
        value = request.cookies.get(LOGIN_COOKIE, '')
        return value if re.fullmatch(r'[A-Za-z0-9_-]{43}', value) else ''

    def sign_challenge(secret, challenge):
        return hmac_digest(secret.encode(), ('p115-login:' + challenge).encode(), 'sha256').hex()

    def command(operation, **args):
        try:
            return backend.command(operation, **args)
        except (RuntimeError, ValueError, OSError):
            abort(503, 'Сховище сесій тимчасово недоступне. Збережені частини фото залишаються на сервері.')

    def cookie(response, name, value, age):
        response.set_cookie(name, value, max_age=age, secure=True, httponly=True,
                            samesite='Lax', path='/')

    def token():
        value = request.cookies.get(COOKIE, '')
        return value if re.fullmatch(r'[A-Za-z0-9_-]{43}', value) else ''

    def login_page(message='', status=200, reason=None):
        secret = login_secret()
        challenge = token_urlsafe(32)
        browser_secret = secret or token_urlsafe(32)
        proof = challenge + '.' + sign_challenge(browser_secret, challenge)
        response = make_response(render_template_string(LOGIN, token=proof, message=message), status)
        if not secret:
            cookie(response, LOGIN_COOKIE, browser_secret, 600)
        if reason:
            app.logger.warning('P115 owner access rejected: %s', reason)
            response.headers['X-LOTNEXO-Auth-Reason'] = reason
        return response

    @app.route('/login', methods=['GET', 'POST'])
    def owner_login():
        if request.method == 'GET':
            return login_page()
        secret = login_secret()
        proof = request.form.get('login_token', '')
        challenge, _, signature = proof.partition('.')
        reason = None
        if not secret:
            reason = 'LOGIN_COOKIE_MISSING_OR_INVALID'
        elif not re.fullmatch(r'[A-Za-z0-9_-]{43}', challenge):
            reason = 'LOGIN_PROOF_MISSING_OR_INVALID'
        elif not matches(signature, sign_challenge(secret, challenge)):
            reason = 'LOGIN_PROOF_MISMATCH'
        if reason:
            return login_page('Форма входу застаріла. Введіть пароль у цій оновленій формі.', 403, reason)
        if not matches(request.form.get('password', ''), password):
            return login_page('Пароль не прийнято. Спробуйте ще раз.', 401)
        if token():
            command('revoke', token=digest(token()))
        session, csrf = token_urlsafe(32), token_urlsafe(32)
        if command('create', token=digest(session), csrf=csrf) is not True:
            abort(503)
        response = redirect('/', 303)
        cookie(response, COOKIE, session, LIFETIME)
        cookie(response, LOGIN_COOKIE, '', 0)
        return response

    @app.get('/favicon.ico')
    def p115_favicon():
        return '', 204

    @app.post('/logout')
    def owner_logout():
        if command('revoke', token=digest(token())) is not True:
            abort(503)
        response = redirect('/login', 303)
        cookie(response, COOKIE, '', 0)
        return response

    @app.context_processor
    def session_context():
        return {'owner_session': True, 'csrf_token': getattr(g, 'owner_csrf', '')}

    def check():
        if request.host != urlsplit(origin).netloc:
            return reject(app, 'HOST_MISMATCH')
        if not request.is_secure:
            return reject(app, 'HTTPS_REQUIRED')
        if request.endpoint == 'p115_favicon':
            return None
        if request.method not in ('GET', 'HEAD', 'OPTIONS'):
            supplied_origin = request.headers.get('Origin')
            if supplied_origin != origin:
                return reject(app, 'ORIGIN_MISMATCH' if supplied_origin else 'ORIGIN_MISSING')
        if request.endpoint == 'owner_login':
            return None
        session = command('read', token=digest(token())) if token() else None
        if not isinstance(session, str) or not session:
            if request.method in ('GET', 'HEAD') and request.accept_mimetypes['text/html'] > 0 and not request.path.startswith('/uploads/'):
                return redirect('/login', 303)
            return {'error': 'Сесія завершилася. Увійдіть, щоб продовжити.'}, 401
        g.owner_csrf = session
        if request.method not in ('GET', 'HEAD', 'OPTIONS'):
            submitted = request.headers.get('X-CSRF-Token') or request.form.get('csrf_token', '')
            if not matches(submitted, session):
                return reject(app, 'CSRF_MISMATCH' if submitted else 'CSRF_MISSING')
        return None

    return check
