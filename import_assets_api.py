#!/usr/bin/env python3
"""
Import assets from CSV file via REST API.

Usage:
    export ITIN_API_BASE=https://itin.example.org/api
    export ITIN_API_TOKEN=...   # token of a superuser, provisioned in Django admin
    python3 import_assets_api.py ~/Stažené/sit_uprava_clean_type_unified_os_parsed.csv
"""
import csv
import os
import json
import re
import sys
import time
import requests

API_BASE = os.environ.get("ITIN_API_BASE", "").rstrip("/")
API_TOKEN = os.environ.get("ITIN_API_TOKEN", "")
if not API_BASE or not API_TOKEN:
    sys.exit("Set ITIN_API_BASE (e.g. https://itin.example.org/api) and ITIN_API_TOKEN before running.")

HEADERS = {
    "Authorization": f"Token {API_TOKEN}",
    "Content-Type": "application/json",
}

# Mapping CSV Type -> API asset_type (uppercase)
TYPE_MAP = {
    'Notebook': 'NOTEBOOK',
    'Computer': 'COMPUTER',
    'Server': 'SERVER',
    'Printer': 'PRINTER',
    'Device': 'DEVICE',
    'Mobile': 'MOBILE',
    'Other': 'OTHER',
    'Network': 'NETWORK',
    'BYOD': 'BYOD',
}

# Mapping CSV os_family -> API family type
FAMILY_MAP = {
    'windows': 'windows',
    'linux': 'linux',
    'macos': 'macos',
    'android': 'android',
    'ios': 'macos',  # iOS maps to macos family
    'nas-os': 'nas-os',
    'network-os': 'network-os',
    'other': 'other',
}


def normalize_mac(value):
    if not value:
        return None
    value = value.strip().lower().replace('-', ':')
    if re.match(r'^([0-9a-f]{2}[:]){5}([0-9a-f]{2})$', value):
        return value
    return None


def api_get(endpoint):
    resp = requests.get(f"{API_BASE}/{endpoint}", headers=HEADERS)
    resp.raise_for_status()
    return resp.json()


def api_post(endpoint, data, retries=3):
    for attempt in range(retries):
        resp = requests.post(f"{API_BASE}/{endpoint}", headers=HEADERS, json=data)
        if resp.status_code == 500:
            time.sleep(0.1 * (attempt + 1))  # 0.1s, 0.2s, 0.3s
            continue
        return resp
    return resp


def api_patch(endpoint, data):
    resp = requests.patch(f"{API_BASE}/{endpoint}", headers=HEADERS, json=data)
    return resp


def create_port_and_interface(asset_id, port_name, mac_address, asset_name):
    """Create a port and interface with MAC address for an asset using port-interface endpoint."""
    data = {
        'port_name': port_name,
        'port_kind': 'RJ45',
        'port_notes': '',
        'port_active': True,
        'interface_identifier': port_name,
        'interface_mac_address': mac_address,
        'interface_notes': '',
        'interface_active': True,
    }
    resp = api_post(f"assets/{asset_id}/port-interface/", data)
    if resp.status_code not in (200, 201):
        print(f"    Warning: Could not create port-interface {port_name} for {asset_name}: {resp.status_code} {resp.text[:100]}")
        return False
    return True


def get_or_create_os_family(family, name, flavor, os_cache):
    """Get existing OS family or create new one. Returns OS family ID."""
    # Map CSV family to API family type
    api_family = FAMILY_MAP.get(family, 'other')
    
    # Build cache key using API family (consistent with how cache is built)
    cache_key = (api_family, name, flavor or '')
    
    if cache_key in os_cache:
        return os_cache[cache_key]
    
    # Try to create
    data = {
        'family': api_family,
        'name': name,
    }
    if flavor:
        data['flavor'] = flavor
    
    resp = api_post("os-families/", data)
    if resp.status_code in (200, 201):
        os_id = resp.json().get('id')
        os_cache[cache_key] = os_id
        print(f"    Created OS: {api_family}/{name}/{flavor} (id={os_id})")
        return os_id
    
    # Already exists (unique constraint) - refresh cache once and lookup
    if 'unique' in resp.text.lower():
        all_os = api_get("os-families/")
        for os_item in all_os:
            key = (os_item.get('family'), os_item.get('name'), os_item.get('flavor') or '')
            os_cache[key] = os_item['id']
        # Now lookup
        if cache_key in os_cache:
            return os_cache[cache_key]
    
    print(f"    Warning: Could not create/find OS: {api_family}/{name}/{flavor}: {resp.text[:100]}")
    return None


def main():
    if len(sys.argv) < 2:
        print("Usage: python3 import_assets_api.py <csv_file>")
        sys.exit(1)
    
    csv_file = sys.argv[1]
    dry_run = '--dry-run' in sys.argv
    
    print(f"Reading CSV: {csv_file}")
    print(f"Dry run: {dry_run}")
    
    # Read CSV
    with open(csv_file, 'r', encoding='utf-8') as f:
        reader = csv.DictReader(f, delimiter=';')
        rows = list(reader)
    
    print(f"Read {len(rows)} rows")
    
    # Collect unique values
    ou_values = set()
    os_combos = set()
    for row in rows:
        ou = row.get('ou', '').strip()
        if ou and not ou.startswith('(') and 'Win ' not in ou and not ou.startswith('náhrada'):
            ou_values.add(ou)
        
        family = row.get('os_family', '').strip()
        version = row.get('os_version', '').strip()
        flavour = row.get('os_flavour', '').strip()
        if family and version:
            os_combos.add((family, version, flavour))
    
    print(f"\nUnique OUs needed: {sorted(ou_values)}")
    print(f"Unique OS combinations: {len(os_combos)}")
    
    # Fetch existing groups
    print("\nFetching existing groups...")
    existing_groups = api_get("groups/")
    groups_cache = {g['name']: g['id'] for g in existing_groups}
    print(f"  Found {len(groups_cache)} groups: {list(groups_cache.keys())}")
    
    # Create missing groups
    missing_groups = [ou for ou in ou_values if ou not in groups_cache]
    if missing_groups:
        print(f"\n  Creating {len(missing_groups)} missing groups...")
        for group_name in sorted(missing_groups):
            if dry_run:
                print(f"    Would create group: {group_name}")
            else:
                resp = api_post("groups/", {"name": group_name, "description": f"Imported from CSV"})
                if resp.status_code in (200, 201):
                    group_id = resp.json().get('id')
                    groups_cache[group_name] = group_id
                    print(f"    Created group: {group_name} (id={group_id})")
                else:
                    print(f"    ERROR creating group {group_name}: {resp.text}")
    
    # Build OS cache from existing
    print("\nFetching existing OS families...")
    existing_os = api_get("os-families/")
    os_cache = {}
    for os_item in existing_os:
        key = (os_item.get('family'), os_item.get('name'), os_item.get('flavor') or '')
        os_cache[key] = os_item['id']
    print(f"  Found {len(os_cache)} OS families")
    
    if dry_run:
        print("\n=== DRY RUN - showing what would be imported ===")
    
    # Import assets
    created = 0
    updated = 0
    skipped = 0
    errors = []
    mac_created = 0
    os_created = 0
    
    # Collect data for MAC addresses to add later
    mac_data = []  # list of (name, mac1, mac2)
    
    print("\nPhase 1: Creating/updating assets...")
    for i, row in enumerate(rows):
        ou = row.get('ou', '').strip()
        host = row.get('host', '').strip()
        asset_type_str = row.get('Type', '').strip()
        device_name = row.get('Název zařízení', '').strip()
        device_type = row.get('Typ zařízení', '').strip()
        location = row.get('Umístění (budova-místnost)', '').strip()
        inv_number = row.get('Inventární číslo', '').strip()
        mac1 = row.get('MAC_1', '').strip()
        mac2 = row.get('MAC_2', '').strip()
        notes_merged = row.get('Poznámka_sloučená', '').strip()
        
        # New OS columns
        os_family = row.get('os_family', '').strip()
        os_version = row.get('os_version', '').strip()
        os_flavour = row.get('os_flavour', '').strip()
        
        # Skip rows without host
        if not host:
            skipped += 1
            continue
        
        # Handle invalid OU
        if not ou or ou.startswith('(') or 'Win ' in ou or ou.startswith('náhrada'):
            if groups_cache:
                ou = list(groups_cache.keys())[0]
            else:
                skipped += 1
                continue
        
        name = host
        # Map CSV type to API asset_type (uppercase)
        asset_type = TYPE_MAP.get(asset_type_str, 'OTHER')
        
        # Build notes - include all available info
        notes_parts = []
        if device_name:
            notes_parts.append(f'Zařízení: {device_name}')
        if device_type:
            notes_parts.append(f'Typ: {device_type}')
        if location:
            notes_parts.append(f'Umístění: {location}')
        if inv_number:
            notes_parts.append(f'Inv. číslo: {inv_number}')
        os_str = row.get('Operační systém', '').strip()
        if os_str:
            notes_parts.append(f'OS: {os_str}')
        if mac1:
            notes_parts.append(f'MAC_1: {mac1}')
        if mac2:
            notes_parts.append(f'MAC_2: {mac2}')
        if notes_merged:
            notes_parts.append(f'Poznámka: {notes_merged}')
        if ou:
            notes_parts.append(f'OU: {ou}')
        notes = '\n'.join(notes_parts)
        
        # Build metadata
        metadata = {'original_host': host}
        if location:
            metadata['location'] = location
        if device_type:
            metadata['device_type'] = device_type
        if inv_number:
            metadata['inventory_number'] = inv_number
        
        group_id = groups_cache.get(ou)
        if not group_id:
            skipped += 1
            continue
        
        # Get or create OS family
        os_family_id = None
        if os_family and os_version:
            if not dry_run:
                os_family_id = get_or_create_os_family(os_family, os_version, os_flavour, os_cache)
                if os_family_id and (os_family, os_version, os_flavour or '') not in os_cache:
                    os_created += 1
        
        mac1_norm = normalize_mac(mac1)
        mac2_norm = normalize_mac(mac2)
        
        # Save MAC data for phase 2
        if mac1_norm or mac2_norm:
            mac_data.append((name, mac1_norm, mac2_norm))
        
        asset_data = {
            'name': name,
            'asset_type': asset_type,
            'asset_tag': inv_number or '',
            'model': device_name or '',
            'notes': notes,
            'groups': [group_id],
            'status': 'ACTIVE',
            'metadata': metadata,
        }
        if os_family_id:
            asset_data['os_family'] = os_family_id
        
        if dry_run:
            print(f"  Would CREATE: {name}")
            created += 1
            continue
        
        # Create asset
        resp = api_post("assets/", asset_data)
        if resp.status_code in (200, 201):
            created += 1
        else:
            error_text = resp.text
            if 'already exists' in error_text:
                # Asset exists - try to update it with PATCH
                updated += 1
            else:
                errors.append(f"Row {i+2} ({name}): {resp.status_code} - {error_text[:100]}")
        
        if (i + 1) % 50 == 0:
            print(f"  Processed {i+1}/{len(rows)}...")
    
    print(f"\nPhase 1 complete: {created} created, {updated} already exist, {skipped} skipped, {os_created} OS created")
    
    if dry_run:
        print(f"\nWould create {len(mac_data)} MAC interfaces")
    else:
        # Phase 2: Add ports and interfaces with MAC addresses
        print(f"\nPhase 2: Adding ports and interfaces ({len(mac_data)} with MAC)...")
        
        # Fetch all assets to get their IDs
        print("  Fetching assets...")
        all_assets = api_get("assets/")
        asset_id_map = {a['name']: a['id'] for a in all_assets}
        print(f"  Found {len(asset_id_map)} assets")
        
        for i, (name, mac1, mac2) in enumerate(mac_data):
            asset_id = asset_id_map.get(name)
            if not asset_id:
                continue
            
            if mac1:
                if create_port_and_interface(asset_id, 'eth0', mac1, name):
                    mac_created += 1
            if mac2:
                if create_port_and_interface(asset_id, 'wifi', mac2, name):
                    mac_created += 1
            
            if (i + 1) % 100 == 0:
                print(f"  Processed {i+1}/{len(mac_data)}...")
    
    print(f"\n=== SUMMARY ===")
    print(f"Assets created: {created}")
    print(f"Already existed: {updated}")
    print(f"Skipped (no host): {skipped}")
    print(f"OS families created: {os_created}")
    print(f"MAC interfaces created: {mac_created}")
    print(f"Errors: {len(errors)}")
    
    if errors:
        print("\nErrors:")
        for err in errors[:20]:
            print(f"  {err}")
        if len(errors) > 20:
            print(f"  ... and {len(errors) - 20} more")


if __name__ == '__main__':
    main()
