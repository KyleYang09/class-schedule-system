from django.core.management.base import BaseCommand, CommandError

from schedule.ntub.dataset import DATA_DIR, DataError
from schedule.timetable_import import import_all, load_files


class Command(BaseCommand):
    help = '把 schedule/data 的課表同步到資料庫，可重複執行；正式站部署時會自動執行'

    def add_arguments(self, parser):
        parser.add_argument('--check', action='store_true', help='只檢查資料檔，不連資料庫')

    def handle(self, *args, check=False, **options):
        try:
            if check:
                for data in load_files(DATA_DIR):
                    self.stdout.write(f'{data["term"]}：資料檔正確，共 {len(data["courses"])} 門課')
                return
            results = import_all(DATA_DIR)
        except DataError as error:
            raise CommandError(str(error)) from error
        for result in results:
            if result.skipped:
                self.stdout.write(f'{result.term}：沒有變動')
                continue
            self.stdout.write(self.style.SUCCESS(
                f'{result.term}：新增 {result.created}、修改 {result.updated}、移除 {result.removed}'
                f'（連同 {result.removed_choices} 筆學生加選）'
            ))
