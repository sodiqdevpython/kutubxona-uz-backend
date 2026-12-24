from rest_framework import viewsets

from utils.cache import CachedListMixin, NS_RULES

from .models import RulePage
from .serializers import RulePageDetailSerializer, RulePageListSerializer


class RulePageViewSet(CachedListMixin, viewsets.ReadOnlyModelViewSet):
    """
    GET /api/rules/          — «Qoidalar» menyusi (sahifalanmaydi)
    GET /api/rules/<slug>/   — bitta qoida, barcha tillardagi matni bilan
    """
    queryset         = RulePage.objects.filter(is_published=True)
    lookup_field     = 'slug'
    pagination_class = None
    filter_backends  = []
    cache_namespace  = NS_RULES

    def get_serializer_class(self):
        return RulePageDetailSerializer if self.action == 'retrieve' else RulePageListSerializer
