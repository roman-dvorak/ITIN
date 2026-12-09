import csv
import io
import json
from datetime import date, datetime

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.db.models import Count, Prefetch, Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.cache import patch_vary_headers
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import View
from django.views.generic import DetailView, ListView, TemplateView

from . import asset_filters
from .access import can_edit_asset, visible_assets_for_user, visible_locations_for_user
from .asset_export import AssetExport, normalize_import_row, with_export_related
from .asset_filters import filter_asset_queryset
from .forms import (
    AssetEditForm,
    AssetQuickEditForm,
    AssetSoftwareForm,
    AssetOSFeaturesForm,
    GuestSelfRegistrationForm,
    NetworkApprovalActionForm,
    PortCreateForm,
    PortEditForm,
    PortInterfaceCreateForm,
    PortInterfaceEditForm,
    QuickPortInterfaceForm,
    SoftwareLicenseForm,
)
from .models import (
    Asset,
    AssetOS,
    AssetSoftware,
    GuestDevice,
    IPAddress,
    Network,
    NetworkApprovalRequest,
    NetworkInterface,
    OrganizationalGroup,
    OSFamily,
    Location,
    Port,
    Software,
    SoftwareLicense,
    TaskRun,
)

User = get_user_model()


# Columns understood by the CSV/XLSX import. The export (inventory/asset_export.py) writes
# human-readable labels; the import accepts both these names and the export labels.
ASSET_IMPORT_COLUMNS = (
    "name",
    "asset_type",
    "status",
    "owner",
    "groups",
    "asset_tag",
    "serial_number",
    "manufacturer",
    "model",
    "commissioning_date",
    "notes",
    "metadata",
)
COMMISSIONING_DATE_FORMATS = ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%d.%m.%Y", "%d. %m. %Y")


def user_can_edit_any_asset(user) -> bool:
    return bool(user.is_superuser or user.asset_admin_groups.exists())


def user_has_admin_access(user) -> bool:
    return bool(user.is_authenticated and user.is_staff)


def visible_users_for_user(user):
    queryset = User.objects.filter(is_active=True)
    if user.is_superuser:
        return queryset
    if user.is_staff:
        managed_groups = user.asset_admin_groups.all()
        return queryset.filter(
            Q(pk=user.pk) | Q(asset_member_groups__in=managed_groups) | Q(asset_admin_groups__in=managed_groups)
        ).distinct()
    return queryset.filter(pk=user.pk)


def visible_groups_for_user(user):
    if user.is_superuser:
        return OrganizationalGroup.objects.all()
    return OrganizationalGroup.objects.filter(Q(members=user) | Q(admins=user)).distinct()


def with_asset_table_related(queryset):
    interface_queryset = (
        NetworkInterface.objects.filter(active=True)
        .select_related("port")
        .order_by("identifier")
        .prefetch_related(
            Prefetch(
                "ip_addresses",
                queryset=IPAddress.objects.filter(active=True).select_related("network"),
            )
        )
    )
    latest_approval_qs = NetworkApprovalRequest.objects.order_by("-requested_at")
    software_queryset = (
        AssetSoftware.objects.filter(active=True)
        .select_related("software__category", "license")
        .order_by("software__name", "id")
    )
    return queryset.select_related("owner", "location", "location__parent").prefetch_related(
        "groups",
        "tags",
        "os_entries__family",
        Prefetch("interfaces", queryset=interface_queryset),
        Prefetch("approval_requests", queryset=latest_approval_qs),
        Prefetch("software_entries", queryset=software_queryset, to_attr="active_software"),
    )


def _parse_commissioning_date(raw_value):
    """Parse a date from an import cell; returns None for an empty cell."""
    if isinstance(raw_value, datetime):
        return raw_value.date()
    if isinstance(raw_value, date):
        return raw_value
    text = str(raw_value or "").strip()
    if not text:
        return None
    for date_format in COMMISSIONING_DATE_FORMATS:
        try:
            return datetime.strptime(text, date_format).date()
        except ValueError:
            continue
    raise ValueError(f"Invalid commissioning_date '{text}'. Use YYYY-MM-DD or DD.MM.YYYY.")


def _parse_groups(raw_value: str):
    if not raw_value:
        return []
    return [item.strip() for item in raw_value.split(";") if item.strip()]


def _resolve_owner(owner_value: str):
    owner_value = (owner_value or "").strip()
    if not owner_value:
        return None
    user = User.objects.filter(email__iexact=owner_value, is_active=True).first()
    if user:
        return user
    if owner_value.isdigit():
        return User.objects.filter(pk=int(owner_value), is_active=True).first()
    return User.objects.filter(username=owner_value, is_active=True).first()


def _update_asset_from_row(*, asset: Asset, row: dict, user, creating: bool):
    group_names = _parse_groups(row.get("groups", ""))
    if group_names:
        groups = list(OrganizationalGroup.objects.filter(name__in=group_names).distinct())
        missing = sorted(set(group_names) - {group.name for group in groups})
        if missing:
            raise ValueError(f"Unknown groups: {', '.join(missing)}.")
        if not user.is_superuser:
            allowed_ids = set(user.asset_admin_groups.values_list("id", flat=True))
            if any(group.id not in allowed_ids for group in groups):
                raise ValueError("Group assignment is outside your managed groups.")
    else:
        groups = []

    owner = _resolve_owner(row.get("owner", "")) or user
    if not owner:
        raise ValueError("Owner is required.")

    asset_type = (row.get("asset_type") or Asset.AssetType.COMPUTER).strip().upper()
    allowed_asset_types = {choice[0] for choice in Asset.AssetType.choices}
    if asset_type not in allowed_asset_types:
        raise ValueError(f"Invalid asset_type '{asset_type}'.")

    status = (row.get("status") or Asset.Status.ACTIVE).strip().upper()
    allowed_statuses = {choice[0] for choice in Asset.Status.choices}
    if status not in allowed_statuses:
        raise ValueError(f"Invalid status '{status}'.")

    metadata_raw = (row.get("metadata") or "").strip()
    if metadata_raw:
        try:
            metadata = json.loads(metadata_raw)
        except json.JSONDecodeError as error:
            raise ValueError("Metadata must be valid JSON.") from error
        if not isinstance(metadata, dict):
            raise ValueError("Metadata must be a JSON object.")
    else:
        metadata = {}

    if creating and not user.is_superuser and not groups:
        raise ValueError("Group is required for new assets.")

    # Optional column: an empty cell keeps the stored date, so partial files never wipe it.
    commissioning_date = _parse_commissioning_date(row.get("commissioning_date"))

    asset.asset_type = asset_type
    asset.status = status
    asset.owner = owner
    asset.asset_tag = (row.get("asset_tag") or "").strip()
    asset.serial_number = (row.get("serial_number") or "").strip()
    asset.manufacturer = (row.get("manufacturer") or "").strip()
    asset.model = (row.get("model") or "").strip()
    asset.notes = (row.get("notes") or "").strip()
    asset.metadata = metadata
    if commissioning_date:
        asset.commissioning_date = commissioning_date
    asset.full_clean()
    asset.save()

    if groups:
        asset.groups.set(groups)
    elif creating:
        asset.groups.clear()


class HomeView(LoginRequiredMixin, TemplateView):
    template_name = "inventory/home.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        assets = visible_assets_for_user(user)
        groups = visible_groups_for_user(user)
        now = timezone.now()

        if user.is_superuser:
            guest_devices = GuestDevice.objects.all()
        else:
            guest_devices = GuestDevice.objects.filter(Q(sponsor=user) | Q(groups__in=groups)).distinct()
        status_items = (
            assets.values("status")
            .annotate(total=Count("id"))
            .order_by("status")
        )
        status_map = {item["status"]: item["total"] for item in status_items}
        status_cards = [
            {"label": label, "code": code, "count": status_map.get(code, 0)}
            for code, label in Asset.Status.choices
        ]
        computers = assets.filter(asset_type__in=[Asset.AssetType.COMPUTER, Asset.AssetType.NOTEBOOK])
        active_computers = computers.filter(status=Asset.Status.ACTIVE).count()
        inactive_computers = computers.exclude(status=Asset.Status.ACTIVE).count()
        assets_without_os = assets.filter(os_entries__isnull=True).distinct().count()
        assets_with_os = assets.count() - assets_without_os
        assets_without_mac = assets.exclude(interfaces__mac_address__isnull=False).distinct().count()
        active_interfaces = NetworkInterface.objects.filter(asset__in=assets, active=True).count()
        active_ports = Port.objects.filter(asset__in=assets, active=True).count()
        os_items = (
            computers.filter(os_entries__isnull=False)
            .values("os_entries__family__family", "os_entries__family__name", "os_entries__family__flavor")
            .annotate(total=Count("id"))
            .order_by("os_entries__family__family", "os_entries__family__name", "os_entries__family__flavor")
        )
        family_labels = dict(OSFamily.FamilyType.choices)
        os_distribution = [
            {
                "family": family_labels.get(
                    item["os_entries__family__family"],
                    item["os_entries__family__family"] or "Other",
                ),
                "name": item["os_entries__family__name"],
                "flavor": item["os_entries__family__flavor"],
                "label": (
                    f"{item['os_entries__family__name']} - {item['os_entries__family__flavor']}"
                    if item["os_entries__family__flavor"]
                    else item["os_entries__family__name"]
                ),
                "count": item["total"],
            }
            for item in os_items
        ]
        without_os = computers.filter(os_entries__isnull=True).distinct().count()
        if without_os:
            os_distribution.append({"family": "No OS", "name": "Without OS", "flavor": None, "label": "Without OS", "count": without_os})
        asset_type_distribution = [
            {"label": label, "count": assets.filter(asset_type=code).count()}
            for code, label in Asset.AssetType.choices
        ]
        groups_with_counts = list(
            groups.annotate(total=Count("assets", filter=Q(assets__in=assets), distinct=True))
            .filter(total__gt=0)
            .order_by("-total", "name")
        )
        top_groups = groups_with_counts[:10]
        other_groups_total = sum(group.total for group in groups_with_counts[10:])
        group_distribution = [{"label": group.name, "count": group.total} for group in top_groups]
        if other_groups_total:
            group_distribution.append({"label": "Other", "count": other_groups_total})

        context.update(
            {
                "total_assets": assets.count(),
                "total_computers": computers.count(),
                "total_groups": groups.count(),
                "total_networks": Network.objects.count(),
                "active_guests": guest_devices.filter(
                    enabled=True,
                    approval_status=GuestDevice.ApprovalStatus.APPROVED,
                    valid_from__lte=now,
                    valid_until__gte=now,
                ).count(),
                "assets_with_ip": assets.filter(interfaces__ip_addresses__active=True).distinct().count(),
                "assets_with_os": assets_with_os,
                "assets_without_os": assets_without_os,
                "assets_without_mac": assets_without_mac,
                "active_interfaces": active_interfaces,
                "active_ports": active_ports,
                "status_cards": status_cards,
                "os_distribution": os_distribution,
                "asset_type_distribution": asset_type_distribution,
                "group_distribution": group_distribution,
                "computer_activity_distribution": [
                    {"label": "Active", "count": active_computers},
                    {"label": "Inactive", "count": inactive_computers},
                ],
            }
        )
        return context


TABLE_MAC_PREVIEW = 2
TABLE_SOFTWARE_PREVIEW = 2


def annotate_asset_for_table(asset, *, today=None, now=None):
    """Attach computed display attributes used by the asset table row partial."""

    today = today or date.today()
    now = now or timezone.now()
    # Interfaces with a MAC, default ethernet/wifi first; the table shows two, the rest in a bubble.
    kind_order = {"ethernet": 0, "wifi": 1}
    mac_interfaces = sorted(
        (interface for interface in asset.interfaces.all() if interface.mac_address),
        key=lambda interface: (kind_order.get(interface.kind, 2), interface.identifier),
    )
    asset.mac_interfaces = mac_interfaces
    asset.mac_preview = mac_interfaces[:TABLE_MAC_PREVIEW]
    asset.mac_extra = mac_interfaces[TABLE_MAC_PREVIEW:]
    asset.mac_extra_count = len(asset.mac_extra)
    # All OS records, oldest first, so dual boot machines show both systems.
    asset.os_list = sorted(asset.os_entries.all(), key=lambda os_entry: os_entry.pk)
    os_labels = []
    asset.os_unsupported = False
    for os_entry in asset.os_list:
        label = os_entry.family.name_flavor
        if os_entry.version:
            label = f"{label} {os_entry.version}"
        os_labels.append(label)
        if os_entry.family.support_status == OSFamily.SupportStatus.UNSUPPORTED:
            asset.os_unsupported = True
    asset.os_display = ", ".join(os_labels)
    software = getattr(asset, "active_software", None)
    if software is None:
        software = list(asset.software_entries.filter(active=True).select_related("software__category", "license"))
    asset.software_list = software
    asset.software_preview = software[:TABLE_SOFTWARE_PREVIEW]
    asset.software_extra_count = max(len(software) - TABLE_SOFTWARE_PREVIEW, 0)

    # Calculate lifecycle percentage (effective_lifetime_months / end_of_lifetime query the DB: call once)
    asset.lifecycle_percentage = None
    asset.lifecycle_dashoffset = None
    asset.lifecycle_color = "#10b981"  # green
    lifetime_months = asset.effective_lifetime_months if asset.commissioning_date else None
    asset.end_of_lifetime_date = asset.end_of_lifetime if lifetime_months else None
    if asset.commissioning_date and lifetime_months:
        end_of_lifetime = asset.end_of_lifetime_date
        if end_of_lifetime and end_of_lifetime <= today:
            asset.lifecycle_percentage = 100
        elif asset.commissioning_date >= today:
            asset.lifecycle_percentage = 0
        else:
            total_days = (end_of_lifetime - asset.commissioning_date).days if end_of_lifetime else (lifetime_months * 30)
            days_passed = (today - asset.commissioning_date).days
            asset.lifecycle_percentage = min(100, int((days_passed / total_days) * 100)) if total_days > 0 else 0

        # Calculate SVG circle stroke-dashoffset (circumference = 2 * π * r = 2 * π * 8 ≈ 50.27)
        if asset.lifecycle_percentage is not None:
            circumference = 50.27
            progress = (asset.lifecycle_percentage / 100) * circumference
            asset.lifecycle_dashoffset = circumference - progress

            # Set color based on percentage
            if asset.lifecycle_percentage > 80:
                asset.lifecycle_color = "#ef4444"  # red
            elif asset.lifecycle_percentage > 60:
                asset.lifecycle_color = "#f59e0b"  # orange

    # Calculate activity status based on last_seen; activity_code is the value of the
    # "activity" list filter (asset_filters.ACTIVITY_CHOICES) for the same bucket.
    if asset.last_seen:
        time_since_seen = now - asset.last_seen
        if time_since_seen.days <= 7:
            asset.activity_code = "week"
            asset.activity_status = "This week"
            asset.activity_color = "#10b981"  # green
        elif time_since_seen.days <= 30:
            asset.activity_code = "month"
            asset.activity_status = "Month"
            asset.activity_color = "#f59e0b"  # orange
        elif time_since_seen.days <= 90:
            asset.activity_code = "quarter"
            asset.activity_status = "3 months"
            asset.activity_color = "#ef4444"  # red
        else:
            asset.activity_code = "inactive"
            asset.activity_status = "Inactive"
            asset.activity_color = "#6b7280"  # gray
    else:
        asset.activity_code = "unknown"
        asset.activity_status = "Unknown"
        asset.activity_color = "#9ca3af"  # light gray

    # Approval status badge
    approvals = list(asset.approval_requests.all())
    if approvals:
        latest = approvals[0]
        asset.approval_status_display = latest.status
        color_map = {
            "APPROVED": "emerald",
            "PENDING": "amber",
            "REJECTED": "red",
            "REVOKED": "slate",
        }
        asset.approval_color = color_map.get(latest.status, "slate")
    else:
        asset.approval_status_display = None
        asset.approval_color = None
    return asset


def software_section_context(user, asset, *, form=None, editing_id=None, adding=False):
    """Context for partials/asset_software_section.html."""
    return {
        "asset": asset,
        "software_entries": list(
            asset.software_entries.filter(active=True).select_related(
                "software__category", "license__software"
            )
        ),
        "software_can_edit": can_edit_asset(user, asset),
        "software_form": form,
        "software_editing_id": editing_id,
        "software_adding": adding,
        "software_names": list(Software.objects.values_list("name", flat=True)),
    }


class HtmxLoginRequiredMixin(LoginRequiredMixin):
    """LoginRequiredMixin for views that HTMX calls from the asset list.

    The usual redirect to the login page would be followed by the XHR and the login page
    swapped into the list. An expired session reloads the page instead, which then takes
    the normal route to the login form and back.
    """

    def handle_no_permission(self):
        if self.request.headers.get("HX-Request") and not self.request.user.is_authenticated:
            response = HttpResponse(status=401)
            response["HX-Refresh"] = "true"
            return response
        return super().handle_no_permission()


class AssetListView(HtmxLoginRequiredMixin, ListView):
    """Asset list; filtering, sorting and the column menus live in inventory/asset_filters.py."""

    model = Asset
    template_name = "inventory/asset_list.html"
    # The part of the page (filter panel, pagination, table) that HTMX requests re-render.
    browser_partial = "asset-browser"
    context_object_name = "assets"
    paginate_by = asset_filters.DEFAULT_PAGE_SIZE
    page_size_options = asset_filters.PAGE_SIZES

    def setup(self, request, *args, **kwargs):
        super().setup(request, *args, **kwargs)
        # One instant for the whole request, so the Activity badge and filter agree.
        self.now = timezone.now()
        self.state = asset_filters.parse_asset_list_state(request.GET)

    def is_fragment_request(self):
        headers = self.request.headers
        return bool(headers.get("HX-Request")) and not headers.get("HX-History-Restore-Request")

    def get_template_names(self):
        if self.is_fragment_request():
            return [f"{self.template_name}#{self.browser_partial}"]
        return [self.template_name]

    def get_paginate_by(self, queryset):
        return self.state.page_size

    def get_queryset(self):
        self.visible_assets = visible_assets_for_user(self.request.user)
        queryset = asset_filters.apply_filters(
            with_asset_table_related(self.visible_assets), self.state, now=self.now
        )
        return asset_filters.apply_sort(queryset, self.state)

    def paginate_queryset(self, queryset, page_size):
        """Clamp an out-of-range page to the last one instead of answering 404.

        Narrowing the filters can leave the requested page behind; HTMX does not swap
        error responses, so the user would see nothing happen.
        """
        paginator = self.get_paginator(
            queryset,
            page_size,
            orphans=self.get_paginate_orphans(),
            allow_empty_first_page=self.get_allow_empty(),
        )
        raw_page = self.request.GET.get(self.page_kwarg) or 1
        page = paginator.get_page(paginator.num_pages if raw_page == "last" else raw_page)
        return paginator, page, page.object_list, page.has_other_pages()

    def render_to_response(self, context, **response_kwargs):
        response = super().render_to_response(context, **response_kwargs)
        # The same URL answers with the full page or only the fragment.
        patch_vary_headers(response, ("HX-Request",))
        if self.is_fragment_request():
            # The address bar shows the validated state, not the request as sent: forms also
            # submit empty fields ("q="), and the page may have been clamped to the last one.
            response["HX-Push-Url"] = asset_filters.current_list_url(self.state, context["page_obj"].number)
        return response

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        assets_for_table = list(context.get("object_list", self.object_list))
        today = date.today()

        for asset in assets_for_table:
            annotate_asset_for_table(asset, today=today, now=self.now)

        def selected(name):
            return [value.strip() for value in self.request.GET.getlist(name) if value.strip()]

        context["assets"] = assets_for_table
        context["total_filtered"] = context["paginator"].count if context.get("paginator") else len(assets_for_table)
        context["query"] = self.request.GET.get("q", "").strip()
        context["per_page"] = self.get_paginate_by(self.object_list)
        context["per_page_options"] = self.page_size_options
        context["status_filters"] = selected("status")
        context["owner_filters"] = selected("owner")
        context["group_filters"] = selected("group")
        context["os_family_filters"] = selected("os_family")
        context["asset_type_filters"] = selected("asset_type")
        context["tag_filters"] = selected("tag")
        context["status_choices"] = Asset.Status.choices
        context["asset_type_choices"] = Asset.AssetType.choices
        # owner/group/os_family/tag choices (every value on a visible asset), columns,
        # active_filters, has_filters, clear_filters_url, none_labels, panel_carry_params.
        context.update(asset_filters.list_context(self.state, self.visible_assets))
        # Built from the validated state like every other link of the list.
        context["page_query"] = asset_filters.list_query(self.state)
        context["page_query_without_per_page"] = asset_filters.list_query(self.state, remove=("per_page",))
        context["can_edit"] = user_can_edit_any_asset(self.request.user)
        context["can_access_admin"] = user_has_admin_access(self.request.user)
        context["can_create"] = user_can_edit_any_asset(self.request.user)
        return context


class AssetFilterMenuView(HtmxLoginRequiredMixin, View):
    """Body of one column menu of the asset table (sort actions, filter, values with counts).

    Loaded lazily when the menu opens; always a fragment. The column's own parameters in
    the request are the current ticks, ``menu_q`` narrows a long list of values.
    """

    template_name = "inventory/partials/asset_filter_menu.html"

    def get(self, request, column):
        if column not in asset_filters.COLUMNS_BY_KEY:
            raise Http404("Unknown column.")
        menu = asset_filters.menu_context(column, request.GET, visible_assets_for_user(request.user))
        return render(request, self.template_name, {"menu": menu})


class AssetCellFilterView(HtmxLoginRequiredMixin, View):
    """A click on a value in a table cell: show only the assets with that value.

    Redirects to the asset list. When the click came from the list itself, its other
    filters, sorting and page size are kept (HTMX sends HX-Current-URL, a plain link the
    Referer); only the query string of that URL is read, never its host.
    """

    def get(self, request, param, value):
        if param not in asset_filters.CELL_FILTER_PARAMS:
            raise Http404("Unknown filter.")
        current_url = request.headers.get("HX-Current-URL") or request.headers.get("Referer") or ""
        return redirect(asset_filters.cell_filter_url(param, value, current_url))


class AssetCreateView(LoginRequiredMixin, View):
    template_name = "inventory/asset_create.html"

    def dispatch(self, request, *args, **kwargs):
        if not user_can_edit_any_asset(request.user):
            raise PermissionDenied("Missing permission to create assets.")
        return super().dispatch(request, *args, **kwargs)

    def get(self, request):
        initial = {
            "owner": request.user.pk,
            "groups": list(request.user.asset_admin_groups.values_list("pk", flat=True)),
        }
        form = AssetEditForm(user=request.user, prefix="asset", initial=initial)
        return render(request, self.template_name, {"form": form})

    def post(self, request):
        form = AssetEditForm(request.POST, user=request.user, prefix="asset")
        if form.is_valid():
            asset = form.save()
            messages.success(request, f"Asset {asset.name} created.")
            return redirect("inventory:asset-edit", pk=asset.pk)
        return render(request, self.template_name, {"form": form}, status=400)


class AssetExportView(LoginRequiredMixin, View):
    """Human-readable export of the (filtered) asset list; see inventory/asset_export.py."""

    def get(self, request):
        export_format = request.GET.get("format", "csv").lower()
        queryset = filter_asset_queryset(
            with_export_related(with_asset_table_related(visible_assets_for_user(request.user))),
            request.GET,
        )
        export = AssetExport(queryset, request.user)
        filename = f"assets-export-{timezone.localdate().isoformat()}"
        if export_format == "xlsx":
            try:
                content = export.xlsx_bytes()
            except ImportError:
                messages.error(request, "XLSX export requires openpyxl.")
                return redirect("inventory:asset-list")
            response = HttpResponse(
                content,
                content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
            response["Content-Disposition"] = f'attachment; filename="{filename}.xlsx"'
            return response

        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="{filename}.csv"'
        # Byte order mark so spreadsheet applications detect UTF-8 (diacritics in names).
        response.write("\ufeff")
        export.write_csv(response)
        return response


class AssetImportView(LoginRequiredMixin, View):
    def post(self, request):
        if not user_can_edit_any_asset(request.user):
            raise PermissionDenied("Missing permission to import assets.")

        upload = request.FILES.get("file")
        if upload is None:
            messages.error(request, "Upload a CSV or XLSX file.")
            return redirect("inventory:asset-list")

        filename = upload.name.lower()
        try:
            if filename.endswith(".xlsx"):
                rows = self._rows_from_xlsx(upload)
            elif filename.endswith(".csv"):
                rows = self._rows_from_csv(upload)
            else:
                messages.error(request, "Unsupported format. Use .csv or .xlsx.")
                return redirect("inventory:asset-list")
        except RuntimeError as error:
            messages.error(request, str(error))
            return redirect("inventory:asset-list")
        except UnicodeDecodeError:
            messages.error(request, "CSV file must be UTF-8 encoded.")
            return redirect("inventory:asset-list")
        except Exception as error:  # noqa: BLE001
            messages.error(request, f"Import failed: {error}")
            return redirect("inventory:asset-list")

        if not rows:
            messages.error(request, "Import file is empty.")
            return redirect("inventory:asset-list")

        # Accept both field names and the labels written by the export ("Hostname", "Asset tag").
        rows = [normalize_import_row(row) for row in rows]

        if "name" not in rows[0]:
            messages.error(request, "Missing required column: name.")
            return redirect("inventory:asset-list")

        created_count = 0
        updated_count = 0
        errors = []

        for index, row in enumerate(rows, start=2):
            name = (row.get("name") or "").strip()
            if not name:
                errors.append(f"Row {index}: name is required.")
                continue

            asset = Asset.objects.filter(name=name).first()
            creating = asset is None
            if creating:
                asset = Asset(name=name, owner=request.user)
            elif not can_edit_asset(request.user, asset):
                errors.append(f"Row {index}: no edit permission for asset '{name}'.")
                continue

            try:
                _update_asset_from_row(asset=asset, row=row, user=request.user, creating=creating)
            except ValueError as error:
                errors.append(f"Row {index}: {error}")
                continue
            if creating:
                created_count += 1
            else:
                updated_count += 1

        if created_count or updated_count:
            messages.success(request, f"Import finished: created {created_count}, updated {updated_count}.")
        if errors:
            for error in errors[:10]:
                messages.error(request, error)
            if len(errors) > 10:
                messages.error(request, f"{len(errors) - 10} more rows failed.")
        return redirect("inventory:asset-list")

    @staticmethod
    def _rows_from_csv(upload):
        decoded = upload.read().decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(decoded))
        return [dict(row) for row in reader]

    @staticmethod
    def _rows_from_xlsx(upload):
        try:
            from openpyxl import load_workbook
        except ImportError as error:
            raise RuntimeError("XLSX import requires openpyxl.") from error

        workbook = load_workbook(upload, read_only=True, data_only=True)
        sheet = workbook.active
        rows = list(sheet.iter_rows(values_only=True))
        if not rows:
            return []
        header = [str(value).strip() if value is not None else "" for value in rows[0]]
        parsed = []
        for values in rows[1:]:
            row_data = {}
            for idx, key in enumerate(header):
                if not key:
                    continue
                value = values[idx] if idx < len(values) else None
                row_data[key] = "" if value is None else str(value)
            parsed.append(row_data)
        workbook.close()
        return parsed


class AssetImportTemplateView(LoginRequiredMixin, View):
    def get(self, _request):
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = 'attachment; filename="assets-import-template.csv"'
        writer = csv.writer(response)
        writer.writerow(ASSET_IMPORT_COLUMNS)
        return response


class AssetDetailView(LoginRequiredMixin, DetailView):
    model = Asset
    template_name = "inventory/asset_detail.html"
    context_object_name = "asset"

    def get_queryset(self):
        return (
            visible_assets_for_user(self.request.user)
            .select_related("owner", "location", "location__parent", "last_checked_by")
            .prefetch_related(
                "groups",
                "os_entries__family",
                "interfaces__ip_addresses__network",
                "ports__port_interfaces__ip_addresses__network",
            )
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        asset = context["asset"]
        context["can_edit"] = can_edit_asset(self.request.user, asset)
        context["can_access_admin"] = user_has_admin_access(self.request.user)
        context["ports_tree"], context["unassigned_interfaces"] = build_ports_tree(asset)
        context["history"] = asset.history.all()[:50]
        context["current_approval_status"] = asset.current_approval_status
        context["latest_approval"] = asset.approval_requests.first()
        context.update(software_section_context(self.request.user, asset))
        return context


class AssetOverviewView(LoginRequiredMixin, TemplateView):
    template_name = "inventory/asset_overview.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["can_edit"] = user_can_edit_any_asset(self.request.user)
        return context


class OSCatalogView(LoginRequiredMixin, TemplateView):
    template_name = "inventory/os_catalog.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        visible_assets = visible_assets_for_user(self.request.user)
        os_items = (
            OSFamily.objects.annotate(
                total_assets=Count(
                    "assetos__asset",
                    filter=Q(assetos__asset__in=visible_assets),
                    distinct=True,
                )
            )
            .order_by("family", "name", "flavor", "id")
        )
        context["os_items"] = os_items
        context["can_access_admin"] = user_has_admin_access(self.request.user)
        return context


def build_location_tree(location_queryset):
    locations = list(location_queryset.select_related("parent").prefetch_related("groups"))
    nodes = {
        location.id: {
            "location": location,
            "children": [],
        }
        for location in locations
    }

    root_nodes = []
    for location in locations:
        node = nodes[location.id]
        if location.parent_id and location.parent_id in nodes:
            nodes[location.parent_id]["children"].append(node)
        else:
            root_nodes.append(node)

    def sort_node(node):
        node["children"].sort(key=lambda item: (item["location"].name.lower(), item["location"].id))
        for child in node["children"]:
            sort_node(child)

    root_nodes.sort(key=lambda item: (item["location"].name.lower(), item["location"].id))
    for root in root_nodes:
        sort_node(root)
    return root_nodes


class LocationTreeView(LoginRequiredMixin, TemplateView):
    template_name = "inventory/location_tree.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        visible_locations = visible_locations_for_user(self.request.user)
        location_nodes = build_location_tree(visible_locations)
        location_ids = list(visible_locations.values_list("id", flat=True))
        assets_in_locations = (
            visible_assets_for_user(self.request.user)
            .filter(location_id__in=location_ids)
            .values("location_id")
            .annotate(total=Count("id"))
        )
        asset_counts = {item["location_id"]: item["total"] for item in assets_in_locations}

        def attach_counts(node):
            location = node["location"]
            node["asset_count"] = asset_counts.get(location.id, 0)
            for child in node["children"]:
                attach_counts(child)

        for root in location_nodes:
            attach_counts(root)

        context["location_nodes"] = location_nodes
        context["can_access_admin"] = user_has_admin_access(self.request.user)
        return context


class LocationDetailView(LoginRequiredMixin, DetailView):
    model = Location
    template_name = "inventory/location_detail.html"
    context_object_name = "location"
    query_pk_and_slug = True

    def get_queryset(self):
        return visible_locations_for_user(self.request.user).prefetch_related("groups")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        location = context["location"]
        visible_locations = visible_locations_for_user(self.request.user)
        context["visible_children"] = visible_locations.filter(parent=location).prefetch_related("groups")
        location_assets = list(
            with_asset_table_related(
                visible_assets_for_user(self.request.user).filter(location=location)
            )
        )
        today, now = date.today(), timezone.now()
        for asset in location_assets:
            annotate_asset_for_table(asset, today=today, now=now)
        context["location_assets"] = location_assets
        context["can_access_admin"] = user_has_admin_access(self.request.user)
        return context


class LocationDetailLegacyRedirectView(LoginRequiredMixin, View):
    def get(self, request, pk):
        location = get_object_or_404(visible_locations_for_user(request.user), pk=pk)
        return redirect(location.get_absolute_url())


def get_editable_asset_or_403(user, pk):
    asset = get_object_or_404(
        visible_assets_for_user(user)
        .select_related("owner", "location", "location__parent")
        .prefetch_related("os_entries__family"),
        pk=pk,
    )
    if not can_edit_asset(user, asset):
        raise PermissionDenied("Missing edit permission for this asset.")
    return asset


def build_ports_tree(asset: Asset):
    ports_tree = []
    assigned_interface_ids = set()
    for port in asset.ports.filter(active=True).order_by("name"):
        interfaces = list(port.port_interfaces.filter(active=True).order_by("identifier"))
        for interface in interfaces:
            assigned_interface_ids.add(interface.id)
        ports_tree.append({"port": port, "interfaces": interfaces})
    unassigned_interfaces = [
        interface
        for interface in asset.interfaces.filter(active=True).order_by("identifier")
        if interface.id not in assigned_interface_ids
    ]
    return ports_tree, unassigned_interfaces


class AssetEditView(LoginRequiredMixin, View):
    template_name = "inventory/asset_edit.html"

    def get(self, request, pk):
        asset = get_editable_asset_or_403(request.user, pk)
        return render(request, self.template_name, self.get_context(asset))

    def post(self, request, pk):
        asset = get_editable_asset_or_403(request.user, pk)
        asset_form = AssetEditForm(request.POST, instance=asset, user=request.user, prefix="asset")
        if asset_form.is_valid():
            asset_form.save()
            messages.success(request, "Asset updated.")
            return redirect("inventory:asset-detail", pk=asset.pk)
        context = self.get_context(asset, asset_form=asset_form)
        return render(request, self.template_name, context, status=400)

    def get_context(self, asset, *, asset_form=None, os_form=None, port_form=None, os_row_forms=None):
        ports_tree, unassigned_interfaces = build_ports_tree(asset)
        for item in ports_tree:
            item["interface_form"] = PortInterfaceCreateForm(asset=asset, prefix=f"iface-{item['port'].id}")
            item["port_edit_form"] = PortEditForm(instance=item["port"], prefix=f"port-row-{item['port'].id}")
            item["interface_rows"] = [
                {
                    "interface": interface,
                    "form": PortInterfaceEditForm(
                        instance=interface,
                        asset=asset,
                        prefix=f"iface-row-{interface.id}",
                    ),
                }
                for interface in item["interfaces"]
            ]
            item["is_simple"] = (
                len(item["interface_rows"]) == 1
                and item["interface_rows"][0]["interface"].identifier == item["port"].name
            )
        if os_row_forms is None:
            os_rows = list(asset.os_entries.select_related("family").order_by("-id"))
            os_row_forms = [
                {"record": row, "form": AssetOSFeaturesForm(instance=row, prefix=f"os-row-{row.id}")}
                for row in os_rows
            ]
        return {
            **software_section_context(self.request.user, asset),
            "asset": asset,
            "asset_form": asset_form or AssetEditForm(instance=asset, user=self.request.user, prefix="asset"),
            "os_form": os_form or AssetOSFeaturesForm(prefix="os-new"),
            "os_row_forms": os_row_forms,
            "port_form": port_form or PortCreateForm(prefix="port"),
            "ports_tree": ports_tree,
            "unassigned_interfaces": unassigned_interfaces,
            "quick_port_interface_form": QuickPortInterfaceForm(asset=asset, prefix="quick"),
        }


class AssetOSCreateView(LoginRequiredMixin, View):
    def post(self, request, pk):
        asset = get_editable_asset_or_403(request.user, pk)
        form = AssetOSFeaturesForm(request.POST, prefix="os-new")
        if form.is_valid():
            if form.cleaned_data.get("family") is None:
                messages.error(request, "OS is required.")
            else:
                os_record = form.save(commit=False)
                os_record.asset = asset
                os_record.full_clean()
                os_record.save()
                messages.success(request, "OS entry added.")
        else:
            for field, errors in form.errors.items():
                messages.error(request, f"OS {field}: {' '.join(errors)}")
        return redirect("inventory:asset-edit", pk=asset.pk)


class AssetOSUpdateView(LoginRequiredMixin, View):
    def post(self, request, pk, os_id):
        asset = get_editable_asset_or_403(request.user, pk)
        os_record = get_object_or_404(AssetOS.objects.filter(asset=asset), pk=os_id)
        action = request.POST.get("action", "save")
        if action == "delete":
            os_record.delete()
            messages.success(request, "OS entry removed.")
            return redirect("inventory:asset-edit", pk=asset.pk)

        form = AssetOSFeaturesForm(request.POST, instance=os_record, prefix=f"os-row-{os_record.id}")
        if form.is_valid():
            if form.cleaned_data.get("family") is None:
                messages.error(request, "OS is required.")
            else:
                form.save()
                messages.success(request, "OS entry updated.")
        else:
            for field, errors in form.errors.items():
                messages.error(request, f"OS {field}: {' '.join(errors)}")
        return redirect("inventory:asset-edit", pk=asset.pk)


class AssetPortCreateView(LoginRequiredMixin, View):
    def post(self, request, pk):
        asset = get_editable_asset_or_403(request.user, pk)
        form = PortCreateForm(request.POST, prefix="port")
        if form.is_valid():
            port = form.save(commit=False)
            port.asset = asset
            port.active = True
            port.full_clean()
            port.save()
            messages.success(request, f"Port {port.name} created.")
        else:
            for field, errors in form.errors.items():
                messages.error(request, f"Port {field}: {' '.join(errors)}")
        return redirect("inventory:asset-edit", pk=asset.pk)


class AssetPortInterfaceCreateView(LoginRequiredMixin, View):
    def post(self, request, pk, port_id):
        asset = get_editable_asset_or_403(request.user, pk)
        port = get_object_or_404(Port.objects.filter(asset=asset), pk=port_id)
        prefix = f"iface-{port.id}"
        identifier = request.POST.get(f"{prefix}-identifier", "").strip()
        existing_inactive = None
        if identifier:
            existing_inactive = asset.interfaces.filter(identifier=identifier, active=False).first()
        form = PortInterfaceCreateForm(
            request.POST,
            instance=existing_inactive,
            asset=asset,
            prefix=prefix,
        )
        if form.is_valid():
            interface = form.save(asset=asset, port=port)
            messages.success(request, f"Interface {interface.identifier} added under port {port.name}.")
        else:
            for field, errors in form.errors.items():
                messages.error(request, f"Interface {field}: {' '.join(errors)}")
        return redirect("inventory:asset-edit", pk=asset.pk)


class AssetPortUpdateView(LoginRequiredMixin, View):
    def post(self, request, pk, port_id):
        asset = get_editable_asset_or_403(request.user, pk)
        port = get_object_or_404(Port.objects.filter(asset=asset), pk=port_id)
        action = request.POST.get("action", "save")

        if action == "deactivate":
            port.active = False
            for interface in port.port_interfaces.filter(active=True):
                interface.active = False
                interface.save(update_fields=["active", "updated_at"])
                interface.ip_addresses.filter(active=True).update(active=False)
            port.save(update_fields=["active", "updated_at"])
            messages.success(request, f"Port {port.name} deactivated.")
            return redirect("inventory:asset-edit", pk=asset.pk)

        form = PortEditForm(request.POST, instance=port, prefix=f"port-row-{port.id}")
        if form.is_valid():
            updated_port = form.save(commit=False)
            updated_port.asset = asset
            updated_port.full_clean()
            updated_port.save()
            messages.success(request, f"Port {updated_port.name} updated.")
        else:
            for field, errors in form.errors.items():
                messages.error(request, f"Port {field}: {' '.join(errors)}")
        return redirect("inventory:asset-edit", pk=asset.pk)


class AssetPortInterfaceUpdateView(LoginRequiredMixin, View):
    def post(self, request, pk, port_id, interface_id):
        asset = get_editable_asset_or_403(request.user, pk)
        port = get_object_or_404(Port.objects.filter(asset=asset), pk=port_id)
        interface = get_object_or_404(asset.interfaces.filter(port=port), pk=interface_id)
        action = request.POST.get("action", "save")

        if action == "deactivate":
            interface.active = False
            interface.save(update_fields=["active", "updated_at"])
            interface.ip_addresses.filter(active=True).update(active=False)
            messages.success(request, f"Interface {interface.identifier} deactivated.")
            return redirect("inventory:asset-edit", pk=asset.pk)

        form = PortInterfaceEditForm(
            request.POST,
            instance=interface,
            asset=asset,
            prefix=f"iface-row-{interface.id}",
        )
        if form.is_valid():
            updated_interface = form.save()
            messages.success(request, f"Interface {updated_interface.identifier} updated.")
        else:
            for field, errors in form.errors.items():
                messages.error(request, f"Interface {field}: {' '.join(errors)}")
        return redirect("inventory:asset-edit", pk=asset.pk)


class GuestSelfRegisterView(View):
    template_name = "inventory/guest_register.html"

    def get(self, request):
        form = GuestSelfRegistrationForm(user=request.user)
        return render(request, self.template_name, {"form": form, "is_authenticated_user": request.user.is_authenticated})

    def post(self, request):
        form = GuestSelfRegistrationForm(request.POST, user=request.user)
        if form.is_valid():
            guest = form.save()
            messages.success(
                request,
                (
                    f"Registration submitted for {guest.mac_address}. "
                    f"Responsible person ({guest.sponsor.email}) must approve it."
                ),
            )
            return redirect("inventory:guest-register")
        return render(
            request,
            self.template_name,
            {"form": form, "is_authenticated_user": request.user.is_authenticated},
            status=400,
        )


class GuestApprovalListView(LoginRequiredMixin, TemplateView):
    template_name = "inventory/guest_approvals.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        now = timezone.now()
        user = self.request.user
        queryset = GuestDevice.objects.select_related("sponsor", "approved_by", "network").order_by("-created_at")
        if not user.is_superuser:
            queryset = queryset.filter(sponsor=user)

        context["pending_requests"] = queryset.filter(approval_status=GuestDevice.ApprovalStatus.PENDING)
        context["recent_requests"] = queryset[:100]
        context["active_count"] = queryset.filter(
            enabled=True,
            approval_status=GuestDevice.ApprovalStatus.APPROVED,
            valid_from__lte=now,
            valid_until__gte=now,
        ).count()
        context["now"] = now
        context["can_access_admin"] = user_has_admin_access(user)
        context["is_superuser"] = user.is_superuser
        return context


class GuestApproveView(LoginRequiredMixin, View):
    def post(self, request, pk):
        guest = get_object_or_404(GuestDevice.objects.select_related("sponsor"), pk=pk)
        if not request.user.is_superuser and guest.sponsor_id != request.user.id:
            raise PermissionDenied("Missing permission to approve this guest request.")
        if guest.approval_status != GuestDevice.ApprovalStatus.PENDING:
            messages.error(request, "Only pending requests can be approved.")
            return redirect("inventory:guest-approvals")

        guest.approval_status = GuestDevice.ApprovalStatus.APPROVED
        guest.enabled = True
        guest.approved_by = request.user
        guest.approved_at = timezone.now()
        guest.rejected_reason = ""
        guest.save(
            update_fields=[
                "approval_status",
                "enabled",
                "approved_by",
                "approved_at",
                "rejected_reason",
                "updated_at",
            ]
        )
        messages.success(request, f"Guest device {guest.mac_address} approved.")
        return redirect("inventory:guest-approvals")


class GuestRejectView(LoginRequiredMixin, View):
    def post(self, request, pk):
        guest = get_object_or_404(GuestDevice.objects.select_related("sponsor"), pk=pk)
        if not request.user.is_superuser and guest.sponsor_id != request.user.id:
            raise PermissionDenied("Missing permission to reject this guest request.")
        if guest.approval_status != GuestDevice.ApprovalStatus.PENDING:
            messages.error(request, "Only pending requests can be rejected.")
            return redirect("inventory:guest-approvals")

        reason = request.POST.get("reason", "").strip()
        guest.approval_status = GuestDevice.ApprovalStatus.REJECTED
        guest.enabled = False
        guest.rejected_reason = reason
        guest.save(update_fields=["approval_status", "enabled", "rejected_reason", "updated_at"])
        messages.success(request, f"Guest device {guest.mac_address} rejected.")
        return redirect("inventory:guest-approvals")


class UserListView(LoginRequiredMixin, ListView):
    model = User
    template_name = "inventory/user_list.html"
    context_object_name = "users"
    paginate_by = 25

    def get_queryset(self):
        queryset = visible_users_for_user(self.request.user).prefetch_related(
            "asset_admin_groups", "asset_member_groups"
        ).order_by("email")
        q = self.request.GET.get("q", "").strip()
        if q and self.request.user.is_staff:
            queryset = queryset.filter(
                Q(email__icontains=q)
                | Q(first_name__icontains=q)
                | Q(last_name__icontains=q)
            )
        return queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        params = self.request.GET.copy()
        params.pop("page", None)
        context["query"] = self.request.GET.get("q", "").strip()
        context["page_query"] = params.urlencode()
        context["only_profile"] = not self.request.user.is_staff
        context["profile_user"] = self.request.user
        context["can_access_admin"] = user_has_admin_access(self.request.user)
        return context


class UserDetailView(LoginRequiredMixin, DetailView):
    model = User
    template_name = "inventory/user_detail.html"
    context_object_name = "profile_user"

    def get_queryset(self):
        return visible_users_for_user(self.request.user).prefetch_related(
            "asset_admin_groups",
            "asset_member_groups",
            "owned_assets",
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["can_access_admin"] = user_has_admin_access(self.request.user)
        owned_assets = list(
            with_asset_table_related(
                visible_assets_for_user(self.request.user).filter(owner=context["profile_user"])
            ).order_by("name")
        )
        today, now = date.today(), timezone.now()
        for asset in owned_assets:
            annotate_asset_for_table(asset, today=today, now=now)
        context["owned_assets"] = owned_assets
        return context


class AssetQuickPortInterfaceView(LoginRequiredMixin, View):
    def post(self, request, pk):
        asset = get_editable_asset_or_403(request.user, pk)
        form = QuickPortInterfaceForm(request.POST, asset=asset, prefix="quick")
        if form.is_valid():
            port, interface = form.save()
            messages.success(request, f"Port {port.name} and interface {interface.identifier} created.")
        else:
            for field, errors in form.errors.items():
                messages.error(request, f"{field}: {' '.join(errors)}")
        return redirect("inventory:asset-edit", pk=asset.pk)


class AssetTableRowView(LoginRequiredMixin, View):
    """HTMX endpoint rendering one asset table row group (<tbody>).

    GET ?mode=collapsed|view|edit returns the row in the requested state,
    POST saves the inline edit form and returns the expanded row.
    """

    template_name = "inventory/partials/asset_table_row.html"
    modes = ("collapsed", "view", "edit")

    def get_asset(self, request, pk):
        queryset = with_asset_table_related(visible_assets_for_user(request.user)).select_related("last_checked_by")
        return annotate_asset_for_table(get_object_or_404(queryset, pk=pk))

    def render_row(self, request, asset, *, mode, form=None):
        can_edit = can_edit_asset(request.user, asset)
        if mode == "edit" and form is None:
            form = AssetQuickEditForm(instance=asset, user=request.user, prefix=f"row-{asset.pk}")
        context = {
            "asset": asset,
            "mode": mode,
            "can_edit": can_edit,
            "form": form,
            "os_entries": list(asset.os_entries.all()),
        }
        if mode == "view":
            context.update(software_section_context(request.user, asset))
        return render(request, self.template_name, context)

    def get(self, request, pk):
        mode = request.GET.get("mode", "view")
        if mode not in self.modes:
            mode = "view"
        asset = self.get_asset(request, pk)
        if mode == "edit" and not can_edit_asset(request.user, asset):
            raise PermissionDenied("Missing edit permission for this asset.")
        return self.render_row(request, asset, mode=mode)

    def post(self, request, pk):
        asset = self.get_asset(request, pk)
        if not can_edit_asset(request.user, asset):
            raise PermissionDenied("Missing edit permission for this asset.")
        form = AssetQuickEditForm(request.POST, instance=asset, user=request.user, prefix=f"row-{asset.pk}")
        if not form.is_valid():
            # 200 so HTMX swaps the form back in with validation errors
            return self.render_row(request, asset, mode="edit", form=form)
        form.save()
        return self.render_row(request, self.get_asset(request, pk), mode="view")


class AssetSoftwareView(LoginRequiredMixin, View):
    """HTMX endpoint for the software section of an asset.

    GET  /asset/<pk>/software/?mode=list|add      -> section
    POST /asset/<pk>/software/                     -> create entry
    GET  /asset/<pk>/software/<sid>/?mode=edit     -> section with entry form
    POST /asset/<pk>/software/<sid>/               -> update entry
    POST /asset/<pk>/software/<sid>/?action=remove -> deactivate entry
    """

    template_name = "inventory/partials/asset_software_section.html"

    def get_asset(self, request, pk, *, require_edit=False):
        asset = get_object_or_404(visible_assets_for_user(request.user), pk=pk)
        if require_edit and not can_edit_asset(request.user, asset):
            raise PermissionDenied("Missing edit permission for this asset.")
        return asset

    def get_entry(self, asset, sid):
        return get_object_or_404(asset.software_entries.filter(active=True), pk=sid)

    def render_section(self, request, asset, *, form=None, editing_id=None, adding=False):
        return render(request, self.template_name, software_section_context(
            request.user, asset, form=form, editing_id=editing_id, adding=adding
        ))

    def get(self, request, pk, sid=None):
        mode = request.GET.get("mode", "list")
        if mode not in ("add", "edit"):
            return self.render_section(request, self.get_asset(request, pk))
        asset = self.get_asset(request, pk, require_edit=True)
        if mode == "edit" and sid is not None:
            entry = self.get_entry(asset, sid)
            return self.render_section(
                request, asset, form=AssetSoftwareForm(instance=entry, asset=asset, prefix=f"sw-{asset.pk}"),
                editing_id=entry.pk,
            )
        return self.render_section(
            request, asset, form=AssetSoftwareForm(asset=asset, prefix=f"sw-{asset.pk}"), adding=True
        )

    def post(self, request, pk, sid=None):
        asset = self.get_asset(request, pk, require_edit=True)
        entry = self.get_entry(asset, sid) if sid is not None else None
        if entry is not None and request.GET.get("action") == "remove":
            entry.active = False
            entry.save(update_fields=["active", "updated_at"])
            return self.render_section(request, asset)
        form = AssetSoftwareForm(request.POST, instance=entry, asset=asset, prefix=f"sw-{asset.pk}")
        if not form.is_valid():
            # 200 so HTMX swaps the form back in with validation errors
            return self.render_section(
                request, asset, form=form, editing_id=entry.pk if entry else None, adding=entry is None
            )
        form.save()
        return self.render_section(request, asset)


class StaffRequiredMixin(LoginRequiredMixin):
    """Licenses carry keys and purchase details: staff only."""

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and not request.user.is_staff:
            raise PermissionDenied("Only staff can manage software licenses.")
        return super().dispatch(request, *args, **kwargs)


class LicenseListView(StaffRequiredMixin, TemplateView):
    """Shared (multi) licenses with seat usage and expiry."""

    template_name = "inventory/license_list.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        show_inactive = self.request.GET.get("inactive") == "1"
        query = self.request.GET.get("q", "").strip()
        visible_assets = visible_assets_for_user(self.request.user)
        installations = (
            AssetSoftware.objects.filter(active=True)
            .select_related("asset")
            .order_by("asset__name", "id")
        )
        licenses = SoftwareLicense.objects.select_related("software__category").prefetch_related(
            Prefetch("installations", queryset=installations, to_attr="active_installations")
        )
        if not show_inactive:
            licenses = licenses.filter(active=True)
        if query:
            licenses = licenses.filter(
                Q(software__name__icontains=query) | Q(name__icontains=query) | Q(license_key__icontains=query)
            )
        licenses = list(licenses)
        visible_ids = set(
            visible_assets.filter(software_entries__license__in=licenses).values_list("id", flat=True)
        )
        for license in licenses:
            license.used_seats_annotated = len(license.active_installations)
            # Only assets the user may see are listed by name; the seat count stays complete.
            license.visible_installations = [
                entry for entry in license.active_installations if entry.asset_id in visible_ids
            ]
            license.hidden_installation_count = len(license.active_installations) - len(license.visible_installations)
            if license.seats:
                license.usage_percent = min(100, round(100 * license.used_seats / license.seats))
            else:
                license.usage_percent = None
        context["licenses"] = licenses
        context["query"] = query
        context["show_inactive"] = show_inactive
        context["can_access_admin"] = user_has_admin_access(self.request.user)
        return context


class LicenseEditView(StaffRequiredMixin, View):
    """Create (no pk) or edit a shared license."""

    template_name = "inventory/license_form.html"

    def get_license(self, pk):
        if pk is None:
            return None
        return get_object_or_404(SoftwareLicense.objects.select_related("software"), pk=pk)

    def render_form(self, request, form, license, status=200):
        context = {
            "form": form,
            "license": license,
            "software_names": list(Software.objects.values_list("name", flat=True)),
        }
        return render(request, self.template_name, context, status=status)

    def get(self, request, pk=None):
        license = self.get_license(pk)
        initial = {}
        if license is None and request.GET.get("software"):
            initial["software_name"] = request.GET["software"]
        return self.render_form(request, SoftwareLicenseForm(instance=license, initial=initial), license)

    def post(self, request, pk=None):
        license = self.get_license(pk)
        form = SoftwareLicenseForm(request.POST, instance=license)
        if not form.is_valid():
            return self.render_form(request, form, license, status=400)
        saved = form.save()
        messages.success(request, f"License {saved} saved.")
        return redirect("inventory:license-list")


class AssetCheckView(LoginRequiredMixin, View):
    """Confirm the asset physically exists; records last check time and user."""

    def post(self, request, pk):
        asset = get_object_or_404(visible_assets_for_user(request.user), pk=pk)
        asset.mark_checked(user=request.user, source=Asset.CheckSource.MANUAL)
        if request.headers.get("HX-Request"):
            row_view = AssetTableRowView()
            return row_view.render_row(request, row_view.get_asset(request, pk), mode="view")
        messages.success(request, f"Asset {asset.name or asset.pk} marked as checked.")
        return redirect("inventory:asset-detail", pk=asset.pk)


class AssetApprovalRequestView(LoginRequiredMixin, View):
    def post(self, request, pk):
        asset = get_object_or_404(visible_assets_for_user(request.user), pk=pk)
        if not can_edit_asset(request.user, asset):
            raise PermissionDenied("Missing edit permission for this asset.")
        note = request.POST.get("note", "").strip()
        NetworkApprovalRequest.objects.create(
            asset=asset,
            requested_by=request.user,
            note=note,
        )
        messages.success(request, f"Approval request submitted for {asset.name}.")
        return redirect("inventory:asset-detail", pk=asset.pk)


class AssetApprovalQueueView(LoginRequiredMixin, ListView):
    template_name = "inventory/asset_approval_queue.html"
    context_object_name = "requests"
    paginate_by = 50

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_staff:
            raise PermissionDenied("Only staff can access the approval queue.")
        return super().dispatch(request, *args, **kwargs)

    def get_queryset(self):
        return (
            NetworkApprovalRequest.objects.filter(status=NetworkApprovalRequest.Status.PENDING)
            .select_related("asset", "requested_by")
            .order_by("-requested_at")
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["can_access_admin"] = user_has_admin_access(self.request.user)
        return context


class AssetApprovalActionView(LoginRequiredMixin, View):
    def post(self, request, pk):
        if not request.user.is_staff:
            raise PermissionDenied("Only staff can review approval requests.")
        approval = get_object_or_404(NetworkApprovalRequest, pk=pk)
        if approval.status != NetworkApprovalRequest.Status.PENDING:
            messages.error(request, "Only pending requests can be reviewed.")
            return redirect("inventory:asset-approval-queue")
        form = NetworkApprovalActionForm(request.POST)
        if form.is_valid():
            action = form.cleaned_data["action"]
            review_note = form.cleaned_data.get("review_note", "")
            if action == "approve":
                approval.status = NetworkApprovalRequest.Status.APPROVED
            else:
                approval.status = NetworkApprovalRequest.Status.REJECTED
            approval.reviewed_by = request.user
            approval.reviewed_at = timezone.now()
            approval.review_note = review_note
            approval.save()
            messages.success(request, f"Request {approval.status.lower()} for {approval.asset.name}.")
        else:
            messages.error(request, "Invalid action.")
        next_url = request.POST.get("next", "").strip()
        if next_url and url_has_allowed_host_and_scheme(
            next_url,
            allowed_hosts={request.get_host()},
            require_https=request.is_secure(),
        ):
            return redirect(next_url)
        return redirect("inventory:asset-approval-queue")


# ---------------------------------------------------------------------------
# Task dashboard
# ---------------------------------------------------------------------------

class TaskDashboardView(LoginRequiredMixin, TemplateView):
    template_name = "inventory/task_dashboard.html"

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_staff:
            raise PermissionDenied("Only staff can access the task dashboard.")
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        from .tasks import TASK_REGISTRY

        context = super().get_context_data(**kwargs)
        context["tasks"] = [
            {"name": name, **info} for name, info in TASK_REGISTRY.items()
        ]
        context["recent_runs"] = TaskRun.objects.select_related("triggered_by")[:50]
        context["can_access_admin"] = user_has_admin_access(self.request.user)
        return context


class TaskDetailView(LoginRequiredMixin, DetailView):
    model = TaskRun
    template_name = "inventory/task_detail.html"
    context_object_name = "run"

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_staff:
            raise PermissionDenied("Only staff can view task runs.")
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["can_access_admin"] = user_has_admin_access(self.request.user)
        return context


class TaskTriggerView(LoginRequiredMixin, View):
    def post(self, request):
        if not request.user.is_staff:
            raise PermissionDenied("Only staff can trigger tasks.")
        from .tasks import TASK_REGISTRY

        task_name = request.POST.get("task_name", "").strip()
        if task_name not in TASK_REGISTRY:
            messages.error(request, f"Unknown task: {task_name}")
            return redirect("inventory:task-dashboard")

        # Collect boolean params from checkboxes
        entry = TASK_REGISTRY[task_name]
        kwargs = {}
        for param_name, param_type in entry.get("params", {}).items():
            if param_type == "bool":
                kwargs[param_name] = request.POST.get(param_name) == "on"

        from .tasks import enqueue_task
        task_run = enqueue_task(task_name, triggered_by_id=request.user.pk, **kwargs)
        return redirect("inventory:task-detail", pk=task_run.pk)
