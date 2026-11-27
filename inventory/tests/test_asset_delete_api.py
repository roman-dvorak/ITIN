from django.contrib.auth import get_user_model
from django.test import TestCase

from inventory.models import (
    Asset,
    AssetOS,
    AssetSoftware,
    IPAddress,
    Network,
    NetworkInterface,
    OrganizationalGroup,
    OSFamily,
    Port,
    Software,
    SoftwareCategory,
)

User = get_user_model()


class AssetDeleteApiTestCase(TestCase):
    def setUp(self):
        self.superuser = User.objects.create_superuser(
            username="root", email="root@example.local", password="x"
        )
        self.admin = User.objects.create_user(username="admin", email="admin@example.local", password="x")
        self.outsider = User.objects.create_user(
            username="outsider", email="outsider@example.local", password="x"
        )

        self.group = OrganizationalGroup.objects.create(name="IT")
        self.group.admins.add(self.admin)
        self.network = Network.objects.create(name="corp-delete", cidr="10.88.0.0/24")
        self.os_family = OSFamily.objects.create(family=OSFamily.FamilyType.WINDOWS, name="Windows 11")

        self.asset = self._create_asset("pc-delete-1", "aa:bb:cc:00:00:01", "10.88.0.11")
        self.other_asset = self._create_asset("pc-delete-2", "aa:bb:cc:00:00:02", "10.88.0.12")

    def _create_asset(self, name, mac_address, address):
        asset = Asset.objects.create(name=name, asset_type=Asset.AssetType.NOTEBOOK)
        asset.groups.add(self.group)
        port = Port.objects.create(asset=asset, name="eth0")
        interface = NetworkInterface.objects.create(
            asset=asset, port=port, identifier="eth0", mac_address=mac_address
        )
        IPAddress.objects.create(network=self.network, address=address, assigned_interface=interface)
        AssetOS.objects.create(asset=asset, family=self.os_family)
        AssetSoftware.objects.create(asset=asset, software=Software.resolve("ESET"))
        return asset


class AssetDeleteApiTests(AssetDeleteApiTestCase):
    def test_superuser_can_delete_asset_with_dependents(self):
        self.client.force_login(self.superuser)
        response = self.client.delete(f"/api/assets/{self.asset.id}/")

        self.assertEqual(response.status_code, 204)
        self.assertFalse(Asset.objects.filter(pk=self.asset.id).exists())
        self.assertFalse(Port.objects.filter(asset_id=self.asset.id).exists())
        self.assertFalse(NetworkInterface.objects.filter(mac_address="aa:bb:cc:00:00:01").exists())
        self.assertFalse(IPAddress.objects.filter(address="10.88.0.11").exists())
        self.assertFalse(AssetOS.objects.filter(asset_id=self.asset.id).exists())
        self.assertFalse(AssetSoftware.objects.filter(asset_id=self.asset.id).exists())

    def test_delete_keeps_other_assets_and_catalogs(self):
        self.client.force_login(self.superuser)
        self.client.delete(f"/api/assets/{self.asset.id}/")

        self.assertTrue(Asset.objects.filter(pk=self.other_asset.id).exists())
        self.assertTrue(NetworkInterface.objects.filter(mac_address="aa:bb:cc:00:00:02").exists())
        self.assertTrue(IPAddress.objects.filter(address="10.88.0.12").exists())
        self.assertTrue(OrganizationalGroup.objects.filter(pk=self.group.id).exists())
        self.assertTrue(OSFamily.objects.filter(pk=self.os_family.id).exists())
        self.assertTrue(Software.objects.filter(name="ESET").exists())

    def test_delete_keeps_asset_history(self):
        self.client.force_login(self.superuser)
        self.client.delete(f"/api/assets/{self.asset.id}/")

        history_types = list(
            Asset.history.filter(id=self.asset.id).values_list("history_type", flat=True)
        )
        self.assertIn("-", history_types)

    def test_deleted_mac_and_ip_can_be_registered_again(self):
        self.client.force_login(self.superuser)
        self.client.delete(f"/api/assets/{self.asset.id}/")

        create_response = self.client.post(
            "/api/assets/",
            data={"name": "pc-delete-1", "asset_type": "NOTEBOOK", "groups": [self.group.id]},
            content_type="application/json",
        )
        self.assertEqual(create_response.status_code, 201)
        new_asset_id = create_response.json()["id"]
        self.assertTrue(Asset.objects.filter(pk=new_asset_id, name="pc-delete-1").exists())
        interface_response = self.client.post(
            "/api/interfaces/",
            data={
                "asset": new_asset_id,
                "identifier": "eth0",
                "mac_address": "aa:bb:cc:00:00:01",
                "network": self.network.id,
                "address": "10.88.0.11",
            },
            content_type="application/json",
        )
        self.assertEqual(interface_response.status_code, 201)

    def test_group_admin_cannot_delete_asset(self):
        self.client.force_login(self.admin)
        response = self.client.delete(f"/api/assets/{self.asset.id}/")

        self.assertEqual(response.status_code, 403)
        self.assertTrue(Asset.objects.filter(pk=self.asset.id).exists())

    def test_outsider_cannot_delete_asset(self):
        self.client.force_login(self.outsider)
        response = self.client.delete(f"/api/assets/{self.asset.id}/")

        self.assertEqual(response.status_code, 404)
        self.assertTrue(Asset.objects.filter(pk=self.asset.id).exists())

    def test_anonymous_cannot_delete_asset(self):
        response = self.client.delete(f"/api/assets/{self.asset.id}/")

        self.assertIn(response.status_code, (401, 403))
        self.assertTrue(Asset.objects.filter(pk=self.asset.id).exists())


class BulkAssetDeleteApiTests(AssetDeleteApiTestCase):
    def _post(self, payload):
        return self.client.post("/api/assets/bulk_delete/", data=payload, content_type="application/json")

    def test_without_confirm_is_dry_run(self):
        self.client.force_login(self.superuser)
        response = self._post({"ids": [self.asset.id, self.other_asset.id]})

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["dry_run"])
        self.assertEqual([row["deleted"] for row in payload["results"]], [False, False])
        self.assertEqual(Asset.objects.filter(pk__in=[self.asset.id, self.other_asset.id]).count(), 2)

        summary = payload["results"][0]["asset"]
        self.assertEqual(summary["name"], "pc-delete-1")
        self.assertEqual(summary["groups"], ["IT"])
        self.assertEqual(summary["interfaces"], [{"identifier": "eth0", "mac_address": "aa:bb:cc:00:00:01"}])
        self.assertEqual(summary["ip_addresses"][0]["address"], "10.88.0.11")
        self.assertEqual(summary["os_entries"], 1)
        self.assertEqual(summary["software_entries"], 1)

    def test_confirm_deletes_and_reports_errors_per_row(self):
        self.client.force_login(self.superuser)
        response = self._post({"ids": [self.asset.id, 999999, "abc", self.asset.id], "confirm": True})

        self.assertEqual(response.status_code, 207)
        payload = response.json()
        self.assertFalse(payload["dry_run"])
        results = payload["results"]
        self.assertTrue(results[0]["success"])
        self.assertTrue(results[0]["deleted"])
        self.assertIn("id", results[1]["errors"])
        self.assertIn("id", results[2]["errors"])
        self.assertIn("id", results[3]["errors"])
        self.assertFalse(Asset.objects.filter(pk=self.asset.id).exists())
        self.assertFalse(IPAddress.objects.filter(address="10.88.0.11").exists())
        self.assertTrue(Asset.objects.filter(pk=self.other_asset.id).exists())

    def test_group_admin_cannot_bulk_delete(self):
        self.client.force_login(self.admin)
        response = self._post({"ids": [self.asset.id], "confirm": True})

        self.assertEqual(response.status_code, 207)
        result = response.json()["results"][0]
        self.assertFalse(result["success"])
        self.assertFalse(result["deleted"])
        self.assertIn("permission", result["errors"])
        self.assertNotIn("asset", result)
        self.assertTrue(Asset.objects.filter(pk=self.asset.id).exists())

    def test_outsider_cannot_bulk_delete(self):
        self.client.force_login(self.outsider)
        response = self._post({"ids": [self.asset.id], "confirm": True})

        self.assertEqual(response.status_code, 207)
        self.assertIn("id", response.json()["results"][0]["errors"])
        self.assertTrue(Asset.objects.filter(pk=self.asset.id).exists())

    def test_anonymous_cannot_bulk_delete(self):
        response = self._post({"ids": [self.asset.id], "confirm": True})

        self.assertIn(response.status_code, (401, 403))
        self.assertTrue(Asset.objects.filter(pk=self.asset.id).exists())

    def test_ids_are_required(self):
        self.client.force_login(self.superuser)
        self.assertEqual(self._post({"confirm": True}).status_code, 400)
        self.assertEqual(self._post({"ids": [], "confirm": True}).status_code, 400)


class AssetSoftwareApiTests(AssetDeleteApiTestCase):
    def setUp(self):
        super().setUp()
        self.category, _ = SoftwareCategory.objects.get_or_create(name="Antivirus")
        self.url = f"/api/assets/{self.asset.id}/software/"

    def test_group_admin_can_add_and_list_software(self):
        self.client.force_login(self.admin)
        response = self.client.post(
            self.url,
            data={"name": "  MS-Office-M365 ", "category": "Antivirus", "notes": "imported"},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["name"], "MS-Office-M365")
        self.assertEqual(response.json()["category"], "Antivirus")

        list_response = self.client.get(self.url)
        self.assertEqual(list_response.status_code, 200)
        self.assertEqual(sorted(row["name"] for row in list_response.json()), ["ESET", "MS-Office-M365"])

    def test_existing_catalog_entry_is_reused_case_insensitively(self):
        self.client.force_login(self.admin)
        response = self.client.post(self.url, data={"name": "eset"}, content_type="application/json")

        self.assertEqual(response.status_code, 201)
        self.assertEqual(Software.objects.filter(name__iexact="eset").count(), 1)

    def test_unknown_category_is_rejected(self):
        self.client.force_login(self.admin)
        response = self.client.post(
            self.url, data={"name": "Tool", "category": "No such category"}, content_type="application/json"
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(Software.objects.filter(name="Tool").exists())

    def test_outsider_cannot_add_software(self):
        self.client.force_login(self.outsider)
        response = self.client.post(self.url, data={"name": "Tool"}, content_type="application/json")

        self.assertEqual(response.status_code, 400)
        self.assertFalse(Software.objects.filter(name="Tool").exists())

    def test_commissioning_date_can_be_set_via_api(self):
        self.client.force_login(self.admin)
        response = self.client.patch(
            f"/api/assets/{self.asset.id}/",
            data={"commissioning_date": "2024-01-01"},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.commissioning_date.isoformat(), "2024-01-01")
