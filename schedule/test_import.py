from datetime import time

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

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
