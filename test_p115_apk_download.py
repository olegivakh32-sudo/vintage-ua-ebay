from unittest import TestCase
from unittest.mock import Mock, patch

from deploy.p115 import apk_download as storage


class PrivateApkDownloadTests(TestCase):
    def test_quota_failure_never_contacts_storage(self):
        with patch.object(storage.requests, 'Session') as session:
            with self.assertRaisesRegex(ValueError, 'quota'):
                storage.publish(b'apk', 'fixture', expires=600, storage_remaining=3,
                                egress_remaining=5, cached_egress_remaining=6)
        session.assert_not_called()

    def test_verified_https_download_uses_attachment_and_no_storage_key(self):
        apk = b'apk'
        digest = storage.sha256(apk).hexdigest()
        object_path = f'{storage.BUCKET}/android/p115/{digest}/{storage.NAME}'
        bucket = Mock(status_code=200)
        bucket.json.return_value = {'public': False}
        sign = Mock(status_code=200)
        sign.json.return_value = {'signedURL': f'/object/sign/{object_path}?token=fixture'}
        attachment = Mock(status_code=200, headers={
            'Content-Type': storage.MIME,
            'Content-Disposition': f'attachment; filename="{storage.NAME}"',
        })
        attachment.iter_content.return_value = [apk]
        with patch.object(storage.requests, 'Session') as session, patch.object(storage.requests, 'get') as get:
            client = session.return_value.__enter__.return_value
            client.request.side_effect = [bucket, Mock(status_code=200), sign]
            get.return_value.__enter__.return_value = attachment
            url, _, size, verified = storage.publish(
                apk, 'fixture-key', expires=600, storage_remaining=3, egress_remaining=6,
                cached_egress_remaining=6,
            )
        self.assertEqual((size, verified), (3, digest))
        self.assertTrue(url.endswith('&download=' + storage.NAME))
        self.assertNotIn('headers', get.call_args.kwargs)
        self.assertEqual(client.request.call_args_list[1].kwargs['headers']['x-upsert'], 'false')

    def test_signing_response_cannot_redirect_the_owner(self):
        with self.assertRaisesRegex(ValueError, 'origin'):
            storage.signed_download_url('https://example.com/?token=fixture', 'expected/path')
