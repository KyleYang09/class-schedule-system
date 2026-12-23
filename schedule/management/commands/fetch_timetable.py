import json
from http.client import HTTPException

from django.core.management.base import BaseCommand, CommandError

from schedule.ntub.client import fetch_term
from schedule.ntub.dataset import (
    DATA_DIR, TERM_STARTS, DataError, build, check, diff, dumps, five_year_teachers, low_enrolment, verify_against_grid,
)
from schedule.ntub.parse import PageFormatError

LARGE_DROP = 0.8


class Command(BaseCommand):
    help = '從北商公開頁抓取五專課表，更新 schedule/data 的資料檔（在自己的電腦執行，約 3 分鐘）'

    def add_arguments(self, parser):
        parser.add_argument('--force', action='store_true', help='課程數比舊檔少 20%% 以上時仍然寫入')

    def handle(self, *args, force=False, **options):
        try:
            fetched = {}
            for term in TERM_STARTS:
                self.stdout.write(f'正在抓取 {term}…')
                fetched[term] = verify_against_grid(*fetch_term(term))
            teachers = five_year_teachers([course for courses in fetched.values() for course in courses])
            updated = {term: build(term, courses, teachers) for term, courses in fetched.items()}
            for data in updated.values():
                check(data)
        except (OSError, HTTPException, PageFormatError, DataError) as error:
            raise CommandError(f'沒有更新任何檔案：{error}') from error

        previous = {term: self.read(term) for term in updated}
        for term, data in updated.items():
            old = previous[term]
            if old and not force and len(data['courses']) <= len(old['courses']) * LARGE_DROP:
                raise CommandError(
                    f'沒有更新任何檔案：{term} 從 {len(old["courses"])} 門變成 {len(data["courses"])} 門，'
                    '確認學校真的刪了這麼多課，再加上 --force 執行'
                )
        DATA_DIR.mkdir(exist_ok=True)
        for term, data in updated.items():
            (DATA_DIR / f'{term}.json').write_text(dumps(data), encoding='utf-8', newline='\n')
        # 輸出導向檔案時，Windows 的 cp950 印不出部分罕用字
        if hasattr(self.stdout, 'reconfigure'):
            self.stdout.reconfigure(errors='replace')
        for term, data in updated.items():
            self.report(term, diff(previous[term], data), len(data['courses']))
            for line in low_enrolment(data, fetched[term]):
                self.stdout.write(self.style.WARNING(f'  請確認是不是全班必修（README「更新課表」）：{line}'))

    def read(self, term):
        path = DATA_DIR / f'{term}.json'
        return json.loads(path.read_text(encoding='utf-8')) if path.exists() else None

    def report(self, term, changes, total):
        if not (changes.added or changes.removed or changes.changed):
            self.stdout.write(f'{term}：沒有變動，共 {total} 門')
            return
        self.stdout.write(self.style.SUCCESS(
            f'{term}：共 {total} 門，新增 {len(changes.added)}、移除 {len(changes.removed)}、修改 {len(changes.changed)}'
        ))
        for mark, lines in (('+', changes.added), ('-', changes.removed), ('~', changes.changed)):
            for line in lines:
                self.stdout.write(f'  {mark} {line}')
