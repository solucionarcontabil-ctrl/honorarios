from django.db import migrations


def carregar(apps, schema_editor):
    from referencias.carga import carregar as c
    c(apps)


class Migration(migrations.Migration):
    dependencies = [("referencias", "0001_initial")]
    operations = [migrations.RunPython(carregar, migrations.RunPython.noop)]
