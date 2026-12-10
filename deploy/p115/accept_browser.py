"""Run the free P115 flow in Chromium using local HTTPS and synthetic photos."""
from hashlib import sha256
from pathlib import Path
import ssl
from subprocess import run
from tempfile import TemporaryDirectory
from threading import Thread
from wsgiref.simple_server import make_server

from playwright.sync_api import sync_playwright

from lotnexo_p105 import create_app
from p107_upload import Uploads
from p108_analysis import PhotoAnalysis
from p115_queue import AnalysisQueue
from p115_worker import process
from test_p107_upload import P107UploadTests, Remote
from test_p115_sessions import SessionStore


def main():
    password = 'local acceptance test passphrase'
    with TemporaryDirectory() as directory:
        root = Path(directory)
        cert, key = root / 'cert.pem', root / 'key.pem'
        run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
             '-keyout', str(key), '-out', str(cert), '-subj', '/CN=localhost'],
            check=True, capture_output=True)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert, key)
        with make_server('127.0.0.1', 0, None) as server:
            origin = f'https://localhost:{server.server_port}'
            server.socket = tls.wrap_socket(server.socket, server_side=True)
            storage = Remote()
            uploads = Uploads(root / 'lots', storage)
            uploads.root.mkdir(mode=0o700)
            uploads.restore()
            queue = AnalysisQueue(root / 'queue.db')
            app = create_app(uploads.root, password, render_origin=origin, storage=storage,
                             uploads=uploads, owner_sessions=SessionStore(), analysis_queue=queue,
                             photo_analysis=PhotoAnalysis(uploads))

            def application(environ, start_response):
                environ['wsgi.url_scheme'] = 'https'
                return app(environ, start_response)

            server.set_app(application)
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(executable_path='/usr/bin/chromium', args=['--no-sandbox'])
                    context = browser.new_context(**playwright.devices['Pixel 5'], ignore_https_errors=True)
                    page = context.new_page()
                    page.goto(origin)
                    other_tab = context.new_page()
                    other_tab.goto(origin + '/login')
                    page.get_by_label('Пароль власника').fill(password)
                    with page.expect_response(lambda r: r.url == origin + '/login' and r.request.method == 'POST') as login:
                        page.get_by_role('button', name='Увійти').click()
                    assert login.value.status == 303, f'Login returned {login.value.status}'
                    assert login.value.request.header_value('origin') == origin
                    assert login.value.header_value('location') == '/'
                    page.wait_for_url(origin + '/')
                    session, = [c for c in context.cookies() if c['name'] == '__Host-lotnexo-session']
                    assert session['secure'] and session['httpOnly'] and session['sameSite'] == 'Lax'
                    originals = P107UploadTests.pictures(2)
                    page.locator('#p107-files').set_input_files([
                        {'name': f'{i}.png', 'mimeType': 'image/png', 'buffer': data}
                        for i, data in enumerate(originals, 1)
                    ])
                    previews = page.locator('#p107-photos img[src^="blob:"]')
                    previews.nth(1).wait_for()
                    assert previews.evaluate_all('(images) => Promise.all(images.map(image => image.decode()))') == [None, None]
                    page.locator('#p107-photos button').nth(1).click()
                    page.get_by_role('button', name='Завантажити фото').click()
                    page.wait_for_url('**/case/*')
                    card_url = page.url
                    page.get_by_role('button', name='Аналіз товару').click()
                    page.get_by_text('У черзі', exact=True).wait_for()
                    page.evaluate("window.analysisAcceptanceMarker = true")
                    assert process(queue, uploads.root, save=app.extensions['p115_save_state']), 'No queued job'
                    assert not queue.ready_cases('owner'), 'Card was not imported by worker'
                    page.get_by_text('Результат збережено', exact=True).wait_for()
                    assert page.evaluate('window.analysisAcceptanceMarker === true'), 'Unexpected browser reload'
                    report = context.request.get(card_url + '/card.json').json()
                    assert report['commercial']['p115_analysis']['status'] == 'FREE_COMPLETE'
                    assert report['commercial']['cost_usd'] == '0'
                    assert report['case']['main_photo'] == 2
                    assert report['case']['photo_order'] == [1, 2]
                    assert report['case']['photo_sha256'] == [sha256(data).hexdigest() for data in originals]
                    from zipfile import ZipFile
                    with page.expect_download() as export:
                        page.get_by_role('link', name='Завантажити чернетку eBay').click()
                    with ZipFile(export.value.path()) as draft_zip:
                        assert draft_zip.testzip() is None
                        assert 'review-uk.txt' in draft_zip.namelist()
                        assert 'ebay-draft.json' in draft_zip.namelist()
                    with page.expect_response(lambda response: response.url.endswith('/hybrid-preflight')) as quote:
                        page.get_by_role('button', name='Підготувати пакет P109 · $0').click()
                    assert quote.value.status == 200
                    page.get_by_role('heading', name='Квитанція P109 · LOT-001').wait_for()
                    assert page.get_by_text('Очікується точний розрахунок').is_visible()
                    assert page.get_by_text('0 · кошти не резервувалися').is_visible()
                    assert report['case']['archive_sha256'] in page.content()
                    page.goto(card_url)
                    other_tab.goto(card_url)
                    assert other_tab.get_by_role('button', name='Аналіз товару').is_visible()
                    page.get_by_role('button', name='Вийти').click()
                    page.wait_for_url('**/login')
                    other_tab.reload()
                    other_tab.wait_for_url('**/login')
                    print('Chromium mobile HTTPS: login, upload, card, free analysis, reopen, logout PASS')
            finally:
                server.shutdown()
                thread.join()


if __name__ == '__main__':
    main()
