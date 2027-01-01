"""Presentation of jewelry sets without creating extra stock or sale lines."""
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal

from django.core.paginator import Paginator
from django.db.models import F, Max, Q, Sum
from django.db.models.functions import Coalesce

from .models import Piece


@dataclass
class SetCard:
    code: str
    members: list[Piece]

    @property
    def title(self):
        first = self.members[0]
        title = first.collection_name
        # Older registrations sometimes put the design name only on the parts.
        # Show a shared trailing description without rewriting stock or receipts.
        originals = [item for item in self.members if not item.part_request_key]
        if not first.set_revision_id and title == first.category.name and len(originals) >= 2:
            tails = [item.component_name.split()[1:] for item in originals]
            common = []
            for words in zip(*(reversed(tail) for tail in tails)):
                if len(set(words)) != 1:
                    break
                common.append(words[0])
            if common:
                return " ".join([title, *reversed(common)])
        return title

    @property
    def matching(self):
        return [item for item in self.members if getattr(item, "matches_filters", True)]

    @property
    def matched_weight(self):
        return sum((item.net_weight or 0 for item in self.matching), Decimal(0))

    @property
    def available(self):
        return [item for item in self.members if item.available]

    @property
    def weight(self):
        return sum((item.net_weight or 0 for item in self.members), Decimal(0))

    @property
    def remaining_weight(self):
        return sum((item.net_weight or 0 for item in self.available), Decimal(0))

    @property
    def locations(self):
        return list(dict.fromkeys(item.location for item in self.available if item.location_id))

    @property
    def cover(self):
        if self.members[0].set_photo:
            return self.members[0]
        return next((item for item in self.members if item.photo), None)


def collection_page(stock, params, totals, size=24):
    """Page distinct display codes first, then fetch just the visible components."""
    number = params.get("page")
    if not totals.pop("component_count", 0):
        return Paginator(stock, size).get_page(number)
    order = {
        "code": ("display_code",),
        "heavy": (F("grams").desc(nulls_last=True), "display_code"),
        "light": (F("grams").asc(nulls_last=True), "display_code"),
        "oldest": ("changed", "display_code"),
    }.get(params.get("sort"), ("-changed", "display_code"))
    groups = stock.order_by().values(display_code=Coalesce("set_code", "code")).annotate(
        grams=Sum("net_weight"), changed=Max("last_edit"),
    ).order_by(*order)
    page = Paginator(groups, size).get_page(number)
    totals["rows"] = page.paginator.count
    codes = [row["display_code"] for row in page]
    members = defaultdict(list)
    # Show the true state of a partially sold set even when only one member
    # matched. Only matching items are eligible for bulk selection and totals.
    singles = stock.filter(set_code__isnull=True, code__in=codes)
    for item in singles:
        members[item.code].append(item)
    components = Piece.objects.filter(set_code__in=codes).select_related(
        "intake_batch", "set_revision", "location", "category",
    ).annotate(matches_filters=Q(pk__in=stock.order_by().values("pk"))).order_by("pk")
    for item in components:
        members[item.set_code].append(item)
    page.object_list = [
        SetCard(code, members[code]) if members[code][0].set_code else members[code][0]
        for code in codes if members[code]
    ]
    return page
