from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone


class Weekday(models.IntegerChoices):
    MONDAY = 1, '週一'
    TUESDAY = 2, '週二'
    WEDNESDAY = 3, '週三'
    THURSDAY = 4, '週四'
    FRIDAY = 5, '週五'
    SATURDAY = 6, '週六'
    SUNDAY = 7, '週日'


class TermManager(models.Manager):
    def current(self, today=None):
        """開始日不晚於今天的最新學期；都還沒開始時取最早的，沒有資料時為 None。"""
        today = today or timezone.localdate()
        return self.filter(starts_on__lte=today).last() or self.first()

    def from_code(self, code):
        year, _, number = code.partition('-')
        if not (year.isdecimal() and number.isdecimal() and len(code) <= 6):
            raise self.model.DoesNotExist(code)
        return self.get(year=year, number=number)


class Term(models.Model):
    year = models.PositiveSmallIntegerField('學年度')
    number = models.PositiveSmallIntegerField('學期', choices=[(1, '第 1 學期'), (2, '第 2 學期')])
    starts_on = models.DateField('開始日期', help_text='從這一天起，網站預設顯示這個學期')
    data_hash = models.CharField('匯入資料識別碼', max_length=64, blank=True, editable=False)

    objects = TermManager()

    class Meta:
        ordering = ['starts_on', 'year', 'number']
        verbose_name = verbose_name_plural = '學期'
        constraints = [
            models.UniqueConstraint(
                fields=['year', 'number'],
                name='term_unique_year_number',
                violation_error_message='這個學期已經存在',
            ),
        ]

    def __str__(self):
        return f'{self.year} 學年度第 {self.number} 學期'

    @property
    def code(self):
        return f'{self.year}-{self.number}'


class ClassGroup(models.Model):
    class Kind(models.TextChoices):
        REGULAR = 'regular', '一般班級'
        ELECTIVE = 'elective', '選課班級'
        EXTERNAL = 'external', '其他學制'

    name = models.CharField('班級', max_length=50, unique=True)
    kind = models.CharField('類型', max_length=10, choices=Kind, default=Kind.REGULAR)
    sort_order = models.PositiveSmallIntegerField('排序', default=0)

    class Meta:
        ordering = ['sort_order', 'name']
        verbose_name = verbose_name_plural = '班級'

    def __str__(self):
        return self.name


class Teacher(models.Model):
    name = models.CharField('教師', max_length=50, unique=True)
    is_approved = models.BooleanField('已核准', default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='created_teachers', editable=False, verbose_name='建立者',
    )

    class Meta:
        ordering = ['name']
        verbose_name = verbose_name_plural = '教師'

    def __str__(self):
        return self.name


class Room(models.Model):
    name = models.CharField('教室', max_length=50, unique=True)

    class Meta:
        ordering = ['name']
        verbose_name = verbose_name_plural = '教室'

    def __str__(self):
        return self.name


class Period(models.Model):
    class Division(models.TextChoices):
        DAY = 'day', '日間'
        NIGHT = 'night', '進修部'

    division = models.CharField('部別', max_length=5, choices=Division, default=Division.DAY)
    number = models.PositiveSmallIntegerField('節次')
    start_time = models.TimeField('開始時間', null=True, blank=True)
    end_time = models.TimeField('結束時間', null=True, blank=True)

    class Meta:
        ordering = ['division', 'number']
        verbose_name = verbose_name_plural = '節次'
        constraints = [
            models.UniqueConstraint(
                fields=['division', 'number'],
                name='period_unique_division_number',
                violation_error_message='這個部別已有相同節次',
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(start_time__isnull=True, end_time__isnull=True)
                    | models.Q(
                        start_time__isnull=False, end_time__isnull=False,
                        end_time__gt=models.F('start_time'),
                    )
                ),
                name='period_times_valid',
                violation_error_message='結束時間必須晚於開始時間，或兩個都留白',
            ),
        ]

    def __str__(self):
        label = f'{self.get_division_display()}第 {self.number} 節'
        if self.start_time is None:
            return label
        return f'{label} {self.start_time:%H:%M}–{self.end_time:%H:%M}'

    def clean(self):
        if not self.start_time or not self.end_time:
            return
        overlap = Period.objects.filter(division=self.division).exclude(pk=self.pk).filter(
            start_time__lt=self.end_time, end_time__gt=self.start_time,
        ).first()
        if overlap:
            raise ValidationError(f'時間和「{overlap}」重疊')


class Course(models.Model):
    term = models.ForeignKey(
        Term, on_delete=models.PROTECT, related_name='courses', verbose_name='學期'
    )
    class_group = models.ForeignKey(
        ClassGroup, on_delete=models.PROTECT, related_name='courses', verbose_name='班級'
    )
    name = models.CharField('課程名稱', max_length=100)
    teachers = models.ManyToManyField(
        Teacher, blank=True, related_name='courses', verbose_name='授課教師'
    )
    is_required = models.BooleanField('必修', default=True)
    choice_group = models.CharField(
        '必修分組', max_length=100, blank=True, help_text='同一班同組的必修由學生選一門；一般必修留白',
    )
    category = models.CharField('學校選修別', max_length=10, blank=True, editable=False)
    serial = models.CharField('開課序號', max_length=10, blank=True, editable=False)
    code = models.CharField('開課代碼', max_length=20, blank=True, editable=False)

    class Meta:
        ordering = ['class_group__sort_order', 'class_group__name', 'name', 'id']
        verbose_name = verbose_name_plural = '課程'
        constraints = [
            models.UniqueConstraint(
                fields=['term', 'class_group', 'serial'],
                condition=~models.Q(serial=''),
                name='course_unique_term_class_serial',
            ),
        ]

    def __str__(self):
        return f'{self.term.code}　{self.class_group}　{self.name}'

    @property
    def teacher_names(self):
        return '、'.join(teacher.name for teacher in self.teachers.all()) or '待聘'


class CourseOverride(models.Model):
    """學生自己加選的課；本班必修會自動列入，不需要紀錄。"""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
        related_name='course_overrides', verbose_name='使用者',
    )
    course = models.ForeignKey(
        Course, on_delete=models.CASCADE, related_name='user_overrides', verbose_name='課程',
    )
    created_at = models.DateTimeField('建立時間', auto_now_add=True)
    updated_at = models.DateTimeField('更新時間', auto_now=True)

    class Meta:
        ordering = ['course__class_group__name', 'course__name']
        verbose_name = verbose_name_plural = '個人加選'
        constraints = [
            models.UniqueConstraint(
                fields=['user', 'course'], name='course_override_unique_user_course',
            ),
        ]

    def __str__(self):
        return f'{self.user}　{self.course}'


class Slot(models.Model):
    course = models.ForeignKey(
        Course, on_delete=models.CASCADE, related_name='slots', verbose_name='課程'
    )
    weekday = models.PositiveSmallIntegerField('星期', choices=Weekday)
    period = models.ForeignKey(
        Period, on_delete=models.PROTECT, related_name='slots', verbose_name='節次'
    )
    room = models.ForeignKey(
        Room, on_delete=models.PROTECT, related_name='slots', verbose_name='教室'
    )

    class Meta:
        ordering = ['weekday', 'period__division', 'period__number']
        verbose_name = verbose_name_plural = '上課時段'
        constraints = [
            models.CheckConstraint(
                condition=models.Q(weekday__gte=1, weekday__lte=7),
                name='slot_weekday_range',
            ),
            models.UniqueConstraint(
                fields=['course', 'weekday', 'period'],
                name='slot_unique_course_time',
                violation_error_message='這門課在這個時段已經有紀錄',
            ),
        ]

    def clean(self):
        # 進修部節次只顯示在教師課表，放進五專班級會讓學生的課表漏掉這節課
        if (
            self.course_id and self.period_id and self.period.division == Period.Division.NIGHT
            and self.course.class_group.kind != ClassGroup.Kind.EXTERNAL
        ):
            raise ValidationError({'period': '五專班級只能用日間節次，晚上的課請選日間第 11 節以後'})

    def __str__(self):
        return f'{self.course}　{self.get_weekday_display()} {self.period}'


class Profile(models.Model):
    class Role(models.TextChoices):
        STUDENT = 'student', '學生'
        TEACHER = 'teacher', '老師'

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='profile', verbose_name='使用者'
    )
    role = models.CharField('身分', max_length=10, choices=Role)
    class_group = models.ForeignKey(
        ClassGroup, on_delete=models.PROTECT, null=True, blank=True,
        related_name='profiles', verbose_name='班級',
    )
    teacher = models.ForeignKey(
        Teacher, on_delete=models.PROTECT, null=True, blank=True,
        related_name='profiles', verbose_name='教師',
    )
    created_at = models.DateTimeField('建立時間', auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = verbose_name_plural = '使用者資料'
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(role='student', teacher__isnull=True)
                    | models.Q(role='teacher', class_group__isnull=True, teacher__isnull=False)
                ),
                name='profile_role_matches_link',
                violation_error_message='學生不能綁定教師，老師必須綁定教師且不能綁定班級',
            ),
        ]

    def __str__(self):
        return f'{self.user}　{self.get_role_display()}'
