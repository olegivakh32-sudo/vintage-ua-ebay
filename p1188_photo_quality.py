"""Vision intake quality checks on the sealed originals, separate from thumbnail/export."""

from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json
from zipfile import ZipFile

from PIL import Image, ImageOps

from mobile_photos import PHOTO_DECODE_LOCK, image_sharpness
from p110_photo_evidence import image_signature

MIN_PRODUCT_EDGE = 384
MIN_EVIDENCE_EDGE = 480
MIN_EDGE_STRENGTH = .065
EVIDENCE_ROLES = ('markings', 'scale', 'ruler', 'defect')
INTAKE_REVISION = 1


class VisionQualityReview(ValueError):
    def __init__(self, report):
        super().__init__('VISION_PHOTO_QUALITY_REVIEW')
        self.report = report


@dataclass(frozen=True)
class Frame:
    slot: int
    role: str
    source_size: tuple
    sharpness: float
    checksum: str
    signature: int

    @property
    def issue(self):
        return ('LOW_RESOLUTION' if min(self.source_size) < (
            MIN_EVIDENCE_EDGE if self.role in EVIDENCE_ROLES else MIN_PRODUCT_EDGE)
            else 'LOW_EDGE_DETAIL' if self.sharpness < MIN_EDGE_STRENGTH
            else 'SERVICE_FRAME' if self.role == 'service' else None)


def distinct(row, selected):
    return all(row.checksum != other.checksum and (row.signature ^ other.signature).bit_count() >= 6
               for other in selected)


def frames_from_hold(path, seal, roles, priority):
    slots = list(dict.fromkeys([*priority, *range(1, len(seal['photo_sha256']) + 1)]))
    with ZipFile(path) as package:
        names = json.loads(package.read('lot.json'))['photos']
        for slot in slots:
            raw = package.read(names[slot - 1])
            checksum = sha256(raw).hexdigest()
            if checksum != seal['photo_sha256'][slot - 1]:
                raise ValueError('Vision source digest mismatch')
            with PHOTO_DECODE_LOCK, Image.open(BytesIO(raw)) as image:
                source_size = image.size
                image.draft('RGB', (512, 512))
                image.thumbnail((512, 512), Image.Resampling.LANCZOS)
                with ImageOps.exif_transpose(image) as oriented:
                    yield Frame(slot, roles.get(slot, 'product'), source_size,
                                image_sharpness(oriented), checksum, image_signature(oriented))


def choose(path, seal, roles, priority):
    frames = list(frames_from_hold(path, seal, roles, priority))
    usable = [row for row in frames if row.issue is None]
    views = []
    for row in usable:
        if row.role == 'product' and distinct(row, views):
            views.append(row)
    selected = views[:2]
    for role in EVIDENCE_ROLES:
        suitable = next((row for row in usable if row.role == role and distinct(row, selected)), None)
        if suitable:
            selected.append(suitable)
    for row in usable:
        if len(selected) == 8:
            break
        if distinct(row, selected):
            selected.append(row)
    status = 'PHOTO_QUALITY_REVIEW' if len(views) < 2 else 'PHOTO_QUALITY_PASSED'
    report = {'revision': INTAKE_REVISION, 'status': status, 'distinct_product_views': len(views),
              'selected': [row.slot for row in selected], 'frames': [
                  {'photo': row.slot, 'role': row.role, 'source_size': list(row.source_size),
                   'edge_detail': row.sharpness, 'issue': row.issue,
                   'selected': row in selected} for row in frames]}
    if status != 'PHOTO_QUALITY_PASSED':
        raise VisionQualityReview(report)
    return report


def verify_encoded(source, encoded, role, report):
    with Image.open(BytesIO(encoded)) as image:
        minimum = MIN_EVIDENCE_EDGE if role in EVIDENCE_ROLES else MIN_PRODUCT_EDGE
        if (min(image.size) < minimum or max(image.size) > max(source)
                or min(image.size) > min(source)):
            raise VisionQualityReview(report | {'status': 'PHOTO_QUALITY_REVIEW',
                                               'reason': 'ENCODED_FRAME_LOSES_DETAIL_OR_IS_UPSCALED'})
