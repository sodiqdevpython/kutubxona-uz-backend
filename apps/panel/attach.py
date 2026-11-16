"""
Maqolani jurnal soniga biriktirish va mualliflar ro'yxatini qabul qilish
yordamchilari (admin panel).
"""
import json

from django.utils import timezone

from apps.articles.models import Article
from apps.authors.models import Author


def attach_to_issue(article: Article, issue) -> list[str]:
    """
    Maqolani songa biriktiradi (nashr sanasi, yil). Saqlamaydi —
    o'zgargan maydonlar ro'yxatini qaytaradi.
    """
    article.issue        = issue
    article.published_at = article.published_at or timezone.now().date()
    article.year         = issue.year
    return ['issue', 'published_at', 'year']


def parse_int(value) -> int | None:
    try:
        n = int(str(value).strip())
        return n if n > 0 else None
    except (TypeError, ValueError):
        return None


class AuthorsPayloadError(ValueError):
    pass


def _clean(value, limit: int) -> str:
    return str(value or '').strip()[:limit]


def parse_authors_payload(raw) -> list[dict] | None:
    """
    `authors` maydoni: JSON qator (multipart) yoki ro'yxat. Har element:
      {"id": "<uuid>"}                               — mavjud profil
      {"new": true, "name": "...", "role", "org"}    — yangi profil
      {"text": "Ism Familiya"}                       — profilsiz, faqat ism
    Maydon umuman berilmasa None qaytaradi (mualliflar o'zgarmaydi).
    """
    if raw is None:
        return None
    if isinstance(raw, str):
        raw = raw.strip()
        if not raw:
            return []
        try:
            raw = json.loads(raw)
        except ValueError as exc:
            raise AuthorsPayloadError("Mualliflar ro'yxati noto'g'ri (JSON)") from exc
    if not isinstance(raw, list):
        raise AuthorsPayloadError("Mualliflar ro'yxat ko'rinishida bo'lishi kerak")
    return [item for item in raw if isinstance(item, dict)]


def resolve_authors(items: list[dict], source: str = 'manual') -> tuple[list[Author], list[str]]:
    """
    Payload elementlarini profillar va profilsiz ismlarga aylantiradi.
    Yangi profillar shu yerda yaratiladi; noma'lum id xato beradi.
    """
    ids = [str(item['id']) for item in items if item.get('id')]
    found = {str(a.pk): a for a in Author.objects.filter(pk__in=ids)} if ids else {}

    profiles: list[Author] = []
    texts: list[str] = []
    for item in items:
        if item.get('id'):
            author = found.get(str(item['id']))
            if author is None:
                raise AuthorsPayloadError('Tanlangan muallif profili topilmadi')
            profiles.append(author)
        elif item.get('new'):
            name = _clean(item.get('name'), 200)
            if not name:
                continue
            author = Author(
                source=source, name=name,
                role=_clean(item.get('role'), 200),
                org=_clean(item.get('org'), 300),
                degree=_clean(item.get('degree'), 200),
                bio=str(item.get('bio') or '').strip(),
            )
            author.save()
            profiles.append(author)
        else:
            name = _clean(item.get('text') or item.get('name'), 200)
            if name:
                texts.append(name)
    return profiles, texts
