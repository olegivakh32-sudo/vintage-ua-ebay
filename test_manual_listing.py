"""Exercise the owner route from a phone upload through HOLD and eBay preflight."""

from io import BytesIO
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from PIL import Image
import requests

import app as m


class ManualListingTests(TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(TemporaryDirectory()))
        self.tmp = tmp
        self.enterContext(patch.object(m, 'ACTIVE_LOT_CHECKPOINT_DIR', str(tmp / 'active')))
        self.enterContext(patch.dict(m.os.environ, {'HOLD_QUEUE_DIR': str(tmp / 'hold'), 'ALLOW_PAID_AI': '0',
                                                  'ENABLE_LIVE_PUBLISH': '0'}))
        self.enterContext(patch.object(m, '_sync_current_lot_once', return_value=46))
        self.enterContext(patch.object(requests.sessions.Session, 'request', side_effect=AssertionError('network')))
        self.client = m.app.test_client()
        upload = BytesIO()
        Image.new('RGB', (640, 480), 'green').save(upload, 'JPEG')
        self.original = upload.getvalue()
        self.client.get('/mobile')
        with self.client.session_transaction() as session:
            self.csrf = session['hold_csrf']
        response = self.client.post('/mobile/upload', data={'hold_csrf': self.csrf,
                                    'photos': (BytesIO(self.original), 'item.jpg')})
        self.assertEqual(response.status_code, 303)
        self.assertIn('/picker/manual-listing', self.client.get('/mobile').get_data(as_text=True))
        with self.client.session_transaction() as session:
            self.picker = session['picker_session_id']
        editor = self.client.get('/picker/editor')
        selection = re.search(r'name="selection" value="([^"]+)"', editor.get_data(as_text=True))[1]
        self.assertEqual(self.client.post('/picker/editor', data={'hold_csrf': self.csrf, 'selection': selection,
                                                                 'product_photo': '1'}).status_code, 303)
        self.assertEqual(self.client.post('/picker/editor/approve', data={'main_photo': '1'}).status_code, 302)

    def form(self):
        content = self.client.get('/picker/manual-listing').get_data(as_text=True)
        return dict(hold_csrf=self.csrf, draft_digest=re.search(r'name="draft_digest" value="([a-f0-9]+)"', content)[1])

    def save(self, *, post=None, **changes):
        values = dict(primary_type='Digital multimeter', title='Digital Multimeter',
                      description='Handheld meter with a rotary selector. The photos show all contents.',
                      condition_note='Used with light scuffs. Meter and leads included.', seller_declared_condition='USED',
                      seller_tested_status='Untested', seller_brand='Example', seller_model='XY12',
                      manual_category_id='58277', physical_item_count='1', price='25,75', shipping_usd='12,99',
                      weight_kg='0,25', length_cm='12', width_cm='9', height_cm='3', seller_reviewed='1',
                      specifics_text='Display Type: Digital')
        return self.client.post('/picker/manual-listing', data=(post if post is not None else self.form()) | values | changes)

    def test_persists_seller_edits_and_reopens_hold_with_original(self):
        paused = self.client.post('/mobile/prepare-stage', data={'hold_csrf': self.csrf, 'stage': 'photos'})
        self.assertEqual(paused.status_code, 503)
        self.assertIn('/picker/manual-listing', self.client.get('/picker/review-final-draft').get_data(as_text=True))
        self.assertEqual(self.save().status_code, 303)
        self.assertEqual(m.LOT002_DRAFT_CACHE[self.picker]['price'], '25.75')
        self.assertEqual(self.save(price='26', weight_kg='0.3', shipping_usd='15').status_code, 303)
        with m.closing(m._p058_db()) as db:
            record = db.execute("SELECT id, data FROM hold_lots WHERE picker_id=? AND status='active'", (self.picker,)).fetchone()
        saved = json.loads(record['data'])['snapshot']['draft']
        self.assertEqual((saved['price'], saved['shipping_usd'], saved['category_review']['status']),
                         ('26.00', '15.00', 'UNVERIFIED'))
        for cache in (m.LOT002_DRAFT_CACHE, m.PHOTO_CACHE, m.APPROVED_PHOTO_CACHE, m.PHOTO_ROLE_CACHE):
            cache.pop(self.picker, None)
        opened = self.client.post('/ebay/hold-queue/open', data={'hold_csrf': self.csrf, 'record_id': record['id']})
        self.assertEqual(opened.location, '/picker/review-final-draft')
        preview = self.client.get(opened.location).get_data(as_text=True)
        self.assertIn('збережено в HOLD', preview)
        self.assertIn('26.00', preview)
        exported = self.client.get('/picker/hold-draft.json').json
        self.assertEqual(exported['product_export']['measurements']['weight_kg']['actual'], 0.3)
        self.assertEqual(exported['product_export']['attributes']['model']['value'], 'XY12')
        self.assertEqual(m._mobile_original_bytes(m.PHOTO_CACHE[self.picker][0]), self.original)
        self.assertNotIn(self.picker, m.ANALYSIS_CACHE)
        self.assertEqual(self.client.post('/ebay/current-setup', data={'hold_csrf': self.csrf}).status_code, 409)
        self.assertEqual(self.client.post('/ebay/current-publish', data={'hold_csrf': self.csrf}).status_code, 409)

    def test_partial_stale_and_invalid_forms(self):
        old = self.form()
        self.assertEqual(self.save(post=old | {'hold_csrf': 'bad'}).status_code, 403)
        self.assertEqual(self.save(weight_kg='NaN').status_code, 400)
        self.assertEqual(self.save(price='0.001').status_code, 400)
        self.assertEqual(self.save(specifics_text='Item Weight: 5 kg').status_code, 400)
        self.assertEqual(self.save(price='', manual_category_id='', weight_kg='', seller_reviewed='').status_code, 303)
        self.assertEqual(self.save(post=old).status_code, 409)
        self.assertEqual(self.client.get('/ebay/current-preflight').status_code, 409)

    def test_portable_backup_restores_manual_fields_and_requires_fresh_review(self):
        self.assertEqual(self.save().status_code, 303)
        draft = m.LOT002_DRAFT_CACHE[self.picker]
        draft['category_guard_version'] = 'P057'
        draft['category_review'] = {'status': 'TAXONOMY_CHECKED', 'id': '58277',
                                    'path': 'Test Meters & Detectors > Multimeters'}
        base = 'https://localhost'
        owner = ('vintage', 'test-server-password')
        recovery_code = 'owner-recovery-local-example'
        with patch.dict(m.os.environ, {'VINTAGE_OPERATOR_PASSWORD': owner[1]}):
            self.assertEqual(self.client.post('/ebay/hold-queue/add', base_url=base, auth=owner,
                                              data={'hold_csrf': self.csrf}).status_code, 303)
            with m.closing(m._p058_db()) as db:
                record_id = db.execute('SELECT id FROM hold_lots WHERE picker_id=?', (self.picker,)).fetchone()['id']
            with self.client.get('/picker/approved/1', base_url=base, auth=owner) as photo:
                approved = photo.data
                self.assertEqual(photo.status_code, 200)
            with self.client.post(f'/hold/package/{record_id}', base_url=base, auth=owner,
                                  data={'hold_csrf': self.csrf, 'hold_code': recovery_code}) as package:
                self.assertEqual(package.status_code, 200)
                self.assertIn('no-store', package.headers['Cache-Control'])
                backup = package.data

            for cache in (m.LOT002_DRAFT_CACHE, m.PHOTO_CACHE, m.APPROVED_PHOTO_CACHE, m.PHOTO_ROLE_CACHE):
                cache.pop(self.picker, None)
            with (patch.object(m, 'ACTIVE_LOT_CHECKPOINT_DIR', str(self.tmp / 'recovered-active')),
                  patch.dict(m.os.environ, {'HOLD_QUEUE_DIR': str(self.tmp / 'recovered-hold'),
                                           'VINTAGE_HOLD_BACKUP_KEY': 'different-server-signing-key'}),
                  patch.dict(m.app.config, {'SECRET_KEY': 'different-session-key'})):
                client = m.app.test_client()
                client.get('/mobile', base_url=base, auth=owner)
                with client.session_transaction(base_url=base) as session:
                    csrf = session['hold_csrf']

                def restore(code, verify=''):
                    return client.post('/hold/package', base_url=base, auth=owner, data={
                        'hold_csrf': csrf, 'hold_code': code, 'verify_only': verify,
                        'package': (BytesIO(backup), 'owner-hold.zip'),
                    })

                self.assertEqual(restore('non-matching-code').status_code, 400)
                self.assertEqual(restore(recovery_code, '1').json, {'verified': True})
                self.assertIn('ZIP перевірено', restore(recovery_code, 'browser').get_data(as_text=True))
                self.assertTrue(client.get('/hold/state', base_url=base, auth=owner).json['fresh'])
                self.assertEqual(restore(recovery_code).status_code, 303)
                self.assertEqual(restore(recovery_code).status_code, 409)
                opened = client.post('/ebay/hold-queue/open', base_url=base, auth=owner,
                                     data={'hold_csrf': csrf, 'record_id': record_id})
                self.assertEqual(opened.location, '/picker/review-final-draft')
                exported = client.get('/picker/hold-draft.json', base_url=base, auth=owner).json
                self.assertEqual((exported['manual_category_id'], exported['price'], exported['shipping_usd']),
                                 ('58277', '25.75', '12.99'))
                self.assertEqual(exported['product_export']['attributes']['model']['value'], 'XY12')
                self.assertEqual(exported['product_export']['measurements']['weight_kg']['actual'], 0.25)
                self.assertEqual(exported['category_review']['status'], 'UNVERIFIED')
                restored = m.LOT002_DRAFT_CACHE[self.picker]
                self.assertFalse(any(restored[key] for key in ('seller_reviewed', 'price_confirmed', 'shipping_confirmed')))
                self.assertNotIn('category_guard_version', restored)
                with client.get('/picker/approved/1', base_url=base, auth=owner) as photo:
                    self.assertEqual(photo.data, approved)
                self.assertEqual(m._mobile_original_bytes(m.PHOTO_CACHE[self.picker][0]), self.original)

    def test_preflight_requires_valid_leaf_and_selectable_specifics(self):
        def reply(method, url, **kwargs):
            responses = {
                'get_default_category_tree_id': {'categoryTreeId': '0', 'categoryTreeVersion': '134'},
                '0': {'categoryTreeId': '0', 'categoryTreeVersion': '134', 'rootCategoryNode': {
                    'category': {'categoryId': '0', 'categoryName': 'Root'}, 'childCategoryTreeNodes': [{
                        'category': {'categoryId': '20', 'categoryName': 'Test Meters & Detectors'},
                        'childCategoryTreeNodes': [{'category': {'categoryId': '58277', 'categoryName': 'Multimeters'},
                                                     'leafCategoryTreeNode': True}]}]}},
                'get_item_aspects_for_category': {'aspects': [
                    {'localizedAspectName': 'Display Type', 'aspectConstraint': {'aspectRequired': True,
                     'aspectMode': 'SELECTION_ONLY'}, 'aspectValues': [{'localizedValue': 'Digital'}]}]},
                'get_item_condition_policies': {'itemConditionPolicies': [{'categoryId': '58277',
                    'itemConditions': [{'conditionId': '5000'}], 'itemConditionRequired': True}]},
                'get_negotiated_price_policies': {'negotiatedPricePolicies': []},
                'offer': {'offers': []},
            }
            self.assertEqual(method, 'GET')
            response = requests.Response()
            response.status_code = 200
            response._content = json.dumps(responses[url.rsplit('/', 1)[-1]]).encode()
            return response

        with patch.object(m, 'get_ebay_access_token', return_value='test-token'), patch.object(m, '_lot002_request', side_effect=reply):
            self.assertEqual(self.save(manual_category_id='20').status_code, 303)
            self.assertIn('не є кінцевою', self.client.get('/ebay/current-preflight').get_data(as_text=True))
            self.assertEqual(self.save(primary_type='Office stapler').status_code, 303)
            self.assertIn('Вибрана категорія:', self.client.get('/ebay/current-preflight').get_data(as_text=True))
            self.assertEqual(self.save(specifics_text='Display Type: Unverified Guess').status_code, 303)
            self.assertIn('SAFETY STOP', self.client.get('/ebay/current-preflight').get_data(as_text=True))
            self.assertEqual(m.LOT002_DRAFT_CACHE[self.picker]['category_review']['missing_aspects'], ['Display Type'])
            self.assertEqual(self.save().status_code, 303)
            preview = self.client.get('/ebay/current-preflight').get_data(as_text=True)
            self.assertIn('<b>READY</b>', preview)
            self.assertNotIn('action="/ebay/current-setup"', preview)
            self.assertEqual(m.LOT002_DRAFT_CACHE[self.picker]['resolved_aspects']['Display Type'], ['Digital'])
