import json
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import date, time
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import SimpleTestCase, TestCase, TransactionTestCase

from .models import ClassGroup, Course, CourseOverride, Period, Profile, Room, Slot, Teacher, Term
from .ntub.dataset import DataError
from .timetable_import import import_all, import_term, load_files

OLD_DEMO_COURSES = {
    '資工一甲': ['程式設計', '離散數學', '微積分', '計算機概論', '大學英文'],
    '資工二甲': ['資料結構', '線性代數', '數位邏輯', '物件導向程式設計', '大學英文'],
    '電機一甲': ['電路學', '微積分', '普通物理', '程式設計', '大學英文'],
    '電機二甲': ['電子學', '訊號與系統', '工程數學', '電磁學', '大學英文'],
    '企管一甲': ['經濟學', '會計學', '管理學', '統計學', '大學英文'],
    '企管二甲': ['行銷管理', '財務管理', '組織行為', '管理統計', '大學英文'],
    '資管三甲': [
        '資訊管理理論', '體育三(上)', '電子商務', '網站應用程式設計', '網站應用程式設計實習',
        '系統分析與設計(上)', '系統分析與設計(上)實習', '電腦網路(上)', '微積分(上)', '國文(三)(上)', '英文(三)(上)',
    ],
}
OLD_TEACHERS = [
    '王志明', '李雅婷', '陳建宏', '林佳穎', '張偉倫', '黃淑芬', '吳宗翰', '劉怡君', '蔡明哲', '鄭心怡',
    '黃燕萍', '李俞麟', '唐日新', '林俊杰', '丁慧瑩', '謝文敏', '陳秋良', '許佩玉', '王燕惠',
]
OLD_ROOMS = [
    'A101', 'A102', 'A201', 'A202', 'B101', 'B102', 'B201', 'C301', '電708(承曦樓)', '藝406', '資401',
]


def migrate_schedule(name):
    executor = MigrationExecutor(connection)
    target = [('schedule', name)]
    executor.migrate(target)
    return MigrationExecutor(connection).loader.project_state(target).apps


class DemoDataMigrationTests(TransactionTestCase):
    before = '0004_course_is_required_courseoverride'
    after = '0007_remove_old_fields'

    def setUp(self):
        self.addCleanup(migrate_schedule, self.after)
        apps = migrate_schedule(self.before)
        self.old = {
            name: apps.get_model('schedule', name)
            for name in ('ClassGroup', 'Teacher', 'Room', 'Period', 'Course', 'Slot', 'Profile', 'CourseOverride')
        }
        self.users = apps.get_model('auth', 'User')
        self.period_ids = {
            number: self.old['Period'].objects.create(
                code=str(number), start_time=time(7 + number), end_time=time(7 + number, 50)
            ).pk
            for number in range(1, 10)
        }
        self.time_index = 0
        for name in OLD_TEACHERS:
            self.old['Teacher'].objects.create(name=name)
        for name in OLD_ROOMS:
            self.old['Room'].objects.create(name=name)
        for class_name, courses in OLD_DEMO_COURSES.items():
            for index, course_name in enumerate(courses):
                self.add_course(class_name, course_name, OLD_TEACHERS[index], OLD_ROOMS[index])

    def add_course(self, class_name, name, teacher, room, **extra):
        course = self.old['Course'].objects.create(
            class_group=self.old['ClassGroup'].objects.get_or_create(name=class_name)[0],
            name=name,
            teacher=self.old['Teacher'].objects.get_or_create(name=teacher)[0],
            **extra,
        )
        # 舊版不允許同班、同教師、同教室同時段，所以每門課排在不同時間
        weekday, period = divmod(self.time_index, 9)
        self.time_index += 1
        self.old['Slot'].objects.create(
            course=course, class_group_id=course.class_group_id, teacher_id=course.teacher_id,
            room=self.old['Room'].objects.get_or_create(name=room)[0],
            weekday=weekday + 1, period_id=self.period_ids[period + 1],
        )
        return course

    def add_student(self, username, class_name):
        user = self.users.objects.create(username=username)
        self.old['Profile'].objects.create(
            user_id=user.pk, role='student', class_group=self.old['ClassGroup'].objects.get(name=class_name)
        )
        return user

    def upgrade(self):
        apps = migrate_schedule(self.after)
        return lambda name: apps.get_model('schedule', name).objects

    def names(self, manager):
        return set(manager.values_list('name', flat=True))

    def test_demo_classes_are_removed_but_real_ones_stay(self):
        self.add_course('美術一甲', '素描', '林老師', '畫室')
        self.add_student('one', '資管三甲')
        self.add_student('two', '資管三甲')
        model = self.upgrade()
        self.assertEqual(self.names(model('ClassGroup')), {'企管一甲', '企管二甲', '資管三甲', '美術一甲'})
        self.assertEqual(self.names(model('Course')), {'素描'})
        self.assertEqual(self.names(model('Teacher')), {'林老師'})
        self.assertEqual(self.names(model('Room')), {'畫室'})
        self.assertEqual(model('Slot').count(), 1)
        self.assertEqual(model('Profile').filter(class_group__name='資管三甲').count(), 2)

    def test_manual_course_keeps_teacher_and_gets_first_term(self):
        self.add_course('美術一甲', '素描', '林老師', '畫室', is_required=False)
        course = self.upgrade()('Course').get()
        self.assertEqual([teacher.name for teacher in course.teachers.all()], ['林老師'])
        self.assertEqual((course.term.year, course.term.number, course.serial), (115, 1, ''))
        self.assertFalse(course.is_required)

    def test_demo_class_and_teacher_with_a_user_are_kept(self):
        self.add_student('one', '電機一甲')
        user = self.users.objects.create(username='teacher')
        self.old['Profile'].objects.create(
            user_id=user.pk, role='teacher', teacher=self.old['Teacher'].objects.get(name='王志明')
        )
        model = self.upgrade()
        self.assertIn('電機一甲', self.names(model('ClassGroup')))
        self.assertEqual(self.names(model('Teacher')), {'王志明'})

    def test_demo_teacher_and_room_used_by_another_course_are_kept(self):
        self.add_course('美術一甲', '素描', '李雅婷', 'A101')
        model = self.upgrade()
        self.assertEqual(self.names(model('Teacher')), {'李雅婷'})
        self.assertEqual(self.names(model('Room')), {'A101'})

    def test_period_code_becomes_number(self):
        self.old['Period'].objects.create(code='A', start_time=time(20), end_time=time(21))
        periods = self.upgrade()('Period').order_by('number').values_list('division', 'number')
        self.assertEqual(list(periods), [('day', number) for number in range(1, 11)])

    def test_manual_course_in_replaced_class_becomes_elective(self):
        self.add_course('資管三甲', '讀書會', '林老師', '畫室')
        self.assertFalse(self.upgrade()('Course').get().is_required)

    def test_drop_overrides_disappear_and_add_overrides_stay(self):
        sketch = self.add_course('美術一甲', '素描', '林老師', '畫室')
        painting = self.add_course('美術一甲', '水彩', '林老師', '畫室', is_required=False)
        demo = self.old['Course'].objects.get(name='電路學')
        user = self.add_student('one', '美術一甲')
        for course, action in ((sketch, 'add'), (painting, 'drop'), (demo, 'add')):
            self.old['CourseOverride'].objects.create(user_id=user.pk, course=course, action=action)
        overrides = self.upgrade()('CourseOverride')
        self.assertEqual([override.course.name for override in overrides.all()], ['素描'])

    def test_old_class_name_is_renamed(self):
        self.old['ClassGroup'].objects.filter(name='資管三甲').update(name='資管系三年甲班')
        self.add_student('one', '資管系三年甲班')
        model = self.upgrade()
        self.assertEqual(model('Profile').get().class_group.name, '資管三甲')
        self.assertFalse(model('Course').exists())


def course_data(serial='1', name='會計學', **fields):
    return {
        'class': '資管三甲', 'serial': serial, 'code': f'c{serial}', 'name': name, 'teachers': ['王小明'],
        'category': '專必', 'required': True, 'choice_group': '', 'room': '電708', 'division': 'day',
        'slots': [[1, 2], [1, 3]], **fields,
    }


def term_data(*courses, term='115-1', starts_on='2026-08-01', kinds=None):
    names = dict.fromkeys(course['class'] for course in courses)
    return {
        'term': term, 'starts_on': starts_on,
        'classes': [{'name': name, 'kind': (kinds or {}).get(name, 'regular')} for name in names],
        'courses': list(courses),
    }


class ImportTermTests(TestCase):
    def student(self, *courses, class_name='資管三甲'):
        user = get_user_model().objects.create_user(username='student')
        class_group = ClassGroup.objects.get_or_create(name=class_name)[0]
        Profile.objects.create(user=user, role='student', class_group=class_group)
        for course in courses:
            CourseOverride.objects.create(user=user, course=course)
        return user

    def test_import_creates_everything(self):
        result = import_term(term_data(
            course_data('1', teachers=['王小明', '李小華'], choice_group='會計學'),
            course_data('2', '日文', **{'class': '進二專企管二年甲班'}, teachers=[], required=False, category='選修',
                        division='night', slots=[[6, 10]]),
            kinds={'進二專企管二年甲班': 'external'},
        ))
        self.assertEqual((result.term, result.created, result.updated, result.removed), ('115-1', 2, 0, 0))
        term = Term.objects.get()
        self.assertEqual((term.code, term.starts_on), ('115-1', date(2026, 8, 1)))

        first, second = Course.objects.order_by('serial')
        self.assertEqual(
            (first.name, first.term, first.class_group.name, first.is_required, first.category, first.choice_group, first.code),
            ('會計學', term, '資管三甲', True, '專必', '會計學', 'c1'),
        )
        self.assertEqual({teacher.name for teacher in first.teachers.all()}, {'王小明', '李小華'})
        self.assertEqual(
            [(slot.weekday, slot.period.division, slot.period.number, slot.room.name) for slot in first.slots.all()],
            [(1, 'day', 2, '電708'), (1, 'day', 3, '電708')],
        )
        self.assertFalse(second.is_required)
        self.assertEqual(second.teacher_names, '待聘')
        self.assertEqual(second.class_group.kind, 'external')
        slot = second.slots.get()
        self.assertEqual((slot.period.division, slot.period.start_time), ('night', time(16, 55)))

    def test_periods_follow_the_school(self):
        Period.objects.create(number=1, start_time=time(8, 15), end_time=time(9, 5))
        import_term(term_data(course_data()))
        self.assertEqual(Period.objects.count(), 28)
        first = Period.objects.get(division='day', number=1)
        self.assertEqual((first.start_time, first.end_time), (time(8, 10), time(9, 0)))
        self.assertIsNone(Period.objects.get(division='day', number=10).start_time)

    def test_classes_keep_file_order(self):
        import_term(term_data(
            course_data('1', **{'class': '財稅一甲'}), course_data('1', **{'class': '企管一甲'}),
            course_data('1', **{'class': '體育興趣四甲'}), kinds={'體育興趣四甲': 'elective'},
        ))
        self.assertEqual([group.name for group in ClassGroup.objects.all()], ['財稅一甲', '企管一甲', '體育興趣四甲'])

    def test_running_twice_changes_nothing(self):
        data = term_data(course_data('1'), course_data('2', '日文'))
        import_term(data)

        def snapshot():
            return (list(Course.objects.order_by('pk').values()), list(Slot.objects.order_by('pk').values()))

        before = snapshot()
        self.assertTrue(import_term(deepcopy(data)).skipped)
        self.assertEqual(snapshot(), before)
        # 就算沒有識別碼可比對，逐項比較後也不該有任何改變
        Term.objects.update(data_hash='')
        result = import_term(data)
        self.assertEqual((result.skipped, result.created, result.updated, result.removed), (False, 0, 0, 0))
        self.assertEqual(snapshot(), before)

    def test_changed_course_keeps_its_id_and_student_choice(self):
        import_term(term_data(course_data('1', required=False), course_data('2', '日文')))
        course = Course.objects.get(serial='1')
        self.student(course)
        result = import_term(term_data(
            course_data('1', '會計學(二)', required=False, teachers=['李小華'], room='育301', slots=[[1, 3], [5, 4]]),
            course_data('2', '日文'),
        ))
        self.assertEqual((result.created, result.updated, result.removed), (0, 1, 0))
        course = Course.objects.get(pk=course.pk)
        self.assertEqual((course.name, course.teacher_names), ('會計學(二)', '李小華'))
        self.assertEqual(
            {(slot.weekday, slot.period.number, slot.room.name) for slot in course.slots.all()},
            {(1, 3, '育301'), (5, 4, '育301')},
        )
        self.assertEqual(CourseOverride.objects.get().course, course)

    def test_reused_serial_is_a_different_course(self):
        import_term(term_data(course_data('1', required=False)))
        old = Course.objects.get()
        self.student(old)
        result = import_term(term_data(course_data('1', '統計學', code='other')))
        self.assertEqual((result.created, result.removed, result.removed_choices), (1, 1, 1))
        self.assertNotEqual(Course.objects.get().pk, old.pk)
        self.assertFalse(CourseOverride.objects.exists())

    def test_reused_serial_of_another_section_is_a_different_course(self):
        # 學校同一門課的各組用同一個開課代碼
        section_a = course_data('52', '中英筆譯(上)(A組)', code='50933071', choice_group='中英筆譯(上)')
        section_b = course_data('53', '中英筆譯(上)(B組)', code='50933071', choice_group='中英筆譯(上)')
        import_term(term_data(section_a, section_b))
        self.student(Course.objects.get(name__contains='A組'))
        result = import_term(term_data({**section_b, 'serial': '52'}))
        self.assertEqual((result.created, result.removed, result.removed_choices), (1, 2, 1))
        self.assertFalse(CourseOverride.objects.exists())

    def test_removed_course_disappears_with_its_choices_only(self):
        import_term(term_data(course_data('1'), course_data('2', '日文')))
        self.student(*Course.objects.all())
        result = import_term(term_data(course_data('2', '日文')))
        self.assertEqual((result.removed, result.removed_choices), (1, 1))
        self.assertEqual(CourseOverride.objects.get().course.name, '日文')

    def test_manual_course_and_other_term_are_untouched(self):
        import_term(term_data(course_data('1')))
        import_term(term_data(course_data('1', '會計學(下)'), term='115-2', starts_on='2027-02-01'))
        manual = Course.objects.create(
            term=Term.objects.from_code('115-1'), class_group=ClassGroup.objects.get(name='資管三甲'), name='讀書會'
        )
        import_term(term_data(course_data('2', '日文')))
        self.assertEqual(set(Course.objects.values_list('name', flat=True)), {'會計學(下)', '讀書會', '日文'})
        self.assertTrue(Course.objects.filter(pk=manual.pk).exists())

    def test_existing_class_keeps_its_students(self):
        user = self.student()
        class_group = user.profile.class_group
        import_term(term_data(course_data()))
        self.assertEqual(Course.objects.get().class_group, class_group)
        self.assertEqual(Profile.objects.get().class_group, class_group)

    def test_self_added_teacher_with_same_name_becomes_approved(self):
        teacher = Teacher.objects.create(name='王小明', is_approved=False)
        import_term(term_data(course_data()))
        teacher.refresh_from_db()
        self.assertTrue(teacher.is_approved)
        self.assertEqual(Course.objects.get().teachers.get(), teacher)


class ImportFilesTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)

    def save(self, data, name=None):
        path = self.directory / f'{name or data["term"]}.json'
        path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')

    def run_command(self, **options):
        output = StringIO()
        with patch('schedule.management.commands.import_timetable.DATA_DIR', self.directory):
            call_command('import_timetable', stdout=output, **options)
        return output.getvalue()

    def test_failure_leaves_database_unchanged(self):
        self.save(term_data(course_data()))
        second = term_data(course_data(), term='115-2', starts_on='2027-02-01')
        self.save(second)

        def fail_on_second(data):
            if data['term'] == '115-2':
                raise RuntimeError('連線中斷')
            return import_term(data)

        with patch('schedule.timetable_import.import_term', side_effect=fail_on_second):
            with self.assertRaises(RuntimeError):
                import_all(self.directory)
        for model in (Term, Period, ClassGroup, Course, Teacher, Room):
            self.assertFalse(model.objects.exists(), model)

    def test_invalid_file_stops_the_import(self):
        self.save(term_data(course_data()))
        self.save(term_data(course_data(slots=[]), term='115-2', starts_on='2027-02-01'))
        for options in ({}, {'check': True}):
            with self.subTest(options=options), self.assertRaises(CommandError):
                self.run_command(**options)
        self.assertFalse(Course.objects.exists())

    def test_wrong_file_name_or_no_files_are_errors(self):
        with self.assertRaises(DataError):
            load_files(self.directory)
        self.save(term_data(course_data()), name='115-2')
        with self.assertRaises(DataError):
            load_files(self.directory)

    def test_check_option_does_not_touch_database(self):
        self.save(term_data(course_data()))
        with self.assertNumQueries(0):
            self.assertIn('115-1', self.run_command(check=True))

    def test_command_reports_results(self):
        self.save(term_data(course_data()))
        self.assertIn('新增 1', self.run_command())
        self.assertIn('沒有變動', self.run_command())


class ShippedDataTests(TestCase):
    """實際隨專案部署的課表。"""

    @classmethod
    def setUpTestData(cls):
        cls.results = import_all()

    def test_both_terms_have_all_five_year_classes(self):
        self.assertEqual([result.term for result in self.results], ['115-1', '115-2'])
        self.assertEqual(ClassGroup.objects.filter(kind='regular').count(), 35)
        for term in Term.objects.all():
            with self.subTest(term=term):
                classes = ClassGroup.objects.filter(kind='regular', courses__term=term).distinct()
                self.assertEqual(classes.count(), 35)
        self.assertFalse(Course.objects.filter(slots__isnull=True).exists())

    def test_importing_again_changes_nothing(self):
        Term.objects.update(data_hash='')
        for result in import_all():
            self.assertEqual((result.created, result.updated, result.removed), (0, 0, 0))

    def test_every_student_can_save_a_timetable(self):
        """自動加入的必修不能互相衝堂，每個分組也至少有一門選得進去。"""
        slots = defaultdict(set)
        for course_id, weekday, period in Slot.objects.values_list('course_id', 'weekday', 'period_id'):
            slots[course_id].add((weekday, period))
        required = defaultdict(list)
        for course in Course.objects.filter(is_required=True, class_group__kind='regular'):
            required[course.term_id, course.class_group_id].append(course)
        self.assertEqual(len(required), 70)
        for key, courses in required.items():
            automatic = [course for course in courses if not course.choice_group]
            used = Counter(slot for course in automatic for slot in slots[course.pk])
            self.assertLessEqual(max(used.values(), default=0), 1, courses[0])
            groups = defaultdict(list)
            for course in courses:
                if course.choice_group:
                    groups[course.choice_group].append(course)
            for name, options in groups.items():
                self.assertGreater(len(options), 1, name)
                self.assertTrue(any(not slots[course.pk] & set(used) for course in options), name)


class DeployCommandTests(SimpleTestCase):
    def test_production_build_checks_then_migrates_then_imports(self):
        config = json.loads((Path(__file__).resolve().parent.parent / 'vercel.json').read_text(encoding='utf-8'))
        self.assertEqual(
            config['buildCommand'],
            'if [ "$VERCEL_ENV" = "production" ]; then python manage.py import_timetable --check'
            ' && python manage.py migrate --noinput && python manage.py createcachetable'
            ' && python manage.py import_timetable; fi',
        )
