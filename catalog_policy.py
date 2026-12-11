"""Read-only eBay taxonomy rules shared across product directions."""

from dataclasses import dataclass
import re
import unicodedata


LEGACY_MARKETPLACE = 'EBAY_US'

# A sales condition describes the item's state. Category names such as
# "Sewing Machine Parts" and "Watch Repair Kits" describe the item itself.
PARTS_CONDITION_CLAIM = re.compile(
    r'\b(?:for\s+parts(?:\s*(?:[/&]|or\b|and\b)\s*(?:repair|restoration|not working))?'
    r'|for\s+(?:repair|restoration)(?=\s*(?:[,.;:)/-]|$)|\s+(?:only|or|and)\b)'
    r'|(?:needs?|requires?)\s+(?:repair|restoration)'
    r'|(?:parts?|repair)\s+only'
    r'|parts?\s*(?:[/&]|or\b|and\b)\s*repair'
    r'|repair\s*(?:[/&]|or\b|and\b)\s*parts?)\b',
    re.IGNORECASE,
)

# A leaf can have the same name under unrelated branches. These object families
# need positive context in the ancestors, even when the wording of the leaf matches.
DEVELOPMENT_BOARD = r'(?:microcontroller(?: development)?|embedded development) boards?|development boards?'
GAME_CONSOLE = r'(?:handheld (?:video )?game|portable (?:video )?game|handheld|(?:video )?game|gaming) consoles?'
SINGLE_BOARD_COMPUTER = r'single board computers?'
GAME_CONTROLLER = r'(?:video )?game controllers?|gamepads?'
DIGITAL_CAMERA = r'(?:dslr|digital(?: slr| single lens reflex)?) cameras?(?: bod(?:y|ies))?'
TABLE_LAMP = r'(?:electric )?(?:table|desk|reading) lamps?'
CHAIR = r'(?:(?:side|dining|accent) )?chairs?'
CALCULATOR = r'(?:(?:graphing|scientific|financial|desktop) )?calculators?'
SITAR = r'sitars?'
FLATWARE = r'(?:(?:table|dinner|tea|dessert|soup) )?(?:spoons?|forks?)'
FURNISHING_MIRROR = r'(?:dressing table|tabletop|table top|wall|floor|vanity|decorative) mirrors?'
CANDLE_FIXTURE = r'(?:(?:pair|set) of )?(?:candelabr(?:a|um)|candle holders?|candlesticks?)'
BELT_BUCKLE = r'(?:decorative |antique )?belt buckles?'
PYROGRAPHY = r'(?:wood burning|pyrography) (?:pens?|tools?|kits?)'
SEWING_ACCESSORY = r'(?:sewing (?:tools? )?(?:trays?|box(?:es)?|kits?)|(?:trays?|box(?:es)?) for sewing tools?)'
ART_BRUSH_ACCESSORY = r'(?:paint(?:ing)? )?(?:brush washers?|brush rinse cups?)'
LAB_FLASK = r'(?:laboratory|lab|erlenmeyer|volumetric|round bottom|distillation|reaction|filtering) flasks?'
FLASK = r'(?:[a-z0-9]+ ){0,3}(?:flasks?|canteens?)'
CONTEXTUAL_LEAVES = (
    (r'(?:(?:digital|analog|analogue|handheld|bench) ){0,2}(?:multimeters?|multi meters?|volt ohm meters?)',
     r'(?:test equipment )?(?:multimeters?|multi meters?|volt ohm meters?)',
     r'test meters and detectors|test measurement and inspection|electrical test equipment'),
    (r'(?:(?:digital|analog|analogue|handheld|bench) ){0,2}oscilloscopes?',
     r'(?:test equipment )?oscilloscopes?',
     r'test meters and detectors|test measurement and inspection|signal sources and conditioning'),
    (r'(?:(?:desktop|desk|office|manual|electric|handheld|heavy duty) ){0,2}(?:staplers?|stapling machines?)',
     r'staplers?|staplers and staples|stapling machines?',
     r'office supplies|office equipment|desktop organizers and accessories'),
)
PURPOSE_BRANCHES = (
    (DEVELOPMENT_BOARD,
     r'electronic components and semiconductors|semiconductors and actives|electrical equipment and supplies'),
    (GAME_CONSOLE, r'video games and consoles|video games'),
    (GAME_CONTROLLER, r'video games and consoles|video game accessories'),
    (SINGLE_BOARD_COMPUTER,
     r'computers tablets (?:and )?networking|electronic components and semiconductors|electrical equipment and supplies'),
    (r'usb(?: c)? (?:charging |data )?cables?|ethernet cables?|network switch(?:es)?',
     r'computers tablets (?:and )?networking|computer (?:cables|accessories)|networking|'
     r'consumer electronics|cell phones (?:and )?accessories|mobile phone (?:cables|accessories)'),
    (r'(?:engine |automotive )?oil filters?|cabin air filters?|spark plugs?|(?:vehicle )?brake pads?',
     r'ebay motors|motors|(?:car|truck|automotive|vehicle|motorcycle) (?:parts|accessories)'),
    (r'(?:running|hiking|basketball) shoes?|hiking boots?|t shirts?',
     r'clothing shoes (?:and )?accessories|(?:men s|women s|mens|womens|unisex|kids) (?:shoes|clothing)|'
     r'athletic (?:shoes|footwear)|fan apparel'),
    (rf'film cameras?|{DIGITAL_CAMERA}|camera lens(?:es)?|lens caps?|photographic enlargers?',
     r'cameras (?:and )?photo|cameras|darkroom|camera accessories|lenses (?:and )?filters'),
    (r'(?:wireless |computer )?mouse',
     r'computers tablets (?:and )?networking|computer (?:peripherals|accessories)|keyboards mice (?:and )?pointers'),
    (TABLE_LAMP, r'lamps lighting|lighting|lamps and lighting|home and garden'),
    (FURNISHING_MIRROR, r'home and garden|home decor|furniture|antiques'),
    (CANDLE_FIXTURE, r'home and garden|home decor|candles (?:and )?holders|decorative collectibles|antiques'),
    (BELT_BUCKLE, r'clothing shoes (?:and )?accessories|accessories|vintage accessories|western americana'),
    (SEWING_ACCESSORY, r'sewing|crafts|sewing (?:and )?crafts|sewing (?:tools|supplies|accessories)'),
    (ART_BRUSH_ACCESSORY, r'art supplies|painting supplies|painting|crafts'),
    (PYROGRAPHY, r'crafts|woodworking|woodworking tools'),
    (LAB_FLASK, r'lab(?:oratory)? (?:equipment|supplies|glassware)|healthcare lab (?:and )?dental'),
    (FLASK, r'collectibles|bottles (?:and )?insulators|kitchen dining (?:and )?bar|'
            r'barware|outdoor recreation|camping (?:and )?hiking|antiques'),
    (CHAIR, r'furniture|home and garden'),
    (CALCULATOR, r'office|office equipment|office supplies|business and industrial'),
    (SITAR, r'musical instruments and gear|string instruments|folk and world'),
    (FLATWARE, r'flatware knives and cutlery|flatware silverware|flatware and silverware|'
               r'flatware and cutlery|kitchen dining (?:and )?bar'),
    (r'wall clocks?|lamp shades?|coffee grinders?|serving trays?|serving bowls?',
     r'home (?:and )?garden|clocks|lighting|small appliances|serveware|pottery (?:and )?glass'),
    (r'pocket watches?|watch repair kits?',
     r'jewelry (?:and )?watches|watches|watch accessories|watch parts'),
    (r'bench vise(?:s)?|cordless drills?|torque wrench(?:es)?',
     r'home (?:and )?garden|tools|power tools|hand tools|ebay motors|automotive tools'),
    (r'(?:dog|cat|pet) collars?',
     r'pet supplies|(?:dog|cat) supplies|(?:dog|cat) collars (?:and )?leashes'),
)


def _purpose_words(text):
    return ' '.join(re.findall(r'[a-z0-9]+', catalog_key(text).replace('&', ' and ')))


def category_purpose_supported(primary, segments):
    """Validate the known item's intended use against the ancestor context."""
    words = _purpose_words(primary)
    ancestors = [_purpose_words(segment) for segment in segments]
    contextual_purposes = ((objects, branches) for objects, _, branches in CONTEXTUAL_LEAVES)
    for objects, branches in (*PURPOSE_BRANCHES, *contextual_purposes):
        if re.fullmatch(objects, words):
            return any(re.fullmatch(branches, ancestor) for ancestor in ancestors)
    return True


def compatible_category_leaf(primary, leaf, *, ancestors=()):
    names = (
        (DEVELOPMENT_BOARD, r'development kits and boards|development boards'),
        (GAME_CONSOLE, r'video game consoles|game consoles'),
        (GAME_CONTROLLER, r'(?:video game )?controllers(?: and attachments)?|gamepads'),
        (SINGLE_BOARD_COMPUTER, r'single board computers(?: and microcontrollers)?'),
        (DIGITAL_CAMERA, r'digital cameras?'),
        (TABLE_LAMP, r'lamps?|table lamps?'),
        (FURNISHING_MIRROR, r'mirrors?|decorative mirrors?|vanity mirrors?'),
        (CANDLE_FIXTURE, r'candle holders?|candle sticks (?:and )?holders|candlesticks?|candelabr(?:a|um)|'
                         r'candlesticks (?:and )?candelabra'),
        (BELT_BUCKLE, r'belt buckles?'),
        (SEWING_ACCESSORY, r'sewing (?:boxes|baskets|tools|accessories|storage)|sewing boxes (?:and )?baskets'),
        (ART_BRUSH_ACCESSORY, r'brush washers?|brush washers? (?:and )?holders'),
        (PYROGRAPHY, r'wood burning|wood burning tools|pyrography tools'),
        (FLASK, r'(?:lab(?:oratory)? )?flasks?|bottles (?:and )?flasks|canteens?'),
        (CHAIR, r'chairs?|chairs and stools'),
        (CALCULATOR, r'calculators?'),
        (SITAR, r'sitars?'),
        (FLATWARE, r'single flatware pieces'),
        (r'(?:wireless |computer )?mouse', r'mice (?:and )?trackballs|mice trackballs (?:and )?touchpads'),
        (r'usb(?: c)? (?:(?:charging|data) )?cables?', r'(?:usb )?cables (?:and )?adapters'),
    )
    primary, leaf = _purpose_words(primary), _purpose_words(leaf)
    return any(re.fullmatch(types, primary) and re.fullmatch(aliases, leaf) for types, aliases in names) or any(
        re.fullmatch(types, primary) and re.fullmatch(aliases, leaf)
        and any(re.fullmatch(branches, _purpose_words(parent)) for parent in ancestors)
        for types, aliases, branches in CONTEXTUAL_LEAVES)


def p115_category_type(text):
    """Strip a leading count descriptor while retaining the object and its modifiers."""
    return re.sub(r'^(?:(?:a|one) )?(?:pair|set|lot|pack|bundle|group) of '
                  r'|^\d{1,3}\s+(?=\D)', '', text.strip(), flags=re.I)


def p115_category_candidate(product, candidates, facts=()):
    """Require object correspondence, then use taxonomy context to resolve overlap."""
    def terms(text):
        return [word[:-1] if len(word) > 3 and word.endswith('s') and not word.endswith(('ss', 'us', 'is'))
                else word for word in _purpose_words(text).split() if word not in ('and', 'of', 'the')]

    product = p115_category_type(product)
    product_terms = terms(product)
    context = {word for fact in facts if isinstance(fact, str) for word in terms(fact)} - set(product_terms)
    matches = []
    for row in candidates:
        leaf = row.get('name')
        identifier = str(row.get('id', ''))
        if not isinstance(leaf, str) or not re.fullmatch(r'[1-9][0-9]{0,11}', identifier):
            continue
        parents = [parent for parent in row.get('ancestors', []) if isinstance(parent, str)]
        if not product_terms or not category_purpose_supported(product, parents):
            continue
        leaf_terms = terms(leaf)
        family = {word for parent in parents for word in terms(parent)}
        if leaf_terms == product_terms or (parents and compatible_category_leaf(product, leaf, ancestors=parents)):
            rank = 3
        elif (parents and len(product_terms) >= 2 and product_terms[-1] in leaf_terms
              and set(product_terms) <= set(leaf_terms) | family
              and set(leaf_terms) <= set(product_terms) | context):
            rank = 2
        else:
            continue
        matches.append(((rank, min(3, len(context & (family | set(leaf_terms))))), identifier))
    if not matches:
        return None
    best = max(score for score, _ in matches)
    ids = {identifier for score, identifier in matches if score == best}
    return next(iter(ids)) if len(ids) == 1 else None


class CategoryAmbiguityError(RuntimeError):
    """More than one distinct category path fits the available item facts."""


class CategoryReviewFailure(RuntimeError):
    def __init__(self, reason, message, *, http_status=None, rejected=()):
        super().__init__(message)
        self.reason = reason
        self.http_status = http_status
        self.rejected = rejected


def marketplace_code(value):
    if not isinstance(value, str) or not re.fullmatch(r'EBAY_[A-Z0-9]{2,16}(?:_[A-Z0-9]{2,16})?', value):
        raise ValueError('Invalid eBay marketplace ID')
    return value


@dataclass(frozen=True)
class TaxonomyTree:
    marketplace_id: str
    tree_id: str
    version: str | None

    @classmethod
    def from_response(cls, marketplace_id, payload):
        marketplace_code(marketplace_id)
        tree_id = str(payload.get('categoryTreeId', '')) if isinstance(payload, dict) else ''
        if not re.fullmatch(r'[0-9]+', tree_id):
            raise ValueError('eBay did not return a valid categoryTreeId')
        version = payload.get('categoryTreeVersion')
        return cls(marketplace_id, tree_id, str(version) if version not in (None, '') else None)


def catalog_key(value):
    return ' '.join(unicodedata.normalize('NFC', str(value)).casefold().split())


def object_words(text):
    """Compare object nouns across scripts without dropping accessory qualifiers."""
    noise = {'the', 'vintage', 'antique', 'used', 'collectible', 'collectibles'}
    words = []
    for word in re.findall(r'[^\W_]+', catalog_key(text)):
        if word in noise:
            continue
        if word.isascii():
            if word.endswith('ies'):
                word = word[:-3] + 'y'
            elif re.search(r'(?:ch|sh|ss|x|lens)es$', word):
                word = word[:-2]
            elif word.endswith('s') and not word.endswith(('ss', 'us', 'is', 'lens')):
                word = word[:-1]
        words.append(word)
    return words


def selectable_aspects(aspects, metadata):
    """Retain explicit values that are valid in this category and aspect context."""
    definitions = {
        catalog_key(row['localizedAspectName']): row
        for row in metadata
        if isinstance(row, dict) and row.get('localizedAspectName')
        and isinstance(row.get('aspectConstraint'), dict)
        and row['aspectConstraint'].get('aspectMode') == 'SELECTION_ONLY'
    }
    if not definitions:
        return dict(aspects)
    options = {}
    for key, definition in definitions.items():
        choices = definition.get('aspectValues')
        options[key] = {
            catalog_key(choice['localizedValue']): choice
            for choice in (choices if isinstance(choices, list) else [])
            if isinstance(choice, dict) and isinstance(choice.get('localizedValue'), str)
            and choice['localizedValue'].strip()
        }

    valid = {}
    for name, raw in aspects.items():
        key = catalog_key(name)
        allowed = options.get(key)
        if allowed is None:
            valid[name] = raw
            continue
        original = definitions[key]['localizedAspectName']
        chosen = valid.get(original, [])
        for value in raw if isinstance(raw, list) else [raw]:
            option = allowed.get(catalog_key(value))
            if option and option['localizedValue'] not in chosen:
                chosen.append(option['localizedValue'])
        if chosen:
            valid[original] = chosen

    while True:
        facts = {}
        for name, values in valid.items():
            raw = values if isinstance(values, list) else [values]
            facts.setdefault(catalog_key(name), set()).update(
                catalog_key(value) for value in raw if isinstance(value, (str, int, float))
            )
        filtered = {}
        for name, values in valid.items():
            allowed = options.get(catalog_key(name))
            if allowed is None:
                filtered[name] = values
                continue
            supported = [
                value for value in values
                if _dependencies_met(allowed[catalog_key(value)].get('valueConstraints'), facts)
            ]
            if supported:
                filtered[name] = supported
        if filtered == valid:
            return valid
        valid = filtered


def _dependencies_met(constraints, facts):
    if constraints is None:
        return True
    if not isinstance(constraints, list):
        return False
    for rule in constraints:
        if not isinstance(rule, dict) or not isinstance(rule.get('applicableForLocalizedAspectName'), str):
            return False
        allowed = rule.get('applicableForLocalizedAspectValues')
        if not isinstance(allowed, list) or not all(isinstance(value, str) for value in allowed):
            return False
        current = facts.get(catalog_key(rule['applicableForLocalizedAspectName']), set())
        if not current.intersection(catalog_key(value) for value in allowed):
            return False
    return True
