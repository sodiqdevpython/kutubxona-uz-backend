"""einfolib.uz «Qoidalar» bo'limidagi 11 sahifani (4 tilda) boshlang'ich kontent sifatida yuklaydi."""
import json
from pathlib import Path

from django.db import migrations

DATA = Path(__file__).resolve().parent.parent / 'data' / 'einfolib_rules.json'


def load(apps, schema_editor):
    RulePage = apps.get_model('rules', 'RulePage')
    for row in json.loads(DATA.read_text(encoding='utf-8')):
        # Bor sahifaga tegilmaydi — admin tahriri ustidan yozilmasin
        RulePage.objects.get_or_create(slug=row['slug'], defaults=row)


class Migration(migrations.Migration):

    dependencies = [('rules', '0001_initial')]

    operations = [migrations.RunPython(load, migrations.RunPython.noop)]
