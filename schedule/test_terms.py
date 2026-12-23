from datetime import date, time
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from .models import ClassGroup, Course, CourseOverride, Period, Profile, Slot, Teacher, Term
from .tests import ScheduleData, login_student, make_course, make_term


class TermData(ScheduleData):
    """今天是 115-1 的 2026-12-23；class_a 兩個學期都有課，class_b 只有 115-1。"""

    today = date(2026, 12, 23)

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.next_term = make_term(115, 2, date(2027, 2, 1))
        cls.next_course = make_course(cls.class_a, '資料庫', cls.teacher_a, term=cls.next_term)
        cls.n11 = Period.objects.create(division='night', number=11, start_time=time(18, 30), end_time=time(19, 15))
        for course in (cls.course, cls.other, cls.next_course):
            Slot.objects.create(course=course, weekday=1, period=cls.p1, room=cls.room_a)

    def setUp(self):
        self.go_to(self.today)

    def go_to(self, today):
        patcher = patch('schedule.models.timezone.localdate', return_value=today)
        patcher.start()
        self.addCleanup(patcher.stop)

    def class_page(self, class_group, term=None):
        url = reverse('class_timetable', args=[class_group.pk])
        return self.client.get(url, {'term': term} if term else {})

    def teacher_page(self, teacher, term=None):
        url = reverse('teacher_timetable', args=[teacher.pk])
        return self.client.get(url, {'term': term} if term else {})


class TermSwitchTests(TermData):
    def test_default_term_follows_the_date(self):
        self.go_to(date(2027, 1, 31))
        self.assertContains(self.class_page(self.class_a), '程式設計')
        self.go_to(date(2027, 2, 1))
        response = self.class_page(self.class_a)
        self.assertContains(response, '資料庫')
        self.assertNotContains(response, '程式設計')

    def test_term_parameter_switches_courses(self):
        for page in (self.class_page(self.class_a, '115-2'), self.teacher_page(self.teacher_a, '115-2')):
            self.assertContains(page, '資料庫')
            self.assertNotContains(page, '程式設計')

    def test_unknown_term_returns_404(self):
        for code in ('999-9', 'abc'):
            with self.subTest(code=code):
                self.assertEqual(self.class_page(self.class_a, code).status_code, 404)
                self.assertEqual(self.client.get(reverse('teacher_index'), {'term': code}).status_code, 404)

    def test_switch_marks_selected_and_current_term(self):
        response = self.class_page(self.class_a, '115-2')
        path = reverse('class_timetable', args=[self.class_a.pk])
        self.assertContains(response, f'<a href="{path}">115-1<small>目前</small></a>', html=True)
        self.assertContains(response, f'<a href="{path}?term=115-2" aria-current="page">115-2</a>', html=True)

    def test_picker_links_keep_the_term(self):
        path = reverse('class_timetable', args=[self.class_a.pk])
        self.assertContains(self.class_page(self.class_a, '115-2'), f'href="{path}?term=115-2"')
        picker = self.class_page(self.class_a).content.decode().split('id="picker-list"')[1].split('</ul>')[0]
        self.assertNotIn('?term=', picker)

    def test_switch_is_hidden_with_one_term(self):
        self.next_course.delete()
        self.next_term.delete()
        self.assertNotContains(self.class_page(self.class_a), 'term-switch')

    def test_no_terms_at_all(self):
        for course in (self.course, self.other, self.next_course):
            course.delete()
        Term.objects.all().delete()
        for name in ('class_index', 'teacher_index'):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200)

    def test_now_is_only_marked_in_the_current_term(self):
        with patch('schedule.views.timezone.localtime') as localtime:
            localtime.return_value.time.return_value = time(8, 30)
            localtime.return_value.isoweekday.return_value = 3
            localtime.return_value.date.return_value = self.today
            self.assertContains(self.class_page(self.class_a), '<em>現在</em>')
            self.assertNotContains(self.class_page(self.class_a, '115-2'), '<em>現在</em>')


class ClassListTests(TermData):
    def names(self, response):
        return [item.name for item in response.context['items']]

    def test_list_shows_classes_with_courses_in_the_term(self):
        ClassGroup.objects.create(name='沒課的班')
        self.assertEqual(self.names(self.class_page(self.class_a)), ['資工一甲', '資工二甲'])
        self.assertEqual(self.names(self.class_page(self.class_a, '115-2')), ['資工一甲'])

    def test_class_without_courses_in_the_term_says_so(self):
        response = self.class_page(self.class_b, '115-2')
        self.assertContains(response, '還沒有安排任何課程')
        self.assertContains(response, '資工二甲')

    def test_external_class_is_neither_listed_nor_reachable(self):
        external = ClassGroup.objects.create(name='四技資管一年甲班', kind='external')
        course = make_course(external, '會計', self.teacher_a)
        self.slot(course, 1, self.p2)
        self.assertNotIn(external.name, self.names(self.class_page(self.class_a)))
        self.assertEqual(self.class_page(external).status_code, 404)
        self.assertContains(self.teacher_page(self.teacher_a), external.name)


class TeacherPageTests(TermData):
    def names(self, **query):
        return {item.name for item in self.client.get(reverse('teacher_index'), query).context['items']}

    def test_list_shows_teachers_with_courses_or_approved_self_added(self):
        user = get_user_model().objects.create_user(username='added')
        Teacher.objects.create(name='自行新增', created_by=user)
        Teacher.objects.create(name='待核准', created_by=user, is_approved=False)
        Teacher.objects.create(name='已離職')
        self.assertEqual(self.names(), {'王志明', '李雅婷', '自行新增'})
        self.assertEqual(self.names(term='115-2'), {'王志明', '自行新增'})

    def test_night_courses_have_their_own_table(self):
        external = ClassGroup.objects.create(name='進四技資管一年甲班', kind='external')
        self.slot(make_course(external, '夜間會計', self.teacher_a), 2, self.n11)
        response = self.teacher_page(self.teacher_a)
        self.assertEqual([grid['title'] for grid in response.context['grids']], ['日間', '進修部'])
        day, night = response.context['grids']
        self.assertEqual([row['period'].number for row in night['rows']], [11])
        self.assertNotIn(11, [row['period'].number for row in day['rows']])
        self.assertContains(response, '共 2 門課、每週 2 節')
        self.assertContains(response, '<h2 class="grid-title">進修部</h2>', html=True)

    def test_day_only_page_has_no_section_titles(self):
        self.assertNotContains(self.teacher_page(self.teacher_a), 'grid-title')

    def test_night_only_teacher_has_one_table(self):
        external = ClassGroup.objects.create(name='進四技資管一年甲班', kind='external')
        teacher = Teacher.objects.create(name='夜間老師')
        self.slot(make_course(external, '夜間會計', teacher), 2, self.n11)
        response = self.teacher_page(teacher)
        self.assertEqual([grid['title'] for grid in response.context['grids']], ['進修部'])
        self.assertContains(response, 'grid-title')

    def test_teacher_can_open_own_page_before_approval(self):
        teacher = Teacher.objects.create(name='待核准', is_approved=False)
        self.assertEqual(self.teacher_page(teacher).status_code, 404)
        user = get_user_model().objects.create_user(username='teacher')
        Profile.objects.create(user=user, role='teacher', teacher=teacher)
        self.client.force_login(user)
        response = self.client.get(reverse('my_timetable'), follow=True)
        self.assertContains(response, '待核准')
        self.assertContains(response, '還沒有安排任何課程')

    def test_student_cannot_open_unapproved_teacher(self):
        login_student(self.client, self.class_a)
        teacher = Teacher.objects.create(name='待核准', is_approved=False)
        self.assertEqual(self.teacher_page(teacher).status_code, 404)


class MyTimetableTests(TermData):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.elective = make_course(cls.class_a, '日文', cls.teacher_b, is_required=False)
        cls.section_a = make_course(cls.class_a, '英文寫作(A組)', cls.teacher_a, choice_group='英文寫作')
        cls.section_b = make_course(cls.class_a, '英文寫作(B組)', cls.teacher_b, choice_group='英文寫作')
        cls.next_elective = make_course(cls.class_a, '韓文', cls.teacher_b, is_required=False, term=cls.next_term)
        cls.external = ClassGroup.objects.create(name='四技資管一年甲班', kind='external')
        cls.external_course = make_course(cls.external, '統計', cls.teacher_a)
        for course, period in (
            (cls.elective, cls.p2), (cls.section_a, cls.p3), (cls.section_b, cls.p3),
            (cls.next_elective, cls.p2), (cls.external_course, cls.p5),
        ):
            Slot.objects.create(course=course, weekday=1, period=period, room=cls.room_a)

    def setUp(self):
        super().setUp()
        self.user = login_student(self.client, self.class_a)

    def page_data(self, **query):
        return self.client.get(reverse('my_timetable'), query).context['data']

    def save(self, *courses, removed=(), term='115-1'):
        return self.client.post(
            reverse('update_my_timetable'), {
                'term': term,
                'course_ids': [course.pk for course in courses],
                'removed_ids': [course.pk for course in removed],
            },
            headers={'X-Requested-With': 'XMLHttpRequest'},
        )

    def chosen(self):
        return set(self.user.course_overrides.values_list('course__name', flat=True))

    def test_only_ungrouped_required_courses_are_added(self):
        data = self.page_data()
        self.assertEqual(data['selectedIds'], [self.course.pk])
        self.assertEqual(data['requiredIds'], [self.course.pk])
        self.assertEqual(self.page_data(term='115-2')['selectedIds'], [self.next_course.pk])

    def test_missing_groups_are_listed_until_one_is_chosen(self):
        self.assertEqual(self.page_data()['missingGroups'], ['英文寫作'])
        self.assertEqual(self.page_data(term='115-2')['missingGroups'], [])
        response = self.save(self.course)
        self.assertEqual(response.json()['missingGroups'], ['英文寫作'])
        response = self.save(self.course, self.section_b)
        self.assertEqual(response.json()['missingGroups'], [])
        self.assertEqual(self.page_data()['missingGroups'], [])

    def test_saving_one_term_keeps_the_other(self):
        self.assertEqual(self.save(self.course, self.elective).status_code, 200)
        self.assertEqual(self.save(self.next_course, self.next_elective, term='115-2').status_code, 200)
        self.assertEqual(self.chosen(), {'日文', '韓文'})
        self.assertEqual(self.save(self.next_course, removed=[self.next_elective], term='115-2').status_code, 200)
        self.assertEqual(self.chosen(), {'日文'})
        self.assertEqual(self.page_data()['selectedIds'], sorted([self.course.pk, self.elective.pk]))

    def test_courses_outside_the_page_cannot_be_saved(self):
        for course in (self.next_elective, self.external_course):
            with self.subTest(course=course.name):
                self.assertEqual(self.save(self.course, course).status_code, 400)
        self.assertEqual(self.chosen(), set())

    def test_unknown_term_cannot_be_saved(self):
        for term in ('999-9', ''):
            with self.subTest(term=term):
                self.assertEqual(self.save(self.course, term=term).status_code, 400)

    def test_page_without_any_term(self):
        CourseOverride.objects.all().delete()
        Course.objects.all().delete()
        Term.objects.all().delete()
        response = self.client.get(reverse('my_timetable'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['data']['courses'], [])

    def test_required_course_cannot_be_dropped(self):
        self.assertEqual(self.save(self.elective, removed=[self.course]).status_code, 400)
        self.assertEqual(self.chosen(), set())

    def test_section_chosen_in_another_tab_is_kept(self):
        self.save(self.course, self.section_a)
        response = self.save(self.course, self.elective)
        self.assertEqual((response.json()['reload'], response.json()['missingGroups']), (True, []))
        self.assertEqual(self.chosen(), {'英文寫作(A組)', '日文'})

    def test_two_sections_at_the_same_time_conflict(self):
        response = self.save(self.course, self.section_a, self.section_b)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()['conflicts'][0]['period'], 3)
        self.assertEqual(self.chosen(), set())

    def test_page_lists_only_this_terms_five_year_courses(self):
        data = self.page_data()
        self.assertEqual(
            {course['name'] for course in data['courses']},
            {'程式設計', '資料結構', '日文', '英文寫作(A組)', '英文寫作(B組)'},
        )
        self.assertEqual([item['name'] for item in data['classes']], ['資工一甲', '資工二甲'])
        groups = {course['name']: course['choiceGroup'] for course in data['courses']}
        self.assertEqual((groups['英文寫作(A組)'], groups['日文']), ('英文寫作', ''))

    def test_page_only_uses_periods_it_shows(self):
        self.slot(self.course, 2, self.n11)
        data = self.page_data()
        shown = {period['id'] for period in data['periods']}
        used = {slot['period'] for course in data['courses'] for slot in course['slots']}
        self.assertLessEqual(used, shown)

    def test_five_year_class_cannot_use_night_periods(self):
        slot = Slot(course=self.course, weekday=2, period=self.n11, room=self.room_a)
        with self.assertRaisesMessage(ValidationError, '五專班級只能用日間節次'):
            slot.full_clean()
        slot.course = self.external_course
        slot.full_clean()

    def test_own_class_is_selectable_without_courses(self):
        self.next_course.delete()
        self.next_elective.delete()
        self.assertEqual([item['name'] for item in self.page_data(term='115-2')['classes']], ['資工一甲'])

    def test_page_has_term_switch_and_sends_the_term(self):
        response = self.client.get(reverse('my_timetable'), {'term': '115-2'})
        self.assertContains(response, '<input type="hidden" name="term" value="115-2">', html=True)
        self.assertContains(response, '<a href="/">115-1<small>目前</small></a>', html=True)
        self.assertEqual(self.client.get(reverse('my_timetable'), {'term': 'abc'}).status_code, 404)

    def test_period_without_time(self):
        Period.objects.create(number=10)
        periods = {period['number']: period for period in self.page_data()['periods']}
        self.assertEqual((periods[10]['start'], periods[10]['end']), ('', ''))
        self.assertEqual((periods[1]['start'], periods[1]['end']), ('08:15', '09:05'))

    def test_now_is_only_marked_in_the_current_term(self):
        self.assertIs(self.page_data()['isCurrentTerm'], True)
        self.assertIs(self.page_data(term='115-2')['isCurrentTerm'], False)

    def test_student_without_class_has_no_required_courses(self):
        self.user.profile.class_group = None
        self.user.profile.save()
        data = self.page_data()
        self.assertEqual((data['selectedIds'], data['missingGroups']), ([], []))
        self.assertEqual(self.save(self.elective).status_code, 200)

    def test_number_of_queries_does_not_grow_with_courses(self):
        with CaptureQueriesContext(connection) as before:
            self.page_data()
        for number in range(5):
            course = make_course(self.class_b, f'加開{number}', self.teacher_a)
            self.slot(course, 3, self.p1)
        with self.assertNumQueries(len(before)):
            self.page_data()
