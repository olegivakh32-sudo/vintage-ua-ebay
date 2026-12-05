"""Verify a signed per-lot admission under a fixed protected worker release."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import json
import re
import subprocess
from uuid import UUID

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from lotnexo_managed_transport import REPO, SHA
from s1_acceptance import StopRun


AUDIENCE = 'lotnexo-managed-analysis-v1'
VALIDATION_AUDIENCE = 'lotnexo-managed-validation-v1'
HARD_CAP = Decimal('0.93')
GRANT_FIELDS = {'audience', 'id', 'lot', 'archive_sha256', 'revision', 'maximum_usd', 'expires_at'}


def verify_grant(payload, signature, public_key, *, lot, archive_sha256, revision, now, validation_only=False):
    """Check a detached owner signature and bind authorization to immutable input."""
    if len(payload) > 4096 or len(signature) != 64 or now.tzinfo is None:
        raise StopRun('ANALYSIS_GRANT_FORMAT_INVALID')
    try:
        Ed25519PublicKey.from_public_bytes(public_key).verify(signature, payload)
        grant = json.loads(payload)
        if not isinstance(grant, dict) or set(grant) != GRANT_FIELDS:
            raise ValueError
        grant_id = grant['id']
        if not isinstance(grant_id, str) or str(UUID(grant_id)) != grant_id:
            raise ValueError
        if not re.fullmatch(r'LOT-[0-9]{3,8}', lot) or not re.fullmatch(r'[a-f0-9]{64}', archive_sha256):
            raise ValueError
        if not SHA.fullmatch(revision):
            raise ValueError
        expiry = datetime.fromisoformat(grant['expires_at'])
        if not isinstance(grant['maximum_usd'], str) or not re.fullmatch(r'0(?:\.[0-9]{1,6})?', grant['maximum_usd']):
            raise ValueError
        maximum = Decimal(grant['maximum_usd'])
    except (TypeError, ValueError, InvalidOperation) as error:
        raise StopRun('ANALYSIS_GRANT_FORMAT_INVALID') from error
    except InvalidSignature as error:
        raise StopRun('ANALYSIS_GRANT_SIGNATURE_INVALID') from error
    audience = VALIDATION_AUDIENCE if validation_only else AUDIENCE
    valid_budget = maximum == 0 if validation_only else 0 < maximum <= HARD_CAP
    if (grant['audience'] != audience or grant['lot'] != lot or grant['archive_sha256'] != archive_sha256
            or grant['revision'] != revision or expiry.tzinfo is None
            or not now < expiry <= now + timedelta(days=7)
            or not maximum.is_finite() or not valid_budget):
        raise StopRun('ANALYSIS_GRANT_SCOPE_OR_EXPIRY_INVALID')
    return grant_id, maximum


def reserve_grant(payload, signature, public_key, *, lot, archive_sha256, revision, maximum_plan_usd):
    """Create a durable ref once, only after the exact counted plan fits."""
    grant_id, maximum = verify_grant(payload, signature, public_key, lot=lot, archive_sha256=archive_sha256,
                                    revision=revision, now=datetime.now(timezone.utc))
    if not isinstance(maximum_plan_usd, Decimal) or not maximum_plan_usd.is_finite() or not 0 < maximum_plan_usd <= maximum:
        raise StopRun('ANALYSIS_GRANT_BUDGET_INVALID')
    ref = 'refs/tags/lotnexo-analysis-used-' + grant_id
    result = subprocess.run(
        ['gh', 'api', '--method', 'POST', f'repos/{REPO}/git/refs',
         '-f', f'ref={ref}', '-f', f'sha={revision}', '--jq', '.object.sha'],
        capture_output=True, text=True, timeout=20,
    )
    if result.returncode or result.stdout.strip() != revision:
        raise StopRun('ANALYSIS_GRANT_ALREADY_USED_OR_RESERVATION_UNVERIFIED')
    return maximum
