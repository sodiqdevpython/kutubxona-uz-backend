from importlib import import_module

from django.apps import apps
from django.core.cache import cache
from django.test import TestCase

from .models import RulePage


class RulePageTests(TestCase):
    """Boshlang'ich 11 sahifani 0002-migratsiya test bazasiga ham yuklaydi."""

    def setUp(self):
        cache.clear()

    def test_seed_is_complete_in_every_language(self):
        self.assertEqual(RulePage.objects.count(), 11)
        for page in RulePage.objects.all():
            for lang in ('uz_latn', 'uz_cyrl', 'ru', 'en'):
                for field in ('menu', 'title', 'content'):
                    self.assertTrue(getattr(page, f'{field}_{lang}'), f'{page.slug}: {field}_{lang}')

    def test_seed_does_not_overwrite_admin_edits(self):
        RulePage.objects.filter(slug='taqrizlash').update(title_ru='Изменено')
        import_module('apps.rules.migrations.0002_load_einfolib_rules').load(apps, None)
        self.assertEqual(RulePage.objects.count(), 11)
        self.assertEqual(RulePage.objects.get(slug='taqrizlash').title_ru, 'Изменено')

    def test_menu_is_ordered_and_refreshed_after_edit(self):
        menu = self.client.get('/api/rules/').json()
        self.assertEqual(menu[0]['slug'], 'ochiq-foydalanish')
        self.assertEqual(set(menu[0]['menu']), {'uz-latn', 'uz-cyrl', 'ru', 'en'})
        page = RulePage.objects.get(slug='ochiq-foydalanish')
        page.is_published = False
        page.save()
        self.assertEqual(len(self.client.get('/api/rules/').json()), 10)
        self.assertEqual(self.client.get('/api/rules/ochiq-foydalanish/').status_code, 404)

    def test_empty_language_falls_back_to_uzbek_latin(self):
        RulePage.objects.create(title_uz_latn='Yangi qoida', content_uz_latn='<p>Matn</p>', title_ru='Новое')
        data = self.client.get('/api/rules/yangi-qoida/').json()
        self.assertEqual(data['title']['ru'], 'Новое')
        self.assertEqual(data['menu']['ru'], 'Новое')
        self.assertEqual(data['title']['en'], 'Yangi qoida')
        self.assertEqual(data['content']['en'], '<p>Matn</p>')

    def test_same_title_gets_unique_slug(self):
        slugs = [RulePage.objects.create(title_uz_latn='Bir xil').slug for _ in range(2)]
        self.assertEqual(slugs, ['bir-xil', 'bir-xil-2'])
