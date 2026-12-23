from dataclasses import dataclass

from allauth.account.views import ConfirmEmailVerificationCodeView
from allauth.core import ratelimit
from django.contrib import messages
from django.contrib.auth import logout
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from .forms import DeleteAccountForm, OnboardingForm
from .grid import build_grid, period_rows, visible_periods
from .models import ClassGroup, Course, CourseOverride, Period, Profile, Slot, Teacher, Term, Weekday


class EmailCodeView(ConfirmEmailVerificationCodeView):
    # allauth 65.21.0 漏寫這個方法，更改信箱時格式不正確會變成 500
    def _change_form_invalid(self, form):
        return self.render_to_response(self.get_context_data(form=form))

    def dispatch(self, request, *args, **kwargs):
        response = super().dispatch(request, *args, **kwargs)
        # 驗證完成後重新整理這一頁，allauth 會帶到信箱管理頁，改成回到課表
        if request.method == 'GET' and request.user.is_authenticated and response.status_code == 302:
            return redirect('my_timetable')
        return response


def selected_term(request):
    """網址沒有指定學期時用目前學期；還沒有匯入任何課表時為 None。"""
    code = request.GET.get('term')
    if code is None:
        return Term.objects.current()
    try:
        return Term.objects.from_code(code)
    except Term.DoesNotExist:
        raise Http404 from None


def term_context(term):
    current = Term.objects.current()
    return {
        'terms': list(Term.objects.all()),
        'term': term,
        'current_term': current,
        'term_query': '' if term == current else f'?term={term.code}',
    }


def _timetable_page(request, pk, kind, term, listed, reachable, slots):
    """listed 是清單上的班級或教師；reachable 是可以直接用網址打開的範圍。"""
    local_now = timezone.localtime()
    items = list(listed)
    if pk:
        current = get_object_or_404(reachable, pk=pk)
    else:
        current = items[0] if items else None
    context = {
        'kind': kind,
        'nav': kind,
        'items': items,
        'current': current,
        'today': local_now.isoweekday(),
        'today_date': local_now.date(),
        **term_context(term),
    }
    if current:
        found = list(
            slots(current).filter(course__term=term)
            .select_related('course__class_group', 'room', 'period').prefetch_related('course__teachers')
        )
        now = local_now.time() if term == context['current_term'] else None
        periods = list(Period.objects.all())
        grids = []
        for division, title in Period.Division.choices:
            lessons = [slot for slot in found if slot.period.division == division]
            if lessons:
                shown = visible_periods(periods, lessons, division)
                grids.append({'title': title, **build_grid(lessons, shown, kind, context['today'], now)})
        context |= {
            'grids': grids,
            'lesson_count': sum(grid['lesson_count'] for grid in grids),
            'course_count': sum(grid['course_count'] for grid in grids),
            'has_weekend': any(grid['has_weekend'] for grid in grids),
            'show_titles': len(grids) > 1 or any(grid['title'] == Period.Division.NIGHT.label for grid in grids),
        }
    return render(request, 'schedule/timetable.html', context)


def class_timetable(request, pk=None):
    term = selected_term(request)
    classes = ClassGroup.objects.exclude(kind=ClassGroup.Kind.EXTERNAL)
    return _timetable_page(
        request, pk, 'class', term,
        listed=classes.filter(courses__term=term).distinct(),
        reachable=classes,
        slots=lambda class_group: Slot.objects.filter(course__class_group=class_group),
    )


def teacher_timetable(request, pk=None):
    term = selected_term(request)
    approved = Q(is_approved=True)
    # 還沒核准的教師只有本人看得到，否則本人的首頁會變成 404
    own = Q(profiles__user=request.user) if request.user.is_authenticated else Q(pk__in=[])
    return _timetable_page(
        request, pk, 'teacher', term,
        listed=Teacher.objects.filter(
            approved, Q(courses__term=term) | Q(created_by__isnull=False)
        ).distinct(),
        reachable=Teacher.objects.filter(approved | own).distinct(),
        slots=lambda teacher: Slot.objects.filter(course__teachers=teacher),
    )


@dataclass
class StudentCourses:
    required_ids: set[int]
    selected_ids: set[int]
    missing_groups: list[str]


def _selectable_courses(term):
    """學生可以放進個人課表的課程：這個學期、五專班級與選修清單。"""
    return Course.objects.filter(term=term).exclude(class_group__kind=ClassGroup.Kind.EXTERNAL)


def student_courses(user, profile, term):
    """班上的必修自動加入；分組必修要學生自己選，沒選的列在 missing_groups。"""
    selectable = _selectable_courses(term)
    required = selectable.filter(class_group=profile.class_group_id, is_required=True)
    required_ids, sections = set(), {}
    for course_id, group in required.values_list('id', 'choice_group'):
        if group:
            sections.setdefault(group, set()).add(course_id)
        else:
            required_ids.add(course_id)
    selected_ids = required_ids | set(
        selectable.filter(user_overrides__user=user).values_list('id', flat=True)
    )
    missing = [group for group, ids in sections.items() if not ids & selected_ids]
    return StudentCourses(required_ids, selected_ids, missing)


@login_required
def my_timetable(request):
    profile = Profile.objects.select_related('class_group', 'teacher').filter(user=request.user).first()
    if profile is None:
        return redirect('class_index' if request.user.is_staff else 'onboarding')
    if profile.role == Profile.Role.TEACHER:
        return redirect('teacher_timetable', pk=profile.teacher_id)

    term = selected_term(request)
    terms = term_context(term)
    chosen = student_courses(request.user, profile, term)
    classes = ClassGroup.objects.exclude(kind=ClassGroup.Kind.EXTERNAL).filter(
        Q(courses__term=term) | Q(pk=profile.class_group_id)
    ).distinct()
    courses = _selectable_courses(term).select_related('class_group').prefetch_related('teachers', 'slots__room')
    periods = list(Period.objects.filter(division=Period.Division.DAY))
    shown = {period.pk for period in periods}
    data = {
        'periods': [
            {
                'id': row['period'].id,
                'number': row['period'].number,
                'start': f"{row['period'].start_time:%H:%M}" if row['period'].start_time else '',
                'end': f"{row['period'].end_time:%H:%M}" if row['period'].end_time else '',
                'breakLabel': row['break_label'],
                'breakTime': row['break_time'],
            }
            for row in period_rows(periods)
        ],
        'classes': [{'id': c.id, 'name': c.name} for c in classes],
        'weekdays': [{'number': n, 'label': label} for n, label in Weekday.choices],
        'courses': [
            {
                'id': course.id,
                'name': course.name,
                'classId': course.class_group_id,
                'className': course.class_group.name,
                'teacher': course.teacher_names,
                'isRequired': course.is_required,
                'choiceGroup': course.choice_group,
                'slots': [
                    {'day': s.weekday, 'period': s.period_id, 'room': s.room.name}
                    for s in course.slots.all() if s.period_id in shown
                ],
            }
            for course in courses
        ],
        'selectedIds': sorted(chosen.selected_ids),
        'requiredIds': sorted(chosen.required_ids),
        'missingGroups': chosen.missing_groups,
        'defaultClassId': profile.class_group_id,
        'isCurrentTerm': term == terms['current_term'],
    }
    return render(
        request, 'schedule/my_timetable.html',
        {
            'data': data,
            'nav': 'my',
            'today_date': timezone.localtime().date(),
            'save_url': 'update_my_timetable',
            **terms,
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
        term = Term.objects.from_code(request.POST.get('term', ''))
    except (TypeError, ValueError, Term.DoesNotExist):
        return JsonResponse({'error': '課程資料無效，請重新整理後再試。'}, status=400)

    # 在 Python 比對而不是用 pk__in 查詢，超出資料庫整數範圍的編號才不會變成 500
    if requested_ids - set(_selectable_courses(term).values_list('id', flat=True)):
        return JsonResponse({'error': '部分課程已不存在，請重新整理課表。'}, status=400)

    before = student_courses(request.user, profile, term)
    locked_ids = before.required_ids & removed_ids
    if locked_ids:
        names = '、'.join(Course.objects.filter(pk__in=locked_ids).values_list('name', flat=True))
        return JsonResponse({'error': f'「{names}」是必修課，不能退選。請重新整理頁面後再試。'}, status=400)

    # 打開頁面後才加入的課，學生沒看過也沒按移除，不能當成退選
    unseen_ids = before.selected_ids - requested_ids - removed_ids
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
            'period': slots_in_cell[0].period.number,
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

    chosen_ids = selected_ids - before.required_ids
    with transaction.atomic():
        choices = CourseOverride.objects.filter(user=request.user, course__term=term)
        choices.exclude(course_id__in=chosen_ids).delete()
        for course_id in chosen_ids:
            CourseOverride.objects.get_or_create(user=request.user, course_id=course_id)

    if unseen_ids:
        messages.success(request, '課表已儲存。課程資料在你編輯時有更新，請確認下面的課表。')
    chosen = student_courses(request.user, profile, term)
    return JsonResponse({
        'ok': True,
        'selectedIds': sorted(chosen.selected_ids),
        'missingGroups': chosen.missing_groups,
        'reload': bool(unseen_ids),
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
