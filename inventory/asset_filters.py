"""Filtering, sorting and per-column filter menus of the asset list (``/asset/``).

The URL is the single source of truth: the filter panel above the table and the menus in
the column headers are two views of the same GET parameters. This module owns

* the registry of filters (``FILTERS``) and table columns (``COLUMNS``),
* parsing and validating the parameters (``parse_asset_list_state``),
* applying them to a queryset (``apply_filters``, ``apply_sort``, ``filter_asset_queryset``),
* the option lists with counts shown in a column menu (``menu_context``),
* the context the list template needs for headers, chips and the panel (``list_context``).

Every function takes the queryset of assets visible to the user as an argument; nothing
here decides visibility on its own (see ``inventory/access.py``).
"""

import re
from dataclasses import dataclass, field
from datetime import timedelta
from urllib.parse import urlencode, urlsplit

from django.contrib.auth import get_user_model
from django.db.models import CharField, Count, Exists, F, OuterRef, Q, Value
from django.db.models.functions import Coalesce, Concat, Lower, NullIf, Replace, Trim
from django.http import QueryDict
from django.urls import reverse
from django.utils import timezone

from .models import (
    Asset,
    AssetOS,
    AssetSoftware,
    AssetTag,
    NetworkInterface,
    OrganizationalGroup,
    OSFamily,
    Software,
)

User = get_user_model()

# Sentinel accepted next to ids: "assets without any value" (Excel's "(Blanks)").
NONE = "none"
# Non-selected values rendered in one menu; longer lists are narrowed by typing.
MENU_OPTION_LIMIT = 100
# A menu offers the "type to narrow" box once it has more values than this.
MENU_SEARCH_THRESHOLD = 10
# Parameters that never survive into a URL built here.
ALWAYS_DROPPED = ("page", "menu_q")
DEFAULT_SORT = "name"
MAX_ID_DIGITS = 18
# Page sizes offered by the list; any other ``per_page`` falls back to the default.
PAGE_SIZES = (25, 50, 100, 200)
DEFAULT_PAGE_SIZE = 25

# Codes and labels of the Activity column; the labels are the badge texts set by
# ``annotate_asset_for_table`` in views.py.
ACTIVITY_CHOICES = (
    ("week", "This week"),
    ("month", "Month"),
    ("quarter", "3 months"),
    ("inactive", "Inactive"),
    ("unknown", "Unknown"),
)


def activity_q(code, now):
    """Condition for one activity bucket.

    Mirrors ``annotate_asset_for_table``, which compares ``(now - last_seen).days`` with
    7, 30 and 90: ``days <= 7`` is the same as ``last_seen > now - 8 days``.
    """
    week, month, quarter = (now - timedelta(days=days) for days in (8, 31, 91))
    return {
        "week": Q(last_seen__gt=week),
        "month": Q(last_seen__gt=month, last_seen__lte=week),
        "quarter": Q(last_seen__gt=quarter, last_seen__lte=month),
        "inactive": Q(last_seen__lte=quarter),
        "unknown": Q(last_seen__isnull=True),
    }[code]


def mac_needle(text):
    """Hex digits of a (partial) MAC address, or None when the text cannot be part of one.

    ``AA-BB``, ``aabb``, ``aa:bb`` and ``aabb.cc`` all describe the same bytes.
    """
    digits = re.sub(r"[\s:.\-]", "", text.lower())
    return digits if re.fullmatch(r"[0-9a-f]{1,12}", digits) else None


def _option(value, label, count, checked, *, is_blank=False):
    return {"value": str(value), "label": label, "count": count, "checked": checked, "is_blank": is_blank}


def _label_matches(search, label):
    """Every word of the search text occurs in the label (case-insensitive)."""
    lowered = label.lower()
    return all(word in lowered for word in search.lower().split())


class AssetFilter:
    """One GET parameter of the asset list."""

    kind = "choices"  # "choices" (set of values) or "text"

    def __init__(self, param, label):
        self.param = param
        self.label = label

    def clean(self, raw):
        """Valid values from the raw (stripped, non-blank) strings; empty = filter inactive."""
        raise NotImplementedError

    def condition(self, values, *, now):
        raise NotImplementedError

    def value_labels(self, values, lookup=None):
        return [str(value) for value in values]


class TextFilter(AssetFilter):
    kind = "text"
    placeholder = ""

    def clean(self, raw):
        # Like QueryDict.get(): the last value wins.
        return raw[-1:]


class SearchFilter(TextFilter):
    placeholder = "Name, asset tag, serial, notes"

    def condition(self, values, *, now):
        text = values[0]
        return (
            Q(name__icontains=text)
            | Q(asset_tag__icontains=text)
            | Q(serial_number__icontains=text)
            | Q(notes__icontains=text)
        )


class MacFilter(TextFilter):
    placeholder = "Part of a MAC address"

    def condition(self, values, *, now):
        needle = mac_needle(values[0])
        if needle is None:
            # Text that cannot occur in a MAC address matches nothing (rather than everything).
            return Q(pk__in=[])
        bare_mac = Lower(Replace(Replace("mac_address", Value(":"), Value("")), Value("-"), Value("")))
        matching = (
            NetworkInterface.objects.filter(asset_id=OuterRef("pk"), active=True)
            .annotate(mac_hex=bare_mac)
            .filter(mac_hex__contains=needle)
        )
        return Q(Exists(matching))


class StaticChoiceFilter(AssetFilter):
    """A fixed set of codes with labels."""

    choices = ()

    def clean(self, raw):
        valid = {code for code, _label in self.choices}
        return list(dict.fromkeys(value for value in raw if value in valid))

    def value_labels(self, values, lookup=None):
        labels = dict(self.choices)
        return [str(labels.get(value, value)) for value in values]

    def counts(self, matching_pks, *, now):
        raise NotImplementedError

    def options(self, matching_pks, visible_pks, selected, *, search="", limit=None, now=None):
        counts = self.counts(matching_pks, now=now)
        options = []
        for code, label in self.choices:
            count = counts.get(code, 0)
            checked = code in selected
            if checked or (count and _label_matches(search, str(label))):
                options.append(_option(code, str(label), count, checked))
        return {"options": options, "shown": len(options), "total": len(options), "truncated": False}


class ChoiceFilter(StaticChoiceFilter):
    """A choice field stored directly on the asset (status, type)."""

    def __init__(self, param, label, field_name, choices):
        super().__init__(param, label)
        self.field_name = field_name
        self.choices = tuple(choices)

    def condition(self, values, *, now):
        return Q(**{f"{self.field_name}__in": values})

    def counts(self, matching_pks, *, now):
        rows = (
            Asset.objects.filter(pk__in=matching_pks)
            .values_list(self.field_name)
            .annotate(total=Count("pk"))
            .order_by()
        )
        return dict(rows)


class ActivityFilter(StaticChoiceFilter):
    choices = ACTIVITY_CHOICES

    def condition(self, values, *, now):
        condition = Q()
        for code in values:
            condition |= activity_q(code, now)
        return condition

    def counts(self, matching_pks, *, now):
        return Asset.objects.filter(pk__in=matching_pks).aggregate(
            **{code: Count("pk", filter=activity_q(code, now)) for code, _label in self.choices}
        )


class RelatedFilter(AssetFilter):
    """Ids of related objects, plus the ``none`` sentinel for assets without any.

    ``links()`` describes once which rows attach a value to an asset; filtering, counting
    and the option lists are all derived from it, so they cannot disagree.
    """

    model = None
    none_label = ""
    ordering = ()  # in a column menu
    panel_ordering = ()  # in the select box of the filter panel
    search_fields = ()
    asset_field = "asset_id"
    value_field = ""

    def links(self):
        raise NotImplementedError

    def option_label(self, obj):
        return str(obj)

    def clean(self, raw):
        values = []
        for value in raw:
            if value == NONE:
                values.append(NONE)
            elif value.isascii() and value.isdecimal() and len(value) <= MAX_ID_DIGITS:
                values.append(int(value))
        return list(dict.fromkeys(values))

    def has_any(self, ids):
        links = self.links().filter(**{self.asset_field: OuterRef("pk"), f"{self.value_field}__in": ids})
        return Q(Exists(links))

    def has_none(self):
        return Q(~Exists(self.links().filter(**{self.asset_field: OuterRef("pk")})))

    def condition(self, values, *, now):
        ids = [value for value in values if value != NONE]
        condition = Q()
        if ids:
            condition |= self.has_any(ids)
        if NONE in values:
            condition |= self.has_none()
        return condition

    def value_labels(self, values, lookup=None):
        lookup = lookup or {}
        return [self.none_label if value == NONE else lookup.get(value, f"#{value}") for value in values]

    def _value_ids(self, asset_pks, **extra):
        return self.links().filter(**{f"{self.asset_field}__in": asset_pks}, **extra).values(self.value_field)

    def search_q(self, search):
        condition = Q()
        for word in search.split():
            word_q = Q()
            for field_name in self.search_fields:
                word_q |= Q(**{f"{field_name}__icontains": word})
            condition &= word_q
        return condition

    def present(self, asset_pks):
        """Objects attached to at least one of the given assets."""
        return self.model.objects.filter(pk__in=self._value_ids(asset_pks))

    def panel_choices(self, visible_pks):
        choices = list(self.present(visible_pks).order_by(*self.panel_ordering))
        for obj in choices:
            obj.option_label = self.option_label(obj)
        return choices

    def labels_for(self, ids, visible_pks):
        """Labels of the given ids, limited to values that occur on a visible asset."""
        return {obj.pk: self.option_label(obj) for obj in self.present(visible_pks).filter(pk__in=ids)}

    def counts(self, matching_pks):
        rows = (
            self.links()
            .filter(**{f"{self.asset_field}__in": matching_pks})
            .values_list(self.value_field)
            .annotate(total=Count(self.asset_field, distinct=True))
            .order_by()
        )
        return dict(rows)

    def options(self, matching_pks, visible_pks, selected, *, search="", limit=None, now=None):
        ids = [value for value in selected if value != NONE]
        counts = self.counts(matching_pks)

        wanted = Q(pk__in=self._value_ids(matching_pks))
        if search:
            wanted &= self.search_q(search)
        if ids:
            # Ticked values stay listed whatever the other filters or the search text say,
            # but only while they occur on a visible asset: an id typed into the URL must
            # not reveal the name of an object the user cannot see.
            wanted |= Q(pk__in=self._value_ids(visible_pks, **{f"{self.value_field}__in": ids}))
        rows = list(self.model.objects.filter(wanted).order_by(*self.ordering))

        ticked = set(ids)
        found = {row.pk for row in rows}
        unticked = [row for row in rows if row.pk not in ticked]
        kept = {row.pk for row in (unticked if limit is None else unticked[:limit])}

        options = []
        blank_count = Asset.objects.filter(pk__in=matching_pks).filter(self.has_none()).count()
        blank_ticked = NONE in selected
        if blank_ticked or (blank_count and _label_matches(search, self.none_label)):
            options.append(_option(NONE, self.none_label, blank_count, blank_ticked, is_blank=True))
        shown = 0
        for pk in ids:
            if pk not in found:
                options.append(_option(pk, f"#{pk}", 0, True))
                shown += 1
        for row in rows:
            if row.pk in ticked or row.pk in kept:
                options.append(_option(row.pk, self.option_label(row), counts.get(row.pk, 0), row.pk in ticked))
                shown += 1
        total = len(rows) + sum(1 for pk in ids if pk not in found)
        return {"options": options, "shown": shown, "total": total, "truncated": len(kept) < len(unticked)}


class OwnerFilter(RelatedFilter):
    model = User
    none_label = "Unassigned"
    ordering = ("first_name", "last_name", "email")
    panel_ordering = ("email",)
    search_fields = ("first_name", "last_name", "email")
    asset_field = "pk"
    value_field = "owner_id"

    def links(self):
        return Asset.objects.all()

    def has_any(self, ids):
        return Q(owner_id__in=ids)

    def has_none(self):
        return Q(owner__isnull=True)

    def option_label(self, obj):
        full_name = f"{obj.first_name} {obj.last_name}".strip()
        if full_name and obj.email:
            return f"{full_name} ({obj.email})"
        return full_name or obj.email or obj.get_username()


class GroupFilter(RelatedFilter):
    model = OrganizationalGroup
    none_label = "No groups"
    ordering = panel_ordering = ("name",)
    search_fields = ("name",)
    value_field = "organizationalgroup_id"

    def links(self):
        return Asset.groups.through.objects.all()

    def option_label(self, obj):
        return obj.name


class OsFamilyFilter(RelatedFilter):
    model = OSFamily
    none_label = "No OS"
    ordering = panel_ordering = ("family", "name", "flavor", "id")
    search_fields = ("family", "name", "flavor")
    value_field = "family_id"

    def links(self):
        return AssetOS.objects.all()

    def option_label(self, obj):
        return f"{obj.get_family_display()} | {obj.name_flavor}"


class TagFilter(RelatedFilter):
    model = AssetTag
    none_label = "No tags"
    ordering = panel_ordering = ("name",)
    search_fields = ("name",)
    value_field = "assettag_id"

    def links(self):
        return Asset.tags.through.objects.all()

    def option_label(self, obj):
        return obj.name


class SoftwareFilter(RelatedFilter):
    model = Software
    none_label = "No software"
    ordering = panel_ordering = ("name",)
    search_fields = ("name",)
    value_field = "software_id"

    def links(self):
        # Only active installations count, like in the table cell.
        return AssetSoftware.objects.filter(active=True)

    def option_label(self, obj):
        return obj.name


FILTERS = {
    asset_filter.param: asset_filter
    for asset_filter in (
        SearchFilter("q", "Search"),
        TagFilter("tag", "Tags"),
        ChoiceFilter("asset_type", "Type", "asset_type", Asset.AssetType.choices),
        OwnerFilter("owner", "Owner"),
        ChoiceFilter("status", "Status", "status", Asset.Status.choices),
        ActivityFilter("activity", "Activity"),
        OsFamilyFilter("os_family", "OS"),
        SoftwareFilter("software", "Software"),
        MacFilter("mac", "MAC"),
        GroupFilter("group", "Groups"),
    )
}

# Parameters the filter panel above the table has no control for; its form carries them
# along as hidden inputs so that a change in the panel does not drop them.
PANEL_CARRIED_PARAMS = ("activity", "software", "mac", "sort", "per_page")
# Filters that a click on a value in a table cell can set (see ``cell_filter_url``).
CELL_FILTER_PARAMS = ("tag", "asset_type", "owner", "status", "activity", "os_family", "software", "group")
# Related filters shown as select boxes in the panel: param -> context key of its choices.
PANEL_CHOICE_KEYS = {
    "owner": "owner_choices",
    "group": "group_choices",
    "os_family": "os_family_choices",
    "tag": "tag_choices",
}


@dataclass(frozen=True)
class Column:
    """A column of the asset table: which parameters filter it and whether it sorts."""

    key: str
    label: str
    filters: tuple
    sortable: bool = False
    sort_labels: tuple = ("Sort A to Z", "Sort Z to A")


COLUMNS = (
    Column("name", "Hostname", ("q", "tag"), sortable=True),
    Column("type", "Type", ("asset_type",), sortable=True),
    Column("owner", "Owner", ("owner",), sortable=True),
    Column("status", "Status", ("status",), sortable=True),
    Column("activity", "Activity", ("activity",), sortable=True, sort_labels=("Oldest first", "Most recent first")),
    Column("os", "OS", ("os_family",)),
    Column("software", "Software", ("software",)),
    Column("mac", "MAC", ("mac",)),
    Column("groups", "Groups", ("group",)),
)
COLUMNS_BY_KEY = {column.key: column for column in COLUMNS}

# The text shown in the Owner cell: "First Last", else the e-mail. NULL for unassigned assets.
OWNER_SORT_KEY = Lower(
    Coalesce(
        NullIf(Trim(Concat("owner__first_name", Value(" "), "owner__last_name")), Value("")),
        "owner__email",
        output_field=CharField(),
    )
)
# Sort key (= key of a sortable column) -> field or annotation to order by.
SORT_FIELDS = {
    "name": "name",
    "type": "asset_type",
    "owner": "owner_sort",
    "status": "status",
    "activity": "last_seen",
}


@dataclass(frozen=True)
class AssetListState:
    """The validated filter and sort parameters of one request."""

    filters: dict = field(default_factory=dict)  # active filters only: param -> cleaned values
    sort: str = DEFAULT_SORT
    descending: bool = False
    per_page: str = ""  # one of PAGE_SIZES other than the default, else ""

    def values(self, param):
        return self.filters.get(param, [])

    @property
    def is_default_sort(self):
        return self.sort == DEFAULT_SORT and not self.descending

    @property
    def sort_param(self):
        return f"-{self.sort}" if self.descending else self.sort

    @property
    def page_size(self):
        return int(self.per_page) if self.per_page else DEFAULT_PAGE_SIZE


def _raw_values(params, name):
    """Stripped, non-blank values of a parameter from a QueryDict or a plain dict."""
    if hasattr(params, "getlist"):
        raw = params.getlist(name)
    else:
        value = params.get(name, "")
        raw = value if isinstance(value, (list, tuple)) else [value]
    # A NUL byte cannot be sent to PostgreSQL; such a value is dropped like any other invalid one.
    return [text for text in (str(value).strip() for value in raw) if text and "\x00" not in text]


def parse_asset_list_state(params):
    """Validate the GET parameters; invalid values and an unknown sort are silently dropped."""
    filters = {}
    for param, asset_filter in FILTERS.items():
        values = asset_filter.clean(_raw_values(params, param))
        if values:
            filters[param] = values

    sort, descending = DEFAULT_SORT, False
    raw_sort = _raw_values(params, "sort")
    if raw_sort:
        wants_descending = raw_sort[-1].startswith("-")
        key = raw_sort[-1].lstrip("-")
        if key in SORT_FIELDS:
            sort, descending = key, wants_descending

    raw_per_page = _raw_values(params, "per_page")
    per_page = raw_per_page[-1] if raw_per_page else ""
    valid_sizes = {str(size) for size in PAGE_SIZES if size != DEFAULT_PAGE_SIZE}
    if per_page not in valid_sizes:
        per_page = ""
    return AssetListState(filters=filters, sort=sort, descending=descending, per_page=per_page)


def apply_filters(queryset, state, *, exclude=None, now=None):
    """Narrow the queryset by every active filter, optionally leaving one parameter out."""
    now = now or timezone.now()
    for param, values in state.filters.items():
        if param != exclude:
            queryset = queryset.filter(FILTERS[param].condition(values, now=now))
    return queryset


def apply_sort(queryset, state):
    """Order by the chosen column; NULLs (no owner, never seen) last, hostname and pk as tie-breakers."""
    if state.sort == "owner":
        queryset = queryset.annotate(owner_sort=OWNER_SORT_KEY)
    key = F(SORT_FIELDS[state.sort])
    primary = key.desc(nulls_last=True) if state.descending else key.asc(nulls_last=True)
    tie_breakers = ("pk",) if state.sort == "name" else ("name", "pk")
    return queryset.order_by(primary, *tie_breakers).distinct()


def filter_asset_queryset(queryset, params, *, now=None):
    """Filter and sort assets by the list parameters (used by the list and the export)."""
    state = parse_asset_list_state(params)
    return apply_sort(apply_filters(queryset, state, now=now), state)


def _query_pairs(state, *, remove=(), sort=None):
    """The state as ``(name, value)`` pairs; ``sort`` replaces the current sort parameter."""
    pairs = []
    for param, values in state.filters.items():
        if param not in remove:
            pairs.extend((param, str(value)) for value in values)
    sort_param = state.sort_param if sort is None else sort
    if "sort" not in remove and sort_param != DEFAULT_SORT:
        pairs.append(("sort", sort_param))
    if "per_page" not in remove and state.per_page:
        pairs.append(("per_page", state.per_page))
    return pairs


def _with_query(path, pairs):
    return f"{path}?{urlencode(pairs)}" if pairs else path


def list_url(pairs):
    return _with_query(reverse("inventory:asset-list"), pairs)


def list_query(state, *, remove=()):
    """The validated parameters as a query string (never contains ``page``)."""
    return urlencode(_query_pairs(state, remove=remove))


def current_list_url(state, page=1):
    """Canonical URL of the list in this state; the page is named from the second one on."""
    pairs = _query_pairs(state)
    if page and page > 1:
        pairs.append(("page", str(page)))
    return list_url(pairs)


def split_header_url(url):
    """``(path, query)`` of a URL taken from a request header; empty strings when it is malformed."""
    try:
        parts = urlsplit(url or "")
    except ValueError:
        return "", ""
    return parts.path, parts.query


def menu_url(column_key, pairs):
    return _with_query(reverse("inventory:asset-filter-menu", args=[column_key]), pairs)


def cell_filter_url(param, value, current_url=""):
    """List URL that shows only ``value`` in the column of ``param`` (a click on a table cell).

    ``current_url`` is the page the click came from. When that is the asset list itself,
    its other filters, sorting and page size are kept; from any other page the list is
    filtered by this one value only. An invalid value just leaves the filter out.
    """
    path, query = split_header_url(current_url)
    on_list = path == reverse("inventory:asset-list")
    state = parse_asset_list_state(QueryDict(query if on_list else ""))
    values = FILTERS[param].clean([str(value)])
    pairs = [(param, str(cleaned)) for cleaned in values]
    return list_url(pairs + _query_pairs(state, remove=(param,)))


def _summary(asset_filter, labels):
    if asset_filter.kind == "text":
        return f'"{labels[0]}"'
    if len(labels) <= 2:
        return ", ".join(labels)
    return f"{labels[0]}, {labels[1]} +{len(labels) - 2}"


def list_context(state, visible):
    """Context of the list page for the filter panel, the column headers and the chips.

    ``visible`` is the queryset of assets the user may see. The select boxes of the panel
    offer every value that occurs on a visible asset; the narrowed lists with counts are
    computed only when a column menu is opened (``menu_context``).
    """
    visible_pks = visible.order_by().values("pk")
    context = {}
    lookups = {}
    for param, context_key in PANEL_CHOICE_KEYS.items():
        choices = FILTERS[param].panel_choices(visible_pks)
        context[context_key] = choices
        lookups[param] = {obj.pk: obj.option_label for obj in choices}
    software_ids = [value for value in state.values("software") if value != NONE]
    if software_ids:
        lookups["software"] = FILTERS["software"].labels_for(software_ids, visible_pks)

    all_pairs = _query_pairs(state)
    columns = []
    active_filters = []
    for column in COLUMNS:
        summaries = []
        filter_count = 0
        for param in column.filters:
            values = state.values(param)
            if not values:
                continue
            asset_filter = FILTERS[param]
            labels = asset_filter.value_labels(values, lookups.get(param))
            filter_count += len(labels)
            summaries.append(_summary(asset_filter, labels))
            active_filters.append(
                {
                    "param": param,
                    "column": column.key,
                    "label": asset_filter.label,
                    "display": ", ".join(labels),
                    "remove_url": list_url(_query_pairs(state, remove=(param,))),
                }
            )
        sort_direction = None
        if column.sortable and state.sort == column.key:
            sort_direction = "desc" if state.descending else "asc"
        columns.append(
            {
                "key": column.key,
                "label": column.label,
                "menu_url": menu_url(column.key, all_pairs),
                "sortable": column.sortable,
                "sort_direction": sort_direction,
                "is_filtered": bool(summaries),
                "filter_count": filter_count,
                "filter_summary": " · ".join(summaries),
            }
        )

    context.update(
        {
            "columns": columns,
            "active_filters": active_filters,
            "has_filters": bool(active_filters),
            "clear_filters_url": list_url(_query_pairs(state, remove=tuple(FILTERS))),
            "none_labels": {
                param: asset_filter.none_label
                for param, asset_filter in FILTERS.items()
                if isinstance(asset_filter, RelatedFilter)
            },
            "panel_carry_params": [pair for pair in all_pairs if pair[0] in PANEL_CARRIED_PARAMS],
        }
    )
    return context


def menu_context(column_key, params, visible, *, now=None):
    """The ``menu`` context of one column menu (``partials/asset_filter_menu.html``).

    The column's own parameters in ``params`` are the current ticks (they may differ from
    the applied filter while the user narrows the list); ``menu_q`` narrows the checklist.
    The offered values are those of the assets matching all OTHER filters, with counts.
    """
    now = now or timezone.now()
    column = COLUMNS_BY_KEY[column_key]
    state = parse_asset_list_state(params)
    search_values = _raw_values(params, "menu_q")
    search = search_values[-1] if search_values else ""
    visible_pks = visible.order_by().values("pk")

    text_filters = []
    checklist = None
    for param in column.filters:
        asset_filter = FILTERS[param]
        values = state.values(param)
        if asset_filter.kind == "text":
            text_filters.append(
                {
                    "param": param,
                    "label": asset_filter.label,
                    "value": values[0] if values else "",
                    "placeholder": asset_filter.placeholder,
                }
            )
            continue
        matching_pks = apply_filters(visible, state, exclude=param, now=now).order_by().values("pk")
        checklist = asset_filter.options(
            matching_pks, visible_pks, values, search=search, limit=MENU_OPTION_LIMIT, now=now
        )
        checklist.update(
            {
                "param": param,
                "label": asset_filter.label,
                "search": search,
                "searchable": bool(
                    search or checklist["truncated"] or checklist["total"] > MENU_SEARCH_THRESHOLD
                ),
            }
        )

    own_params = column.filters
    is_filtered = any(state.values(param) for param in own_params)
    menu = {
        "key": column.key,
        "label": column.label,
        "is_filtered": is_filtered,
        "clear_url": list_url(_query_pairs(state, remove=own_params)) if is_filtered else None,
        "sortable": column.sortable,
        "sort_direction": None,
        "sort_asc_url": None,
        "sort_desc_url": None,
        "sort_asc_label": column.sort_labels[0],
        "sort_desc_label": column.sort_labels[1],
        "sort_clear_url": None,
        "text_filters": text_filters,
        "checklist": checklist,
        "carry_params": _query_pairs(state, remove=own_params),
    }
    if column.sortable:
        if state.sort == column.key:
            menu["sort_direction"] = "desc" if state.descending else "asc"
            if not state.is_default_sort:
                menu["sort_clear_url"] = list_url(_query_pairs(state, remove=("sort",)))
        menu["sort_asc_url"] = list_url(_query_pairs(state, sort=column.key))
        menu["sort_desc_url"] = list_url(_query_pairs(state, sort=f"-{column.key}"))
    return menu
