from datetime import datetime, timedelta

from allauth.account import app_settings as account_settings
from allauth.account.adapter import get_adapter as get_account_adapter
from allauth.account.internal.flows.email_verification_by_code import (
    EMAIL_VERIFICATION_CODE_SESSION_KEY,
)
from allauth.account.internal.flows.signup import complete_signup
from allauth.account.utils import setup_user_email, user_email
from allauth.account.views import ConfirmEmailVerificationCodeView
from allauth.core import ratelimit
from allauth.socialaccount.adapter import get_adapter as get_social_adapter
from allauth.socialaccount.internal.flows.signup import complete_social_signup
from allauth.socialaccount.models import SocialAccount, SocialLogin
from django.contrib import messages
from django.contrib.auth import logout
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.functional import cached_property

from .forms import DeleteAccountForm, OnboardingForm
from .models import ClassGroup, Course, CourseOverride, Period, Profile, Slot, Teacher, Weekday

FILL_COUNT = 4
TILE_HEIGHT = 100
TILE_GAP = 8
CHAR_HEIGHT = 22
SMALL_CHAR_HEIGHT = 16
TILE_PADDING = 28
WEEKDAY_LABELS = dict(Weekday.choices)
LUNCH_MARKER = (12, 30)
BREAK_MINUTES = 60


class EmailCodeView(ConfirmEmailVerificationCodeView):
    @property
    def _change_limit_reached(self):
        return self._process.is_change_quota_reached(account_settings.EMAIL_VERIFICATION_MAX_CHANGE_COUNT)

    @property
    def _can_change_email(self):
        # allauth 在信箱已經註冊過、或帳號以前登入過時都不給改，會讓人卡在這一頁，
        # 也看得出信箱有沒有註冊過。這裡只擋住已經有驗證過的信箱的帳號
        if self.request.user.is_authenticated or self._change_limit_reached:
            return False
        user = self._process.user
        return not user or not user.emailaddress_set.filter(verified=True).exists()

    @cached_property
    def _action(self):
        if self.request.POST.get('action') == 'change':
            return 'change' if self._can_change_email else 'verify'
        return super()._action

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        if self._action == 'change':
            kwargs.update(user=self._process.user, email=self._process.email)
        return kwargs

    def get_context_data(self, **kwargs):
        return super().get_context_data(**kwargs) | {
            'can_change': self._can_change_email,
            'change_limit_reached': self._change_limit_reached,
        }

    def _change_form_valid(self, form):
        user = self._process.user
        if form.account_already_exists:
            return super()._change_form_valid(form)
        if not user:
            return self._sign_up_with(form.cleaned_data['email'])
        with transaction.atomic():
            user.emailaddress_set.filter(verified=False).delete()
            return super()._change_form_valid(form)

    def _sign_up_with(self, email):
        """原本的信箱已經註冊過，所以還沒有帳號；用新信箱完成剛才的註冊。"""
        request = self.request
        signup = self._process.state.get('signup')
        change_count = self._process.state['change_count'] + 1
        self._process.abort()
        if not signup:
            messages.info(request, '請用新的信箱重新註冊')
            return redirect('account_signup')

        if 'sociallogin' in signup:
            sociallogin = SocialLogin.deserialize(signup['sociallogin'])
            account = sociallogin.account
            if SocialAccount.objects.filter(provider=account.provider, uid=account.uid).exists():
                messages.info(request, '這個 LINE 帳號已經註冊過，請直接用 LINE 登入')
                return redirect('account_login')
            user_email(sociallogin.user, email)
            with transaction.atomic():
                get_social_adapter().save_user(request, sociallogin)
            response = complete_social_signup(request, sociallogin)
        else:
            adapter = get_account_adapter()
            user = adapter.new_user(request)
            user_email(user, email)
            user.password = signup['password']
            adapter.populate_username(request, user)
            with transaction.atomic():
                user.save()
                setup_user_email(request, user, [])
            response = complete_signup(request, user=user)

        # 沿用原本的次數，不然換信箱的上限會重新計算
        state = request.session.get(EMAIL_VERIFICATION_CODE_SESSION_KEY)
        if state:
            state['change_count'] = change_count
            request.session.modified = True
        return response

    # allauth 65.21.0 漏寫這個方法，更改信箱時格式不正確會變成 500
    def _change_form_invalid(self, form):
        return self.render_to_response(self.get_context_data(form=form))

    def dispatch(self, request, *args, **kwargs):
        response = super().dispatch(request, *args, **kwargs)
        # 驗證完成後重新整理這一頁，allauth 會帶到信箱管理頁，改成回到課表
        if request.method == 'GET' and request.user.is_authenticated and response.status_code == 302:
            return redirect('my_timetable')
        return response


def _minutes_between(earlier, later):
    day = datetime(2000, 1, 1)
    return (datetime.combine(day, later) - datetime.combine(day, earlier)) / timedelta(minutes=1)


def period_rows(now=None):
    rows = []
    previous = None
    for period in Period.objects.all():
        label = ''
        if previous and _minutes_between(previous.end_time, period.start_time) >= BREAK_MINUTES:
            noon = previous.end_time.replace(hour=LUNCH_MARKER[0], minute=LUNCH_MARKER[1])
            label = '午休' if previous.end_time <= noon <= period.start_time else '休息'
        rows.append({
            'period': period,
            'is_now': bool(now and period.start_time <= now <= period.end_time),
            'break_label': label,
            'break_time': label and f'{previous.end_time:%H:%M}–{period.start_time:%H:%M}',
        })
        previous = period
    return rows


def text_length(text, unit):
    return sum(unit * (0.55 if ord(char) < 128 else 1) for char in text)


def fits_vertically(cell):
    if cell['rowspan'] < 2:
        return False
    height = cell['rowspan'] * TILE_HEIGHT + (cell['rowspan'] - 1) * TILE_GAP - TILE_PADDING
    small = [cell['room'], *cell['details']]
    return (
        text_length(cell['name'], CHAR_HEIGHT) <= height
        and all(len(text) * SMALL_CHAR_HEIGHT <= height for text in small)
    )


def build_grid(slots, detail, today, now):
    rows = period_rows(now)
    days = list(Weekday.values)
    by_cell = {(slot.weekday, slot.period_id): slot for slot in slots}

    for index, row in enumerate(rows):
        row['cells'] = []
        for day in days:
            slot = by_cell.get((day, row['period'].id))
            above = rows[index - 1]['cells'][len(row['cells'])] if index else None
            if slot and above is not None and not row['break_label']:
                owner = above.get('merged_into') or above
                if owner.get('course_id') == slot.course_id and owner.get('room') == slot.room.name:
                    owner['rowspan'] += 1
                    row['cells'].append({
                        'skip': True,
                        'merged_into': owner,
                        'course_id': slot.course_id,
                        'name': slot.course.name,
                        'details': [detail(slot)],
                        'room': slot.room.name,
                    })
                    continue
            row['cells'].append(
                {
                    'course_id': slot.course_id,
                    'name': slot.course.name,
                    'details': [detail(slot)],
                    'room': slot.room.name,
                    'fill': slot.course_id % FILL_COUNT,
                    'rowspan': 1,
                } if slot else {'empty': True, 'weekend': day > 5, 'today': day == today}
            )
    for row in rows:
        for cell in row['cells']:
            if 'name' in cell and not cell.get('skip'):
                cell['vertical'] = fits_vertically(cell)
    return {
        'days': [
            {
                'number': day,
                'label': WEEKDAY_LABELS[day],
                'weekend': day > 5,
                'has_lessons': any(slot.weekday == day for slot in slots),
                'lesson_count': sum(slot.weekday == day for slot in slots),
            }
            for day in days
        ],
        'rows': rows,
        'has_weekend': any(slot.weekday > 5 for slot in slots),
    }


def _timetable_page(request, pk, queryset, field, detail, kind):
    local_now = timezone.localtime()
    items = list(queryset)
    if pk:
        current = next((item for item in items if item.pk == pk), None)
        if current is None:
            raise Http404
    else:
        current = items[0] if items else None
    context = {
        'kind': kind,
        'nav': kind,
        'items': items,
        'current': current,
        'today': local_now.isoweekday(),
        'today_date': local_now.date(),
    }
    if current:
        slots = list(
            Slot.objects.filter(**{field: current})
            .select_related('course', 'teacher', 'class_group', 'room', 'period')
        )
        context['grid'] = build_grid(slots, detail, local_now.isoweekday(), local_now.time())
        context['lesson_count'] = len(slots)
        context['course_count'] = len({slot.course_id for slot in slots})
    return render(request, 'schedule/timetable.html', context)


def class_timetable(request, pk=None):
    return _timetable_page(
        request, pk, ClassGroup.objects.all(), 'class_group',
        lambda slot: slot.teacher.name, 'class',
    )


def teacher_timetable(request, pk=None):
    visible = Q(is_approved=True)
    if request.user.is_authenticated:
        # 還沒核准的教師只有本人看得到，否則本人的首頁會變成 404
        visible |= Q(pk__in=Profile.objects.filter(user=request.user, teacher__isnull=False).values('teacher'))
    return _timetable_page(
        request, pk, Teacher.objects.filter(visible), 'teacher',
        lambda slot: slot.class_group.name, 'teacher',
    )


def _course_override_state(user, profile):
    base_courses = Course.objects.filter(class_group=profile.class_group) if profile.class_group_id else Course.objects.none()
    base_ids = set(base_courses.values_list('id', flat=True))
    required_ids = set(base_courses.filter(is_required=True).values_list('id', flat=True))
    overrides = {
        override.course_id: override.action
        for override in CourseOverride.objects.filter(user=user)
    }
    selected_ids = (base_ids - {
        course_id for course_id, action in overrides.items()
        if action == CourseOverride.Action.DROP
    }) | {
        course_id for course_id, action in overrides.items()
        if action == CourseOverride.Action.ADD
    } | required_ids
    return base_ids, required_ids, selected_ids, overrides


@login_required
def my_timetable(request):
    profile = Profile.objects.select_related('class_group', 'teacher').filter(user=request.user).first()
    if profile is None:
        return redirect('class_index' if request.user.is_staff else 'onboarding')
    if profile.role == Profile.Role.TEACHER:
        return redirect('teacher_timetable', pk=profile.teacher_id)

    _, required_ids, selected_ids, _ = _course_override_state(request.user, profile)
    courses = Course.objects.select_related('class_group', 'teacher').prefetch_related(
        'slots__room', 'slots__period'
    )
    data = {
        'periods': [
            {
                'id': row['period'].id,
                'code': row['period'].code,
                'start': f"{row['period'].start_time:%H:%M}",
                'end': f"{row['period'].end_time:%H:%M}",
                'breakLabel': row['break_label'],
                'breakTime': row['break_time'],
            }
            for row in period_rows()
        ],
        'classes': [{'id': c.id, 'name': c.name} for c in ClassGroup.objects.all()],
        'weekdays': [{'number': n, 'label': label} for n, label in Weekday.choices],
        'courses': [
            {
                'id': course.id,
                'name': course.name,
                'classId': course.class_group_id,
                'className': course.class_group.name,
                'teacher': course.teacher.name,
                'isRequired': course.is_required,
                'slots': [
                    {'day': s.weekday, 'period': s.period_id, 'room': s.room.name}
                    for s in course.slots.all()
                ],
            }
            for course in courses
        ],
        'selectedIds': sorted(selected_ids),
        'requiredIds': sorted(required_ids),
        'defaultClassId': profile.class_group_id,
    }
    return render(
        request, 'schedule/my_timetable.html',
        {
            'data': data,
            'nav': 'my',
            'today_date': timezone.localtime().date(),
            'save_url': 'update_my_timetable',
        },
    )


@login_required
def update_my_timetable(request):
    if request.method != 'POST':
        return JsonResponse({'error': '請使用 POST 儲存課表。'}, status=405)
    # 瀏覽器直接送出表單時不會帶課程清單，不能當成「全部退選」
    if request.headers.get('X-Requested-With') != 'XMLHttpRequest':
        return JsonResponse({'error': '課表沒有儲存，請回到課表頁按「儲存變更」。'}, status=400)
    profile = Profile.objects.select_related('class_group').filter(
        user=request.user, role=Profile.Role.STUDENT
    ).first()
    if profile is None:
        return JsonResponse({'error': '請先完成學生身分設定。'}, status=403)

    try:
        requested_ids = {int(value) for value in request.POST.getlist('course_ids')}
        removed_ids = {int(value) for value in request.POST.getlist('removed_ids')}
    except (TypeError, ValueError):
        return JsonResponse({'error': '課程資料無效，請重新整理後再試。'}, status=400)

    # 在 Python 比對而不是用 pk__in 查詢，超出資料庫整數範圍的編號才不會變成 500
    if requested_ids - set(Course.objects.values_list('id', flat=True)):
        return JsonResponse({'error': '部分課程已不存在，請重新整理課表。'}, status=400)

    base_ids, required_ids, current_ids, overrides = _course_override_state(request.user, profile)
    locked_ids = required_ids & removed_ids
    if locked_ids:
        names = '、'.join(Course.objects.filter(pk__in=locked_ids).values_list('name', flat=True))
        return JsonResponse({'error': f'「{names}」是必修課，不能退選。請重新整理頁面後再試。'}, status=400)

    # 打開頁面後才新增的課，學生沒看過也沒按移除，不能當成退選
    unseen_ids = current_ids - requested_ids - removed_ids
    selected_ids = requested_ids | unseen_ids

    overlaps = {}
    slots = Slot.objects.filter(course_id__in=selected_ids).select_related(
        'course', 'period'
    )
    for slot in slots:
        key = (slot.weekday, slot.period_id)
        overlaps.setdefault(key, []).append(slot)
    conflicts = [
        {
            'day': Weekday(key[0]).label,
            'period': slots_in_cell[0].period.code,
            'courses': [slot.course.name for slot in slots_in_cell],
        }
        for key, slots_in_cell in overlaps.items()
        if len(slots_in_cell) > 1
    ]
    if conflicts:
        return JsonResponse({
            'error': (
                '課程資料在你編輯時更新了，和目前的選課衝堂，請重新整理頁面後再調整。' if unseen_ids
                else '課表有時段衝突，請調整選課後再儲存。'
            ),
            'conflicts': conflicts,
        }, status=409)

    with transaction.atomic():
        for course_id in base_ids | selected_ids | set(overrides):
            is_default = course_id in base_ids
            is_selected = course_id in selected_ids
            if is_default == is_selected:
                CourseOverride.objects.filter(user=request.user, course_id=course_id).delete()
                continue
            action = CourseOverride.Action.ADD if is_selected else CourseOverride.Action.DROP
            CourseOverride.objects.update_or_create(
                user=request.user,
                course_id=course_id,
                defaults={'action': action},
            )

    if unseen_ids:
        messages.success(request, '課表已儲存。課程資料在你編輯時有更新，請確認下面的課表。')
    return JsonResponse({
        'ok': True, 'selectedIds': sorted(selected_ids), 'reload': bool(unseen_ids),
    })


@login_required
def onboarding(request):
    if request.user.is_staff or Profile.objects.filter(user=request.user).exists():
        return redirect('my_timetable')
    form = OnboardingForm(request.POST if request.method == 'POST' else None)
    if request.method == 'POST' and form.is_valid():
        try:
            form.save(request.user)
        except IntegrityError:
            if Profile.objects.filter(user=request.user).exists():
                return redirect('my_timetable')
            form.add_error(None, '儲存時發生衝突，請再試一次')
        else:
            return redirect('my_timetable')
    return render(request, 'schedule/onboarding.html', {'form': form})


@login_required
def delete_account(request):
    # 管理員不能刪除自己，避免網站沒有管理員
    if request.user.is_staff:
        return render(request, 'account/delete_account.html')
    form = DeleteAccountForm(request.user, request.POST if request.method == 'POST' else None)
    if request.method == 'POST':
        limited = ratelimit.consume_or_429(request, action='reauthenticate', user=request.user)
        if limited:
            return limited
        if form.is_valid():
            form.save()
            logout(request)
            messages.success(request, '帳號已刪除。之後可以用同一個信箱重新註冊。')
            return redirect('account_login')
    return render(request, 'account/delete_account.html', {'form': form})


def py_han(request):
    return render(request, "schedule/py_han.html", {"nav": "han"})

def py_hsin(request):
    return render(request, "schedule/py_hsin.html", {"nav": "hsin"})

def py_hy(request):
    return render(request, "schedule/py_hy.html", {"nav": "hy"})

def py_jai_chen(request):
    return render(request, "schedule/py_jai_chen.html", {"nav": "jai_chen"})
