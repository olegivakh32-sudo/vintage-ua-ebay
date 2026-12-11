"""Dedicated Render entry point. Local storage is an expendable cache."""

import argparse
from contextlib import nullcontext
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile

from waitress import serve

from lotnexo_p105 import REVISION, case_directory, create_app, ingest
from p106_storage import ARCHIVE_LIMIT
from p107_upload import Uploads, UploadStorage
from p108_analysis import INTAKE_LIMIT, PhotoAnalysis


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ingest', nargs=2, metavar=('CASE_ID', 'AUTHENTICATED_BUNDLE'))
    parser.add_argument('--economy', action='store_true', help='Verify P109 lineage when importing its report')
    parser.add_argument('--collect', nargs=2, metavar=('CASE_ID', 'JOB_DIR'))
    parser.add_argument('--submit-zero', nargs=4, metavar=('CASE_ID', 'JOB_DIR', 'GRANT', 'SIGNATURE'))
    parser.add_argument('--free-research', action='store_true', help='Fetch bounded public catalogue leads')
    parser.add_argument('--verified-inputs', type=Path, help='Operator-reviewed commercial evidence JSON')
    args = parser.parse_args()
    if (args.free_research or args.verified_inputs) and not (args.ingest or args.collect):
        parser.error('Research only applies when importing evidence.')
    if args.economy and not args.ingest:
        parser.error('--economy requires --ingest.')
    if sum(bool(action) for action in (args.ingest, args.collect, args.submit_zero)) > 1:
        parser.error('Use one operator action at a time.')
    online = args.free_research or os.environ.get('LOTNEXO_FREE_RESEARCH') == '1'
    acceptance = os.environ.get('LOTNEXO_P115_ACCEPTANCE') == '1'
    if acceptance:
        project = os.environ.get('LOTNEXO_ANALYSIS_PROJECT')
        if (not project or os.environ.get('P115_SUPABASE_URL') != f'https://{project}.supabase.co'
                or os.environ.get('LOTNEXO_ANALYSIS_DB') or os.environ.get('LOTNEXO_PERMANENT_PAID')
                or (os.environ.get('P094_PILOT_OPENAI_API_KEY')
                    and os.environ.get('LOTNEXO_P115_COUNT_ONLY') != '1')):
            parser.error('P115 acceptance requires an isolated cloud queue and permits only an explicit count-only binding.')
        if os.environ.get('RENDER_SERVICE_NAME') != 'lotnexo-p115-acceptance':
            parser.error('P115 acceptance requires its dedicated Render service.')
    if acceptance and not any((args.ingest, args.collect, args.submit_zero)):
        from p115_ocr import runtime

        ocr = runtime()
        if not ocr['available'] or ocr['engine'] != 'bundled':
            parser.error('P115 requires a verified OCR build. Run bash deploy/p115/build.sh.')
        print('P115 Tesseract OCR ready (eng, ukr)', flush=True)
    storage = UploadStorage.from_env(acceptance=acceptance)
    cap = os.environ.get('LOTNEXO_P115_MONTHLY_STORAGE_BYTES') if acceptance else None
    if cap is not None:
        from p115_cloud_queue import StorageTraffic

        storage.egress = StorageTraffic(project, os.environ['LOTNEXO_SUPABASE_KEY'], int(cap))
        if storage.egress.command('ready') is not True:
            parser.error('P115 Storage read budget is unavailable.')
    cached_root = os.environ.get('LOTNEXO_PRIVATE_CACHE_ROOT') if acceptance else None
    manager = nullcontext(cached_root) if cached_root else TemporaryDirectory(prefix='lotnexo-p106-')
    with manager as directory:
        root = Path(directory)
        if cached_root and (not root.is_absolute() or root.is_symlink() or not root.is_dir()
                            or root.stat().st_mode & 0o077 or root.stat().st_uid != os.getuid()):
            parser.error('P115 cache must be an existing owner-only directory.')
        case_limit = int(os.environ.get('LOTNEXO_P115_CASE_LIMIT', '8')) if acceptance else 8
        if not 8 <= case_limit <= 3000:
            parser.error('P115 case limit must be between 8 and 3000.')
        storage.object_limit = max(1500, case_limit * (2 + INTAKE_LIMIT * 5 + 4))
        uploads = Uploads(root, storage, max_frames=INTAKE_LIMIT, case_limit=case_limit,
                          lazy=acceptance and not (args.ingest or args.collect or args.submit_zero))
        uploads.restore()
        analysis = PhotoAnalysis(uploads)
        worker = Path(__file__).with_name('lotnexo_signed_analysis.py')
        if args.collect:
            case, job = args.collect
            case_directory(root, case)
            job = Path(job)
            bundle = job / 'result/analysis-evidence.zip'
            if not bundle.is_file():
                subprocess.run([sys.executable, str(worker), 'collect', str(job)], check=True)
            args.ingest = (case, bundle)
        if args.submit_zero:
            case, job, grant, signature = args.submit_zero
            archive = root / 'analysis.zip'
            directory = case_directory(root, case)
            with archive.open('w+b') as package:
                analysis.export(directory, package)
            subprocess.run([sys.executable, str(worker), 'submit', job, '--archive', str(archive),
                            '--grant', grant, '--signature', signature, '--revision', REVISION], check=True)
            return
        if args.ingest:
            case, bundle = args.ingest
            directory = case_directory(root, case)
            if args.economy:
                inputs = json.loads(args.verified_inputs.read_bytes()) if args.verified_inputs else None
                if args.verified_inputs and (not isinstance(inputs, dict) or 'seal' not in inputs):
                    parser.error('Commercial evidence must be bound to the analysis package.')
                ingest(directory, Path(bundle), storage=storage, online=online, economy=True,
                       research_inputs=inputs)
                return
            with TemporaryFile() as package:
                seal = analysis.export(directory, package)
            inputs = json.loads(args.verified_inputs.read_bytes()) if args.verified_inputs else {}
            if args.verified_inputs and (not isinstance(inputs, dict) or inputs.pop('seal', None) != seal):
                parser.error('Commercial evidence is not bound to this analysis package.')
            ingest(directory, Path(bundle), storage=storage, analysis_seal=seal,
                   online=online, research_inputs=inputs)
            return
        origin = os.environ['RENDER_EXTERNAL_URL']
        if not re.fullmatch(r'https://[a-z0-9-]+\.onrender\.com', origin):
            raise ValueError('Expected the dedicated HTTPS Render URL.')
        password = os.environ['LOTNEXO_TEST_PASSWORD']
        if len(password) < 24:
            raise ValueError('A dedicated owner password of at least 24 characters is required.')
        queue = None
        project = os.environ.get('LOTNEXO_ANALYSIS_PROJECT')
        queue_path = os.environ.get('LOTNEXO_ANALYSIS_DB')
        if project and queue_path:
            raise ValueError('Select one analysis queue backend.')
        if project:
            from p115_cloud_queue import CloudQueue

            queue = CloudQueue(project, os.environ['LOTNEXO_SUPABASE_KEY'])
            queue.enabled('owner')
        elif queue_path:
            from p115_queue import AnalysisQueue

            queue = AnalysisQueue(queue_path)
        owner_sessions = None
        if os.environ.get('LOTNEXO_P115_ACCEPTANCE') == '1':
            from p115_sessions import CloudSessions

            owner_sessions = CloudSessions(project, os.environ['LOTNEXO_SUPABASE_KEY'])
            if owner_sessions.command('ready') is not True:
                raise RuntimeError('P115 session storage is unavailable.')
        hybrid_counter = None
        if acceptance and os.environ.get('LOTNEXO_P115_COUNT_ONLY') == '1':
            from p115_hybrid import CountOnly

            hybrid_counter = CountOnly(os.environ['P094_PILOT_OPENAI_API_KEY'], os.environ.get('LOTNEXO_RATE_CHECK'))
        github_bridge = None
        if acceptance and os.environ.get('LOTNEXO_P115_GITHUB_COUNT') == '1':
            from p115_github_bridge import Bridge, BridgeStore

            if hybrid_counter is not None:
                raise ValueError('Choose one count-only channel.')
            github_bridge = Bridge(BridgeStore(project, os.environ['LOTNEXO_SUPABASE_KEY']),
                                   os.environ['LOTNEXO_GITHUB_DISPATCH_TOKEN'],
                                   os.environ['RENDER_GIT_COMMIT'], os.environ.get('LOTNEXO_RATE_CHECK'),
                                   spool=root / '.p115-count')
            approval_path = os.environ.get('LOTNEXO_P115_BRIDGE_PAID_APPROVAL')
            if approval_path or os.environ.get('LOTNEXO_P115_BRIDGE_RECOVERY') == '1':
                from p115_github_bridge import PaidBridgeStore
                from p115_github_paid import Paid

                github_bridge.paid = Paid(github_bridge,
                                         PaidBridgeStore(project, os.environ['LOTNEXO_SUPABASE_KEY']),
                                         approval_path)
        app = create_app(root, password, storage=storage, render_origin=origin, uploads=uploads,
                         photo_analysis=analysis, analysis_queue=queue, owner_sessions=owner_sessions, hybrid_counter=hybrid_counter,
                         github_bridge=github_bridge)
        if queue:
            from threading import Thread
            from p115_worker import serve_worker

            adapter = None
            if os.environ.get('LOTNEXO_PERMANENT_PAID') == '1':
                from p115_economy import Economy

                adapter = Economy(os.environ['P094_PILOT_OPENAI_API_KEY'], os.environ['LOTNEXO_RATE_CHECK'],
                                  os.environ['LOTNEXO_PAID_HOLD_ALLOWLIST'],
                                  quotes_path=os.environ['LOTNEXO_APPROVED_QUOTES'], photo_analysis=analysis)
            def hydrate(case):
                uploads.ensure_legacy(case)
                uploads.load_state(case)
                uploads.ensure_archive(case)

            def recover_paid():
                import logging

                for job_id in github_bridge.paid.store.command('ready'):
                    try:
                        def directory_for(case):
                            hydrate(case)
                            return case_directory(root, case)

                        github_bridge.paid.import_ready(job_id, directory_for,
                                                       app.extensions['p115_save_state'])
                    except (RuntimeError, OSError, ValueError, KeyError, TypeError) as error:
                        logging.getLogger(__name__).warning('P115 paid recovery pending: %s', type(error).__name__)

            Thread(target=serve_worker, args=(queue, root, adapter),
                   kwargs={'save': app.extensions['p115_save_state'],
                           'wakeup': app.extensions['p115_queue_wakeup'], 'hydrate': hydrate,
                           'paid_recovery': recover_paid if github_bridge and github_bridge.paid else None},
                   daemon=True).start()
        serve(app, host='0.0.0.0', port=int(os.environ['PORT']), threads=4 if acceptance else 1,
              max_request_body_size=ARCHIVE_LIMIT + 1024 * 1024, url_scheme='https')


if __name__ == '__main__':
    main()
