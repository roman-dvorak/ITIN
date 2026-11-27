from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from rest_framework.throttling import ScopedRateThrottle

from inventory.models import Asset, Location, NetworkApprovalRequest, OrganizationalGroup

User = get_user_model()


class SecurityApiTestCase(TestCase):
    """Two organizations: `admin` manages IT, nobody in these tests manages Other."""

    def setUp(self):
        cache.clear()
        self.superuser = User.objects.create_superuser(
            username="root-sec", email="root-sec@example.local", password="x"
        )
        self.admin = User.objects.create_user(username="admin-sec", email="admin-sec@example.local", password="x")
        self.member = User.objects.create_user(username="member-sec", email="member-sec@example.local", password="x")
        self.target = User.objects.create_user(username="target-sec", email="target-sec@example.local", password="x")

        self.group = OrganizationalGroup.objects.create(name="IT")
        self.group.admins.add(self.admin)
        self.group.members.add(self.member)
        self.second_group = OrganizationalGroup.objects.create(name="IT-Lab")
        self.second_group.admins.add(self.admin)
        self.other_group = OrganizationalGroup.objects.create(name="Other")

        self.asset = Asset.objects.create(name="pc-sec-1", asset_type=Asset.AssetType.COMPUTER)
        self.asset.groups.add(self.group)

    def asset_group_ids(self):
        return set(self.asset.groups.values_list("id", flat=True))


class GroupMembershipPermissionTests(SecurityApiTestCase):
    def test_non_superusers_cannot_add_members(self):
        for user in (self.member, self.admin):
            with self.subTest(user=user.username):
                self.client.force_login(user)
                response = self.client.post(
                    "/api/group-memberships/add-member/",
                    data={"user_id": user.id, "group_id": self.other_group.id, "role": "admin"},
                    content_type="application/json",
                )
                self.assertEqual(response.status_code, 403)
                self.assertFalse(self.other_group.admins.filter(pk=user.pk).exists())

    def test_non_superusers_cannot_remove_members(self):
        for user in (self.member, self.admin):
            with self.subTest(user=user.username):
                self.client.force_login(user)
                response = self.client.post(
                    "/api/group-memberships/remove-member/",
                    data={"user_id": self.admin.id, "group_id": self.group.id},
                    content_type="application/json",
                )
                self.assertEqual(response.status_code, 403)
                self.assertTrue(self.group.admins.filter(pk=self.admin.pk).exists())

    def test_anonymous_cannot_manage_memberships(self):
        response = self.client.post(
            "/api/group-memberships/add-member/",
            data={"user_id": self.target.id, "group_id": self.group.id, "role": "admin"},
            content_type="application/json",
        )
        self.assertIn(response.status_code, (401, 403))
        self.assertFalse(self.group.admins.filter(pk=self.target.pk).exists())

    def test_superuser_can_add_and_remove_members(self):
        self.client.force_login(self.superuser)
        response = self.client.post(
            "/api/group-memberships/add-member/",
            data={"user_id": self.target.id, "group_id": self.other_group.id, "role": "admin"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(self.other_group.admins.filter(pk=self.target.pk).exists())

        response = self.client.post(
            "/api/group-memberships/remove-member/",
            data={"user_id": self.target.id, "group_id": self.other_group.id},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(self.other_group.admins.filter(pk=self.target.pk).exists())


class UserCreatePermissionTests(SecurityApiTestCase):
    payload = {"username": "created-sec", "email": "created-sec@example.local", "password": "S3cure-pass-phrase"}

    def test_non_superusers_cannot_create_users(self):
        for user in (self.member, self.admin):
            with self.subTest(user=user.username):
                self.client.force_login(user)
                response = self.client.post(
                    "/api/users/",
                    data={**self.payload, "groups": [self.group.id], "role": "admin"},
                    content_type="application/json",
                )
                self.assertEqual(response.status_code, 403)
                self.assertFalse(User.objects.filter(email=self.payload["email"]).exists())

    def test_superuser_can_create_user(self):
        self.client.force_login(self.superuser)
        response = self.client.post(
            "/api/users/",
            data={**self.payload, "groups": [self.group.id], "role": "member"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 201)
        # The pre_save signal in inventory/signals.py replaces the username with the email.
        created = User.objects.get(email=self.payload["email"])
        self.assertTrue(self.group.members.filter(pk=created.pk).exists())


class AssetGroupAssignmentTests(SecurityApiTestCase):
    def patch_groups(self, group_ids):
        return self.client.patch(
            f"/api/assets/{self.asset.id}/",
            data={"groups": group_ids},
            content_type="application/json",
        )

    def test_admin_cannot_add_foreign_group(self):
        self.client.force_login(self.admin)
        response = self.patch_groups([self.group.id, self.other_group.id])
        self.assertEqual(response.status_code, 400)
        self.assertIn("groups", response.json())
        self.assertEqual(self.asset_group_ids(), {self.group.id})

    def test_admin_cannot_remove_foreign_group(self):
        self.asset.groups.add(self.other_group)
        self.client.force_login(self.admin)
        response = self.patch_groups([self.group.id])
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.asset_group_ids(), {self.group.id, self.other_group.id})

    def test_admin_cannot_clear_groups(self):
        self.client.force_login(self.admin)
        response = self.patch_groups([])
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.asset_group_ids(), {self.group.id})

    def test_admin_can_move_asset_between_own_groups(self):
        self.client.force_login(self.admin)
        response = self.patch_groups([self.second_group.id])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.asset_group_ids(), {self.second_group.id})

    def test_admin_can_keep_foreign_group_while_changing_own(self):
        self.asset.groups.add(self.other_group)
        self.client.force_login(self.admin)
        response = self.patch_groups([self.second_group.id, self.other_group.id])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.asset_group_ids(), {self.second_group.id, self.other_group.id})

    def test_superuser_can_assign_any_group(self):
        self.client.force_login(self.superuser)
        response = self.patch_groups([self.other_group.id])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.asset_group_ids(), {self.other_group.id})


class BulkAssetUpdatePermissionTests(SecurityApiTestCase):
    def setUp(self):
        super().setUp()
        self.own_location = Location.objects.create(name="IT room", slug="it-room")
        self.own_location.groups.add(self.group)
        self.foreign_location = Location.objects.create(name="Other room", slug="other-room")
        self.foreign_location.groups.add(self.other_group)

    def bulk_update(self, row):
        response = self.client.post(
            "/api/assets/bulk_update/",
            data={"rows": [{"id": self.asset.id, **row}]},
            content_type="application/json",
        )
        return response, response.json()["results"][0]

    def test_bulk_update_rejects_foreign_group(self):
        self.client.force_login(self.admin)
        response, result = self.bulk_update({"groups": [self.other_group.id]})
        self.assertEqual(response.status_code, 207)
        self.assertFalse(result["success"])
        self.assertIn("groups", result["errors"])
        self.assertEqual(self.asset_group_ids(), {self.group.id})

    def test_bulk_update_rejects_location_outside_tree(self):
        self.client.force_login(self.admin)
        response, result = self.bulk_update({"location": self.foreign_location.id})
        self.assertEqual(response.status_code, 207)
        self.assertFalse(result["success"])
        self.assertIn("location", result["errors"])
        self.asset.refresh_from_db()
        self.assertIsNone(self.asset.location_id)

    def test_bulk_update_accepts_own_group_and_location(self):
        self.client.force_login(self.admin)
        response, result = self.bulk_update(
            {"groups": [self.group.id, self.second_group.id], "location": self.own_location.id}
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(result["success"], result["errors"])
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.location_id, self.own_location.id)
        self.assertEqual(self.asset_group_ids(), {self.group.id, self.second_group.id})


class LocationUpdatePermissionTests(SecurityApiTestCase):
    def setUp(self):
        super().setUp()
        # `campus` belongs to Other; the admin sees it only as the parent of their own `lab`.
        self.campus = Location.objects.create(name="Campus", slug="campus")
        self.campus.groups.add(self.other_group)
        self.lab = Location.objects.create(name="Lab", slug="lab", parent=self.campus)
        self.lab.groups.add(self.group)

    def test_admin_cannot_take_over_ancestor_location(self):
        self.client.force_login(self.admin)
        response = self.client.patch(
            f"/api/locations/{self.campus.id}/",
            data={"groups": [self.group.id]},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(set(self.campus.groups.values_list("id", flat=True)), {self.other_group.id})

    def test_admin_can_update_own_location(self):
        self.client.force_login(self.admin)
        response = self.client.patch(
            f"/api/locations/{self.lab.id}/",
            data={"description": "Server lab"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.lab.refresh_from_db()
        self.assertEqual(self.lab.description, "Server lab")


class ApprovalRedirectTests(SecurityApiTestCase):
    def setUp(self):
        super().setUp()
        self.staff = User.objects.create_user(
            username="staff-sec", email="staff-sec@example.local", password="x", is_staff=True
        )

    def review(self, next_url):
        approval = NetworkApprovalRequest.objects.create(asset=self.asset, requested_by=self.admin)
        self.client.force_login(self.staff)
        return self.client.post(
            f"/asset/approvals/{approval.id}/action/",
            data={"action": "approve", "next": next_url},
        )

    def test_external_next_url_is_ignored(self):
        for next_url in ("https://evil.example/phish", "//evil.example/phish"):
            with self.subTest(next_url=next_url):
                response = self.review(next_url)
                self.assertRedirects(response, "/asset/approvals/", fetch_redirect_response=False)

    def test_local_next_url_is_followed(self):
        target = f"/asset/{self.asset.id}/"
        response = self.review(target)
        self.assertRedirects(response, target, fetch_redirect_response=False)


class LoginThrottleTests(SecurityApiTestCase):
    def test_login_attempts_are_rate_limited(self):
        credentials = {"username": "admin-sec", "password": "wrong-password"}
        with patch.dict(ScopedRateThrottle.THROTTLE_RATES, {"login": "3/min"}):
            for _ in range(3):
                response = self.client.post("/api/auth/login/", data=credentials, content_type="application/json")
                self.assertEqual(response.status_code, 400)
            response = self.client.post("/api/auth/login/", data=credentials, content_type="application/json")
        self.assertEqual(response.status_code, 429)
