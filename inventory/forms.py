from django import forms
from django.contrib.auth import get_user_model
from django.db import models, transaction
from django.utils import timezone

from .access import assignable_locations_for_user
from .models import (
    Asset,
    AssetOS,
    AssetSoftware,
    AssetTag,
    GuestDevice,
    Location,
    Network,
    NetworkApprovalRequest,
    NetworkInterface,
    OrganizationalGroup,
    Port,
    Software,
    SoftwareCategory,
    SoftwareLicense,
    normalize_mac,
    validate_mac,
)

User = get_user_model()


def apply_base_field_styles(fields):
    for field in fields.values():
        existing_class = field.widget.attrs.get("class", "")
        if isinstance(field.widget, forms.CheckboxInput):
            field.widget.attrs["class"] = f"{existing_class} h-4 w-4 rounded border-slate-300".strip()
            continue
        base_class = "w-full rounded border border-slate-300 px-3 text-sm"
        if isinstance(field.widget, forms.Textarea):
            sizing_class = "py-2"
        else:
            sizing_class = "h-9 py-1.5"
        field.widget.attrs["class"] = f"{existing_class} {base_class} {sizing_class}".strip()


def apply_select2(fields, names):
    for name in names:
        field = fields.get(name)
        if field is None:
            continue
        existing_class = field.widget.attrs.get("class", "")
        field.widget.attrs["class"] = f"{existing_class} select2".strip()


class LocationChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return obj.path_label


class OSChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        if obj.support_status == obj.SupportStatus.UNSUPPORTED:
            return f"{obj.name_flavor} [Unsupported]"
        return obj.name_flavor


class AssetEditForm(forms.ModelForm):
    class Meta:
        model = Asset
        fields = (
            "name",
            "asset_type",
            "owner",
            "status",
            "location",
            "groups",
            "asset_tag",
            "serial_number",
            "manufacturer",
            "model",
            "commissioning_date",
            "tags",
            "lifetime_override_months",
            "notes",
            "metadata",
        )
        labels = {
            "name": "Hostname",
            "serial_number": "Serial number / Manufacturer tag",
        }
        widgets = {
            "groups": forms.SelectMultiple(),
            "notes": forms.Textarea(attrs={"rows": 3}),
            "metadata": forms.Textarea(attrs={"rows": 4}),
            "commissioning_date": forms.DateInput(attrs={"type": "date"}),
            "tags": forms.SelectMultiple(),
        }

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.fields["location"] = LocationChoiceField(
            queryset=Location.objects.none(),
            required=False,
            label="Location",
        )
        if "tags" in self.fields:
            self.fields["tags"].queryset = AssetTag.objects.all()
        self.fields["owner"].queryset = User.objects.filter(is_active=True).order_by("email")
        if user.is_superuser:
            if "groups" in self.fields:
                self.fields["groups"].queryset = OrganizationalGroup.objects.all().order_by("name")
            self.fields["location"].queryset = Location.objects.select_related("parent").order_by("name")
        else:
            if "groups" in self.fields:
                self.fields["groups"].queryset = user.asset_admin_groups.order_by("name")
            allowed_ids = set(assignable_locations_for_user(user).values_list("id", flat=True))
            if self.instance and self.instance.pk and self.instance.location_id:
                allowed_ids.add(self.instance.location_id)
            self.fields["location"].queryset = Location.objects.filter(id__in=allowed_ids).select_related("parent").order_by("name")
        apply_base_field_styles(self.fields)
        apply_select2(self.fields, ["owner", "groups", "asset_type", "status", "location", "tags"])


# Default interfaces editable from the asset table quick edit.
# Matching follows existing data conventions: identifiers first, port kind as fallback.
DEFAULT_INTERFACES = {
    "ethernet": {
        "label": "Ethernet MAC",
        "identifier": "eth0",
        "aliases": ("eth0", "eth", "lan"),
        "port_kind": Port.PortKind.RJ45,
    },
    "wifi": {
        "label": "WiFi MAC",
        "identifier": "wifi",
        "aliases": ("wifi", "wlan", "wlan0"),
        "port_kind": Port.PortKind.WIFI,
    },
}


def find_default_interface(asset, key):
    """Return the asset's default ethernet/wifi interface, or None."""
    if not asset or not asset.pk:
        return None
    spec = DEFAULT_INTERFACES[key]
    other_aliases = {
        alias for other_key, other in DEFAULT_INTERFACES.items() if other_key != key for alias in other["aliases"]
    }
    interfaces = list(asset.interfaces.filter(active=True).select_related("port").order_by("id"))
    for alias in spec["aliases"]:
        for interface in interfaces:
            if interface.identifier.lower() == alias:
                return interface
    for interface in interfaces:
        if (
            interface.port
            and interface.port.port_kind == spec["port_kind"]
            and interface.identifier.lower() not in other_aliases
        ):
            return interface
    return None


class AssetQuickEditForm(AssetEditForm):
    """Subset of asset fields editable inline from the asset table.

    Groups, tags and metadata are intentionally excluded: they are edited on the
    full edit page where group-scoped permissions are handled explicitly.
    """

    class Meta(AssetEditForm.Meta):
        fields = (
            "name",
            "asset_type",
            "status",
            "owner",
            "location",
            "asset_tag",
            "serial_number",
            "manufacturer",
            "model",
            "commissioning_date",
            "notes",
        )
        widgets = {
            "notes": forms.Textarea(attrs={"rows": 3}),
            "commissioning_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.default_interfaces = {}
        for key, spec in DEFAULT_INTERFACES.items():
            interface = find_default_interface(self.instance, key)
            self.default_interfaces[key] = interface
            field = forms.CharField(
                required=False,
                max_length=17,
                label=spec["label"],
                initial=interface.mac_address if interface else "",
            )
            field.widget.attrs.update(
                {
                    "class": "w-full rounded border border-slate-300 px-3 text-sm h-9 py-1.5 font-mono",
                    "placeholder": "aa:bb:cc:dd:ee:ff",
                }
            )
            self.fields[f"{key}_mac"] = field

    def _clean_default_mac(self, key):
        mac = (self.cleaned_data.get(f"{key}_mac") or "").strip()
        if not mac:
            return None
        mac = normalize_mac(mac)
        validate_mac(mac)
        current = self.default_interfaces.get(key)
        conflict = NetworkInterface.objects.filter(mac_address=mac).select_related("asset")
        if current:
            conflict = conflict.exclude(pk=current.pk)
        conflict = conflict.first()
        if conflict:
            raise forms.ValidationError(
                f"MAC address is already used by {conflict.asset.name or conflict.asset_id}:{conflict.identifier}."
            )
        return mac

    def clean_ethernet_mac(self):
        return self._clean_default_mac("ethernet")

    def clean_wifi_mac(self):
        return self._clean_default_mac("wifi")

    def clean(self):
        cleaned = super().clean()
        eth, wifi = cleaned.get("ethernet_mac"), cleaned.get("wifi_mac")
        if eth and wifi and eth == wifi:
            self.add_error("wifi_mac", "Ethernet and WiFi MAC addresses must differ.")
        return cleaned

    def save(self, commit=True):
        with transaction.atomic():
            asset = super().save(commit=commit)
            if commit:
                for key in DEFAULT_INTERFACES:
                    self._save_default_interface(asset, key, self.cleaned_data.get(f"{key}_mac"))
        return asset

    def _save_default_interface(self, asset, key, mac):
        spec = DEFAULT_INTERFACES[key]
        interface = self.default_interfaces.get(key)
        if interface:
            # Only save on real change: interface saves revoke network approval.
            if interface.mac_address != mac:
                interface.mac_address = mac
                interface.full_clean()
                interface.save(update_fields=["mac_address", "updated_at"])
            return
        if not mac:
            return
        identifier = spec["identifier"]
        port, _ = Port.objects.get_or_create(
            asset=asset,
            name=identifier,
            defaults={"port_kind": spec["port_kind"]},
        )
        if not port.active:
            port.active = True
            port.save(update_fields=["active", "updated_at"])
        # Reactivate a previously deactivated interface rather than violating uniqueness.
        interface = NetworkInterface.objects.filter(asset=asset, identifier=identifier).first()
        if interface is None:
            interface = NetworkInterface(asset=asset, identifier=identifier)
        interface.port = port
        interface.mac_address = mac
        interface.active = True
        interface.full_clean()
        interface.save()


class SoftwareLicenseChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        parts = [f"{obj.software.name} – {obj.label}", f"[{obj.usage_label}]"]
        if obj.is_expired:
            parts.append("(expired)")
        return " ".join(parts)


class AssetSoftwareForm(forms.ModelForm):
    """Installed software entry. The name is matched (case-insensitive) against the
    software catalog; unknown names create a new catalog entry."""

    name = forms.CharField(max_length=200, label="Name")
    category = forms.ModelChoiceField(
        queryset=SoftwareCategory.objects.none(),
        required=False,
        label="Category",
        empty_label="(keep / none)",
    )
    license = SoftwareLicenseChoiceField(
        queryset=SoftwareLicense.objects.none(),
        required=False,
        label="Shared license",
        empty_label="(none)",
    )

    class Meta:
        model = AssetSoftware
        fields = ("version", "license", "license_key", "notes", "metadata")
        widgets = {
            "notes": forms.Textarea(attrs={"rows": 2}),
            "metadata": forms.Textarea(attrs={"rows": 2}),
        }
        labels = {"license_key": "Individual license key"}

    field_order = ("name", "category", "version", "license", "license_key", "notes", "metadata")

    def __init__(self, *args, asset, **kwargs):
        super().__init__(*args, **kwargs)
        self.asset = asset
        self.fields["category"].queryset = SoftwareCategory.objects.filter(active=True)
        licenses = SoftwareLicense.objects.filter(active=True)
        if self.instance.pk and self.instance.license_id:
            # Keep the current license selectable even after it was deactivated.
            licenses = SoftwareLicense.objects.filter(
                models.Q(active=True) | models.Q(pk=self.instance.license_id)
            )
        self.fields["license"].queryset = (
            licenses.select_related("software")
            .annotate(
                used_seats_annotated=models.Count("installations", filter=models.Q(installations__active=True))
            )
            .order_by("software__name", "name", "id")
        )
        self.fields["license"].help_text = "Multi-license with a seat count; managed on the Licenses page."
        self.fields["license_key"].help_text = "Only for a key that belongs to this installation alone."
        self.fields["metadata"].required = False
        self.fields["metadata"].help_text = 'JSON, e.g. {"edition": "Pro"}'
        if self.instance.pk:
            self.fields["name"].initial = self.instance.software.name
            self.fields["category"].initial = self.instance.software.category_id
        apply_base_field_styles(self.fields)
        self.fields["name"].widget.attrs.update(
            {"list": f"software-names-{asset.pk}", "autocomplete": "off", "placeholder": "Start typing..."}
        )

    def clean_name(self):
        name = " ".join(self.cleaned_data["name"].split())
        if not name:
            raise forms.ValidationError("Name is required.")
        return name

    def clean_metadata(self):
        value = self.cleaned_data.get("metadata")
        if value in (None, ""):
            return {}
        if not isinstance(value, dict):
            raise forms.ValidationError("Metadata must be a JSON object.")
        return value

    def clean(self):
        cleaned = super().clean()
        name = cleaned.get("name")
        license = cleaned.get("license")
        if name and license and license.software.name.lower() != name.lower():
            self.add_error(
                "license",
                f"This license belongs to {license.software.name}. Pick a license of {name} or change the name.",
            )
        return cleaned

    def _post_clean(self):
        # The software FK is resolved from the typed name only in save(); give the model
        # validation (license/software match, free seats) the existing catalog entry.
        name = self.cleaned_data.get("name")
        if name and not self.errors:
            software = Software.objects.filter(name__iexact=name).first()
            if software is not None:
                self.instance.software = software
        self.instance.asset = self.asset
        super()._post_clean()

    def save(self, commit=True):
        name = self.cleaned_data["name"]
        category = self.cleaned_data.get("category")
        with transaction.atomic():
            software = Software.resolve(name, category)
            entry = super().save(commit=False)
            entry.asset = self.asset
            entry.software = software
            if commit:
                entry.save()
        return entry


class SoftwareLicenseForm(forms.ModelForm):
    """Create / edit a shared license. The software is picked by name from the catalog;
    an unknown name creates a new catalog entry."""

    software_name = forms.CharField(max_length=200, label="Software")

    class Meta:
        model = SoftwareLicense
        fields = ("name", "license_key", "seats", "valid_from", "valid_until", "notes", "active")
        widgets = {
            "valid_from": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "valid_until": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "notes": forms.Textarea(attrs={"rows": 3}),
        }
        labels = {"name": "Label"}

    field_order = ("software_name", "name", "license_key", "seats", "valid_from", "valid_until", "notes", "active")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.fields["software_name"].initial = self.instance.software.name
        apply_base_field_styles(self.fields)
        self.fields["software_name"].widget.attrs.update(
            {"list": "license-software-names", "autocomplete": "off", "placeholder": "Start typing..."}
        )
        self.fields["seats"].widget.attrs["placeholder"] = "unlimited"

    def clean_software_name(self):
        name = " ".join(self.cleaned_data["software_name"].split())
        if not name:
            raise forms.ValidationError("Software is required.")
        if self.instance.pk and self.instance.software.name.lower() != name.lower():
            if self.instance.installations.filter(active=True).exists():
                raise forms.ValidationError(
                    "The software cannot be changed while installations use this license."
                )
        return name

    def _post_clean(self):
        name = self.cleaned_data.get("software_name")
        if name:
            # Unsaved placeholder is enough for model validation; save() resolves the real entry.
            self.instance.software = Software.objects.filter(name__iexact=name).first() or Software(name=name)
        super()._post_clean()

    def save(self, commit=True):
        with transaction.atomic():
            license = super().save(commit=False)
            license.software = Software.resolve(self.cleaned_data["software_name"])
            if commit:
                license.save()
        return license


class AssetOSFeaturesForm(forms.ModelForm):
    class Meta:
        model = AssetOS
        fields = (
            "family",
            "version",
            "patch_level",
            "installed_on",
            "support_state",
            "auto_updates_enabled",
        )
        widgets = {
            "installed_on": forms.DateInput(attrs={"type": "date"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["family"] = OSChoiceField(
            queryset=self.fields["family"].queryset.order_by("family", "name", "flavor", "id"),
            required=False,
            label="OS",
        )
        self.fields["family"].required = False
        self.fields["version"].required = False
        self.fields["patch_level"].required = False
        self.fields["installed_on"].required = False
        self.fields["support_state"].initial = AssetOS.SupportState.UNKNOWN
        self.fields["family"].widget.attrs["data-placeholder"] = "Name - Flavor"
        self.fields["version"].widget.attrs["placeholder"] = "23H2 / 22.04 / 15.2 ..."
        apply_base_field_styles(self.fields)
        apply_select2(self.fields, ["family", "support_state"])

    def clean(self):
        cleaned = super().clean()
        family = cleaned.get("family")
        version = cleaned.get("version")
        if version and not family:
            self.add_error("family", "OS is required when version is set.")
        if isinstance(version, str):
            cleaned["version"] = version.strip()
        return cleaned


class PortCreateForm(forms.ModelForm):
    class Meta:
        model = Port
        fields = ("name", "port_kind", "notes")
        widgets = {
            "notes": forms.TextInput(),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        apply_base_field_styles(self.fields)
        apply_select2(self.fields, ["port_kind"])
        self.fields["name"].widget.attrs["placeholder"] = "LAN1"
        self.fields["notes"].widget.attrs["placeholder"] = "optional"


class PortEditForm(PortCreateForm):
    pass


class PortInterfaceCreateForm(forms.ModelForm):
    class Meta:
        model = NetworkInterface
        fields = ("identifier", "mac_address", "notes")
        widgets = {
            "notes": forms.TextInput(),
        }

    def __init__(self, *args, asset=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.asset = asset
        apply_base_field_styles(self.fields)
        self.fields["identifier"].widget.attrs["placeholder"] = "eth0"
        self.fields["mac_address"].widget.attrs["placeholder"] = "aa:bb:cc:dd:ee:ff"
        self.fields["notes"].widget.attrs["placeholder"] = "optional"

    def clean_identifier(self):
        identifier = self.cleaned_data["identifier"]
        if not self.asset:
            return identifier
        exists = NetworkInterface.objects.filter(asset=self.asset, identifier=identifier)
        if self.instance.pk:
            exists = exists.exclude(pk=self.instance.pk)
        if exists.exists():
            raise forms.ValidationError("Interface identifier must be unique per asset.")
        return identifier

    def save(self, *, asset, port):
        interface = super().save(commit=False)
        interface.asset = asset
        interface.port = port
        interface.active = True
        interface.full_clean()
        interface.save()
        return interface


class AssetFilterForm(forms.Form):
    q = forms.CharField(required=False, label="Search")


class PortInterfaceEditForm(PortInterfaceCreateForm):
    def save(self):
        interface = forms.ModelForm.save(self, commit=False)
        interface.full_clean()
        interface.save()
        return interface


class GuestSelfRegistrationForm(forms.Form):
    device_name = forms.CharField(required=False, max_length=200)
    owner_name = forms.CharField(required=True, max_length=200)
    owner_email = forms.EmailField(required=True)
    mac_address = forms.CharField(required=True, max_length=17)
    responsible_email = forms.EmailField(required=False)
    network = forms.ModelChoiceField(queryset=Network.objects.none(), required=True)
    valid_until = forms.DateTimeField(
        required=True,
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}),
        input_formats=["%Y-%m-%dT%H:%M"],
    )
    description = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(self, *args, **kwargs):
        self.request_user = kwargs.pop("user", None)
        super().__init__(*args, **kwargs)
        self.fields["network"].queryset = Network.objects.order_by("name")
        if self.request_user and self.request_user.is_authenticated:
            self.fields.pop("responsible_email", None)
        else:
            self.fields["responsible_email"].help_text = "Email must match an existing active system user."
        apply_base_field_styles(self.fields)

    def clean_mac_address(self):
        mac_address = normalize_mac(self.cleaned_data["mac_address"])
        validate_mac(mac_address)
        active_duplicate = GuestDevice.objects.filter(
            mac_address=mac_address,
            enabled=True,
            approval_status=GuestDevice.ApprovalStatus.APPROVED,
            valid_until__gte=timezone.now(),
        )
        if active_duplicate.exists():
            raise forms.ValidationError("This MAC address is already registered as an active guest device.")
        return mac_address

    def clean_responsible_email(self):
        responsible_email = self.cleaned_data["responsible_email"].strip().lower()
        responsible_user = User.objects.filter(email__iexact=responsible_email, is_active=True).first()
        if not responsible_user:
            raise forms.ValidationError("Responsible person email must belong to an active system user.")
        self.cleaned_data["responsible_user"] = responsible_user
        return responsible_email

    def clean(self):
        cleaned_data = super().clean()
        if self.request_user and self.request_user.is_authenticated:
            cleaned_data["responsible_user"] = self.request_user
            return cleaned_data

        responsible_email = cleaned_data.get("responsible_email", "").strip().lower()
        if not responsible_email:
            self.add_error("responsible_email", "Responsible person email is required.")
        return cleaned_data

    def clean_valid_until(self):
        valid_until = self.cleaned_data["valid_until"]
        if timezone.is_naive(valid_until):
            valid_until = timezone.make_aware(valid_until, timezone.get_current_timezone())
        if valid_until <= timezone.now():
            raise forms.ValidationError("Expiration must be in the future.")
        return valid_until

    def save(self):
        responsible_user = self.cleaned_data["responsible_user"]
        guest = GuestDevice(
            device_name=self.cleaned_data.get("device_name", "").strip(),
            owner_name=self.cleaned_data["owner_name"].strip(),
            owner_email=self.cleaned_data["owner_email"].strip().lower(),
            mac_address=self.cleaned_data["mac_address"],
            sponsor=responsible_user,
            network=self.cleaned_data["network"],
            valid_from=timezone.now(),
            valid_until=self.cleaned_data["valid_until"],
            description=self.cleaned_data.get("description", "").strip(),
            approval_status=GuestDevice.ApprovalStatus.PENDING,
            enabled=False,
        )
        guest.full_clean()
        guest.save()
        return guest


class QuickPortInterfaceForm(forms.Form):
    interface_name = forms.CharField(max_length=120, label="Interface name")
    port_kind = forms.ChoiceField(choices=Port.PortKind.choices, initial=Port.PortKind.RJ45, label="Port kind")
    description = forms.CharField(required=False, max_length=500, label="Description")
    mac_address = forms.CharField(required=False, max_length=17, label="MAC address")

    def __init__(self, *args, asset=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.asset = asset
        apply_base_field_styles(self.fields)
        apply_select2(self.fields, ["port_kind"])

    def clean_interface_name(self):
        name = self.cleaned_data["interface_name"].strip()
        if self.asset and NetworkInterface.objects.filter(asset=self.asset, identifier=name).exists():
            raise forms.ValidationError("Interface identifier must be unique per asset.")
        return name

    def clean_mac_address(self):
        mac = self.cleaned_data.get("mac_address", "").strip()
        if mac:
            mac = normalize_mac(mac)
            validate_mac(mac)
        return mac or None

    def save(self):
        from django.db import transaction

        name = self.cleaned_data["interface_name"]
        with transaction.atomic():
            port = Port.objects.create(
                asset=self.asset,
                name=name,
                port_kind=self.cleaned_data["port_kind"],
                notes=self.cleaned_data.get("description", ""),
                active=True,
            )
            interface = NetworkInterface(
                asset=self.asset,
                port=port,
                identifier=name,
                mac_address=self.cleaned_data.get("mac_address"),
                active=True,
            )
            interface.full_clean()
            interface.save()
        return port, interface


class NetworkApprovalActionForm(forms.Form):
    ACTION_CHOICES = [
        ("approve", "Approve"),
        ("reject", "Reject"),
    ]
    action = forms.ChoiceField(choices=ACTION_CHOICES)
    review_note = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        apply_base_field_styles(self.fields)
