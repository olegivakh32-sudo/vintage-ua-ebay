"""Precision-first product vocabulary. Unknown relationships require review."""

from dataclasses import dataclass
import re
import unicodedata


@dataclass(frozen=True)
class Concept:
    preferred: str
    aliases: tuple[str, ...]
    ukrainian: str = ''
    parent: str = ''


# Preserve class boundaries. A shared parent is useful for discovery only.
CONCEPTS = {
    'clock': Concept('clock', ('годинник',)),
    'floor_clock': Concept('longcase clock', ('tall-case clock', 'tallcase clock', 'tall clock',
                                            'grandfather clock',
                                            'Standuhr', 'horloge de parquet'), 'підлоговий годинник', 'clock'),
    'wall_clock': Concept('wall clock', ('horloge murale', 'Wanduhr'), 'настінний годинник', 'clock'),
    'console': Concept('game console', ('video game console',), 'ігрова консоль'),
    'portable_console': Concept('handheld game console', ('handheld gaming console', 'portable game console',
                                                         'console portable'), 'портативна ігрова консоль', 'console'),
    'home_console': Concept('home game console', ('home video game console',), 'стаціонарна ігрова консоль', 'console'),
    'camera': Concept('camera', ('photo camera', 'appareil photo'), 'фотоапарат'),
    'digital_slr': Concept('digital SLR camera', ('DSLR', 'DSLR camera', 'digital SLR camera body',
                                                'DSLR body', 'reflex numérique'), 'цифровий дзеркальний фотоапарат', 'camera'),
    'mirrorless': Concept('mirrorless camera', ('mirrorless digital camera',), 'бездзеркальний фотоапарат', 'camera'),
    'jar': Concept('jar', ('decorative ceramic jar', 'ceramic jar', 'storage jar'), 'банка'),
    'inkwell': Concept('inkwell', ('ink well', 'encrier', 'Tintenfass'), 'чорнильниця'),
    'hurdy_gurdy': Concept('hurdy-gurdy', ('vielle à roue', 'Drehleier'), 'колісна ліра'),
    'sofa': Concept('sofa', ('couch', 'settee', 'canapé'), 'диван'),
    'sofa_bed': Concept('sofa bed', ('sleeper sofa', 'canapé-lit'), 'диван-ліжко', 'sofa'),
    'screwdriver': Concept('screwdriver', ('tournevis', 'Schraubendreher'), 'викрутка'),
    'phillips': Concept('Phillips screwdriver', ('Phillips head screwdriver',), 'хрестова викрутка Phillips', 'screwdriver'),
    'pozidriv': Concept('Pozidriv screwdriver', ('PZ screwdriver',), 'викрутка Pozidriv', 'screwdriver'),
    'record_player': Concept('record player', ('vinyl turntable', 'plattenspieler', 'platine vinyle'), 'програвач платівок'),
    'reel_to_reel': Concept('reel-to-reel tape recorder', ('open-reel tape recorder', 'Tonbandgerät mit offenen Spulen'),
                           'котушковий магнітофон'),
    'kettle': Concept('kettle', ('tea kettle', 'bouilloire', 'Wasserkessel'), 'чайник для кип’ятіння'),
    'teapot': Concept('teapot', ('tea pot', 'théière', 'Teekanne'), 'заварювальний чайник'),
}

MODEL_PATTERN = re.compile(r'(?<!\w)[a-z]{2,}[ -]?\d{2,}[a-z0-9]*(?!\w)')


def normalize(name):
    if not isinstance(name, str):
        return ''
    value = unicodedata.normalize('NFKC', name).casefold().replace('’', '').replace("'", '')
    return ' '.join(re.findall(r'[^\W_]+', value, flags=re.UNICODE))


def model_key(model):
    return ''.join(normalize(model).split())


_ALIASES = {}
for code, concept in CONCEPTS.items():
    for alias in filter(None, (concept.preferred, *concept.aliases, concept.ukrainian)):
        key = normalize(alias)
        if _ALIASES.setdefault(key, code) != code:
            raise ValueError(f'Ambiguous semantic alias: {alias}')


def concept_id(name):
    return _ALIASES.get(normalize(name))


def search_names(name):
    code = concept_id(name)
    if not code:
        return ()
    concept = CONCEPTS[code]
    return tuple(dict.fromkeys(candidate for candidate in (concept.preferred, concept.ukrainian)
                               if candidate and normalize(candidate) != normalize(name)))


def compare(left, right, *, left_model=None, right_model=None):
    """Describe a relationship and preserve product-model conflicts independently of type."""
    a, b = normalize(left), normalize(right)
    if not a or not b:
        return 'UNKNOWN'
    a_models = {model_key(left_model)} if left_model else {model_key(x) for x in MODEL_PATTERN.findall(a)}
    b_models = {model_key(right_model)} if right_model else {model_key(x) for x in MODEL_PATTERN.findall(b)}
    if a_models and b_models and a_models != b_models:
        return 'MODEL_CONFLICT'
    a_code, b_code = _ALIASES.get(a), _ALIASES.get(b)
    if a == b:
        return 'EXACT'
    if a_code and b_code:
        if a_code == b_code:
            return 'EQUIVALENT'
        a_parent, b_parent = CONCEPTS[a_code].parent, CONCEPTS[b_code].parent
        if a_code == b_parent or b_code == a_parent:
            return 'BROADER_OR_NARROWER'
        if a_parent and a_parent == b_parent:
            return 'RELATED_CATEGORY'
        return 'DISTINCT'
    return 'UNKNOWN'


def score(value, references):
    outcomes = [(compare(value, reference), reference) for reference in references]
    return next(((relation, reference) for relation, reference in outcomes
                 if relation in {'EXACT', 'EQUIVALENT'}), ('UNVERIFIED', None))


def same_sale_identity(subject, comparable):
    relation = compare(subject.get('type'), comparable.get('type'),
                       left_model=subject.get('model'), right_model=comparable.get('model'))
    if relation in {'MODEL_CONFLICT', 'RELATED_CATEGORY', 'DISTINCT', 'BROADER_OR_NARROWER'}:
        return False
    left = subject.get('identity') or ''
    right = comparable.get('identity') or ''
    if isinstance(left, str) and isinstance(right, str) and left and left.strip().casefold() == right.strip().casefold():
        return True
    brand = normalize(subject.get('brand'))
    model = model_key(subject.get('model'))
    return (relation in {'EXACT', 'EQUIVALENT'} and bool(brand and model)
            and brand == normalize(comparable.get('brand')) and model == model_key(comparable.get('model'))
            and comparable.get('variant_verified') is True)
