"""Stable component codes. Keep v1 compatible with migration 0015."""
import re
from collections import Counter


def suffixes_v1(names):
    types = (
        ("Mz", ("مدالزنجیر", "پلاکزنجیر", "زنجیرمدال", "زنجیرپلاک", "مدالوزنجیر", "پلاکوزنجیر", "زنجیروپلاک", "زنجیرومدال")),
        ("G", ("گوشواره",)), ("Ang", ("انگشتر",)), ("Dst", ("دستبند",)),
        ("Grd", ("گردنبند",)), ("Z", ("زنجیر",)), ("M", ("مدال", "پلاک")),
        ("B", ("بنگل",)), ("P", ("پابند",)),
    )
    counts = Counter()
    for name in names:
        text = re.sub(r"[\W_ـ]+", "", name.translate(str.maketrans("يك", "یک")))
        suffix = next((code for code, terms in types if any(term in text for term in terms)), "Part")
        counts[suffix] += 1
        yield suffix + (str(counts[suffix]) if counts[suffix] > 1 else "")
