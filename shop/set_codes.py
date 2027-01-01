"""Stable component codes. Keep v1 compatible with migration 0015."""
import re
from collections import Counter


LEGACY_TYPES = (
    ("Mz", ("مدالزنجیر", "پلاکزنجیر", "زنجیرمدال", "زنجیرپلاک", "مدالوزنجیر", "پلاکوزنجیر", "زنجیروپلاک", "زنجیرومدال")),
    ("G", ("گوشواره",)), ("Ang", ("انگشتر",)), ("Dst", ("دستبند",)),
    ("Grd", ("گردنبند",)), ("Z", ("زنجیر",)), ("M", ("مدال", "پلاک")),
    ("B", ("بنگل",)), ("P", ("پابند",)),
)


def suffixes_v1(names):
    counts = Counter()
    for name in names:
        text = re.sub(r"[\W_ـ]+", "", name.translate(str.maketrans("يك", "یک")))
        suffix = next((code for code, terms in LEGACY_TYPES if any(term in text for term in terms)), "Part")
        counts[suffix] += 1
        yield suffix + (str(counts[suffix]) if counts[suffix] > 1 else "")


def normalized(name):
    return re.sub(r"[\W_ـ]+", "", name.casefold().translate(str.maketrans("يك", "یک")))


LATIN = str.maketrans(dict(zip(
    "اآبپتثجچحخدذرزژسشصضطظعغفقکگلمنوهی",
    "a a b p t s j ch h kh d z r z zh s sh s z t z a gh f gh k g l m n v h y".split(),
    strict=True,
)))


def component_suffixes(names, categories, *, reserved=()):
    """Prefer the most specific matching category, retaining familiar short codes."""
    prefixes = {normalized(name): prefix for name, prefix in categories if normalized(name)}
    for code, terms in LEGACY_TYPES:
        prefixes.update(dict.fromkeys(terms, code))
    terms = sorted(prefixes, key=len, reverse=True)
    used = {value.lower() for value in reserved}
    for name in names:
        text = normalized(name)
        term = next((term for term in terms if term in text), None)
        if term:
            stem = prefixes[term]
        else:
            letters = re.sub("[^a-z]", "", text.translate(LATIN))
            stem = letters[:4].capitalize() or "Part"
        # Leave room for a 16-character category, 10 digits and a repeat counter.
        stem = stem[:12]
        candidate = stem
        repeat = 1
        while candidate.lower() in used:
            repeat += 1
            candidate = f"{stem}{repeat}"
        used.add(candidate.lower())
        yield candidate
