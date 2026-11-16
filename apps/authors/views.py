from django.db.models import Count, IntegerField, Q, Sum, Value
from django.db.models.functions import Coalesce
from rest_framework import viewsets, filters
from rest_framework.decorators import action
from rest_framework.parsers import MultiPartParser, FormParser, JSONParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from django_filters.rest_framework import DjangoFilterBackend
from django.conf import settings

from .models import Author
from .serializers import AuthorListSerializer, AuthorDetailSerializer
from utils.request_ip import client_ip
from utils.search import FoldedSearchFilter
from utils.cache import CachedListMixin, cached_action, NS_AUTHORS


# «Mualliflar» sahifasidagi tashkilot chiplari — tashkilot nomidan aniqlanadi
ORG_GROUPS = {
    'national': r'milliy kutubxona',
    'regional': r'viloyat|axborot-kutubxona markaz|axborot-resurs markaz',
    'higher':   r'universitet|institut|akademiya|magistr|университет|институт|академи',
    'foreign':  r'россий|moskva|москв|kazakh|qozog.iston|казахстан|kyrgyz|tojikiston',
}

_PUBLISHED = Q(articles__issue__isnull=False)


def published_authors():
    """Kamida bitta chop etilgan maqolasi bor mualliflar + hisoblar (bitta so'rovda)."""
    return (
        Author.objects
        .annotate(
            n_articles=Count('articles', filter=_PUBLISHED, distinct=True),
            n_views=Coalesce(Sum('articles__views', filter=_PUBLISHED), Value(0),
                             output_field=IntegerField()),
        )
        .filter(n_articles__gt=0)
    )


class AuthorViewSet(CachedListMixin, viewsets.ReadOnlyModelViewSet):
    """
    Profil egalari — kamida bitta maqolasi jurnalda chop etilgan mualliflar
    (Telegram bot, qo'lda yoki PDF parser orqali). AI ajratgan ismlar profil olmaydi.

    Ro'yxat serverda sahifalanadi (?page=, ?page_size=), saralanadi
    (?ordering=name | -n_articles | -n_views) va tashkilot guruhi bo'yicha
    filtrlanadi (?org_group=national|regional|higher|foreign).
    """
    filter_backends  = [DjangoFilterBackend, FoldedSearchFilter, filters.OrderingFilter]
    search_fields    = ['name', 'org', 'role']
    ordering_fields  = ['name', 'n_articles', 'n_views']
    ordering         = ['name']
    lookup_field     = 'slug'
    cache_namespace  = NS_AUTHORS

    def get_queryset(self):
        qs = published_authors()
        group = ORG_GROUPS.get(self.request.query_params.get('org_group', ''))
        if group:
            qs = qs.filter(org__iregex=group)
        return qs

    def filter_queryset(self, queryset):
        qs = super().filter_queryset(queryset)
        # Teng qiymatlarda tartib barqaror bo'lsin (sahifalar orasida takrorlanmasin)
        order = list(qs.query.order_by) or ['name']
        return qs.order_by(*order, 'name', 'id')

    @action(detail=False, url_path='summary')
    @cached_action(namespace=NS_AUTHORS, ttl=300)
    def summary(self, request):
        """GET /api/authors/summary/ — sarlavha ostidagi raqamlar va tashkilot chiplari."""
        base = published_authors()
        orgs = (Author.objects.filter(pk__in=base.values('pk')).exclude(org='')
                .values('org').distinct().count())
        groups = {key: base.filter(org__iregex=rx).count() for key, rx in ORG_GROUPS.items()}
        return Response({'total': base.count(), 'orgs': orgs, 'groups': groups})

    def get_serializer_class(self):
        if self.action == 'retrieve':
            return AuthorDetailSerializer
        return AuthorListSerializer

    def get_object(self):
        """
        Slug bo'yicha topadi. Topilmasa — eski (birlashtirilgan) manzillar
        orasidan qidiradi, shunda eski havolalar 404 bermaydi.
        """
        from django.http import Http404
        from .models import AuthorAlias

        try:
            return super().get_object()
        except Http404:
            slug = self.kwargs.get(self.lookup_field)
            alias = (
                AuthorAlias.objects
                .select_related('author')
                .filter(slug=slug)
                .first()
            )
            if alias is None:
                raise
            return alias.author

    def retrieve(self, request, *args, **kwargs):
        instance = self.get_object()
        self._unique_view(request, instance)
        serializer = self.get_serializer(instance, context={'request': request})
        return Response(serializer.data)

    @staticmethod
    def _unique_view(request, author):
        """Bir IP+author 24 soatda 1 marta hisoblanadi."""
        from django.core.cache import cache
        ip = client_ip(request)
        key = f'aview:{author.pk}:{ip}'
        if cache.add(key, 1, timeout=86400):
            author.increment_profile_views()

    # ── Bot endpoints ─────────────────────────────────────────────────────────

    @action(detail=False, methods=['get'], url_path='by-telegram',
            permission_classes=[AllowAny])
    def by_telegram(self, request):
        """GET /api/authors/by-telegram/?chat_id=…&secret=…"""
        if request.query_params.get('secret') != settings.BOT_SECRET:
            return Response({'error': 'Forbidden'}, status=403)
        chat_id = request.query_params.get('chat_id', '')
        if not chat_id:
            return Response({'error': 'chat_id talab etiladi'}, status=400)
        try:
            author = Author.objects.get(telegram_chat_id=int(chat_id))
        except (Author.DoesNotExist, ValueError):
            return Response({'error': 'Muallif topilmadi'}, status=404)
        return Response(AuthorDetailSerializer(author, context={'request': request}).data)

    @action(detail=False, methods=['patch'], url_path='update-profile',
            parser_classes=[MultiPartParser, FormParser, JSONParser],
            permission_classes=[AllowAny])
    def update_profile(self, request):
        """PATCH /api/authors/update-profile/?chat_id=…&secret=…"""
        secret  = request.data.get('secret') or request.query_params.get('secret', '')
        chat_id = request.data.get('chat_id') or request.query_params.get('chat_id', '')

        if secret != settings.BOT_SECRET:
            return Response({'error': 'Forbidden'}, status=403)
        if not chat_id:
            return Response({'error': 'chat_id talab etiladi'}, status=400)

        try:
            author = Author.objects.get(telegram_chat_id=int(chat_id))
        except (Author.DoesNotExist, ValueError):
            return Response({'error': 'Muallif topilmadi'}, status=404)

        # Ruxsat berilgan matn maydonlari
        for field in ('name', 'bio', 'org', 'degree'):
            if field in request.data:
                setattr(author, field, request.data[field])

        # Rasm
        if 'avatar' in request.FILES:
            author.avatar = request.FILES['avatar']

        author.save()
        return Response(
            AuthorDetailSerializer(author, context={'request': request}).data
        )
