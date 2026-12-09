from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase

from inventory.models import Asset, AssetOS, IPAddress, Network, NetworkInterface, OSFamily, Port

User = get_user_model()


class ModelRulesTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="owner", email="owner@example.local", password="x")

    def test_default_interface_and_port_are_auto_created_for_computer(self):
        asset = Asset.objects.create(name="pc-1", owner=self.user, asset_type=Asset.AssetType.COMPUTER)
        interface = NetworkInterface.objects.get(asset=asset, identifier="lan")
        port = Port.objects.get(asset=asset, name="LAN")
        self.assertEqual(interface.port_id, port.id)
        self.assertTrue(port.active)
        self.assertTrue(interface.active)
        self.assertEqual(port.port_kind, Port.PortKind.RJ45)

    def test_network_identity_has_single_source_of_truth(self):
        asset = Asset.objects.create(name="pc-1b", owner=self.user, asset_type=Asset.AssetType.COMPUTER)
        interface = NetworkInterface.objects.get(asset=asset, identifier="lan")
        self.assertEqual(interface.port.asset_id, asset.id)
        self.assertEqual(interface.port.name, "LAN")

    def test_os_catalog_item_is_unique(self):
        # The OS catalog is one row per family + name + flavor; versions are free text on AssetOS.
        OSFamily.objects.create(family=OSFamily.FamilyType.WINDOWS, name="Windows 11", flavor="Enterprise")
        with self.assertRaises(IntegrityError), transaction.atomic():
            OSFamily.objects.create(family=OSFamily.FamilyType.WINDOWS, name="Windows 11", flavor="Enterprise")
        # The same name is a different catalog item in another flavor or family.
        OSFamily.objects.create(family=OSFamily.FamilyType.WINDOWS, name="Windows 11", flavor="Pro")
        OSFamily.objects.create(family=OSFamily.FamilyType.OTHER, name="Windows 11", flavor="Enterprise")
        self.assertEqual(OSFamily.objects.filter(name="Windows 11").count(), 3)

    def test_asset_keeps_every_os_record(self):
        # Dual boot: an asset has one AssetOS per installed system; asset_os is the latest one.
        asset = Asset.objects.create(name="pc-2", owner=self.user, asset_type=Asset.AssetType.COMPUTER)
        windows = OSFamily.objects.create(family=OSFamily.FamilyType.WINDOWS, name="Windows 11", flavor="Enterprise")
        ubuntu = OSFamily.objects.create(family=OSFamily.FamilyType.LINUX, name="Ubuntu")
        AssetOS.objects.create(asset=asset, family=windows, version="23H2")
        latest = AssetOS.objects.create(asset=asset, family=ubuntu, version="24.04")

        self.assertEqual(asset.os_entries.count(), 2)
        self.assertEqual(asset.asset_os, latest)
        self.assertEqual(str(latest), "Ubuntu 24.04")
        self.assertEqual(windows.name_flavor, "Windows 11 - Enterprise")

    def test_ip_must_be_within_network_cidr(self):
        network = Network.objects.create(name="office", cidr="192.168.1.0/24")
        asset = Asset.objects.create(name="pc-3", owner=self.user, asset_type=Asset.AssetType.COMPUTER)
        interface = asset.interfaces.get(identifier="lan")

        ip = IPAddress(
            network=network,
            address="10.0.0.5",
            assigned_interface=interface,
            status=IPAddress.Status.STATIC,
            active=True,
        )
        with self.assertRaises(ValidationError):
            ip.full_clean()

    def test_only_one_active_ip_per_network_interface(self):
        network = Network.objects.create(name="lan", cidr="10.10.0.0/24")
        asset = Asset.objects.create(name="pc-4", owner=self.user, asset_type=Asset.AssetType.COMPUTER)
        interface = asset.interfaces.get(identifier="lan")
        IPAddress.objects.create(
            network=network,
            address="10.10.0.11",
            assigned_interface=interface,
            status=IPAddress.Status.STATIC,
            active=True,
        )

        second = IPAddress(
            network=network,
            address="10.10.0.12",
            assigned_interface=interface,
            status=IPAddress.Status.DHCP_RESERVED,
            active=True,
        )
        with self.assertRaises(ValidationError):
            second.full_clean()
