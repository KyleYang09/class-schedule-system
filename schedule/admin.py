from django.contrib import admin
from django.contrib.auth import get_user_model

from .models import ClassGroup, Course, CourseOverride, Period, Profile, Room, Slot, Teacher, Term

admin.site.site_header = '課表維護系統'
admin.site.site_title = '課表維護系統'
admin.site.index_title = '資料管理'

USER_MODEL_META = get_user_model()._meta
USER_DELETE_PERMISSION = (
    f'{USER_MODEL_META.app_label}.delete_{USER_MODEL_META.model_name}'
)
USER_DELETE_ROUTES = {
    f'{USER_MODEL_META.app_label}_{USER_MODEL_META.model_name}_delete',
    f'{USER_MODEL_META.app_label}_{USER_MODEL_META.model_name}_changelist',
}


@admin.register(Term)
class TermAdmin(admin.ModelAdmin):
    list_display = ['__str__', 'starts_on']


@admin.register(ClassGroup)
class ClassGroupAdmin(admin.ModelAdmin):
    list_display = ['name', 'kind']
    list_filter = ['kind']
    search_fields = ['name']


@admin.register(Room)
class RoomAdmin(admin.ModelAdmin):
    search_fields = ['name']


@admin.register(Period)
class PeriodAdmin(admin.ModelAdmin):
    list_display = ['__str__', 'division', 'number', 'start_time', 'end_time']
    list_filter = ['division']


@admin.register(Course)
class CourseAdmin(admin.ModelAdmin):
    list_display = ['name', 'term', 'class_group', 'teacher_names', 'is_required', 'serial']
    list_filter = ['term', 'class_group__kind', 'is_required']
    search_fields = ['name', 'class_group__name', 'teachers__name']
    autocomplete_fields = ['class_group', 'teachers']
    readonly_fields = ['serial', 'category']
    fieldsets = [(None, {
        'fields': [
            'term', 'class_group', 'name', 'teachers', 'is_required', 'choice_group', 'serial', 'category',
        ],
        'description': '有開課序號的課來自學校資料，手動修改會在下次課表更新時被蓋掉。',
    })]

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('term', 'class_group').prefetch_related('teachers')

    @admin.display(description='授課教師')
    def teacher_names(self, course):
        return course.teacher_names


@admin.register(CourseOverride)
class CourseOverrideAdmin(admin.ModelAdmin):
    list_display = ['user', 'course', 'updated_at']
    list_filter = ['course__term']
    list_select_related = ['user', 'course__term', 'course__class_group']
    search_fields = ['user__email', 'course__name']

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        route = getattr(request, 'resolver_match', None)
        return bool(
            route
            and route.url_name in USER_DELETE_ROUTES
            and request.user.has_perm(USER_DELETE_PERMISSION)
        )


@admin.register(Slot)
class SlotAdmin(admin.ModelAdmin):
    list_display = ['course', 'weekday', 'period', 'room']
    list_filter = ['course__term', 'course__class_group__kind', 'weekday']
    list_select_related = ['room', 'period', 'course__term', 'course__class_group']
    search_fields = ['course__name', 'course__class_group__name', 'course__teachers__name', 'room__name']
    autocomplete_fields = ['course', 'room']


@admin.register(Teacher)
class TeacherAdmin(admin.ModelAdmin):
    list_display = ['name', 'is_approved', 'created_by']
    list_filter = ['is_approved']
    list_select_related = ['created_by']
    search_fields = ['name']
    actions = ['approve']

    @admin.action(description='核准選取的教師')
    def approve(self, request, queryset):
        queryset.update(is_approved=True)


@admin.register(Profile)
class ProfileAdmin(admin.ModelAdmin):
    list_display = ['user', 'role', 'class_group', 'teacher', 'created_at']
    list_filter = ['role', 'class_group']
    list_select_related = ['user', 'class_group', 'teacher']
    search_fields = ['user__email', 'user__username']
