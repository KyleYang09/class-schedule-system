from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from schedule.models import ClassGroup, Course, Teacher
from schedule.ntub.dataset import DataError
from schedule.timetable_import import import_all

DEMO_USERNAME = 'admin'
DEMO_PASSWORD = 'demo1234'


class Command(BaseCommand):
    help = '在本機匯入課表並建立測試用管理員，可重複執行'

    @transaction.atomic
    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError('只能在開發環境（DEBUG=1）執行')
        try:
            import_all()
        except DataError as error:
            raise CommandError(str(error)) from error

        User = get_user_model()
        if not User.objects.filter(username=DEMO_USERNAME).exists():
            User.objects.create_superuser(DEMO_USERNAME, password=DEMO_PASSWORD)

        self.stdout.write(self.style.SUCCESS(
            f'完成：{ClassGroup.objects.count()} 個班級、{Teacher.objects.count()} 位教師、{Course.objects.count()} 門課程'
        ))
