"""把學校的原始課程整理成 schedule/data 的資料檔，並檢查內容；不連網、不碰資料庫。"""
import json
import re
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path
from statistics import median

DATA_DIR = Path(__file__).resolve().parent.parent / 'data'
TERM_STARTS = {'115-1': '2026-08-01', '115-2': '2027-02-01'}
FIVE_YEAR = '7'
NIGHT_PROGRAMS = set('EGORS')
DAY_PROGRAMS = set('12346F') | {FIVE_YEAR}
REQUIRED_CATEGORIES = {'通必', '專必', '共必', '院必', '核必', '基必', '校必', '必選', '一般'}
ELECTIVE_CATEGORIES = {'專選', '選修', '通選'}
# 學校標成必修，但選課人數顯示不是全班都要修的課（115 學年度逐班確認）
CHOOSE_ONE = {f'{language}語寫作與翻譯': '第二外語寫作與翻譯' for language in '日西法德'}
NOT_FOR_WHOLE_CLASS = {'英語訓練(畢輔)'}
LOW_ENROLMENT = 0.7
KINDS = ('regular', 'elective', 'external')
PENDING_ROOM = '待排教室'
MAX_PERIOD = 14
WEEKDAYS = ' 一二三四五六日'


class DataError(Exception):
    """課表資料不完整或互相矛盾。"""


# 名稱整理

def base_name(name):
    """「英文寫作(一)(上)(A組)」→（「英文寫作(一)(上)」, 「A組」）"""
    match = re.search(r'\s*\(([A-Z])\s*組\)', name)
    if not match:
        return name, ''
    return name[:match.start()] + name[match.end():], f'{match[1]}組'


def section_key(course):
    """同一班裡認定是不是同一門課。各組的開課代碼相同，學校重編序號時要靠組別分辨。"""
    return course['serial'], course['code'], base_name(course['name'])[1]


def short_class_name(name):
    if not name.startswith('五專'):
        return name, 'external'
    short = name.removeprefix('五專')
    match = re.fullmatch(r'(.+)([一二三四五])年(.)班', short)
    if match:
        short = ''.join(match.groups())
    kind = 'elective' if not match or short.startswith(('體育', '通識')) else 'regular'
    return short, kind


# 原始資料 → 資料檔

def _is_waiting(name):
    return name.startswith('待聘')


def five_year_teachers(courses):
    """五專教師的「代碼 → 姓名」；只看有上課時間的五專課。"""
    teachers = {
        code: name
        for course in courses if course.edu == FIVE_YEAR and course.slots
        for code, name in course.teachers if not _is_waiting(name)
    }
    codes = defaultdict(list)
    for code, name in teachers.items():
        codes[name].append(code)
    duplicates = [name for name, same in codes.items() if len(same) > 1]
    if duplicates:
        raise DataError(f'有同名但不同人的教師，要先決定如何區分：{"、".join(duplicates)}')
    return teachers


def _checked_teachers(course, shown):
    """以班級課表顯示的教師為準，並補回清單裡變成「?」的罕用字。"""
    teachers = []
    for code, name in course.teachers:
        if '?' in name:
            pattern = re.escape(name).replace(r'\?', '.')
            matches = [other for other in shown if '?' not in other and re.fullmatch(pattern, other)]
            if len(matches) != 1:
                raise DataError(f'{course.class_name} {course.name}：補不回教師姓名「{name}」')
            name = matches[0]
        teachers.append((code, name))
    present = [(code, name) for code, name in teachers if name in shown]
    if not present and any(not _is_waiting(name) for _, name in teachers):
        names = '、'.join(name for _, name in teachers)
        raise DataError(f'{course.class_name} {course.name}：清單教師是{names}，班級課表是{"、".join(sorted(shown))}')
    return present or teachers


def verify_against_grid(courses, grids):
    """五專課程逐格和「班級課表」頁核對，回傳修正過教師的課程。"""
    seen = {class_name: set() for class_name in grids}
    result = []
    for course in courses:
        if course.edu != FIVE_YEAR or not course.slots:
            result.append(course)
            continue
        if course.class_name not in grids:
            raise DataError(f'沒有抓到「{course.class_name}」的班級課表')
        entries = [entry for entry in grids[course.class_name] if entry[0] == course.serial]
        if {(weekday, period) for _, weekday, period, _ in entries} != set(course.slots):
            raise DataError(f'{course.class_name} {course.name}（序號 {course.serial}）：上課時間和班級課表不同')
        seen[course.class_name].add(course.serial)
        result.append(replace(course, teachers=_checked_teachers(course, {entry[3] for entry in entries})))
    for class_name, entries in grids.items():
        extra = {entry[0] for entry in entries} - seen[class_name]
        if extra:
            raise DataError(f'{class_name}的班級課表有清單沒有的課，序號 {"、".join(sorted(extra))}')
    return result


def _division(course):
    if course.edu in NIGHT_PROGRAMS:
        return 'night'
    if course.edu in DAY_PROGRAMS:
        return 'day'
    raise DataError(f'{course.class_name}：還不知道學制「{course.edu}」用哪一種節次')


def _is_required(course):
    if course.category in REQUIRED_CATEGORIES:
        return course.name not in NOT_FOR_WHOLE_CLASS
    if course.category in ELECTIVE_CATEGORIES:
        return False
    raise DataError(f'{course.class_name} {course.name}：不認得選修別「{course.category}」')


def _choice_groups(courses):
    """同一班的必修中，要由學生選一門的組合：{序號: 組名}。"""
    sections = defaultdict(list)
    for course in courses:
        sections[base_name(course.name)[0]].append(course)
    groups = {
        course.serial: name for name, same in sections.items() if len(same) > 1 for course in same
    }
    groups |= {course.serial: CHOOSE_ONE[course.name] for course in courses if course.name in CHOOSE_ONE}
    # 名稱不同但同時段的必修也只能選一門
    clusters = []
    for course in courses:
        if course.serial in groups:
            continue
        slots = set(course.slots)
        overlapping = [cluster for cluster in clusters if cluster['slots'] & slots]
        merged = {'courses': [course], 'slots': slots}
        for cluster in overlapping:
            clusters.remove(cluster)
            merged['courses'] += cluster['courses']
            merged['slots'] |= cluster['slots']
        clusters.append(merged)
    for cluster in clusters:
        if len(cluster['courses']) > 1:
            name = '／'.join(sorted(course.name for course in cluster['courses']))
            groups.update({course.serial: name for course in cluster['courses']})
    return groups


def build(term, courses, teachers):
    """teachers 是兩個學期合計的五專教師（代碼 → 姓名）；其他人的姓名不寫入資料檔。"""
    included = [
        course for course in courses
        if course.slots and (course.edu == FIVE_YEAR or any(code in teachers for code, _ in course.teachers))
    ]
    included.sort(key=lambda course: (
        KINDS.index(short_class_name(course.class_name)[1]), course.class_code, int(course.serial),
    ))
    by_class = defaultdict(list)
    for course in included:
        by_class[short_class_name(course.class_name)].append(course)

    data = {
        'term': term,
        'starts_on': TERM_STARTS[term],
        'classes': [{'name': name, 'kind': kind} for name, kind in by_class],
        'courses': [],
    }
    for (class_name, kind), members in by_class.items():
        groups = _choice_groups([c for c in members if _is_required(c)]) if kind == 'regular' else {}
        data['courses'] += [{
            'class': class_name,
            'serial': course.serial,
            'code': course.code,
            'name': course.name,
            'teachers': [teachers[code] for code, _ in course.teachers if code in teachers],
            'category': course.category,
            'required': _is_required(course),
            'choice_group': groups.get(course.serial, ''),
            'room': course.room or PENDING_ROOM,
            'division': _division(course),
            'slots': [list(slot) for slot in sorted(course.slots)],
        } for course in members]
    return data


def low_enrolment(data, courses):
    """列出選課人數明顯比全班少、卻會自動加入每位學生課表的必修，由人判斷是不是真的必修。"""
    regular = {item['name'] for item in data['classes'] if item['kind'] == 'regular'}
    enrolled = {(short_class_name(c.class_name)[0], c.serial, c.code): c.enrolled or 0 for c in courses}
    by_class = defaultdict(list)
    for course in data['courses']:
        if course['class'] in regular and course['required'] and not course['choice_group']:
            by_class[course['class']].append((course['name'], enrolled[course['class'], course['serial'], course['code']]))
    warnings = []
    for class_name, members in by_class.items():
        usual = median(count for _, count in members)
        warnings += [
            f'{class_name} {name}：{count} 人選課，班上其他必修約 {usual:g} 人'
            for name, count in members if usual >= 10 and count < usual * LOW_ENROLMENT
        ]
    return warnings


# 資料檔的檢查、輸出與比較

def _require(condition, message):
    if not condition:
        raise DataError(message)


def _is_text(value, limit, blank=False):
    return isinstance(value, str) and len(value) <= limit and (blank or bool(value.strip()))


def _check_course(course, class_names):
    label = f'{course["class"]} {course["name"]}'
    _require(course['class'] in class_names, f'{label}：班級不在清單裡')
    _require(_is_text(course['name'], 100), f'{label}：課名不正確')
    _require(_is_text(course['serial'], 10) and _is_text(course['code'], 20), f'{label}：缺少開課序號或代碼')
    _require(
        all(_is_text(name, 50) and '?' not in name for name in course['teachers'])
        and len(set(course['teachers'])) == len(course['teachers']),
        f'{label}：教師姓名不正確',
    )
    _require(_is_text(course['room'], 50), f'{label}：教室不正確')
    _require(_is_text(course['category'], 10), f'{label}：選修別不正確')
    _require(_is_text(course['choice_group'], 100, blank=True), f'{label}：分組名稱不正確')
    _require(isinstance(course['required'], bool), f'{label}：必修欄位不正確')
    _require(course['division'] in ('day', 'night'), f'{label}：部別不正確')
    slots = [(weekday, period) for weekday, period in course['slots']]
    _require(
        slots and len(set(slots)) == len(slots)
        and all(weekday in range(1, 8) and period in range(1, MAX_PERIOD + 1) for weekday, period in slots),
        f'{label}：上課時間不正確',
    )


def check(data):
    """部署前檢查；有問題就丟 DataError。"""
    try:
        _require(re.fullmatch(r'\d{2,3}-[12]', data['term']), '學期代號不正確')
        date.fromisoformat(data['starts_on'])
        class_names = [item['name'] for item in data['classes']]
        _require(len(set(class_names)) == len(class_names), '班級重複')
        for item in data['classes']:
            _require(_is_text(item['name'], 50) and item['kind'] in KINDS, f'班級「{item["name"]}」不正確')
        keys = [(course['class'], course['serial']) for course in data['courses']]
        _require(len(set(keys)) == len(keys), '同一班有重複的開課序號')
        for course in data['courses']:
            _check_course(course, class_names)
    except (KeyError, TypeError, ValueError) as error:
        raise DataError(f'資料檔格式不正確：{error!r}') from error


def dumps(data):
    def line(value):
        return json.dumps(value, ensure_ascii=False)

    def block(items):
        return '[' + ','.join(f'\n    {line(item)}' for item in items) + '\n  ]'

    return (
        '{\n'
        f'  "term": {line(data["term"])},\n'
        f'  "starts_on": {line(data["starts_on"])},\n'
        f'  "classes": {block(data["classes"])},\n'
        f'  "courses": {block(data["courses"])}\n'
        '}\n'
    )


@dataclass
class Diff:
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)


FIELD_LABELS = {
    'name': '課名', 'teachers': '教師', 'category': '選修別', 'required': '必修',
    'choice_group': '必修分組', 'room': '教室', 'division': '部別', 'slots': '時間',
}


def _show(value):
    if isinstance(value, bool):
        return '是' if value else '否'
    if isinstance(value, list) and value and isinstance(value[0], list):
        return '、'.join(f'週{WEEKDAYS[weekday]}第{period}節' for weekday, period in value)
    return ('、'.join(value) if isinstance(value, list) else value) or '無'


def _describe(course):
    return f'{course["class"]} {course["name"]}（序號 {course["serial"]}）'


def diff(old, new):
    def index(data):
        return {
            (course['class'], *section_key(course)): course
            for course in (data or {'courses': []})['courses']
        }

    before, after = index(old), index(new)
    result = Diff()
    for key, course in after.items():
        if key not in before:
            result.added.append(f'{_describe(course)}：{_show(course["teachers"])}，{_show(course["slots"])}')
            continue
        changes = [
            f'{label} {_show(before[key][name])} → {_show(course[name])}'
            for name, label in FIELD_LABELS.items() if before[key][name] != course[name]
        ]
        if changes:
            result.changed.append(f'{_describe(course)}：{"；".join(changes)}')
    result.removed = [_describe(course) for key, course in before.items() if key not in after]
    return result
