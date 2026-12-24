from django.conf import settings
from django.contrib import admin
from django.utils.html import format_html

from .models import RulePage


@admin.register(RulePage)
class RulePageAdmin(admin.ModelAdmin):
    list_display       = ('title_uz_latn', 'order', 'is_published', 'languages', 'site_link', 'updated_at')
    list_editable      = ('order', 'is_published')
    list_filter        = ('is_published',)
    search_fields      = ('slug', 'title_uz_latn', 'title_uz_cyrl', 'title_ru', 'title_en')
    readonly_fields    = ('site_link', 'created_at', 'updated_at')
    save_on_top        = True

    fieldsets = (
        ('Asosiy', {
            'fields': ('slug', 'order', 'is_published', 'site_link'),
        }),
        ("O‘zbekcha (lotin) — majburiy", {
            'fields': ('menu_uz_latn', 'title_uz_latn', 'content_uz_latn'),
        }),
        ('Ўзбекча (кирилл)', {
            'fields': ('menu_uz_cyrl', 'title_uz_cyrl', 'content_uz_cyrl'),
            'classes': ('collapse',),
        }),
        ('Русский', {
            'fields': ('menu_ru', 'title_ru', 'content_ru'),
            'classes': ('collapse',),
        }),
        ('English', {
            'fields': ('menu_en', 'title_en', 'content_en'),
            'classes': ('collapse',),
        }),
        ('Vaqt', {
            'fields': ('created_at', 'updated_at'),
            'classes': ('collapse',),
        }),
    )

    def get_changeform_initial_data(self, request):
        """Yangi sahifa menyu oxiriga qo'shiladi."""
        last = RulePage.objects.order_by('-order').values_list('order', flat=True).first()
        return {'order': 0 if last is None else last + 1, **super().get_changeform_initial_data(request)}

    @admin.display(description="To'ldirilgan tillar")
    def languages(self, obj):
        filled = [
            label for label, value in (
                ("O‘z", obj.content_uz_latn), ('Ўз', obj.content_uz_cyrl),
                ('Ру', obj.content_ru), ('En', obj.content_en),
            ) if value
        ]
        return ' · '.join(filled) or '—'

    @admin.display(description='Saytda')
    def site_link(self, obj):
        if not obj.slug or not obj.is_published:
            return '—'
        return format_html('<a href="{}/rules/{}" target="_blank">Ochish ↗</a>',
                           settings.SITE_URL.rstrip('/'), obj.slug)
