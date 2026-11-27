#!/usr/bin/env python3
"""
Import users from CSV file via REST API.

Usage:
    export ITIN_API_BASE=https://itin.example.org/api
    export ITIN_API_TOKEN=...   # token of a superuser, provisioned in Django admin
    python3 import_users_api.py ~/Stažené/exportUsers_2026-2-7.csv
"""
import csv
import os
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

# Mapping department -> group name
# "11 ODZ" -> "11-odz", "05 ONIM" -> "05-onim", "01 OTF" -> "01-otf"

# Special mappings for departments that should map to different groups
DEPT_OVERRIDES = {
    '03-uř': '03-ur',
    '03-úř': '03-ur',
    '03-it': '03-ur',
}

def department_to_group(dept):
    if not dept:
        return None
    # Handle special cases like "051100 - ODZ"
    if ' - ' in dept:
        return None  # Skip special departments
    # Match pattern like "11 ODZ", "05 ONIM", etc.
    match = re.match(r'^(\d+)\s+(\w+)$', dept.strip())
    if match:
        num, name = match.groups()
        group_name = f"{num.zfill(2)}-{name.lower()}"
        # Apply overrides
        return DEPT_OVERRIDES.get(group_name, group_name)
    return None


def api_get(endpoint):
    resp = requests.get(f"{API_BASE}/{endpoint}", headers=HEADERS)
    resp.raise_for_status()
    return resp.json()


def api_post(endpoint, data, retries=3):
    for attempt in range(retries):
        resp = requests.post(f"{API_BASE}/{endpoint}", headers=HEADERS, json=data)
        if resp.status_code == 500:
            time.sleep(0.1 * (attempt + 1))
            continue
        return resp
    return resp


def main():
    if len(sys.argv) < 2:
        print("Usage: python3 import_users_api.py <csv_file>")
        sys.exit(1)
    
    csv_file = sys.argv[1]
    dry_run = '--dry-run' in sys.argv
    
    print(f"Reading CSV: {csv_file}")
    print(f"Dry run: {dry_run}")
    
    # Read CSV
    with open(csv_file, 'r', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        rows = list(reader)
    
    print(f"Read {len(rows)} rows")
    
    # Fetch existing groups
    print("\nFetching existing groups...")
    existing_groups = api_get("groups/")
    groups_cache = {g['name']: g['id'] for g in existing_groups}
    print(f"  Found {len(groups_cache)} groups: {list(groups_cache.keys())}")
    
    # Collect unique departments
    departments = set()
    for row in rows:
        dept = row.get('department', '').strip()
        group_name = department_to_group(dept)
        if group_name:
            departments.add((dept, group_name))
    
    print(f"\nUnique departments: {len(departments)}")
    for dept, group_name in sorted(departments):
        exists = "✓" if group_name in groups_cache else "✗"
        print(f"  {exists} '{dept}' -> '{group_name}'")
    
    # Import users
    created = 0
    skipped = 0
    errors = []
    
    print("\nImporting users...")
    for i, row in enumerate(rows):
        email = row.get('mail', '').strip() or row.get('userPrincipalName', '').strip()
        display_name = row.get('displayName', '').strip()
        first_name = row.get('givenName', '').strip()
        last_name = row.get('surname', '').strip()
        department = row.get('department', '').strip()
        user_type = row.get('userType', '').strip()
        account_enabled = row.get('accountEnabled', '').strip().lower() == 'true'
        
        # Skip if no email or disabled account
        if not email or '@' not in email:
            skipped += 1
            continue
        
        # Normalize email to lowercase
        email = email.lower()
        
        # Skip guest accounts
        if user_type == 'Guest':
            skipped += 1
            continue
        
        # Skip disabled accounts
        if not account_enabled:
            skipped += 1
            continue
        
        # Get group ID
        group_name = department_to_group(department)
        group_id = groups_cache.get(group_name) if group_name else None
        
        user_data = {
            'username': email,
            'email': email,
            'first_name': first_name or '',
            'last_name': last_name or '',
        }
        
        if group_id:
            user_data['groups'] = [group_id]
        
        if dry_run:
            group_info = f" -> group: {group_name}" if group_name else ""
            print(f"  Would CREATE: {email} ({first_name} {last_name}){group_info}")
            created += 1
            continue
        
        # Create user
        resp = api_post("users/", user_data)
        if resp.status_code in (200, 201):
            created += 1
            if (created) % 20 == 0:
                print(f"  Created {created} users...")
        else:
            error_text = resp.text
            if 'already exists' in error_text.lower():
                skipped += 1
            else:
                errors.append(f"Row {i+2} ({email}): {resp.status_code} - {error_text[:100]}")
    
    print(f"\n=== SUMMARY ===")
    print(f"Users created: {created}")
    print(f"Skipped: {skipped}")
    print(f"Errors: {len(errors)}")
    
    if errors:
        print("\nErrors:")
        for err in errors[:20]:
            print(f"  {err}")
        if len(errors) > 20:
            print(f"  ... and {len(errors) - 20} more")


if __name__ == '__main__':
    main()
