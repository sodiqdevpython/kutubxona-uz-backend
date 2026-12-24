from rest_framework import serializers

from .models import RulePage


class RulePageListSerializer(serializers.ModelSerializer):
    """Menyu uchun — matnsiz. Qiymatlar til bo'yicha: {'uz-latn': …, 'uz-cyrl': …, 'ru': …, 'en': …}."""
    menu = serializers.DictField(source='menu_titles', child=serializers.CharField(), read_only=True)

    class Meta:
        model  = RulePage
        fields = ('slug', 'menu')


class RulePageDetailSerializer(RulePageListSerializer):
    title   = serializers.DictField(source='titles',   child=serializers.CharField(), read_only=True)
    content = serializers.DictField(source='contents', child=serializers.CharField(), read_only=True)

    class Meta(RulePageListSerializer.Meta):
        fields = RulePageListSerializer.Meta.fields + ('title', 'content', 'updated_at')
