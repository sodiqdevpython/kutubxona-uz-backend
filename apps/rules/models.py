from django.db import models
from slugify import slugify
from tinymce.models import HTMLField

from utils.models import BaseModel

# Model maydoni qo'shimchasi → frontend til kodi (LangContext.tsx dagi `Lang`)
LANGS = {
    'uz_latn': 'uz-latn',
    'uz_cyrl': 'uz-cyrl',
    'ru':      'ru',
    'en':      'en',
}


class RulePage(BaseModel):
    """
    Saytdagi «Jurnal haqida → Qoidalar» ro'yxatining bitta sahifasi (Django admin'dan boshqariladi).

    Har til uchun alohida menyu nomi, sarlavha va matn bor. Lotincha o'zbekcha majburiy;
    boshqa til bo'sh qoldirilsa saytda o'rniga lotincha matn ko'rsatiladi.
    """
    slug = models.SlugField(
        max_length=200, unique=True, blank=True, verbose_name='Manzil (URL)',
        help_text="Sahifa manzili: /rules/<manzil>. Bo'sh qoldirilsa sarlavhadan yasaladi.",
    )
    order = models.PositiveIntegerField(default=0, db_index=True, verbose_name='Tartib',
                                        help_text='Menyudagi tartib: kichigi yuqorida.')
    is_published = models.BooleanField(default=True, verbose_name="Saytda ko'rinsin")

    menu_uz_latn    = models.CharField(max_length=200, blank=True, verbose_name='Menyudagi nomi',
                                       help_text="Bo'sh bo'lsa sarlavha ishlatiladi.")
    title_uz_latn   = models.CharField(max_length=300, verbose_name='Sarlavha')
    content_uz_latn = HTMLField(blank=True, verbose_name='Matn')

    menu_uz_cyrl    = models.CharField(max_length=200, blank=True, verbose_name='Menyudagi nomi')
    title_uz_cyrl   = models.CharField(max_length=300, blank=True, verbose_name='Sarlavha')
    content_uz_cyrl = HTMLField(blank=True, verbose_name='Matn')

    menu_ru    = models.CharField(max_length=200, blank=True, verbose_name='Menyudagi nomi')
    title_ru   = models.CharField(max_length=300, blank=True, verbose_name='Sarlavha')
    content_ru = HTMLField(blank=True, verbose_name='Matn')

    menu_en    = models.CharField(max_length=200, blank=True, verbose_name='Menyudagi nomi')
    title_en   = models.CharField(max_length=300, blank=True, verbose_name='Sarlavha')
    content_en = HTMLField(blank=True, verbose_name='Matn')

    class Meta:
        verbose_name        = 'Qoida sahifasi'
        verbose_name_plural = 'Qoidalar'
        ordering            = ['order', 'created_at']

    def __str__(self):
        return self.title_uz_latn

    def save(self, *args, **kwargs):
        if not self.slug:
            base = slugify(self.title_uz_latn, max_length=180) or 'qoida'
            slug, n = base, 1
            while RulePage.objects.filter(slug=slug).exclude(pk=self.pk).exists():
                n += 1
                slug = f'{base}-{n}'
            self.slug = slug
        super().save(*args, **kwargs)

    # ── Tillar bo'yicha qiymatlar (bo'sh til → lotincha) ─────────────────────
    def titles(self) -> dict[str, str]:
        return {code: getattr(self, f'title_{f}') or self.title_uz_latn for f, code in LANGS.items()}

    def menu_titles(self) -> dict[str, str]:
        fallback = self.menu_uz_latn or self.title_uz_latn
        return {
            code: getattr(self, f'menu_{f}') or getattr(self, f'title_{f}') or fallback
            for f, code in LANGS.items()
        }

    def contents(self) -> dict[str, str]:
        return {code: getattr(self, f'content_{f}') or self.content_uz_latn for f, code in LANGS.items()}
