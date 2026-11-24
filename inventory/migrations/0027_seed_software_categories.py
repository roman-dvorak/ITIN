from django.db import migrations

DEFAULT_CATEGORIES = [
    ("Antivirus", "Antivirus / endpoint protection"),
    ("Office suite", "Office packages (MS Office, LibreOffice, ...)"),
    ("PDF", "PDF readers and editors"),
    ("Web browser", ""),
    ("Communication", "E-mail, chat, video conferencing"),
    ("Remote access", "VPN, remote desktop"),
    ("Development", "IDEs, compilers, developer tools"),
    ("Graphics & CAD", ""),
    ("Scientific", "Data analysis, simulation, lab software"),
    ("Utility", "Archivers, system tools"),
    ("Other", ""),
]


def seed(apps, schema_editor):
    SoftwareCategory = apps.get_model("inventory", "SoftwareCategory")
    for index, (name, description) in enumerate(DEFAULT_CATEGORIES):
        SoftwareCategory.objects.get_or_create(
            name=name,
            defaults={"description": description, "sort_order": (index + 1) * 10},
        )


class Migration(migrations.Migration):
    dependencies = [
        ("inventory", "0026_software"),
    ]

    # Reverse is a no-op: categories may already be in use and are managed in admin.
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
