"""查詢北商不用登入的公開頁面（ASP.NET 表單，要帶著隱藏欄位逐步送出）。"""
import html
import re
import time
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
from http.cookiejar import CookieJar
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, build_opener

from .dataset import FIVE_YEAR
from .parse import PageFormatError, parse_class_grid, parse_courses

SEARCH_URL = 'https://ntcbadm.ntub.edu.tw/pub/TchSchedule_Search.aspx'
CLASS_URL = 'https://ntcbadm.ntub.edu.tw/pub/cur_class.aspx'
CONNECTIONS = 4
DELAY_SECONDS = 0.4
TIMEOUT_SECONDS = 40
ATTEMPTS = 3
NOTHING = ('-1', '')


class SchoolForm:
    """一個查詢頁的連線；submit 會帶上目前頁面的所有欄位。"""

    def __init__(self, url):
        self.url = url
        self._opener = build_opener(HTTPCookieProcessor(CookieJar()))
        self._opener.addheaders = [('User-Agent', 'Mozilla/5.0')]
        self.page = self._request(None)

    def _request(self, values):
        body = urlencode(values).encode() if values is not None else None
        for attempt in range(1, ATTEMPTS + 1):
            time.sleep(DELAY_SECONDS * attempt)
            try:
                with self._opener.open(self.url, body, timeout=TIMEOUT_SECONDS) as response:
                    return response.read().decode('utf-8', 'replace')
            except (OSError, HTTPException):
                if attempt == ATTEMPTS:
                    raise

    def _fields(self):
        fields = {}
        for tag in re.findall(r'<input[^>]*>', self.page):
            attributes = {
                name.lower(): html.unescape(value) for name, value in re.findall(r'([\w:]+)="([^"]*)"', tag)
            }
            if attributes.get('name') and attributes.get('type', 'text').lower() in ('hidden', 'text'):
                fields[attributes['name']] = attributes.get('value', '')
        for name, options in re.findall(r'<select name="([^"]+)"[^>]*>(.*?)</select>', self.page, re.S):
            selected = (
                re.search(r'<option selected="selected" value="([^"]*)"', options)
                or re.search(r'<option value="([^"]*)"', options)
            )
            if selected:
                fields[name] = selected[1]
        return fields

    def submit(self, target='', **values):
        self.page = self._request({**self._fields(), **values, '__EVENTTARGET': target, '__EVENTARGUMENT': ''})
        return self

    def options(self, name):
        select = re.search(rf'<select name="{name}"[^>]*>(.*?)</select>', self.page, re.S)
        if not select:
            raise PageFormatError(f'{self.url} 沒有「{name}」選單')
        return [
            (value, html.unescape(text).strip())
            for value, text in re.findall(r'<option[^>]*value="([^"]*)"[^>]*>([^<]*)', select[1])
            if value not in NOTHING
        ]


def _check_term(page, term):
    """頁面上每門課的連結都帶有學年和學期，避免把別的學期當成這學期。"""
    found = {f'{year}-{number}' for year, number in re.findall(r"ConnectCos_Short\('(\d+)','(\d)'", page)}
    if found - {term}:
        raise PageFormatError(f'查詢 {term} 卻得到 {"、".join(sorted(found))} 的課程')


def _open_search(term, edu=None):
    year, number = term.split('-')
    form = SchoolForm(SEARCH_URL).submit('txtTerm', txtYear=year, txtTerm=number)
    return form.submit('ddlEdu', ddlEdu=edu) if edu else form


def _department_courses(term, edu, department):
    form = _open_search(term, edu).submit('ddlDept', ddlDept=department)
    form.submit(ddlClass='-1', btnSearch='查詢')
    _check_term(form.page, term)
    return parse_courses(form.page, edu)


def _open_classes(term):
    year, number = term.split('-')
    return SchoolForm(CLASS_URL).submit('ddlEdu', txtYear=year, txtTerm=number, ddlEdu=FIVE_YEAR)


def _department_grids(term, department):
    form = _open_classes(term).submit('ddlDept', ddlDept=department)
    grids = {}
    for class_code, class_name in form.options('ddlClass'):
        form.submit(ddlClass=class_code, doQuery='Y', ToExcel='')
        _check_term(form.page, term)
        shown_name, entries = parse_class_grid(form.page)
        if shown_name != class_name:
            raise PageFormatError(f'查詢「{class_name}」卻得到「{shown_name}」的課表')
        grids[class_name] = entries
    return grids


def fetch_term(term):
    """回傳（全校課程, {五專班級全名: 班級課表}）；任何一頁失敗就丟出例外。"""
    with ThreadPoolExecutor(CONNECTIONS) as pool:
        programs = [value for value, _ in _open_search(term).options('ddlEdu')]
        departments = pool.map(lambda edu: [
            (edu, value) for value, _ in _open_search(term, edu).options('ddlDept')
        ], programs)
        searches = [
            pool.submit(_department_courses, term, edu, value)
            for group in list(departments) for edu, value in group
        ]
        class_pages = [
            pool.submit(_department_grids, term, value) for value, _ in _open_classes(term).options('ddlDept')
        ]
        try:
            courses = [course for search in searches for course in search.result()]
            grids = {name: grid for page in class_pages for name, grid in page.result().items()}
        except BaseException:
            pool.shutdown(wait=False, cancel_futures=True)
            raise
    return courses, grids
