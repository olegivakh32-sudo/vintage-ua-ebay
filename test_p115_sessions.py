from hashlib import sha256
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from unittest import TestCase

from lotnexo_p105 import create_app
from p107_upload import Uploads
from p115_sessions import COOKIE
import test_p107_upload


class SessionStore:
    def __init__(self):
        self.sessions = {}

    def command(self, operation, token, csrf=None):
        if operation == 'read':
            return self.sessions.get(token)
        if operation == 'create':
            self.sessions[token] = csrf
        elif operation == 'revoke':
            self.sessions.pop(token, None)
        else:
            raise AssertionError(operation)
        return True


class P115SessionTests(TestCase):
    origin = 'https://lotnexo-p115-acceptance.onrender.com'
    password = 'test-only owner passphrase'

    def client(self, root):
        uploads = Uploads(Path(root), self.storage)
        uploads.restore()
        return create_app(Path(root), self.password, storage=self.storage, render_origin=self.origin,
                          uploads=uploads, owner_sessions=self.sessions).test_client()

    def setUp(self):
        self.storage, self.sessions = test_p107_upload.Remote(), SessionStore()
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.web = self.client(root.name)

    def get(self, path, **args):
        return self.web.get(path, base_url=self.origin, **args)

    def post(self, path, *, headers=None, **args):
        return self.web.post(path, base_url=self.origin,
                             headers={'Origin': self.origin} | (headers or {}), **args)

    def login(self):
        nonce, = re.findall(r'name="login_token" value="([^"]+)"', self.get('/login').text)
        login = self.post('/login', data={'login_token': nonce, 'password': self.password})
        self.assertEqual(login.status_code, 303)
        cookie = next(value for value in login.headers.getlist('Set-Cookie') if value.startswith(COOKIE + '='))
        for flag in ('Secure', 'HttpOnly', 'SameSite=Lax', 'Path=/'):
            self.assertIn(flag, cookie)
        self.assertNotIn('Domain=', cookie)
        csrf, = re.findall(r'name="csrf-token" content="([^"]+)"', self.get('/').text)
        return {'X-CSRF-Token': csrf}

    def test_upload_resumes_after_restart_without_basic_header(self):
        csrf = self.login()
        path = '/uploads/' + 'a' * 32
        photos = test_p107_upload.P107UploadTests.pictures(2)
        manifest = test_p107_upload.P107UploadTests.description(photos)
        self.assertEqual(self.post(path + '/begin', headers=csrf, json=manifest).status_code, 200)
        response = self.post(path + '/0/0', data=photos[0],
                             headers=csrf | {'X-Part-SHA256': sha256(photos[0]).hexdigest()})
        self.assertEqual(response.status_code, 200)
        session = self.web.get_cookie(COOKIE, domain='lotnexo-p115-acceptance.onrender.com').value
        with TemporaryDirectory() as new_root:
            self.web = self.client(new_root)
            self.web.set_cookie(COOKIE, session, domain='lotnexo-p115-acceptance.onrender.com')
            self.assertEqual(self.post(path + '/begin', headers=csrf, json=manifest).json['parts'], [[0], []])
            response = self.post(path + '/1/0', data=photos[1],
                                 headers=csrf | {'X-Part-SHA256': sha256(photos[1]).hexdigest()})
            self.assertEqual(response.status_code, 200)
            location = self.post(path + '/finish', headers=csrf, json={'main_photo': 2}).json['location']
            self.assertEqual(self.get(location).status_code, 200)
            case = self.get(location + '/card.json').json['case']
            self.assertEqual(case['photo_order'], [1, 2])
            self.assertEqual(case['main_photo'], 2)
            self.assertEqual(case['photo_sha256'], [sha256(photo).hexdigest() for photo in photos])

    def test_rejects_cross_origin_csrf_and_revoked_session(self):
        self.assertEqual(self.get('/', headers={'Accept': 'text/html'}).location, '/login')
        self.assertEqual(self.get('/uploads/active').status_code, 401)
        self.assertEqual(self.post('/login', data={'password': self.password}).status_code, 403)
        csrf = self.login()
        self.assertFalse(self.storage.objects_by_name)
        self.assertEqual(self.post('/logout').status_code, 403)
        self.assertEqual(self.post('/logout', headers=csrf | {'Origin': 'https://other.invalid'}).status_code, 403)
        session = self.web.get_cookie(COOKIE, domain='lotnexo-p115-acceptance.onrender.com').value
        self.assertEqual(self.post('/logout', data={'csrf_token': csrf['X-CSRF-Token']}).location, '/login')
        self.web.set_cookie(COOKIE, session, domain='lotnexo-p115-acceptance.onrender.com')
        self.assertEqual(self.get('/uploads/active').status_code, 401)

    def test_login_proof_survives_favicon_and_another_form(self):
        first = self.get('/login')
        first_proof, = re.findall(r'name="login_token" value="([^"]+)"', first.text)
        favicon = self.get('/favicon.ico')
        self.assertEqual(favicon.status_code, 204)
        self.assertNotIn('Set-Cookie', favicon.headers)
        second = self.get('/login')
        self.assertNotIn('Set-Cookie', second.headers)
        self.assertNotIn(first_proof, second.text)
        data = {'login_token': first_proof, 'password': self.password}
        blocked = self.post('/login', headers={'Origin': 'null'}, data=data)
        self.assertEqual(blocked.headers['X-LOTNEXO-Auth-Reason'], 'ORIGIN_MISMATCH')
        with self.assertLogs('lotnexo_p105', level='WARNING') as captured:
            rejected = self.post('/login', data=data | {'login_token': first_proof + 'secret-marker'})
        self.assertEqual(rejected.headers['X-LOTNEXO-Auth-Reason'], 'LOGIN_PROOF_MISMATCH')
        self.assertNotIn('secret-marker', str(captured.output))
        self.assertNotIn(self.password, str(captured.output))
        self.assertFalse(self.sessions.sessions)
        self.assertEqual(self.post('/login', data=data).status_code, 303)
