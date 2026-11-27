from django.contrib.auth import get_user_model
from django.test import TestCase

from inventory.models import Asset, AssetOS, NetworkInterface, OrganizationalGroup, OSFamily, Port

User = get_user_model()


class PageRoutingTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="viewer", email="viewer@example.local", password="x")
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
        self.owner = User.objects.create_user(
            username="owner-page",
            email="owner-page@example.local",
            password="x",
        )
        self.group = OrganizationalGroup.objects.create(name="Page Group")
        self.group.members.add(self.user)
        self.group.admins.add(self.user)
        self.asset = Asset.objects.create(name="page-asset-1", owner=self.owner, asset_type=Asset.AssetType.COMPUTER)
        self.asset.groups.add(self.group)
        self.owned_asset = Asset.objects.create(
            name="page-owned-asset",
            owner=self.user,
            asset_type=Asset.AssetType.COMPUTER,
        )
        self.hidden_asset = Asset.objects.create(
            name="page-hidden-asset",
            owner=self.owner,
            asset_type=Asset.AssetType.COMPUTER,
        )
        self.family = OSFamily.objects.create(family=OSFamily.FamilyType.WINDOWS, name="Windows 11 Pro")
        self.version = "24H2"

    def test_home_contains_statistics_cards(self):
        self.client.force_login(self.user)
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Dashboard")
        self.assertContains(response, "Total Assets")
        self.assertContains(response, "viewer@example.local")
        self.assertNotContains(response, ">Admin<", html=False)

    def test_asset_list_is_available_on_asset_path(self):
        self.client.force_login(self.user)
        response = self.client.get("/asset/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Assets")
        self.assertContains(response, self.asset.name)
        self.assertContains(response, self.owned_asset.name)
        self.assertNotContains(response, self.hidden_asset.name)
        self.assertNotContains(response, "Quick Add Computer")

    def test_asset_list_filters_by_query_and_status(self):
        self.client.force_login(self.user)
        response = self.client.get("/asset/?q=owned&status=ACTIVE")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.owned_asset.name)
        self.assertNotContains(response, self.asset.name)

    def test_asset_list_filters_by_multiple_groups(self):
        second_group = OrganizationalGroup.objects.create(name="Second Page Group")
        second_group.members.add(self.user)
        second_group.admins.add(self.user)
        second_asset = Asset.objects.create(
            name="page-second-group-asset",
            owner=self.owner,
            asset_type=Asset.AssetType.COMPUTER,
        )
        second_asset.groups.add(second_group)

        self.client.force_login(self.user)
        response = self.client.get("/asset/", data={"group": [str(self.group.id), str(second_group.id)]})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.asset.name)
        self.assertContains(response, second_asset.name)

    def test_asset_list_filters_by_multiple_os_families(self):
        second_family = OSFamily.objects.create(family=OSFamily.FamilyType.LINUX, name="Ubuntu")
        second_asset = Asset.objects.create(
            name="page-ubuntu-asset",
            owner=self.owner,
            asset_type=Asset.AssetType.COMPUTER,
        )
        second_asset.groups.add(self.group)
        AssetOS.objects.create(asset=self.asset, family=self.family, version=self.version)
        AssetOS.objects.create(asset=second_asset, family=second_family)

        self.client.force_login(self.user)
        response = self.client.get(
            "/asset/",
            data={"os_family": [str(self.family.id), str(second_family.id)]},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.asset.name)
        self.assertContains(response, second_asset.name)

    def test_asset_list_shows_mac_preview_with_extra_badge(self):
        NetworkInterface.objects.create(
            asset=self.asset,
            identifier="eth0-preview",
        )
        NetworkInterface.objects.create(
            asset=self.asset,
            identifier="eth1-preview",
        )
        NetworkInterface.objects.create(
            asset=self.asset,
            identifier="eth2-preview",
        )
        for idx, interface in enumerate(NetworkInterface.objects.filter(asset=self.asset).order_by("identifier")):
            interface.mac_address = f"aa:bb:cc:11:22:{33 + idx:02d}"
            interface.save(update_fields=["mac_address"])

        self.client.force_login(self.user)
        response = self.client.get("/asset/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "aa:bb:cc:11:22:33")
        self.assertContains(response, "aa:bb:cc:11:22:34")
        self.assertContains(response, "+2")

    def test_staff_user_list_is_scoped_and_available(self):
        grouped_user = User.objects.create_user(
            username="grouped-user",
            email="grouped-user@example.local",
            password="x",
        )
        self.group.members.add(grouped_user)
        self.client.force_login(self.user)
        response = self.client.get("/user/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.user.email)
        self.assertContains(response, grouped_user.email)
        self.assertNotContains(response, self.owner.email)

    def test_non_staff_user_sees_only_profile(self):
        member = User.objects.create_user(
            username="member-profile",
            email="member-profile@example.local",
            password="x",
        )
        self.client.force_login(member)
        response = self.client.get("/user/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Your profile")
        self.assertContains(response, member.email)
        self.assertNotContains(response, self.user.email)
        self.assertNotContains(response, ">Admin<", html=False)

    def test_user_detail_exists_and_is_scoped(self):
        grouped_user = User.objects.create_user(
            username="grouped-detail",
            email="grouped-detail@example.local",
            password="x",
        )
        self.group.members.add(grouped_user)
        self.client.force_login(self.user)
        response = self.client.get(f"/user/{grouped_user.id}/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, grouped_user.email)

        hidden_user = User.objects.create_user(
            username="hidden-detail",
            email="hidden-detail@example.local",
            password="x",
        )
        hidden_response = self.client.get(f"/user/{hidden_user.id}/")
        self.assertEqual(hidden_response.status_code, 404)

    def test_asset_detail_exists_on_asset_id_path(self):
        self.client.force_login(self.user)
        response = self.client.get(f"/asset/{self.asset.id}/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.asset.name)

    def test_assets_legacy_path_redirects_to_new_list(self):
        self.client.force_login(self.user)
        response = self.client.get("/assets/")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/asset/", response.headers["Location"])

    def test_edit_view_updates_asset_and_os_features(self):
        self.client.force_login(self.user)
        response = self.client.post(
            f"/asset/{self.asset.id}/edit/",
            data={
                "asset-name": "page-asset-1-updated",
                "asset-asset_type": Asset.AssetType.COMPUTER,
                "asset-owner": self.owner.id,
                "asset-status": Asset.Status.ACTIVE,
                "asset-groups": [self.group.id],
                "asset-asset_tag": "TAG-1",
                "asset-serial_number": "SER-1",
                "asset-manufacturer": "Dell",
                "asset-model": "Latitude",
                "asset-notes": "updated",
            },
        )
        self.assertEqual(response.status_code, 302)
        # OS records are managed by their own endpoint, not by the asset edit form.
        os_response = self.client.post(
            f"/asset/{self.asset.id}/os/add/",
            data={
                "os-new-family": self.family.id,
                "os-new-version": self.version,
                "os-new-patch_level": "2026-02 CU",
                "os-new-installed_on": "2026-02-01",
                "os-new-support_state": AssetOS.SupportState.SUPPORTED,
                "os-new-auto_updates_enabled": "on",
            },
        )
        self.assertEqual(os_response.status_code, 302)
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.name, "page-asset-1-updated")
        self.assertEqual(self.asset.asset_os.family_id, self.family.id)
        self.assertEqual(self.asset.asset_os.version, self.version)
        self.assertEqual(self.asset.asset_os.patch_level, "2026-02 CU")

    def test_can_create_port_and_interface_under_port(self):
        self.client.force_login(self.user)
        response = self.client.post(
            f"/asset/{self.asset.id}/port/add/",
            data={
                "port-name": "WIFI",
                "port-port_kind": Port.PortKind.WIFI,
                "port-notes": "wireless adapter",
            },
        )
        self.assertEqual(response.status_code, 302)
        port = Port.objects.get(asset=self.asset, name="WIFI")
        interface_response = self.client.post(
            f"/asset/{self.asset.id}/port/{port.id}/interface/add/",
            data={
                f"iface-{port.id}-identifier": "wlan0",
                f"iface-{port.id}-mac_address": "aa:bb:cc:11:22:33",
                f"iface-{port.id}-notes": "wifi interface",
            },
        )
        self.assertEqual(interface_response.status_code, 302)
        interface = NetworkInterface.objects.get(asset=self.asset, identifier="wlan0")
        self.assertEqual(interface.port_id, port.id)

    def test_can_deactivate_interface_and_port_without_delete(self):
        self.client.force_login(self.user)
        port = Port.objects.get(asset=self.asset, name="LAN")
        interface = NetworkInterface.objects.get(asset=self.asset, identifier="lan")

        interface_response = self.client.post(
            f"/asset/{self.asset.id}/port/{port.id}/interface/{interface.id}/update/",
            data={
                f"iface-row-{interface.id}-identifier": interface.identifier,
                f"iface-row-{interface.id}-mac_address": interface.mac_address or "",
                f"iface-row-{interface.id}-notes": interface.notes,
                "action": "deactivate",
            },
        )
        self.assertEqual(interface_response.status_code, 302)
        interface.refresh_from_db()
        self.assertFalse(interface.active)

        port_response = self.client.post(
            f"/asset/{self.asset.id}/port/{port.id}/update/",
            data={
                f"port-row-{port.id}-name": port.name,
                f"port-row-{port.id}-port_kind": port.port_kind,
                f"port-row-{port.id}-notes": port.notes,
                "action": "deactivate",
            },
        )
        self.assertEqual(port_response.status_code, 302)
        port.refresh_from_db()
        self.assertFalse(port.active)


class AssetCheckTests(TestCase):
    def setUp(self):
        self.member = User.objects.create_user(username="check-member", email="check-member@example.local", password="x")
        self.outsider = User.objects.create_user(username="check-outsider", email="check-out@example.local", password="x")
        self.owner = User.objects.create_user(username="check-owner", email="check-owner@example.local", password="x")
        self.group = OrganizationalGroup.objects.create(name="Check Group")
        self.group.members.add(self.member)
        self.asset = Asset.objects.create(
            name="check-asset", asset_type=Asset.AssetType.COMPUTER, owner=self.owner
        )
        self.asset.groups.add(self.group)

    def test_owner_can_check_visible_asset(self):
        self.client.force_login(self.owner)
        response = self.client.post(f"/asset/{self.asset.pk}/check/")
        self.assertRedirects(response, f"/asset/{self.asset.pk}/", fetch_redirect_response=False)
        self.asset.refresh_from_db()
        self.assertIsNotNone(self.asset.last_checked_at)
        self.assertEqual(self.asset.last_checked_by, self.owner)
        self.assertEqual(self.asset.last_check_source, Asset.CheckSource.MANUAL)

    def test_group_member_cannot_check_asset(self):
        # Assets are visible to their owner and to group admins, not to plain group members.
        self.client.force_login(self.member)
        response = self.client.post(f"/asset/{self.asset.pk}/check/")
        self.assertEqual(response.status_code, 404)
        self.asset.refresh_from_db()
        self.assertIsNone(self.asset.last_checked_at)

    def test_check_requires_post(self):
        self.client.force_login(self.member)
        response = self.client.get(f"/asset/{self.asset.pk}/check/")
        self.assertEqual(response.status_code, 405)

    def test_user_cannot_check_invisible_asset(self):
        self.client.force_login(self.outsider)
        response = self.client.post(f"/asset/{self.asset.pk}/check/")
        self.assertEqual(response.status_code, 404)
        self.asset.refresh_from_db()
        self.assertIsNone(self.asset.last_checked_at)

    def test_entra_sync_marks_asset_checked(self):
        from inventory.tasks import _update_asset_entra_metadata

        _update_asset_entra_metadata(self.asset, {"id": "entra-123", "display_name": "check-asset"})
        self.asset.refresh_from_db()
        self.assertIsNotNone(self.asset.last_checked_at)
        self.assertIsNone(self.asset.last_checked_by)
        self.assertEqual(self.asset.last_check_source, Asset.CheckSource.ENTRA)


class AssetTableRowTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(username="row-admin", email="row-admin@example.local", password="x")
        self.member = User.objects.create_user(username="row-member", email="row-member@example.local", password="x")
        self.outsider = User.objects.create_user(username="row-out", email="row-out@example.local", password="x")
        self.owner = User.objects.create_user(username="row-owner", email="row-owner@example.local", password="x")
        self.group = OrganizationalGroup.objects.create(name="Row Group")
        self.group.admins.add(self.admin)
        self.group.members.add(self.member)
        self.asset = Asset.objects.create(
            name="row-asset", asset_type=Asset.AssetType.COMPUTER, manufacturer="Dell", owner=self.owner
        )
        self.asset.groups.add(self.group)
        self.url = f"/asset/{self.asset.pk}/row/"

    def _post_data(self, **overrides):
        prefix = f"row-{self.asset.pk}"
        data = {
            f"{prefix}-name": "row-asset-renamed",
            f"{prefix}-asset_type": Asset.AssetType.NOTEBOOK,
            f"{prefix}-status": Asset.Status.ACTIVE,
            f"{prefix}-manufacturer": "Lenovo",
        }
        data.update(overrides)
        return data

    def test_asset_list_renders_expand_toggle(self):
        self.client.force_login(self.owner)
        response = self.client.get("/asset/")
        self.assertContains(response, f'id="asset-row-{self.asset.pk}"')
        self.assertContains(response, f"{self.url}?mode=view")

    def test_expanded_row_shows_details_and_edit_for_admin(self):
        self.client.force_login(self.admin)
        response = self.client.get(f"{self.url}?mode=view")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Dell")
        self.assertContains(response, f"{self.url}?mode=edit")

    def test_expanded_row_hides_edit_for_owner(self):
        self.client.force_login(self.owner)
        response = self.client.get(f"{self.url}?mode=view")
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, f"{self.url}?mode=edit")

    def test_owner_cannot_open_edit_form_or_save(self):
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(f"{self.url}?mode=edit").status_code, 403)
        self.assertEqual(self.client.post(self.url, self._post_data()).status_code, 403)
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.name, "row-asset")

    def test_group_member_gets_404(self):
        # Assets are visible to their owner and to group admins, not to plain group members.
        self.client.force_login(self.member)
        self.assertNotContains(self.client.get("/asset/"), f'id="asset-row-{self.asset.pk}"')
        self.assertEqual(self.client.get(f"{self.url}?mode=view").status_code, 404)
        self.assertEqual(self.client.post(self.url, self._post_data()).status_code, 404)
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.name, "row-asset")

    def test_outsider_gets_404(self):
        self.client.force_login(self.outsider)
        self.assertEqual(self.client.get(f"{self.url}?mode=view").status_code, 404)

    def test_admin_can_save_inline_edit(self):
        self.client.force_login(self.admin)
        response = self.client.post(self.url, self._post_data())
        self.assertEqual(response.status_code, 200)
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.name, "row-asset-renamed")
        self.assertEqual(self.asset.manufacturer, "Lenovo")
        self.assertEqual(self.asset.asset_type, Asset.AssetType.NOTEBOOK)
        # groups are not part of the inline form and must be preserved
        self.assertEqual(list(self.asset.groups.all()), [self.group])
        self.assertContains(response, f"{self.url}?mode=edit")

    def test_invalid_inline_edit_returns_form_with_errors(self):
        self.client.force_login(self.admin)
        prefix = f"row-{self.asset.pk}"
        response = self.client.post(self.url, self._post_data(**{f"{prefix}-status": "BOGUS"}))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "text-red-600")
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.name, "row-asset")

    def test_htmx_check_returns_row(self):
        self.client.force_login(self.owner)
        response = self.client.post(f"/asset/{self.asset.pk}/check/", HTTP_HX_REQUEST="true")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'id="asset-row-{self.asset.pk}"')
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.last_checked_by, self.owner)


class AssetQuickEditDefaultInterfaceTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(username="iface-admin", email="iface-admin@example.local", password="x")
        self.group = OrganizationalGroup.objects.create(name="Iface Group")
        self.group.admins.add(self.admin)
        # COMPUTER assets get a default "lan" interface from the post_save signal
        self.asset = Asset.objects.create(name="iface-asset", asset_type=Asset.AssetType.COMPUTER)
        self.asset.groups.add(self.group)
        self.url = f"/asset/{self.asset.pk}/row/"
        self.prefix = f"row-{self.asset.pk}"
        self.client.force_login(self.admin)

    def _post(self, **extra):
        data = {
            f"{self.prefix}-name": self.asset.name,
            f"{self.prefix}-asset_type": self.asset.asset_type,
            f"{self.prefix}-status": Asset.Status.ACTIVE,
        }
        data.update({f"{self.prefix}-{key}": value for key, value in extra.items()})
        return self.client.post(self.url, data)

    def test_edit_form_contains_default_interface_fields(self):
        response = self.client.get(f"{self.url}?mode=edit")
        self.assertContains(response, f'name="{self.prefix}-ethernet_mac"')
        self.assertContains(response, f'name="{self.prefix}-wifi_mac"')

    def test_sets_mac_on_existing_ethernet_and_creates_wifi(self):
        response = self._post(ethernet_mac="AA-BB-CC-DD-EE-01", wifi_mac="aa:bb:cc:dd:ee:02")
        self.assertEqual(response.status_code, 200)
        lan = NetworkInterface.objects.get(asset=self.asset, identifier="lan")
        self.assertEqual(lan.mac_address, "aa:bb:cc:dd:ee:01")
        wifi = NetworkInterface.objects.get(asset=self.asset, identifier="wifi")
        self.assertEqual(wifi.mac_address, "aa:bb:cc:dd:ee:02")
        self.assertEqual(wifi.port.port_kind, Port.PortKind.WIFI)
        self.assertEqual(self.asset.interfaces.count(), 2)

    def test_clearing_mac_keeps_interface(self):
        self._post(ethernet_mac="aa:bb:cc:dd:ee:01")
        self._post(ethernet_mac="")
        lan = NetworkInterface.objects.get(asset=self.asset, identifier="lan")
        self.assertIsNone(lan.mac_address)
        self.assertTrue(lan.active)

    def test_empty_wifi_does_not_create_interface(self):
        self._post(ethernet_mac="", wifi_mac="")
        self.assertFalse(NetworkInterface.objects.filter(asset=self.asset, identifier="wifi").exists())

    def test_duplicate_mac_is_rejected(self):
        other = Asset.objects.create(name="other", asset_type=Asset.AssetType.DEVICE)
        NetworkInterface.objects.create(asset=other, identifier="eth0", mac_address="aa:bb:cc:dd:ee:09")
        response = self._post(ethernet_mac="aa:bb:cc:dd:ee:09")
        self.assertContains(response, "already used by other:eth0")
        lan = NetworkInterface.objects.get(asset=self.asset, identifier="lan")
        self.assertIsNone(lan.mac_address)

    def test_same_mac_for_both_is_rejected(self):
        response = self._post(ethernet_mac="aa:bb:cc:dd:ee:01", wifi_mac="aa:bb:cc:dd:ee:01")
        self.assertContains(response, "must differ")

    def test_unchanged_mac_does_not_revoke_approval(self):
        from inventory.models import NetworkApprovalRequest

        self._post(ethernet_mac="aa:bb:cc:dd:ee:01")
        approval = NetworkApprovalRequest.objects.create(
            asset=self.asset,
            requested_by=self.admin,
            status=NetworkApprovalRequest.Status.APPROVED,
        )
        self._post(ethernet_mac="aa:bb:cc:dd:ee:01", notes="only notes changed")
        approval.refresh_from_db()
        self.assertEqual(approval.status, NetworkApprovalRequest.Status.APPROVED)


class AssetSoftwareTests(TestCase):
    def setUp(self):
        from inventory.models import SoftwareCategory

        self.admin = User.objects.create_user(username="sw-admin", email="sw-admin@example.local", password="x")
        self.member = User.objects.create_user(username="sw-member", email="sw-member@example.local", password="x")
        self.outsider = User.objects.create_user(username="sw-out", email="sw-out@example.local", password="x")
        self.owner = User.objects.create_user(username="sw-owner", email="sw-owner@example.local", password="x")
        self.group = OrganizationalGroup.objects.create(name="SW Group")
        self.group.admins.add(self.admin)
        self.group.members.add(self.member)
        self.asset = Asset.objects.create(name="sw-asset", asset_type=Asset.AssetType.DEVICE, owner=self.owner)
        self.asset.groups.add(self.group)
        self.other_asset = Asset.objects.create(name="sw-other", asset_type=Asset.AssetType.DEVICE)
        self.other_asset.groups.add(self.group)
        self.antivirus, _ = SoftwareCategory.objects.get_or_create(name="Antivirus")
        self.office, _ = SoftwareCategory.objects.get_or_create(name="Office suite")
        self.url = f"/asset/{self.asset.pk}/software/"
        self.prefix = f"sw-{self.asset.pk}"

    def _data(self, **values):
        return {f"{self.prefix}-{key}": value for key, value in values.items()}

    def test_admin_adds_software_and_catalog_entry_is_created(self):
        from inventory.models import AssetSoftware, Software

        self.client.force_login(self.admin)
        response = self.client.post(
            self.url,
            self._data(name="  ESET   Endpoint ", category=self.antivirus.pk, version="11.0",
                       license_key="ABC-123", notes="renewed", metadata='{"seats": 5}'),
        )
        self.assertEqual(response.status_code, 200)
        entry = AssetSoftware.objects.get(asset=self.asset)
        self.assertEqual(entry.software.name, "ESET Endpoint")
        self.assertEqual(entry.software.category, self.antivirus)
        self.assertEqual(entry.version, "11.0")
        self.assertEqual(entry.license_key, "ABC-123")
        self.assertEqual(entry.metadata, {"seats": 5})
        self.assertEqual(Software.objects.count(), 1)
        self.assertContains(response, "ESET Endpoint")

    def test_existing_name_reuses_catalog_case_insensitively(self):
        from inventory.models import Software

        self.client.force_login(self.admin)
        self.client.post(self.url, self._data(name="LibreOffice", category=self.office.pk))
        self.client.post(
            f"/asset/{self.other_asset.pk}/software/",
            {f"sw-{self.other_asset.pk}-name": "libreoffice", f"sw-{self.other_asset.pk}-version": "24.8"},
        )
        self.assertEqual(Software.objects.count(), 1)
        software = Software.objects.get()
        self.assertEqual(software.installations.count(), 2)
        # empty category keeps the catalog category
        self.assertEqual(software.category, self.office)

    def test_name_suggestions_come_from_catalog(self):
        from inventory.models import Software

        Software.objects.create(name="Adobe Acrobat Reader")
        self.client.force_login(self.admin)
        response = self.client.get(f"{self.url}?mode=add")
        self.assertContains(response, f'list="software-names-{self.asset.pk}"')
        self.assertContains(response, '<option value="Adobe Acrobat Reader">')

    def test_invalid_metadata_returns_form_with_error(self):
        from inventory.models import AssetSoftware

        self.client.force_login(self.admin)
        response = self.client.post(self.url, self._data(name="Firefox", metadata="[1, 2]"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Metadata must be a JSON object.")
        self.assertFalse(AssetSoftware.objects.exists())

    def test_edit_and_remove_entry(self):
        from inventory.models import AssetSoftware

        self.client.force_login(self.admin)
        self.client.post(self.url, self._data(name="7-Zip", version="23"))
        entry = AssetSoftware.objects.get()
        entry_url = f"{self.url}{entry.pk}/"
        self.assertContains(self.client.get(f"{entry_url}?mode=edit"), 'value="7-Zip"')
        self.client.post(entry_url, self._data(name="7-Zip", version="24.08"))
        entry.refresh_from_db()
        self.assertEqual(entry.version, "24.08")
        response = self.client.post(f"{entry_url}?action=remove")
        self.assertEqual(response.status_code, 200)
        entry.refresh_from_db()
        self.assertFalse(entry.active)  # deactivated, not deleted
        self.assertContains(response, "No software recorded.")

    def test_owner_can_view_but_not_modify(self):
        from inventory.models import AssetSoftware, Software

        entry = AssetSoftware.objects.create(
            asset=self.asset, software=Software.objects.create(name="Zoom"), license_key="SECRET-KEY"
        )
        self.client.force_login(self.owner)
        response = self.client.get(self.url)
        self.assertContains(response, "Zoom")
        self.assertNotContains(response, "SECRET-KEY")
        self.assertNotContains(response, "Add software")
        self.assertEqual(self.client.get(f"{self.url}?mode=add").status_code, 403)
        self.assertEqual(self.client.post(self.url, self._data(name="Teams")).status_code, 403)
        self.assertEqual(self.client.post(f"{self.url}{entry.pk}/?action=remove").status_code, 403)

    def test_group_member_gets_404(self):
        # Assets are visible to their owner and to group admins, not to plain group members.
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(self.client.post(self.url, self._data(name="Teams")).status_code, 404)

    def test_outsider_gets_404(self):
        self.client.force_login(self.outsider)
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_entry_of_other_asset_is_not_reachable(self):
        from inventory.models import AssetSoftware, Software

        entry = AssetSoftware.objects.create(asset=self.other_asset, software=Software.objects.create(name="Chrome"))
        self.client.force_login(self.admin)
        response = self.client.post(f"{self.url}{entry.pk}/?action=remove")
        self.assertEqual(response.status_code, 404)

    def test_expanded_row_and_detail_page_show_software_section(self):
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(f"/asset/{self.asset.pk}/row/?mode=view"), f'id="asset-software-{self.asset.pk}"')
        self.assertContains(self.client.get(f"/asset/{self.asset.pk}/"), f'id="asset-software-{self.asset.pk}"')
