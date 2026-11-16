"""
Muallif moslashtirish (dedup) — parser/qo'lda kelgan ism familiya bo'yicha
mavjud profillarni qidiradi.

Qoida (foydalanuvchi tasdiqlagan): faqat QO'LDA/PARSER orqali yaratilgan profillar
(telegram_chat_id IS NULL) nomzod bo'la oladi. Telegram profillari bot egaligida
qoladi va parser maqolasi ularga biriktirilmaydi.
"""
import re

from apps.authors.models import Author
from utils.journal_parser import normalize, split_author_names, surname_token

__all__ = ['author_candidates', 'parsed_authors', 'split_author_names']


def author_candidates(name: str, include_telegram: bool = False) -> list[Author]:
    """Ism familiyaga mos (qo'lda/parser) mualliflar ro'yxati.

    Moslik: to'liq ism normalizatsiya bo'yicha teng YOKI familiya bo'lagi teng.
    To'liq mos kelganlar ro'yxat boshida turadi. `include_telegram` — qo'lda
    tahrirlashda Telegram profillari ham nomzod bo'ladi (parserda emas).
    """
    name = (name or '').strip()
    if not name:
        return []

    target_norm    = normalize(name)
    target_surname = normalize(surname_token(name))
    if not target_norm:
        return []

    exact, by_surname = [], []
    qs = Author.objects.order_by('name')
    if not include_telegram:
        qs = qs.filter(telegram_chat_id__isnull=True)
    for a in qs:
        a_norm = normalize(a.name)
        if a_norm == target_norm:
            exact.append(a)
        elif target_surname and target_surname == normalize(surname_token(a.name)):
            by_surname.append(a)
    return exact + by_surname


def parsed_authors(pa) -> list[dict]:
    """
    ParsedArticle → [{name, info, photo}] — har bir muallif alohida.

    Parser har muallif uchun lavozim va rasmni `authors_meta` ga yozadi. Eski
    nomzodlarda (yoki admin ismni tahrirlaganda) faqat birinchi muallifga
    umumiy `extra_info` / `photo` beriladi.
    """
    names = split_author_names(pa.author_name)
    metas = [m for m in (pa.authors_meta or []) if isinstance(m, dict)]
    by_norm = {normalize(m.get('name') or ''): m for m in metas}
    out = []
    for i, name in enumerate(names):
        meta = by_norm.get(normalize(name))
        if meta is None and len(metas) == len(names):
            meta = metas[i]
        if meta is None:
            meta = ({'info': pa.extra_info, 'photo': pa.photo.name if pa.photo else ''}
                    if i == 0 else {})
        out.append({
            'name':  re.sub(r'\s+', ' ', name).strip(),
            'info':  (meta.get('info') or '').strip(),
            'photo': meta.get('photo') or '',
        })
    return out
