"""把 schedule/data 的課表同步到資料庫。可以重複執行，沒有變動時不寫入。"""
import hashlib
import json
from dataclasses import dataclass
from datetime import date, time

from django.db import transaction

from .models import ClassGroup, Course, CourseOverride, Period, Room, Slot, Teacher, Term
from .ntub.dataset import DATA_DIR, KINDS, DataError, check, dumps, section_key

DAY = Period.Division.DAY
NIGHT = Period.Division.NIGHT
EVENING = {
    11: (time(18, 30), time(19, 15)),
    12: (time(19, 20), time(20, 5)),
    13: (time(20, 15), time(21, 0)),
    14: (time(21, 5), time(21, 50)),
}
PERIODS = {
    DAY: {
        1: (time(8, 10), time(9, 0)),
        2: (time(9, 10), time(10, 0)),
        3: (time(10, 10), time(11, 0)),
        4: (time(11, 10), time(12, 0)),
        5: (time(13, 30), time(14, 20)),
        6: (time(14, 25), time(15, 15)),
        7: (time(15, 25), time(16, 15)),
        8: (time(16, 20), time(17, 10)),
        9: (time(17, 15), time(18, 5)),
        10: (None, None),  # 學校有排課，但沒有公布時間
        **EVENING,
    },
    NIGHT: {
        1: (time(8, 15), time(9, 0)),
        2: (time(9, 5), time(9, 50)),
        3: (time(10, 0), time(10, 45)),
        4: (time(10, 50), time(11, 35)),
        5: (time(11, 40), time(12, 25)),
        6: (time(13, 30), time(14, 15)),
        7: (time(14, 20), time(15, 5)),
        8: (time(15, 15), time(16, 0)),
        9: (time(16, 5), time(16, 50)),
        10: (time(16, 55), time(17, 40)),
        **EVENING,
    },
}
# 每種班級的排序起點，手動建立的班級預設是 0
SORT_BASE = {kind: index * 1000 + 1 for index, kind in enumerate(KINDS)}


@dataclass
class ImportResult:
    term: str
    created: int = 0
    updated: int = 0
    removed: int = 0
    removed_choices: int = 0
    skipped: bool = False


def load_files(directory=DATA_DIR):
    """讀取並檢查所有資料檔；不碰資料庫。"""
    files = []
    for path in sorted(directory.glob('*.json')):
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
        except ValueError as error:
            raise DataError(f'{path.name} 不是正確的 JSON：{error}') from error
        try:
            check(data)
        except DataError as error:
            raise DataError(f'{path.name}：{error}') from error
        if data['term'] != path.stem:
            raise DataError(f'{path.name} 裡面是 {data["term"]} 的課表')
        files.append(data)
    if not files:
        raise DataError(f'{directory} 沒有課表資料檔')
    return files


def _write_periods():
    Period.objects.bulk_create(
        [
            Period(division=division, number=number, start_time=start, end_time=end)
            for division, periods in PERIODS.items() for number, (start, end) in periods.items()
        ],
        update_conflicts=True,
        unique_fields=['division', 'number'],
        update_fields=['start_time', 'end_time'],
    )
    return {(period.division, period.number): period.pk for period in Period.objects.all()}


def _by_name(model, names, **defaults):
    names = set(names)
    existing = set(model.objects.filter(name__in=names).values_list('name', flat=True))
    model.objects.bulk_create(model(name=name, **defaults) for name in sorted(names - existing))
    return {item.name: item for item in model.objects.filter(name__in=names)}


def _write_classes(items):
    classes = _by_name(ClassGroup, (item['name'] for item in items))
    changed = []
    for index, item in enumerate(items):
        class_group = classes[item['name']]
        wanted = (item['kind'], SORT_BASE[item['kind']] + index)
        if (class_group.kind, class_group.sort_order) != wanted:
            class_group.kind, class_group.sort_order = wanted
            changed.append(class_group)
    ClassGroup.objects.bulk_update(changed, ['kind', 'sort_order'])
    return classes


def _sync_links(model, wanted, keys):
    """讓每門課的關聯資料（教師或時段）和 wanted 相同，回傳有改變的課程 id。"""
    existing = {}
    for pk, course_id, *key in model.objects.filter(course_id__in=wanted).values_list('pk', 'course_id', *keys):
        existing[course_id, *key] = pk
    target = {(course_id, *key) for course_id, items in wanted.items() for key in items}
    extra = [pk for key, pk in existing.items() if key not in target]
    missing = sorted(target - set(existing))
    model.objects.filter(pk__in=extra).delete()
    model.objects.bulk_create(model(**dict(zip(('course_id', *keys), key))) for key in missing)
    return {key[0] for key in missing} | {key[0] for key in existing if key not in target}


@transaction.atomic
def import_term(data):
    digest = hashlib.sha256(dumps(data).encode()).hexdigest()
    year, number = map(int, data['term'].split('-'))
    periods = _write_periods()
    term, _ = Term.objects.get_or_create(
        year=year, number=number, defaults={'starts_on': date.fromisoformat(data['starts_on'])}
    )
    if term.data_hash == digest:
        return ImportResult(data['term'], skipped=True)

    classes = _write_classes(data['classes'])
    teachers = _by_name(Teacher, (name for course in data['courses'] for name in course['teachers']))
    # 老師先自行新增、學校資料才出現同名教師時，視為已核准
    Teacher.objects.filter(pk__in=[t.pk for t in teachers.values() if not t.is_approved]).update(is_approved=True)
    rooms = _by_name(Room, (course['room'] for course in data['courses']))

    # 序號相同但開課代碼或組別不同，是學校把序號給了別的課，不能沿用原本的紀錄
    wanted = {(classes[item['class']].pk, *section_key(item)): item for item in data['courses']}
    imported = Course.objects.filter(term=term).exclude(serial='')
    existing = {
        (course.class_group_id, *section_key({'serial': course.serial, 'code': course.code, 'name': course.name})): course
        for course in imported
    }
    removed = [course.pk for key, course in existing.items() if key not in wanted]
    result = ImportResult(data['term'], removed=len(removed))
    result.removed_choices = CourseOverride.objects.filter(course_id__in=removed).count()
    Course.objects.filter(pk__in=removed).delete()

    fields = {'name': 'name', 'is_required': 'required', 'category': 'category', 'choice_group': 'choice_group'}
    new, changed = [], []
    for key, item in wanted.items():
        course = existing.get(key)
        if course is None:
            course = Course(term=term, class_group_id=key[0], serial=item['serial'], code=item['code'])
            new.append(course)
        elif any(getattr(course, name) != item[source] for name, source in fields.items()):
            changed.append(course)
        for name, source in fields.items():
            setattr(course, name, item[source])
    Course.objects.bulk_create(new)
    Course.objects.bulk_update(changed, list(fields), batch_size=200)

    ids = {
        (course.class_group_id, course.serial): course.pk for course in imported.all()
    }
    items = {ids[key[0], item['serial']]: item for key, item in wanted.items()}
    touched = {course.pk for course in changed}
    touched |= _sync_links(
        Course.teachers.through,
        {pk: {(teachers[name].pk,) for name in item['teachers']} for pk, item in items.items()},
        ['teacher_id'],
    )
    touched |= _sync_links(
        Slot,
        {
            pk: {
                (weekday, periods[item['division'], period], rooms[item['room']].pk)
                for weekday, period in item['slots']
            }
            for pk, item in items.items()
        },
        ['weekday', 'period_id', 'room_id'],
    )
    result.created = len(new)
    result.updated = len(touched - {course.pk for course in new})
    term.data_hash = digest
    term.starts_on = date.fromisoformat(data['starts_on'])
    term.save()
    return result


@transaction.atomic
def import_all(directory=DATA_DIR):
    """全部學期一起成功或一起退回。"""
    return [import_term(data) for data in load_files(directory)]
