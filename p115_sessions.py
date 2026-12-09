"""Owner sessions backed by the private P115 PostgreSQL schema."""
from hashlib import sha256
from hmac import compare_digest
import re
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
{% if failed %}<p role="alert">Пароль не прийнято. Спробуйте ще раз.</p>{% endif %}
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


def install_sessions(app, backend, origin, password):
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

    def login_page(failed=False):
        nonce = token_urlsafe(32)
        response = make_response(render_template_string(LOGIN, token=nonce, failed=failed),
                                 401 if failed else 200)
        cookie(response, LOGIN_COOKIE, nonce, 600)
        return response

    @app.route('/login', methods=['GET', 'POST'])
    def owner_login():
        if request.method == 'GET':
            return login_page()
        if not matches(request.form.get('login_token', ''), request.cookies.get(LOGIN_COOKIE, '')):
            abort(403)
        if not matches(request.form.get('password', ''), password):
            return login_page(failed=True)
        if token():
            command('revoke', token=digest(token()))
        session, csrf = token_urlsafe(32), token_urlsafe(32)
        if command('create', token=digest(session), csrf=csrf) is not True:
            abort(503)
        response = redirect('/', 303)
        cookie(response, COOKIE, session, LIFETIME)
        cookie(response, LOGIN_COOKIE, '', 0)
        return response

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
        if request.method not in ('GET', 'HEAD', 'OPTIONS') and request.headers.get('Origin') != origin:
            abort(403)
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
                abort(403)
        return None

    return check
