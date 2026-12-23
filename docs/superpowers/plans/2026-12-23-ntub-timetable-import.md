# 北商五專課表匯入 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 正式站改用北商五專 115-1、115-2 的真實課表，可切換學期，教師課表包含其他學制的課。

**Architecture:** 本機指令 `fetch_timetable` 從學校公開頁產生兩個 JSON 資料檔並提交到 Git；部署時 `import_timetable` 依「學期、班級、開課序號、開課代碼」同步到資料庫。課表格子的計算從 `views.py` 移到 `grid.py`，支援一格多門課。

**Tech Stack:** Django 6.1、Python 標準函式庫（urllib、json）、原生 JavaScript；不新增套件。

**Spec:** [2026-12-23-ntub-timetable-import-design.md](../specs/2026-12-23-ntub-timetable-import-design.md)

## Global Constraints

- 在 `feature/ntub-timetable` 分支的 worktree 工作；不碰主目錄（有人在那裡改別的功能）。
- 不新增套件；抓取只用標準函式庫，最多 4 個連線、每次請求間隔至少 0.4 秒。
- 不讀 `.env`；測試與預覽用暫存資料夾的 venv 和資料庫。
- 介面文字用繁體中文（台灣用語），沿用現有顏色與元件。
- 資料檔不放教師代碼、學生人數。
- 學期代號 `115-1`（2026-08-01 起）、`115-2`（2027-02-01 起）。
- 提交訊息用「新增 - …」「修改 - …」；每項工作完成後只在本機提交，推送、開 PR、合併前再問使用者。
- 測試指令：`python manage.py test <標籤>`；整套測試分組平行執行。

## Review Focus

- 學校頁面回傳錯誤頁或格式改變：抓取要停止，舊資料檔不能被覆蓋（工作 3）。
- 部署中途匯入失敗：資料庫要維持匯入前的樣子（工作 4）。
- 使用者在 115-2 儲存選課：115-1 的加選不能消失（工作 7）。
- 學校刪掉一門學生已加選的課：頁面不能出錯，其他加選要留著（工作 4）。
- 一格有 7 門課（體育興趣四甲）：格子要撐高，文字不能被切掉或重疊（工作 8）。

## 檔案

| 檔案 | 責任 |
|---|---|
| `schedule/models.py`、`schedule/migrations/0005`–`0007` | 資料模型與舊資料轉換 |
| `schedule/ntub/client.py`（新） | 學校網站的表單查詢 |
| `schedule/ntub/parse.py`（新） | HTML → 原始課程列，不連網、不碰資料庫 |
| `schedule/ntub/dataset.py`（新） | 原始列 → 資料檔內容、檢查、差異比較 |
| `schedule/timetable_import.py`（新） | 資料檔 → 資料庫 |
| `schedule/management/commands/fetch_timetable.py`、`import_timetable.py`（新） | 指令 |
| `schedule/data/115-1.json`、`115-2.json`（新） | 課表資料 |
| `schedule/grid.py`（新） | 節次列與課表格子，從 `views.py` 移出 |
| `schedule/views.py`、`forms.py`、`admin.py`、範本、`main.css`、`my_timetable.js` | 畫面 |
| `schedule/test_ntub.py`、`test_import.py`、`test_terms.py`（新），`tests.py`（改） | 測試 |

---

### Task 1: 資料模型與舊資料轉換

**Files:** Modify `schedule/models.py`、`admin.py`、`forms.py`、`views.py`、`tests.py`、`seed_demo_data.py`；Create `schedule/migrations/0005_terms_and_course_details.py`、`0006_convert_existing_data.py`、`0007_remove_old_fields.py`；Test `schedule/test_import.py`

**Interfaces — Produces:**
- `Term(year: int, number: int, starts_on: date, data_hash: str = '')`；`Term.code -> '115-1'`；`str(term) -> '115 學年度第 1 學期'`；`Term.objects.current(today: date | None = None) -> Term | None`；`Term.objects.from_code(code: str) -> Term`（找不到丟 `Term.DoesNotExist`）；預設依 `starts_on` 排序
- `ClassGroup.Kind.{REGULAR,ELECTIVE,EXTERNAL}`，欄位 `kind`（預設 `regular`）、`sort_order: int = 0`；排序 `['sort_order', 'name']`
- `Period.Division.{DAY,NIGHT}`，欄位 `division`（預設 `day`）、`number: int`、`start_time`／`end_time` 可為 `None`；排序 `['division', 'number']`
- `Course.term`、`serial: str = ''`、`code: str = ''`、`category: str = ''`、`choice_group: str = ''`、`teachers`（多對多，`related_name='courses'`）；`Course.teacher_names -> str`（「、」相連，沒有教師時為 `待聘`）
- `Slot(course, weekday, period, room)`；`CourseOverride(user, course)`

- [ ] **Step 1: 寫遷移測試**（`TransactionTestCase` + `MigrationExecutor`，從 `0004` 建舊資料再升到 `0007`）

```python
# DemoDataMigrationTests
def test_demo_classes_are_removed_but_real_ones_stay(self):
    # 舊資料：6 個示範班級、資管三甲（11 門）、手動建立的「美術一甲／素描」，兩位學生綁資管三甲
    self.assertEqual(set(names(ClassGroup)), {'企管一甲', '企管二甲', '資管三甲', '美術一甲'})
    self.assertEqual(list(names(Course)), ['素描'])
    self.assertEqual(Profile.objects.filter(class_group__name='資管三甲').count(), 2)

def test_manual_course_keeps_teacher_and_gets_current_term(self):
    self.assertEqual([t.name for t in course.teachers.all()], ['林老師'])
    self.assertEqual((course.term.year, course.term.number, course.serial), (115, 1, ''))

def test_demo_class_and_teacher_with_a_user_are_kept(self):
    # 一位學生綁「電機一甲」、一位老師綁「王志明」
    self.assertTrue(ClassGroup.objects.filter(name='電機一甲').exists())
    self.assertTrue(Teacher.objects.filter(name='王志明').exists())

def test_period_code_becomes_number(self):
    self.assertEqual(list(Period.objects.values_list('division', 'number')), [('day', n) for n in range(1, 10)])

def test_manual_course_in_replaced_class_becomes_elective(self):
    # 有人在「資管三甲」另外加過「讀書會」
    self.assertFalse(Course.objects.get(name='讀書會').is_required)

def test_drop_overrides_disappear_and_add_overrides_stay(self): ...  # 只剩 add 那一筆
```

- [ ] **Step 2: 執行，確認失敗** — `python manage.py test schedule.test_import.DemoDataMigrationTests`，預期找不到 `0007`
- [ ] **Step 3: 改模型並寫三個遷移檔**
  - `0005` 只加東西：上列新欄位、`Term`、`Course.teacher` 改為可空白且 `related_name='+'`。
  - `0006` 只轉資料：建立兩個學期；`number=int(code)`（不是數字的接在最大值之後）；刪除 `seed_demo_data` 目前 `COURSES` 的 30 門課與 `CLASS_SCHEDULES['資管三甲']` 的 11 門課（比對班名和課名）；其餘課程設為 115-1 並把 `teacher` 加入 `teachers`，其中屬於資管三甲、企管一甲、企管二甲的改成 `is_required=False`；沒有課也沒人綁定時，刪除資工一甲、資工二甲、電機一甲、電機二甲、`TEACHERS`、`ROOMS` 和資管三甲原本的教師、教室；刪除 `action='drop'` 的紀錄。名單直接寫在遷移檔裡。反向操作用 `noop`。
  - `0007` 移除舊限制與欄位（`Slot.class_group`、`Slot.teacher`、`Course.teacher`、`Period.code`、`CourseOverride.action`），`Course.term` 改為必填，加上新的唯一限制：`period_unique_division_number`、`course_unique_term_class_serial`（條件 `serial != ''`）、`slot_unique_course_time`、`term_unique_year_number`。
- [ ] **Step 4: 讓現有程式改用新欄位，行為先不變**
  - `views.py`：查詢改為 `course__class_group`、`course__teachers`；預設選取改成「必修」；移除退選。
  - `admin.py`：註冊 `Term`；課程可依學期、班級類型、必修篩選，教師與班級用 `autocomplete_fields`；課程頁的說明文字：「有開課序號的課來自學校資料，手動修改會在下次課表更新時被蓋掉。」
  - `forms.py`：學生只列 `kind='regular'` 的班級。
  - `tests.py`：`Period(code='1')` 改 `number=1`；`Course` 建立時帶 `term`，教師用 `teachers.add`；`SlotConstraintTests` 三個「不能重複」改成「可以並存」，另加同一門課同時段不能重複。
- [ ] **Step 5: 執行整套測試**，預期全部通過；`python manage.py makemigrations --check --dry-run` 預期 `No changes detected`
- [ ] **Step 6: 提交** — `修改 - 課表資料加入學期、班級類型與多位教師`

### Task 2: 解析學校頁面並整理成資料檔內容

**Files:** Create `schedule/ntub/__init__.py`、`parse.py`、`dataset.py`；Test `schedule/test_ntub.py`

**Interfaces — Produces:**
- `parse.RawCourse`（dataclass：`edu, class_name, serial, code, name, teachers: list[tuple[str, str]]`〔代碼、姓名〕`, slots: list[tuple[int, int]], room, category`）
- `parse.parse_courses(html: str, edu: str) -> list[RawCourse]`；`parse.parse_class_grid(html: str) -> set[tuple[str, int, int, str]]`（序號、星期、節次、教師）；頁面沒有預期表格時丟 `parse.PageFormatError`
- `dataset.build(term: str, raw: list[RawCourse], five_teachers: dict[str, str]) -> dict`
- `dataset.verify_against_grid(raw, grids: dict[str, set]) -> list[RawCourse]`（補回「?」姓名；時段不符或補不回來丟 `dataset.DataError`）
- `dataset.check(data: dict) -> None`、`dataset.dumps(data: dict) -> str`、`dataset.diff(old: dict | None, new: dict) -> Diff`（`added`、`removed`、`changed` 都是課程描述字串清單）
- `dataset.base_name(name: str) -> tuple[str, str]`：`'英文寫作(一)(上)(A組)' -> ('英文寫作(一)(上)', 'A組')`

- [ ] **Step 1: 寫測試**（用真實頁面結構、虛構姓名的小段 HTML）

```python
def test_base_name_strips_group_marker(self):
    self.assertEqual(base_name('專題製作(A組)'), ('專題製作', 'A組'))
    self.assertEqual(base_name('專題(I 組)'), ('專題', 'I組'))
    self.assertEqual(base_name('體育三(上)'), ('體育三(上)', ''))

def test_class_names_are_shortened(self):
    # short_class_name(name) -> (name, kind)
    for source, expected in {
        '五專資管三年甲班': ('資管三甲', 'regular'),
        '五專體育興趣四年乙班': ('體育興趣四乙', 'elective'),
        '五專通識本土語文': ('通識本土語文', 'elective'),
        '四技資管二年甲班': ('四技資管二年甲班', 'external'),
    }.items(): self.assertEqual(short_class_name(source), expected)

def test_course_without_time_is_skipped(self): ...
def test_waiting_teacher_means_no_teacher(self): ...        # '0787 待聘d' -> []
def test_external_course_needs_a_five_year_teacher(self): ...  # 沒有五專教師的四技課不納入，其他人的姓名不出現
def test_night_programs_use_night_periods(self): ...        # edu 'E','G','O','R','S' -> 'night'；'1','4','7' -> 'day'
def test_required_follows_category(self): ...               # 一般、必選為真；專選、選修為假
def test_same_name_sections_share_a_choice_group(self): ... # 有無「(A組)」都算，且只有一門時為空白
def test_overlapping_required_courses_share_a_choice_group(self):
    self.assertEqual(groups, {'法語寫作與翻譯／西語寫作與翻譯'})
def test_missing_character_is_restored_from_class_page(self): ...  # '吳國?' -> '吳國鳯'
def test_time_mismatch_with_class_page_is_an_error(self): ...
def test_two_teachers_with_same_name_is_an_error(self): ...
def test_output_is_stable(self): ...                        # 輸入順序打亂，dumps 結果相同
def test_error_page_raises(self): ...                       # PageFormatError
```

- [ ] **Step 2: 執行，確認失敗** — `python manage.py test schedule.test_ntub`
- [ ] **Step 3: 實作上列函式**；JSON 結構與整理規則照 spec 的「資料檔」一節，`dumps` 用 `ensure_ascii=False`，每門課一行，方便看差異
- [ ] **Step 4: 執行，確認通過**
- [ ] **Step 5: 提交** — `新增 - 解析北商公開課表並整理成資料檔`

### Task 3: `fetch_timetable` 指令與實際資料

**Files:** Create `schedule/ntub/client.py`、`schedule/management/commands/fetch_timetable.py`、`schedule/data/115-1.json`、`115-2.json`；Test `schedule/test_ntub.py`

**Interfaces:**
- Consumes: Task 2 全部
- Produces: `client.fetch_term(term: str) -> tuple[list[RawCourse], dict[str, set]]`；指令參數 `--force`；`schedule/data/<term>.json`

- [ ] **Step 1: 寫測試**（以 `patch` 取代 `client.fetch_term`，輸出到暫存資料夾）

```python
def test_writes_both_terms_and_prints_changes(self): ...
def test_network_error_keeps_old_files(self): ...           # 第二個學期失敗，兩個檔案都不變
def test_large_drop_needs_force(self): ...                  # 10 門剩 7 門 -> CommandError；--force 可寫入
def test_client_sends_term_postback_before_searching(self): ...  # 假的 opener：先 txtTerm，再 ddlEdu、ddlDept、查詢
```

- [ ] **Step 2: 執行，確認失敗**
- [ ] **Step 3: 實作**；兩個學期都成功才一起寫檔
- [ ] **Step 4: 執行，確認通過**
- [ ] **Step 5: 實際抓一次**，預期約 115-1：1,266 門、115-2：1,155 門（學校可能已有異動，差異要能說明）；人工核對資管三甲、外語三甲、企管五甲各一天
- [ ] **Step 6: 提交** — `新增 - 抓取課表指令與 115 學年度五專課表`

### Task 4: `import_timetable` 指令

**Files:** Create `schedule/timetable_import.py`、`schedule/management/commands/import_timetable.py`；Modify `seed_demo_data.py`、`vercel.json`、`tests.py`（`SeedCommandTests`）；Test `schedule/test_import.py`

**Interfaces:**
- Consumes: Task 1 模型、`dataset.check`
- Produces: `load_files(directory: Path = DATA_DIR) -> list[dict]`；`import_term(data: dict) -> ImportResult(created, updated, removed, removed_choices, skipped)`；`import_all() -> list[ImportResult]`；`PERIODS`（spec「節次」表，日間第 10 節為 `(None, None)`）

- [ ] **Step 1: 寫測試**

```python
def test_import_creates_courses_periods_and_classes(self): ...
def test_running_twice_changes_nothing(self): ...           # 課程、時段數量與主鍵都相同，第二次 skipped
def test_changed_course_keeps_its_id_and_student_choice(self): ...
def test_reused_serial_is_a_different_course(self): ...     # 序號相同、開課代碼不同：新主鍵，舊的加選消失
def test_removed_course_disappears_with_its_choices_only(self): ...  # 另一筆加選仍在，removed_choices == 1
def test_manual_course_is_untouched(self): ...              # serial=''
def test_other_term_is_untouched(self): ...
def test_existing_class_keeps_its_students(self): ...       # 資管三甲主鍵不變
def test_failure_leaves_database_unchanged(self): ...       # 第二個學期資料壞掉，第一個學期也沒寫入
def test_check_option_does_not_touch_database(self): ...    # assertNumQueries(0)
def test_shipped_data_files_are_valid_and_importable(self): ...  # 真的匯入 schedule/data，五專一般班級 35 班
```

- [ ] **Step 2: 執行，確認失敗**
- [ ] **Step 3: 實作**：全部學期在同一個 `transaction.atomic()`；課程與時段用 `bulk_create`／`bulk_update`，只改有變的課；先移除、再新增，避免序號重用時撞到唯一限制
- [ ] **Step 4: `seed_demo_data` 改為呼叫 `import_all()` 並建立本機管理員**；刪掉假課表常數
- [ ] **Step 5: `vercel.json`** 的 `buildCommand`：`if [ "$VERCEL_ENV" = "production" ]; then python manage.py import_timetable --check && python manage.py migrate --noinput && python manage.py import_timetable; fi`
- [ ] **Step 6: 執行整套測試，確認通過**
- [ ] **Step 7: 提交** — `新增 - 部署時匯入課表`

### Task 5: 一格多門課與進修部節次

**Files:** Create `schedule/grid.py`；Modify `views.py`、`tests.py`（`PeriodRowsTests`、`BuildGridTests`、`TextLayoutTests` 改從 `grid` 匯入）、`_grid.html`

**Interfaces — Produces:**
- `period_rows(periods: list[Period], now: time | None = None) -> list[dict]`（沒有時間的節次不算休息、不會是「現在」）
- `visible_periods(periods, slots, division) -> list[Period]`
- `build_grid(slots, periods, kind: 'class' | 'teacher', today: int, now: time | None) -> dict`；格子為 `{'entries': [{'name', 'lines': list[str], 'room'}], 'fill', 'rowspan', 'vertical'}`，空格與 `skip` 不變；另含 `lesson_count`、`course_count`

- [ ] **Step 1: 寫測試**

```python
def test_sections_share_one_entry(self):
    self.assertEqual(cell['entries'], [{'name': '英文寫作', 'lines': ['A組 王志明・A101', 'B組 李雅婷・A102'], 'room': ''}])
def test_sections_in_same_room_show_room_once(self): ...    # lines ['A組 王志明', 'B組 李雅婷'], room 'A101'
def test_different_courses_are_listed_separately(self): ...  # 2 個 entries
def test_teacher_combined_classes_become_one_entry(self): ... # lines ['資工一甲、資工二甲']
def test_rows_merge_only_when_all_courses_match(self): ...
def test_combined_lesson_counts_once(self): ...             # lesson_count == 1
def test_course_without_teacher_shows_waiting(self): ...    # '待聘'
def test_day_always_shows_nine_periods_then_up_to_last_used(self): ...
def test_night_shows_only_used_range(self): ...
def test_period_without_time_shows_number_only(self): ...
```

- [ ] **Step 2: 執行，確認失敗**　**Step 3: 實作並更新 `_grid.html`（表格與手機每日清單都要）**　**Step 4: 執行，確認通過**
- [ ] **Step 5: 提交** — `修改 - 課表同一格可以顯示多門課`

### Task 6: 班級與教師頁的學期切換

**Files:** Modify `views.py`、`timetable.html`、`main.css`；Create `schedule/templates/schedule/_term_switch.html`；Test `schedule/test_terms.py`

**Interfaces — Produces:** `views.selected_term(request) -> Term | None`（`?term=` 不存在時 404）；範本變數 `terms`、`term`、`current_term`、`term_query`（非目前學期時為 `?term=115-2`，否則空字串）

- [ ] **Step 1: 寫測試**

```python
def test_default_term_follows_the_date(self): ...           # 2027-01-31 -> 115-1；2027-02-01 -> 115-2
def test_term_parameter_switches_courses(self): ...
def test_unknown_term_returns_404(self): ...                # '999-9'、'abc'
def test_picker_links_keep_the_term(self): ...
def test_switch_is_hidden_with_one_term(self): ...
def test_class_list_hides_external_and_empty_classes(self): ...  # 直接開其他學制班級的網址 -> 404
def test_teacher_list_shows_teachers_with_courses_or_approved_self_added(self): ...
def test_teacher_page_has_separate_night_table(self): ...
def test_bound_teacher_without_courses_can_open_own_page(self): ...
```

- [ ] **Step 2: 執行，確認失敗**　**Step 3: 實作**　**Step 4: 執行，確認通過**
- [ ] **Step 5: 提交** — `新增 - 課表可切換學期，教師課表含進修部`

### Task 7: 我的課表分學期，並由學生選組別

**Files:** Modify `views.py`、`my_timetable.html`、`my_timetable.js`、`README.md`；Test `schedule/test_terms.py`、`tests.py`

**Interfaces — Produces:** `views.student_courses(user, profile, term) -> StudentCourses(required_ids: set[int], selected_ids: set[int], missing_groups: list[str])`；頁面資料的課程多 `choiceGroup: str`，`data.termCode`；儲存時送 `term`

- [ ] **Step 1: 寫測試**

```python
def test_only_ungrouped_required_courses_are_added(self): ...   # 選修、分組必修不在 selectedIds
def test_missing_groups_are_listed_until_one_is_chosen(self): ...
def test_saving_one_term_keeps_the_other(self): ...
def test_cannot_save_course_from_other_term_or_external_class(self): ...  # 400
def test_two_sections_of_a_group_at_same_time_conflict(self): ...         # 409
def test_course_data_excludes_external_classes(self): ...
def test_teacher_profile_redirect_keeps_working(self): ...
```

- [ ] **Step 2: 執行，確認失敗**
- [ ] **Step 3: 實作**；提示文字「還有 N 門分組必修沒有選：…。請按「編輯課表」選自己的組別。」；標記文字「必修分組，請選一組」；沒有時間的節次只顯示節次
- [ ] **Step 4: 執行，確認通過**；`node --check schedule/static/schedule/js/my_timetable.js`
- [ ] **Step 5: 更新 README**：示範資料、我的課表與加退選、部署三節，新增「更新課表」一節（`fetch_timetable` → 看差異 → 提交 → 部署）
- [ ] **Step 6: 提交** — `修改 - 我的課表分學期，分組必修由學生選擇`

### Task 8: 完整驗證

- [ ] **Step 1: 整套測試、`check`、`makemigrations --check`**，預期全部通過
- [ ] **Step 2: 瀏覽器檢查**（電腦、768px、375px；深色與淺色）：資管三甲、外語三甲、體育興趣四甲、通識本土語文、一位有合班的老師、一位有進修部課的老師、我的課表選組別與切換學期。文字不能切掉、重疊，頁面不能左右溢出
- [ ] **Step 3: 和學校逐格比對**：匯入後的資料庫對照 35 班 × 2 學期的「班級課表」，再抽 10 位老師對照「教師課表」日間與進修部，預期差異為 0
- [ ] **Step 4: PostgreSQL 演練**：在暫存資料夾用官方免安裝版 PostgreSQL 建立舊版資料（含 2 位資管三甲學生），依部署指令順序執行，確認學生仍綁定、頁面 200、再匯入一次沒有變化、匯入時間可接受
- [ ] **Step 5: 獨立審查**整個分支並修正問題
- [ ] **Step 6: 回報結果，詢問是否上線**

### Task 9: 上線（使用者同意後）

- [ ] **Step 1:** 推送、開 PR、記下時間點、合併
- [ ] **Step 2:** 等部署完成，確認建置紀錄的匯入筆數
- [ ] **Step 3:** 正式站檢查：訪客的班級與教師頁、兩個學期、使用者帳號的「我的課表」與「資料管理」；唯讀查詢確認資管三甲仍有 2 位學生
- [ ] **Step 4:** 若異常：Neon 還原到記下的時間點，Vercel 退回前一版，再回報
