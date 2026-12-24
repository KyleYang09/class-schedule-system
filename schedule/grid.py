"""把上課時段排成課表格子。"""
from collections import defaultdict
from datetime import datetime, time, timedelta

from .models import Period, Weekday
from .ntub.dataset import base_name

FILL_COUNT = 4
TILE_HEIGHT = 100
TILE_GAP = 8
CHAR_HEIGHT = 22
SMALL_CHAR_HEIGHT = 16
TILE_PADDING = 28
NOON = time(12, 30)
BREAK_MINUTES = 60
DAY_PERIODS = 9


def _minutes_between(earlier, later):
    day = datetime(2000, 1, 1)
    return (datetime.combine(day, later) - datetime.combine(day, earlier)) / timedelta(minutes=1)


def period_rows(periods, now=None):
    """節次列；學校沒有公布時間的節次只有編號，不影響休息時間的判斷。"""
    rows = []
    previous = None
    for period in periods:
        row = {'period': period, 'is_now': False, 'break_label': '', 'break_time': ''}
        rows.append(row)
        if period.start_time is None:
            continue
        row['is_now'] = bool(now and period.start_time <= now <= period.end_time)
        if previous and _minutes_between(previous.end_time, period.start_time) >= BREAK_MINUTES:
            row['break_label'] = '午休' if previous.end_time <= NOON <= period.start_time else '休息'
            row['break_time'] = f'{previous.end_time:%H:%M}–{period.start_time:%H:%M}'
        previous = period
    return rows


def visible_periods(periods, slots, division):
    """日間固定顯示第 1–9 節，更晚的有課才顯示；進修部只顯示用到的範圍。"""
    used = [slot.period.number for slot in slots if slot.period.division == division]
    if division == Period.Division.DAY:
        first, last = 1, max(used, default=0)
        last = max(last, DAY_PERIODS)
    elif used:
        first, last = min(used), max(used)
    else:
        return []
    return [period for period in periods if period.division == division and first <= period.number <= last]


def text_length(text, unit):
    return sum(unit * (0.55 if ord(char) < 128 else 1) for char in text)


def fits_vertically(cell):
    if cell['rowspan'] < 2 or len(cell['entries']) > 1:
        return False
    entry = cell['entries'][0]
    height = cell['rowspan'] * TILE_HEIGHT + (cell['rowspan'] - 1) * TILE_GAP - TILE_PADDING
    small = [*entry['lines'], entry['room']]
    return (
        text_length(entry['name'], CHAR_HEIGHT) <= height
        and len(small) <= 2
        and all(len(text) * SMALL_CHAR_HEIGHT <= height for text in small)
    )


def _group(slots, key):
    groups = defaultdict(list)
    for slot in slots:
        groups[key(slot)].append(slot)
    return groups.values()


def _class_entries(slots):
    """同一門課的分組寫在一起，課名只寫一次。"""
    entries = []
    for same in _group(slots, lambda slot: base_name(slot.course.name)[0]):
        if len(same) == 1:
            course, room = same[0].course, same[0].room.name
            entries.append({'name': course.name, 'lines': [course.teacher_names], 'room': room})
            continue
        shared_room = same[0].room.name if len({slot.room_id for slot in same}) == 1 else ''
        # 沒有組別標記的分組維持開課序號的順序
        sections = sorted(
            ((base_name(slot.course.name)[1], slot.course.teacher_names, slot.room.name) for slot in same),
            key=lambda section: section[0],
        )
        entries.append({
            'name': base_name(same[0].course.name)[0],
            'lines': [
                f'{marker} {teachers}'.strip() + ('' if shared_room else f'・{room}')
                for marker, teachers, room in sections
            ],
            'room': shared_room,
        })
    return entries


def _teacher_entries(slots):
    """合班上課寫成一門課，列出所有班級。"""
    return [
        {
            'name': same[0].course.name,
            'lines': ['、'.join(slot.course.class_group.name for slot in same)],
            'room': same[0].room.name,
        }
        for same in _group(slots, lambda slot: (slot.course.name, slot.room_id))
    ]


def _course_count(slots, kind):
    if kind == 'class':
        return len({base_name(slot.course.name)[0] for slot in slots})
    times = defaultdict(set)
    for slot in slots:
        times[slot.course].add((slot.weekday, slot.period_id))
    return len({(course.name, frozenset(when)) for course, when in times.items()})


def build_grid(slots, periods, kind, today, now):
    """kind：class 是班級課表（顯示教師），teacher 是教師課表（顯示班級）。"""
    make_entries = _class_entries if kind == 'class' else _teacher_entries
    rows = period_rows(periods, now)
    by_cell = defaultdict(list)
    for slot in sorted(slots, key=lambda slot: slot.course_id):
        by_cell[slot.weekday, slot.period_id].append(slot)

    above = {}
    for row in rows:
        row['cells'] = []
        for day in Weekday.values:
            found = by_cell.get((day, row['period'].pk))
            if not found:
                above[day] = None
                row['cells'].append({'empty': True, 'weekend': day > 5, 'today': day == today})
                continue
            content = {(slot.course_id, slot.room_id) for slot in found}
            owner = above.get(day)
            if owner and owner['content'] == content and not row['break_label']:
                owner['cell']['rowspan'] += 1
                row['cells'].append({'skip': True, 'entries': owner['cell']['entries']})
                continue
            cell = {'entries': make_entries(found), 'fill': found[0].course_id % FILL_COUNT, 'rowspan': 1}
            above[day] = {'cell': cell, 'content': content}
            row['cells'].append(cell)
    for row in rows:
        for cell in row['cells']:
            if 'rowspan' in cell:
                cell['vertical'] = fits_vertically(cell)

    shown = {period.pk for period in periods}
    lessons = {key for key in by_cell if key[1] in shown}
    return {
        'days': [
            {
                'number': day,
                'label': label,
                'weekend': day > 5,
                'lesson_count': sum(weekday == day for weekday, _ in lessons),
            }
            for day, label in Weekday.choices
        ],
        'rows': rows,
        'has_weekend': any(weekday > 5 for weekday, _ in lessons),
        'lesson_count': len(lessons),
        'course_count': _course_count(slots, kind),
    }
