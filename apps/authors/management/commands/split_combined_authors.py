"""
Bitta profilga qo'shilib qolgan mualliflarni ajratish.

Parser avval mundarijadagi «Sherbek NORMATOV, Dildora JO‘RAYEVA» qatorini bitta
profil qilib saqlardi. Bu buyruq shunday profillarni topadi va har bir ism uchun
alohida profil biriktiradi:
  • shu ismli (qo'lda/parser) profil bo'lsa — o'sha ishlatiladi;
  • bo'lmasa yangi profil yaratiladi. Lavozim va rasm maqolaning PDF'idan
    har bir muallifning o'z bylineidan qayta ajratiladi (topilmasa bo'sh qoladi).
Maqolalarda mualliflar tartibi saqlanadi, eski slug `AuthorAlias` ga yoziladi.

    python manage.py split_combined_authors            # faqat ko'rsatadi
    python manage.py split_combined_authors --apply    # o'zgartiradi
"""
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand
from django.db import transaction

from apps.articles.models import ArticleAuthor, ParsedArticle
from apps.authors.models import Author, AuthorAlias
from utils.journal_parser import normalize, split_author_names, surname_token


def _reextract(parsed: ParsedArticle, names: list[str]) -> dict:
    """Son PDF'idan har bir muallifning lavozimi va rasmi: {norm(name): {info, photo}}.

    Kesilgan maqola PDF'ida sarlavha qismi matn sifatida o'qilmaydi, shuning uchun
    sonning to'liq PDF'i va maqolaning boshlanish beti ishlatiladi.
    """
    import fitz
    from utils.journal_parser import (
        build_folio_map, export_clip_png_bytes, extract_meta, find_name_span,
    )

    issue = parsed.issue if parsed else None
    if not issue or not issue.pdf_file or not parsed.start_page:
        return {}
    try:
        issue.pdf_file.open('rb')
        raw = issue.pdf_file.read()
        issue.pdf_file.close()
    except OSError:
        return {}
    doc = fitz.open(stream=raw, filetype='pdf')
    try:
        idx = build_folio_map(doc).get(parsed.start_page)
        if idx is None:
            return {}
        base = {'idx': idx, 'bands': [(i,) for i in range(idx, min(idx + 2, doc.page_count))]}
        page_w, page_h = doc[0].rect.width, doc[0].rect.height
        surnames = [normalize(surname_token(n)) for n in names]
        spans = [find_name_span(doc, {**base, 'author': n}) for n in names]
        out, used = {}, []
        for j, name in enumerate(names):
            meta = extract_meta(
                doc, {**base, 'author': name}, page_w, page_h,
                stop_names=[s for t, s in enumerate(surnames) if t != j],
                others=[sp for t, sp in enumerate(spans) if t != j and sp],
            )
            photo = None
            pr = meta['photo_rect']
            if pr is not None and not any(pr[0] == u[0] and pr[1] == u[1] for u in used):
                used.append(pr)
                photo = export_clip_png_bytes(doc, pr[0], pr[1])
            out[normalize(name)] = {'info': meta['info'], 'photo': photo}
        return out
    finally:
        doc.close()


class Command(BaseCommand):
    help = "Vergul bilan birlashib qolgan muallif profillarini alohida profillarga ajratadi"

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true', help="O'zgarishlarni saqlash")

    def handle(self, *args, apply=False, **opts):
        combined = [a for a in Author.objects.filter(telegram_chat_id__isnull=True)
                    if len(split_author_names(a.name)) > 1]
        if not combined:
            self.stdout.write('Birlashib qolgan profil topilmadi.')
            return

        for author in combined:
            names = split_author_names(author.name)
            links = list(ArticleAuthor.objects.filter(author=author).select_related('article'))
            parsed = (ParsedArticle.objects.select_related('issue')
                      .filter(article_id__in=[l.article_id for l in links]).first())
            meta = _reextract(parsed, names)

            self.stdout.write(f'\n«{author.name}» ({len(links)} ta maqola)')
            plan = []
            for name in names:
                norm = normalize(name)
                existing = next((a for a in Author.objects.filter(telegram_chat_id__isnull=True)
                                 .exclude(pk=author.pk) if normalize(a.name) == norm), None)
                m = meta.get(norm, {})
                plan.append((name, existing, m))
                if existing:
                    self.stdout.write(f'  → mavjud profil: {existing.name} ({existing.slug})')
                else:
                    self.stdout.write(f'  → yangi profil: {name}'
                                      f"{' · rasm bor' if m.get('photo') else ''}"
                                      f"{' · lavozim: ' + m['info'][:70] if m.get('info') else ''}")

            if not apply:
                continue

            with transaction.atomic():
                targets = []
                for name, existing, m in plan:
                    target = existing
                    if target is None:
                        target = Author(source=author.source, name=name, bio=m.get('info') or '')
                        target.save()
                    changed = []
                    if not target.avatar and m.get('photo'):
                        target.avatar.save(f'{target.slug}.png', ContentFile(m['photo']), save=False)
                        changed.append('avatar')
                    if not target.bio and m.get('info'):
                        target.bio = m['info']
                        changed.append('bio')
                    if changed:
                        target.save(update_fields=[*changed, 'updated_at'])
                    targets.append(target)

                for link in links:
                    art = link.article
                    ordered = []
                    for a in art.authors.all().order_by('articleauthor__order'):
                        ordered.extend(targets if a.pk == author.pk else [a])
                    art.set_authors(ordered)

                AuthorAlias.objects.get_or_create(
                    slug=author.slug,
                    defaults={'author': targets[0], 'note': f'Ajratilgan: {author.name}'},
                )
                author.delete()
            self.stdout.write(self.style.SUCCESS('  ajratildi'))

        if apply:
            from utils.cache import bump_all
            bump_all()
        else:
            self.stdout.write('\nHech narsa o\'zgarmadi. Saqlash uchun: --apply')
