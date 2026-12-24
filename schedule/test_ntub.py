import json
from dataclasses import replace
from io import BytesIO, StringIO, TextIOWrapper
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import CommandError, call_command
from django.test import SimpleTestCase

from .ntub import client
from .ntub.dataset import (
    DataError, base_name, build, check, diff, dumps, five_year_teachers, low_enrolment, short_class_name, verify_against_grid,
)
from .ntub.parse import PageFormatError, RawCourse, parse_class_grid, parse_courses

COURSE_HEADER = '<tr class="tableHeaderColor">' + ''.join(
    f'<td width="80">{title}</td>' for title in (
        '開課班級', '開課序號', '開課代碼', '科目名稱', '任課老師', '上課時間/地點', '學分數', '時數', '上限/已選人數', '選修別',
    )
) + '</tr>'


def course_row(class_name, class_code, serial, code, name, teachers, place, category):
    cells = [
        class_name, serial, code,
        f'''<a href="javascript:ConnectCos_Short('115','1','{class_code}','{serial}','{code}');">{name}</a>''',
        teachers, place, '3.0', '3.0', '50/48', category,
    ]
    return '<tr>' + ''.join(
        f'<td width="80" valign="top"><p style="margin: 3px;"><label>\r\n   {cell}</label></p></td>' for cell in cells
    ) + '</tr>'


def course_page(*rows):
    return (
        '<html><select name="ddlDept"><option value="1">五專</option></select><table><tr><td><table>'
        f'{COURSE_HEADER}</table></td></tr>'
        + ''.join(f'<tr><td><table>{row}</table></td></tr>' for row in rows) + '</table></html>'
    )


def grid_entry(serial, name, *lines):
    link = f'''<a href="javascript:ConnectCos_Short('115','1','50630A','{serial}','50635330');">{name}</a>'''
    return link + '<br>' + ''.join(f'{line}<br>' for line in lines)


def grid_page(rows, class_name='五專資管三年甲班'):
    """rows：{節次文字: {星期: 內容}}"""
    body = ''.join(
        f"<tr>\n<td width='9%'>{label}<br>08:10<br>09:00</td>\n"
        + ''.join(f"<td id='bgContent1'>{cells.get(day, '')}</td>\n" for day in range(1, 8)) + '</tr>\n'
        for label, cells in rows.items()
    )
    return (
        f'<span id="lblClass">{class_name}</span>'
        f"<table id='bgBase' width=96%>\n<tr bgcolor='#dcdcdc'>\n<td>節次</td><td>一</td></tr>\n{body}</table>"
    )


class ParseTests(SimpleTestCase):
    def test_course_row_becomes_raw_course(self):
        page = course_page(course_row(
            '五專資管三年甲班', '50630A', '15', '50635330', '資訊管理導論', '1234 王小明,A057 李&nbsp;小華',
            '102 103 312/A4708 電708(承曦樓)', '專必',
        ))
        self.assertEqual(parse_courses(page, '7'), [RawCourse(
            edu='7', class_name='五專資管三年甲班', class_code='50630A', serial='15', code='50635330',
            name='資訊管理導論', teachers=[('1234', '王小明'), ('A057', '李 小華')],
            slots=[(1, 2), (1, 3), (3, 12)], room='電708(承曦樓)', category='專必', enrolled=48,
        )])

    def test_course_without_time_teacher_or_room(self):
        page = course_page(
            course_row('五專資管三年甲班', '50630A', '0', 'ntcb0001', '導師滿意度', '', '/', '通必'),
            course_row('四技資管一年甲班', '40610A', '5', '4061', '程式設計', '1234 王小明', '507 508/', '專必'),
        )
        first, second = parse_courses(page, '7')
        self.assertEqual((first.teachers, first.slots, first.room), ([], [], ''))
        self.assertEqual((second.slots, second.room), ([(5, 7), (5, 8)], ''))

    def test_several_rooms_are_joined(self):
        page = course_page(course_row(
            '四技資管一年甲班', '40610A', '5', '4061', '程式設計', '1234 王小明', '507/A6503 藝503,A6507 藝507', '專必',
        ))
        self.assertEqual(parse_courses(page, '4')[0].room, '藝503、藝507')

    def test_error_page_raises(self):
        for page in ('<html>系統忙碌中</html>', ''):
            with self.subTest(page=page):
                with self.assertRaises(PageFormatError):
                    parse_courses(page, '7')
                with self.assertRaises(PageFormatError):
                    parse_class_grid(page)

    def test_unexpected_time_format_raises(self):
        page = course_page(course_row(
            '五專資管三年甲班', '50630A', '15', '5063', '導論', '1234 王小明', '週一 2-3/A4708 電708', '專必',
        ))
        with self.assertRaises(PageFormatError):
            parse_courses(page, '7')

    def test_class_grid_lists_serial_time_and_teacher(self):
        page = grid_page({
            '第一節': {},
            '第二節': {1: grid_entry('15', '導論', '王小明', '電708')},
            '第十節': {5: grid_entry('4', '英文(A組)', '李小華', '育301', '共同空堂') + grid_entry('5', '英文(B組)', '林?', '育302')},
            '第十二節': {7: grid_entry('6', '專題', '', '')},
        })
        self.assertEqual(parse_class_grid(page), ('五專資管三年甲班', {
            ('15', 1, 2, '王小明'), ('4', 5, 10, '李小華'), ('5', 5, 10, '林?'), ('6', 7, 12, ''),
        }))

    def test_grid_labels_are_not_courses(self):
        page = grid_page({'第八節': {1: '共同空堂<br>' + grid_entry('4', '英文', '李小華', '育301'), 3: '課外活動'}})
        self.assertEqual(parse_class_grid(page)[1], {('4', 1, 8, '李小華')})

    def test_unknown_grid_link_raises(self):
        with self.assertRaises(PageFormatError):
            parse_class_grid(grid_page({'第一節': {1: '<a href="/course/15">導論</a><br>王小明'}}))


def raw(name='資訊管理導論', serial='15', slots=((1, 2),), teachers=(('1234', '王小明'),), **fields):
    values = {
        'edu': '7', 'class_name': '五專資管三年甲班', 'class_code': '50630A', 'code': f'c{serial}',
        'room': '電708', 'category': '專必',
    }
    return RawCourse(name=name, serial=serial, slots=list(slots), teachers=list(teachers), **values | fields)


def external(name='程式設計', serial='1', **fields):
    values = {'edu': '4', 'class_name': '四技資管二年甲班', 'class_code': '40620A'}
    return raw(name=name, serial=serial, **values | fields)


def build_one_term(*courses):
    return build('115-1', courses, five_year_teachers(courses))


class NameTests(SimpleTestCase):
    def test_base_name_strips_group_marker(self):
        self.assertEqual(base_name('專題製作(A組)'), ('專題製作', 'A組'))
        self.assertEqual(base_name('專題(I 組)'), ('專題', 'I組'))
        self.assertEqual(base_name('英文寫作(一)(上)(B組)'), ('英文寫作(一)(上)', 'B組'))
        self.assertEqual(base_name('體育三(上)'), ('體育三(上)', ''))

    def test_class_names_are_shortened(self):
        for source, expected in {
            '五專資管三年甲班': ('資管三甲', 'regular'),
            '五專體育興趣四年乙班': ('體育興趣四乙', 'elective'),
            '五專通識本土語文': ('通識本土語文', 'elective'),
            '五專通識': ('通識', 'elective'),
            '四技資管二年甲班': ('四技資管二年甲班', 'external'),
            '進四技通識核心必修': ('進四技通識核心必修', 'external'),
        }.items():
            with self.subTest(source=source):
                self.assertEqual(short_class_name(source), expected)


class BuildTests(SimpleTestCase):
    def test_course_is_converted(self):
        data = build_one_term(raw(slots=[(1, 3), (1, 2)]))
        self.assertEqual(data, {
            'term': '115-1',
            'starts_on': '2026-08-01',
            'classes': [{'name': '資管三甲', 'kind': 'regular'}],
            'courses': [{
                'class': '資管三甲', 'serial': '15', 'code': 'c15', 'name': '資訊管理導論',
                'teachers': ['王小明'], 'category': '專必', 'required': True, 'choice_group': '',
                'room': '電708', 'division': 'day', 'slots': [[1, 2], [1, 3]],
            }],
        })
        check(data)

    def test_course_without_time_is_skipped(self):
        data = build_one_term(raw(slots=[]))
        self.assertEqual((data['classes'], data['courses']), ([], []))

    def test_waiting_teacher_means_no_teacher(self):
        data = build_one_term(
            raw(serial='1', teachers=[('0787', '待聘d')]), raw(serial='2', teachers=[('0000', '待聘')], slots=[(2, 1)]),
        )
        self.assertEqual([course['teachers'] for course in data['courses']], [[], []])

    def test_missing_room_is_shown_as_pending(self):
        self.assertEqual(build_one_term(raw(room=''))['courses'][0]['room'], '待排教室')

    def test_external_course_needs_a_five_year_teacher(self):
        data = build_one_term(
            raw(),
            external('合開', '1', teachers=[('1234', '王小明'), ('9999', '外系老師')]),
            external('別人的課', '2', teachers=[('9999', '外系老師')]),
            external('待聘的課', '3', teachers=[('0787', '待聘d')]),
        )
        self.assertEqual([course['name'] for course in data['courses']], ['資訊管理導論', '合開'])
        self.assertEqual(data['courses'][1]['teachers'], ['王小明'])
        self.assertNotIn('外系老師', dumps(data))
        self.assertEqual(data['classes'][1], {'name': '四技資管二年甲班', 'kind': 'external'})

    def test_teacher_of_other_term_counts_as_five_year_teacher(self):
        teachers = five_year_teachers([raw(teachers=[('5678', '李小華')])])
        data = build('115-2', [external(teachers=[('5678', '李小?')])], teachers)
        self.assertEqual(data['courses'][0]['teachers'], ['李小華'])
        self.assertEqual(data['starts_on'], '2027-02-01')

    def test_night_programs_use_night_periods(self):
        for edu, division in {'E': 'night', 'G': 'night', 'O': 'night', 'R': 'night', 'S': 'night',
                              '1': 'day', '2': 'day', '3': 'day', '4': 'day', '6': 'day', 'F': 'day'}.items():
            with self.subTest(edu=edu):
                data = build_one_term(raw(), external(edu=edu))
                self.assertEqual(data['courses'][1]['division'], division)

    def test_required_follows_category(self):
        for category, required in {
            '通必': True, '專必': True, '必選': True, '一般': True, '校必': True, '專選': False, '選修': False, '通選': False,
        }.items():
            with self.subTest(category=category):
                self.assertIs(build_one_term(raw(category=category))['courses'][0]['required'], required)

    def test_unknown_category_and_program_are_errors(self):
        for courses in ([raw(category='新類別')], [raw(), external(edu='X')]):
            with self.assertRaises(DataError):
                build_one_term(*courses)

    def groups(self, *courses):
        return [course['choice_group'] for course in build_one_term(*courses)['courses']]

    def test_same_name_sections_share_a_choice_group(self):
        self.assertEqual(self.groups(
            raw('英文寫作(A組)', '1'), raw('英文寫作(B組)', '2'),
            raw('企業實務專題', '3', [(2, 1)]), raw('企業實務專題', '4', [(2, 1)]),
            raw('會計(A組)', '5', [(3, 1)]),
        ), ['英文寫作', '英文寫作', '企業實務專題', '企業實務專題', ''])

    def test_overlapping_required_courses_share_a_choice_group(self):
        self.assertEqual(self.groups(
            raw('網頁設計', '1', [(1, 2), (1, 3)]), raw('商業攝影', '2', [(1, 3)]), raw('會計', '3', [(1, 4)]),
        ), ['商業攝影／網頁設計', '商業攝影／網頁設計', ''])

    def test_second_languages_share_a_choice_group(self):
        names = ('日語寫作與翻譯', '西語寫作與翻譯', '法語寫作與翻譯', '德語寫作與翻譯')
        slots = ((5, 5), (4, 5), (4, 5), (3, 3))
        self.assertEqual(
            self.groups(*(
                raw(name, serial=str(number), slots=(slot,))
                for number, (name, slot) in enumerate(zip(names, slots), start=1)
            )),
            ['第二外語寫作與翻譯'] * 4,
        )

    def test_remedial_course_is_not_required_for_the_whole_class(self):
        course = build_one_term(raw('英語訓練(畢輔)', category='校必'))['courses'][0]
        self.assertEqual((course['required'], course['category']), (False, '校必'))

    def low_enrolment(self, *courses):
        return low_enrolment(build_one_term(*courses), courses)

    def test_required_course_with_few_students_is_reported(self):
        full = [raw(f'必修{n}', serial=str(n), slots=((n, 1),), enrolled=50) for n in range(1, 4)]
        few = raw('選修性質的必修', serial='9', slots=((5, 1),), enrolled=20)
        self.assertEqual(
            self.low_enrolment(*full, few), ['資管三甲 選修性質的必修：20 人選課，班上其他必修約 50 人'],
        )
        self.assertEqual(self.low_enrolment(*full, replace(few, category='專選')), [])
        self.assertEqual(self.low_enrolment(*full, replace(few, enrolled=45)), [])

    def test_sections_are_not_reported_for_few_students(self):
        full = [raw(f'必修{n}', serial=str(n), slots=((n, 1),), enrolled=50) for n in range(1, 4)]
        sections = [raw(f'英文({group}組)', serial=group, slots=((5, 1),), enrolled=25) for group in ('7', '8')]
        sections = [replace(course, name=f'英文({group}組)') for course, group in zip(sections, 'AB')]
        self.assertEqual(self.low_enrolment(*full, *sections), [])

    def test_enrolment_is_ignored_before_students_have_chosen(self):
        courses = [raw(f'必修{n}', serial=str(n), slots=((n, 1),), enrolled=n - 2) for n in range(1, 5)]
        self.assertEqual(self.low_enrolment(*courses), [])

    def test_electives_and_other_classes_have_no_choice_group(self):
        self.assertEqual(self.groups(
            raw('日文(A組)', '1', category='專選'), raw('日文(B組)', '2', category='專選'),
            raw('排球', '3', category='一般', class_name='五專體育興趣四年甲班', class_code='59040A'),
            raw('排球', '4', category='一般', class_name='五專體育興趣四年甲班', class_code='59040A'),
        ), ['', '', '', ''])

    def test_two_teachers_with_same_name_is_an_error(self):
        with self.assertRaisesMessage(DataError, '王小明'):
            five_year_teachers([raw(), raw(serial='16', teachers=[('5678', '王小明')])])

    def test_output_is_stable(self):
        courses = [
            raw(serial='2'), raw(serial='10', slots=[(2, 1)]), external(),
            raw(serial='1', class_name='五專財稅一年甲班', class_code='50310A'),
            raw(serial='1', class_name='五專通識本土語文', class_code='50010D'),
        ]
        text = dumps(build_one_term(*courses))
        self.assertEqual(text, dumps(build_one_term(*reversed(courses))))
        data = build_one_term(*courses)
        self.assertEqual(
            [(course['class'], course['serial']) for course in data['courses']],
            [('財稅一甲', '1'), ('資管三甲', '2'), ('資管三甲', '10'), ('通識本土語文', '1'), ('四技資管二年甲班', '1')],
        )
        # 一門課一行，更新後的差異才看得懂
        self.assertEqual(sum('"serial"' in line for line in text.splitlines()), 5)


class VerifyTests(SimpleTestCase):
    def verify(self, course, *entries):
        return verify_against_grid([course], {course.class_name: set(entries)})

    def test_matching_course_is_unchanged(self):
        self.assertEqual(self.verify(raw(), ('15', 1, 2, '王小明')), [raw()])

    def test_missing_character_is_restored_from_class_page(self):
        checked = self.verify(raw(teachers=[('1924', '吳國?')]), ('15', 1, 2, '吳國鳯'))
        self.assertEqual(checked[0].teachers, [('1924', '吳國鳯')])

    def test_unrestorable_character_is_an_error(self):
        with self.assertRaises(DataError):
            self.verify(raw(teachers=[('1924', '吳國?')]), ('15', 1, 2, '吳國?'))

    def test_only_teachers_on_the_class_page_are_kept(self):
        course = raw(teachers=[('1199', '張老師'), ('3036', '廖老師')])
        self.assertEqual(self.verify(course, ('15', 1, 2, '廖老師'))[0].teachers, [('3036', '廖老師')])
        both = self.verify(course, ('15', 1, 2, '廖老師'), ('15', 1, 2, '張老師'))
        self.assertEqual(both[0].teachers, course.teachers)

    def test_different_teacher_is_an_error(self):
        with self.assertRaises(DataError):
            self.verify(raw(), ('15', 1, 2, '李小華'))

    def test_time_mismatch_with_class_page_is_an_error(self):
        for entries in ([], [('15', 1, 3, '王小明')], [('15', 1, 2, '王小明'), ('15', 1, 3, '王小明')]):
            with self.subTest(entries=entries), self.assertRaises(DataError):
                self.verify(raw(), *entries)

    def test_course_missing_from_the_list_is_an_error(self):
        with self.assertRaises(DataError):
            self.verify(raw(), ('15', 1, 2, '王小明'), ('99', 2, 2, '王小明'))

    def test_class_without_grid_is_an_error(self):
        with self.assertRaises(DataError):
            verify_against_grid([raw()], {})

    def test_external_and_untimed_courses_are_not_checked(self):
        courses = [external(), raw(slots=[])]
        self.assertEqual(verify_against_grid(courses, {}), courses)


class CheckTests(SimpleTestCase):
    def setUp(self):
        self.data = build_one_term(raw(), raw(serial='16', slots=[(2, 1)]))

    def assertInvalid(self):
        with self.assertRaises(DataError):
            check(self.data)

    def test_valid_data(self):
        check(self.data)

    def test_broken_courses(self):
        for field, value in {
            'class': '沒有這個班', 'serial': '15', 'name': '', 'teachers': ['王?'], 'slots': [], 'division': 'evening', 'room': '',
        }.items():
            with self.subTest(field=field):
                original = self.data['courses'][1][field]
                self.data['courses'][1][field] = value
                self.assertInvalid()
                self.data['courses'][1][field] = original

    def test_broken_slots(self):
        for slots in ([[0, 1]], [[8, 1]], [[1, 0]], [[1, 15]], [[1, 1], [1, 1]], [[1]]):
            with self.subTest(slots=slots):
                self.data['courses'][0]['slots'] = slots
                self.assertInvalid()

    def test_broken_file(self):
        self.data['classes'].append({'name': '資管三甲', 'kind': 'regular'})
        self.assertInvalid()
        for data in ({}, [], {'term': '115-1'}, {**self.data, 'term': '115'}, {**self.data, 'starts_on': '八月'}):
            with self.subTest(data=str(data)[:30]), self.assertRaises(DataError):
                check(data)


class DiffTests(SimpleTestCase):
    def test_lists_added_removed_and_changed_courses(self):
        old = build_one_term(raw(), raw('會計', '16', [(2, 1)]), raw('統計', '17', [(3, 1)]))
        new = build_one_term(raw(room='育301'), raw('會計', '16', [(2, 1)]), raw('程式', '18', [(4, 1)]))
        changes = diff(old, new)
        self.assertEqual(len(changes.added), 1)
        self.assertIn('資管三甲 程式', changes.added[0])
        self.assertIn('資管三甲 統計', changes.removed[0])
        self.assertEqual(changes.changed, ['資管三甲 資訊管理導論（序號 15）：教室 電708 → 育301'])

    def test_reused_serial_is_remove_and_add(self):
        old = build_one_term(raw())
        new = build_one_term(replace(raw('統計'), code='other'))
        changes = diff(old, new)
        self.assertEqual((len(changes.added), len(changes.removed), changes.changed), (1, 1, []))

    def test_reused_serial_of_another_section_is_remove_and_add(self):
        old = build_one_term(raw('英文寫作(A組)'))
        changes = diff(old, build_one_term(raw('英文寫作(B組)')))
        self.assertEqual((len(changes.added), len(changes.removed), changes.changed), (1, 1, []))

    def test_first_run_has_no_old_data(self):
        self.assertEqual(len(diff(None, build_one_term(raw())).added), 1)


class FakeSchool:
    """假的學校網站：依送出的表單回傳頁面，並記下每個連線送出的步驟。"""

    def __init__(self, course_term='1'):
        self.course_term = course_term
        self.steps = {}

    def __call__(self, form, values):
        steps = self.steps.setdefault(id(form), [])
        self.forms = getattr(self, 'forms', []) + [form]
        steps.append(values and {key: value for key, value in values.items() if value})
        term = (values or {}).get('txtTerm', '1')
        target = (values or {}).get('__EVENTTARGET')
        fields = (
            f'<input type="hidden" name="__VIEWSTATE" value="state{len(steps)}" />'
            f'<input name="txtYear" type="text" value="115" /><input name="txtTerm" type="text" value="{term}" />'
            + self.select('ddlEdu', {'-1': '請選擇', '7': '7 五專'}, (values or {}).get('ddlEdu'))
            + self.select('ddlDept', {'-1': '請選擇'} | ({'563': '五專資訊管理科'} if target else {}), (values or {}).get('ddlDept'))
        )
        if form.url == client.SEARCH_URL and target == '':
            row = course_row('五專資管三年甲班', '50630A', '15', '5063', '導論', '1234 王小明', '102/A4708 電708', '專必')
            return fields + course_page(row.replace("'115','1'", f"'115','{self.course_term}'"))
        if form.url == client.CLASS_URL:
            fields += self.select('ddlClass', {'-1': '請選擇', '50630A': '五專資管三年甲班'}, None)
            if target == '':
                return fields + grid_page({'第二節': {1: grid_entry('15', '導論', '王小明', '電708')}})
        return fields

    @staticmethod
    def select(name, options, selected):
        return f'<select name="{name}">' + ''.join(
            f'<option {"selected=" + chr(34) + "selected" + chr(34) + " " if value == selected else ""}value="{value}">{text}</option>'
            for value, text in options.items()
        ) + '</select>'

    def fetch(self, term):
        with patch.object(client.SchoolForm, '_request', autospec=True, side_effect=self):
            return client.fetch_term(term)


class ClientTests(SimpleTestCase):
    def test_returns_courses_and_class_grids(self):
        courses, grids = FakeSchool().fetch('115-1')
        self.assertEqual([course.name for course in courses], ['導論'])
        self.assertEqual(grids, {'五專資管三年甲班': {('15', 1, 2, '王小明')}})
        self.assertEqual(len(verify_against_grid(courses, grids)), 1)

    def test_term_is_submitted_before_searching(self):
        school = FakeSchool(course_term='2')
        with self.assertRaises(PageFormatError):  # 班級課表仍是第 1 學期
            school.fetch('115-2')
        searches = [steps for steps in school.steps.values() if steps[-1] and 'btnSearch' in steps[-1]]
        self.assertEqual(len(searches), 1)
        first, *steps = searches[0]
        self.assertIsNone(first)
        self.assertEqual([step.get('__EVENTTARGET', '') for step in steps], ['txtTerm', 'ddlEdu', 'ddlDept', ''])
        self.assertEqual({step['txtTerm'] for step in steps}, {'2'})
        # 每一步都要帶上一頁的隱藏欄位
        self.assertEqual([step['__VIEWSTATE'] for step in steps], ['state1', 'state2', 'state3', 'state4'])
        self.assertEqual((steps[-1]['ddlDept'], steps[-1]['ddlClass']), ('563', '-1'))

    def test_courses_of_another_term_are_rejected(self):
        with self.assertRaises(PageFormatError):
            FakeSchool(course_term='2').fetch('115-1')


class FetchCommandTests(SimpleTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        patcher = patch('schedule.management.commands.fetch_timetable.DATA_DIR', self.directory)
        patcher.start()
        self.addCleanup(patcher.stop)

    def school(self, count):
        courses = [raw(f'課程{number}', str(number), [(1, number)]) for number in range(1, count + 1)]
        grids = {'五專資管三年甲班': {(str(number), 1, number, '王小明') for number in range(1, count + 1)}}
        return courses, grids

    def run_command(self, results, **options):
        output = StringIO()
        with patch('schedule.management.commands.fetch_timetable.fetch_term', side_effect=results):
            call_command('fetch_timetable', stdout=output, **options)
        return output.getvalue()

    def saved_counts(self):
        return {
            path.name: len(json.loads(path.read_text(encoding='utf-8'))['courses'])
            for path in sorted(self.directory.glob('*.json'))
        }

    def test_writes_both_terms_and_prints_changes(self):
        output = self.run_command([self.school(3), self.school(2)])
        self.assertEqual(self.saved_counts(), {'115-1.json': 3, '115-2.json': 2})
        self.assertIn('課程3', output)
        output = self.run_command([self.school(3), self.school(3)])
        self.assertIn('115-1：沒有變動', output)
        self.assertIn('新增 1', output)

    def test_required_course_with_few_students_is_printed(self):
        courses, grids = self.school(4)
        courses = [replace(course, enrolled=50) for course in courses]
        courses[3] = replace(courses[3], enrolled=12)
        output = self.run_command([(courses, grids), self.school(3)])
        self.assertIn('請確認是不是全班必修（README「更新課表」）：資管三甲 課程4：12 人', output)
        self.assertEqual(output.count('請確認'), 1)

    def test_names_the_terminal_cannot_print_do_not_stop_the_update(self):
        courses, grids = self.school(2)
        courses[0] = replace(courses[0], teachers=[('9999', '吳國鳯')])
        grids = {name: {(*entry[:3], '吳國鳯' if entry[0] == '1' else entry[3]) for entry in entries}
                 for name, entries in grids.items()}
        output = TextIOWrapper(BytesIO(), encoding='cp950')
        with patch(
            'schedule.management.commands.fetch_timetable.fetch_term', side_effect=[(courses, grids), self.school(3)],
        ):
            call_command('fetch_timetable', stdout=output)
        self.assertEqual(self.saved_counts(), {'115-1.json': 2, '115-2.json': 3})
        output.seek(0)
        self.assertIn('吳國?', output.read())

    def test_any_failure_keeps_old_files(self):
        self.run_command([self.school(3), self.school(3)])
        courses, grids = self.school(4)
        for second in (TimeoutError('timed out'), PageFormatError('改版'), (courses, {'五專資管三年甲班': set()})):
            with self.subTest(second=str(second)[:20]), self.assertRaises(CommandError):
                self.run_command([self.school(4), second])
            self.assertEqual(self.saved_counts(), {'115-1.json': 3, '115-2.json': 3})

    def test_large_drop_needs_force(self):
        self.run_command([self.school(10), self.school(10)])
        with self.assertRaisesMessage(CommandError, '--force'):
            self.run_command([self.school(7), self.school(10)])
        self.assertEqual(self.saved_counts()['115-1.json'], 10)
        self.run_command([self.school(7), self.school(10)], force=True)
        self.assertEqual(self.saved_counts()['115-1.json'], 7)
