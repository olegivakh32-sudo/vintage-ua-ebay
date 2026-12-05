"""Dedicated Render entry point. Local storage is an expendable cache."""

import argparse
import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from waitress import serve

from lotnexo_p105 import case_directory, create_app, ingest
from p106_storage import ARCHIVE_LIMIT
from p107_upload import Uploads, UploadStorage


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ingest', nargs=2, metavar=('CASE_ID', 'AUTHENTICATED_BUNDLE'))
    args = parser.parse_args()
    storage = UploadStorage.from_env()
    with TemporaryDirectory(prefix='lotnexo-p106-') as directory:
        root = Path(directory)
        uploads = Uploads(root, storage)
        uploads.restore()
        if args.ingest:
            case, bundle = args.ingest
            ingest(case_directory(root, case), Path(bundle), storage=storage)
            return
        origin = os.environ['RENDER_EXTERNAL_URL']
        if not re.fullmatch(r'https://[a-z0-9-]+\.onrender\.com', origin):
            raise ValueError('Expected the dedicated HTTPS Render URL.')
        password = os.environ['LOTNEXO_TEST_PASSWORD']
        if len(password) < 24:
            raise ValueError('A dedicated owner password of at least 24 characters is required.')
        app = create_app(root, password, storage=storage, render_origin=origin, uploads=uploads)
        serve(app, host='0.0.0.0', port=int(os.environ['PORT']), threads=1,
              max_request_body_size=ARCHIVE_LIMIT + 1024 * 1024, url_scheme='https')


if __name__ == '__main__':
    main()
