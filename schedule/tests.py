import re
from datetime import time
from io import StringIO
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core import mail
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.html import strip_tags
from allauth.account.models import EmailAddress
from allauth.socialaccount.adapter import get_adapter
from allauth.socialaccount.models import SocialAccount
from dotenv import dotenv_values

from .models import ClassGroup, Course, CourseOverride, Period, Profile, Room, Slot, Teacher
from .views import build_grid, fits_vertically, period_rows, text_length


def login_staff(client):
    user = get_user_model().objects.create_user(
        username='boss', email='boss@example.com', password='unused-password', is_staff=True
    )
    client.force_login(user)
    return user


def login_student(client, class_group=None):
    """「我的課表」只開放給已完成身分設定的學生；class_group=None 等同選「我不在列表中」。"""
    user = get_user_model().objects.create_user(
        username='student', email='student@example.com', password='unused-password'
    )
    Profile.objects.create(user=user, role=Profile.Role.STUDENT, class_group=class_group)
    client.force_login(user)
    return user


class ScheduleData(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.p1 = Period.objects.create(code='1', start_time=time(8, 15), end_time=time(9, 5))
        cls.p2 = Period.objects.create(code='2', start_time=time(9, 10), end_time=time(10, 0))
        cls.p3 = Period.objects.create(code='3', start_time=time(10, 10), end_time=time(11, 0))
        cls.p5 = Period.objects.create(code='5', start_time=time(13, 30), end_time=time(14, 20))
        cls.p6 = Period.objects.create(code='6', start_time=time(14, 25), end_time=time(15, 15))
        cls.class_a = ClassGroup.objects.create(name='資工一甲')
        cls.class_b = ClassGroup.objects.create(name='資工二甲')
        cls.teacher_a = Teacher.objects.create(name='王志明')
        cls.teacher_b = Teacher.objects.create(name='李雅婷')
        cls.room_a = Room.objects.create(name='A101')
        cls.room_b = Room.objects.create(name='A102')
        cls.course = Course.objects.create(class_group=cls.class_a, name='程式設計', teacher=cls.teacher_a)
        cls.other = Course.objects.create(class_group=cls.class_b, name='資料結構', teacher=cls.teacher_b)

    def slot(self, course, weekday, period, room=None):
        return Slot.objects.create(
            course=course, weekday=weekday, period=period, room=room or self.room_a
        )


class SlotConstraintTests(ScheduleData):
    def assertRejected(self, **kwargs):
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.slot(**kwargs)

    def test_slot_copies_class_and_teacher_from_course(self):
        slot = self.slot(self.course, 1, self.p1)
        self.assertEqual(slot.class_group, self.class_a)
        self.assertEqual(slot.teacher, self.teacher_a)

    def test_same_class_cannot_have_two_courses_at_same_time(self):
        second = Course.objects.create(class_group=self.class_a, name='離散數學', teacher=self.teacher_b)
        self.slot(self.course, 1, self.p1)
        self.assertRejected(course=second, weekday=1, period=self.p1, room=self.room_b)

    def test_same_teacher_cannot_teach_two_classes_at_same_time(self):
        second = Course.objects.create(class_group=self.class_b, name='微積分', teacher=self.teacher_a)
        self.slot(self.course, 1, self.p1)
        self.assertRejected(course=second, weekday=1, period=self.p1, room=self.room_b)

    def test_same_room_cannot_be_used_twice_at_same_time(self):
        self.slot(self.course, 1, self.p1, self.room_a)
        self.assertRejected(course=self.other, weekday=1, period=self.p1, room=self.room_a)

    def test_same_period_on_different_days_is_allowed(self):
        self.slot(self.course, 1, self.p1)
        self.slot(self.course, 2, self.p1)
        self.assertEqual(Slot.objects.count(), 2)

    def test_weekday_must_be_between_one_and_seven(self):
        for weekday in (0, 8):
            with self.assertRaises(IntegrityError), transaction.atomic():
                self.slot(self.course, weekday, self.p1)

    def test_validation_reports_conflict_message_for_forms(self):
        self.slot(self.course, 1, self.p1, self.room_a)
        clash = Slot(course=self.other, weekday=1, period=self.p1, room=self.room_a)
        with self.assertRaises(ValidationError) as caught:
            clash.validate_constraints()
        self.assertIn('該教室在這個時段已被使用', str(caught.exception))

    def test_changing_course_teacher_updates_its_slots(self):
        slot = self.slot(self.course, 1, self.p1)
        self.course.teacher = self.teacher_b
        self.course.save()
        slot.refresh_from_db()
        self.assertEqual(slot.teacher, self.teacher_b)

    def test_moving_course_to_busy_teacher_time_fails_validation(self):
        self.slot(self.course, 1, self.p1, self.room_a)
        self.slot(self.other, 1, self.p1, self.room_b)
        self.course.teacher = self.teacher_b
        with self.assertRaises(ValidationError):
            self.course.clean()


class OtherModelConstraintTests(ScheduleData):
    def test_period_end_must_be_after_start(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Period.objects.create(code='9', start_time=time(10, 0), end_time=time(10, 0))

    def test_course_name_is_unique_within_a_class(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Course.objects.create(class_group=self.class_a, name='程式設計', teacher=self.teacher_b)

    def test_same_course_name_is_allowed_in_different_classes(self):
        Course.objects.create(class_group=self.class_b, name='程式設計', teacher=self.teacher_b)
        self.assertEqual(Course.objects.filter(name='程式設計').count(), 2)

    def test_periods_are_ordered_by_start_time(self):
        codes = list(Period.objects.values_list('code', flat=True))
        self.assertEqual(codes, ['1', '2', '3', '5', '6'])


class PeriodRowsTests(ScheduleData):
    def test_no_break_label_between_consecutive_periods(self):
        rows = period_rows()
        self.assertEqual([row['break_label'] for row in rows[:3]], ['', '', ''])

    def test_lunch_label_when_gap_covers_noon(self):
        row = next(row for row in period_rows() if row['period'].code == '5')
        self.assertEqual(row['break_label'], '午休')
        self.assertEqual(row['break_time'], '11:00–13:30')

    def test_generic_break_label_when_gap_misses_noon(self):
        Period.objects.create(code='8', start_time=time(17, 20), end_time=time(18, 10))
        row = next(row for row in period_rows() if row['period'].code == '8')
        self.assertEqual(row['break_label'], '休息')

    def test_current_period_is_marked(self):
        rows = period_rows(now=time(9, 30))
        self.assertEqual([row['period'].code for row in rows if row['is_now']], ['2'])

    def test_no_period_is_current_during_lunch(self):
        rows = period_rows(now=time(12, 30))
        self.assertFalse(any(row['is_now'] for row in rows))


class BuildGridTests(ScheduleData):
    def grid(self, today=1, now=time(8, 30)):
        slots = Slot.objects.select_related('course', 'teacher', 'class_group', 'room', 'period')
        return build_grid(list(slots), lambda s: s.teacher.name, today, now)

    def cells(self, grid, code):
        return next(row for row in grid['rows'] if row['period'].code == code)['cells']

    def test_always_shows_seven_days(self):
        grid = self.grid()
        self.assertEqual(len(grid['days']), 7)
        self.assertEqual([d['weekend'] for d in grid['days']], [False] * 5 + [True] * 2)
        for row in grid['rows']:
            self.assertEqual(len(row['cells']), 7)

    def test_has_weekend_only_when_weekend_slot_exists(self):
        self.slot(self.course, 1, self.p1)
        self.assertFalse(self.grid()['has_weekend'])
        self.slot(self.course, 6, self.p2)
        self.assertTrue(self.grid()['has_weekend'])

    def test_empty_cells_know_weekend_and_today(self):
        cells = self.cells(self.grid(today=3), '1')
        self.assertTrue(cells[2]['today'])
        self.assertFalse(cells[0]['today'])
        self.assertTrue(cells[5]['weekend'])

    def test_slot_cell_carries_course_details(self):
        self.slot(self.course, 2, self.p1)
        cell = self.cells(self.grid(), '1')[1]
        self.assertEqual(cell['name'], '程式設計')
        self.assertEqual(cell['room'], 'A101')
        self.assertEqual(cell['details'], ['王志明'])
        self.assertEqual(cell['rowspan'], 1)

    def test_consecutive_periods_of_same_course_and_room_merge(self):
        self.slot(self.course, 1, self.p1)
        self.slot(self.course, 1, self.p2)
        self.slot(self.course, 1, self.p3)
        first = self.cells(self.grid(), '1')[0]
        self.assertEqual(first['rowspan'], 3)
        self.assertTrue(self.cells(self.grid(), '2')[0]['skip'])
        self.assertTrue(self.cells(self.grid(), '3')[0]['skip'])

    def test_different_room_does_not_merge(self):
        self.slot(self.course, 1, self.p1, self.room_a)
        self.slot(self.course, 1, self.p2, self.room_b)
        grid = self.grid()
        self.assertEqual(self.cells(grid, '1')[0]['rowspan'], 1)
        self.assertNotIn('skip', self.cells(grid, '2')[0])

    def test_different_course_does_not_merge(self):
        second = Course.objects.create(class_group=self.class_a, name='離散數學', teacher=self.teacher_b)
        self.slot(self.course, 1, self.p1)
        self.slot(second, 1, self.p2)
        self.assertEqual(self.cells(self.grid(), '1')[0]['rowspan'], 1)

    def test_lunch_break_stops_merging(self):
        self.slot(self.course, 1, self.p3)
        self.slot(self.course, 1, self.p5)
        grid = self.grid()
        self.assertEqual(self.cells(grid, '3')[0]['rowspan'], 1)
        self.assertNotIn('skip', self.cells(grid, '5')[0])

    def test_merging_is_per_day(self):
        self.slot(self.course, 1, self.p1)
        self.slot(self.course, 2, self.p2)
        grid = self.grid()
        self.assertEqual(self.cells(grid, '1')[0]['rowspan'], 1)
        self.assertNotIn('skip', self.cells(grid, '2')[1])

    def test_current_period_flag_is_set_on_the_row(self):
        grid = self.grid(now=time(9, 30))
        self.assertEqual([r['period'].code for r in grid['rows'] if r['is_now']], ['2'])


class TextLayoutTests(SimpleTestCase):
    def test_ascii_characters_are_narrower_than_cjk(self):
        self.assertLess(text_length('ABCD', 20), text_length('資料結構', 20))

    def test_single_row_tile_is_never_vertical(self):
        cell = {'rowspan': 1, 'name': '程式', 'room': 'A101', 'details': ['王志明']}
        self.assertFalse(fits_vertically(cell))

    def test_tall_tile_with_short_text_is_vertical(self):
        cell = {'rowspan': 3, 'name': '程式設計', 'room': 'A101', 'details': ['王志明']}
        self.assertTrue(fits_vertically(cell))

    def test_long_name_does_not_fit_vertically(self):
        cell = {'rowspan': 2, 'name': '物件導向程式設計與實習', 'room': 'A101', 'details': ['王志明']}
        self.assertFalse(fits_vertically(cell))


class PageTests(ScheduleData):
    def setUp(self):
        self.slot(self.course, 1, self.p1)
        self.slot(self.other, 2, self.p2, self.room_b)

    def test_home_is_my_timetable(self):
        login_student(self.client, self.class_a)
        response = self.client.get('/')
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'schedule/my_timetable.html')

    def test_home_requires_login(self):
        response = self.client.get('/')
        self.assertRedirects(
            response, f"{reverse('account_login')}?next=/", fetch_redirect_response=False
        )

    def test_home_sends_user_without_profile_to_onboarding(self):
        user = get_user_model().objects.create_user(
            username='newcomer', email='newcomer@example.com', password='unused-password'
        )
        self.client.force_login(user)
        response = self.client.get('/')
        self.assertRedirects(response, reverse('onboarding'), fetch_redirect_response=False)

    def test_old_my_url_redirects_to_home(self):
        response = self.client.get('/my/')
        self.assertRedirects(response, '/', fetch_redirect_response=False)

    def test_list_pages_return_200(self):
        for name in ('class_index', 'teacher_index', 'py_han'):
            with self.subTest(name=name):
                self.assertEqual(self.client.get(reverse(name)).status_code, 200)

    def test_class_index_shows_first_class_timetable(self):
        response = self.client.get(reverse('class_index'))
        self.assertEqual(response.context['current'], self.class_a)
        self.assertContains(response, '程式設計')

    def test_class_page_shows_only_that_classes_courses(self):
        response = self.client.get(reverse('class_timetable', args=[self.class_a.pk]))
        self.assertContains(response, '程式設計')
        self.assertNotContains(response, '資料結構')

    def test_class_page_summary_counts(self):
        response = self.client.get(reverse('class_timetable', args=[self.class_a.pk]))
        self.assertEqual(response.context['lesson_count'], 1)
        self.assertEqual(response.context['course_count'], 1)

    def test_teacher_page_shows_class_name_as_detail(self):
        response = self.client.get(reverse('teacher_timetable', args=[self.teacher_a.pk]))
        self.assertContains(response, '資工一甲')

    def test_unknown_class_and_teacher_return_404(self):
        for name in ('class_timetable', 'teacher_timetable'):
            with self.subTest(name=name):
                self.assertEqual(self.client.get(reverse(name, args=[99999])).status_code, 404)

    def test_unknown_url_returns_404(self):
        self.assertEqual(self.client.get('/no-such-page/').status_code, 404)

    def test_my_timetable_exposes_all_courses_to_the_script(self):
        login_student(self.client, self.class_a)
        response = self.client.get('/')
        names = {course['name'] for course in response.context['data']['courses']}
        self.assertEqual(names, {'程式設計', '資料結構'})

    def test_my_timetable_course_lists_its_slots(self):
        login_student(self.client, self.class_a)
        response = self.client.get('/')
        course = next(c for c in response.context['data']['courses'] if c['name'] == '程式設計')
        self.assertEqual(
            course['slots'], [{'day': 1, 'period': self.p1.id, 'room': 'A101'}]
        )

    def test_my_timetable_exposes_period_times(self):
        login_student(self.client, self.class_a)
        response = self.client.get('/')
        first = response.context['data']['periods'][0]
        self.assertEqual((first['start'], first['end']), ('08:15', '09:05'))

    def test_navigation_marks_current_page(self):
        response = self.client.get(reverse('class_index'))
        self.assertContains(response, '<a href="/classes/" aria-current="page">')
        self.assertNotContains(response, '<a href="/" aria-current="page">')

    def test_nav_links_point_to_expected_urls(self):
        login_student(self.client, self.class_a)
        response = self.client.get('/')
        for name in ('my_timetable', 'class_index', 'teacher_index'):
            self.assertContains(response, f'href="{reverse(name)}"')


class EmptyDatabaseTests(TestCase):
    def test_pages_do_not_crash_without_data(self):
        login_student(self.client)
        for url in ('/', '/classes/', '/teachers/'):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)


@override_settings(DEBUG=True)
class SeedCommandTests(TestCase):
    def run_seed(self):
        call_command('seed_demo_data', stdout=StringIO())

    def test_creates_demo_data(self):
        self.run_seed()
        # 6 個示範班級各 5 門課，加上資管三甲的 11 門課與 9 位授課教師
        self.assertEqual(ClassGroup.objects.count(), 7)
        self.assertEqual(Teacher.objects.count(), 19)
        self.assertEqual(Course.objects.count(), 41)
        self.assertTrue(Period.objects.filter(code='1', start_time=time(8, 15)).exists())

    def test_can_be_run_twice_without_duplicates(self):
        self.run_seed()
        counts = (Course.objects.count(), Slot.objects.count(), Period.objects.count())
        self.run_seed()
        self.assertEqual(counts, (Course.objects.count(), Slot.objects.count(), Period.objects.count()))

    def test_every_course_has_at_least_one_slot(self):
        self.run_seed()
        self.assertFalse(Course.objects.filter(slots__isnull=True).exists())

    def test_seeded_data_has_a_weekend_class(self):
        self.run_seed()
        self.assertTrue(Slot.objects.filter(weekday__gte=6).exists())

    @override_settings(DEBUG=False)
    def test_refuses_to_run_outside_debug(self):
        from django.core.management.base import CommandError

        with self.assertRaises(CommandError):
            self.run_seed()


class EnvExampleTests(SimpleTestCase):
    def test_env_example_turns_on_smtp(self):
        values = dotenv_values(settings.BASE_DIR / '.env.example')
        self.assertEqual(values.get('EMAIL_HOST'), 'smtp.gmail.com')
        self.assertEqual(values.get('EMAIL_PORT'), '587')


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class EmailCodeVerificationTests(TestCase):
    email = 'newcomer@example.com'
    password = 'a-long-Unusual-pass-42'

    def setUp(self):
        # 寄信頻率限制記在快取，不清掉會影響下一個測試
        cache.clear()
        self.verify_url = reverse('account_email_verification_sent')

    def sign_up(self, email=None):
        return self.client.post(reverse('account_signup'), {
            'email': email or self.email,
            'password1': self.password,
            'password2': self.password,
        })

    def sent_code(self):
        return re.search(r'^Verification code: (\d{6})$', mail.outbox[-1].body, re.MULTILINE)[1]

    def is_verified(self):
        return EmailAddress.objects.get(email=self.email).verified

    def test_signup_sends_code_and_opens_code_page(self):
        response = self.sign_up()
        self.assertRedirects(response, self.verify_url)
        self.assertEqual(len(mail.outbox), 1)
        self.assertRegex(self.sent_code(), r'^\d{6}$')

        page = self.client.get(self.verify_url)
        self.assertTemplateUsed(page, 'account/auth_base.html')
        self.assertContains(page, self.email)
        self.assertContains(page, 'autocomplete="one-time-code"')
        self.assertContains(page, 'inputmode="numeric"')

    def test_email_has_html_part_with_selectable_code(self):
        self.sign_up()
        message = mail.outbox[0]
        code = self.sent_code()
        self.assertEqual(message.subject, f'{code} 是你的課表維護系統驗證碼（Verification code）')

        html, mimetype = message.alternatives[0]
        self.assertEqual(mimetype, 'text/html')
        # 驗證碼要自成一個元素、沒有空白或連字號，點一下就能整組選取並複製
        self.assertRegex(html, rf'<span[^>]*user-select:\s*all[^>]*>{code}</span>')
        self.assertNotIn('confirm-email', message.body + html)

    def test_email_wording_lets_gmail_detect_the_code(self):
        # Gmail App 靠內文判斷要不要顯示「Copy code」按鈕：英文標籤要緊接驗證碼，並註明時效與一次性
        self.sign_up()
        message = mail.outbox[0]
        code = self.sent_code()
        html_text = ' '.join(strip_tags(message.alternatives[0][0]).split())
        self.assertIn(f'Verification code: {code}', html_text)
        for body in (message.body, html_text):
            self.assertIn('This code is valid for 15 minutes and can only be used once.', body)
            self.assertEqual(re.findall(r'\d{4,}', body), [code])

    def test_correct_code_verifies_and_logs_in(self):
        self.sign_up()
        self.assertFalse(self.is_verified())
        response = self.client.post(self.verify_url, {'code': self.sent_code()})
        self.assertRedirects(response, reverse('onboarding'))
        self.assertTrue(self.is_verified())

    def test_wrong_code_shows_error_and_stays_unverified(self):
        self.sign_up()
        wrong = '000000' if self.sent_code() != '000000' else '111111'
        response = self.client.post(self.verify_url, {'code': wrong})
        self.assertContains(response, 'auth-form__error')
        self.assertFalse(self.is_verified())

    def test_three_wrong_codes_end_the_attempt(self):
        self.sign_up()
        code = self.sent_code()
        wrong = '000000' if code != '000000' else '111111'
        for _ in range(3):
            response = self.client.post(self.verify_url, {'code': wrong})
        self.assertRedirects(response, reverse('account_login'))
        self.client.post(self.verify_url, {'code': code})
        self.assertFalse(self.is_verified())

    def test_resend_replaces_the_code(self):
        self.sign_up()
        cache.clear()
        self.client.post(self.verify_url, {'action': 'resend'})
        self.assertEqual(len(mail.outbox), 2)
        response = self.client.post(self.verify_url, {'code': self.sent_code()})
        self.assertRedirects(response, reverse('onboarding'))

    def test_resend_button_disappears_after_two_resends(self):
        self.sign_up()
        self.assertContains(self.client.get(self.verify_url), 'value="resend"')
        for _ in range(2):
            cache.clear()
            self.client.post(self.verify_url, {'action': 'resend'})
        self.assertNotContains(self.client.get(self.verify_url), 'value="resend"')

    def test_unverified_user_gets_a_new_code_when_logging_in(self):
        self.sign_up()
        self.client.logout()
        cache.clear()
        response = self.client.post(
            reverse('account_login'), {'login': self.email, 'password': self.password}
        )
        self.assertRedirects(response, self.verify_url)
        self.assertEqual(len(mail.outbox), 2)

    def test_existing_email_is_not_revealed(self):
        user = get_user_model().objects.create_user(
            username='taken', email=self.email, password=self.password
        )
        EmailAddress.objects.create(user=user, email=self.email, verified=True, primary=True)
        response = self.sign_up()
        self.assertRedirects(response, self.verify_url)
        self.assertContains(self.client.get(self.verify_url), self.email)
        self.assertNotRegex(mail.outbox[0].body, r'Verification code|\b\d{6}\b')

    def test_resend_too_soon_shows_styled_page_and_keeps_code(self):
        self.sign_up()
        code = self.sent_code()
        response = self.client.post(self.verify_url, {'action': 'resend'})
        self.assertContains(response, '操作太頻繁', status_code=429)
        self.assertTemplateUsed(response, 'schedule/base.html')
        self.assertContains(response, f'href="{self.verify_url}"', status_code=429)

        response = self.client.post(self.verify_url, {'code': code})
        self.assertRedirects(response, reverse('onboarding'))

    def test_resend_button_waits_for_rate_limit(self):
        self.sign_up()
        self.assertContains(self.client.get(self.verify_url), 'data-wait="10"')

    def test_registered_email_gets_chinese_notice(self):
        self.sign_up()
        cache.clear()
        self.client_class().post(reverse('account_signup'), {
            'email': self.email, 'password1': self.password, 'password2': self.password,
        })
        message = mail.outbox[-1]
        self.assertEqual(message.subject, '這個信箱已經註冊過課表維護系統')
        self.assertIn(reverse('account_reset_password'), message.body)
        self.assertNotIn('You are receiving', message.body)

    def change_email(self, email):
        return self.client.post(self.verify_url, {'action': 'change', 'email': email})

    def test_mistyped_email_can_be_changed(self):
        self.sign_up('typo@example.com')
        old_code = self.sent_code()
        self.assertContains(self.client.get(self.verify_url), 'name="action" value="change"')

        self.assertRedirects(self.change_email('Newcomer@Example.com'), self.verify_url)
        self.assertEqual([address.lower() for address in mail.outbox[-1].to], [self.email])
        self.assertNotEqual(self.sent_code(), old_code)

        response = self.client.post(self.verify_url, {'code': self.sent_code()})
        self.assertRedirects(response, reverse('onboarding'))
        address = EmailAddress.objects.get()
        self.assertEqual((address.email, address.verified), (self.email, True))
        self.assertEqual(address.user.email, self.email)

    def test_invalid_new_email_keeps_change_form_open(self):
        self.sign_up()
        response = self.change_email('not-an-email')
        self.assertContains(response, '<details class="auth-change" open>')
        self.assertContains(response, 'auth-form__error', count=1)
        self.assertEqual(len(mail.outbox), 1)

    def test_changing_to_registered_email_sends_no_code(self):
        user = get_user_model().objects.create_user(username='taken', email='taken@example.com')
        EmailAddress.objects.create(user=user, email=user.email, verified=True, primary=True)
        self.sign_up()
        self.assertRedirects(self.change_email(user.email), self.verify_url)
        self.assertEqual(mail.outbox[-1].subject, '這個信箱已經註冊過課表維護系統')

        self.assertRedirects(self.change_email('another@example.com'), self.verify_url)
        response = self.client.post(self.verify_url, {'code': self.sent_code()})
        self.assertRedirects(response, reverse('onboarding'))

    def register(self, email):
        user = get_user_model().objects.create_user(username=email, email=email, password='other-Pass-77')
        EmailAddress.objects.create(user=user, email=email, verified=True, primary=True)
        return user

    def test_registered_email_can_be_changed(self):
        # 這個信箱已經有帳號，所以沒有等待驗證的使用者，但仍要能換成別的信箱繼續註冊
        taken = self.register('taken@example.com')
        self.sign_up(taken.email)
        self.assertContains(self.client.get(self.verify_url), 'value="change"')
        self.assertRedirects(self.change_email(self.email), self.verify_url)
        self.assertEqual(mail.outbox[-1].to, [self.email])

        response = self.client.post(self.verify_url, {'code': self.sent_code()})
        self.assertRedirects(response, reverse('onboarding'))
        user = get_user_model().objects.get(email=self.email)
        self.assertTrue(user.check_password(self.password))
        self.assertTrue(self.is_verified())
        taken.refresh_from_db()
        self.assertEqual(taken.email, 'taken@example.com')
        self.assertTrue(taken.check_password('other-Pass-77'))

    def test_registered_email_can_be_changed_more_than_once(self):
        self.register('taken@example.com')
        self.register('taken2@example.com')
        self.sign_up('taken@example.com')
        self.change_email('taken2@example.com')
        self.assertEqual(mail.outbox[-1].subject, '這個信箱已經註冊過課表維護系統')
        self.change_email('typo@example.com')
        self.change_email(self.email)
        response = self.client.post(self.verify_url, {'code': self.sent_code()})
        self.assertRedirects(response, reverse('onboarding'))
        self.assertEqual(get_user_model().objects.count(), 3)

    def test_code_page_does_not_reveal_registered_email(self):
        self.register('taken@example.com')
        pages = []
        for email in ('fresh@example.com', 'taken@example.com'):
            client = self.client_class()
            client.post(reverse('account_signup'), {
                'email': email, 'password1': self.password, 'password2': self.password,
            })
            html = client.get(self.verify_url).content.decode().replace(email, 'EMAIL')
            pages.append(re.sub(r'name="csrfmiddlewaretoken" value="[^"]+"', '', html))
        self.assertHTMLEqual(*pages)

    def test_retyping_the_current_email_keeps_the_code(self):
        self.sign_up()
        code = self.sent_code()
        cache.clear()
        response = self.change_email(self.email.upper())
        self.assertContains(response, '這就是目前的信箱')
        self.assertEqual(len(mail.outbox), 1)
        response = self.client.post(self.verify_url, {'code': code})
        self.assertRedirects(response, reverse('onboarding'))

    def test_can_change_back_to_own_first_email(self):
        self.register('taken@example.com')
        self.sign_up()
        self.change_email('taken@example.com')
        cache.clear()
        self.change_email(self.email)
        response = self.client.post(self.verify_url, {'code': self.sent_code()})
        self.assertRedirects(response, reverse('onboarding'))
        self.assertTrue(self.is_verified())

    def test_changing_back_too_soon_is_explained_in_the_form(self):
        self.sign_up('first@example.com')
        self.change_email(self.email)
        code = self.sent_code()
        response = self.change_email('first@example.com')
        self.assertContains(response, '請等 10 秒再試')
        self.assertContains(response, '<details class="auth-change" open>')
        response = self.client.post(self.verify_url, {'code': code})
        self.assertRedirects(response, reverse('onboarding'))

    def test_change_limit_is_explained(self):
        self.register('taken@example.com')
        for first in ('fresh@example.com', 'taken@example.com'):
            with self.subTest(first):
                self.client = self.client_class()
                self.sign_up(first)
                for number in range(settings.ACCOUNT_EMAIL_VERIFICATION_SUPPORTS_CHANGE):
                    self.assertContains(self.client.get(self.verify_url), 'value="change"')
                    self.change_email(f'{number}-{first}')
                page = self.client.get(self.verify_url)
                self.assertNotContains(page, 'value="change"')
                self.assertContains(page, '更改信箱的次數已用完')

    def test_unverified_user_who_logged_in_before_can_change_email(self):
        user = get_user_model().objects.create_user(
            username='old', email='typo@example.com', password=self.password, last_login=timezone.now(),
        )
        self.client.post(reverse('account_login'), {'login': user.email, 'password': self.password})
        self.assertRedirects(self.change_email(self.email), self.verify_url)
        response = self.client.post(self.verify_url, {'code': self.sent_code()})
        self.assertRedirects(response, reverse('onboarding'))
        user.refresh_from_db()
        self.assertEqual(user.email, self.email)

    def test_account_with_a_verified_email_is_not_changed_here(self):
        user = self.register(self.email)
        user.set_password(self.password)
        user.save()
        EmailAddress.objects.create(user=user, email='second@example.com')
        self.client.post(reverse('account_login'), {'login': 'second@example.com', 'password': self.password})
        self.assertNotContains(self.client.get(self.verify_url), 'value="change"')
        self.change_email('third@example.com')
        user.refresh_from_db()
        self.assertEqual(user.email, self.email)

    def test_pending_verification_from_before_the_update_can_start_over(self):
        self.register('taken@example.com')
        self.sign_up('taken@example.com')
        session = self.client.session
        session['account_email_verification_code'].pop('signup', None)
        session.save()
        self.assertRedirects(self.change_email(self.email), reverse('account_signup'))

    def leave_code_page(self):
        page = self.client.get(self.verify_url)
        self.assertNotContains(page, f'href="{reverse("account_signup")}"')
        self.assertContains(page, f'action="{reverse("account_logout")}"')
        response = self.client.post(reverse('account_logout'), {'next': reverse('account_login')})
        self.assertRedirects(response, reverse('account_login'))
        self.assertEqual(self.client.get(reverse('account_signup')).status_code, 200)

    def test_can_leave_code_page(self):
        # 還沒驗證完時，註冊頁和登入頁都會導回驗證碼頁，普通連結只會讓人原地打轉
        self.sign_up()
        for name in ('account_signup', 'account_login'):
            self.assertRedirects(self.client.get(reverse(name)), self.verify_url)
        self.leave_code_page()

    def test_can_leave_code_page_when_email_was_already_registered(self):
        user = get_user_model().objects.create_user(username='taken', email=self.email)
        EmailAddress.objects.create(user=user, email=self.email, verified=True, primary=True)
        self.sign_up()
        self.leave_code_page()

    def test_change_limit_resets_after_logging_in_again(self):
        self.sign_up()
        for number in range(settings.ACCOUNT_EMAIL_VERIFICATION_SUPPORTS_CHANGE):
            self.change_email(f'try{number}@example.com')
        self.assertNotContains(self.client.get(self.verify_url), 'value="change"')
        self.leave_code_page()
        cache.clear()
        self.client.post(
            reverse('account_login'), {'login': f'try{number}@example.com', 'password': self.password}
        )
        self.assertContains(self.client.get(self.verify_url), 'value="change"')


@patch(
    'allauth.socialaccount.providers.line.views.LineOAuth2Adapter.get_access_token_data',
    return_value={'access_token': 'token', 'token_type': 'Bearer'},
)
@patch('allauth.socialaccount.providers.line.views.LineOAuth2Adapter.complete_login')
class LineSignupTests(TestCase):
    email = 'line-user@example.com'

    def setUp(self):
        cache.clear()
        self.signup_url = reverse('socialaccount_signup')
        self.verify_url = reverse('account_email_verification_sent')

    def log_in_with_line(self, complete_login, client=None):
        """從按下「使用 LINE 登入」走到 LINE 導回網站，只替換掉對 LINE 的連線"""
        client = client or self.client
        complete_login.side_effect = lambda request, app, token, **kwargs: (
            get_adapter().get_provider(request, 'line').sociallogin_from_response(
                request, {'userId': 'U123', 'displayName': '小明'}
            )
        )
        response = client.post(reverse('line_login') + '?process=login')
        state = parse_qs(urlsplit(response.url).query)['state'][0]
        return client.get(reverse('line_callback'), {'code': 'code', 'state': state})

    def sent_code(self):
        return re.search(r'^Verification code: (\d{6})$', mail.outbox[-1].body, re.MULTILINE)[1]

    def test_first_login_asks_for_email_in_site_layout(self, complete_login, _):
        self.assertRedirects(self.log_in_with_line(complete_login), self.signup_url)
        page = self.client.get(self.signup_url)
        self.assertTemplateUsed(page, 'account/auth_base.html')
        self.assertContains(page, 'LINE')
        self.assertContains(page, 'name="email"')
        # 沒有 data-pending 就擋不住連按，第二次送出會變成 429
        self.assertContains(page, 'data-pending=')

    def test_email_code_completes_line_signup(self, complete_login, _):
        self.log_in_with_line(complete_login)
        response = self.client.post(self.signup_url, {'email': self.email})
        self.assertRedirects(response, self.verify_url)
        response = self.client.post(self.verify_url, {'code': self.sent_code()})
        self.assertRedirects(response, reverse('onboarding'))
        self.assertEqual(SocialAccount.objects.get(uid='U123').user.email, self.email)

    def test_mistyped_email_can_be_changed(self, complete_login, _):
        self.log_in_with_line(complete_login)
        self.client.post(self.signup_url, {'email': 'typo@example.com'})

        # 關掉網頁、換瀏覽器重新按 LINE 登入，仍會回到打錯的信箱，要能在這裡改掉
        cache.clear()
        other = self.client_class()
        self.assertRedirects(self.log_in_with_line(complete_login, other), self.verify_url)
        self.assertContains(other.get(self.verify_url), 'typo@example.com')
        response = other.post(self.verify_url, {'action': 'change', 'email': self.email})
        self.assertRedirects(response, self.verify_url)
        self.assertEqual(mail.outbox[-1].to, [self.email])
        response = other.post(self.verify_url, {'code': self.sent_code()})
        self.assertRedirects(response, reverse('onboarding'))
        self.assertEqual(SocialAccount.objects.get(uid='U123').user.email, self.email)

        # 之後按 LINE 直接登入，不再要求驗證
        response = self.log_in_with_line(complete_login, self.client_class())
        self.assertRedirects(response, reverse('onboarding'))

    def sign_up_with_registered_email(self, complete_login):
        user = get_user_model().objects.create_user(username='taken', email='taken@example.com')
        EmailAddress.objects.create(user=user, email=user.email, verified=True, primary=True)
        self.log_in_with_line(complete_login)
        self.assertRedirects(self.client.post(self.signup_url, {'email': user.email}), self.verify_url)
        self.assertEqual(mail.outbox[-1].subject, '這個信箱已經註冊過課表維護系統')

    def test_registered_email_can_be_changed(self, complete_login, _):
        self.sign_up_with_registered_email(complete_login)
        self.assertContains(self.client.get(self.verify_url), 'value="change"')
        response = self.client.post(self.verify_url, {'action': 'change', 'email': self.email})
        self.assertRedirects(response, self.verify_url)
        self.assertEqual(mail.outbox[-1].to, [self.email])
        response = self.client.post(self.verify_url, {'code': self.sent_code()})
        self.assertRedirects(response, reverse('onboarding'))
        user = SocialAccount.objects.get(uid='U123').user
        self.assertEqual(user.email, self.email)
        self.assertFalse(user.has_usable_password())

        response = self.log_in_with_line(complete_login, self.client_class())
        self.assertRedirects(response, reverse('onboarding'))

    def test_line_account_finished_in_another_browser_is_not_duplicated(self, complete_login, _):
        self.sign_up_with_registered_email(complete_login)
        other = self.client_class()
        self.log_in_with_line(complete_login, other)
        other.post(self.signup_url, {'email': self.email})
        response = self.client.post(self.verify_url, {'action': 'change', 'email': 'another@example.com'})
        self.assertRedirects(response, reverse('account_login'))
        self.assertEqual(SocialAccount.objects.count(), 1)

    def test_double_submit_shows_styled_page_and_line_login_recovers(self, complete_login, _):
        other = self.client_class()
        self.log_in_with_line(complete_login)
        self.log_in_with_line(complete_login, other)
        self.client.post(self.signup_url, {'email': self.email})
        response = other.post(self.signup_url, {'email': self.email})
        self.assertContains(response, '操作太頻繁', status_code=429)
        self.assertTemplateUsed(response, 'schedule/base.html')
        self.assertEqual(len(mail.outbox), 1)

        cache.clear()
        self.assertRedirects(self.log_in_with_line(complete_login, other), self.verify_url)
        self.assertEqual(len(mail.outbox), 2)
        response = other.post(self.verify_url, {'code': self.sent_code()})
        self.assertRedirects(response, reverse('onboarding'))

    def test_other_line_pages_use_site_layout(self, complete_login, _):
        for name in ('line_login', 'socialaccount_login_cancelled', 'socialaccount_login_error'):
            with self.subTest(name):
                self.assertTemplateUsed(self.client.get(reverse(name)), 'account/auth_base.html')


class SaveTimetableTests(ScheduleData):
    def setUp(self):
        self.course.is_required = False
        self.course.save()
        self.user = login_student(self.client, self.class_a)
        self.url = reverse('update_my_timetable')

    def save(self, *courses, removed=()):
        return self.client.post(
            self.url, {
                'course_ids': [course.pk for course in courses],
                'removed_ids': [course.pk for course in removed],
            },
            headers={'X-Requested-With': 'XMLHttpRequest'},
        )

    def test_native_form_submit_keeps_the_timetable(self):
        # 在搜尋框按 Enter 時，瀏覽器會直接送出沒有課程清單的表單
        response = self.client.post(self.url, {})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(CourseOverride.objects.exists())
        self.assertEqual(self.client.get('/').context['data']['selectedIds'], [self.course.pk])

    def test_editor_can_still_remove_every_elective(self):
        self.assertEqual(self.save(removed=[self.course]).status_code, 200)
        self.assertEqual(self.client.get('/').context['data']['selectedIds'], [])

    def test_editor_saves_course_from_another_class(self):
        self.assertEqual(self.save(self.course, self.other).status_code, 200)
        self.assertEqual(
            self.client.get('/').context['data']['selectedIds'],
            sorted([self.course.pk, self.other.pk]),
        )


    def test_course_added_while_editing_is_not_dropped(self):
        added = Course.objects.create(
            class_group=self.class_a, name='新開選修', teacher=self.teacher_b, is_required=False,
        )
        response = self.save(self.course)
        self.assertEqual(response.json()['selectedIds'], sorted([self.course.pk, added.pk]))
        self.assertTrue(response.json()['reload'])
        self.assertFalse(CourseOverride.objects.exists())

    def test_required_course_added_while_editing_is_included(self):
        added = Course.objects.create(class_group=self.class_a, name='新開必修', teacher=self.teacher_b)
        response = self.save(removed=[self.course])
        self.assertEqual(response.json().get('selectedIds'), [added.pk])

    def test_conflict_with_unseen_course_asks_for_reload(self):
        added = Course.objects.create(class_group=self.class_a, name='新開必修', teacher=self.teacher_a)
        self.slot(added, 1, self.p1)
        self.slot(self.other, 1, self.p1, self.room_b)
        response = self.save(self.course, self.other)
        self.assertEqual(response.status_code, 409)
        self.assertIn('重新整理', response.json()['error'])

    def test_dropped_course_stays_dropped_on_next_save(self):
        self.save(removed=[self.course])
        response = self.save(self.other)
        self.assertEqual(response.json()['selectedIds'], [self.other.pk])
        self.assertFalse(response.json()['reload'])

    def test_removing_required_course_names_it(self):
        self.course.is_required = True
        self.course.save()
        response = self.save(removed=[self.course])
        self.assertEqual(response.status_code, 400)
        self.assertIn('程式設計', response.json()['error'])

    def test_invalid_course_ids_are_rejected(self):
        for value in ('99999999999999999999', '-1', '0', 'abc'):
            with self.subTest(value=value):
                response = self.client.post(
                    self.url, {'course_ids': value}, headers={'X-Requested-With': 'XMLHttpRequest'},
                )
                self.assertEqual(response.status_code, 400)


class PendingTeacherTests(ScheduleData):
    NOTE = '等待管理員核准'

    def log_in_as_new_teacher(self, username='newbie', name='新老師'):
        user = get_user_model().objects.create_user(username=username, email=f'{username}@example.com')
        self.client.force_login(user)
        self.onboarding = self.client.post(reverse('onboarding'), {
            'role': 'teacher', 'teacher_choice': 'new', 'new_teacher_name': name,
        })
        return Teacher.objects.get(name=name)

    def test_new_teacher_sees_own_timetable_before_approval(self):
        teacher = self.log_in_as_new_teacher()
        self.assertFalse(teacher.is_approved)
        response = self.client.get('/', follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['current'], teacher)
        self.assertContains(response, self.NOTE)

    def test_note_disappears_after_approval(self):
        teacher = self.log_in_as_new_teacher()
        Teacher.objects.filter(pk=teacher.pk).update(is_approved=True)
        self.assertNotContains(self.client.get('/', follow=True), self.NOTE)

    def test_pending_teacher_stays_hidden_from_everyone_else(self):
        teacher = self.log_in_as_new_teacher()
        url = reverse('teacher_timetable', args=[teacher.pk])
        self.client.logout()
        for log_in in (lambda: None, lambda: login_student(self.client, self.class_a)):
            log_in()
            self.assertEqual(self.client.get(url).status_code, 404)
            self.assertNotContains(self.client.get(reverse('teacher_index')), teacher.name)


    def test_second_account_can_use_the_same_pending_name(self):
        # 同一位老師先後用信箱和 LINE 註冊，第二次時名字還在等待核准
        teacher = self.log_in_as_new_teacher()
        self.log_in_as_new_teacher(username='line-account')
        self.assertRedirects(self.onboarding, reverse('my_timetable'), fetch_redirect_response=False)
        self.assertEqual(teacher.profiles.count(), 2)

    def test_approved_name_must_be_chosen_from_the_list(self):
        self.log_in_as_new_teacher(name=self.teacher_a.name)
        self.assertContains(self.onboarding, '請從清單選擇')
        self.assertFalse(Profile.objects.exists())


class PeriodAdminTests(ScheduleData):
    def test_overlapping_period_is_rejected(self):
        for start, end in (((8, 30), (9, 30)), ((8, 0), (12, 0)), ((8, 20), (8, 30))):
            with self.subTest(start=start), self.assertRaisesMessage(ValidationError, '第 1 節'):
                Period(code='X', start_time=time(*start), end_time=time(*end)).full_clean()

    def test_adjacent_period_and_editing_itself_are_allowed(self):
        Period(code='X', start_time=time(9, 5), end_time=time(9, 10)).full_clean()
        self.p1.end_time = time(9, 0)
        self.p1.full_clean()


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class SitePagesTests(ScheduleData):
    PASSWORD = 'a-long-Unusual-pass-42'

    def setUp(self):
        cache.clear()
        self.user = login_student(self.client, self.class_a)
        self.user.set_password(self.PASSWORD)
        self.user.save()
        EmailAddress.objects.create(user=self.user, email=self.user.email, verified=True, primary=True)
        self.client.force_login(self.user, backend='django.contrib.auth.backends.ModelBackend')

    def test_account_pages_use_site_layout(self):
        for name in (
            'account_email', 'account_change_password', 'account_reauthenticate',
            'account_inactive', 'socialaccount_connections',
        ):
            with self.subTest(name=name):
                response = self.client.get(reverse(name))
                self.assertEqual(response.status_code, 200)
                self.assertTemplateUsed(response, 'account/auth_base.html')

    def test_line_user_without_password_gets_styled_set_password_page(self):
        self.user.set_unusable_password()
        self.user.save()
        self.client.force_login(self.user, backend='django.contrib.auth.backends.ModelBackend')
        url = reverse('account_set_password')
        self.assertTemplateUsed(self.client.get(url), 'account/auth_base.html')
        self.client.post(url, {'password1': self.PASSWORD, 'password2': self.PASSWORD})
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(self.PASSWORD))

    def test_change_password_works_and_reports_result(self):
        url = reverse('account_change_password')
        new = 'another-Unusual-pass-77'
        response = self.client.post(url, {
            'oldpassword': 'wrong', 'password1': new, 'password2': new,
        })
        self.assertContains(response, 'auth-form__error')
        response = self.client.post(url, {
            'oldpassword': self.PASSWORD, 'password1': new, 'password2': new,
        }, follow=True)
        self.assertContains(response, 'class="notice"')
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(new))

    def test_email_page_can_add_and_remove_address(self):
        url = reverse('account_email')
        extra = EmailAddress.objects.create(user=self.user, email='extra@example.com')
        response = self.client.get(url)
        self.assertContains(response, 'value="extra@example.com"')
        self.assertContains(response, 'name="action_add"')
        self.client.post(url, {'action_remove': '', 'email': extra.email})
        self.assertFalse(EmailAddress.objects.filter(pk=extra.pk).exists())

    def test_adding_an_address_can_be_cancelled_without_logging_out(self):
        self.client.post(reverse('account_email'), {'action_add': '', 'email': 'second@example.com'})
        page = self.client.get(reverse('account_email_verification_sent'))
        self.assertContains(page, '取消，返回信箱設定')
        self.assertNotContains(page, '返回登入')
        code = re.search(r'^Verification code: (\d{6})$', mail.outbox[0].body, re.M)[1]
        response = self.client.post(reverse('account_email_verification_sent'), {'code': code}, follow=True)
        self.assertTemplateUsed(response, 'schedule/my_timetable.html')
        self.assertContains(response, 'second@example.com')
        self.assertTrue(EmailAddress.objects.get(email='second@example.com').verified)

    def test_connections_page_lists_and_removes_line(self):
        account = SocialAccount.objects.create(user=self.user, provider='line', uid='U1')
        url = reverse('socialaccount_connections')
        self.assertContains(self.client.get(url), f'value="{account.pk}"')
        self.client.post(url, {'account': account.pk})
        self.assertFalse(SocialAccount.objects.exists())

    def test_reloading_code_page_after_verification_returns_to_timetable(self):
        response = self.client.get(reverse('account_email_verification_sent'))
        self.assertRedirects(response, reverse('my_timetable'), fetch_redirect_response=False)

    def test_login_message_does_not_show_up_after_logout(self):
        self.client.logout()
        self.client.post(reverse('account_login'), {'login': self.user.email, 'password': self.PASSWORD})
        self.client.get('/')
        response = self.client.post(reverse('account_logout'), follow=True)
        self.assertEqual([str(message) for message in response.context['messages']], ['您已登出。'])

    def test_messages_show_on_timetable_pages(self):
        for url in ('/', reverse('class_index')):
            with self.subTest(url=url), patch(
                'django.contrib.messages.context_processors.get_messages', return_value=['已完成'],
            ):
                self.assertContains(self.client.get(url), '已完成', count=1)

    def test_empty_day_says_today_only_for_today(self):
        response = self.client.get(reverse('class_index'))
        self.assertNotContains(response, '今天沒有課程')  # 沒有任何時段時不顯示課表
        today = response.context['today']
        self.slot(self.course, today % 7 + 1, self.p1)
        response = self.client.get(reverse('class_index'))
        self.assertContains(response, '今天沒有課程', count=1)
        self.assertContains(response, '這天沒有課程', count=5)

    def test_password_reset_pages_have_no_developer_notes(self):
        self.assertNotContains(self.client.get(reverse('account_reset_password_done')), 'runserver')

    def test_password_reset_email_uses_system_name(self):
        self.client.post(reverse('account_reset_password'), {'email': self.user.email})
        self.assertIn('課表維護系統 使用者', mail.outbox[0].body)

    def test_expired_form_page_is_readable(self):
        client = Client(enforce_csrf_checks=True)
        response = client.post(reverse('account_login'), {'login': 'a'})
        self.assertContains(response, '頁面已過期', status_code=403)
        self.assertNotContains(response, 'DEBUG', status_code=403)

    def test_signup_form_error_is_shown_once(self):
        self.client.logout()
        with patch('allauth.account.forms.SignupForm.clean', side_effect=ValidationError('整體錯誤')):
            response = self.client.post(reverse('account_signup'), {'email': 'x@example.com'})
        self.assertContains(response, '整體錯誤', count=1)


class CourseOverrideAdminTests(ScheduleData):
    def setUp(self):
        student = get_user_model().objects.create_user(username='s', email='s@example.com')
        self.override = CourseOverride.objects.create(user=student, course=self.other, action='add')
        self.staff = login_staff(self.client)

    def allow(self, *codenames):
        self.staff.user_permissions.set(Permission.objects.filter(
            content_type__app_label='schedule', codename__in=codenames,
        ))

    def test_course_with_overrides_can_be_deleted(self):
        self.allow('view_course', 'delete_course', 'delete_slot')
        url = reverse('admin:schedule_course_delete', args=[self.other.pk])
        self.assertFalse(self.client.get(url).context['perms_lacking'])
        self.client.post(url, {'post': 'yes'})
        self.assertFalse(Course.objects.filter(pk=self.other.pk).exists())
        self.assertFalse(CourseOverride.objects.exists())

    def test_courses_with_overrides_can_be_deleted_in_bulk(self):
        self.allow('view_course', 'delete_course', 'delete_slot')
        self.client.post(reverse('admin:schedule_course_changelist'), {
            'action': 'delete_selected', '_selected_action': self.other.pk, 'post': 'yes',
        })
        self.assertFalse(Course.objects.filter(pk=self.other.pk).exists())

    def test_staff_without_course_permission_cannot_delete(self):
        self.allow('view_course', 'delete_slot', 'delete_courseoverride')
        url = reverse('admin:schedule_course_delete', args=[self.other.pk])
        self.assertEqual(self.client.post(url, {'post': 'yes'}).status_code, 403)
        self.assertTrue(CourseOverride.objects.exists())

    def test_override_itself_cannot_be_deleted(self):
        self.allow('view_courseoverride', 'delete_courseoverride', 'delete_course')
        url = reverse('admin:schedule_courseoverride_delete', args=[self.override.pk])
        self.assertEqual(self.client.post(url, {'post': 'yes'}).status_code, 403)
        self.assertTrue(CourseOverride.objects.exists())


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class SharedNetworkLimitTests(TestCase):
    """同一間教室的人共用一個 IP，不能因為別人登入失敗或註冊就被擋住。"""
    PASSWORD = 'a-long-Unusual-pass-42'
    BLOCKED = '登入嘗試失敗次數過多'

    def setUp(self):
        cache.clear()
        self.user = get_user_model().objects.create_user(
            username='member', email='member@example.com', password=self.PASSWORD,
        )
        EmailAddress.objects.create(user=self.user, email=self.user.email, verified=True, primary=True)

    def log_in(self, email, password):
        return self.client.post(reverse('account_login'), {'login': email, 'password': password})

    def test_other_peoples_failures_do_not_block_login(self):
        for number in range(10):
            self.log_in(f'classmate{number}@example.com', 'wrong')
        self.assertEqual(self.log_in(self.user.email, self.PASSWORD).status_code, 302)

    def test_guessing_one_account_is_still_blocked(self):
        for _ in range(5):
            self.assertNotContains(self.log_in(self.user.email, 'wrong'), self.BLOCKED)
        self.assertContains(self.log_in(self.user.email, self.PASSWORD), self.BLOCKED)

    def test_a_whole_class_can_log_in_at_once(self):
        statuses = set()
        for _ in range(50):
            self.client.logout()
            statuses.add(self.log_in(self.user.email, self.PASSWORD).status_code)
        self.assertEqual(statuses, {302})

    def sign_up(self, count):
        return [
            self.client.post(reverse('account_signup'), {
                'email': f'student{number}@example.com', 'password1': '123', 'password2': '123',
            }).status_code
            for number in range(count)
        ]

    def test_a_whole_class_can_sign_up(self):
        self.assertEqual(set(self.sign_up(100)), {200})

    def test_signup_flood_is_still_blocked(self):
        self.assertEqual(self.sign_up(201)[-1], 429)


class AccountMenuTests(ScheduleData):
    def setUp(self):
        self.logout_form = f'<form class="account__logout" method="post" action="{reverse("account_logout")}">'

    def test_admin_link_is_only_for_staff(self):
        url = reverse('class_index')
        self.assertNotContains(self.client.get(url), '資料管理')
        login_student(self.client, self.class_a)
        self.assertNotContains(self.client.get(url), '資料管理')
        login_staff(self.client)
        self.assertContains(self.client.get(url), f'href="{reverse("admin:index")}"')

    def test_staff_opens_admin_without_second_login(self):
        user = login_staff(self.client)
        user.is_superuser = True
        user.save()
        self.assertEqual(self.client.get(reverse('admin:index')).status_code, 200)

    def test_visitor_sees_login_link_instead_of_logout(self):
        response = self.client.get(reverse('class_index'))
        self.assertContains(response, f'href="{reverse("account_login")}"')
        self.assertNotContains(response, self.logout_form)

    def test_user_sees_email_logout_and_delete(self):
        user = login_student(self.client, self.class_a)
        response = self.client.get('/')
        self.assertContains(response, user.email)
        self.assertContains(response, self.logout_form)
        self.assertContains(response, f'href="{reverse("delete_account")}"')
        self.assertNotContains(response, f'href="{reverse("account_login")}"')

    def test_staff_menu_has_logout_but_no_delete(self):
        login_staff(self.client)
        response = self.client.get(reverse('class_index'))
        self.assertContains(response, self.logout_form)
        self.assertNotContains(response, reverse('delete_account'))

    def test_logout_ends_session(self):
        login_student(self.client, self.class_a)
        response = self.client.post(reverse('account_logout'), follow=True)
        self.assertNotIn('_auth_user_id', self.client.session)
        self.assertTemplateUsed(response, 'account/login.html')

    def test_logout_page_uses_site_layout(self):
        login_student(self.client, self.class_a)
        response = self.client.get(reverse('account_logout'))
        self.assertTemplateUsed(response, 'account/auth_base.html')

    def test_onboarding_page_offers_logout_and_delete(self):
        user = get_user_model().objects.create_user(username='new', email='new@example.com')
        self.client.force_login(user)
        page = self.client.get(reverse('onboarding')).content.decode()
        board = page[page.index('<main'):]
        self.assertIn(self.logout_form, board)
        self.assertIn(reverse('delete_account'), board)
        # onboarding.js 取頁面上第一個 data-pending 表單，必須是身分表單
        first = page.index('data-pending')
        self.assertIn(reverse('onboarding'), page[page.rindex('<form', 0, first):first])

    def test_staff_with_profile_sees_own_timetable(self):
        user = login_student(self.client, self.class_a)
        user.is_staff = True
        user.save()
        self.assertTemplateUsed(self.client.get('/'), 'schedule/my_timetable.html')

    def test_staff_without_profile_goes_to_class_timetable(self):
        login_staff(self.client)
        self.assertRedirects(self.client.get('/'), reverse('class_index'))


class DeleteAccountTests(ScheduleData):
    def setUp(self):
        cache.clear()
        self.url = reverse('delete_account')
        self.users = get_user_model().objects

    def log_in(self, password='right-password', **profile):
        user = self.users.create_user(username='leaver', email='leaver@example.com', password=password)
        EmailAddress.objects.create(user=user, email=user.email, verified=True, primary=True)
        if profile:
            Profile.objects.create(user=user, **profile)
        self.client.force_login(user)
        return user

    def test_requires_login(self):
        self.assertRedirects(
            self.client.get(self.url), f"{reverse('account_login')}?next={self.url}",
            fetch_redirect_response=False,
        )

    def test_opening_the_page_deletes_nothing(self):
        user = self.log_in()
        response = self.client.get(self.url)
        self.assertTemplateUsed(response, 'account/auth_base.html')
        self.assertContains(response, user.email)
        self.assertContains(response, 'type="password"')
        self.assertTrue(self.users.filter(pk=user.pk).exists())

    def test_wrong_password_keeps_account(self):
        user = self.log_in()
        response = self.client.post(self.url, {'confirmation': 'wrong'})
        self.assertContains(response, '密碼不正確')
        self.assertTrue(self.users.filter(pk=user.pk).exists())

    def test_correct_password_deletes_personal_data_and_logs_out(self):
        user = self.log_in(role=Profile.Role.STUDENT, class_group=self.class_a)
        CourseOverride.objects.create(user=user, course=self.other, action='add')
        response = self.client.post(self.url, {'confirmation': 'right-password'}, follow=True)
        self.assertContains(response, '帳號已刪除')
        self.assertTemplateUsed(response, 'account/login.html')
        self.assertNotIn('_auth_user_id', self.client.session)
        self.assertFalse(self.users.filter(pk=user.pk).exists())
        for model in (Profile, CourseOverride, EmailAddress):
            self.assertFalse(model.objects.exists(), model)
        self.assertEqual(Course.objects.count(), 2)

    def test_line_account_confirms_with_email(self):
        user = self.log_in(password=None)
        SocialAccount.objects.create(user=user, provider='line', uid='U1')
        self.assertContains(self.client.get(self.url), 'type="email"')
        response = self.client.post(self.url, {'confirmation': 'someone@example.com'})
        self.assertContains(response, '信箱不相符')
        self.assertTrue(self.users.filter(pk=user.pk).exists())

        self.client.post(self.url, {'confirmation': ' Leaver@Example.com '})
        self.assertFalse(self.users.exists())
        self.assertFalse(SocialAccount.objects.exists())

    def test_teacher_timetable_is_kept(self):
        self.log_in(role=Profile.Role.TEACHER, teacher=self.teacher_a)
        self.client.post(self.url, {'confirmation': 'right-password'})
        self.assertFalse(self.users.exists())
        self.assertTrue(Teacher.objects.filter(pk=self.teacher_a.pk).exists())

    def test_only_unapproved_unused_teacher_names_are_removed(self):
        user = self.log_in()
        pending = Teacher.objects.create(name='待核准', is_approved=False, created_by=user)
        approved = Teacher.objects.create(name='已核准', created_by=user)
        teaching = Teacher.objects.create(name='有課', is_approved=False, created_by=user)
        Course.objects.create(class_group=self.class_a, name='統計', teacher=teaching)
        shared = Teacher.objects.create(name='他人使用', is_approved=False, created_by=user)
        other = self.users.create_user(username='other', email='other@example.com')
        Profile.objects.create(user=other, role=Profile.Role.TEACHER, teacher=shared)
        Profile.objects.create(user=user, role=Profile.Role.TEACHER, teacher=pending)

        self.client.post(self.url, {'confirmation': 'right-password'})
        self.assertFalse(self.users.filter(pk=user.pk).exists())
        self.assertFalse(Teacher.objects.filter(pk=pending.pk).exists())
        for teacher in (approved, teaching, shared):
            self.assertTrue(Teacher.objects.filter(pk=teacher.pk).exists(), teacher)

    def test_staff_cannot_delete_themselves(self):
        user = self.log_in()
        user.is_staff = True
        user.save()
        self.assertNotContains(self.client.get(self.url), 'name="confirmation"')
        self.client.post(self.url, {'confirmation': 'right-password'})
        self.assertTrue(self.users.filter(pk=user.pk).exists())

    def test_password_guessing_is_limited(self):
        self.log_in()
        statuses = [
            self.client.post(self.url, {'confirmation': 'wrong'}).status_code for _ in range(11)
        ]
        self.assertEqual(statuses[0], 200)
        self.assertEqual(statuses[-1], 429)

    def test_same_email_can_register_again(self):
        user = self.log_in()
        self.client.post(self.url, {'confirmation': 'right-password'})
        self.client.post(reverse('account_signup'), {
            'email': user.email, 'password1': 'a-long-Unusual-pass-42', 'password2': 'a-long-Unusual-pass-42',
        })
        self.assertTrue(self.users.filter(email=user.email).exists())
