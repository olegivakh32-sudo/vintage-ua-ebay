"""Responses API contract for seller-photo evidence and legacy checkpoint decoding."""

from copy import deepcopy
import json
import re

from photo_assessment import LEGACY_SCENE_TYPES, SCENE_TYPES
from product_evidence import VISUAL_FIELDS
from sellable_scope import PART_ROLES


VISUAL_FORMAT_NAME = 'seller_photo_evidence'
PHOTO_ROLES = ('EBAY_PRODUCT', 'EBAY_EVIDENCE', 'EVIDENCE_ONLY', 'NEEDS_REVIEW')

LEGACY_VISUAL_PROMPT = """Extract seller-photo evidence for an eBay.com listing. Return the requested JSON only.
Classify every original photo by number. External scales, rulers, tapes, calipers and packing-only frames are EVIDENCE_ONLY. A tool for sale may be EBAY_PRODUCT. Use NEEDS_REVIEW if unsure. Use EBAY_EVIDENCE for buyer-useful details, marks, defects and barcodes. A digital display alone is not a scale. Look for the platform, item and unit. Check the margins for ticks, tools or cropped readouts. FULL_SET requires every offered physical part to be visible together.
Inventory distinct visible components once across views. PRODUCT is an independent offered item. PACKAGING and LABEL are retail packaging or labels for that item. COMPONENT is a part of it and ACCESSORY is an accessory visibly belonging to it. A separate spare product counts as PRODUCT. Use UNKNOWN for ambiguous parts. Set physical_item_count to the number of independent products. Use UNCERTAIN with count 0 if unclear. Packaging alone cannot prove new condition. Never infer function, authenticity, completeness, age, exact alloy, origin, maker or model without direct evidence. Give a concise generic English noun phrase for the type. Put detailed purpose and appearance in the observation basis. Give up to five named variant-distinguishing features. Omit unknown rows and record only visible defects. Keep brand, exact model, country and date unknown when their corresponding mark is unreadable. Never treat decorative or quality marks as a maker. Use broad visually supported materials.
Transcribe up to six marks in their original script and order. Mark unreadable characters [?] and separate plausible OCR alternatives or conflicting readings in the brief Ukrainian summary. Mark kinds include MAKER, MODEL_NUMBER, SERIAL, QUALITY_MARK, INSCRIPTION and UNKNOWN. Describe up to six visible symbols without asserting attribution. Default Untested or Not applicable.
Record a type observation with the visible object and its purpose, including board versus component, when the photos support it. Give every feature a short name separate from its value. Visible parts alone cannot establish that the full inventory is present. Apparent heft or shine cannot establish a material or alloy.
For equipment, record visible mating connectors, release latches and mounting surfaces as named features. Check whether the visible parts support standalone operation or attachment to another product. When the photos do not distinguish those functions, describe the visible construction and leave the function unresolved.
Record visible battery labels or charging features as named features for carrier review. Do not infer hidden batteries or chemistry.
For physical readings use only separate readable instruments, literal scale digits (g or kg), and signed ruler endpoints (cm). Omit estimates and unreadable values. Do not research, price or assign an eBay category."""


def _object(**fields):
    return {'type': 'object', 'properties': fields, 'required': list(fields), 'additionalProperties': False}


def _array(items):
    return {'type': 'array', 'items': items}


def _enum(*values):
    return {'type': 'string', 'enum': list(values)}


_STR = {'type': 'string'}
_INT = {'type': 'integer'}
_NUM = {'type': 'number'}
_BOOL = {'type': 'boolean'}
_NULL = {'type': 'null'}
_SCALE = _object(source_photo=_INT, raw_digits=_STR, unit=_enum('g', 'kg'),
                 confidence=_INT, visible=_BOOL)
_RULER = _object(source_photo=_INT, axis=_enum('length', 'width', 'thickness'), start_cm=_NUM,
                 end_cm=_NUM, edges_visible=_BOOL, scale_marks_visible=_BOOL, confidence=_INT)
_OBSERVATION = _object(field=_enum(*sorted(VISUAL_FIELDS)), value=_STR, photos=_array(_INT),
                       basis=_STR, confidence=_INT, name={'type': ['string', 'null']})

LEGACY_VISUAL_TEXT = {'format': {'type': 'json_schema', 'name': VISUAL_FORMAT_NAME, 'strict': True, 'schema': _object(
    photos=_array(_object(photo=_INT, role=_enum(*PHOTO_ROLES), scene=_enum(*sorted(LEGACY_SCENE_TYPES)), confidence=_INT)),
    observations=_array(_OBSERVATION),
    scope=_object(scope=_enum('ONE_PHYSICAL_ITEM', 'MULTIPLE_PHYSICAL_ITEMS', 'UNCERTAIN'),
                  physical_item_count=_INT, confidence=_INT, note=_STR,
                  components=_array(_object(label=_STR, role=_enum(*PART_ROLES), quantity=_INT, photos=_array(_INT)))),
    facts=_object(object_type=_STR, materials=_array(_STR), materials_confidence=_INT, material_evidence=_STR,
                  tested_status=_enum('Untested', 'Tested working', 'Tested not working', 'Not applicable'),
                  completeness=_enum('Unknown', 'Complete', 'Incomplete'), brand=_STR, origin=_STR,
                  marking_present=_BOOL, brand_evidence=_STR, confidence=_INT,
                  markings=_array(_object(photo=_INT, literal=_STR, language=_STR, kind=_STR)),
                  symbols=_array(_object(photo=_INT, description=_STR))),
    physical=_object(scale={'anyOf': [_SCALE, _NULL]}, dimension_readings=_array(_RULER)),
    summary=_STR,
)}}


VISUAL_PROMPT = """Extract visible seller-photo evidence for an eBay.com draft. Return compact JSON only.
Keep every original photo number. Use EVIDENCE_ONLY for an external scale, ruler, tape, caliper or packing frame.
Use scene SCALE for an external weighing platform or its reading, and RULER for an external graduated length tool.
Check the edges for cropped tools beside the item. A display alone is not a scale. A measuring tool being sold can be EBAY_PRODUCT.
Use EBAY_EVIDENCE for useful details, marks, defects and barcodes, and NEEDS_REVIEW for uncertain roles.
Use FULL_SET only when all offered parts are visible together.
For a whole item use FRONT_PRODUCT when its identifying face is visible and REAR_PRODUCT when the viewer sees its back.
If the visual evidence does not distinguish the sides, use GENERAL_PRODUCT. Do not guess based on photo order.
Inventory each physical component once across views. Separate PRODUCT items from their PACKAGING, LABEL, COMPONENT and
ACCESSORY. A separate spare is a PRODUCT. Use UNKNOWN for an ambiguous part, and UNCERTAIN with zero count if unclear.
Give a concise English object type and up to five named distinguishing features. Keep each basis to one short sentence.
Show visible connectors, latches, mounting surfaces and battery or charging labels. Distinguish standalone equipment
from attached parts only when supported. Record visible defects. Packaging does not prove new condition.
Transcribe up to six visible marks in order and in the original script. Use [?] for unreadable characters.
Keep conflicting readings in the short Ukrainian summary. Describe up to six symbols without attributing them.
Use broad visually supported materials. Leave unsupported function, maker, model, age, origin, authenticity,
completeness and hidden battery chemistry unknown. Never use a decorative mark as maker evidence. Default to Untested
or Not applicable. Record each readable scale or ruler reading independently. Use literal scale digits in g or kg and readable
signed ruler endpoints in cm only. Leave unreadable axes out even when other measurements are present.
Omit unknown observation rows. Do not estimate physical readings, research, price or assign a category."""

# This version deliberately has a different request digest. Sealed P109 requests keep VISUAL_PROMPT.
EVIDENCE_FIRST_VISUAL_PROMPT = VISUAL_PROMPT + """
Before committing to an object type, compare the closest plausible alternative using evidence
from another view. Check openings and closures, mounting and mating surfaces, and the
arrangement of seams, cuffs and openings. Shape, decoration or colour alone cannot
resolve purpose. If the useful views cannot separate plausible types, leave the exact
type unresolved. Use named feature observations with the photo numbers and briefly
describe the ambiguity in the Ukrainian summary. Keep visible label text literal."""


VISUAL_TEXT = deepcopy(LEGACY_VISUAL_TEXT)
_photo_properties = VISUAL_TEXT['format']['schema']['properties']
_photo_properties['photos']['maxItems'] = 32
_photo_properties['photos']['items']['properties']['scene'] = _enum(*sorted(SCENE_TYPES))
_photo_properties['observations']['maxItems'] = 24
_photo_properties['facts']['properties']['markings']['maxItems'] = 6
_photo_properties['facts']['properties']['symbols']['maxItems'] = 6

# The schema shares unbounded text nodes. Constrain their lengths in the new contract only.
_photo_properties['summary']['pattern'] = r'^[^\r\n\t]{0,240}$'

def visual_response_issue(response):
    """Return a safe diagnostic code without retaining provider text."""
    if not isinstance(response, dict):
        return 'invalid_response'
    status = response.get('status')
    if status not in (None, 'completed'):
        details = response.get('incomplete_details')
        reason = details.get('reason') if isinstance(details, dict) else None
        if status == 'incomplete' and reason in ('max_output_tokens', 'content_filter'):
            return f'incomplete_{reason}'
        return 'response_not_complete'
    output = response.get('output')
    if isinstance(output, list) and any(
        isinstance(part, dict) and part.get('type') == 'refusal'
        for item in output if isinstance(item, dict) and isinstance(item.get('content'), list)
        for part in item['content']
    ):
        return 'refused'
    return ''


def recover_visual_analysis(response, photo_count):
    """Recover only a complete, leading photo inventory from a truncated reply."""
    if visual_response_issue(response) != 'incomplete_max_output_tokens' or type(photo_count) is not int or not 1 <= photo_count <= 32:
        return ''
    output = response.get('output')
    if not isinstance(output, list):
        return ''
    parts = [part for item in output if isinstance(item, dict) and item.get('type') == 'message'
             and isinstance(item.get('content'), list) for part in item['content'] if isinstance(part, dict)]
    if len(parts) != 1 or parts[0].get('type') != 'output_text':
        return ''
    text = parts[0].get('text')
    if not isinstance(text, str) or len(text) > 65536:
        return ''
    first = re.match(r'\s*\{\s*"photos"\s*:\s*', text)
    if not first:
        return ''

    def reject_duplicates(items):
        if len(dict(items)) != len(items):
            raise ValueError('Duplicate key in photo inventory')
        return dict(items)

    try:
        photos, end = json.JSONDecoder(object_pairs_hook=reject_duplicates).raw_decode(text, first.end())
    except (ValueError, RecursionError):
        return ''
    if (not isinstance(photos, list) or len(photos) != photo_count
            or not re.match(r'\s*,\s*"observations"\s*:\s*\[', text[end:])
            or any(not isinstance(photo, dict) or set(photo) != {'photo', 'role', 'scene', 'confidence'}
                   or type(photo['photo']) is not int or photo['role'] not in PHOTO_ROLES
                   or not isinstance(photo['scene'], str) or photo['scene'] not in SCENE_TYPES
                   or type(photo['confidence']) is not int
                   or not 0 <= photo['confidence'] <= 100 for photo in photos)
            or {photo['photo'] for photo in photos} != set(range(1, photo_count + 1))):
        return ''
    blocks = _visual_blocks({'photos': photos, 'observations': []}, photo_count)
    blocks['VISUAL_PARTIAL_JSON'] = {'reason': 'max_output_tokens'}
    return '\n'.join(f'{key}: {json.dumps(value, separators=(",", ":"))}'
                     for key, value in blocks.items() if isinstance(value, dict))


def _whole_object(text):
    text = text.strip()
    if text.startswith('```') and text.endswith('```'):
        text = re.sub(r'^```(?:json)?\s*', '', text[:-3], flags=re.I).strip()
    if not text.startswith('{'):
        return {}
    try:
        value = json.loads(text)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def machine_object(text, name):
    """Decode a tagged block or an object whose exact key names that block."""
    text = str(text or '')
    root = _whole_object(text)
    if isinstance(root.get(name), dict):
        return root[name]
    for match in re.finditer(r'(?<!\w)' + re.escape(name) + r'(?!\w)', text, re.I):
        raw = text[match.end():].lstrip(' \t\r\n:*_=\"')
        raw = re.sub(r'^```(?:json)?\s*', '', raw, flags=re.I)
        try:
            value, _ = json.JSONDecoder().raw_decode(raw)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    return {}


def normalize_visual_analysis(text, photo_count):
    """Keep the checkpoint protocol used by the editor, research and draft stages."""
    report = _whole_object(text)
    if 'photos' not in report and 'observations' not in report:
        if 'PHOTO_ROLES_JSON' not in report:
            return text  # Legacy tagged text.
        blocks = {name: report.get(name) for name in (
            'PHOTO_ROLES_JSON', 'PHOTO_SCENES_JSON', 'PRODUCT_OBSERVATIONS_JSON',
            'SCOPE_JSON', 'AUTO_FACTS_JSON', 'PHYSICAL_READINGS_JSON',
        )}
    else:
        blocks = _visual_blocks(report, photo_count)
    lines = [f'{name}: {json.dumps(value, ensure_ascii=False, separators=(",", ":"))}'
             for name, value in blocks.items() if isinstance(value, dict)]
    summary = report.get('summary')
    if isinstance(summary, str):
        lines.append(summary)
    return '\n'.join(lines)


def _visual_blocks(report, photo_count):
    photos = report.get('photos')
    observations = report.get('observations')
    if not isinstance(photos, list) or not isinstance(observations, list) or len(photos) != photo_count:
        raise ValueError('Visual response has an invalid photo list or observation list')
    roles, scenes = {}, {}
    for photo in photos:
        number = photo.get('photo') if isinstance(photo, dict) else None
        if type(number) is not int or not 1 <= number <= photo_count or number in roles:
            raise ValueError('Visual response has an invalid or duplicate photo number')
        roles[number] = photo.get('role')
        scenes[number] = [photo.get('scene'), photo.get('confidence')]
    return {
        'PHOTO_ROLES_JSON': {'roles': roles},
        'PHOTO_SCENES_JSON': scenes,
        'PRODUCT_OBSERVATIONS_JSON': {'fields': observations},
        'SCOPE_JSON': report.get('scope'),
        'AUTO_FACTS_JSON': report.get('facts'),
        'PHYSICAL_READINGS_JSON': report.get('physical'),
    }
