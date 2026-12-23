from datetime import date

from django.db import migrations

OLD_CLASS_NAME = '資管系三年甲班'
KEPT_CLASS = '資管三甲'

# 舊版 seed_demo_data 建立的內容，改由學校的真實課表取代
DEMO_COURSES = {
    '資工一甲': ['程式設計', '離散數學', '微積分', '計算機概論', '大學英文'],
    '資工二甲': ['資料結構', '線性代數', '數位邏輯', '物件導向程式設計', '大學英文'],
    '電機一甲': ['電路學', '微積分', '普通物理', '程式設計', '大學英文'],
    '電機二甲': ['電子學', '訊號與系統', '工程數學', '電磁學', '大學英文'],
    '企管一甲': ['經濟學', '會計學', '管理學', '統計學', '大學英文'],
    '企管二甲': ['行銷管理', '財務管理', '組織行為', '管理統計', '大學英文'],
    KEPT_CLASS: [
        '資訊管理理論', '體育三(上)', '電子商務', '網站應用程式設計', '網站應用程式設計實習',
        '系統分析與設計(上)', '系統分析與設計(上)實習', '電腦網路(上)', '微積分(上)',
        '國文(三)(上)', '英文(三)(上)',
    ],
}
DEMO_CLASSES = ['資工一甲', '資工二甲', '電機一甲', '電機二甲']
# 這三班之後會匯入學校的必修，自己加的課改成選修，避免兩門必修衝堂又都不能退
REPLACED_CLASSES = [KEPT_CLASS, '企管一甲', '企管二甲']
DEMO_TEACHERS = [
    '王志明', '李雅婷', '陳建宏', '林佳穎', '張偉倫', '黃淑芬', '吳宗翰', '劉怡君', '蔡明哲', '鄭心怡',
    '黃燕萍', '李俞麟', '唐日新', '林俊杰', '丁慧瑩', '謝文敏', '陳秋良', '許佩玉', '王燕惠',
]
DEMO_ROOMS = [
    'A101', 'A102', 'A201', 'A202', 'B101', 'B102', 'B201', 'C301', '電708(承曦樓)', '藝406', '資401',
]


def number_periods(Period):
    used = set()
    unnumbered = []
    for period in Period.objects.order_by('start_time'):
        number = int(period.code) if period.code.isdecimal() else 0
        if number and number not in used:
            used.add(number)
            period.number = number
            period.save(update_fields=['number'])
        else:
            unnumbered.append(period)
    for number, period in enumerate(unnumbered, start=max(used, default=0) + 1):
        period.number = number
        period.save(update_fields=['number'])


def convert(apps, schema_editor):
    ClassGroup, Teacher, Room, Period, Term, Course, CourseOverride = (
        apps.get_model('schedule', name)
        for name in ('ClassGroup', 'Teacher', 'Room', 'Period', 'Term', 'Course', 'CourseOverride')
    )
    number_periods(Period)

    if not ClassGroup.objects.filter(name=KEPT_CLASS).exists():
        ClassGroup.objects.filter(name=OLD_CLASS_NAME).update(name=KEPT_CLASS)

    # 退選不再存在：必修不能退，選修改成自己加
    CourseOverride.objects.filter(action='drop').delete()

    for class_name, course_names in DEMO_COURSES.items():
        Course.objects.filter(class_group__name=class_name, name__in=course_names).delete()

    if Course.objects.exists():
        term, _ = Term.objects.get_or_create(
            year=115, number=1, defaults={'starts_on': date(2026, 8, 1)}
        )
        for course in Course.objects.all():
            course.teachers.add(course.teacher_id)
        Course.objects.update(term=term)
        Course.objects.filter(class_group__name__in=REPLACED_CLASSES).update(is_required=False)

    ClassGroup.objects.filter(
        name__in=DEMO_CLASSES, courses__isnull=True, profiles__isnull=True
    ).delete()
    Teacher.objects.filter(
        name__in=DEMO_TEACHERS, courses__isnull=True, profiles__isnull=True
    ).delete()
    Room.objects.filter(name__in=DEMO_ROOMS, slots__isnull=True).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('schedule', '0005_terms_and_course_details'),
    ]

    operations = [
        migrations.RunPython(convert, migrations.RunPython.noop),
    ]
