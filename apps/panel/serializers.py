from rest_framework import serializers
from apps.articles.models import Article, ArticleSubmission, Category, ParsedArticle
from apps.authors.models import Author
from apps.journals.models import Issue


def _abs_url(field, context):
    """ImageField/FileField -> absolute URL (request bor bo'lsa) yoki None."""
    if not field:
        return None
    request = context.get('request') if context else None
    return request.build_absolute_uri(field.url) if request else field.url


def _storage_url(name, context):
    """Saqlangan fayl yo'li (str) -> absolute URL yoki None."""
    if not name:
        return None
    from django.core.files.storage import default_storage
    url = default_storage.url(name)
    request = context.get('request') if context else None
    return request.build_absolute_uri(url) if request else url


class AdminAuthorSerializer(serializers.ModelSerializer):
    article_count = serializers.SerializerMethodField()
    avatar_url    = serializers.SerializerMethodField()
    is_incomplete = serializers.SerializerMethodField()

    def get_article_count(self, obj):
        return obj.articles.count()

    def get_avatar_url(self, obj):
        return _abs_url(obj.avatar, self.context)

    def get_is_incomplete(self, obj) -> bool:
        """Figma: «To'liqsiz profil» — tashkilot yoki ORCID kiritilmagan."""
        return not (obj.org and obj.orcid)

    class Meta:
        model  = Author
        fields = (
            'id', 'name', 'slug', 'initials', 'role', 'org', 'degree', 'bio',
            'orcid', 'email', 'scopus_id',
            'avatar_idx', 'avatar_url', 'source',
            'telegram_chat_id', 'telegram_username',
            'article_count', 'is_incomplete', 'created_at',
        )
        read_only_fields = (
            'id', 'slug', 'created_at', 'source',
            'telegram_chat_id', 'telegram_username',
        )


class AuthorMatchSerializer(serializers.ModelSerializer):
    """Dedup uchun mavjud (qo'lda/parser) profil — admin rasm+ma'lumot bilan ko'radi."""
    article_count = serializers.SerializerMethodField()
    avatar_url    = serializers.SerializerMethodField()

    def get_article_count(self, obj):
        return obj.articles.count()

    def get_avatar_url(self, obj):
        return _abs_url(obj.avatar, self.context)

    class Meta:
        model  = Author
        fields = (
            'id', 'name', 'slug', 'initials', 'role', 'org', 'degree', 'bio',
            'avatar_idx', 'avatar_url', 'source', 'article_count',
        )


class ParsedArticleSerializer(serializers.ModelSerializer):
    article_pdf_url = serializers.SerializerMethodField()
    photo_url       = serializers.SerializerMethodField()
    authors         = serializers.SerializerMethodField()
    article_slug    = serializers.SerializerMethodField()

    def get_article_pdf_url(self, obj):
        return _abs_url(obj.article_pdf, self.context)

    def get_photo_url(self, obj):
        return _abs_url(obj.photo, self.context)

    def get_article_slug(self, obj):
        return obj.article.slug if obj.article else None

    def get_authors(self, obj) -> list:
        """
        Mundarijadagi «A, B» qatori alohida mualliflarga bo'linadi; har biriga
        parser topgan lavozim/rasm va mos (qo'lda/parser) profillar beriladi.
        """
        from .dedup import author_candidates, parsed_authors
        out = []
        for i, a in enumerate(parsed_authors(obj)):
            cands = author_candidates(a['name'])
            out.append({
                'index':     i,
                'name':      a['name'],
                'info':      a['info'],
                'photo_url': _storage_url(a['photo'], self.context),
                'matches':   AuthorMatchSerializer(cands, many=True, context=self.context).data,
            })
        return out

    class Meta:
        model  = ParsedArticle
        fields = (
            'id', 'order', 'section', 'title', 'author_name', 'extra_info',
            'start_page', 'end_page', 'status',
            'article_pdf_url', 'photo_url', 'authors',
            'article_id', 'article_slug', 'created_at',
        )
        read_only_fields = (
            'id', 'order', 'start_page', 'end_page', 'status',
            'article_pdf_url', 'photo_url', 'authors',
            'article_id', 'article_slug', 'created_at',
        )


class AdminArticleInIssueSerializer(serializers.ModelSerializer):
    category_name = serializers.SerializerMethodField()
    authors_label = serializers.SerializerMethodField()

    def get_category_name(self, obj):
        return obj.category.name if obj.category else None

    def get_authors_label(self, obj):
        return ', '.join(obj.all_author_names)

    class Meta:
        model  = Article
        fields = (
            'id', 'title', 'slug', 'year', 'quarter',
            'pages', 'page_start', 'page_end', 'views',
            'min_read', 'authors_label', 'category_name', 'published_at',
        )


class AdminSubmissionSerializer(serializers.ModelSerializer):
    author_name      = serializers.SerializerMethodField()
    authors_list     = serializers.SerializerMethodField()
    keywords_list    = serializers.SerializerMethodField()
    article_id       = serializers.SerializerMethodField()
    article_title    = serializers.SerializerMethodField()
    article_slug     = serializers.SerializerMethodField()
    article_category = serializers.SerializerMethodField()
    article_issue    = serializers.SerializerMethodField()
    article_ai_ready = serializers.SerializerMethodField()
    source_file_url  = serializers.SerializerMethodField()
    image_url        = serializers.SerializerMethodField()
    file_name        = serializers.SerializerMethodField()
    file_size        = serializers.SerializerMethodField()
    author           = serializers.SerializerMethodField()
    article_pages    = serializers.SerializerMethodField()

    def get_article_ai_ready(self, obj) -> bool:
        return bool(obj.article and obj.article.llm_document_id)

    def get_file_name(self, obj):
        import os
        return os.path.basename(obj.source_file.name) if obj.source_file else None

    def get_file_size(self, obj):
        if not obj.source_file:
            return None
        try:
            return obj.source_file.size
        except (OSError, ValueError):
            return None

    def get_author(self, obj):
        a = obj.author
        if not a:
            return None
        return {
            'id': str(a.id), 'name': a.name, 'slug': a.slug, 'initials': a.initials,
            'role': a.role, 'org': a.org, 'avatar_idx': a.avatar_idx,
            'avatar_url': self._abs(a.avatar), 'telegram_username': a.telegram_username,
        }

    def get_article_pages(self, obj):
        if obj.article and (obj.article.page_start or obj.article.page_end):
            return {'start': obj.article.page_start, 'end': obj.article.page_end}
        return None

    def get_author_name(self, obj):
        return obj.author.name if obj.author else (obj.tg_name or 'Noma\'lum')

    def get_authors_list(self, obj):
        return obj.authors_list

    def get_keywords_list(self, obj):
        return obj.keywords_list

    def get_article_id(self, obj):
        return str(obj.article.id) if obj.article else None

    def get_article_title(self, obj):
        return obj.article.title if obj.article else None

    def get_article_slug(self, obj):
        return obj.article.slug if obj.article else None

    def get_article_category(self, obj):
        if obj.article and obj.article.category:
            return {'id': str(obj.article.category.id), 'name': obj.article.category.name}
        return None

    def get_article_issue(self, obj):
        if obj.article and obj.article.issue:
            i = obj.article.issue
            return {'id': str(i.id), 'volume': i.volume, 'number': i.number,
                    'year': i.year, 'label': i.date_label}
        return None

    def _abs(self, field):
        if not field:
            return None
        request = self.context.get('request')
        return request.build_absolute_uri(field.url) if request else field.url

    def get_source_file_url(self, obj):
        return self._abs(obj.source_file)

    def get_image_url(self, obj):
        return self._abs(obj.image)

    class Meta:
        model  = ArticleSubmission
        fields = (
            'id', 'chat_id', 'tg_name', 'tg_username',
            'title', 'keywords', 'keywords_list', 'abstract', 'references', 'note',
            'udk', 'org', 'preview_html',
            'extracted_authors', 'authors_list', 'ai_filled',
            'status', 'reject_reason', 'created_at', 'submitted_at',
            'author_name', 'author',
            'article_id', 'article_title', 'article_slug',
            'article_category', 'article_issue', 'article_ai_ready',
            'article_pages',
            'source_file_url', 'image_url', 'file_name', 'file_size',
        )


class AdminCategorySerializer(serializers.ModelSerializer):
    class Meta:
        model  = Category
        fields = ('id', 'name', 'slug')
        read_only_fields = ('id', 'slug')


class AdminIssueSerializer(serializers.ModelSerializer):
    journal_title   = serializers.SerializerMethodField()
    article_count   = serializers.SerializerMethodField()
    cover_image_url = serializers.SerializerMethodField()
    pdf_file_url    = serializers.SerializerMethodField()

    def get_journal_title(self, obj):
        return obj.journal.title if obj.journal else None

    def get_article_count(self, obj):
        return obj.articles.count()

    def get_cover_image_url(self, obj):
        if not obj.cover_image:
            return None
        request = self.context.get('request')
        return request.build_absolute_uri(obj.cover_image.url) if request else obj.cover_image.url

    def get_pdf_file_url(self, obj):
        if not obj.pdf_file:
            return None
        request = self.context.get('request')
        return request.build_absolute_uri(obj.pdf_file.url) if request else obj.pdf_file.url

    pdf_size   = serializers.SerializerMethodField()

    def get_pdf_size(self, obj):
        if not obj.pdf_file:
            return None
        try:
            return obj.pdf_file.size
        except (OSError, ValueError):
            return None

    # PDF parser holati: ro'yxat ko'rinishida annotate qilinadi (N+1 bo'lmasin),
    # bitta son uchun to'g'ridan-to'g'ri hisoblanadi.
    parsed_pending = serializers.SerializerMethodField()
    parsed_total   = serializers.SerializerMethodField()

    def get_parsed_pending(self, obj) -> int:
        v = getattr(obj, '_parsed_pending', None)
        return v if v is not None else obj.parsed_articles.filter(status='pending').count()

    def get_parsed_total(self, obj) -> int:
        v = getattr(obj, '_parsed_total', None)
        return v if v is not None else obj.parsed_articles.count()

    class Meta:
        model  = Issue
        fields = (
            'id', 'journal', 'journal_title',
            'volume', 'number', 'year', 'date_label',
            'palette', 'is_current', 'is_upcoming',
            'total_pages', 'views', 'editorial_note', 'editor_name',
            'article_count', 'cover_image_url', 'pdf_file_url', 'pdf_size',
            'parsed_pending', 'parsed_total', 'created_at',
        )
        read_only_fields = ('id', 'created_at', 'journal_title', 'article_count', 'views',
                            'cover_image_url', 'pdf_file_url', 'pdf_size',
                            'parsed_pending', 'parsed_total')


class AdminArticleEditSerializer(serializers.ModelSerializer):
    """Admin panel: bitta maqolani tahrirlash sahifasi (GET javobi)."""
    authors         = serializers.SerializerMethodField()
    author_names    = serializers.SerializerMethodField()
    keywords        = serializers.SerializerMethodField()
    category        = serializers.SerializerMethodField()
    issue           = serializers.SerializerMethodField()
    source_file_url = serializers.SerializerMethodField()
    file_name       = serializers.SerializerMethodField()

    def get_authors(self, obj) -> list:
        ordered = obj.authors.all().order_by('articleauthor__order')
        return AdminAuthorBriefSerializer(ordered, many=True, context=self.context).data

    def get_author_names(self, obj) -> list:
        return obj.author_names_list

    def get_keywords(self, obj) -> str:
        return ', '.join(obj.keywords.order_by('name').values_list('name', flat=True))

    def get_category(self, obj):
        return {'id': str(obj.category.id), 'name': obj.category.name} if obj.category else None

    def get_issue(self, obj):
        i = obj.issue
        if not i:
            return None
        return {'id': str(i.id), 'number': i.number, 'year': i.year, 'volume': i.volume}

    def get_source_file_url(self, obj):
        return _abs_url(obj.source_file, self.context)

    def get_file_name(self, obj):
        import os
        return os.path.basename(obj.source_file.name) if obj.source_file else None

    class Meta:
        model  = Article
        fields = (
            'id', 'title', 'slug', 'excerpt', 'references', 'udk', 'language',
            'page_start', 'page_end', 'pages', 'views',
            'authors', 'author_names', 'keywords', 'category', 'issue',
            'source_file_url', 'file_name', 'published_at',
        )


class AdminAuthorBriefSerializer(serializers.ModelSerializer):
    """Muallif tanlagich (qidiruv natijasi va tanlangan qator) uchun qisqa profil."""
    article_count = serializers.SerializerMethodField()
    avatar_url    = serializers.SerializerMethodField()
    is_telegram   = serializers.SerializerMethodField()

    def get_article_count(self, obj) -> int:
        v = getattr(obj, '_article_count', None)
        return v if v is not None else obj.articles.count()

    def get_avatar_url(self, obj):
        return _abs_url(obj.avatar, self.context)

    def get_is_telegram(self, obj) -> bool:
        return obj.telegram_chat_id is not None

    class Meta:
        model  = Author
        fields = (
            'id', 'name', 'slug', 'initials', 'role', 'org',
            'avatar_idx', 'avatar_url', 'source', 'article_count', 'is_telegram',
        )
