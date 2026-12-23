from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models


class Weekday(models.IntegerChoices):
    MONDAY = 1, '週一'
    TUESDAY = 2, '週二'
    WEDNESDAY = 3, '週三'
    THURSDAY = 4, '週四'
    FRIDAY = 5, '週五'
    SATURDAY = 6, '週六'
    SUNDAY = 7, '週日'


class ClassGroup(models.Model):
    name = models.CharField('班級', max_length=50, unique=True)

    class Meta:
        ordering = ['name']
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
    code = models.CharField('節次', max_length=2, unique=True)
    start_time = models.TimeField('開始時間')
    end_time = models.TimeField('結束時間')

    class Meta:
        ordering = ['start_time']
        verbose_name = verbose_name_plural = '節次'
        constraints = [
            models.CheckConstraint(
                condition=models.Q(end_time__gt=models.F('start_time')),
                name='period_end_after_start',
                violation_error_message='結束時間必須晚於開始時間',
            ),
        ]

    def __str__(self):
        return f'第 {self.code} 節 {self.start_time:%H:%M}–{self.end_time:%H:%M}'

    def clean(self):
        if not self.start_time or not self.end_time:
            return
        overlap = Period.objects.exclude(pk=self.pk).filter(
            start_time__lt=self.end_time, end_time__gt=self.start_time,
        ).first()
        if overlap:
            raise ValidationError(f'時間和「{overlap}」重疊')


class Course(models.Model):
    class_group = models.ForeignKey(
        ClassGroup, on_delete=models.PROTECT, related_name='courses', verbose_name='班級'
    )
    name = models.CharField('課程名稱', max_length=100)
    teacher = models.ForeignKey(
        Teacher, on_delete=models.PROTECT, related_name='courses', verbose_name='授課教師'
    )
    is_required = models.BooleanField('必修', default=True)

    class Meta:
        ordering = ['class_group__name', 'name']
        verbose_name = verbose_name_plural = '課程'
        constraints = [
            models.UniqueConstraint(
                fields=['class_group', 'name'],
                name='course_unique_per_class',
                violation_error_message='該班級已有同名課程',
            ),
        ]

    def __str__(self):
        return f'{self.class_group}　{self.name}'

    def clean(self):
        if self.pk and self.class_group_id and self.teacher_id:
            for slot in self.slots.all():
                slot.course = self
                slot.validate_constraints()

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        self.slots.update(class_group_id=self.class_group_id, teacher_id=self.teacher_id)


class CourseOverride(models.Model):
    class Action(models.TextChoices):
        ADD = 'add', '加選'
        DROP = 'drop', '退選'

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
        related_name='course_overrides', verbose_name='使用者',
    )
    course = models.ForeignKey(
        Course, on_delete=models.CASCADE, related_name='user_overrides', verbose_name='課程',
    )
    action = models.CharField('異動', max_length=4, choices=Action)
    created_at = models.DateTimeField('建立時間', auto_now_add=True)
    updated_at = models.DateTimeField('更新時間', auto_now=True)

    class Meta:
        ordering = ['course__class_group__name', 'course__name']
        verbose_name = verbose_name_plural = '個人選課異動'
        constraints = [
            models.UniqueConstraint(
                fields=['user', 'course'], name='course_override_unique_user_course',
            ),
        ]

    def __str__(self):
        return f'{self.user}　{self.get_action_display()}　{self.course}'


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
    class_group = models.ForeignKey(
        ClassGroup, on_delete=models.PROTECT, related_name='slots', editable=False, verbose_name='班級'
    )
    teacher = models.ForeignKey(
        Teacher, on_delete=models.PROTECT, related_name='slots', editable=False, verbose_name='教師'
    )

    class Meta:
        ordering = ['weekday', 'period__start_time']
        verbose_name = verbose_name_plural = '上課時段'
        constraints = [
            models.CheckConstraint(
                condition=models.Q(weekday__gte=1, weekday__lte=7),
                name='slot_weekday_range',
            ),
            models.UniqueConstraint(
                fields=['class_group', 'weekday', 'period'],
                name='slot_unique_class_time',
                violation_error_message='該班級在這個時段已有其他課程',
            ),
            models.UniqueConstraint(
                fields=['teacher', 'weekday', 'period'],
                name='slot_unique_teacher_time',
                violation_error_message='該教師在這個時段已有其他課程',
            ),
            models.UniqueConstraint(
                fields=['room', 'weekday', 'period'],
                name='slot_unique_room_time',
                violation_error_message='該教室在這個時段已被使用',
            ),
        ]

    def __str__(self):
        return f'{self.course}　{self.get_weekday_display()} {self.period}'

    def sync_owner(self):
        self.class_group_id = self.course.class_group_id
        self.teacher_id = self.course.teacher_id

    def validate_constraints(self, exclude=None):
        if self.course_id:
            self.sync_owner()
            exclude = set(exclude or ()) - {'class_group', 'teacher'}
        super().validate_constraints(exclude)

    def save(self, *args, **kwargs):
        self.sync_owner()
        super().save(*args, **kwargs)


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
