"""把北商公開查詢頁的 HTML 轉成課程資料；不連網、不碰資料庫。"""
import html
import re
from dataclasses import dataclass

DIGITS = '一二三四五六七八九十'
COLUMN_COUNT = 10


class PageFormatError(Exception):
    """頁面和預期不同：學校網站回傳錯誤頁，或改版了。"""


@dataclass
class RawCourse:
    edu: str
    class_name: str
    class_code: str
    serial: str
    code: str
    name: str
    teachers: list[tuple[str, str]]
    slots: list[tuple[int, int]]
    room: str
    category: str
    enrolled: int | None = None  # 已選人數；學校還沒開放選課時是 0 或負數


def _text(fragment):
    return ' '.join(html.unescape(re.sub(r'<[^>]+>', ' ', fragment)).split())


def _code_and_name(text):
    code, _, name = text.strip().partition(' ')
    return code, name.strip() or code


def _course(cells, edu):
    class_name, serial, code, name, teachers, place, _, _, seats, category = map(_text, cells)
    link = re.search(r"ConnectCos_Short\('\d+','\d','([^']*)'", cells[3])
    times, slash, rooms = place.partition('/')
    enrolled = re.fullmatch(r'-?\d+/(-?\d+)', seats)
    if not link or not slash or not re.fullmatch(r'(?:[1-7]\d\d(?: |$))*', times.strip()):
        raise PageFormatError(f'看不懂這門課：{class_name} {serial} {name} {place}')
    return RawCourse(
        edu=edu,
        class_name=class_name,
        class_code=link[1],
        serial=serial,
        code=code,
        name=name,
        teachers=[_code_and_name(item) for item in teachers.split(',') if item.strip()],
        slots=[(int(item[0]), int(item[1:])) for item in times.split()],
        room='、'.join(_code_and_name(item)[1] for item in rooms.split(',') if item.strip()),
        category=category,
        enrolled=int(enrolled[1]) if enrolled else None,
    )


def parse_courses(page, edu):
    """「全校課程資訊」查詢結果。"""
    rows = [
        re.findall(r'<td[^>]*>(.*?)</td>', row, re.S)
        for row in re.findall(r'<tr[^>]*>((?:(?!<tr).)*?)</tr>', page, re.S)
    ]
    rows = [cells for cells in rows if len(cells) == COLUMN_COUNT]
    if not rows or _text(rows[0][0]) != '開課班級':
        raise PageFormatError('全校課程資訊頁沒有課程表格')
    return [_course(cells, edu) for cells in rows if _text(cells[0]) != '開課班級']


def _period_number(label):
    match = re.match(r'第([一二三四五六七八九十]+)節', label)
    if not match:
        raise PageFormatError(f'看不懂節次：{label}')
    text = match[1]
    if len(text) == 2:
        return 10 + DIGITS.index(text[1]) + 1
    return DIGITS.index(text) + 1


def _grid_entries(cell):
    # 第一段是連結前的文字，例如「共同空堂」「課外活動」，不是課程
    for entry in re.split(r'(?=<a )', cell)[1:]:
        match = re.match(
            r'''<a href="javascript:ConnectCos_Short\('\d+','\d','[^']*','([^']*)'.*?</a>\s*<br\s*/?>(.*)''', entry, re.S
        )
        if not match:
            raise PageFormatError(f'看不懂課表內容：{_text(entry)}')
        yield match[1], _text(re.split(r'<br\s*/?>', match[2])[0])


def parse_class_grid(page):
    """「班級課表」頁：（班級全名, {(開課序號, 星期, 節次, 教師)}）。"""
    name = re.search(r'<span id="lblClass">([^<]*)</span>', page)
    table = re.search(r"<table id='bgBase'.*?</table>", page, re.S)
    if not name or not table:
        raise PageFormatError('班級課表頁沒有課表')
    entries = set()
    for row in re.findall(r'<tr[^>]*>(.*?)</tr>', table[0], re.S)[1:]:
        label, *cells = re.findall(r'<td[^>]*>(.*?)</td>', row, re.S)
        period = _period_number(_text(label))
        for weekday, cell in enumerate(cells, start=1):
            for serial, teacher in _grid_entries(cell):
                entries.add((serial, weekday, period, teacher))
    return _text(name[1]), entries
