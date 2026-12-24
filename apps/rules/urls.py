from rest_framework.routers import DefaultRouter

from .views import RulePageViewSet


router = DefaultRouter()
router.register('rules', RulePageViewSet, basename='rule')

urlpatterns = router.urls
