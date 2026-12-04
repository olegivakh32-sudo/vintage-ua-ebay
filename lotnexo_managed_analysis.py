"""Protected LOT-004 processor for the P095 private transport."""

from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile
from zoneinfo import ZoneInfo

import lotnexo_managed_transport as transport
from owner_lot_pipeline import intake
from owner_photo_trial_live import LOT, PHOTO_COUNT, evidence_archive, execute, preflight
from s1_acceptance import StopRun, durable_report


APPROVED_INPUT = 'e0f24e7a58a65e1c63caa3d283f40538604c4e750ee781ef4ba82fc2ffd9061f'
APPROVED_SIZE = 16_927_067
SELECTION = {'main_photo': 5, 'photo_order': [5, 4, 1, 2, 3, 6],
             'hold_sha256': 'a2ab0f7e908ce1344ded211ee580fccb85730a19f548ad773d9660be7b50aa8c'}
PRIOR_RESERVATION_REF = 'tags/p094-lotnexo-lot004-093-reserved'
PRIOR_REVISION = '7e9d8ce34c4fd48ccd16e3e965c8268f5dd997f5'
RESERVATION_REF = 'refs/tags/p096-lot004-r2-reserved'


def require_context(config):
    repository = transport.REPO
    ref = 'refs/tags/' + transport.ANALYSIS_TAG
    workflow = f'{repository}/.github/workflows/{transport.ANALYSIS_WORKFLOW}@{ref}'
    if (config.get('GITHUB_ACTIONS') != 'true' or config.get('GITHUB_REPOSITORY') != repository
            or config.get('GITHUB_EVENT_NAME') != 'workflow_dispatch' or config.get('GITHUB_REF') != ref
            or config.get('GITHUB_WORKFLOW_REF') != workflow or config.get('GITHUB_RUN_ATTEMPT') != '1'
            or config.get('GITHUB_WORKFLOW_SHA') != config.get('GITHUB_SHA')):
        raise StopRun('MANAGED_ANALYSIS_APPROVAL_REF_REQUIRED')


def reserve_once(revision):
    previous = subprocess.run(
        ['gh', 'api', f'repos/{transport.REPO}/git/ref/{PRIOR_RESERVATION_REF}', '--jq', '.object.sha'],
        capture_output=True, text=True, timeout=25,
    )
    if previous.returncode != 0 or previous.stdout.strip() != PRIOR_REVISION:
        raise StopRun('PRIOR_APPROVAL_RESERVATION_CHANGED')
    # The provider atomically creates one ref for this separately approved run.
    # An ambiguous response closes the gate and must be reconciled before another attempt.
    result = subprocess.run(
        ['gh', 'api', '--method', 'POST', f'repos/{transport.REPO}/git/refs',
         '-f', f'ref={RESERVATION_REF}', '-f', f'sha={revision}', '--jq', '.object.sha'],
        capture_output=True, text=True, timeout=25,
    )
    if result.returncode != 0 or result.stdout.strip() != revision:
        raise StopRun('MANAGED_ANALYSIS_RESERVATION_REJECTED')


def run(project, directory):
    require_context(os.environ)
    transport.configure_storage()
    job, run_id, revision, spec, plan, key, archive = transport.receive_archive(project, directory, analysis=True)
    try:
        if (spec.size, spec.sha256) != (APPROVED_SIZE, APPROVED_INPUT):
            raise StopRun('MANAGED_ANALYSIS_INPUT_NOT_APPROVED')
        with ZipFile(archive) as package:
            selection = json.loads(package.comment)
        if selection != SELECTION:
            raise StopRun('MANAGED_ANALYSIS_SELECTION_MISMATCH')
        report = intake(archive, lot=LOT, expected_sha=APPROVED_INPUT, photo_count=PHOTO_COUNT)
        durable_report(directory / 'intake.json', report | {'selection': selection})
        report, _, _ = preflight(os.environ, datetime.now(ZoneInfo('Europe/Kyiv')).date())
        durable_report(directory / 'preflight.json', report | {'revision': revision, 'archive_sha256': APPROVED_INPUT})
        execute(archive, directory, revision, expected_sha=APPROVED_INPUT, selection=selection,
                reserve_paid=lambda: reserve_once(revision), full_frames_only=True)
    except Exception as error:
        reason = str(error) if isinstance(error, StopRun) else type(error).__name__
        durable_report(directory / 'stop.json', {'reason': reason})
        raise
    finally:
        encrypted = directory / 'evidence.enc'
        transport.encrypt_analysis_result(encrypted, evidence_archive(directory), key, job, run_id, revision)
        transport.storage.deliver_result(plan, spec, encrypted, run_id, revision)


if __name__ == '__main__':
    try:
        run(transport.validated_project(os.environ.get('LOTNEXO_PROJECT', '')), Path(sys.argv[1]))
    except Exception:
        sys.exit('Managed analysis stopped. Collect the private outcome if the job was claimed.')
