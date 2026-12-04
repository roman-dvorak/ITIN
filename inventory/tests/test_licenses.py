from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from rest_framework.test import APIClient

from inventory.models import Asset, AssetSoftware, OrganizationalGroup, Software, SoftwareLicense

User = get_user_model()


class LicenseTestCase(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(username="lic-admin", email="lic-admin@example.local", password="x")
        self.staff = User.objects.create_user(
            username="lic-staff", email="lic-staff@example.local", password="x", is_staff=True
        )
        self.group = OrganizationalGroup.objects.create(name="License Group")
        self.group.admins.add(self.admin, self.staff)
        self.origin = Software.objects.create(name="OriginPro")
        self.office = Software.objects.create(name="Microsoft Office")
        self.license = SoftwareLicense.objects.create(
            software=self.origin, name="Volume 2026", license_key="ORIGIN-001", seats=2
        )
        self.assets = []
        for index in range(3):
            asset = Asset.objects.create(name=f"lic-pc-{index}", asset_type=Asset.AssetType.DEVICE)
            asset.groups.add(self.group)
            self.assets.append(asset)

    def install(self, asset, software=None, license=None, **extra):
        entry = AssetSoftware(asset=asset, software=software or self.origin, license=license, **extra)
        entry.full_clean()
        entry.save()
        return entry


class SoftwareLicenseModelTests(LicenseTestCase):
    def test_used_seats_count_only_active_installations(self):
        self.install(self.assets[0], license=self.license)
        removed = self.install(self.assets[1], license=self.license)
        removed.active = False
        removed.save()
        self.assertEqual(self.license.used_seats, 1)
        self.assertEqual(self.license.free_seats, 1)
        self.assertEqual(self.license.usage_label, "1/2")

    def test_seat_limit_is_enforced_for_new_installation(self):
        self.install(self.assets[0], license=self.license)
        self.install(self.assets[1], license=self.license)
        with self.assertRaises(ValidationError) as raised:
            self.install(self.assets[2], license=self.license)
        self.assertIn("license", raised.exception.message_dict)

    def test_installation_already_holding_a_seat_stays_editable(self):
        self.install(self.assets[0], license=self.license)
        entry = self.install(self.assets[1], license=self.license)
        entry.version = "2025"
        entry.full_clean()  # the license is full, but this entry already counts as one of the seats

    def test_license_must_belong_to_the_same_software(self):
        with self.assertRaises(ValidationError):
            self.install(self.assets[0], software=self.office, license=self.license)

    def test_inactive_license_cannot_take_new_installations(self):
        self.license.active = False
        self.license.save()
        with self.assertRaises(ValidationError):
            self.install(self.assets[0], license=self.license)

    def test_unlimited_license_has_no_seat_limit(self):
        site = SoftwareLicense.objects.create(software=self.origin, name="Site license")
        for asset in self.assets:
            self.install(asset, license=site)
        self.assertEqual(site.used_seats, 3)
        self.assertIsNone(site.free_seats)
        self.assertFalse(site.is_over_allocated)

    def test_validity(self):
        self.license.valid_until = date.today() - timedelta(days=1)
        self.assertTrue(self.license.is_expired)
        self.license.valid_until = date.today() + timedelta(days=10)
        self.assertFalse(self.license.is_expired)
        self.assertTrue(self.license.expires_soon)
        self.license.valid_from = date.today() + timedelta(days=20)
        with self.assertRaises(ValidationError):
            self.license.full_clean()


class AssetSoftwareLicenseFormTests(LicenseTestCase):
    def post(self, asset, **values):
        prefix = f"sw-{asset.pk}"
        data = {f"{prefix}-{key}": value for key, value in values.items()}
        return self.client.post(f"/asset/{asset.pk}/software/", data)

    def test_admin_assigns_shared_license_from_asset_card(self):
        self.client.force_login(self.admin)
        response = self.post(self.assets[0], name="originpro", license=self.license.pk)
        self.assertEqual(response.status_code, 200)
        entry = AssetSoftware.objects.get(asset=self.assets[0])
        self.assertEqual(entry.license, self.license)
        self.assertEqual(entry.software, self.origin)
        self.assertContains(response, "1/2")

    def test_full_license_returns_form_error(self):
        self.install(self.assets[0], license=self.license)
        self.install(self.assets[1], license=self.license)
        self.client.force_login(self.admin)
        response = self.post(self.assets[2], name="OriginPro", license=self.license.pk)
        self.assertContains(response, "has no free seat")
        self.assertFalse(AssetSoftware.objects.filter(asset=self.assets[2]).exists())

    def test_license_of_other_software_is_rejected(self):
        self.client.force_login(self.admin)
        response = self.post(self.assets[0], name="Microsoft Office", license=self.license.pk)
        self.assertContains(response, "This license belongs to OriginPro")
        self.assertFalse(AssetSoftware.objects.exists())

    def test_software_section_is_editable_on_full_edit_page(self):
        self.client.force_login(self.admin)
        response = self.client.get(f"/asset/{self.assets[0].pk}/edit/")
        self.assertContains(response, f'id="asset-software-{self.assets[0].pk}"')
        self.assertContains(response, "Add software")


class LicensePageTests(LicenseTestCase):
    def test_staff_sees_usage(self):
        self.install(self.assets[0], license=self.license)
        self.client.force_login(self.staff)
        response = self.client.get("/licenses/")
        self.assertContains(response, "Volume 2026")
        self.assertContains(response, "1 / 2")
        self.assertContains(response, "lic-pc-0")

    def test_non_staff_is_denied(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get("/licenses/").status_code, 403)
        self.assertEqual(self.client.post("/licenses/new/", {}).status_code, 403)

    def test_staff_creates_license_for_new_software(self):
        self.client.force_login(self.staff)
        response = self.client.post(
            "/licenses/new/",
            {"software_name": "MATLAB", "name": "Campus", "seats": "10", "valid_until": "2027-01-31", "active": "on"},
        )
        self.assertRedirects(response, "/licenses/", fetch_redirect_response=False)
        license = SoftwareLicense.objects.get(name="Campus")
        self.assertEqual(license.software.name, "MATLAB")
        self.assertEqual(license.seats, 10)

    def test_software_of_used_license_cannot_change(self):
        self.install(self.assets[0], license=self.license)
        self.client.force_login(self.staff)
        response = self.client.post(
            f"/licenses/{self.license.pk}/",
            {"software_name": "Microsoft Office", "name": "Volume 2026", "seats": "2", "active": "on"},
        )
        self.assertEqual(response.status_code, 400)
        self.license.refresh_from_db()
        self.assertEqual(self.license.software, self.origin)

    def test_license_list_hides_assets_the_user_cannot_see(self):
        hidden = Asset.objects.create(name="hidden-pc", asset_type=Asset.AssetType.DEVICE)
        self.install(hidden, license=self.license)
        outsider_staff = User.objects.create_user(
            username="lic-staff2", email="lic-staff2@example.local", password="x", is_staff=True
        )
        self.client.force_login(outsider_staff)
        response = self.client.get("/licenses/")
        self.assertNotContains(response, "hidden-pc")
        self.assertContains(response, "+1 on assets you cannot see")


class AssetSoftwareLicenseApiTests(LicenseTestCase):
    def setUp(self):
        super().setUp()
        self.api = APIClient()
        self.api.force_authenticate(self.admin)

    def test_create_with_shared_license_and_list_it(self):
        url = f"/api/assets/{self.assets[0].pk}/software/"
        response = self.api.post(url, {"name": "OriginPro", "license": self.license.pk}, format="json")
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.data["license"]["id"], self.license.pk)
        listed = self.api.get(url).data
        self.assertEqual(listed[0]["license"]["label"], "Volume 2026")

    def test_create_without_license_keeps_old_contract(self):
        url = f"/api/assets/{self.assets[0].pk}/software/"
        response = self.api.post(url, {"name": "OriginPro", "license_key": "OWN-KEY"}, format="json")
        self.assertEqual(response.status_code, 201, response.content)
        self.assertIsNone(response.data["license"])
        self.assertEqual(response.data["license_key"], "OWN-KEY")

    def test_full_license_is_rejected(self):
        self.install(self.assets[0], license=self.license)
        self.install(self.assets[1], license=self.license)
        response = self.api.post(
            f"/api/assets/{self.assets[2].pk}/software/",
            {"name": "OriginPro", "license": self.license.pk},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("license", response.data)
