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

# Leading descriptive adjectives may be peeled from a type. Functional
# qualifiers, scope, negatives, quantities and construction variants stay.
DESCRIPTIVE_PREFIXES = frozenset({
    'decorative', 'ornamental', 'vintage', 'antique', 'colorful', 'colourful',
    'декоративний', 'декоративна', 'декоративне', 'вінтажний', 'вінтажна',
    'dekorativ', 'dekorative', 'dekorativer', 'dekoratives',
})
SEMANTIC_RULES = 'p11815-descriptive-prefix-v1'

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
    return parse_name(name).concept


def search_names(name):
    code = concept_id(name)
    if not code:
        return ()
    concept = CONCEPTS[code]
    return tuple(dict.fromkeys(candidate for candidate in (concept.preferred, concept.ukrainian)
                               if candidate and normalize(candidate) != normalize(name)))


@dataclass(frozen=True)
class ProductName:
    base_type: str
    concept: str | None
    subtype_of: str | None
    descriptive_prefixes: tuple[str, ...]
    brand: str
    models: frozenset[str]


def parse_name(value, *, brand=None, model=None):
    """Separate verified identity fields from a controlled product type phrase."""
    text = normalize(value)
    tokens = text.split()
    explicit_brand = normalize(brand)
    explicit_model = normalize(model)
    if explicit_brand and text.startswith(explicit_brand + ' '):
        tokens = tokens[len(explicit_brand.split()):]
    if explicit_model:
        # Remove only a separately supplied model, anchored at either end.
        parts = ' '.join(tokens)
        if parts.startswith(explicit_model + ' '):
            tokens = tokens[len(explicit_model.split()):]
        elif parts.endswith(' ' + explicit_model):
            tokens = tokens[:-len(explicit_model.split())]
    descriptive = []
    while len(tokens) > 1 and tokens[0] in DESCRIPTIVE_PREFIXES:
        descriptive.append(tokens.pop(0))
    base = ' '.join(tokens)
    concept = _ALIASES.get(base) or _ALIASES.get(text)
    if concept:
        base = normalize(CONCEPTS[concept].preferred)
    models = (frozenset({model_key(model)}) if explicit_model
              else frozenset(model_key(code) for code in MODEL_PATTERN.findall(text)))
    parent = (CONCEPTS[concept].parent or None) if concept else None
    return ProductName(base, concept, parent, tuple(descriptive), explicit_brand, models)


def compare(left, right, *, left_model=None, right_model=None, left_brand=None, right_brand=None):
    """Describe type agreement while preserving evidence of identity conflicts."""
    a = parse_name(left, brand=left_brand, model=left_model)
    b = parse_name(right, brand=right_brand, model=right_model)
    if not a.base_type or not b.base_type:
        return 'UNKNOWN'
    if a.models and b.models and a.models != b.models:
        return 'MODEL_CONFLICT'
    if a.brand and b.brand and a.brand != b.brand:
        return 'BRAND_CONFLICT'
    if normalize(left) == normalize(right):
        return 'EXACT'
    if a.concept and b.concept:
        if a.concept == b.concept:
            return 'EQUIVALENT'
        if a.concept == b.subtype_of or b.concept == a.subtype_of:
            return 'BROADER_OR_NARROWER'
        if a.subtype_of and a.subtype_of == b.subtype_of:
            return 'RELATED_CATEGORY'
        return 'DISTINCT'
    if a.base_type == b.base_type:
        return 'EQUIVALENT'
    # An unregistered, shared head noun is insufficient to collapse types.
    return 'UNKNOWN'


def score(value, references):
    outcomes = [(compare(value, reference), reference) for reference in references]
    return next(((relation, reference) for relation, reference in outcomes
                 if relation in {'EXACT', 'EQUIVALENT'}), ('UNVERIFIED', None))


def same_sale_identity(subject, comparable):
    relation = compare(subject.get('type'), comparable.get('type'),
                       left_model=subject.get('model'), right_model=comparable.get('model'),
                       left_brand=subject.get('brand'), right_brand=comparable.get('brand'))
    if relation in {'MODEL_CONFLICT', 'BRAND_CONFLICT', 'RELATED_CATEGORY', 'DISTINCT', 'BROADER_OR_NARROWER'}:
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
