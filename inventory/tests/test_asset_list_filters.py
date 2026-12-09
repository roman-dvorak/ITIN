"""Column filters, sorting and the header menus of the asset list (inventory/asset_filters.py)."""

import csv
import io
from datetime import timedelta
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from django.conf import settings
from django.contrib.auth import get_user_model
from django.http import QueryDict
from django.urls import reverse
from django.utils import timezone

from inventory import asset_filters
from inventory.access import visible_assets_for_user
from inventory.models import (
    Asset,
    AssetSoftware,
    AssetTag,
    Location,
    NetworkInterface,
    OrganizationalGroup,
    OSFamily,
    Software,
)
from inventory.tests.test_asset_list_export import AssetListTestCase
from inventory.views import annotate_asset_for_table

User = get_user_model()

COLUMN_KEYS = ["name", "type", "owner", "status", "activity", "os", "software", "mac", "groups"]
SORTABLE_COLUMNS = {"name", "type", "owner", "status", "activity"}


def querydict(params):
    """A QueryDict from ``{name: value or [values]}`` (values are stringified)."""
    query = QueryDict(mutable=True)
    for name, value in params.items():
        values = value if isinstance(value, (list, tuple)) else [value]
        query.setlist(name, [str(item) for item in values])
    return query


def url_query(url):
    return parse_qs(urlsplit(url).query)


def url_path(url):
    return urlsplit(url).path


class AssetFilterTestCase(AssetListTestCase):
    """The base fixture, reshaped so that every filter and sort key tells the assets apart.

    As seen by ``self.admin`` (delta is hidden from them):

    ===== ========== ======= ====== ============== ============ ======== ========= =====
    asset owner      status  type   last seen      OS           software group     tag
    ===== ========== ======= ====== ============== ============ ======== ========= =====
    alpha list-owner ACTIVE  DEVICE 2 days ago     Win + Ubuntu OriginPro List Group lab
    beta  (none)     STORED  DEVICE 20 days ago    (none)       inactive List Group critical
    gamma Ada Admin  ACTIVE  SERVER never          (none)       (none)   (none)    (none)
    delta Zed Hidden ACTIVE  DEVICE never          (none)       HiddenSoft (none)  secret
    ===== ========== ======= ====== ============== ============ ======== ========= =====
    """

    def setUp(self):
        super().setUp()
        self.now = timezone.now()
        self.windows = OSFamily.objects.get(name="Windows 11")
        self.ubuntu = OSFamily.objects.get(name="Ubuntu")

        self.alpha.last_seen = self.now - timedelta(days=2)
        self.alpha.save()

        self.beta.owner = None
        self.beta.status = Asset.Status.STORED
        self.beta.last_seen = self.now - timedelta(days=20)
        self.beta.save()
        AssetSoftware.objects.create(asset=self.beta, software=self.origin, active=False)

        self.gamma.owner = self.admin
        self.gamma.asset_type = Asset.AssetType.SERVER
        self.gamma.save()
        self.gamma.groups.clear()
        self.gamma.tags.clear()

        self.hidden_owner = User.objects.create_user(
            username="hidden-owner",
            email="hidden-owner@example.local",
            password="x",
            first_name="Zed",
            last_name="Hidden",
        )
        self.secret = AssetTag.objects.create(name="secret")
        self.hidden_software = Software.objects.create(name="HiddenSoft")
        self.delta = Asset.objects.create(name="delta", asset_type=Asset.AssetType.DEVICE, owner=self.hidden_owner)
        self.delta.tags.add(self.secret)
        AssetSoftware.objects.create(asset=self.delta, software=self.hidden_software)
        self.root = User.objects.create_superuser(username="list-root", email="list-root@example.local", password="x")

    def visible(self, user=None):
        return visible_assets_for_user(user or self.admin)

    def names(self, user=None, now=None, **params):
        """Hostnames of the filtered and sorted assets, in order."""
        queryset = asset_filters.filter_asset_queryset(self.visible(user), querydict(params), now=now)
        return [asset.name for asset in queryset]

    def menu(self, column, user=None, now=None, **params):
        return asset_filters.menu_context(column, querydict(params), self.visible(user), now=now)

    def options(self, column, user=None, now=None, **params):
        """The checklist options of a column menu, keyed by value."""
        checklist = self.menu(column, user=user, now=now, **params)["checklist"]
        return {option["value"]: option for option in checklist["options"]}

    def list_context(self, user=None, **params):
        state = asset_filters.parse_asset_list_state(querydict(params))
        return asset_filters.list_context(state, self.visible(user))


class AssetFilterTests(AssetFilterTestCase):
    def test_activity_filters_by_bucket(self):
        self.assertEqual(self.names(activity="week"), ["alpha"])
        self.assertEqual(self.names(activity="month"), ["beta"])
        self.assertEqual(self.names(activity="unknown"), ["gamma"])
        self.assertEqual(self.names(activity="quarter"), [])
        self.assertEqual(self.names(activity="inactive"), [])

    def test_several_activity_buckets_match_any(self):
        self.assertEqual(self.names(activity=["month", "unknown"]), ["beta", "gamma"])

    def test_unknown_activity_code_is_ignored(self):
        self.assertEqual(self.names(activity="bogus"), ["alpha", "beta", "gamma"])
        self.assertEqual(self.names(activity=["bogus", "week"]), ["alpha"])

    def test_activity_buckets_agree_with_the_table_badge_at_the_edges(self):
        now = timezone.now()
        labels = dict(asset_filters.ACTIVITY_CHOICES)
        edges = {
            "edge-7d23h": (timedelta(days=7, hours=23), "week"),
            "edge-8d": (timedelta(days=8), "month"),
            "edge-30d23h": (timedelta(days=30, hours=23), "month"),
            "edge-31d": (timedelta(days=31), "quarter"),
            "edge-90d23h": (timedelta(days=90, hours=23), "quarter"),
            "edge-91d": (timedelta(days=91), "inactive"),
            "edge-never": (None, "unknown"),
        }
        expected = {code: [] for code in labels}
        for name, (age, code) in edges.items():
            asset = Asset.objects.create(
                name=name,
                asset_type=Asset.AssetType.DEVICE,
                last_seen=None if age is None else now - age,
            )
            annotate_asset_for_table(asset, now=now)
            self.assertEqual(asset.activity_status, labels[code], name)
            expected[code].append(name)

        edge_assets = Asset.objects.filter(name__startswith="edge-")
        for code in labels:
            with self.subTest(code=code):
                found = asset_filters.filter_asset_queryset(edge_assets, querydict({"activity": code}), now=now)
                self.assertEqual(sorted(asset.name for asset in found), sorted(expected[code]))

    def test_software_matches_active_installations_only(self):
        # beta carries an inactive OriginPro entry.
        self.assertEqual(self.names(software=self.origin.pk), ["alpha"])

    def test_software_none_means_no_active_installation(self):
        self.assertEqual(self.names(software="none"), ["beta", "gamma"])
        self.assertEqual(self.names(software=["none", self.origin.pk]), ["alpha", "beta", "gamma"])

    def test_owner_none_means_unassigned(self):
        self.assertEqual(self.names(owner="none"), ["beta"])
        self.assertEqual(self.names(owner=["none", self.owner.pk]), ["alpha", "beta"])

    def test_group_none_means_no_groups(self):
        self.assertEqual(self.names(group="none"), ["gamma"])
        self.assertEqual(self.names(group=["none", self.group.pk]), ["alpha", "beta", "gamma"])

    def test_tag_none_means_untagged(self):
        self.assertEqual(self.names(tag="none"), ["gamma"])
        self.assertEqual(self.names(tag=["none", self.lab.pk]), ["alpha", "gamma"])

    def test_os_family_none_means_no_operating_system(self):
        self.assertEqual(self.names(os_family="none"), ["beta", "gamma"])
        self.assertEqual(self.names(os_family=self.ubuntu.pk), ["alpha"])
        self.assertEqual(self.names(os_family=["none", self.windows.pk]), ["alpha", "beta", "gamma"])

    def test_mac_matches_any_spelling(self):
        for text in ("AA-BB-CC-00-00-01", "aabbcc000001", "aa:bb", "aabb.cc00", "AABB CC00", " aa:bb:cc "):
            with self.subTest(mac=text):
                self.assertEqual(self.names(mac=text), ["alpha"])

    def test_mac_text_that_cannot_be_a_mac_matches_nothing(self):
        for text in ("zz", ":", "lenovo", "aabbccddeeff00"):
            with self.subTest(mac=text):
                self.assertEqual(self.names(mac=text), [])

    def test_mac_ignores_inactive_interfaces(self):
        interface = NetworkInterface.objects.create(
            asset=self.beta, identifier="eth9", mac_address="de:ad:be:ef:00:01", active=False
        )
        self.assertEqual(self.names(mac="dead"), [])
        interface.active = True
        interface.save()
        self.assertEqual(self.names(mac="dead"), ["beta"])

    def test_garbage_ids_are_ignored(self):
        everything = ["alpha", "beta", "gamma"]
        for param in ("owner", "group", "os_family", "tag", "software"):
            for value in ("²", "1234567890123456789", "abc", "-1", "1.5"):
                with self.subTest(param=param, value=value):
                    self.assertEqual(self.names(**{param: value}), everything)

    def test_garbage_next_to_a_valid_id_keeps_the_valid_one(self):
        self.assertEqual(self.names(owner=["²", self.owner.pk]), ["alpha"])

    def test_unknown_id_matches_nothing(self):
        self.assertEqual(self.names(owner=999999), [])
        self.assertEqual(self.names(software=999999), [])

    def test_unknown_choice_codes_are_ignored(self):
        self.assertEqual(self.names(status="NOPE"), ["alpha", "beta", "gamma"])
        self.assertEqual(self.names(asset_type="NOPE"), ["alpha", "beta", "gamma"])

    def test_filters_combine_with_and(self):
        self.assertEqual(self.names(status="ACTIVE", activity="unknown"), ["gamma"])
        self.assertEqual(self.names(status="ACTIVE", owner="none"), [])

    def test_plain_dict_parameters_are_accepted(self):
        found = asset_filters.filter_asset_queryset(self.visible(), {"status": "STORED"})
        self.assertEqual([asset.name for asset in found], ["beta"])

    def test_filter_is_still_importable_from_views(self):
        from inventory.views import filter_asset_queryset

        self.assertIs(filter_asset_queryset, asset_filters.filter_asset_queryset)


class AssetSortTests(AssetFilterTestCase):
    def test_default_order_is_by_hostname(self):
        self.assertEqual(self.names(), ["alpha", "beta", "gamma"])
        self.assertEqual(self.names(sort="name"), ["alpha", "beta", "gamma"])

    def test_hostname_descending(self):
        self.assertEqual(self.names(sort="-name"), ["gamma", "beta", "alpha"])

    def test_unknown_sort_key_falls_back_to_hostname(self):
        self.assertEqual(self.names(sort="bogus"), ["alpha", "beta", "gamma"])
        self.assertEqual(self.names(sort="-mac"), ["alpha", "beta", "gamma"])

    def test_owner_sorts_by_displayed_name_with_unassigned_last(self):
        # gamma: "Ada Admin", alpha: e-mail (no name), beta: unassigned.
        self.assertEqual(self.names(sort="owner"), ["gamma", "alpha", "beta"])
        self.assertEqual(self.names(sort="-owner"), ["alpha", "gamma", "beta"])

    def test_activity_sorts_by_last_seen_with_never_seen_last(self):
        self.assertEqual(self.names(sort="activity"), ["beta", "alpha", "gamma"])
        self.assertEqual(self.names(sort="-activity"), ["alpha", "beta", "gamma"])

    def test_type_sorts_by_type_then_hostname(self):
        self.assertEqual(self.names(sort="type"), ["alpha", "beta", "gamma"])
        self.assertEqual(self.names(sort="-type"), ["gamma", "alpha", "beta"])

    def test_status_sorts_by_status_then_hostname(self):
        self.assertEqual(self.names(sort="status"), ["alpha", "gamma", "beta"])
        self.assertEqual(self.names(sort="-status"), ["beta", "alpha", "gamma"])

    def test_sort_keeps_the_filters(self):
        self.assertEqual(self.names(status="ACTIVE", sort="-name"), ["gamma", "alpha"])

    def test_no_duplicate_rows_for_an_admin_of_several_groups(self):
        # Two groups administered by the same user: the visibility join yields alpha and beta twice.
        second = OrganizationalGroup.objects.create(name="Second Group")
        second.admins.add(self.admin)
        self.alpha.groups.add(second)
        self.beta.groups.add(second)
        for sort in ("name", "-name", "type", "owner", "-owner", "status", "activity", "-activity"):
            with self.subTest(sort=sort):
                names = self.names(sort=sort)
                self.assertEqual(sorted(names), ["alpha", "beta", "gamma"])
        filtered = asset_filters.filter_asset_queryset(self.visible(), querydict({"sort": "owner"}))
        self.assertEqual(filtered.count(), 3)


class ColumnMenuTests(AssetFilterTestCase):
    def test_options_ignore_the_columns_own_filter(self):
        options = self.options("owner", owner=self.owner.pk)
        self.assertEqual(set(options), {"none", str(self.owner.pk), str(self.admin.pk)})
        self.assertEqual({value: option["count"] for value, option in options.items()}, dict.fromkeys(options, 1))
        self.assertEqual([value for value, option in options.items() if option["checked"]], [str(self.owner.pk)])

    def test_blank_option_comes_first_and_is_flagged(self):
        checklist = self.menu("owner")["checklist"]
        first = checklist["options"][0]
        self.assertEqual((first["value"], first["label"], first["is_blank"]), ("none", "Unassigned", True))
        self.assertFalse(any(option["is_blank"] for option in checklist["options"][1:]))

    def test_option_labels(self):
        options = self.options("owner")
        self.assertEqual(options[str(self.admin.pk)]["label"], "Ada Admin (list-admin@example.local)")
        self.assertEqual(options[str(self.owner.pk)]["label"], "list-owner@example.local")

    def test_options_respect_the_other_filters(self):
        # Only beta is STORED: its owner is blank, the ticked owner stays with a count of 0.
        options = self.options("owner", owner=self.owner.pk, status="STORED")
        self.assertEqual(set(options), {"none", str(self.owner.pk)})
        self.assertEqual(options["none"]["count"], 1)
        self.assertEqual(options[str(self.owner.pk)]["count"], 0)
        self.assertTrue(options[str(self.owner.pk)]["checked"])

    def test_status_counts_are_restricted_by_owner_but_not_by_status(self):
        options = self.options("status", status="ACTIVE", owner="none")
        self.assertEqual(set(options), {"ACTIVE", "STORED"})
        self.assertEqual((options["ACTIVE"]["count"], options["ACTIVE"]["checked"]), (0, True))
        self.assertEqual((options["STORED"]["count"], options["STORED"]["checked"]), (1, False))

    def test_choice_columns_list_only_values_in_use(self):
        self.assertEqual(set(self.options("type")), {"DEVICE", "SERVER"})
        self.assertEqual(set(self.options("status")), {"ACTIVE", "STORED"})
        self.assertEqual(set(self.options("activity")), {"week", "month", "unknown"})

    def test_hostname_menu_has_search_text_and_tags(self):
        menu = self.menu("name", q="alpha")
        self.assertEqual([text["param"] for text in menu["text_filters"]], ["q"])
        self.assertEqual(menu["text_filters"][0]["value"], "alpha")
        self.assertEqual(menu["checklist"]["param"], "tag")
        # The tag list is narrowed by the search text (another parameter of the same column).
        self.assertEqual([option["label"] for option in menu["checklist"]["options"]], ["lab"])

    def test_mac_menu_is_text_only(self):
        menu = self.menu("mac", mac="aa:bb")
        self.assertIsNone(menu["checklist"])
        self.assertEqual([(text["param"], text["value"]) for text in menu["text_filters"]], [("mac", "aa:bb")])

    def test_every_option_count_equals_the_filtered_result(self):
        now = timezone.now()
        bases = ({}, {"status": "ACTIVE"}, {"q": "a"}, {"owner": "none"}, {"activity": "week"}, {"tag": "none"})
        for user in (self.admin, self.root):
            visible = self.visible(user)
            for base in bases:
                for column in asset_filters.COLUMNS:
                    menu = asset_filters.menu_context(column.key, querydict(base), visible, now=now)
                    checklist = menu["checklist"]
                    if checklist is None:
                        continue
                    for option in checklist["options"]:
                        params = {**base, checklist["param"]: option["value"]}
                        expected = asset_filters.filter_asset_queryset(visible, querydict(params), now=now).count()
                        with self.subTest(user=user.username, base=base, column=column.key, value=option["value"]):
                            self.assertEqual(option["count"], expected)

    def test_ticked_values_survive_narrowing(self):
        for name in ("Aaa", "Bbb"):
            AssetSoftware.objects.create(asset=self.alpha, software=Software.objects.create(name=name))
        checklist = self.menu("software", software=self.origin.pk, menu_q="aa")["checklist"]
        self.assertEqual([option["label"] for option in checklist["options"]], ["Aaa", "OriginPro"])
        self.assertEqual([option["checked"] for option in checklist["options"]], [False, True])
        self.assertEqual(checklist["search"], "aa")
        self.assertTrue(checklist["searchable"])

    def test_narrowing_searches_names_and_email(self):
        labels = [option["label"] for option in self.menu("owner", menu_q="ada")["checklist"]["options"]]
        self.assertEqual(labels, ["Ada Admin (list-admin@example.local)"])
        labels = [option["label"] for option in self.menu("owner", menu_q="LIST-OWNER")["checklist"]["options"]]
        self.assertEqual(labels, ["list-owner@example.local"])

    def test_narrowing_a_choice_column(self):
        self.assertEqual(set(self.options("status", menu_q="stor")), {"STORED"})
        self.assertEqual(set(self.options("status", menu_q="stor", status="ACTIVE")), {"ACTIVE", "STORED"})

    def test_short_list_is_not_searchable(self):
        checklist = self.menu("status")["checklist"]
        self.assertFalse(checklist["searchable"])
        self.assertFalse(checklist["truncated"])
        self.assertEqual(checklist["shown"], checklist["total"])

    def test_long_list_is_capped_but_keeps_ticked_values(self):
        software = {}
        for name in ("Aaa", "Bbb", "Ccc", "Ddd"):
            software[name] = Software.objects.create(name=name)
            AssetSoftware.objects.create(asset=self.alpha, software=software[name])

        with mock.patch.object(asset_filters, "MENU_OPTION_LIMIT", 2):
            checklist = self.menu("software", software=software["Ddd"].pk)["checklist"]
        named = [option for option in checklist["options"] if not option["is_blank"]]
        self.assertEqual([option["label"] for option in named], ["Aaa", "Bbb", "Ddd"])
        self.assertEqual([option["checked"] for option in named], [False, False, True])
        self.assertTrue(checklist["truncated"])
        self.assertTrue(checklist["searchable"])
        self.assertEqual((checklist["shown"], checklist["total"]), (3, 5))

        checklist = self.menu("software", software=software["Ddd"].pk)["checklist"]
        self.assertFalse(checklist["truncated"])
        self.assertEqual((checklist["shown"], checklist["total"]), (5, 5))

    def test_group_admin_never_gets_labels_of_hidden_values(self):
        cases = (
            ("owner", "owner", self.hidden_owner.pk, ("Zed", "hidden-owner@example.local")),
            ("name", "tag", self.secret.pk, ("secret",)),
            ("software", "software", self.hidden_software.pk, ("HiddenSoft",)),
        )
        for column, param, pk, secrets in cases:
            with self.subTest(column=column):
                unticked = self.options(column)
                self.assertNotIn(str(pk), unticked)
                # The id typed into the URL stays tickable, but without its name.
                ticked = self.options(column, **{param: pk})
                self.assertEqual(
                    (ticked[str(pk)]["label"], ticked[str(pk)]["count"], ticked[str(pk)]["checked"]),
                    (f"#{pk}", 0, True),
                )
                labels = " ".join(option["label"] for option in [*unticked.values(), *ticked.values()])
                for secret in secrets:
                    self.assertNotIn(secret, labels)

    def test_superuser_gets_all_values(self):
        owners = self.options("owner", user=self.root)
        self.assertEqual(owners[str(self.hidden_owner.pk)]["label"], "Zed Hidden (hidden-owner@example.local)")
        self.assertEqual(owners[str(self.hidden_owner.pk)]["count"], 1)
        tags = self.options("name", user=self.root)
        self.assertEqual(tags[str(self.secret.pk)]["label"], "secret")
        software = self.options("software", user=self.root)
        self.assertEqual(software[str(self.hidden_software.pk)]["label"], "HiddenSoft")

    def test_owner_sees_only_values_of_their_own_assets(self):
        # list-owner owns alpha only.
        self.assertEqual(set(self.options("owner", user=self.owner)), {str(self.owner.pk)})
        self.assertEqual(set(self.options("status", user=self.owner)), {"ACTIVE"})
        self.assertEqual(set(self.options("groups", user=self.owner)), {str(self.group.pk)})

    def test_user_without_assets_gets_empty_menus(self):
        nobody = User.objects.create_user(username="nobody", email="nobody@example.local", password="x")
        for column in COLUMN_KEYS:
            with self.subTest(column=column):
                checklist = self.menu(column, user=nobody)["checklist"]
                if checklist is not None:
                    self.assertEqual(checklist["options"], [])

    def test_sort_actions_of_a_sortable_column(self):
        menu = self.menu("owner", status="ACTIVE")
        self.assertTrue(menu["sortable"])
        self.assertIsNone(menu["sort_direction"])
        self.assertIsNone(menu["sort_clear_url"])
        self.assertEqual(url_path(menu["sort_asc_url"]), reverse("inventory:asset-list"))
        self.assertEqual(url_query(menu["sort_asc_url"]), {"status": ["ACTIVE"], "sort": ["owner"]})
        self.assertEqual(url_query(menu["sort_desc_url"]), {"status": ["ACTIVE"], "sort": ["-owner"]})

    def test_active_sort_can_be_cleared(self):
        menu = self.menu("owner", status="ACTIVE", sort="-owner")
        self.assertEqual(menu["sort_direction"], "desc")
        self.assertEqual(url_query(menu["sort_clear_url"]), {"status": ["ACTIVE"]})
        # Other columns do not show the sort as theirs.
        self.assertIsNone(self.menu("status", sort="-owner")["sort_direction"])

    def test_hostname_is_the_default_sort(self):
        menu = self.menu("name")
        self.assertEqual(menu["sort_direction"], "asc")
        self.assertIsNone(menu["sort_clear_url"])
        self.assertEqual(url_query(menu["sort_asc_url"]), {})
        self.assertEqual(url_query(menu["sort_desc_url"]), {"sort": ["-name"]})

    def test_multi_valued_columns_do_not_sort(self):
        for column in ("os", "software", "mac", "groups"):
            with self.subTest(column=column):
                menu = self.menu(column, sort="-name")
                self.assertFalse(menu["sortable"])
                self.assertIsNone(menu["sort_asc_url"])
                self.assertIsNone(menu["sort_desc_url"])
                self.assertIsNone(menu["sort_direction"])

    def test_carry_params_hold_everything_but_the_columns_own_filter(self):
        menu = self.menu("owner", owner="none", status="ACTIVE", sort="-name", per_page=50, page=4, menu_q="x")
        self.assertEqual(sorted(menu["carry_params"]), [("per_page", "50"), ("sort", "-name"), ("status", "ACTIVE")])

    def test_hostname_carry_params_drop_search_and_tags(self):
        menu = self.menu("name", q="alpha", tag=self.lab.pk, status="ACTIVE")
        self.assertEqual(menu["carry_params"], [("status", "ACTIVE")])

    def test_clear_url_drops_only_the_columns_own_filter(self):
        menu = self.menu("status", status="ACTIVE", owner="none", page=2)
        self.assertTrue(menu["is_filtered"])
        self.assertEqual(url_query(menu["clear_url"]), {"owner": ["none"]})

        menu = self.menu("status", owner="none")
        self.assertFalse(menu["is_filtered"])
        self.assertIsNone(menu["clear_url"])

    def test_menu_keys_match_the_template_contract(self):
        expected = {
            "key", "label", "is_filtered", "clear_url", "sortable", "sort_direction", "sort_asc_url",
            "sort_desc_url", "sort_asc_label", "sort_desc_label", "sort_clear_url", "text_filters",
            "checklist", "carry_params",
        }  # fmt: skip
        checklist_keys = {"param", "label", "searchable", "search", "options", "shown", "total", "truncated"}
        option_keys = {"value", "label", "count", "checked", "is_blank"}
        for column in COLUMN_KEYS:
            with self.subTest(column=column):
                menu = self.menu(column)
                self.assertEqual(menu["key"], column)
                self.assertLessEqual(expected, set(menu))
                if menu["checklist"] is not None:
                    self.assertLessEqual(checklist_keys, set(menu["checklist"]))
                    for option in menu["checklist"]["options"]:
                        self.assertLessEqual(option_keys, set(option))

    def test_query_counts(self):
        visible = self.visible()
        params = querydict({"status": "ACTIVE"})
        expected = {
            "name": 3, "owner": 3, "os": 3, "software": 3, "groups": 3,
            "type": 1, "status": 1, "activity": 1,
            "mac": 0,
        }  # fmt: skip
        for column, queries in expected.items():
            with self.subTest(column=column), self.assertNumQueries(queries):
                asset_filters.menu_context(column, params, visible)


class ListContextTests(AssetFilterTestCase):
    def test_columns_follow_the_table(self):
        columns = self.list_context()["columns"]
        self.assertEqual([column["key"] for column in columns], COLUMN_KEYS)
        expected = {
            "key", "label", "menu_url", "sortable", "sort_direction", "is_filtered", "filter_count", "filter_summary",
        }  # fmt: skip
        for column in columns:
            with self.subTest(column=column["key"]):
                self.assertLessEqual(expected, set(column))
                self.assertEqual(column["sortable"], column["key"] in SORTABLE_COLUMNS)
                self.assertEqual(
                    url_path(column["menu_url"]), reverse("inventory:asset-filter-menu", args=[column["key"]])
                )

    def test_unfiltered_list_has_no_active_filters(self):
        context = self.list_context()
        self.assertFalse(context["has_filters"])
        self.assertEqual(context["active_filters"], [])
        for column in context["columns"]:
            self.assertFalse(column["is_filtered"])
            self.assertEqual((column["filter_count"], column["filter_summary"]), (0, ""))
        directions = {column["key"]: column["sort_direction"] for column in context["columns"]}
        self.assertEqual(directions.pop("name"), "asc")
        self.assertEqual(set(directions.values()), {None})

    def test_sort_direction_is_shown_on_the_sorted_column(self):
        columns = {column["key"]: column for column in self.list_context(sort="-owner")["columns"]}
        self.assertEqual(columns["owner"]["sort_direction"], "desc")
        self.assertIsNone(columns["name"]["sort_direction"])

    def test_hostname_column_reports_search_and_tags(self):
        hostname = self.list_context(q="alpha", tag=self.lab.pk)["columns"][0]
        self.assertTrue(hostname["is_filtered"])
        self.assertEqual(hostname["filter_count"], 2)
        self.assertIn("alpha", hostname["filter_summary"])
        self.assertIn("lab", hostname["filter_summary"])

    def test_filter_count_is_the_number_of_selected_values(self):
        columns = {column["key"]: column for column in self.list_context(status=["ACTIVE", "STORED"])["columns"]}
        self.assertEqual(columns["status"]["filter_count"], 2)
        self.assertIn("Active", columns["status"]["filter_summary"])
        self.assertIn("Stored", columns["status"]["filter_summary"])
        self.assertFalse(columns["owner"]["is_filtered"])

    def test_active_filters_carry_human_readable_values(self):
        context = self.list_context(
            q="alpha",
            tag=self.lab.pk,
            asset_type="SERVER",
            owner=["none", self.admin.pk],
            status="ACTIVE",
            activity="week",
            os_family=self.ubuntu.pk,
            software=self.origin.pk,
            mac="aa:bb",
            group=self.group.pk,
        )
        chips = {chip["param"]: chip for chip in context["active_filters"]}
        self.assertEqual(
            {param: chip["display"] for param, chip in chips.items()},
            {
                "q": "alpha",
                "tag": "lab",
                "asset_type": "Server",
                "owner": "Unassigned, Ada Admin (list-admin@example.local)",
                "status": "Active",
                "activity": "This week",
                "os_family": "Linux | Ubuntu",
                "software": "OriginPro",
                "mac": "aa:bb",
                "group": "List Group",
            },
        )
        self.assertEqual(
            {param: chip["column"] for param, chip in chips.items()},
            {
                "q": "name", "tag": "name", "asset_type": "type", "owner": "owner", "status": "status",
                "activity": "activity", "os_family": "os", "software": "software", "mac": "mac", "group": "groups",
            },  # fmt: skip
        )
        self.assertTrue(context["has_filters"])

    def test_remove_url_drops_only_its_own_parameter(self):
        context = self.list_context(status="ACTIVE", owner="none", sort="-name", per_page=50, page=3, menu_q="x")
        chips = {chip["param"]: chip for chip in context["active_filters"]}
        self.assertEqual(set(chips), {"status", "owner"})
        self.assertEqual(url_path(chips["status"]["remove_url"]), reverse("inventory:asset-list"))
        self.assertEqual(
            url_query(chips["status"]["remove_url"]), {"owner": ["none"], "sort": ["-name"], "per_page": ["50"]}
        )
        self.assertEqual(
            url_query(chips["owner"]["remove_url"]), {"status": ["ACTIVE"], "sort": ["-name"], "per_page": ["50"]}
        )

    def test_built_urls_never_carry_page_or_menu_q(self):
        context = self.list_context(status="ACTIVE", owner="none", sort="-name", page=3, menu_q="x")
        urls = [context["clear_filters_url"]]
        urls += [chip["remove_url"] for chip in context["active_filters"]]
        urls += [column["menu_url"] for column in context["columns"]]
        for url in urls:
            with self.subTest(url=url):
                self.assertNotIn("page", url_query(url))
                self.assertNotIn("menu_q", url_query(url))

    def test_menu_url_carries_the_current_filters(self):
        columns = {column["key"]: column for column in self.list_context(owner="none", status="ACTIVE")["columns"]}
        self.assertEqual(url_query(columns["owner"]["menu_url"]), {"owner": ["none"], "status": ["ACTIVE"]})
        self.assertEqual(url_query(columns["mac"]["menu_url"]), {"owner": ["none"], "status": ["ACTIVE"]})

    def test_clear_filters_url_keeps_sort_and_page_size(self):
        context = self.list_context(status="ACTIVE", q="x", mac="aa", sort="-owner", per_page=50)
        self.assertEqual(url_query(context["clear_filters_url"]), {"sort": ["-owner"], "per_page": ["50"]})
        self.assertEqual(self.list_context(status="ACTIVE")["clear_filters_url"], reverse("inventory:asset-list"))

    def test_panel_carry_params_hold_what_the_panel_cannot_show(self):
        context = self.list_context(
            activity="week",
            software=self.origin.pk,
            mac="aa:bb",
            sort="-owner",
            per_page=50,
            page=2,
            status="ACTIVE",
            owner="none",
            q="alpha",
        )
        self.assertEqual(
            sorted(context["panel_carry_params"]),
            sorted(
                [
                    ("activity", "week"),
                    ("software", str(self.origin.pk)),
                    ("mac", "aa:bb"),
                    ("sort", "-owner"),
                    ("per_page", "50"),
                ]
            ),
        )

    def test_panel_carry_params_are_empty_by_default(self):
        self.assertEqual(self.list_context(status="ACTIVE", page=2)["panel_carry_params"], [])

    def test_none_labels(self):
        self.assertEqual(
            self.list_context()["none_labels"],
            {
                "owner": "Unassigned",
                "group": "No groups",
                "os_family": "No OS",
                "tag": "No tags",
                "software": "No software",
            },
        )

    def test_invalid_values_do_not_count_as_filters(self):
        context = self.list_context(tag="abc", owner="²", status="NOPE", activity="bogus")
        self.assertFalse(context["has_filters"])
        self.assertEqual(context["active_filters"], [])

    def test_mac_nonsense_is_an_active_removable_filter(self):
        context = self.list_context(mac="zz")
        self.assertTrue(context["has_filters"])
        self.assertEqual([chip["param"] for chip in context["active_filters"]], ["mac"])

    def test_panel_choices_are_not_narrowed_by_filters(self):
        context = self.list_context(owner=self.owner.pk, status="STORED", tag=self.lab.pk, q="nothing-matches")
        self.assertEqual(
            {user.email for user in context["owner_choices"]},
            {"list-owner@example.local", "list-admin@example.local"},
        )
        self.assertEqual({tag.name for tag in context["tag_choices"]}, {"lab", "critical"})
        self.assertEqual({group.name for group in context["group_choices"]}, {"List Group"})
        self.assertEqual({family.name for family in context["os_family_choices"]}, {"Windows 11", "Ubuntu"})

    def test_panel_choices_are_limited_to_visible_assets(self):
        admin_context = self.list_context()
        self.assertNotIn("hidden-owner@example.local", {user.email for user in admin_context["owner_choices"]})
        self.assertNotIn("secret", {tag.name for tag in admin_context["tag_choices"]})

        root_context = self.list_context(user=self.root)
        self.assertIn("hidden-owner@example.local", {user.email for user in root_context["owner_choices"]})
        self.assertIn("secret", {tag.name for tag in root_context["tag_choices"]})

    def test_hidden_values_are_shown_by_id_only(self):
        params = {"owner": self.hidden_owner.pk, "tag": self.secret.pk, "software": self.hidden_software.pk}
        admin_chips = {chip["param"]: chip["display"] for chip in self.list_context(**params)["active_filters"]}
        self.assertEqual(
            admin_chips,
            {
                "owner": f"#{self.hidden_owner.pk}",
                "tag": f"#{self.secret.pk}",
                "software": f"#{self.hidden_software.pk}",
            },
        )
        root_chips = {
            chip["param"]: chip["display"] for chip in self.list_context(user=self.root, **params)["active_filters"]
        }
        self.assertEqual(
            root_chips,
            {"owner": "Zed Hidden (hidden-owner@example.local)", "tag": "secret", "software": "HiddenSoft"},
        )


class AssetListViewTests(AssetFilterTestCase):
    """The list page over HTTP (renders asset_list.html and its ``asset-browser`` partial)."""

    def asset_names(self, **params):
        response = self.client.get("/asset/", params)
        self.assertEqual(response.status_code, 200)
        return [asset.name for asset in response.context["assets"]]

    def test_new_filters_reach_the_view(self):
        self.assertEqual(self.asset_names(activity="week"), ["alpha"])
        self.assertEqual(self.asset_names(software="none"), ["beta", "gamma"])
        self.assertEqual(self.asset_names(mac="AA-BB"), ["alpha"])
        self.assertEqual(self.asset_names(owner=["none", str(self.owner.pk)]), ["alpha", "beta"])

    def test_sort_reaches_the_view(self):
        self.assertEqual(self.asset_names(sort="-name"), ["gamma", "beta", "alpha"])
        self.assertEqual(self.asset_names(sort="owner"), ["gamma", "alpha", "beta"])

    def test_garbage_parameters_do_not_break_the_page(self):
        for params in (
            {"owner": "²"},
            {"owner": "1234567890123456789"},
            {"software": "abc"},
            {"sort": "bogus"},
            {"activity": "bogus"},
            {"per_page": "abc"},
        ):
            with self.subTest(params=params):
                response = self.client.get("/asset/", params)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context["paginator"].count, 3)

    def test_unknown_id_gives_an_empty_page(self):
        response = self.client.get("/asset/", {"owner": "999999"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["paginator"].count, 0)

    def test_context_keeps_old_keys_and_adds_new_ones(self):
        response = self.client.get("/asset/", {"owner": "none", "status": "STORED"})
        context = response.context
        for key in (
            "assets", "paginator", "page_obj", "total_filtered", "query", "per_page", "per_page_options",
            "status_filters", "owner_filters", "group_filters", "os_family_filters", "asset_type_filters",
            "tag_filters", "status_choices", "asset_type_choices", "owner_choices", "group_choices",
            "os_family_choices", "tag_choices", "has_filters", "page_query", "page_query_without_per_page",
            "can_edit", "can_create",
            "columns", "active_filters", "clear_filters_url", "none_labels", "panel_carry_params",
        ):  # fmt: skip
            with self.subTest(key=key):
                self.assertIn(key, context)
        # The raw selection, including the "none" sentinel, is what the panel selects render.
        self.assertEqual(context["owner_filters"], ["none"])
        self.assertEqual(context["status_filters"], ["STORED"])
        self.assertTrue(context["has_filters"])
        self.assertEqual(context["total_filtered"], 1)

    def test_page_query_drops_page_and_menu_q(self):
        response = self.client.get("/asset/", {"status": "ACTIVE", "page": "1", "menu_q": "x", "per_page": "50"})
        self.assertEqual(parse_qs(response.context["page_query"]), {"status": ["ACTIVE"], "per_page": ["50"]})
        self.assertEqual(parse_qs(response.context["page_query_without_per_page"]), {"status": ["ACTIVE"]})

    def test_out_of_range_page_shows_the_last_page(self):
        Asset.objects.bulk_create(
            Asset(name=f"bulk-{index:02d}", asset_type=Asset.AssetType.DEVICE, owner=self.admin)
            for index in range(30)
        )
        response = self.client.get("/asset/", {"page": "99"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["paginator"].num_pages, 2)
        self.assertEqual(response.context["page_obj"].number, 2)
        self.assertEqual(len(response.context["assets"]), 8)

        self.assertEqual(self.client.get("/asset/", {"page": "last"}).context["page_obj"].number, 2)
        self.assertEqual(self.client.get("/asset/", {"page": "abc"}).context["page_obj"].number, 1)
        # Narrowing the filter while on page 2 must not end in a 404.
        response = self.client.get("/asset/", {"page": "2", "status": "STORED"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([asset.name for asset in response.context["assets"]], ["beta"])

    def test_plain_request_returns_the_full_page(self):
        response = self.client.get("/asset/")
        self.assertContains(response, "<html")
        self.assertContains(response, 'id="asset-browser"')
        self.assertContains(response, f'id="asset-row-{self.alpha.pk}"')
        self.assertIn("HX-Request", response["Vary"])

    def test_htmx_request_returns_only_the_browser_fragment(self):
        response = self.client.get("/asset/", {"status": "ACTIVE"}, HTTP_HX_REQUEST="true")
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "<html")
        self.assertContains(response, 'id="asset-browser"')
        self.assertContains(response, f'id="asset-row-{self.alpha.pk}"')
        self.assertContains(response, f'id="asset-row-{self.gamma.pk}"')
        self.assertNotContains(response, f'id="asset-row-{self.beta.pk}"')
        self.assertIn("HX-Request", response["Vary"])

    def test_htmx_history_restore_returns_the_full_page(self):
        response = self.client.get("/asset/", HTTP_HX_REQUEST="true", HTTP_HX_HISTORY_RESTORE_REQUEST="true")
        self.assertContains(response, "<html")
        self.assertContains(response, 'id="asset-browser"')

    def test_hidden_assets_stay_hidden_in_both_variants(self):
        for extra in ({}, {"HTTP_HX_REQUEST": "true"}):
            with self.subTest(extra=extra):
                response = self.client.get("/asset/", **extra)
                self.assertNotContains(response, f'id="asset-row-{self.delta.pk}"')
                self.assertNotContains(response, "hidden-owner@example.local")

    def test_hidden_owner_id_in_the_url_does_not_reveal_the_owner(self):
        for extra in ({}, {"HTTP_HX_REQUEST": "true"}):
            with self.subTest(extra=extra):
                response = self.client.get("/asset/", {"owner": str(self.hidden_owner.pk)}, **extra)
                self.assertEqual(response.status_code, 200)
                self.assertNotContains(response, "hidden-owner@example.local")
                self.assertNotContains(response, "Zed Hidden")

    def test_anonymous_user_is_sent_to_login(self):
        # An HTMX request gets 401 + HX-Refresh instead, see AssetListHardeningTests.
        self.client.logout()
        response = self.client.get("/asset/")
        self.assertEqual(response.status_code, 302)
        self.assertIn(str(settings.LOGIN_URL), response["Location"])


class AssetExportFilterTests(AssetFilterTestCase):
    def export_names(self, **params):
        response = self.client.get("/asset/export/", {"format": "csv", **params})
        self.assertEqual(response.status_code, 200)
        rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
        self.assertEqual(rows[0][0], "Hostname")
        return [row[0] for row in rows[1:]]

    def test_export_keeps_the_default_order(self):
        self.assertEqual(self.export_names(), ["alpha", "beta", "gamma"])

    def test_export_honours_the_activity_filter(self):
        self.assertEqual(self.export_names(activity="week"), ["alpha"])

    def test_export_honours_the_none_sentinel(self):
        self.assertEqual(self.export_names(owner="none"), ["beta"])
        self.assertEqual(self.export_names(software="none"), ["beta", "gamma"])

    def test_export_honours_the_mac_filter(self):
        self.assertEqual(self.export_names(mac="aa-bb"), ["alpha"])

    def test_export_honours_the_sort(self):
        self.assertEqual(self.export_names(sort="-name"), ["gamma", "beta", "alpha"])
        self.assertEqual(self.export_names(sort="owner"), ["gamma", "alpha", "beta"])

    def test_export_combines_filter_and_sort(self):
        self.assertEqual(self.export_names(status="ACTIVE", sort="-name"), ["gamma", "alpha"])

    def test_export_ignores_page_parameters(self):
        self.assertEqual(self.export_names(page="5", per_page="25", menu_q="x"), ["alpha", "beta", "gamma"])


class AssetFilterMenuViewTests(AssetFilterTestCase):
    """The lazy menu endpoint over HTTP (renders partials/asset_filter_menu.html)."""

    def menu_url(self, column):
        return reverse("inventory:asset-filter-menu", args=[column])

    def test_url(self):
        self.assertEqual(self.menu_url("owner"), "/asset/filter-menu/owner/")

    def test_every_column_returns_a_fragment(self):
        for column in COLUMN_KEYS:
            with self.subTest(column=column):
                response = self.client.get(self.menu_url(column), {"status": "ACTIVE"})
                self.assertEqual(response.status_code, 200)
                self.assertNotContains(response, "<html")
                self.assertEqual(response.context["menu"]["key"], column)

    def test_fragment_is_the_same_for_htmx_and_plain_requests(self):
        plain = self.client.get(self.menu_url("status"))
        htmx = self.client.get(self.menu_url("status"), HTTP_HX_REQUEST="true")
        self.assertEqual(htmx.status_code, 200)
        self.assertNotContains(htmx, "<html")
        self.assertEqual(
            plain.context["menu"]["checklist"]["options"], htmx.context["menu"]["checklist"]["options"]
        )

    def test_unknown_column_is_not_found(self):
        self.assertEqual(self.client.get("/asset/filter-menu/bogus/").status_code, 404)

    def test_post_is_not_allowed(self):
        self.assertEqual(self.client.post(self.menu_url("owner")).status_code, 405)

    def test_anonymous_user_is_sent_to_login(self):
        self.client.logout()
        response = self.client.get(self.menu_url("owner"))
        self.assertEqual(response.status_code, 302)
        self.assertIn(str(settings.LOGIN_URL), response["Location"])

    def test_request_parameters_are_the_ticks(self):
        response = self.client.get(self.menu_url("status"), {"status": "STORED", "owner": "none"})
        options = {option["value"]: option for option in response.context["menu"]["checklist"]["options"]}
        self.assertEqual({value for value, option in options.items() if option["checked"]}, {"STORED"})
        self.assertEqual(response.context["menu"]["carry_params"], [("owner", "none")])

    def test_narrowing_keeps_ticked_values_and_clean_carry_params(self):
        response = self.client.get(
            self.menu_url("software"),
            {"menu_q": "zzz", "software": str(self.origin.pk), "status": "ACTIVE", "page": "3"},
        )
        menu = response.context["menu"]
        self.assertEqual([option["label"] for option in menu["checklist"]["options"]], ["OriginPro"])
        self.assertTrue(menu["checklist"]["options"][0]["checked"])
        self.assertEqual(menu["checklist"]["search"], "zzz")
        self.assertEqual(menu["carry_params"], [("status", "ACTIVE")])

    def test_options_come_only_from_the_users_visible_assets(self):
        response = self.client.get(self.menu_url("software"))
        labels = [option["label"] for option in response.context["menu"]["checklist"]["options"]]
        self.assertIn("OriginPro", labels)
        self.assertNotIn("HiddenSoft", labels)
        self.assertNotContains(response, "HiddenSoft")

        response = self.client.get(self.menu_url("owner"), {"owner": str(self.hidden_owner.pk)})
        self.assertNotContains(response, "hidden-owner@example.local")
        self.assertNotContains(response, "Zed Hidden")

        self.client.force_login(self.root)
        response = self.client.get(self.menu_url("software"))
        labels = [option["label"] for option in response.context["menu"]["checklist"]["options"]]
        self.assertIn("HiddenSoft", labels)

    def test_asset_owner_gets_only_their_own_values(self):
        self.client.force_login(self.owner)
        response = self.client.get(self.menu_url("status"))
        options = response.context["menu"]["checklist"]["options"]
        self.assertEqual([(option["value"], option["count"]) for option in options], [("ACTIVE", 1)])

        response = self.client.get(self.menu_url("owner"))
        values = [option["value"] for option in response.context["menu"]["checklist"]["options"]]
        self.assertEqual(values, [str(self.owner.pk)])


class AssetCellFilterTests(AssetFilterTestCase):
    """Clicking a value in a table cell filters the list by it (inventory:asset-cell-filter)."""

    LIST = "http://testserver/asset/"

    def cell_url(self, param, value):
        return reverse("inventory:asset-cell-filter", args=[param, value])

    def test_url(self):
        self.assertEqual(self.cell_url("group", self.group.pk), f"/asset/filter-by/group/{self.group.pk}/")

    def test_click_from_another_page_filters_by_that_value_only(self):
        response = self.client.get(
            self.cell_url("group", self.group.pk), HTTP_REFERER="http://testserver/user/1/?status=ACTIVE"
        )
        self.assertRedirects(response, f"/asset/?group={self.group.pk}", fetch_redirect_response=False)

    def test_htmx_click_on_the_list_keeps_the_other_filters(self):
        current = f"{self.LIST}?status=ACTIVE&group=999&sort=-owner&per_page=50&page=3&menu_q=x"
        response = self.client.get(
            self.cell_url("group", self.group.pk), HTTP_HX_REQUEST="true", HTTP_HX_CURRENT_URL=current
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(url_path(response["Location"]), "/asset/")
        self.assertEqual(
            url_query(response["Location"]),
            {"group": [str(self.group.pk)], "status": ["ACTIVE"], "sort": ["-owner"], "per_page": ["50"]},
        )

    def test_plain_link_on_the_list_uses_the_referer(self):
        response = self.client.get(self.cell_url("activity", "week"), HTTP_REFERER=f"{self.LIST}?q=alpha")
        self.assertEqual(url_query(response["Location"]), {"activity": ["week"], "q": ["alpha"]})

    def test_none_sentinel_and_invalid_value(self):
        response = self.client.get(self.cell_url("owner", "none"))
        self.assertRedirects(response, "/asset/?owner=none", fetch_redirect_response=False)
        response = self.client.get(self.cell_url("status", "BOGUS"))
        self.assertRedirects(response, "/asset/", fetch_redirect_response=False)

    def test_only_value_filters_can_be_set(self):
        for param in ("mac", "q", "sort", "page", "bogus"):
            self.assertEqual(self.client.get(self.cell_url(param, "x")).status_code, 404, param)

    def test_anonymous_user_is_sent_to_login(self):
        self.client.logout()
        response = self.client.get(self.cell_url("group", self.group.pk))
        self.assertEqual(response.status_code, 302)
        self.assertIn(settings.LOGIN_URL, response["Location"])

    def test_htmx_click_ends_in_the_filtered_fragment(self):
        response = self.client.get(
            self.cell_url("tag", self.lab.pk), HTTP_HX_REQUEST="true", HTTP_HX_CURRENT_URL=self.LIST, follow=True
        )
        self.assertNotContains(response, "<html")
        self.assertContains(response, f'id="asset-row-{self.alpha.pk}"')
        self.assertNotContains(response, f'id="asset-row-{self.beta.pk}"')
        self.assertEqual(response["HX-Push-Url"], f"/asset/?tag={self.lab.pk}")

    def test_list_rows_link_every_value_to_its_filter(self):
        response = self.client.get("/asset/", {"q": "alpha"})
        values = {
            "tag": self.lab.pk,
            "asset_type": "DEVICE",
            "owner": self.owner.pk,
            "status": "ACTIVE",
            "activity": "week",
            "os_family": self.windows.pk,
            "software": self.origin.pk,
            "group": self.group.pk,
        }
        for param, value in values.items():
            self.assertContains(response, f'href="{self.cell_url(param, value)}" hx-boost="true"', msg_prefix=param)
        # The owner's name filters; the icon next to it still opens the user page.
        self.assertContains(response, f'href="/user/{self.owner.pk}/"')

    def test_blank_cells_link_to_the_none_filter(self):
        response = self.client.get("/asset/", {"q": "gamma"})
        for param in ("os_family", "software", "group"):
            self.assertContains(response, f'href="{self.cell_url(param, "none")}" hx-boost="true"', msg_prefix=param)
        response = self.client.get("/asset/", {"q": "beta"})
        self.assertContains(response, f'href="{self.cell_url("owner", "none")}" hx-boost="true"')

    def test_other_pages_get_plain_links(self):
        self.client.force_login(self.root)
        response = self.client.get(f"/user/{self.owner.pk}/")
        self.assertContains(response, f'href="{self.cell_url("group", self.group.pk)}"')
        self.assertNotContains(response, "hx-boost")
        # ... and the table keeps its plain header there.
        self.assertNotContains(response, "popovertarget")

    def test_row_rerendered_by_htmx_knows_where_it_is_shown(self):
        url = f"/asset/{self.alpha.pk}/row/?mode=collapsed"
        on_list = self.client.get(url, HTTP_HX_REQUEST="true", HTTP_HX_CURRENT_URL=f"{self.LIST}?status=ACTIVE")
        self.assertContains(on_list, 'hx-boost="true" hx-target="#asset-browser"')
        elsewhere = self.client.get(url, HTTP_HX_REQUEST="true", HTTP_HX_CURRENT_URL="http://testserver/user/1/")
        self.assertNotContains(elsewhere, "hx-boost")
        self.assertContains(elsewhere, 'href="/asset/filter-by/')

    def test_location_links_to_its_page(self):
        location = Location.objects.create(name="Lab 1", slug="lab-1")
        self.alpha.location = location
        self.alpha.save()
        response = self.client.get("/asset/", {"q": "alpha"})
        self.assertContains(response, f'href="/locations/{location.pk}/lab-1/"')

    def test_activity_code_matches_the_filter_codes(self):
        codes = {code for code, _label in asset_filters.ACTIVITY_CHOICES}
        for asset, expected in ((self.alpha, "week"), (self.beta, "month"), (self.gamma, "unknown")):
            annotate_asset_for_table(asset, now=self.now)
            self.assertEqual(asset.activity_code, expected)
            self.assertIn(asset.activity_code, codes)



class AssetListHardeningTests(AssetFilterTestCase):
    """Expired sessions, hostile input and the URL the list pushes into the address bar."""

    def test_expired_session_reloads_the_page_instead_of_swapping_the_login_form(self):
        self.client.logout()
        urls = (
            "/asset/",
            reverse("inventory:asset-filter-menu", args=["owner"]),
            reverse("inventory:asset-cell-filter", args=["status", "ACTIVE"]),
        )
        for url in urls:
            with self.subTest(url=url):
                response = self.client.get(url, HTTP_HX_REQUEST="true")
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response["HX-Refresh"], "true")

    def test_nul_bytes_are_ignored(self):
        requests = (
            ("/asset/", {"q": "a\x00b"}),
            ("/asset/", {"mac": "\x00", "owner": "\x00"}),
            ("/asset/export/", {"format": "csv", "q": "\x00"}),
            (reverse("inventory:asset-filter-menu", args=["owner"]), {"menu_q": "\x00"}),
            (reverse("inventory:asset-filter-menu", args=["name"]), {"q": "\x00", "menu_q": "\x00"}),
        )
        for url, params in requests:
            with self.subTest(url=url, params=params):
                self.assertEqual(self.client.get(url, params).status_code, 200)

    def test_malformed_referring_url_is_ignored(self):
        url = reverse("inventory:asset-cell-filter", args=["status", "ACTIVE"])
        for header in ("HTTP_REFERER", "HTTP_HX_CURRENT_URL"):
            with self.subTest(header=header):
                response = self.client.get(url, **{header: "http://["})
                self.assertRedirects(response, "/asset/?status=ACTIVE", fetch_redirect_response=False)
        response = self.client.get(
            f"/asset/{self.alpha.pk}/row/?mode=collapsed", HTTP_HX_REQUEST="true", HTTP_HX_CURRENT_URL="http://["
        )
        self.assertEqual(response.status_code, 200)

    def test_pushed_url_is_the_validated_state(self):
        params = {
            "q": "",
            "owner": "abc",
            "foo": "bar",
            "menu_q": "x",
            "status": "ACTIVE",
            "per_page": "7",
            "page": "99",
        }
        response = self.client.get("/asset/", params, HTTP_HX_REQUEST="true")
        self.assertEqual(response["HX-Push-Url"], "/asset/?status=ACTIVE")

    def test_pushed_url_names_the_shown_page(self):
        Asset.objects.bulk_create(
            Asset(name=f"bulk-{index:02d}", asset_type=Asset.AssetType.DEVICE) for index in range(30)
        )
        self.client.force_login(self.root)
        for page in ("2", "99"):
            with self.subTest(page=page):
                response = self.client.get("/asset/", {"page": page}, HTTP_HX_REQUEST="true")
                self.assertEqual(response["HX-Push-Url"], "/asset/?page=2")
        response = self.client.get("/asset/", {"page": "1", "per_page": "50"}, HTTP_HX_REQUEST="true")
        self.assertEqual(response["HX-Push-Url"], "/asset/?per_page=50")

    def test_unsupported_page_size_falls_back_to_the_default(self):
        for value in ("7", "25", "\u00b2", "9999"):
            with self.subTest(per_page=value):
                response = self.client.get("/asset/", {"per_page": value})
                self.assertEqual(response.context["per_page"], 25)
                self.assertEqual(response.context["page_query"], "")
        response = self.client.get("/asset/", {"per_page": "50"})
        self.assertEqual(response.context["per_page"], 50)

    def test_menu_form_carries_the_other_filters(self):
        response = self.client.get(reverse("inventory:asset-filter-menu", args=["owner"]), {"status": "ACTIVE"})
        self.assertContains(response, '<input type="hidden" name="status" value="ACTIVE">', html=True)
        self.assertContains(response, 'id="col-menu-form-owner"')
        response = self.client.get(reverse("inventory:asset-filter-menu", args=["name"]), {"q": "alp"})
        self.assertContains(response, 'form="col-menu-form-name"')
        self.assertContains(response, 'value="alp"')

