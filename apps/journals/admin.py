from django.contrib import admin
from .models import Journal, Issue


class IssueInline(admin.TabularInline):
    model  = Issue
    extra  = 0
    fields = ('number', 'year', 'volume', 'date_label', 'palette', 'pdf_file', 'is_current', 'is_upcoming')


@admin.register(Journal)
class JournalAdmin(admin.ModelAdmin):
    list_display = ('title',)
    inlines      = [IssueInline]


@admin.register(Issue)
class IssueAdmin(admin.ModelAdmin):
    list_display  = ('__str__', 'year', 'has_pdf', 'total_pages', 'views',
                     'is_current', 'is_upcoming', 'article_count')
    list_filter   = ('year', 'is_current', 'is_upcoming')
    list_editable = ('is_current', 'is_upcoming')
    readonly_fields = ('views',)

    fieldsets = (
        ('Asosiy', {
            'fields': ('journal', 'number', 'year', 'volume', 'date_label', 'palette'),
        }),
        ('Fayllar', {
            'fields': ('cover_image', 'pdf_file'),
        }),
        ('Son sahifasi', {
            'fields': ('editorial_note', 'editor_name', 'total_pages'),
            'description': "Bu maydonlar saytdagi son sahifasida muqova yonida chiqadi.",
        }),
        ('Holat', {
            'fields': ('is_current', 'is_upcoming', 'views'),
        }),
    )

    @admin.display(description='PDF', boolean=True)
    def has_pdf(self, obj):
        return bool(obj.pdf_file)
