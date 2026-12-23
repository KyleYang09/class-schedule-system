from datetime import date, time
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.urls import reverse

from .models import ClassGroup, Period, Profile, Slot, Teacher, Term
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
