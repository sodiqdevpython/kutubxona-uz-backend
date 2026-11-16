from django.db import models
from utils.models import BaseModel
from utils.validators import validate_document, validate_image


class Journal(BaseModel):
    title = models.CharField(max_length=200, default='Kutubxona', verbose_name='Jurnal nomi')

    class Meta:
        verbose_name        = 'Jurnal'
        verbose_name_plural = 'Jurnallar'

    def __str__(self):
        return self.title


class Issue(BaseModel):
    journal     = models.ForeignKey(Journal, on_delete=models.CASCADE, related_name='issues', verbose_name='Jurnal')
    # Yil ichidagi tartib (2026-yil 3-son → 3); `number` — umumiy tartib raqami (№ 71)
    volume      = models.PositiveIntegerField(verbose_name='Yildagi son')
    number      = models.PositiveIntegerField(verbose_name='Son (umumiy №)')
    year        = models.PositiveIntegerField(verbose_name='Yil')
    date_label  = models.CharField(max_length=100, blank=True, verbose_name='Sana (ko\'rinishi)')
    palette     = models.PositiveSmallIntegerField(default=0, verbose_name='Rang palitasi (0–5)')
    is_current  = models.BooleanField(default=False, verbose_name='Joriy son')
    is_upcoming = models.BooleanField(default=False, verbose_name='Tayyorlanmoqda')
    cover_image = models.ImageField(
        upload_to='journals/covers/%Y/', null=True, blank=True,
        validators=[validate_image],
        verbose_name='Muqova rasmi (ixtiyoriy)',
        help_text='Yuklanmasa, palette ranglari asosida default cover ko\'rsatiladi.'
    )
    # ── Son sahifasi uchun (Figma: «Jurnal arxiv detail») ──────────────────
    editorial_note = models.TextField(
        blank=True, verbose_name="Tahririyat so'zi",
        help_text="Son sahifasida muqova yonida chiqadigan kirish matni.",
    )
    editor_name = models.CharField(
        max_length=200, blank=True, verbose_name='Bosh muharrir',
        help_text="Masalan: f.f.d. N. Qodirova",
    )
    total_pages = models.PositiveIntegerField(
        default=0, verbose_name='Hajmi (bet)',
    )
    views = models.PositiveIntegerField(default=0, verbose_name="Ko'rishlar")

    pdf_file = models.FileField(
        upload_to='journals/pdfs/%Y/', null=True, blank=True,
        validators=[validate_document],
        verbose_name='PDF fayl (to\'liq son)',
        help_text='Jurnal sonining to\'liq PDF nusxasi. Yuklansa, son sahifasida ochiladi.'
    )

    class Meta:
        verbose_name        = 'Jurnal soni'
        verbose_name_plural = 'Jurnal sonlari'
        ordering            = ['-year', '-number']
        unique_together     = [('journal', 'volume', 'number')]

    def __str__(self):
        return f'{self.journal.title} — № {self.number} ({self.year}-yil {self.volume}-son)'

    @property
    def article_count(self):
        return self.articles.count()
