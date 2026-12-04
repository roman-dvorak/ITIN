import io
from datetime import date

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase

from inventory.asset_export import normalize_import_row
from inventory.models import (
    Asset,
    AssetOS,
    AssetSoftware,
    AssetTag,
    NetworkInterface,
    OrganizationalGroup,
    OSFamily,
    Port,
    Software,
    SoftwareLicense,
)
from inventory.tasks import _update_asset_entra_metadata

User = get_user_model()


class AssetListTestCase(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="list-admin", email="list-admin@example.local", password="x", first_name="Ada", last_name="Admin"
        )
        self.owner = User.objects.create_user(username="list-owner", email="list-owner@example.local", password="x")
        self.group = OrganizationalGroup.objects.create(name="List Group")
        self.group.admins.add(self.admin)
        self.lab, self.critical, self.spare = (
            AssetTag.objects.create(name=name) for name in ("lab", "critical", "spare")
        )
        self.alpha = Asset.objects.create(
            name="alpha", asset_type=Asset.AssetType.DEVICE, owner=self.owner, commissioning_date=date(2022, 3, 1)
        )
        self.beta = Asset.objects.create(name="beta", asset_type=Asset.AssetType.DEVICE, owner=self.owner)
        self.gamma = Asset.objects.create(name="gamma", asset_type=Asset.AssetType.DEVICE, owner=self.owner)
        for asset in (self.alpha, self.beta, self.gamma):
            asset.groups.add(self.group)
        self.alpha.tags.add(self.lab)
        self.beta.tags.add(self.critical)
        self.gamma.tags.add(self.spare)

        windows = OSFamily.objects.create(family=OSFamily.FamilyType.WINDOWS, name="Windows 11", flavor="Pro")
        ubuntu = OSFamily.objects.create(family=OSFamily.FamilyType.LINUX, name="Ubuntu")
        AssetOS.objects.create(asset=self.alpha, family=windows, version="24H2")
        AssetOS.objects.create(asset=self.alpha, family=ubuntu, version="24.04")

        wifi_port = Port.objects.create(asset=self.alpha, name="wifi", port_kind=Port.PortKind.WIFI)
        NetworkInterface.objects.create(asset=self.alpha, port=wifi_port, identifier="wlan0", mac_address="aa:bb:cc:00:00:02")
        NetworkInterface.objects.create(asset=self.alpha, identifier="eth0", mac_address="aa:bb:cc:00:00:01")

        self.origin = Software.objects.create(name="OriginPro")
        license = SoftwareLicense.objects.create(software=self.origin, name="Volume", license_key="SHARED-KEY", seats=5)
        AssetSoftware.objects.create(asset=self.alpha, software=self.origin, version="2024b", license=license)
        self.client.force_login(self.admin)


class AssetListTableTests(AssetListTestCase):
    def test_filter_by_single_tag(self):
        response = self.client.get("/asset/", {"tag": self.lab.pk})
        names = [asset.name for asset in response.context["assets"]]
        self.assertEqual(names, ["alpha"])

    def test_multiple_tags_match_any(self):
        response = self.client.get("/asset/", {"tag": [self.lab.pk, self.critical.pk]})
        names = sorted(asset.name for asset in response.context["assets"])
        self.assertEqual(names, ["alpha", "beta"])

    def test_tag_choices_stay_complete_while_filtering(self):
        response = self.client.get("/asset/", {"tag": self.lab.pk})
        self.assertEqual({tag.name for tag in response.context["tag_choices"]}, {"lab", "critical", "spare"})

    def test_invalid_tag_value_is_ignored(self):
        response = self.client.get("/asset/", {"tag": "abc"})
        self.assertEqual(response.context["paginator"].count, 3)

    def test_dual_boot_shows_all_operating_systems(self):
        response = self.client.get("/asset/", {"q": "alpha"})
        self.assertContains(response, "Windows 11 - Pro")
        self.assertContains(response, "Ubuntu")
        self.assertContains(response, "Dual boot")

    def test_table_shows_software_and_interface_kind_icons(self):
        response = self.client.get("/asset/", {"q": "alpha"})
        self.assertContains(response, "OriginPro")
        self.assertContains(response, 'data-lucide="wifi"')
        self.assertContains(response, 'data-lucide="ethernet-port"')

    def test_interface_kind(self):
        kinds = {interface.identifier: interface.kind for interface in self.alpha.interfaces.select_related("port")}
        self.assertEqual(kinds, {"wlan0": "wifi", "eth0": "ethernet"})

    def test_api_exposes_interface_kind(self):
        # Used by the React overview for the Ethernet / WiFi icons.
        interfaces = self.client.get("/api/interfaces/", {"asset": self.alpha.pk}).json()
        self.assertEqual({item["identifier"]: item["kind"] for item in interfaces}, {"wlan0": "wifi", "eth0": "ethernet"})
        asset = next(item for item in self.client.get("/api/assets/").json() if item["id"] == self.alpha.pk)
        nested = [iface for port in asset["ports"] for iface in port["interfaces"]] + asset["unassigned_interfaces"]
        self.assertEqual({iface["identifier"]: iface["kind"] for iface in nested}, {"wlan0": "wifi", "eth0": "ethernet"})


class AssetExportTests(AssetListTestCase):
    def test_csv_export_is_human_readable_and_complete(self):
        response = self.client.get("/asset/export/", {"format": "csv", "q": "alpha"})
        self.assertEqual(response.status_code, 200)
        text = response.content.decode("utf-8-sig")
        header, row = text.splitlines()[:2]
        for label in ("Hostname", "Tags", "Location", "Commissioning date", "Operating systems", "Software", "MAC addresses"):
            self.assertIn(label, header)
        self.assertIn("Device", row)  # display value, not "DEVICE"
        self.assertIn("2022-03-01", row)
        self.assertIn("Windows 11 - Pro 24H2; Ubuntu 24.04", row)
        self.assertIn("OriginPro 2024b", row)
        self.assertIn("lab", row)

    def test_export_respects_filters(self):
        response = self.client.get("/asset/export/", {"format": "csv", "tag": self.critical.pk})
        lines = response.content.decode("utf-8-sig").splitlines()
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[1].startswith("beta,"))

    def test_xlsx_export_has_detail_sheets(self):
        from openpyxl import load_workbook

        response = self.client.get("/asset/export/", {"format": "xlsx", "q": "alpha"})
        workbook = load_workbook(io.BytesIO(response.content))
        self.assertEqual(workbook.sheetnames, ["Assets", "Interfaces", "Operating systems", "Software"])
        interfaces = list(workbook["Interfaces"].iter_rows(min_row=2, values_only=True))
        self.assertEqual({(row[1], row[2]) for row in interfaces}, {("eth0", "Ethernet"), ("wlan0", "WiFi")})
        software = list(workbook["Software"].iter_rows(min_row=2, values_only=True))
        self.assertEqual(software[0][1], "OriginPro")
        self.assertEqual(software[0][5], "SHARED-KEY")
        self.assertEqual(software[0][6], "1/5")

    def test_license_keys_are_hidden_from_owners(self):
        from openpyxl import load_workbook

        # The owner sees the asset but may not edit it; the export must not leak keys.
        self.client.force_login(self.owner)
        response = self.client.get("/asset/export/", {"format": "xlsx", "q": "alpha"})
        software = list(load_workbook(io.BytesIO(response.content))["Software"].iter_rows(min_row=2, values_only=True))
        self.assertEqual(software[0][1], "OriginPro")
        self.assertIsNone(software[0][5])

    def test_exported_csv_can_be_imported_back(self):
        export = self.client.get("/asset/export/", {"format": "csv", "q": "alpha"}).content
        self.alpha.commissioning_date = None
        self.alpha.model = "changed"
        self.alpha.save()
        upload = SimpleUploadedFile("assets.csv", export, content_type="text/csv")
        response = self.client.post("/asset/import/", {"file": upload}, follow=True)
        messages = [str(message) for message in response.context["messages"]]
        self.assertIn("Import finished: created 0, updated 1.", messages)
        self.alpha.refresh_from_db()
        self.assertEqual(self.alpha.commissioning_date, date(2022, 3, 1))
        self.assertEqual(self.alpha.model, "")
        self.assertEqual(self.alpha.asset_type, Asset.AssetType.DEVICE)

    def test_import_header_normalization(self):
        row = normalize_import_row({"Hostname": "x", "Asset tag": "T1", "Software": "ignored", "asset_tag": "T2"})
        self.assertEqual(row, {"name": "x", "asset_tag": "T2"})


class EntraCommissioningDateTests(TestCase):
    def test_deep_sync_does_not_set_commissioning_date_from_registration(self):
        asset = Asset.objects.create(name="entra-pc", asset_type=Asset.AssetType.DEVICE)
        _update_asset_entra_metadata(
            asset,
            {"id": "entra-1", "display_name": "entra-pc", "registration_date_time": "2024-05-01 10:00:00+00:00"},
            deep_update=True,
        )
        asset.refresh_from_db()
        self.assertIsNone(asset.commissioning_date)
        self.assertEqual(asset.metadata["entra"]["registration_date_time"], "2024-05-01 10:00:00+00:00")
