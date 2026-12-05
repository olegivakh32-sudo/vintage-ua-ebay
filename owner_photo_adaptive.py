"""Plan an owner-photo run against a hard USD cap before sending generation."""

from base64 import b64decode, b64encode
from decimal import Decimal
from io import BytesIO

from PIL import Image, ImageOps

from owner_photo_trial import OwnerPhotoBudget, PROFILES
from terra_live_plan import RATES, billable_input, cost


LIMIT = Decimal('0.93')
DERIVATIVE_EDGES = (2048, 1600)


def quote_plan(photo_tokens, cap=LIMIT):
    """Include the reserve for the worst permitted research request."""
    if type(photo_tokens) is not int or photo_tokens < 1 or not cap.is_finite() or not 0 < cap <= LIMIT:
        raise ValueError('INVALID_ADAPTIVE_BUDGET_INPUT')
    model, _, research_tokens, research_output, searches = PROFILES['research']
    research = cost(model, billable_input(research_tokens, research_output, searches), research_output, searches)
    model, _, _, photo_output, _ = PROFILES['photos']
    zero_input = cost(model, 0, photo_output, 0)
    photo_limit = max(0, int((cap - research - zero_input) * 1_000_000 / RATES[model][0]))
    photo = cost(model, photo_tokens, photo_output, 0)
    return {'photo_tokens': photo_tokens, 'photo_token_limit': photo_limit,
            'photos_max_usd': str(photo), 'research_max_usd': str(research),
            'maximum_usd': str(photo + research), 'cap_usd': str(cap),
            'fits': photo_tokens <= photo_limit and photo + research <= cap}


def resized_payload(payload, edge):
    """Keep the full frame and order, using bounded, high-quality copies only."""
    message, = payload['input']
    content = []
    changed = 0
    for part in message['content']:
        if part.get('type') != 'input_image':
            content.append(part)
            continue
        url = part['image_url']
        header, encoded = url.split(',', 1)
        if header not in {'data:image/jpeg;base64', 'data:image/png;base64', 'data:image/webp;base64'}:
            raise ValueError('UNSUPPORTED_PHOTO_ENCODING')
        with Image.open(BytesIO(b64decode(encoded, validate=True))) as original:
            if original.width * original.height > 64_000_000:
                raise ValueError('PHOTO_PIXEL_LIMIT')
            image = ImageOps.exif_transpose(original)
            longest = max(image.size)
            if longest <= edge or edge * 3 < longest * 2:
                content.append(part)
                continue
            image.thumbnail((edge, edge), Image.Resampling.LANCZOS)
            output = BytesIO()
            image.convert('RGB').save(output, format='JPEG', quality=94, subsampling=0)
        if len(output.getbuffer()) >= len(encoded) * 3 // 4:
            content.append(part)
            continue
        content.append(part | {'image_url': 'data:image/jpeg;base64,' + b64encode(output.getvalue()).decode('ascii')})
        changed += 1
    return payload | {'input': [message | {'content': content}]}, changed


class AdaptiveOwnerPhotoBudget(OwnerPhotoBudget):
    """Meter exact wire requests and consume the approval only when a plan fits."""

    total_cap = new_spend_limit = LIMIT

    def __init__(self, output, revision, archive, *, reserve_paid, taxonomy_token=None, full_frames_only=False, approved_cap=LIMIT):
        if not approved_cap.is_finite() or not 0 < approved_cap <= LIMIT:
            raise ValueError('INVALID_ADAPTIVE_BUDGET_CAP')
        self.total_cap = self.new_spend_limit = approved_cap
        self.steps = dict(PROFILES)
        self.full_frames_only = full_frames_only
        self.reserve_paid = reserve_paid
        self.approval_reserved = False
        super().__init__(output, revision, archive, taxonomy_token=taxonomy_token)

    def fit_input(self, step, payload, size, count):
        if step != 'photos':
            return super().fit_input(step, payload, size, count)
        if type(size) is not int or size < 1:
            return payload, size
        quote = quote_plan(size, self.cap)
        if quote['photo_token_limit'] < 1:
            return payload, size
        model, effort, _, output, searches = self.steps['photos']
        self.steps['photos'] = model, effort, quote['photo_token_limit'], output, searches
        selected, selected_size = payload, size
        mode, changed = 'FULL_FRAME', 0
        if not quote['fits'] and not self.full_frames_only:
            for edge in DERIVATIVE_EDGES:
                candidate, copies = resized_payload(payload, edge)
                if not copies:
                    continue
                counted = count(candidate)
                if type(counted) is int and counted > 0 and quote_plan(counted, self.cap)['fits']:
                    quote = quote_plan(counted, self.cap)
                    selected, selected_size, mode, changed = candidate, counted, 'RESIZED_FULL_FRAME', copies
                    break
        self.state['adaptive_plan'] = quote | {
            'mode': mode if quote['fits'] else 'REVIEW', 'resized_images': changed,
            'initial_photo_tokens': size, 'quality_target_percent': 90,
            'recognition_accuracy_verified': False,
        }
        self.save()
        return selected, selected_size

    def progress(self):
        decision = super().progress()
        if 'next' not in decision or self.approval_reserved:
            return decision
        plan = self.state.get('adaptive_plan') or {}
        if not plan.get('fits') or self.attempts:
            return {'stop': 'ADAPTIVE_PLAN_REQUIRED'}
        self.reserve_paid()
        self.approval_reserved = True
        return decision
