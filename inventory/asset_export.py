"""Human-readable CSV / XLSX export of assets.

The export is meant to be read by people: column headers are labels, choice fields use
their display value and related records (OS, software, interfaces) are spelled out.
The XLSX variant adds one sheet per related record type so nothing has to be squeezed
into a single cell.

The asset sheet can still be fed back to the import: ``normalize_import_row`` maps the
labels of the importable columns back to the field names the import works with.
"""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass
from datetime import date, datetime

from dateutil.relativedelta import relativedelta
from django.utils import timezone

from .models import AssetTypeLifetime

MULTI_VALUE_SEPARATOR = "; "


@dataclass(frozen=True)
class Column:
    key: str
    label: str
    width: int = 18


ASSET_COLUMNS = (
    Column("name", "Hostname", 24),
    Column("asset_type", "Type", 12),
    Column("status", "Status", 12),
    Column("owner_name", "Owner name", 24),
    Column("owner", "Owner e-mail", 32),
    Column("groups", "Groups", 30),
    Column("tags", "Tags", 20),
    Column("location", "Location", 28),
    Column("asset_tag", "Asset tag", 16),
    Column("serial_number", "Serial number", 20),
    Column("manufacturer", "Manufacturer", 16),
    Column("model", "Model", 22),
    Column("commissioning_date", "Commissioning date", 14),
    Column("end_of_lifetime", "End of lifetime", 14),
    Column("lifetime_months", "Planned lifetime (months)", 12),
    Column("last_seen", "Last seen", 18),
    Column("last_checked_at", "Last checked", 18),
    Column("last_checked_by", "Last checked by", 28),
    Column("network_approval", "Network approval", 14),
    Column("operating_systems", "Operating systems", 38),
    Column("software", "Software", 46),
    Column("mac_addresses", "MAC addresses", 38),
    Column("ip_addresses", "IP addresses", 28),
    Column("interfaces", "Interfaces", 52),
    Column("notes", "Notes", 40),
    Column("metadata", "Metadata (JSON)", 30),
    Column("created_at", "Created", 18),
    Column("updated_at", "Updated", 18),
)

INTERFACE_COLUMNS = (
    Column("asset", "Hostname", 24),
    Column("identifier", "Interface", 16),
    Column("kind", "Kind", 10),
    Column("port", "Port", 14),
    Column("mac_address", "MAC address", 20),
    Column("ip_address", "IP address", 16),
    Column("network", "Network", 20),
    Column("ip_status", "IP status", 14),
    Column("dns_hostname", "DNS hostname", 24),
    Column("notes", "Notes", 30),
)

OS_COLUMNS = (
    Column("asset", "Hostname", 24),
    Column("os", "Operating system", 28),
    Column("version", "Version", 14),
    Column("patch_level", "Patch level", 20),
    Column("installed_on", "Installed on", 14),
    Column("support_state", "Support", 14),
    Column("catalog_support", "Vendor support", 14),
    Column("auto_updates", "Auto updates", 12),
)

SOFTWARE_COLUMNS = (
    Column("asset", "Hostname", 24),
    Column("software", "Software", 30),
    Column("category", "Category", 18),
    Column("version", "Version", 14),
    Column("license", "Shared license", 26),
    Column("license_key", "License key", 30),
    Column("license_seats", "License seats (used/total)", 14),
    Column("license_valid_until", "License valid until", 14),
    Column("notes", "Notes", 36),
)

# Import field name -> accepted header spellings (lower-case). The field name itself is
# always accepted, so files written for the old machine-readable format keep working.
IMPORT_HEADER_ALIASES = {
    "name": ("hostname",),
    "asset_type": ("type",),
    "status": (),
    "owner": ("owner e-mail", "owner email"),
    "groups": (),
    "asset_tag": ("asset tag",),
    "serial_number": ("serial number",),
    "manufacturer": (),
    "model": (),
    "commissioning_date": ("commissioning date",),
    "notes": (),
    "metadata": ("metadata (json)",),
}
_IMPORT_HEADER_LOOKUP = {
    spelling: field
    for field, aliases in IMPORT_HEADER_ALIASES.items()
    for spelling in (field, *aliases)
}


def normalize_import_row(row: dict) -> dict:
    """Map export labels ("Asset tag") back to import field names ("asset_tag").

    Columns the import does not know are dropped; a field name wins over its label when a
    file happens to contain both.
    """
    normalized = {}
    for header, value in row.items():
        key = " ".join(str(header or "").strip().lower().split())
        field = _IMPORT_HEADER_LOOKUP.get(key)
        if field is None:
            continue
        if field in normalized and key != field:
            continue
        normalized[field] = value
    return normalized


def with_export_related(queryset):
    """Relations the export reads on top of ``with_asset_table_related``."""
    return queryset.select_related("last_checked_by")


def _local(value):
    """Naive local datetime: spreadsheets cannot store time zones."""
    if value is None:
        return None
    if isinstance(value, datetime) and timezone.is_aware(value):
        return timezone.localtime(value).replace(tzinfo=None, microsecond=0)
    return value


def _text(value) -> str:
    """Plain-text form of a cell value for CSV."""
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M")
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _join(values) -> str:
    return MULTI_VALUE_SEPARATOR.join(str(value) for value in values if value not in (None, ""))


def _user_name(user) -> str:
    if user is None:
        return ""
    return user.get_full_name() or user.email or user.get_username()


def _os_label(os_entry) -> str:
    label = os_entry.family.name_flavor
    return f"{label} {os_entry.version}" if os_entry.version else label


def _os_entries(asset):
    """OS records oldest first, the order the asset table shows them in (dual boot)."""
    return sorted(asset.os_entries.all(), key=lambda os_entry: os_entry.pk)


def _software_label(entry) -> str:
    return f"{entry.software.name} {entry.version}" if entry.version else entry.software.name


def _interface_label(interface) -> str:
    parts = [f"{interface.identifier} ({interface.kind_label})"]
    if interface.mac_address:
        parts.append(interface.mac_address)
    addresses = [ip.address for ip in interface.ip_addresses.all()]
    if addresses:
        parts.append("IP " + ", ".join(addresses))
    return " ".join(parts)


class AssetExport:
    """Builds the export tables for a queryset of assets visible to ``user``."""

    def __init__(self, assets, user):
        self.assets = list(assets)
        self.user = user
        self._lifetimes = dict(AssetTypeLifetime.objects.values_list("asset_type", "planned_lifetime_months"))
        if user.is_superuser:
            self._admin_group_ids = None
        else:
            self._admin_group_ids = set(user.asset_admin_groups.values_list("id", flat=True))

    def _can_edit(self, asset) -> bool:
        """Mirror of ``can_edit_asset`` on prefetched groups (license keys are editor-only)."""
        if self._admin_group_ids is None:
            return True
        return any(group.id in self._admin_group_ids for group in asset.groups.all())

    def _lifetime_months(self, asset):
        return asset.lifetime_override_months or self._lifetimes.get(asset.asset_type)

    def _end_of_lifetime(self, asset):
        months = self._lifetime_months(asset)
        if months and asset.commissioning_date:
            return asset.commissioning_date + relativedelta(months=months)
        return None

    @staticmethod
    def _software(asset):
        entries = getattr(asset, "active_software", None)
        if entries is None:
            entries = list(
                asset.software_entries.filter(active=True).select_related("software__category", "license")
            )
        return entries

    # -- tables -----------------------------------------------------------------

    def asset_rows(self):
        for asset in self.assets:
            interfaces = list(asset.interfaces.all())
            approvals = list(asset.approval_requests.all())
            yield [
                asset.name,
                asset.get_asset_type_display(),
                asset.get_status_display(),
                _user_name(asset.owner) if asset.owner_id else "",
                asset.owner.email if asset.owner_id else "",
                _join(group.name for group in asset.groups.all()),
                _join(tag.name for tag in asset.tags.all()),
                asset.location.path_label if asset.location_id else "",
                asset.asset_tag,
                asset.serial_number,
                asset.manufacturer,
                asset.model,
                asset.commissioning_date,
                self._end_of_lifetime(asset),
                self._lifetime_months(asset),
                _local(asset.last_seen),
                _local(asset.last_checked_at),
                (asset.last_checked_by.email if asset.last_checked_by_id else asset.get_last_check_source_display())
                if asset.last_checked_at
                else "",
                approvals[0].get_status_display() if approvals else "",
                _join(_os_label(os_entry) for os_entry in _os_entries(asset)),
                _join(_software_label(entry) for entry in self._software(asset)),
                _join(interface.mac_address for interface in interfaces),
                _join(ip.address for interface in interfaces for ip in interface.ip_addresses.all()),
                _join(_interface_label(interface) for interface in interfaces),
                asset.notes,
                json.dumps(asset.metadata, ensure_ascii=False) if asset.metadata else "",
                _local(asset.created_at),
                _local(asset.updated_at),
            ]

    def interface_rows(self):
        for asset in self.assets:
            for interface in asset.interfaces.all():
                base = [
                    asset.name,
                    interface.identifier,
                    interface.kind_label,
                    interface.port.name if interface.port_id else "",
                    interface.mac_address or "",
                ]
                addresses = list(interface.ip_addresses.all())
                if not addresses:
                    yield [*base, "", "", "", "", interface.notes]
                for ip in addresses:
                    yield [
                        *base,
                        ip.address,
                        ip.network.name,
                        ip.get_status_display(),
                        ip.hostname,
                        interface.notes,
                    ]

    def os_rows(self):
        for asset in self.assets:
            for os_entry in _os_entries(asset):
                yield [
                    asset.name,
                    os_entry.family.name_flavor,
                    os_entry.version,
                    os_entry.patch_level,
                    os_entry.installed_on,
                    os_entry.get_support_state_display(),
                    os_entry.family.get_support_status_display(),
                    "Yes" if os_entry.auto_updates_enabled else "No",
                ]

    def software_rows(self):
        usage = {}
        for asset in self.assets:
            can_edit = self._can_edit(asset)
            for entry in self._software(asset):
                license = entry.license
                seats = ""
                if license is not None:
                    if license.pk not in usage:
                        usage[license.pk] = license.usage_label
                    seats = usage[license.pk]
                key = (license.license_key if license is not None else "") or entry.license_key
                yield [
                    asset.name,
                    entry.software.name,
                    entry.software.category.name if entry.software.category_id else "",
                    entry.version,
                    license.label if license is not None else "",
                    key if can_edit else "",
                    seats,
                    license.valid_until if license is not None else None,
                    entry.notes,
                ]

    # -- writers ----------------------------------------------------------------

    def write_csv(self, stream) -> None:
        writer = csv.writer(stream)
        writer.writerow([column.label for column in ASSET_COLUMNS])
        for row in self.asset_rows():
            writer.writerow([_text(value) for value in row])

    def xlsx_bytes(self) -> bytes:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.utils import get_column_letter

        header_font = Font(bold=True, color="FFFFFF")
        header_fill = PatternFill("solid", fgColor="1E293B")
        header_alignment = Alignment(vertical="center", wrap_text=True)
        cell_alignment = Alignment(vertical="top", wrap_text=True)

        workbook = Workbook()
        sheets = (
            ("Assets", ASSET_COLUMNS, self.asset_rows()),
            ("Interfaces", INTERFACE_COLUMNS, self.interface_rows()),
            ("Operating systems", OS_COLUMNS, self.os_rows()),
            ("Software", SOFTWARE_COLUMNS, self.software_rows()),
        )
        for index, (title, columns, rows) in enumerate(sheets):
            sheet = workbook.active if index == 0 else workbook.create_sheet()
            sheet.title = title
            sheet.append([column.label for column in columns])
            for row in rows:
                sheet.append(row)
            for cell in sheet[1]:
                cell.font = header_font
                cell.fill = header_fill
                cell.alignment = header_alignment
            sheet.row_dimensions[1].height = 32
            for column_index, column in enumerate(columns, start=1):
                sheet.column_dimensions[get_column_letter(column_index)].width = column.width
            for row_cells in sheet.iter_rows(min_row=2):
                for cell in row_cells:
                    cell.alignment = cell_alignment
                    if isinstance(cell.value, datetime):
                        cell.number_format = "yyyy-mm-dd hh:mm"
                    elif isinstance(cell.value, date):
                        cell.number_format = "yyyy-mm-dd"
            sheet.freeze_panes = "B2"
            sheet.auto_filter.ref = sheet.dimensions

        buffer = io.BytesIO()
        workbook.save(buffer)
        return buffer.getvalue()
