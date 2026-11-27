#!/usr/bin/env python3
"""
Replace the assets of selected organizational groups with the content of an XLSX sheet.

The work is split into reviewable steps; nothing is changed until a step is run with --confirm:

    1. snapshot  read-only: store the current server state needed for planning
    2. plan      offline:   build the delete + import plan (JSON + readable Markdown)
    3. delete    dry run by default; --confirm permanently deletes the planned assets
    4. import    dry run by default; --confirm creates the planned assets

Usage:
    export ITIN_API_TOKEN=...            # token of a superuser, provisioned in Django admin
    python3 reimport_groups_api.py --base-url https://itin.example.org snapshot SESTAVA.xlsx
    python3 reimport_groups_api.py plan SESTAVA.xlsx
    python3 reimport_groups_api.py --base-url https://itin.example.org delete [--confirm]
    python3 reimport_groups_api.py --base-url https://itin.example.org import [--confirm]

TLS verification is always on; for a private CA or self-signed certificate pass --ca-cert.

Expected sheet columns:
    ZAMĚSTNANEC, OSOBNÍ ČÍSLO, ODDĚLENÍ, BUDOVA, MÍSTNOST, TYP, IDENTIFIKACE, MAC ETHERNET,
    IP ETHERNET, MAC WIFI, OS, OFFICE, ANTIVIRUS, INV.Č., TAG, ZAŘAZENO, POZNÁMKY
"""
import argparse
import ipaddress
import json
import os
import re
import sys
import unicodedata
from pathlib import Path

import openpyxl
import requests

MAC_RE = re.compile(r"^([0-9a-f]{2}:){5}[0-9a-f]{2}$")
EMPTY_MARKERS = {"", "--", "-"}
NO_INVENTORY_MARKERS = {"zatím nemá"}
NOT_INSTALLED_MARKERS = {"", "ne"}

TYPE_MAP = {
    "pc": "COMPUTER",
    "notebook": "NOTEBOOK",
}
DEFAULT_ASSET_TYPE = "COMPUTER"

# Sheet value -> (OS family type, catalog name, version note)
OS_MAP = {
    "MS-Windows11": ("windows", "Windows 11", ""),
    "MS-Windows10": ("windows", "Windows 10", ""),
    "MS-Windows10-ESU": ("windows", "Windows 10", "ESU"),
    "MS-Windows8": ("windows", "Windows 8", ""),
    "MS-Windows7": ("windows", "Windows 7", ""),
    "MS-WindowsXP": ("windows", "Windows XP", ""),
    "UbuntuLinux": ("linux", "Ubuntu", ""),
    "LinuxMint": ("linux", "Linux Mint", ""),
    "ScientificLinux": ("linux", "Scientific Linux", ""),
    "Linux": ("linux", "Linux", ""),
}

SOFTWARE_COLUMNS = (("OFFICE", "Office suite"), ("ANTIVIRUS", "Antivirus"))
LAN_PORT = {"port_name": "LAN", "port_kind": "RJ45", "interface_identifier": "lan"}
WIFI_PORT = {"port_name": "WiFi", "port_kind": "WIFI", "interface_identifier": "wifi"}


# --------------------------------------------------------------------------- helpers


def fold(value):
    """Lowercase, strip diacritics and collapse whitespace for tolerant comparisons."""
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return " ".join(text.lower().split())


def slugish(value):
    return re.sub(r"[^a-z0-9]+", "-", fold(value)).strip("-")


def normalize_mac(value):
    mac = (value or "").strip().lower().replace("-", ":")
    return mac if MAC_RE.match(mac) else None


def parse_ip(value):
    try:
        return str(ipaddress.IPv4Address((value or "").strip()))
    except ValueError:
        return None


def read_sheet(path):
    workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
    sheet = workbook.worksheets[0]
    rows = sheet.iter_rows(values_only=True)
    header = [str(cell or "").strip() for cell in next(rows)]
    records = []
    for row_number, row in enumerate(rows, start=2):
        values = ["" if cell is None else str(cell).strip() for cell in row]
        if not any(values):
            continue
        record = dict(zip(header, values))
        record["_row"] = row_number
        records.append(record)
    return records


def parse_mapping(pairs):
    mapping = {}
    for pair in pairs or []:
        key, separator, value = pair.partition("=")
        if not separator:
            raise SystemExit(f"Invalid mapping {pair!r}, expected OLD=NEW")
        mapping[key.strip()] = value.strip()
    return mapping


def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def dump_json(path, payload):
    Path(path).write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


class Api:
    def __init__(self, base_url, ca_cert=None):
        token = os.environ.get("ITIN_API_TOKEN")
        if not base_url:
            raise SystemExit("--base-url (or ITIN_BASE_URL) is required for this step.")
        if not token:
            raise SystemExit("ITIN_API_TOKEN environment variable is required for this step.")
        self.base = base_url.rstrip("/") + "/api"
        self.session = requests.Session()
        self.session.headers["Authorization"] = f"Token {token}"
        if ca_cert:
            self.session.verify = ca_cert

    def get(self, endpoint, **params):
        response = self.session.get(f"{self.base}/{endpoint}", params=params, timeout=60)
        response.raise_for_status()
        return response.json()

    def post(self, endpoint, payload):
        return self.session.post(f"{self.base}/{endpoint}", json=payload, timeout=120)

    def patch(self, endpoint, payload):
        return self.session.patch(f"{self.base}/{endpoint}", json=payload, timeout=120)


# --------------------------------------------------------------------------- 1. snapshot


def department_names(records, dept_map):
    names = set()
    for record in records:
        department = dept_map.get(record["ODDĚLENÍ"], record["ODDĚLENÍ"])
        if department not in EMPTY_MARKERS:
            names.add(department)
    return sorted(names)


def cmd_snapshot(args):
    api = Api(args.base_url, args.ca_cert)
    records = read_sheet(args.xlsx)
    departments = department_names(records, parse_mapping(args.map_dept))

    groups = {}
    for name in departments:
        matches = [group for group in api.get("groups/", q=name) if fold(group["name"]) == fold(name)]
        groups[name] = matches[0] if len(matches) == 1 else None
        print(f"group {name!r}: {groups[name] or 'NOT FOUND / AMBIGUOUS'}")

    assets = {}
    for name, group in groups.items():
        if not group:
            continue
        for asset in api.get("assets/", group=group["id"]):
            assets[asset["id"]] = asset
        print(f"  assets in {name}: {sum(1 for a in assets.values() if group['id'] in [g['id'] for g in a['groups']])}")

    os_families = {}
    for family in sorted({entry[0] for entry in OS_MAP.values()}):
        for item in api.get("os-families/", family=family):
            os_families[item["id"]] = item
    for _family, name, _version in OS_MAP.values():
        for item in api.get("os-families/", q=name):
            os_families[item["id"]] = item

    networks = {}
    prefixes = {".".join(ip.split(".")[:3]) for ip in filter(None, (parse_ip(r["IP ETHERNET"]) for r in records))}
    for item in api.get("networks/"):
        networks[item["id"]] = item
    for prefix in sorted(prefixes):
        for item in api.get("networks/", q=prefix):
            networks[item["id"]] = item

    users = {}
    for surname in sorted({record["ZAMĚSTNANEC"].split()[0] for record in records if record["ZAMĚSTNANEC"]}):
        for item in api.get("users-lookup/", q=surname):
            users[item["id"]] = item

    mac_owners = {}
    macs = set()
    for record in records:
        macs.update(filter(None, (normalize_mac(record["MAC ETHERNET"]), normalize_mac(record["MAC WIFI"]))))
    for mac in sorted(macs):
        for interface in api.get("interfaces/", q=mac):
            if interface["mac_address"] == mac:
                mac_owners[mac] = {
                    "asset_id": interface["asset_id"],
                    "asset_name": interface["asset_name"],
                    "interface_id": interface["id"],
                }

    ip_owners = {}
    for ip in sorted(filter(None, (parse_ip(record["IP ETHERNET"]) for record in records))):
        for interface in api.get("interfaces/", q=ip):
            for entry in interface["ip_history"]:
                if entry["address"] == ip:
                    ip_owners[ip] = {
                        "asset_id": interface["asset_id"],
                        "asset_name": interface["asset_name"],
                        "active": entry["active"],
                    }

    snapshot = {
        "base_url": args.base_url,
        "groups": groups,
        "assets": list(assets.values()),
        "locations": api.get("locations/"),
        "os_families": list(os_families.values()),
        "networks": list(networks.values()),
        "users": list(users.values()),
        "mac_owners": mac_owners,
        "ip_owners": ip_owners,
    }
    dump_json(args.snapshot, snapshot)
    print(
        f"\nSnapshot written to {args.snapshot}: {len(snapshot['assets'])} assets in target groups, "
        f"{len(snapshot['locations'])} locations, {len(snapshot['os_families'])} OS families, "
        f"{len(snapshot['networks'])} networks, {len(snapshot['users'])} candidate users."
    )


# --------------------------------------------------------------------------- 2. plan


def build_delete_plan(snapshot, include_shared):
    target_ids = {group["id"] for group in snapshot["groups"].values() if group}
    delete, kept_shared = [], []
    for asset in sorted(snapshot["assets"], key=lambda item: (fold(item["name"]), item["id"])):
        other_groups = [group["name"] for group in asset["groups"] if group["id"] not in target_ids]
        macs, ips = [], []
        for port in asset["ports"]:
            for interface in port["interfaces"]:
                macs.append(interface["mac_address"])
                ips.extend(ip["address"] for ip in interface["ips"])
        for interface in asset["unassigned_interfaces"]:
            macs.append(interface["mac_address"])
            ips.extend(ip["address"] for ip in interface["ips"])
        entry = {
            "id": asset["id"],
            "name": asset["name"],
            "asset_type": asset["asset_type"],
            "status": asset["status"],
            "asset_tag": asset["asset_tag"],
            "groups": [group["name"] for group in asset["groups"]],
            "other_groups": other_groups,
            "owner": (asset["owner"] or {}).get("email"),
            "macs": [mac for mac in macs if mac],
            "ips": ips,
        }
        if other_groups and not include_shared:
            kept_shared.append(entry)
        else:
            delete.append(entry)
    return delete, kept_shared


def match_owner(employee, users):
    parts = fold(employee).split()
    if len(parts) < 2:
        return None, "owner: employee name is not 'Surname Firstname'"
    surname, first_name = parts[0], parts[-1]
    matches = [
        user
        for user in users
        if fold(user["last_name"]) == surname and fold(user["first_name"]).split()[:1] == [first_name]
    ]
    if len(matches) == 1:
        return matches[0], None
    if not matches:
        return None, f"owner: no ITIN user matches {employee!r}"
    return None, f"owner: {len(matches)} ITIN users match {employee!r}"


def match_location(building, room, locations, new_locations):
    """Return (location reference, warning). A reference is an id or a key into new_locations."""
    if building in EMPTY_MARKERS:
        return None, None
    building_matches = [
        item for item in locations if fold(item["name"]) == fold(building) or item["slug"] == slugish(building)
    ]
    if len(building_matches) > 1:
        return None, f"location: {len(building_matches)} locations match building {building!r}"
    if building_matches:
        building_ref = building_matches[0]["id"]
    else:
        building_ref = f"new:{building}"
        new_locations.setdefault(building_ref, {"name": building, "parent": None})
    if room in EMPTY_MARKERS:
        return building_ref, None

    if isinstance(building_ref, int):
        room_matches = [
            item
            for item in locations
            if item["parent"] == building_ref and (fold(item["name"]) == fold(room) or item["slug"] == slugish(room))
        ]
        if len(room_matches) > 1:
            return building_ref, f"location: {len(room_matches)} rooms match {building}/{room}"
        if room_matches:
            return room_matches[0]["id"], None
    room_ref = f"new:{building}/{room}"
    new_locations.setdefault(room_ref, {"name": room, "parent": building_ref})
    return room_ref, None


def match_os(value, os_families, new_os_families):
    """Return (OS family reference, version, warning)."""
    if not value:
        return None, "", None
    if value not in OS_MAP:
        return None, "", f"os: unknown value {value!r}, not imported"
    family, name, version = OS_MAP[value]
    candidates = [item for item in os_families if item["family"] == family and fold(item["name"]) == fold(name)]
    plain = [item for item in candidates if not item["flavor"]]
    chosen = plain or candidates
    if len(chosen) == 1:
        return chosen[0]["id"], version, None
    if len(chosen) > 1:
        return None, "", f"os: {len(chosen)} catalog entries match {family}/{name}, not imported"
    reference = f"new:{family}/{name}"
    new_os_families.setdefault(reference, {"family": family, "name": name})
    return reference, version, None


def match_network(ip, networks):
    address = ipaddress.IPv4Address(ip)
    matches = []
    for network in networks:
        try:
            cidr = ipaddress.IPv4Network(network["cidr"], strict=False)
        except ValueError:
            continue
        if address in cidr:
            matches.append((cidr.prefixlen, network))
    if not matches:
        return None
    return max(matches, key=lambda item: item[0])[1]


def build_import_plan(records, snapshot, delete_plan, options):
    deleted_ids = {entry["id"] for entry in delete_plan}
    dept_map, skip_rows = options["dept_map"], options["skip_rows"]
    new_groups, new_locations, new_os_families = {}, {}, {}
    used_macs, used_ips = {}, {}
    rows, skipped = [], []

    for record in records:
        row_number = record["_row"]
        warnings = []
        if row_number in skip_rows:
            skipped.append({"row": row_number, "reason": "skipped by --skip-rows", "record": record})
            continue

        department = dept_map.get(record["ODDĚLENÍ"], record["ODDĚLENÍ"])
        if department in EMPTY_MARKERS:
            skipped.append({"row": row_number, "reason": "no department (use --map-dept)", "record": record})
            continue
        group = snapshot["groups"].get(department)
        if group:
            group_ref = group["id"]
        else:
            group_ref = f"new:{department}"
            new_groups.setdefault(group_ref, {"name": department, "description": "Imported from XLSX"})

        name = record["IDENTIFIKACE"]
        inventory = "" if fold(record["INV.Č."]) in NO_INVENTORY_MARKERS else record["INV.Č."]
        serial = record["TAG"]
        if not name:
            name = serial or (f"inv-{inventory}" if inventory else "")
            if not name:
                skipped.append({"row": row_number, "reason": "no identifier, tag or inventory number", "record": record})
                continue
            warnings.append(f"name: IDENTIFIKACE is empty, using {name!r}")

        asset_type = TYPE_MAP.get(fold(record["TYP"]))
        if asset_type is None:
            asset_type = DEFAULT_ASSET_TYPE
            warnings.append(f"type: {record['TYP']!r} is unknown, using {DEFAULT_ASSET_TYPE}")

        owner, owner_warning = match_owner(record["ZAMĚSTNANEC"], snapshot["users"])
        if owner_warning:
            warnings.append(owner_warning)
        location_ref, location_warning = match_location(
            record["BUDOVA"], record["MÍSTNOST"], snapshot["locations"], new_locations
        )
        if location_warning:
            warnings.append(location_warning)
        os_ref, os_version, os_warning = match_os(record["OS"], snapshot["os_families"], new_os_families)
        if os_warning:
            warnings.append(os_warning)

        commissioning_date = None
        if re.fullmatch(r"(19|20)\d\d", record["ZAŘAZENO"]):
            commissioning_date = f"{record['ZAŘAZENO']}-01-01"
        elif record["ZAŘAZENO"]:
            warnings.append(f"commissioning: {record['ZAŘAZENO']!r} is not a year, not imported")

        interfaces = []
        for column, port, with_ip in (("MAC ETHERNET", LAN_PORT, True), ("MAC WIFI", WIFI_PORT, False)):
            raw_mac = record[column]
            if not raw_mac:
                continue
            mac = normalize_mac(raw_mac)
            if mac is None:
                warnings.append(f"{column}: {raw_mac!r} is not a MAC address, not imported")
                continue
            if mac in used_macs:
                warnings.append(f"{column}: {mac} already used by row {used_macs[mac]}, not imported")
                continue
            holder = snapshot["mac_owners"].get(mac)
            if holder and holder["asset_id"] not in deleted_ids:
                warnings.append(
                    f"{column}: {mac} belongs to asset #{holder['asset_id']} {holder['asset_name']!r} "
                    "which is not being deleted, not imported"
                )
                continue
            used_macs[mac] = row_number
            interface = dict(port, interface_mac_address=mac)
            if with_ip and record["IP ETHERNET"]:
                ip = parse_ip(record["IP ETHERNET"])
                network = match_network(ip, snapshot["networks"]) if ip else None
                holder = snapshot["ip_owners"].get(ip) if ip else None
                if ip is None:
                    warnings.append(f"ip: {record['IP ETHERNET']!r} is not an IPv4 address, not imported")
                elif ip in used_ips:
                    warnings.append(f"ip: {ip} already used by row {used_ips[ip]}, not imported")
                elif holder and holder["asset_id"] not in deleted_ids:
                    warnings.append(
                        f"ip: {ip} belongs to asset #{holder['asset_id']} {holder['asset_name']!r} "
                        "which is not being deleted, not imported"
                    )
                elif network is None:
                    warnings.append(f"ip: no ITIN network contains {ip}, not imported")
                else:
                    used_ips[ip] = row_number
                    interface["ip"] = {
                        "network": network["id"],
                        "network_name": network["name"],
                        "address": ip,
                        "ip_status": options["ip_status"],
                    }
            interfaces.append(interface)
        if record["IP ETHERNET"] and not any("ip" in interface for interface in interfaces):
            if not any(warning.startswith("ip:") for warning in warnings):
                warnings.append(f"ip: {record['IP ETHERNET']!r} has no usable ethernet MAC, not imported")

        software = []
        for column, category in SOFTWARE_COLUMNS:
            if fold(record[column]) not in NOT_INSTALLED_MARKERS:
                software.append({"name": record[column], "category": category})

        metadata = {
            "import": {"source": Path(options["xlsx"]).name, "row": row_number},
            "employee": record["ZAMĚSTNANEC"],
            "personal_number": record["OSOBNÍ ČÍSLO"],
        }
        for column, key in (("OFFICE", "office"), ("ANTIVIRUS", "antivirus")):
            if record[column]:
                metadata[key] = record[column]

        asset = {
            "name": name,
            "asset_type": asset_type,
            "asset_tag": inventory,
            "serial_number": serial,
            "owner": owner["id"] if owner else None,
            "location": location_ref,
            "groups": [group_ref],
            "status": "ACTIVE",
            "notes": record["POZNÁMKY"],
            "metadata": metadata,
        }
        if commissioning_date:
            asset["commissioning_date"] = commissioning_date
        if os_ref is not None:
            asset["os_family"] = os_ref
            if os_version:
                asset["os_version"] = os_version

        rows.append(
            {
                "row": row_number,
                "department": department,
                "employee": record["ZAMĚSTNANEC"],
                "owner_email": owner["email"] if owner else None,
                "location_label": "/".join(
                    part for part in (record["BUDOVA"], record["MÍSTNOST"]) if part not in EMPTY_MARKERS
                ),
                "os_label": record["OS"],
                "asset": asset,
                "interfaces": interfaces,
                "software": software,
                "warnings": warnings,
            }
        )

    names = {}
    for row in rows:
        names.setdefault(fold(row["asset"]["name"]), []).append(row)
    for duplicates in names.values():
        if len(duplicates) > 1:
            for row in duplicates:
                others = [str(other["row"]) for other in duplicates if other is not row]
                row["warnings"].append(f"name: same name as row(s) {', '.join(others)}")

    return {
        "new_groups": new_groups,
        "new_locations": new_locations,
        "new_os_families": new_os_families,
        "rows": rows,
        "skipped": skipped,
    }


def render_plan(plan):
    out = ["# Plán výměny dat skupin", ""]
    out.append(f"Instance: `{plan['base_url']}`  ")
    out.append(f"Zdroj: `{plan['xlsx']}`")
    out += ["", "## 1. Mazání", ""]
    out.append(f"Trvale se smaže **{len(plan['delete'])}** zařízení (včetně portů, rozhraní, IP, OS a softwaru):")
    out += ["", "| ID | Název | Typ | Stav | Skupiny | Vlastník | MAC | IP |", "|---|---|---|---|---|---|---|---|"]
    for entry in plan["delete"]:
        out.append(
            f"| {entry['id']} | {entry['name']} | {entry['asset_type']} | {entry['status']} | "
            f"{', '.join(entry['groups'])} | {entry['owner'] or ''} | {', '.join(entry['macs'])} | "
            f"{', '.join(entry['ips'])} |"
        )
    if plan["kept_shared"]:
        out += ["", f"**Nesmaže se {len(plan['kept_shared'])}** zařízení, která patří i do jiných skupin:", ""]
        for entry in plan["kept_shared"]:
            out.append(f"- #{entry['id']} {entry['name']} – skupiny: {', '.join(entry['groups'])}")

    imp = plan["import"]
    out += ["", "## 2. Nové číselníkové záznamy", ""]
    for title, key, label in (
        ("Skupiny", "new_groups", lambda item: item["name"]),
        ("Lokace", "new_locations", lambda item: item["name"]),
        ("Operační systémy", "new_os_families", lambda item: f"{item['family']} / {item['name']}"),
    ):
        items = imp[key]
        out.append(f"- {title}: {len(items)}" + (" – " + ", ".join(sorted(k[4:] for k in items)) if items else ""))

    out += ["", "## 3. Import", ""]
    out.append(f"Vytvoří se **{len(imp['rows'])}** zařízení, přeskočí se {len(imp['skipped'])} řádků.")
    out += [
        "",
        "| Řádek | Název | Typ | Skupina | Vlastník | Lokace | OS | Inv. č. | S/N | Zařazeno | LAN MAC | IP | WiFi MAC | SW |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for row in imp["rows"]:
        asset = row["asset"]
        lan = next((i for i in row["interfaces"] if i["port_name"] == "LAN"), {})
        wifi = next((i for i in row["interfaces"] if i["port_name"] == "WiFi"), {})
        out.append(
            f"| {row['row']} | {asset['name']} | {asset['asset_type']} | {row['department']} | "
            f"{row['owner_email'] or '– (' + row['employee'] + ')'} | {row['location_label']} | {row['os_label']} | "
            f"{asset['asset_tag']} | {asset['serial_number']} | {asset.get('commissioning_date', '')} | "
            f"{lan.get('interface_mac_address', '')} | {lan.get('ip', {}).get('address', '')} | "
            f"{wifi.get('interface_mac_address', '')} | {', '.join(s['name'] for s in row['software'])} |"
        )

    warned = [row for row in imp["rows"] if row["warnings"]]
    out += ["", f"## 4. Upozornění ({sum(len(row['warnings']) for row in warned)})", ""]
    for row in warned:
        for warning in row["warnings"]:
            out.append(f"- řádek {row['row']} ({row['asset']['name']}): {warning}")
    if imp["skipped"]:
        out += ["", "## 5. Přeskočené řádky", ""]
        for entry in imp["skipped"]:
            record = entry["record"]
            out.append(
                f"- řádek {entry['row']}: {entry['reason']} – {record['ZAMĚSTNANEC']}, "
                f"{record['IDENTIFIKACE'] or '(bez identifikace)'}"
            )
    return "\n".join(out) + "\n"


def cmd_plan(args):
    snapshot = load_json(args.snapshot)
    records = read_sheet(args.xlsx)
    delete, kept_shared = build_delete_plan(snapshot, args.include_shared)
    options = {
        "xlsx": args.xlsx,
        "dept_map": parse_mapping(args.map_dept),
        "skip_rows": {int(value) for value in (args.skip_rows or "").split(",") if value.strip()},
        "ip_status": args.ip_status,
    }
    plan = {
        "base_url": snapshot["base_url"],
        "xlsx": Path(args.xlsx).name,
        "delete": delete,
        "kept_shared": kept_shared,
        "import": build_import_plan(records, snapshot, delete, options),
    }
    dump_json(args.plan, plan)
    markdown_path = Path(args.plan).with_suffix(".md")
    markdown_path.write_text(render_plan(plan), encoding="utf-8")
    imp = plan["import"]
    print(f"Plan written to {args.plan} and {markdown_path}")
    print(f"  delete: {len(delete)} assets ({len(kept_shared)} shared assets kept)")
    print(
        f"  import: {len(imp['rows'])} assets, {len(imp['skipped'])} rows skipped, "
        f"{sum(len(row['warnings']) for row in imp['rows'])} warnings"
    )
    print(
        f"  new: {len(imp['new_groups'])} groups, {len(imp['new_locations'])} locations, "
        f"{len(imp['new_os_families'])} OS families"
    )


# --------------------------------------------------------------------------- 3. delete


def check_same_instance(args, plan):
    if args.base_url.rstrip("/") != plan["base_url"].rstrip("/"):
        raise SystemExit(f"Plan was made for {plan['base_url']}, refusing to run against {args.base_url}.")


def cmd_delete(args):
    plan = load_json(args.plan)
    check_same_instance(args, plan)
    api = Api(args.base_url, args.ca_cert)
    planned = {entry["id"]: entry for entry in plan["delete"]}
    if not planned:
        print("Nothing to delete.")
        return

    response = api.post("assets/bulk_delete/", {"ids": list(planned)})
    if response.status_code not in (200, 207):
        raise SystemExit(f"Dry run failed: {response.status_code} {response.text[:500]}")
    problems = []
    for result in response.json()["results"]:
        expected = planned[result["id"]]
        if not result["success"]:
            problems.append(f"#{result['id']} {expected['name']!r}: {result['errors']}")
            continue
        current = result["asset"]
        if current["name"] != expected["name"] or sorted(current["groups"]) != sorted(expected["groups"]):
            problems.append(
                f"#{result['id']}: changed since the plan was made "
                f"(now {current['name']!r} in {current['groups']}, planned {expected['name']!r} in {expected['groups']})"
            )
    print(f"Server dry run: {len(planned)} assets checked, {len(problems)} problems.")
    for problem in problems:
        print(f"  ! {problem}")
    if problems:
        raise SystemExit("The server state differs from the plan; make a new snapshot and plan. Nothing was deleted.")
    if not args.confirm:
        print("Dry run only. Re-run with --confirm to permanently delete these assets.")
        return

    response = api.post("assets/bulk_delete/", {"ids": list(planned), "confirm": True})
    if response.status_code not in (200, 207):
        raise SystemExit(f"Delete failed: {response.status_code} {response.text[:500]}")
    results = response.json()["results"]
    dump_json(args.log, {"delete": results})
    failed = [result for result in results if not result["success"]]
    print(f"Deleted {sum(1 for result in results if result['deleted'])} assets, {len(failed)} failed. Log: {args.log}")
    for result in failed:
        print(f"  ! #{result['id']}: {result['errors']}")
    if failed:
        sys.exit(1)


# --------------------------------------------------------------------------- 4. import


def create_references(api, items, endpoint, state, build_payload):
    """Create catalog records (groups, locations, OS families) and remember their ids."""
    for reference, item in items.items():
        if reference in state["refs"]:
            continue
        response = api.post(endpoint, build_payload(item))
        if response.status_code != 201:
            raise SystemExit(f"Could not create {reference}: {response.status_code} {response.text[:300]}")
        state["refs"][reference] = response.json().get("id")
        print(f"  created {reference} -> id {state['refs'][reference]}")


def resolve(reference, state):
    if isinstance(reference, str) and reference.startswith("new:"):
        return state["refs"][reference]
    return reference


def import_row(api, row, state):
    """Create one asset with its interfaces and software. Returns a list of error strings."""
    errors = []
    key = str(row["row"])
    entry = state["rows"].setdefault(key, {"asset_id": None, "interfaces": [], "software": []})

    if entry["asset_id"] is None:
        payload = dict(row["asset"])
        payload["groups"] = [resolve(group, state) for group in payload["groups"]]
        payload["location"] = resolve(payload["location"], state)
        if "os_family" in payload:
            payload["os_family"] = resolve(payload["os_family"], state)
        response = api.post("assets/", payload)
        if response.status_code != 201:
            return [f"asset: {response.status_code} {response.text[:300]}"]
        entry["asset_id"] = response.json()["id"]
    asset_id = entry["asset_id"]

    for interface in row["interfaces"]:
        identifier = interface["interface_identifier"]
        if identifier in entry["interfaces"]:
            continue
        payload = {field: value for field, value in interface.items() if field != "ip"}
        response = api.post(f"assets/{asset_id}/port-interface/", payload)
        if response.status_code != 201:
            errors.append(f"interface {identifier}: {response.status_code} {response.text[:300]}")
            continue
        if "ip" in interface:
            ip = interface["ip"]
            interface_id = response.json()["interface"]["id"]
            response = api.patch(
                f"interfaces/{interface_id}/",
                {"network": ip["network"], "address": ip["address"], "ip_status": ip["ip_status"]},
            )
            if response.status_code != 200:
                errors.append(f"ip {ip['address']}: {response.status_code} {response.text[:300]}")
        entry["interfaces"].append(identifier)

    for software in row["software"]:
        if software["name"] in entry["software"]:
            continue
        response = api.post(f"assets/{asset_id}/software/", software)
        if response.status_code != 201:
            errors.append(f"software {software['name']}: {response.status_code} {response.text[:300]}")
            continue
        entry["software"].append(software["name"])
    return errors


def cmd_import(args):
    plan = load_json(args.plan)
    check_same_instance(args, plan)
    imp = plan["import"]
    print(
        f"Import plan: {len(imp['rows'])} assets, {len(imp['new_groups'])} new groups, "
        f"{len(imp['new_locations'])} new locations, {len(imp['new_os_families'])} new OS families."
    )
    if not args.confirm:
        print(f"Dry run only; review {Path(args.plan).with_suffix('.md')} and re-run with --confirm.")
        return

    api = Api(args.base_url, args.ca_cert)
    state_path = Path(args.state)
    state = load_json(state_path) if state_path.exists() else {"refs": {}, "rows": {}}
    try:
        create_references(api, imp["new_groups"], "groups/", state, lambda item: item)
        create_references(api, imp["new_os_families"], "os-families/", state, lambda item: item)
        # Buildings are planned before their rooms, so a parent reference is always resolved first.
        create_references(
            api,
            imp["new_locations"],
            "locations/",
            state,
            lambda item: {"name": item["name"], "parent": resolve(item["parent"], state)},
        )

        failures = {}
        for index, row in enumerate(imp["rows"], start=1):
            errors = import_row(api, row, state)
            if errors:
                failures[row["row"]] = errors
                print(f"  ! row {row['row']} ({row['asset']['name']}): {'; '.join(errors)}")
            if index % 25 == 0:
                print(f"  processed {index}/{len(imp['rows'])}")
                dump_json(state_path, state)
    finally:
        dump_json(state_path, state)

    created = sum(1 for entry in state["rows"].values() if entry["asset_id"])
    print(f"Imported {created}/{len(imp['rows'])} assets, {len(failures)} rows with errors. State: {state_path}")
    if failures:
        sys.exit(1)


# --------------------------------------------------------------------------- CLI


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base-url", default=os.environ.get("ITIN_BASE_URL"), help="e.g. https://itin.example.org")
    parser.add_argument("--ca-cert", default=os.environ.get("ITIN_CA_CERT"), help="CA bundle for a private CA")
    parser.add_argument("--snapshot", default="reimport_snapshot.json")
    parser.add_argument("--plan", default="reimport_plan.json")
    parser.add_argument("--state", default="reimport_state.json")
    parser.add_argument("--log", default="reimport_delete_log.json")
    commands = parser.add_subparsers(dest="command", required=True)

    snapshot = commands.add_parser("snapshot", help="read the current server state (read-only)")
    snapshot.add_argument("xlsx")
    snapshot.add_argument("--map-dept", action="append", metavar="OLD=NEW")
    snapshot.set_defaults(func=cmd_snapshot)

    plan = commands.add_parser("plan", help="build the delete + import plan (offline)")
    plan.add_argument("xlsx")
    plan.add_argument("--map-dept", action="append", metavar="OLD=NEW", help="rename a department value")
    plan.add_argument("--skip-rows", help="comma separated sheet row numbers to leave out")
    plan.add_argument("--include-shared", action="store_true", help="also delete assets shared with other groups")
    plan.add_argument("--ip-status", default="DHCP_RESERVED", choices=["STATIC", "DHCP_RESERVED"])
    plan.set_defaults(func=cmd_plan)

    delete = commands.add_parser("delete", help="delete the planned assets (dry run without --confirm)")
    delete.add_argument("--confirm", action="store_true")
    delete.set_defaults(func=cmd_delete)

    import_ = commands.add_parser("import", help="create the planned assets (dry run without --confirm)")
    import_.add_argument("--confirm", action="store_true")
    import_.set_defaults(func=cmd_import)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
