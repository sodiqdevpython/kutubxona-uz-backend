import re

from django.db.models import Q
from django.utils import timezone
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.permissions import IsAuthenticated, AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer
from rest_framework_simplejwt.views import TokenObtainPairView
from django.conf import settings

from apps.articles.models import Article, ArticleSubmission, Category, Keyword, ParsedArticle
from apps.authors.models import Author
from apps.journals.models import Journal, Issue
from utils.request_ip import client_ip
from utils.search import search_q
from utils.text import repair_title, sentence_case
from utils.throttles import ClientIPThrottle
from utils.telegram import send_message as tg_send
from .serializers import (
    AdminAuthorSerializer,
    AdminArticleInIssueSerializer,
    AdminSubmissionSerializer,
    AdminIssueSerializer,
    AdminCategorySerializer,
    ParsedArticleSerializer,
)


class LoginThrottle(ClientIPThrottle):
    """Bitta IP dan login urinishlari soni (.env: LOGIN_RATE_LIMIT)."""
    scope = 'login'


# ── Ruxsat ────────────────────────────────────────────────────────────────────

class IsStaff(IsAuthenticated):
    """Faqat is_staff=True bo'lgan foydalanuvchilarga ruxsat."""
    def has_permission(self, request, view):
        return super().has_permission(request, view) and bool(request.user.is_staff)


# ── Auth ──────────────────────────────────────────────────────────────────────

class AdminTokenObtainPairSerializer(TokenObtainPairSerializer):
    def validate(self, attrs):
        data = super().validate(attrs)
        if not self.user.is_staff:
            raise AuthenticationFailed(
                'Faqat adminlar kirishiga ruxsat berilgan.',
                code='not_admin',
            )
        data['username'] = self.user.username
        data['is_superuser'] = self.user.is_superuser
        return data


class AdminLoginView(TokenObtainPairView):
    """
    POST /api/admin/auth/login/  {username, password}

    CAPTCHA-OFF: CAPTCHA vaqtincha o'chirilgan, himoya — IP bo'yicha chegara.
    """
    serializer_class = AdminTokenObtainPairSerializer
    throttle_classes = [LoginThrottle]

    def post(self, request, *args, **kwargs):
        # CAPTCHA-OFF:
        # from utils import captcha
        #
        # if captcha.is_enabled():
        #     token = (
        #         request.data.get('captcha_token')
        #         or request.data.get('captcha')
        #         or ''
        #     )
        #     ok, code = captcha.verify(token, client_ip(request))
        #     if not ok:
        #         return Response(
        #             {'detail': "Tekshiruvdan o'tmadingiz. Qaytadan urinib ko'ring.",
        #              'error': code},
        #             status=400,
        #         )

        return super().post(request, *args, **kwargs)


# CAPTCHA-OFF:
# class CaptchaConfigView(APIView):
#     """
#     GET /api/auth/captcha/
#     Frontend login sahifasi shu yerdan CAPTCHA sozlamasini oladi.
#     Maxfiy kalit BERILMAYDI.
#     """
#     authentication_classes = []
#     permission_classes     = [AllowAny]
#
#     def get(self, request):
#         from utils import captcha
#         return Response(captcha.public_config())


class AdminLogoutView(APIView):
    """
    POST /api/admin/auth/logout/  {refresh}

    Refresh tokenni qora ro'yxatga qo'shadi — o'g'irlangan bo'lsa ham
    boshqa ishlamaydi. Access token o'z muddatigacha amal qiladi
    (uni qisqartirish uchun ADMIN_ACCESS_LIFETIME_HOURS ni kamaytiring).
    """
    permission_classes = [IsStaff]

    def post(self, request):
        from rest_framework_simplejwt.exceptions import TokenError
        from rest_framework_simplejwt.tokens import RefreshToken

        raw = (request.data.get('refresh') or '').strip()
        if not raw:
            return Response({'error': 'refresh token kerak'}, status=400)
        try:
            RefreshToken(raw).blacklist()
        except TokenError:
            # Allaqachon bekor qilingan yoki muddati tugagan — muammo emas
            pass
        return Response({'ok': True})


class CurrentUserView(APIView):
    permission_classes = [IsStaff]

    def get(self, request):
        u = request.user
        first, last = (u.first_name or '').strip(), (u.last_name or '').strip()
        full  = f'{first} {last}'.strip() or u.username
        short = f'{first[0]}. {last}' if first and last else full
        initials = ''.join(p[0] for p in full.split()[:2]).upper() or u.username[:2].upper()
        return Response({
            'id': u.id, 'username': u.username,
            'email': u.email,
            'is_staff': u.is_staff, 'is_superuser': u.is_superuser,
            # Admin panel sidebar'i uchun
            'full_name':  full,
            'short_name': short,
            'initials':   initials,
            'role_label': 'Bosh muharrir' if u.is_superuser else 'Tahririyat',
        })


# ── Mualliflar ────────────────────────────────────────────────────────────────

class AdminAuthorListView(APIView):
    """
    GET /api/admin/authors/?offset=0&limit=20&search=…
    Telegram orqali submission yuborgan mualliflar + qo'lda/parser profillar.
    Pagination: offset/limit (infinite scroll uchun).
    """
    from rest_framework.parsers import MultiPartParser, FormParser, JSONParser
    parser_classes     = [MultiPartParser, FormParser, JSONParser]
    permission_classes = [IsStaff]

    DEFAULT_LIMIT = 20
    MAX_LIMIT     = 100

    def get(self, request):
        try:
            offset = max(0, int(request.query_params.get('offset', 0)))
        except (TypeError, ValueError):
            offset = 0
        try:
            limit = int(request.query_params.get('limit', self.DEFAULT_LIMIT))
        except (TypeError, ValueError):
            limit = self.DEFAULT_LIMIT
        limit = max(1, min(limit, self.MAX_LIMIT))

        from django.db.models import Case, IntegerField, When

        # Telegram orqali submission yuborganlar YOKI qo'lda/parser profillari
        base = (
            Author.objects
            .filter(
                Q(telegram_chat_id__isnull=False, submissions__isnull=False) |
                Q(telegram_chat_id__isnull=True)
            )
            .distinct()
        )
        incomplete_q = Q(org='') | Q(orcid='')

        # Figma filtr chiplari uchun hisoblar
        counts = {
            'all':        base.count(),
            'incomplete': base.filter(incomplete_q).count(),
            'telegram':   base.filter(telegram_chat_id__isnull=False).count(),
            'parser':     base.filter(source='parser').count(),
            'manual':     base.filter(source='manual').count(),
        }

        qs = base
        flt = (request.query_params.get('filter') or '').strip()
        if flt == 'incomplete':
            qs = qs.filter(incomplete_q)
        elif flt == 'telegram':
            qs = qs.filter(telegram_chat_id__isnull=False)
        elif flt in ('parser', 'manual', 'telegram_src'):
            qs = qs.filter(source='telegram' if flt == 'telegram_src' else flt)

        search = (request.query_params.get('search') or '').strip()
        if search:
            qs = qs.filter(search_q(search, ['name', 'telegram_username', 'org']))

        # To'liqsiz profillar tepada (Figma), keyin yangilari
        qs = (qs.annotate(_inc=Case(When(incomplete_q, then=0), default=1, output_field=IntegerField()))
                .prefetch_related('articles')
                .order_by('_inc', '-created_at'))

        total = qs.count()
        page  = qs[offset:offset + limit]
        data  = AdminAuthorSerializer(page, many=True, context={'request': request}).data

        next_offset = offset + len(data)
        return Response({
            'results':     data,
            'total':       total,
            'has_more':    next_offset < total,
            'next_offset': next_offset,
            'counts':      counts,
        })

    def post(self, request):
        """Qo'lda muallif yaratish — to'g'ridan-to'g'ri tasdiqlangan, Telegramsiz."""
        s = AdminAuthorSerializer(data=request.data, context={'request': request})
        s.is_valid(raise_exception=True)
        # Manba 'manual' — Telegram maydonlari hech qachon o'rnatilmaydi (read-only)
        author = s.save(source='manual')
        if 'avatar' in request.FILES:
            author.avatar = request.FILES['avatar']
            author.save(update_fields=['avatar', 'updated_at'])
        return Response(
            AdminAuthorSerializer(author, context={'request': request}).data,
            status=201,
        )


class AdminAuthorDetailView(APIView):
    from rest_framework.parsers import MultiPartParser, FormParser, JSONParser
    parser_classes     = [MultiPartParser, FormParser, JSONParser]
    permission_classes = [IsStaff]

    def _get(self, pk):
        try:
            return Author.objects.prefetch_related('articles').get(pk=pk)
        except Author.DoesNotExist:
            return None

    def get(self, request, pk):
        """
        GET /api/admin/authors/<pk>/ — muallif profili (Figma «Muallif detail»):
        profil + statistika + maqolalari + so'nggi topshirish + faoliyat tarixi + chat.
        """
        from django.db.models import Sum
        from apps.chat.models import Chat

        obj = self._get(pk)
        if not obj:
            return Response({'error': 'Topilmadi'}, status=404)

        data = AdminAuthorSerializer(obj, context={'request': request}).data
        arts = obj.articles.select_related('issue').order_by('-published_at', '-created_at')
        subs = obj.submissions.exclude(status='draft').order_by('-updated_at')

        data['stats'] = {
            'published': arts.filter(issue__isnull=False).count(),
            'pending':   subs.filter(status='pending').count(),
            'rejected':  subs.filter(status='rejected').count(),
            'views':     arts.aggregate(s=Sum('views'))['s'] or 0,
        }
        data['articles'] = [{
            'id': str(a.id), 'title': a.title, 'slug': a.slug, 'year': a.year, 'quarter': a.quarter,
            'published_at': a.published_at.isoformat() if a.published_at else None,
            'issue_label': f'{a.issue.year} № {a.issue.number}' if a.issue else None,
            'views': a.views,
            'page_start': a.page_start, 'page_end': a.page_end,
        } for a in arts[:30]]
        pending = subs.filter(status='pending').first()
        data['pending_submission'] = ({
            'id': str(pending.id), 'title': pending.title, 'status': pending.status,
            'submitted_at': (pending.submitted_at or pending.created_at).isoformat(),
        } if pending else None)

        events = [{'kind': 'created', 'time': obj.created_at,
                   'text': {'telegram': 'Profil bot orqali avtomatik yaratildi',
                            'parser': 'Profil PDF parser orqali yaratildi'}.get(obj.source, "Profil qo'lda yaratildi")}]
        for s in subs[:10]:
            title = s.title or 'Sarlavhasiz maqola'
            events.append({'kind': 'submitted', 'time': s.submitted_at or s.created_at, 'text': f'Botdan maqola yubordi — «{title}»'})
            if s.status == 'approved':
                events.append({'kind': 'approved', 'time': s.updated_at, 'text': f'«{title}» tasdiqlandi'})
            elif s.status == 'rejected':
                events.append({'kind': 'rejected', 'time': s.updated_at, 'text': f'«{title}» rad etildi'})
        for a in arts.filter(issue__isnull=False)[:10]:
            if a.published_at:
                events.append({'kind': 'published', 'time': a.published_at, 'text': f'«{a.title}» nashr etildi'})
        def _key(e):
            t = e['time']
            return t.isoformat() if hasattr(t, 'isoformat') else str(t)
        events = [e for e in events if e['time']]
        events.sort(key=_key, reverse=True)
        data['activity'] = [{**e, 'time': _key(e)} for e in events[:10]]
        data['chat_id'] = str(Chat.objects.filter(author=obj).values_list('id', flat=True).first() or '') or None
        return Response(data)

    def patch(self, request, pk):
        obj = self._get(pk)
        if not obj:
            return Response({'error': 'Topilmadi'}, status=404)
        s = AdminAuthorSerializer(obj, data=request.data, partial=True, context={'request': request})
        s.is_valid(raise_exception=True)
        s.save()
        if 'avatar' in request.FILES:
            obj.avatar = request.FILES['avatar']
            obj.save(update_fields=['avatar', 'updated_at'])
        return Response(AdminAuthorSerializer(obj, context={'request': request}).data)

    def delete(self, request, pk):
        obj = self._get(pk)
        if not obj:
            return Response({'error': 'Topilmadi'}, status=404)
        mode = request.query_params.get('mode', 'soft')
        if mode == 'full':
            # U muallif bo'lgan BARCHA maqolalarni o'chirish
            Article.objects.filter(authors=obj).delete()
        obj.delete()
        return Response(status=204)


# ── Topshirishlar ─────────────────────────────────────────────────────────────

class AdminSubmissionListView(APIView):
    """
    GET /api/admin/submissions/?status=&search=&page=&page_size=
    Draft holatidagilar admin ro'yxatida ko'rinmaydi.
    """
    permission_classes = [IsStaff]

    def get(self, request):
        qs = (
            ArticleSubmission.objects
            .exclude(status='draft')
            .select_related('author', 'article', 'article__issue', 'article__category')
            .order_by('-submitted_at', '-created_at')
        )

        st = request.query_params.get('status')
        if st and st != 'all':
            qs = qs.filter(status=st)

        search = (request.query_params.get('search') or '').strip()
        if search:
            qs = qs.filter(search_q(search, ['title', 'tg_name', 'tg_username', 'keywords']))

        # Pagination
        try:
            page      = max(1, int(request.query_params.get('page', 1)))
            page_size = min(50, max(1, int(request.query_params.get('page_size', 10))))
        except ValueError:
            page, page_size = 1, 10

        total = qs.count()
        start = (page - 1) * page_size
        items = qs[start:start + page_size]

        return Response({
            'count':    total,
            'page':     page,
            'page_size': page_size,
            'num_pages': (total + page_size - 1) // page_size,
            'results':  AdminSubmissionSerializer(items, many=True, context={'request': request}).data,
        })


class AdminSubmissionApproveView(APIView):
    """
    POST /api/admin/submissions/<pk>/approve/
    Body: { category_id?: uuid, category_name?: str,
            issue_id?: uuid, page_start?: int, page_end?: int, udk?: str,
            notify?: bool (standart true) }
    Maqola yaratadi, keywords ni Keyword jadvaliga ko'chiradi, category belgilaydi.
    issue_id berilsa darhol songa biriktiradi (Figma: «Tasdiqlash va joylash»).
    """
    permission_classes = [IsStaff]

    def post(self, request, pk):
        from .dashboard import invalidate_dashboard
        from .attach import attach_to_issue, parse_int

        try:
            sub = ArticleSubmission.objects.select_related('author').get(pk=pk)
        except ArticleSubmission.DoesNotExist:
            return Response({'error': 'Topilmadi'}, status=404)

        if sub.status != 'pending':
            return Response({'error': 'Faqat kutilayotgan topshirishni tasdiqlash mumkin'}, status=400)

        # ── Category ──────────────────────────────────────────────────────────
        category = None
        cat_id   = request.data.get('category_id')
        cat_name = (request.data.get('category_name') or '').strip()
        if cat_id:
            category = Category.objects.filter(pk=cat_id).first()
        elif cat_name:
            category, _ = Category.objects.get_or_create(name=cat_name)

        # ── Jurnal soni / sahifalar / UDK (ixtiyoriy) ─────────────────────────
        issue = None
        if request.data.get('issue_id'):
            issue = Issue.objects.filter(pk=request.data.get('issue_id')).first()
            if not issue:
                return Response({'error': 'Jurnal soni topilmadi'}, status=404)
        page_start = parse_int(request.data.get('page_start'))
        page_end   = parse_int(request.data.get('page_end'))
        udk        = (request.data.get('udk') or sub.udk or '').strip()
        notify     = request.data.get('notify', True) not in (False, 'false', 'False', '0', 0)

        # ── Telegram egasi (profil) ───────────────────────────────────────────
        tg_author = sub.author
        if not tg_author and sub.chat_id:
            tg_author, _ = Author.objects.get_or_create(
                telegram_chat_id=sub.chat_id,
                defaults={
                    'name': sub.tg_name or "Noma'lum muallif",
                    'telegram_username': sub.tg_username or '',
                },
            )
            sub.author = tg_author

        # ── Maqola yaratish ───────────────────────────────────────────────────
        if not sub.article:
            article = Article(
                title=sub.title or (f"{tg_author.name}ning maqolasi" if tg_author else 'Maqola'),
                excerpt=sub.abstract or '',
                references=sub.references or '',
                author_names=sub.extracted_authors or '',   # AI mualliflar — matn (profilsiz)
                category=category,
                year=timezone.now().year,
            )
            if sub.source_file:
                article.source_file = sub.source_file.name
            # Muallif yuborgan rasmni maqolaga ko'chirish
            if sub.image:
                article.image = sub.image.name
            article.save()

            # Profil egasi = Telegram orqali yuborgan shaxs (AI mualliflarga profil ochilmaydi)
            if tg_author:
                article.authors.add(tg_author)

            # Keywords → Keyword jadvali (faqat tasdiqlangan maqolalardagilar)
            for name in sub.keywords_list:
                kw = Keyword.objects.filter(name__iexact=name).first()
                if kw is None:
                    kw = Keyword.objects.create(name=name)
                article.keywords.add(kw)

            # DOCX/PDF → HTML (fallback uchun)
            try:
                html = article.parse_source_file()
                if html:
                    article.content = html
                    article.save(update_fields=['content', 'updated_at'])
            except Exception:
                pass

            sub.article = article
        else:
            # Maqola allaqachon bor — category ni yangilash
            if category:
                sub.article.category = category
                sub.article.save(update_fields=['category', 'updated_at'])

        # ── Sahifalar, UDK, songa biriktirish ─────────────────────────────────
        article = sub.article
        changed = []
        if page_start:
            article.page_start = page_start; changed.append('page_start')
        if page_end:
            article.page_end = page_end; changed.append('page_end')
        if udk:
            article.udk = udk; changed.append('udk')
        if issue:
            changed += attach_to_issue(article, issue)
        if changed:
            article.save(update_fields=list(dict.fromkeys(changed)) + ['updated_at'])

        sub.status = 'approved'
        if udk:
            sub.udk = udk
        sub.save()
        invalidate_dashboard()

        if sub.chat_id and notify:
            if issue:
                AdminIssueAssignArticleView()._notify_author(article, issue)
            else:
                tg_send(
                    sub.chat_id,
                    "✅ <b>Maqolangiz tasdiqlandi!</b>\n\n"
                    "Tahrir tomonidan ko'rib chiqildi va arxivga qabul qilindi. "
                    "Jurnal soniga kiritilgandan so'ng saytda e'lon qilinadi.",
                )

        return Response(AdminSubmissionSerializer(sub, context={'request': request}).data)


class AdminSubmissionAIExtractView(APIView):
    """
    POST /api/admin/submissions/<pk>/ai-extract/
    Local LLM (Ollama) yordamida fayldan sarlavha, mualliflar, kalit so'zlar,
    annotatsiya, adabiyotlarni ajratib submissionga yozadi. Fayl (PDF/DOCX)
    to'g'ridan-to'g'ri LLM ga yuboriladi. Category AI ajratmaydi (admin tanlaydi).
    """
    permission_classes = [IsStaff]

    def post(self, request, pk):
        import logging
        logger = logging.getLogger(__name__)

        from utils.local_llm import extract_metadata_from_file, health, unavailable_payload

        # Local AI o'chiq bo'lsa — darhol tushunarli javob (frontend modal chiqaradi)
        if not health()['available']:
            return Response(unavailable_payload(), status=503)

        try:
            sub = ArticleSubmission.objects.get(pk=pk)
        except ArticleSubmission.DoesNotExist:
            return Response({'error': 'Topilmadi'}, status=404)

        if not sub.source_file:
            return Response({'error': 'Fayl topilmadi'}, status=400)

        # Local LLM — har qanday xato (upload, timeout, query) — JSON javob
        try:
            result = extract_metadata_from_file(sub.source_file)
        except Exception as exc:
            logger.exception("AI extract: kutilmagan xato")
            return Response({'error': f'Server xatosi: {exc}'}, status=500)

        if not result.get('ok'):
            logger.warning("AI extract: %s", result.get('error'))
            return Response({'error': result.get('error', 'AI xatosi')}, status=502)

        # Submissionga yozish
        try:
            sub.title             = result['title'] or sub.title
            sub.keywords          = ', '.join(result['keywords'])
            sub.abstract          = result['abstract']
            sub.references        = result['references']
            sub.extracted_authors = ', '.join(result['authors'])
            sub.ai_filled         = True
            sub.save()
        except Exception as exc:
            logger.exception("AI extract: submissionga yozib bo‘lmadi")
            return Response({'error': f'Saqlashda xato: {exc}'}, status=500)

        return Response(AdminSubmissionSerializer(sub, context={'request': request}).data)


class AdminSubmissionUpdateView(APIView):
    """
    GET    /api/admin/submissions/<pk>/  — bitta topshirish (admin detail sahifasi).
    PATCH  /api/admin/submissions/<pk>/  — AI ajratgan ma'lumotlarni tahrirlash.
    DELETE /api/admin/submissions/<pk>/  — submissionni butunlay o'chirish.
    """
    permission_classes = [IsStaff]

    EDITABLE = ('title', 'keywords', 'abstract', 'references', 'extracted_authors', 'udk', 'org')

    def get(self, request, pk):
        try:
            sub = (ArticleSubmission.objects
                   .select_related('author', 'article', 'article__issue', 'article__category')
                   .get(pk=pk))
        except ArticleSubmission.DoesNotExist:
            return Response({'error': 'Topilmadi'}, status=404)

        # DOCX — admin sahifasida ko'rsatish uchun bir marta HTML ga o'giramiz (mammoth)
        if sub.source_file and not sub.preview_html and sub.source_file.name.lower().endswith('.docx'):
            try:
                import mammoth
                sub.source_file.open('rb')
                try:
                    sub.preview_html = mammoth.convert_to_html(sub.source_file).value or ''
                finally:
                    sub.source_file.close()
                if sub.preview_html:
                    sub.save(update_fields=['preview_html', 'updated_at'])
            except Exception:
                sub.preview_html = ''

        return Response(AdminSubmissionSerializer(sub, context={'request': request}).data)

    def patch(self, request, pk):
        try:
            sub = ArticleSubmission.objects.get(pk=pk)
        except ArticleSubmission.DoesNotExist:
            return Response({'error': 'Topilmadi'}, status=404)

        for f in self.EDITABLE:
            if f in request.data:
                setattr(sub, f, request.data[f])
        sub.save()
        return Response(AdminSubmissionSerializer(sub, context={'request': request}).data)

    def delete(self, request, pk):
        try:
            sub = ArticleSubmission.objects.get(pk=pk)
        except ArticleSubmission.DoesNotExist:
            return Response({'error': 'Topilmadi'}, status=404)

        # Bog'langan article'ni topib o'chiramiz (OneToOne related yoki revert qilingan eski)
        if sub.article_id:
            Article.objects.filter(pk=sub.article_id).delete()
        # Ehtiyot uchun: submission orqali yaratilgan, lekin field None bo'lib qolgan article'lar
        Article.objects.filter(submission=sub).delete()

        sub.delete()
        return Response(status=204)


class AdminSubmissionRejectView(APIView):
    """POST /api/admin/submissions/<pk>/reject/ — kutilayotganni rad etadi."""
    permission_classes = [IsStaff]

    def post(self, request, pk):
        try:
            sub = ArticleSubmission.objects.get(pk=pk)
        except ArticleSubmission.DoesNotExist:
            return Response({'error': 'Topilmadi'}, status=404)

        if sub.status != 'pending':
            return Response({'error': 'Faqat kutilayotgan topshirishni rad etish mumkin'}, status=400)

        reason = (request.data.get('reason') or '').strip()
        sub.status = 'rejected'
        sub.reject_reason = reason
        sub.save()

        if sub.chat_id:
            msg = f"❌ <b>Maqolangiz rad etildi.</b>\n\nSabab: {reason}\nXatoni to'g'irlab qayta urinib ko'ring" if reason \
                  else "❌ <b>Maqolangiz rad etildi.</b>\n\nBatafsil ma'lumot uchun tahririyat bilan bog'laning."
            tg_send(sub.chat_id, msg)

        return Response(AdminSubmissionSerializer(sub, context={'request': request}).data)


class AdminSubmissionRevertView(APIView):
    """
    POST /api/admin/submissions/<pk>/revert/
    Tasdiqlangan topshirishni ortga qaytaradi (sabab bilan).
    Yaratilgan maqola o'chiriladi, status → 'rejected'. Foydalanuvchiga xabar boradi.
    """
    permission_classes = [IsStaff]

    def post(self, request, pk):
        try:
            sub = ArticleSubmission.objects.select_related('article').get(pk=pk)
        except ArticleSubmission.DoesNotExist:
            return Response({'error': 'Topilmadi'}, status=404)

        if sub.status != 'approved':
            return Response({'error': 'Faqat tasdiqlangan topshirishni qaytarish mumkin'}, status=400)

        reason = (request.data.get('reason') or '').strip()

        # Yaratilgan maqolani o'chirish (jurnaldan ham chiqib ketadi)
        if sub.article:
            sub.article.delete()
            sub.article = None

        sub.status = 'rejected'
        sub.reject_reason = reason
        sub.save()

        if sub.chat_id:
            msg = (
                f"⚠️ <b>Maqolangiz tasdiqdan qaytarildi.</b>\n\nSabab: {reason}"
                if reason else
                "⚠️ <b>Maqolangiz tasdiqdan qaytarildi.</b>\n\n"
                "Batafsil ma'lumot uchun tahririyat bilan bog'laning."
            )
            tg_send(sub.chat_id, msg)

        return Response(AdminSubmissionSerializer(sub, context={'request': request}).data)


# ── Yo'nalishlar (category) ───────────────────────────────────────────────────

class AdminCategoryListView(APIView):
    permission_classes = [IsStaff]

    def get(self, request):
        qs = Category.objects.all().order_by('name')
        return Response(AdminCategorySerializer(qs, many=True).data)

    def post(self, request):
        name = (request.data.get('name') or '').strip()
        if not name:
            return Response({'error': 'Nom talab qilinadi'}, status=400)
        cat, _ = Category.objects.get_or_create(name=name)
        return Response(AdminCategorySerializer(cat).data, status=201)


# ── Jurnal sonlari ────────────────────────────────────────────────────────────

class AdminJournalListView(APIView):
    permission_classes = [IsStaff]

    def get(self, request):
        journals = Journal.objects.all()
        return Response([{'id': str(j.id), 'title': j.title} for j in journals])


# operationId to'qnashuvi bo'lmasligi uchun: /issues/ (list) va /issues/{id}/ (detail)
@extend_schema_view(
    get=extend_schema(operation_id='admin_issues_list', summary='Jurnal sonlari roʻyxati'),
    post=extend_schema(operation_id='admin_issues_create', summary='Yangi jurnal soni'),
)
class AdminIssueListView(APIView):
    from rest_framework.parsers import MultiPartParser, FormParser, JSONParser
    parser_classes     = [MultiPartParser, FormParser, JSONParser]
    permission_classes = [IsStaff]

    def get(self, request):
        from django.db.models import Count, Q
        qs = (Issue.objects.select_related('journal').prefetch_related('articles')
              .annotate(
                  _parsed_pending=Count('parsed_articles', filter=Q(parsed_articles__status='pending'), distinct=True),
                  _parsed_total=Count('parsed_articles', distinct=True),
              )
              .order_by('-year', '-number'))
        return Response(AdminIssueSerializer(qs, many=True, context={'request': request}).data)

    def post(self, request):
        journal_id = request.data.get('journal_id')
        if journal_id:
            try:
                journal = Journal.objects.get(pk=journal_id)
            except Journal.DoesNotExist:
                return Response({'error': 'Jurnal topilmadi'}, status=404)
        else:
            journal = Journal.objects.first()
            if not journal:
                journal = Journal.objects.create(title='Kutubxona Arxivi')

        data = {k: v for k, v in request.data.items() if k != 'journal_id'}
        data['journal'] = str(journal.id)

        s = AdminIssueSerializer(data=data, context={'request': request})
        s.is_valid(raise_exception=True)
        issue = s.save(journal=journal)
        # cover_image / pdf_file multipart bo'lsa
        upd = []
        if 'cover_image' in request.FILES:
            issue.cover_image = request.FILES['cover_image']
            upd.append('cover_image')
        if 'pdf_file' in request.FILES:
            issue.pdf_file = request.FILES['pdf_file']
            upd.append('pdf_file')
        if upd:
            issue.save(update_fields=[*upd, 'updated_at'])
        return Response(AdminIssueSerializer(issue, context={'request': request}).data, status=201)


class AdminIssueDetailView(APIView):
    from rest_framework.parsers import MultiPartParser, FormParser, JSONParser
    parser_classes     = [MultiPartParser, FormParser, JSONParser]
    permission_classes = [IsStaff]

    def _get(self, pk):
        try:
            return Issue.objects.select_related('journal').prefetch_related('articles__authors', 'articles__category').get(pk=pk)
        except Issue.DoesNotExist:
            return None

    def get(self, request, pk):
        issue = self._get(pk)
        if not issue:
            return Response({'error': 'Topilmadi'}, status=404)
        articles = issue.articles.prefetch_related('authors', 'category').all()
        return Response({
            **AdminIssueSerializer(issue, context={'request': request}).data,
            'articles': AdminArticleInIssueSerializer(articles, many=True).data,
        })

    def patch(self, request, pk):
        issue = self._get(pk)
        if not issue:
            return Response({'error': 'Topilmadi'}, status=404)
        s = AdminIssueSerializer(issue, data=request.data, partial=True, context={'request': request})
        s.is_valid(raise_exception=True)
        s.save()
        # cover_image / pdf_file fayl (multipart) bo'lsa alohida saqlaymiz
        upd = []
        if 'cover_image' in request.FILES:
            issue.cover_image = request.FILES['cover_image']
            upd.append('cover_image')
        if 'pdf_file' in request.FILES:
            issue.pdf_file = request.FILES['pdf_file']
            upd.append('pdf_file')
        if upd:
            issue.save(update_fields=[*upd, 'updated_at'])
        return Response(AdminIssueSerializer(issue, context={'request': request}).data)

    def delete(self, request, pk):
        issue = self._get(pk)
        if not issue:
            return Response({'error': 'Topilmadi'}, status=404)
        # Bot orqali yuborilgan (submission'li) maqolalar SAQLANADI — faqat uziladi,
        # PDF'dan ajratilgan / qo'lda kiritilgan maqolalar esa TO'LIQ o'chiriladi
        # (aks holda ular profilga bog'liq bo'lib qolib ketadi).
        for art in issue.articles.all():
            if ArticleSubmission.objects.filter(article=art).exists():
                art.issue = None
                art.published_at = None
                art.save(update_fields=['issue', 'published_at', 'updated_at'])
            else:
                art.delete()
        issue.delete()  # qolgan ParsedArticle satrlari CASCADE bilan o'chadi
        return Response(status=204)


class AdminIssueAssignArticleView(APIView):
    """Maqolani jurnal soniga qo'shish (drag-drop endpointı)."""
    permission_classes = [IsStaff]

    def post(self, request, pk):
        try:
            issue = Issue.objects.get(pk=pk)
        except Issue.DoesNotExist:
            return Response({'error': 'Jurnal soni topilmadi'}, status=404)

        article_id = request.data.get('article_id')
        if not article_id:
            return Response({'error': 'article_id talab qilinadi'}, status=400)

        try:
            article = Article.objects.get(pk=article_id)
        except Article.DoesNotExist:
            return Response({'error': 'Maqola topilmadi'}, status=404)

        prev_issue_id = article.issue_id
        article.issue       = issue
        article.published_at = article.published_at or timezone.now().date()
        article.year        = issue.year
        article.save(update_fields=['issue', 'published_at', 'year', 'updated_at'])

        # ── Foydalanuvchiga Telegram orqali xabar ────────────────────────────
        # Faqat boshqa jurnaldan kelmagan bo'lsa (yangi nashr)
        if prev_issue_id != issue.pk:
            self._notify_author(article, issue)

        return Response({'success': True, 'article_id': str(article.id), 'issue_id': str(issue.id)})

    def _notify_author(self, article, issue):
        """Maqolaga bog'liq Telegram chat_id'ni topib xabar yuboradi."""
        import logging
        logger = logging.getLogger(__name__)

        chat_ids = set()
        # 1) Submission orqali
        try:
            sub = article.submission
            if sub and sub.chat_id:
                chat_ids.add(sub.chat_id)
        except ArticleSubmission.DoesNotExist:
            pass
        # 2) Author.telegram_chat_id orqali (article.authors)
        for a in article.authors.filter(telegram_chat_id__isnull=False):
            chat_ids.add(a.telegram_chat_id)

        if not chat_ids:
            logger.info("Article '%s' jurnal soniga qo'shildi, lekin chat_id topilmadi", article.title)
            return

        site_url    = getattr(settings, 'SITE_URL', 'http://localhost:5173').rstrip('/')
        article_url = f"{site_url}/articles/{article.slug}"
        issue_label = f"№ {issue.number} ({issue.year}-yil {issue.volume}-son)"
        text = (
            f"📰 <b>Maqolangiz jurnalda chiqdi!</b>\n\n"
            f"📄 <i>{article.title}</i>\n"
            f"📚 {issue_label}\n\n"
            f"🔗 <a href=\"{article_url}\">Saytda o'qish</a>"
        )
        for cid in chat_ids:
            ok = tg_send(cid, text)
            logger.info("Jurnal notification → chat_id=%s | ok=%s", cid, ok)


class AdminIssueRemoveArticleView(APIView):
    """Maqolani jurnal sonidan olib tashlash."""
    permission_classes = [IsStaff]

    def delete(self, request, pk, article_id):
        try:
            issue = Issue.objects.get(pk=pk)
        except Issue.DoesNotExist:
            return Response({'error': 'Jurnal soni topilmadi'}, status=404)
        try:
            article = Article.objects.get(pk=article_id, issue=issue)
        except Article.DoesNotExist:
            return Response({'error': 'Maqola topilmadi'}, status=404)

        article.issue = None
        article.published_at = None
        article.save(update_fields=['issue', 'published_at', 'updated_at'])
        return Response(status=204)


def _bump_public_cache():
    from utils.cache import NS_AUTHORS, NS_CATALOG, bump
    bump(NS_CATALOG)
    bump(NS_AUTHORS)


def _apply_authors(article, raw, source='manual'):
    """
    `authors` payloadini maqolaga qo'llaydi: profillar tartib bilan, profilsiz
    ismlar `author_names` ga. Payload berilmagan bo'lsa hech narsa o'zgarmaydi.
    Xato bo'lsa AuthorsPayloadError ko'taradi.
    """
    from .attach import parse_authors_payload, resolve_authors

    items = parse_authors_payload(raw)
    if items is None:
        return False
    profiles, texts = resolve_authors(items, source=source)
    article.set_authors(profiles)
    article.author_names = ', '.join(texts)
    article.save(update_fields=['author_names', 'updated_at'])
    return True


def _apply_category(request):
    cat_id   = request.data.get('category_id')
    cat_name = (request.data.get('category_name') or '').strip()
    if cat_id:
        return Category.objects.filter(pk=cat_id).first()
    if cat_name:
        return Category.objects.get_or_create(name=cat_name)[0]
    return None


def _set_keywords(article, raw: str) -> None:
    article.keywords.clear()
    for name in Keyword.parse_csv(raw or ''):
        kw = Keyword.objects.filter(name__iexact=name).first() or Keyword.objects.create(name=name)
        article.keywords.add(kw)


def _refresh_content(article) -> None:
    """Fayl → HTML (article detail fallback uchun)."""
    if not article.source_file:
        return
    try:
        html = article.parse_source_file()
        if html:
            article.content = html
            article.save(update_fields=['content', 'updated_at'])
    except Exception:
        pass


class AdminArticleCreateView(APIView):
    """
    POST /api/admin/articles/  (multipart)
    Maqolani qo'lda yaratish.
    Maydonlar:
      title*          — sarlavha
      authors         — JSON ro'yxat: [{"id"} | {"new": true, "name", "role", "org"} | {"text"}]
      author_names    — eski usul: mualliflar matni, vergul bilan (profilsiz)
      excerpt         — annotatsiya (ixtiyoriy)
      keywords        — kalit so'zlar (vergul bilan; ixtiyoriy)
      category_id / category_name — yo'nalish (ixtiyoriy)
      source_file     — PDF yoki DOCX (ixtiyoriy)
      issue_id        — darhol jurnal soniga biriktirish (ixtiyoriy)
    """
    from rest_framework.parsers import MultiPartParser, FormParser, JSONParser
    parser_classes     = [MultiPartParser, FormParser, JSONParser]
    permission_classes = [IsStaff]

    def post(self, request):
        from django.db import transaction
        from .attach import AuthorsPayloadError, attach_to_issue, parse_int
        from .dashboard import invalidate_dashboard

        title = (request.data.get('title') or '').strip()
        if not title:
            return Response({'error': 'Sarlavha talab qilinadi'}, status=400)

        category = _apply_category(request)

        # ── Jurnal soni (ixtiyoriy) ───────────────────────────────────────────
        issue = None
        issue_id = request.data.get('issue_id')
        if issue_id:
            issue = Issue.objects.filter(pk=issue_id).first()
            if not issue:
                return Response({'error': 'Jurnal soni topilmadi'}, status=404)

        try:
            with transaction.atomic():
                article = Article(
                    title=title,
                    excerpt=(request.data.get('excerpt') or '').strip(),
                    references=(request.data.get('references') or '').strip(),
                    author_names=(request.data.get('author_names') or '').strip(),
                    udk=(request.data.get('udk') or '').strip(),
                    page_start=parse_int(request.data.get('page_start')),
                    page_end=parse_int(request.data.get('page_end')),
                    category=category,
                    year=issue.year if issue else timezone.now().year,
                )
                if 'source_file' in request.FILES:
                    article.source_file = request.FILES['source_file']
                if issue:
                    attach_to_issue(article, issue)
                article.save()
                _apply_authors(article, request.data.get('authors'))
                _set_keywords(article, request.data.get('keywords') or '')
        except AuthorsPayloadError as exc:
            return Response({'error': str(exc)}, status=400)

        invalidate_dashboard()
        _refresh_content(article)
        _bump_public_cache()

        return Response({
            'id':        str(article.id),
            'title':     article.title,
            'slug':      article.slug,
            'issue_id':  str(issue.id) if issue else None,
        }, status=201)


class AdminArticleDetailView(APIView):
    """
    GET    /api/admin/articles/<pk>/ — tahrirlash sahifasi uchun maqola.
    PATCH  /api/admin/articles/<pk>/ — maydonlarni yangilash (multipart yoki JSON).
           Berilgan maydonlargina o'zgaradi: title, excerpt, references, udk,
           page_start, page_end, keywords (vergul bilan), category_id / category_name,
           issue_id, authors (JSON ro'yxat — AdminArticleCreateView kabi), source_file.
    """
    from rest_framework.parsers import MultiPartParser, FormParser, JSONParser
    parser_classes     = [MultiPartParser, FormParser, JSONParser]
    permission_classes = [IsStaff]

    def _get(self, pk):
        return (Article.objects.select_related('category', 'issue')
                .prefetch_related('authors', 'keywords').filter(pk=pk).first())

    def _out(self, request, article):
        from .serializers import AdminArticleEditSerializer
        return AdminArticleEditSerializer(self._get(article.pk), context={'request': request}).data

    def get(self, request, pk):
        article = self._get(pk)
        if not article:
            return Response({'error': 'Maqola topilmadi'}, status=404)
        return Response(self._out(request, article))

    def patch(self, request, pk):
        from django.db import transaction
        from .attach import AuthorsPayloadError, attach_to_issue, parse_int
        from .dashboard import invalidate_dashboard

        article = self._get(pk)
        if not article:
            return Response({'error': 'Maqola topilmadi'}, status=404)
        data = request.data

        if 'title' in data:
            title = (data.get('title') or '').strip()
            if not title:
                return Response({'error': 'Sarlavha talab qilinadi'}, status=400)
            article.title = title
        for f in ('excerpt', 'references', 'udk'):
            if f in data:
                setattr(article, f, (data.get(f) or '').strip())
        for f in ('page_start', 'page_end'):
            if f in data:
                setattr(article, f, parse_int(data.get(f)))
        if article.page_start and article.page_end and article.page_end >= article.page_start:
            article.pages = article.page_end - article.page_start + 1
        if 'category_id' in data or 'category_name' in data:
            article.category = _apply_category(request)
        if 'issue_id' in data:
            issue_id = data.get('issue_id')
            if issue_id:
                issue = Issue.objects.filter(pk=issue_id).first()
                if not issue:
                    return Response({'error': 'Jurnal soni topilmadi'}, status=404)
                if issue.pk != article.issue_id:
                    attach_to_issue(article, issue)
            else:
                article.issue = None
                article.published_at = None
        file_changed = 'source_file' in request.FILES
        if file_changed:
            article.source_file = request.FILES['source_file']

        try:
            with transaction.atomic():
                article.save()
                _apply_authors(article, data.get('authors'))
                if 'keywords' in data:
                    _set_keywords(article, data.get('keywords') or '')
        except AuthorsPayloadError as exc:
            return Response({'error': str(exc)}, status=400)

        if file_changed:
            _refresh_content(article)
        invalidate_dashboard()
        _bump_public_cache()
        return Response(self._out(request, article))


class AdminAuthorSearchView(APIView):
    """
    GET /api/admin/authors/search/?q=…&limit=8&no_telegram=1
    Muallif tanlagich uchun tezkor qidiruv: to'liq mos, keyin boshlanishi mos,
    keyin qolganlari. `no_telegram=1` — Telegram profillarini chiqarmaydi (parser).
    """
    permission_classes = [IsStaff]

    def get(self, request):
        from django.db.models import Case, Count, IntegerField, When
        from .serializers import AdminAuthorBriefSerializer

        q = (request.query_params.get('q') or '').strip()
        try:
            limit = max(1, min(int(request.query_params.get('limit', 8)), 30))
        except (TypeError, ValueError):
            limit = 8
        qs = Author.objects.all()
        if request.query_params.get('no_telegram') in ('1', 'true'):
            qs = qs.filter(telegram_chat_id__isnull=True)
        if q:
            qs = qs.filter(search_q(q, ['name', 'org', 'telegram_username']))
            word = r'(^|[\s\-])' + re.escape(q)
            qs = qs.annotate(_rank=Case(
                When(name__iexact=q, then=0),
                When(name__istartswith=q, then=1),
                When(name__iregex=word, then=2),
                default=3, output_field=IntegerField(),
            )).order_by('_rank', 'name')
        else:
            qs = qs.order_by('name')
        qs = qs.annotate(_article_count=Count('articles', distinct=True))[:limit]
        return Response(AdminAuthorBriefSerializer(qs, many=True, context={'request': request}).data)


class AdminAuthorResolveView(APIView):
    """
    POST /api/admin/authors/resolve/  {"text": "A. Umarov, D. Hamroyeva", "no_telegram": false}
    Vergul bilan yozilgan mualliflarni ajratadi va har biriga mos profillarni beradi:
    [{"name", "exact": <profil>|null, "matches": [<profil>, …]}]
    """
    permission_classes = [IsStaff]

    def post(self, request):
        from utils.journal_parser import normalize
        from .dedup import author_candidates, split_author_names
        from .serializers import AdminAuthorBriefSerializer

        no_tg = request.data.get('no_telegram') in (True, 'true', '1', 1)
        out = []
        for name in split_author_names(request.data.get('text') or '')[:30]:
            cands = author_candidates(name, include_telegram=not no_tg)
            data = AdminAuthorBriefSerializer(cands[:6], many=True, context={'request': request}).data
            exact = next((d for d, c in zip(data, cands) if normalize(c.name) == normalize(name)), None)
            out.append({'name': name, 'exact': exact, 'matches': data})
        return Response(out)


class AdminArticleTrainAIView(APIView):
    """
    POST   /api/admin/articles/<uuid:pk>/train-ai/  — maqola faylini local LLM ga yuklab
                                                     doc_id ni saqlaydi (uzoq operatsiya).
    DELETE /api/admin/articles/<uuid:pk>/train-ai/  — saqlangan doc_id ni tozalaydi
                                                     (publik chat o'chadi).
    """
    permission_classes = [IsStaff]

    def post(self, request, pk):
        from utils.local_llm import upload_and_wait, health, unavailable_payload

        if not health()['available']:
            return Response(unavailable_payload(), status=503)

        try:
            article = Article.objects.get(pk=pk)
        except Article.DoesNotExist:
            return Response({'error': 'Maqola topilmadi'}, status=404)

        if not article.source_file:
            return Response({'error': 'Bu maqolada manba fayl yo\'q'}, status=400)

        doc_id, err = upload_and_wait(article.source_file)
        if err:
            return Response({'error': err}, status=502)

        article.llm_document_id = doc_id
        article.save(update_fields=['llm_document_id', 'updated_at'])
        return Response({
            'id':              str(article.pk),
            'slug':            article.slug,
            'llm_document_id': doc_id,
            'ai_ready':        True,
        })

    def delete(self, request, pk):
        try:
            article = Article.objects.get(pk=pk)
        except Article.DoesNotExist:
            return Response({'error': 'Maqola topilmadi'}, status=404)
        article.llm_document_id = ''
        article.save(update_fields=['llm_document_id', 'updated_at'])
        return Response({'id': str(article.pk), 'ai_ready': False})


# ── Jurnal soni PDF'ini parserlash (maqola + muallif ajratish) ────────────────

class AdminIssueParsePdfView(APIView):
    """
    POST /api/admin/issues/<pk>/parse-pdf/
    Jurnal soni PDF'idan (issue.pdf_file yoki request'dagi pdf_file) maqolalarni
    ajratadi va har biri uchun ParsedArticle (pending) yaratadi.
    """
    from rest_framework.parsers import MultiPartParser, FormParser, JSONParser
    parser_classes     = [MultiPartParser, FormParser, JSONParser]
    permission_classes = [IsStaff]

    def post(self, request, pk):
        import logging
        logger = logging.getLogger(__name__)
        from django.core.files.base import ContentFile
        from django.core.files.storage import default_storage
        from utils.journal_parser import parse_journal

        try:
            issue = Issue.objects.get(pk=pk)
        except Issue.DoesNotExist:
            return Response({'error': 'Jurnal soni topilmadi'}, status=404)

        src = request.FILES.get('pdf_file') or (issue.pdf_file if issue.pdf_file else None)
        if not src:
            return Response(
                {'error': "PDF topilmadi. Avval jurnal soniga to'liq PDF yuklang."},
                status=400,
            )

        try:
            candidates = parse_journal(src)
        except Exception as exc:
            logger.exception('parse-pdf: kutilmagan xato')
            return Response({'error': f'Parser xatosi: {exc}'}, status=500)

        if not candidates:
            return Response(
                {'error': "Parser maqola ajrata olmadi. PDF mundarija/format mos kelmasligi "
                          "mumkin — maqolalarni qo'lda qo'shing."},
                status=422,
            )

        # Eski (hali saqlanmagan) nomzodlarni tozalab, qaytadan yaratamiz
        issue.parsed_articles.filter(status='pending').delete()

        created = []
        for c in candidates:
            pa = ParsedArticle(
                issue=issue, order=c['order'], section=c['section'] or '',
                title=c['title'] or '', author_name=(c['author_name'] or '')[:500],
                extra_info=c['extra_info'] or '',
                start_page=c['start_page'], end_page=c['end_page'],
            )
            base = f"issue-{issue.pk}-{c['order']:02d}"
            pa.article_pdf.save(f'{base}.pdf', ContentFile(c['article_pdf_bytes']), save=False)
            if c.get('photo_png_bytes'):
                pa.photo.save(f'{base}.png', ContentFile(c['photo_png_bytes']), save=False)
            # Har bir muallif: lavozim + o'z rasmi (birinchisining rasmi — pa.photo)
            meta = []
            for j, au in enumerate(c.get('authors') or []):
                photo = ''
                if j == 0 and pa.photo:
                    photo = pa.photo.name
                elif au.get('photo_png_bytes'):
                    photo = default_storage.save(
                        f"parsed/photos/{timezone.now():%Y/%m}/{base}-{j + 1}.png",
                        ContentFile(au['photo_png_bytes']),
                    )
                meta.append({'name': au['name'], 'info': au['info'] or '', 'photo': photo})
            pa.authors_meta = meta
            pa.save()
            created.append(pa)

        data = ParsedArticleSerializer(created, many=True, context={'request': request}).data
        return Response({'results': data, 'count': len(data)}, status=201)


class AdminIssueParsedListView(APIView):
    """GET /api/admin/issues/<pk>/parsed/ — shu son uchun ajratilgan nomzodlar."""
    permission_classes = [IsStaff]

    def get(self, request, pk):
        try:
            issue = Issue.objects.get(pk=pk)
        except Issue.DoesNotExist:
            return Response({'error': 'Jurnal soni topilmadi'}, status=404)
        qs = issue.parsed_articles.exclude(status='skipped').order_by('order')
        return Response({
            'results': ParsedArticleSerializer(qs, many=True, context={'request': request}).data,
        })


class AdminParsedDetailView(APIView):
    """
    PATCH  /api/admin/parsed/<pk>/  — nomzod maydonlarini tahrirlash (qo'lda to'ldirish).
    DELETE /api/admin/parsed/<pk>/  — nomzodni o'tkazib yuborish (o'chirish).
    """
    permission_classes = [IsStaff]
    EDITABLE = ('title', 'author_name', 'extra_info', 'section')

    def _get(self, pk):
        try:
            return ParsedArticle.objects.get(pk=pk)
        except ParsedArticle.DoesNotExist:
            return None

    def patch(self, request, pk):
        pa = self._get(pk)
        if not pa:
            return Response({'error': 'Topilmadi'}, status=404)
        for f in self.EDITABLE:
            if f in request.data:
                setattr(pa, f, request.data[f])
        pa.save()
        return Response(ParsedArticleSerializer(pa, context={'request': request}).data)

    def delete(self, request, pk):
        pa = self._get(pk)
        if not pa:
            return Response({'error': 'Topilmadi'}, status=404)
        pa.delete()
        return Response(status=204)


class AdminParsedSaveView(APIView):
    """
    POST /api/admin/parsed/<pk>/save/
    Body: {
      authors: [                                   # tartib — maqoladagi tartib
        {"id": uuid, "parsed_index"?: int}                          # mavjud profil
        {"new": true, "name", "role", "org", "degree", "bio", "parsed_index"?}  # yangi
        {"text": "Ism Familiya"}                                    # profilsiz
      ],
      title?, author_name?, extra_info?, section?  # tahrirlangan maydonlar (ixtiyoriy)
    }
    Nomzoddan Article yaratadi va BARCHA mualliflarni alohida biriktiradi.
    `parsed_index` — parser ajratgan qaysi muallif (rasm shu yerdan olinadi).
    Telegram profillari parser maqolasiga biriktirilmaydi.
    """
    permission_classes = [IsStaff]

    def post(self, request, pk):
        from django.db import transaction
        from .attach import AuthorsPayloadError, parse_authors_payload
        from .dedup import parsed_authors

        try:
            pa = ParsedArticle.objects.select_related('issue').get(pk=pk)
        except ParsedArticle.DoesNotExist:
            return Response({'error': 'Topilmadi'}, status=404)

        if pa.status == 'saved' and pa.article_id:
            return Response({'error': 'Bu nomzod allaqachon saqlangan'}, status=400)

        # Tahrirlangan maydonlarni qabul qilamiz
        for f in ('title', 'author_name', 'extra_info', 'section'):
            if f in request.data and request.data.get(f) is not None:
                setattr(pa, f, request.data.get(f))

        try:
            items = parse_authors_payload(request.data.get('authors'))
        except AuthorsPayloadError as exc:
            return Response({'error': str(exc)}, status=400)
        if items is None:
            # Ro'yxat berilmasa — parser ajratgan har bir ism profilsiz matn bo'ladi
            items = [{'text': a['name']} for a in parsed_authors(pa)]

        photos = [a['photo'] for a in parsed_authors(pa)]

        def photo_for(item):
            try:
                idx = int(item.get('parsed_index'))
            except (TypeError, ValueError):
                return ''
            return photos[idx] if 0 <= idx < len(photos) else ''

        issue = pa.issue
        with transaction.atomic():
            # ── Mualliflarni aniqlash ─────────────────────────────────────────
            profiles, texts = [], []
            ids = [str(i['id']) for i in items if i.get('id')]
            found = {str(a.pk): a for a in Author.objects.filter(pk__in=ids, telegram_chat_id__isnull=True)}
            for item in items:
                if item.get('id'):
                    author = found.get(str(item['id']))
                    if author is None:
                        transaction.set_rollback(True)
                        return Response(
                            {'error': 'Tanlangan profil topilmadi (yoki Telegramga tegishli)'},
                            status=400,
                        )
                    # Profilda rasm yo'q bo'lsa — parser ajratgan rasmni qo'yamiz
                    photo = photo_for(item)
                    if not author.avatar and photo:
                        author.avatar = photo
                        author.save(update_fields=['avatar', 'updated_at'])
                    profiles.append(author)
                elif item.get('new'):
                    name = str(item.get('name') or '').strip()[:200]
                    if not name:
                        continue
                    author = Author(
                        source='parser', name=name,
                        role=str(item.get('role') or '').strip()[:200],
                        org=str(item.get('org') or '').strip()[:300],
                        degree=str(item.get('degree') or '').strip()[:200],
                        bio=str(item.get('bio') or '').strip(),
                    )
                    photo = photo_for(item)
                    if photo:
                        author.avatar = photo
                    author.save()
                    profiles.append(author)
                else:
                    name = str(item.get('text') or item.get('name') or '').strip()[:200]
                    if name:
                        texts.append(name)

            # ── Maqola yaratish ───────────────────────────────────────────────
            # Jurnal rubrikasi — maqolaning yo'nalishi; bet oralig'i ham parserdan keladi
            section = sentence_case(pa.section or '')
            category = Category.objects.get_or_create(name=section)[0] if section else None
            first_name = profiles[0].name if profiles else (texts[0] if texts else '')
            article = Article(
                title=repair_title(pa.title) or (f'{first_name} maqolasi' if first_name else 'Maqola'),
                year=issue.year,
                img_variant=(pa.order or 1) % 4,
                issue=issue,
                category=category,
                page_start=pa.start_page,
                page_end=pa.end_page,
                pages=(pa.end_page - pa.start_page + 1) if pa.start_page and pa.end_page else 0,
                published_at=timezone.now().date(),
                author_names=', '.join(texts),
            )
            if pa.article_pdf:
                article.source_file = pa.article_pdf.name
            article.save()
            article.set_authors(profiles)

        # PDF/DOCX -> HTML (detalda fallback; PDF bo'lsa PdfViewer ko'rsatadi)
        try:
            html = article.parse_source_file()
            if html:
                article.content = html
                article.save(update_fields=['content', 'updated_at'])
        except Exception:
            pass

        pa.status  = 'saved'
        pa.article = article
        pa.save()
        _bump_public_cache()

        return Response(ParsedArticleSerializer(pa, context={'request': request}).data)
