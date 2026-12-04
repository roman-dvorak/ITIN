from django.contrib.auth import authenticate, login
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import ProtectedError, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework.authtoken.models import Token
from rest_framework import mixins, serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from .access import (
    can_delete_asset,
    can_edit_asset,
    visible_assets_for_user,
    visible_location_ids_for_user,
    visible_locations_for_user,
)
from .models import (
    Asset,
    GuestDevice,
    IPAddress,
    Location,
    Network,
    NetworkInterface,
    OrganizationalGroup,
    OSFamily,
    Port,
)
from .permissions import AssetObjectPermission, IsSuperuser
from .serializers import (
    ApiLoginSerializer,
    AssetPortInterfaceCreateSerializer,
    AssetCreateSerializer,
    AssetListSerializer,
    AssetSoftwareCreateSerializer,
    AssetSoftwareSerializer,
    AssetUpdateSerializer,
    BulkAssetDeleteSerializer,
    BulkAssetRowSerializer,
    BulkInterfaceRowSerializer,
    GuestApprovalDecisionSerializer,
    GuestDeviceSerializer,
    GuestSelfRegistrationSerializer,
    GroupCreateSerializer,
    GroupLookupSerializer,
    LocationDetailSerializer,
    LocationLookupSerializer,
    LocationWriteSerializer,
    NetworkInterfaceCreateSerializer,
    NetworkInterfaceListSerializer,
    NetworkInterfaceUpdateSerializer,
    NetworkLookupSerializer,
    OSFamilyCreateSerializer,
    OSFamilyLookupSerializer,
    PortCreateSerializer,
    PortLookupSerializer,
    GroupMembershipSerializer,
    UserCreateSerializer,
    PortUpdateSerializer,
    UserLookupSerializer,
)

User = get_user_model()


class ApiLoginView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "login"

    def post(self, request):
        serializer = ApiLoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        username = serializer.validated_data.get("username")
        email = serializer.validated_data.get("email")
        password = serializer.validated_data["password"]

        auth_identifier = username or email
        user = authenticate(request=request, username=auth_identifier, password=password)
        if user is None and email:
            candidate = User.objects.filter(email__iexact=email, is_active=True).first()
            if candidate:
                user = authenticate(
                    request=request,
                    username=getattr(candidate, User.USERNAME_FIELD),
                    password=password,
                )

        if user is None:
            raise ValidationError({"detail": "Invalid credentials."})
        if not user.is_active:
            raise ValidationError({"detail": "User account is inactive."})

        login(request, user)
        token = Token.objects.filter(user=user).first()
        return Response(
            {
                "user": UserLookupSerializer(user).data,
                "token": token.key if token else None,
                "token_available": bool(token),
                "detail": (
                    "Login successful."
                    if token
                    else "Login successful. Token is not provisioned for this user; create it in Django admin."
                ),
            }
        )


ASSET_DELETE_DENIED_MESSAGE = (
    "Only superusers can delete assets. Use status RETIRED or DISCARDED instead."
)


def _asset_delete_summary(asset):
    """Describe everything that is removed together with the asset."""
    ip_addresses = (
        IPAddress.objects.filter(assigned_interface__asset=asset)
        .select_related("network")
        .order_by("address", "id")
    )
    return {
        "id": asset.id,
        "name": asset.name,
        "asset_type": asset.asset_type,
        "status": asset.status,
        "asset_tag": asset.asset_tag,
        "serial_number": asset.serial_number,
        "owner": asset.owner.email if asset.owner_id else None,
        "groups": sorted(group.name for group in asset.groups.all()),
        "ports": asset.ports.count(),
        "interfaces": [
            {"identifier": interface.identifier, "mac_address": interface.mac_address}
            for interface in asset.interfaces.order_by("identifier", "id")
        ],
        "ip_addresses": [
            {"address": ip.address, "network": ip.network.name, "active": ip.active}
            for ip in ip_addresses
        ],
        "os_entries": asset.os_entries.count(),
        "software_entries": asset.software_entries.count(),
        "approval_requests": asset.approval_requests.count(),
    }


def _delete_asset(asset):
    """Permanently delete an asset together with its ports, interfaces, OS and software records.

    Deleting an interface only unlinks its IP address records (SET_NULL), which would leave
    unassigned records that still block the address in its network, so they are removed
    explicitly. The asset history (simple_history) is kept.
    """
    with transaction.atomic():
        IPAddress.objects.filter(assigned_interface__asset=asset).delete()
        asset.delete()


class AssetViewSet(
    mixins.CreateModelMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.UpdateModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    permission_classes = [AssetObjectPermission]

    def get_queryset(self):
        user = self.request.user
        queryset = (
            visible_assets_for_user(user)
            .select_related("owner", "location", "location__parent")
            .prefetch_related(
                "groups",
                "os_entries__family",
                "ports__port_interfaces__ip_addresses__network",
                "interfaces__ip_addresses__network",
            )
            .order_by("name")
        )
        params = self.request.query_params
        if params.get("q"):
            queryset = queryset.filter(
                Q(name__icontains=params["q"])
                | Q(asset_tag__icontains=params["q"])
                | Q(serial_number__icontains=params["q"])
            )
        if params.get("group"):
            queryset = queryset.filter(groups__id=params["group"])
        if params.get("owner"):
            queryset = queryset.filter(owner_id=params["owner"])
        if params.get("location"):
            queryset = queryset.filter(location_id=params["location"])
        if params.get("status"):
            queryset = queryset.filter(status=params["status"])
        if params.get("type"):
            queryset = queryset.filter(asset_type=params["type"])
        return queryset.distinct()

    def get_serializer_class(self):
        if self.action == "create":
            return AssetCreateSerializer
        if self.action in ("partial_update", "update"):
            return AssetUpdateSerializer
        return AssetListSerializer

    def perform_create(self, serializer):
        serializer.save()

    def perform_update(self, serializer):
        asset = self.get_object()
        if not can_edit_asset(self.request.user, asset):
            raise PermissionDenied("You do not have permission to edit this asset.")
        serializer.save()

    @extend_schema(
        responses={204: None},
        description=(
            "Permanently delete an asset with its ports, interfaces, IP assignments, OS and "
            "software records. Superuser only; prefer status RETIRED / DISCARDED for regular use."
        ),
    )
    def destroy(self, request, *args, **kwargs):
        asset = self.get_object()
        if not can_delete_asset(request.user, asset):
            raise PermissionDenied(ASSET_DELETE_DENIED_MESSAGE)
        _delete_asset(asset)
        return Response(status=status.HTTP_204_NO_CONTENT)


def _build_location_tree_payload(location_queryset):
    locations = list(location_queryset.select_related("parent").order_by("name", "id"))
    nodes = {
        location.id: {
            "id": location.id,
            "name": location.name,
            "slug": location.slug,
            "parent": location.parent_id,
            "path": location.path_label,
            "children": [],
        }
        for location in locations
    }
    roots = []
    for location in locations:
        node = nodes[location.id]
        if location.parent_id and location.parent_id in nodes:
            nodes[location.parent_id]["children"].append(node)
        else:
            roots.append(node)
    return roots


class LocationViewSet(
    mixins.CreateModelMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.UpdateModelMixin,
    viewsets.GenericViewSet,
):
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        queryset = visible_locations_for_user(self.request.user).prefetch_related("groups").order_by("name", "id")
        parent = self.request.query_params.get("parent")
        if parent == "null":
            queryset = queryset.filter(parent__isnull=True)
        elif parent and parent.isdigit():
            queryset = queryset.filter(parent_id=int(parent))
        return queryset

    def get_serializer_class(self):
        if self.action in ("create", "update", "partial_update"):
            return LocationWriteSerializer
        if self.action == "retrieve":
            return LocationDetailSerializer
        return LocationLookupSerializer

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context["visible_location_ids"] = visible_location_ids_for_user(self.request.user)
        return context

    @action(detail=False, methods=["get"], url_path="tree")
    def tree(self, request):
        tree_payload = _build_location_tree_payload(self.get_queryset())
        return Response(tree_payload)

    def perform_create(self, serializer):
        user = self.request.user
        groups = serializer.validated_data.get("groups", [])
        parent = serializer.validated_data.get("parent")
        if user.is_superuser:
            serializer.save()
            return

        admin_group_ids = set(user.asset_admin_groups.values_list("id", flat=True))
        if not groups:
            raise PermissionDenied("At least one group is required.")
        if any(group.id not in admin_group_ids for group in groups):
            raise PermissionDenied("Location groups are outside your managed groups.")
        if parent and parent.id not in visible_location_ids_for_user(user):
            raise PermissionDenied("Parent location is outside your visible tree.")
        serializer.save()

    def perform_update(self, serializer):
        user = self.request.user
        location = self.get_object()
        if user.is_superuser:
            serializer.save()
            return

        admin_group_ids = set(user.asset_admin_groups.values_list("id", flat=True))
        existing_group_ids = set(location.groups.values_list("id", flat=True))
        # The location may be visible only as an ancestor of the user's own locations;
        # editing it requires managing every group it currently belongs to.
        if not existing_group_ids or not existing_group_ids <= admin_group_ids:
            raise PermissionDenied("Location is outside your managed groups.")
        groups = serializer.validated_data.get("groups", serializers.empty)
        effective_group_ids = set(group.id for group in groups) if groups is not serializers.empty else existing_group_ids
        if not effective_group_ids:
            raise PermissionDenied("At least one group is required.")
        if any(group_id not in admin_group_ids for group_id in effective_group_ids):
            raise PermissionDenied("Location groups are outside your managed groups.")

        parent = serializer.validated_data.get("parent", location.parent)
        if parent and parent.id not in visible_location_ids_for_user(user):
            raise PermissionDenied("Parent location is outside your visible tree.")
        serializer.save()


class NetworkInterfaceViewSet(
    mixins.CreateModelMixin,
    mixins.ListModelMixin,
    mixins.UpdateModelMixin,
    viewsets.GenericViewSet,
):
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        queryset = (
            NetworkInterface.objects.filter(asset__in=visible_assets_for_user(user))
            .select_related("asset", "port")
            .prefetch_related("ip_addresses__network")
            .order_by("asset__name", "identifier", "id")
        )
        params = self.request.query_params
        if params.get("asset"):
            queryset = queryset.filter(asset_id=params["asset"])
        if params.get("active") in {"true", "false"}:
            queryset = queryset.filter(active=(params["active"] == "true"))
        if params.get("q"):
            query = params["q"]
            queryset = queryset.filter(
                Q(asset__name__icontains=query)
                | Q(identifier__icontains=query)
                | Q(mac_address__icontains=query)
                | Q(port__name__icontains=query)
                | Q(ip_addresses__address__icontains=query)
            ).distinct()
        return queryset

    def get_serializer_class(self):
        if self.action == "create":
            return NetworkInterfaceCreateSerializer
        if self.action in ("update", "partial_update"):
            return NetworkInterfaceUpdateSerializer
        return NetworkInterfaceListSerializer

    def perform_create(self, serializer):
        serializer.save()

    def perform_update(self, serializer):
        interface = self.get_object()
        if not can_edit_asset(self.request.user, interface.asset):
            raise PermissionDenied("You do not have permission to edit this interface.")
        serializer.save()


class PortViewSet(
    mixins.CreateModelMixin,
    mixins.ListModelMixin,
    mixins.UpdateModelMixin,
    viewsets.GenericViewSet,
):
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        queryset = Port.objects.filter(asset__in=visible_assets_for_user(user)).select_related("asset")
        params = self.request.query_params
        if params.get("asset"):
            queryset = queryset.filter(asset_id=params["asset"])
        if params.get("active") in {"true", "false"}:
            queryset = queryset.filter(active=(params["active"] == "true"))
        if params.get("q"):
            query = params["q"]
            queryset = queryset.filter(Q(name__icontains=query) | Q(asset__name__icontains=query))
        return queryset.order_by("asset__name", "name", "id")

    def get_serializer_class(self):
        if self.action == "create":
            return PortCreateSerializer
        if self.action in ("update", "partial_update"):
            return PortUpdateSerializer
        return PortLookupSerializer

    def perform_create(self, serializer):
        serializer.save()

    def perform_update(self, serializer):
        port = self.get_object()
        if not can_edit_asset(self.request.user, port.asset):
            raise PermissionDenied("You do not have permission to edit this port.")
        serializer.save()


class BulkAssetUpdateAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        payload = request.data.get("rows", request.data)
        if not isinstance(payload, list):
            raise ValidationError({"rows": "Expected list of rows."})

        results = []
        for index, row in enumerate(payload):
            row_serializer = BulkAssetRowSerializer(data=row)
            if not row_serializer.is_valid():
                results.append(
                    {
                        "row": index,
                        "id": row.get("id"),
                        "success": False,
                        "errors": row_serializer.errors,
                    }
                )
                continue

            validated = row_serializer.validated_data
            asset_id = validated["id"]
            try:
                asset = visible_assets_for_user(request.user).get(pk=asset_id)
            except Asset.DoesNotExist:
                results.append(
                    {
                        "row": index,
                        "id": asset_id,
                        "success": False,
                        "errors": {"id": ["Asset not found or not visible."]},
                    }
                )
                continue

            if not can_edit_asset(request.user, asset):
                results.append(
                    {
                        "row": index,
                        "id": asset_id,
                        "success": False,
                        "errors": {"permission": ["Missing edit permission for this asset."]},
                    }
                )
                continue

            # Pass the raw row values on: validated_data already holds model instances,
            # which the PrimaryKeyRelatedFields of AssetUpdateSerializer reject.
            update_data = {key: row[key] for key in validated if key != "id"}
            update_serializer = AssetUpdateSerializer(
                asset,
                data=update_data,
                partial=True,
                context={"request": request},
            )
            if not update_serializer.is_valid():
                results.append(
                    {
                        "row": index,
                        "id": asset_id,
                        "success": False,
                        "errors": update_serializer.errors,
                    }
                )
                continue

            try:
                update_serializer.save()
            except ValidationError as error:
                results.append(
                    {
                        "row": index,
                        "id": asset_id,
                        "success": False,
                        "errors": error.detail,
                    }
                )
                continue

            results.append({"row": index, "id": asset_id, "success": True, "errors": {}})

        has_errors = any(not entry["success"] for entry in results)
        return Response({"results": results}, status=status.HTTP_207_MULTI_STATUS if has_errors else status.HTTP_200_OK)


class BulkAssetDeleteAPIView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        request=BulkAssetDeleteSerializer,
        responses={200: dict, 207: dict},
        description=(
            "Permanently delete assets by id (superuser only). Without `confirm: true` the request "
            "is a dry run: nothing is deleted and each row describes what would be removed. "
            "Rows are validated and permission-checked independently."
        ),
    )
    def post(self, request):
        serializer = BulkAssetDeleteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        confirm = serializer.validated_data["confirm"]

        results = []
        seen_ids = set()
        for index, raw_id in enumerate(serializer.validated_data["ids"]):
            if isinstance(raw_id, bool) or not isinstance(raw_id, int):
                results.append(
                    {
                        "row": index,
                        "id": raw_id,
                        "success": False,
                        "deleted": False,
                        "errors": {"id": ["A valid integer is required."]},
                    }
                )
                continue
            if raw_id in seen_ids:
                results.append(
                    {
                        "row": index,
                        "id": raw_id,
                        "success": False,
                        "deleted": False,
                        "errors": {"id": ["Duplicate id in request."]},
                    }
                )
                continue
            seen_ids.add(raw_id)

            try:
                asset = visible_assets_for_user(request.user).select_related("owner").get(pk=raw_id)
            except Asset.DoesNotExist:
                results.append(
                    {
                        "row": index,
                        "id": raw_id,
                        "success": False,
                        "deleted": False,
                        "errors": {"id": ["Asset not found or not visible."]},
                    }
                )
                continue

            if not can_delete_asset(request.user, asset):
                results.append(
                    {
                        "row": index,
                        "id": raw_id,
                        "success": False,
                        "deleted": False,
                        "errors": {"permission": [ASSET_DELETE_DENIED_MESSAGE]},
                    }
                )
                continue

            summary = _asset_delete_summary(asset)
            if confirm:
                try:
                    _delete_asset(asset)
                except ProtectedError as error:
                    results.append(
                        {
                            "row": index,
                            "id": raw_id,
                            "success": False,
                            "deleted": False,
                            "asset": summary,
                            "errors": {"protected": [str(error)]},
                        }
                    )
                    continue

            results.append(
                {
                    "row": index,
                    "id": raw_id,
                    "success": True,
                    "deleted": confirm,
                    "asset": summary,
                    "errors": {},
                }
            )

        has_errors = any(not entry["success"] for entry in results)
        return Response(
            {"dry_run": not confirm, "results": results},
            status=status.HTTP_207_MULTI_STATUS if has_errors else status.HTTP_200_OK,
        )


class BulkInterfaceUpdateAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        payload = request.data.get("rows", request.data)
        if not isinstance(payload, list):
            raise ValidationError({"rows": "Expected list of rows."})

        results = []
        visible_assets = visible_assets_for_user(request.user)
        for index, row in enumerate(payload):
            row_serializer = BulkInterfaceRowSerializer(data=row)
            if not row_serializer.is_valid():
                results.append(
                    {
                        "row": index,
                        "id": row.get("id"),
                        "success": False,
                        "errors": row_serializer.errors,
                    }
                )
                continue

            validated = row_serializer.validated_data
            interface_id = validated.pop("id")
            try:
                interface = NetworkInterface.objects.select_related("asset").get(
                    pk=interface_id,
                    asset__in=visible_assets,
                )
            except NetworkInterface.DoesNotExist:
                results.append(
                    {
                        "row": index,
                        "id": interface_id,
                        "success": False,
                        "errors": {"id": ["Interface not found or not visible."]},
                    }
                )
                continue

            if not can_edit_asset(request.user, interface.asset):
                results.append(
                    {
                        "row": index,
                        "id": interface_id,
                        "success": False,
                        "errors": {"permission": ["Missing edit permission for this interface."]},
                    }
                )
                continue

            payload = dict(validated)
            for field in ("port", "network"):
                if field in payload and payload[field] is not None:
                    payload[field] = payload[field].pk

            update_serializer = NetworkInterfaceUpdateSerializer(interface, data=payload, partial=True)
            if not update_serializer.is_valid():
                results.append(
                    {
                        "row": index,
                        "id": interface_id,
                        "success": False,
                        "errors": update_serializer.errors,
                    }
                )
                continue

            try:
                update_serializer.save()
            except ValidationError as error:
                results.append(
                    {
                        "row": index,
                        "id": interface_id,
                        "success": False,
                        "errors": error.detail,
                    }
                )
                continue

            results.append({"row": index, "id": interface_id, "success": True, "errors": {}})

        has_errors = any(not entry["success"] for entry in results)
        return Response({"results": results}, status=status.HTTP_207_MULTI_STATUS if has_errors else status.HTTP_200_OK)


class AssetPortInterfaceCreateAPIView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        request=AssetPortInterfaceCreateSerializer,
        responses={201: dict},
        description="Create port and interface in one request and link both to the given asset.",
    )
    def post(self, request, asset_id):
        try:
            asset = visible_assets_for_user(request.user).get(pk=asset_id)
        except Asset.DoesNotExist:
            raise ValidationError({"asset_id": "Asset not found or not visible."})

        if not can_edit_asset(request.user, asset):
            raise PermissionDenied("Missing edit permission for this asset.")

        serializer = AssetPortInterfaceCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        validated = serializer.validated_data

        with transaction.atomic():
            port = Port(
                asset=asset,
                name=validated["port_name"],
                port_kind=validated["port_kind"],
                notes=validated["port_notes"],
                active=validated["port_active"],
            )
            port.full_clean()
            port.save()

            interface = NetworkInterface(
                asset=asset,
                port=port,
                identifier=validated["interface_identifier"],
                mac_address=validated["interface_mac_address"] or None,
                notes=validated["interface_notes"],
                active=validated["interface_active"],
            )
            interface.full_clean()
            interface.save()

        return Response(
            {
                "asset_id": asset.id,
                "port": PortLookupSerializer(port).data,
                "interface": NetworkInterfaceListSerializer(interface).data,
            },
            status=status.HTTP_201_CREATED,
        )


class AssetSoftwareAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def _get_asset(self, request, asset_id):
        try:
            return visible_assets_for_user(request.user).get(pk=asset_id)
        except Asset.DoesNotExist:
            raise ValidationError({"asset_id": "Asset not found or not visible."})

    @extend_schema(
        responses={200: AssetSoftwareSerializer(many=True)},
        description="List software recorded on the asset (active entries only).",
    )
    def get(self, request, asset_id):
        asset = self._get_asset(request, asset_id)
        entries = asset.software_entries.filter(active=True).select_related("software__category", "license")
        return Response(AssetSoftwareSerializer(entries, many=True).data)

    @extend_schema(
        request=AssetSoftwareCreateSerializer,
        responses={201: AssetSoftwareSerializer},
        description=(
            "Record software installed on the asset. The name is matched case-insensitively "
            "against the software catalog; unknown names create a new catalog entry."
        ),
    )
    def post(self, request, asset_id):
        asset = self._get_asset(request, asset_id)
        if not can_edit_asset(request.user, asset):
            raise PermissionDenied("Missing edit permission for this asset.")

        serializer = AssetSoftwareCreateSerializer(data=request.data, context={"asset": asset})
        serializer.is_valid(raise_exception=True)
        entry = serializer.save()
        return Response(AssetSoftwareSerializer(entry).data, status=status.HTTP_201_CREATED)


class UserLookupAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        queryset = User.objects.filter(is_active=True).order_by("email")
        q = request.query_params.get("q")
        if q:
            queryset = queryset.filter(
                Q(email__icontains=q) | Q(first_name__icontains=q) | Q(last_name__icontains=q)
            )
        serializer = UserLookupSerializer(queryset[:50], many=True)
        return Response(serializer.data)


class GroupLookupAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if request.user.is_superuser:
            queryset = OrganizationalGroup.objects.all()
        else:
            queryset = OrganizationalGroup.objects.filter(
                Q(members=request.user) | Q(admins=request.user)
            ).distinct()
        q = request.query_params.get("q")
        if q:
            queryset = queryset.filter(name__icontains=q)
        serializer = GroupLookupSerializer(queryset.order_by("name")[:50], many=True)
        return Response(serializer.data)

    def post(self, request):
        if not request.user.is_superuser:
            raise PermissionDenied("Only superusers can create groups via API.")
        serializer = GroupCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        group = serializer.save()
        return Response(GroupLookupSerializer(group).data, status=status.HTTP_201_CREATED)


class OSFamilyLookupAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        queryset = OSFamily.objects.all().order_by("family", "name", "flavor", "id")
        family = request.query_params.get("family")
        if family:
            queryset = queryset.filter(family=family)
        support_status = request.query_params.get("support_status")
        if support_status:
            queryset = queryset.filter(support_status=support_status)
        q = request.query_params.get("q")
        if q:
            queryset = queryset.filter(Q(name__icontains=q) | Q(flavor__icontains=q))
        serializer = OSFamilyLookupSerializer(queryset[:50], many=True)
        return Response(serializer.data)

    def post(self, request):
        if not request.user.is_superuser:
            raise PermissionDenied("Only superusers can create OS families via API.")
        serializer = OSFamilyCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        family = serializer.save()
        return Response(OSFamilyLookupSerializer(family).data, status=status.HTTP_201_CREATED)


class OSVersionLookupAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        # Legacy endpoint kept for backward compatibility after moving to free-text AssetOS.version.
        return Response([])


class NetworkLookupAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        queryset = Network.objects.order_by("name")
        q = request.query_params.get("q")
        if q:
            queryset = queryset.filter(Q(name__icontains=q) | Q(cidr__icontains=q))
        serializer = NetworkLookupSerializer(queryset[:50], many=True)
        return Response(serializer.data)


class GuestSelfRegistrationAPIView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "guest_register"

    @extend_schema(
        request=GuestSelfRegistrationSerializer,
        responses={201: GuestDeviceSerializer},
        description=(
            "Create guest network-access request. "
            "Request is created in PENDING state and must be approved by responsible system user."
        ),
    )
    def post(self, request):
        serializer = GuestSelfRegistrationSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        guest = serializer.save()
        return Response(GuestDeviceSerializer(guest).data, status=status.HTTP_201_CREATED)


class GuestPendingApprovalAPIView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        responses={200: GuestDeviceSerializer(many=True)},
        description="List pending guest requests assigned to current user (or all pending for superuser).",
    )
    def get(self, request):
        queryset = GuestDevice.objects.select_related("sponsor", "approved_by", "network").filter(
            approval_status=GuestDevice.ApprovalStatus.PENDING
        )
        if not request.user.is_superuser:
            queryset = queryset.filter(sponsor=request.user)
        serializer = GuestDeviceSerializer(queryset.order_by("-created_at"), many=True)
        return Response(serializer.data)


class GuestApproveAPIView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        request=GuestApprovalDecisionSerializer,
        responses={200: GuestDeviceSerializer},
        description="Approve pending guest request. Only assigned responsible user (or superuser) can approve.",
    )
    def post(self, request, pk):
        guest = get_object_or_404(GuestDevice.objects.select_related("sponsor"), pk=pk)
        if not request.user.is_superuser and guest.sponsor_id != request.user.id:
            raise PermissionDenied("Missing permission to approve this guest request.")
        if guest.approval_status != GuestDevice.ApprovalStatus.PENDING:
            raise ValidationError({"status": "Only pending requests can be approved."})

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
        return Response(GuestDeviceSerializer(guest).data, status=status.HTTP_200_OK)


class GuestRejectAPIView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        request=GuestApprovalDecisionSerializer,
        responses={200: GuestDeviceSerializer},
        description="Reject pending guest request. Only assigned responsible user (or superuser) can reject.",
    )
    def post(self, request, pk):
        serializer = GuestApprovalDecisionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        guest = get_object_or_404(GuestDevice.objects.select_related("sponsor"), pk=pk)
        if not request.user.is_superuser and guest.sponsor_id != request.user.id:
            raise PermissionDenied("Missing permission to reject this guest request.")
        if guest.approval_status != GuestDevice.ApprovalStatus.PENDING:
            raise ValidationError({"status": "Only pending requests can be rejected."})

        guest.approval_status = GuestDevice.ApprovalStatus.REJECTED
        guest.enabled = False
        guest.rejected_reason = serializer.validated_data.get("reason", "").strip()
        guest.save(update_fields=["approval_status", "enabled", "rejected_reason", "updated_at"])
        return Response(GuestDeviceSerializer(guest).data, status=status.HTTP_200_OK)


class UserViewSet(mixins.CreateModelMixin, viewsets.GenericViewSet):
    """API endpoint for creating users."""
    queryset = User.objects.all()
    serializer_class = None
    permission_classes = [IsSuperuser]

    def get_serializer_class(self):
        
        if self.action == 'create':
            return UserCreateSerializer
        return UserLookupSerializer

    @extend_schema(
        request=UserCreateSerializer,
        responses={201: UserLookupSerializer}
    )
    def create(self, request, *args, **kwargs):
        """Create a new user and optionally add to groups."""
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        
        response_serializer = UserLookupSerializer(user)
        return Response(response_serializer.data, status=status.HTTP_201_CREATED)


class GroupMembershipViewSet(viewsets.GenericViewSet):
    """API endpoint for managing group memberships."""
    permission_classes = [IsSuperuser]

    @extend_schema(
        request=None,
        responses={200: None}
    )
    @action(detail=False, methods=['post'], url_path='add-member')
    def add_member(self, request):
        """Add a user to a group as member or admin."""
        
        serializer = GroupMembershipSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        result = serializer.save()
        
        return Response({
            'message': f'User {result["user"].username} added to group {result["group"].name} as {result["role"]}',
            'user_id': result['user'].id,
            'group_id': result['group'].id,
            'role': result['role']
        }, status=status.HTTP_200_OK)
    
    @extend_schema(
        request=None,
        responses={200: None}
    )
    @action(detail=False, methods=['post'], url_path='remove-member')
    def remove_member(self, request):
        """Remove a user from a group."""
        user_id = request.data.get('user_id')
        group_id = request.data.get('group_id')
        
        if not user_id or not group_id:
            return Response(
                {'error': 'Both user_id and group_id are required'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        try:
            user = User.objects.get(id=user_id)
            group = OrganizationalGroup.objects.get(id=group_id)
        except (User.DoesNotExist, OrganizationalGroup.DoesNotExist) as e:
            return Response(
                {'error': str(e)},
                status=status.HTTP_404_NOT_FOUND
            )
        
        group.members.remove(user)
        group.admins.remove(user)
        
        return Response({
            'message': f'User {user.username} removed from group {group.name}',
            'user_id': user.id,
            'group_id': group.id
        }, status=status.HTTP_200_OK)
