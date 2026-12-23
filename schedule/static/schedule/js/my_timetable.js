(function () {
  const STORAGE_KEY = 'schedule.my.courses';
  const FILL_COUNT = 4;
  const TILE_GAP = 8;
  const TILE_PADDING = 28;
  const CHAR_HEIGHT = 22;
  const SMALL_CHAR_HEIGHT = 16;
  const FULL = { tileHeight: 100, compact: false };
  const COMPACT = { tileHeight: 64, compact: true };
  const DAY_PERIODS = 9;

  const data = JSON.parse(document.getElementById('timetable-data').textContent);
  const courseById = new Map(data.courses.map((course) => [course.id, course]));
  const periodById = new Map(data.periods.map((period) => [period.id, period]));
  const periodOrder = new Map(data.periods.map((period, index) => [period.id, index]));
  const dayLabel = new Map(data.weekdays.map((day) => [day.number, day.label]));

  const $ = (id) => document.getElementById(id);
  const main = {
    summary: $('my-summary'),
    missing: $('my-missing'),
    conflicts: $('my-conflicts'),
    saveMessage: $('my-save-message'),
    empty: $('my-empty'),
    grid: $('my-grid'),
  };
  const editor = {
    dialog: $('editor'),
    form: $('editor-form'),
    openButton: $('editor-open'),
    classSelect: $('my-class'),
    courseSearch: $('course-search'),
    courseList: $('my-courses'),
    courseEmpty: $('my-courses-empty'),
    courseCount: $('my-courses-count'),
    draftList: $('draft-list'),
    draftEmpty: $('draft-empty'),
    draftCount: $('draft-count'),
    clearButton: $('draft-clear'),
    conflicts: $('draft-conflicts'),
    error: $('editor-error'),
    previewEmpty: $('preview-empty'),
    previewGrid: $('preview-grid'),
    diff: $('draft-diff'),
    saveButton: $('editor-save'),
    cancelButton: $('editor-cancel'),
    tabs: ['pick', 'selected', 'preview'].map((name) => ({
      name,
      tab: $(`tab-${name}`),
      panel: $(`panel-${name}`),
    })),
  };

  const serverSelected = new Set(data.selectedIds);
  const legacySelected = load();
  let selected = new Set([...serverSelected, ...legacySelected]);
  let draft = new Set();
  let missingGroups = data.missingGroups;
  let activeTab = 'pick';
  let saving = false;
  const courseRefs = new Map();
  const wide = window.matchMedia('(min-width: 900px)');

  function load() {
    try {
      const saved = JSON.parse(localStorage.getItem(STORAGE_KEY) || '[]');
      return new Set(saved.filter((id) => courseById.has(id)));
    } catch (error) {
      return new Set();
    }
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function slotText(course) {
    return course.slots
      .slice()
      .sort((a, b) => a.day - b.day || periodOrder.get(a.period) - periodOrder.get(b.period))
      .map((slot) => `${dayLabel.get(slot.day)} 第${periodById.get(slot.period).number}節`)
      .join('、') || '未排時段';
  }

  function buildCells(ids) {
    const cells = new Map();
    ids.forEach((id) => {
      const course = courseById.get(id);
      course.slots.forEach((slot) => {
        const key = `${slot.day}-${slot.period}`;
        if (!cells.has(key)) cells.set(key, []);
        cells.get(key).push({ course, slot });
      });
    });
    return cells;
  }

  function findClashes(cells) {
    return Array.from(cells.entries())
      .filter(([, entries]) => entries.length > 1)
      .map(([key, entries]) => {
        const [day, period] = key.split('-').map(Number);
        return `${dayLabel.get(day)} 第${periodById.get(period).number}節:${entries.map((entry) => entry.course.name).join('、')}`;
      });
  }

  /* 固定顯示第 1–9 節，更晚的節次有課才顯示 */
  function visiblePeriods(cells) {
    const last = Array.from(cells.keys()).reduce(
      (max, key) => Math.max(max, periodById.get(Number(key.split('-')[1])).number),
      DAY_PERIODS,
    );
    return data.periods.filter((period) => period.number <= last);
  }

  function textLength(text, unit) {
    return Array.from(text).reduce((sum, char) => sum + unit * (char.charCodeAt(0) < 128 ? 0.55 : 1), 0);
  }

  function fitsVertically(name, smallTexts, span, tileHeight) {
    if (span < 2) return false;
    const height = span * tileHeight + (span - 1) * TILE_GAP - TILE_PADDING;
    return textLength(name, CHAR_HEIGHT) <= height && smallTexts.every((text) => text.length * SMALL_CHAR_HEIGHT <= height);
  }

  function renderGrid(host, cells, options) {
    const periods = visiblePeriods(cells);
    const now = new Date();
    const today = now.getDay() === 0 ? 7 : now.getDay();
    const clock = `${String(now.getHours()).padStart(2, '0')}:${String(now.getMinutes()).padStart(2, '0')}`;

    const board = el('div', 'board');
    const wrap = el('div', 'sheet');
    wrap.setAttribute('role', 'region');
    wrap.setAttribute('aria-label', options.compact ? '課表預覽' : '我的課表');
    wrap.tabIndex = 0;
    board.append(el('p', 'sheet-hint', '左右滑動查看完整課表'));
    const table = el('table', options.compact ? 'grid grid--compact' : 'grid');

    const thead = el('thead');
    const head = el('tr');
    const corner = Object.assign(el('th', 'grid__corner'), { scope: 'col' });
    corner.append(el('span', 'sr-only', '節次'));
    head.append(corner);
    data.weekdays.forEach((day) => {
      const classes = ['tile'];
      if (day.number > 5) classes.push('is-weekend');
      if (day.number === today) classes.push('is-today');
      const th = Object.assign(el('th', classes.join(' '), day.label), { scope: 'col' });
      if (day.number === today) th.append(el('small', '', '今天'));
      head.append(th);
    });
    thead.append(head);
    table.append(thead);

    const body = el('tbody');
    const skipped = new Set();
    const entriesAt = (day, index) => (periods[index] ? cells.get(`${day}-${periods[index].id}`) || [] : []);

    periods.forEach((period, index) => {
      if (period.breakLabel) {
        const gap = el('tr', 'grid__break');
        gap.append(Object.assign(el('th', '', period.breakLabel), { scope: 'row' }));
        const note = el('td');
        note.append(el('span', '', period.breakTime));
        note.colSpan = data.weekdays.length;
        gap.append(note);
        body.append(gap);
      }
      const row = el('tr');
      const isNow = data.isCurrentTerm && period.start && period.start <= clock && clock <= period.end;
      const header = Object.assign(el('th', `tile grid__period${isNow ? ' is-now' : ''}`), { scope: 'row' });
      header.append(el('b', '', period.number));
      if (period.start) {
        const time = el('small');
        time.append(period.start, document.createElement('br'), period.end);
        header.append(time);
      }
      if (isNow) header.append(el('em', '', '現在'));
      row.append(header);

      data.weekdays.forEach((day) => {
        if (skipped.has(`${day.number}-${index}`)) return;
        const entries = entriesAt(day.number, index);
        const cell = el('td', 'tile');
        if (entries.length === 0) {
          cell.classList.add('tile--empty');
          if (day.number > 5) cell.classList.add('tile--weekend');
          if (day.number === today) cell.classList.add('tile--today');
        } else if (entries.length === 1) {
          const { course, slot } = entries[0];
          let span = 1;
          while (
            !periods[index + span]?.breakLabel &&
            entriesAt(day.number, index + span).length === 1 &&
            entriesAt(day.number, index + span)[0].course.id === course.id &&
            entriesAt(day.number, index + span)[0].slot.room === slot.room
          ) {
            skipped.add(`${day.number}-${index + span}`);
            span += 1;
          }
          if (span > 1) cell.rowSpan = span;
          const detail = `${course.className}・${course.teacher}`;
          cell.classList.add(`fill-${course.id % FILL_COUNT}`);
          if (fitsVertically(course.name, options.compact ? [slot.room] : [detail, slot.room], span, options.tileHeight)) cell.classList.add('is-vertical');
          const inner = el('div', 'tile__body');
          inner.append(el('strong', '', course.name), el('span', 'tile__detail', detail), el('span', '', slot.room));
          cell.append(inner);
        } else {
          cell.classList.add('is-conflict');
          const inner = el('div', 'tile__body');
          inner.append(el('em', 'conflict-flag', '衝突'));
          entries.forEach(({ course }) => inner.append(el('strong', '', course.name)));
          cell.append(inner);
        }
        row.append(cell);
      });
      body.append(row);
    });
    table.append(body);
    wrap.append(table);
    board.append(wrap);
    const agenda = el('div', 'agenda');
    agenda.setAttribute('aria-label', options.compact ? '課表預覽，手機版每日課程' : '我的課表，手機版每日課程');
    data.weekdays.forEach((day) => {
      const section = el('details', `agenda__day${day.number === today ? ' is-today' : ''}`);
      if (day.number === today) section.open = true;
      const heading = el('summary', '', day.label);
      const lessonCount = periods.reduce(
        (count, period) => count + (cells.get(`${day.number}-${period.id}`) || []).length,
        0,
      );
      heading.append(el('span', '', `${day.number === today ? '今天・' : ''}${lessonCount} 節`));
      section.append(heading);
      const content = el('div', 'agenda__content');
      const list = el('ol');
      periods.forEach((period) => {
        const entries = cells.get(`${day.number}-${period.id}`) || [];
        if (!entries.length) return;
        entries.forEach(({ course, slot }) => {
          const item = el('li', `agenda__lesson${entries.length > 1 ? ' is-conflict' : ''}`);
          const time = el('span', 'agenda__time');
          time.append(`第${period.number}節`);
          if (period.start) time.append(el('small', '', `${period.start}–${period.end}`));
          const info = el('span', 'agenda__course');
          info.append(el('strong', '', course.name));
          if (!options.compact) info.append(el('small', '', `${course.className}・${course.teacher}`));
          info.append(el('small', '', slot.room));
          item.append(time, info);
          if (entries.length > 1) item.append(el('small', 'agenda__conflict', '衝堂'));
          list.append(item);
        });
      });
      if (list.childElementCount) content.append(list);
      else content.append(el('p', 'agenda__empty', `${day.number === today ? '今天' : '這天'}沒有課程`));
      section.append(content);
      agenda.append(section);
    });
    board.append(agenda);
    host.replaceChildren(board);
  }

  /* ---------- Main page ---------- */

  function renderMain() {
    const cells = buildCells(selected);
    const clashes = findClashes(cells);
    const hasSelection = selected.size > 0;

    main.summary.textContent = hasSelection ? `已加入 ${selected.size} 門課` : '';
    main.empty.hidden = hasSelection;
    main.grid.hidden = !hasSelection;
    main.missing.hidden = missingGroups.length === 0;
    main.missing.textContent = `還有 ${missingGroups.length} 門分組必修沒有選：${missingGroups.join('、')}。請按「編輯課表」選自己的組別。`;
    main.conflicts.hidden = clashes.length === 0;
    if (clashes.length) main.conflicts.textContent = `目前有 ${clashes.length} 個時段衝突：${clashes.join('；')}。請編輯課表調整後再儲存。`;

    if (hasSelection) renderGrid(main.grid, cells, FULL);
    else main.grid.replaceChildren();
    editor.openButton.textContent = hasSelection ? `編輯課表(${selected.size})` : '編輯課表';
    if (legacySelected.size) {
      main.saveMessage.hidden = false;
      main.saveMessage.textContent = '偵測到此瀏覽器先前儲存的課表；按「編輯課表」並儲存，即可匯入帳號。';
    }
  }

  /* ---------- Editor ---------- */

  function setTab(name, focus) {
    activeTab = name;
    editor.tabs.forEach(({ name: tabName, tab, panel }) => {
      const on = tabName === name;
      tab.setAttribute('aria-selected', String(on));
      tab.tabIndex = on ? 0 : -1;
      panel.hidden = !on && !(wide.matches && tabName === 'preview');
      if (on && focus) tab.focus();
    });
  }

  function syncLayout() {
    editor.tabs[2].tab.hidden = wide.matches;
    editor.tabs[2].panel.setAttribute('role', wide.matches ? 'region' : 'tabpanel');
    editor.tabs[2].panel.setAttribute('aria-labelledby', wide.matches ? 'preview-heading' : 'tab-preview');
    if (wide.matches && activeTab === 'preview') setTab('pick');
    else setTab(activeTab);
  }

  function clashingCourseIds() {
    const taken = new Map();
    draft.forEach((id) => {
      courseById.get(id).slots.forEach((slot) => taken.set(`${slot.day}-${slot.period}`, id));
    });
    return (course) =>
      !draft.has(course.id) && course.slots.some((slot) => taken.has(`${slot.day}-${slot.period}`));
  }

  /* 自己班上要選一組的必修 */
  function isOwnSection(course) {
    return course.isRequired && course.choiceGroup !== '' && course.classId === data.defaultClassId;
  }

  function toggleDraft(id, on) {
    if (on) draft.add(id);
    else draft.delete(id);
    showError('');
    refreshCourseList();
    renderDraftList(on ? id : null);
    renderPreview();
    renderFooter();
  }

  function renderCourseList() {
    const classId = Number(editor.classSelect.value);
    courseRefs.clear();
    editor.courseList.replaceChildren();
    const query = editor.courseSearch.value.trim().toLocaleLowerCase();
    const classCourses = data.courses.filter((course) => course.classId === classId);
    const courses = classCourses.filter((course) =>
      `${course.name} ${course.teacher}`.toLocaleLowerCase().includes(query),
    );
    editor.courseEmpty.hidden = courses.length > 0;
    editor.courseEmpty.textContent = !data.classes.length
      ? '目前沒有班級資料，請聯絡管理員。'
      : !classCourses.length
        ? '這個班級目前沒有可選課程，請切換班級或稍後再試。'
        : '找不到符合的課程或教師，請調整搜尋文字。';
    editor.courseCount.textContent = `顯示 ${courses.length} 門課程`;
    if (data.classes.length === 0) editor.classSelect.disabled = true;
    courses.forEach((course) => {
      const item = el('li');
      const label = el('label', 'course-option');
      const box = el('input');
      box.type = 'checkbox';
      const locked = data.requiredIds.includes(course.id);
      box.disabled = locked;
      box.addEventListener('change', () => toggleDraft(course.id, box.checked));
      const text = el('span', 'course-option__text');
      const clash = el('small', 'course-option__clash', '與已選課程時段衝突');
      text.append(el('strong', '', course.name), el('small', '', `${course.teacher}・${slotText(course)}`));
      if (locked) {
        const badge = el('small', 'course-option__locked');
        const icon = el('span', '', '🔒');
        icon.setAttribute('aria-hidden', 'true');
        badge.append(icon, el('span', '', '必修・不可退選'));
        text.append(badge);
      } else if (isOwnSection(course)) {
        text.append(el('small', 'course-option__locked', '必修分組，請選一組'));
      }
      text.append(clash);
      label.append(box, text);
      item.append(label);
      editor.courseList.append(item);
      courseRefs.set(course.id, { box, clash });
    });
    refreshCourseList();
  }

  function refreshCourseList() {
    const clashes = clashingCourseIds();
    courseRefs.forEach(({ box, clash }, id) => {
      box.checked = draft.has(id);
      clash.hidden = !clashes(courseById.get(id));
    });
  }

  function renderDraftList(enteringCourseId = null) {
    editor.draftList.replaceChildren();
    const ids = Array.from(draft);
    editor.draftEmpty.hidden = ids.length > 0;
    editor.clearButton.hidden = !ids.some((id) => !data.requiredIds.includes(id));
    ids.map((id) => courseById.get(id)).forEach((course) => {
      const item = el('li', course.id === enteringCourseId ? 'is-entering' : '');
      const text = el('span');
      text.append(el('strong', '', course.name), el('small', '', `${course.className}・${course.teacher}・${slotText(course)}`));
      if (data.requiredIds.includes(course.id)) {
        const badge = el('small', 'course-option__locked');
        const icon = el('span', '', '🔒');
        icon.setAttribute('aria-hidden', 'true');
        badge.append(icon, el('span', '', '必修'));
        item.append(text, badge);
      } else {
        const remove = el('button', 'btn btn--quiet', '移除');
        remove.type = 'button';
        remove.setAttribute('aria-label', `移除 ${course.name}`);
        remove.addEventListener('click', () => {
          const buttons = Array.from(editor.draftList.querySelectorAll('button'));
          const index = buttons.indexOf(remove);
          toggleDraft(course.id, false);
          const left = editor.draftList.querySelectorAll('button');
          (left[Math.min(index, left.length - 1)] || editor.tabs[1].tab).focus();
        });
        item.append(text, remove);
      }
      editor.draftList.append(item);
    });
  }

  function renderPreview() {
    const cells = buildCells(draft);
    const clashes = findClashes(cells);
    const hasDraft = draft.size > 0;
    editor.previewEmpty.hidden = hasDraft;
    editor.previewGrid.hidden = !hasDraft;
    editor.conflicts.hidden = clashes.length === 0;
    if (clashes.length) editor.conflicts.textContent = `有 ${clashes.length} 個時段衝突：${clashes.join('；')}。請調整選課後再儲存。`;
    if (hasDraft) renderGrid(editor.previewGrid, cells, COMPACT);
    else editor.previewGrid.replaceChildren();
  }

  function renderFooter() {
    const added = Array.from(draft).filter((id) => !serverSelected.has(id)).length;
    const removed = Array.from(serverSelected).filter((id) => !draft.has(id)).length;
    const changed = added + removed > 0 || legacySelected.size > 0;
    const conflicts = findClashes(buildCells(draft));
    const hasConflicts = conflicts.length > 0;
    const changes = [added ? `新增 ${added} 門` : '', removed ? `移除 ${removed} 門` : ''].filter(Boolean).join('、');
    editor.diff.textContent = changed
      ? [changes, `共 ${draft.size} 門`].filter(Boolean).join('，')
      : `沒有變更，目前 ${draft.size} 門課`;
    if (legacySelected.size) editor.diff.textContent += '（包含此瀏覽器舊課表）';
    if (hasConflicts) editor.diff.textContent = `有 ${conflicts.length} 個時段衝突，請前往「預覽」查看並處理。`;
    if (saving) editor.diff.textContent = '正在儲存課表…';
    editor.saveButton.disabled = !changed || hasConflicts || saving;
    editor.draftCount.textContent = `(${draft.size})`;
    return changed;
  }

  function showError(message) {
    editor.error.textContent = message;
    editor.error.hidden = !message;
  }

  function renderEditor() {
    renderCourseList();
    renderDraftList();
    renderPreview();
    renderFooter();
  }

  function isDirty() {
    return renderFooter();
  }

  function openEditor() {
    draft = new Set(selected);
    editor.courseSearch.value = '';
    showError('');
    const lastId = Array.from(draft).pop();
    const lastClassId = lastId && !missingGroups.length ? courseById.get(lastId).classId : null;
    editor.classSelect.value = lastClassId || data.defaultClassId || data.classes[0]?.id;
    setTab('pick');
    renderEditor();
    editor.dialog.showModal();
  }

  function closeEditor(force) {
    if (!force && isDirty() && !window.confirm('有尚未儲存的變更,確定要放棄嗎?')) return;
    editor.dialog.close();
  }

  async function saveEditor() {
    if (saving || editor.saveButton.disabled) return;
    saving = true;
    showError('');
    const saveLabel = editor.saveButton.textContent;
    editor.saveButton.textContent = '儲存中…';
    editor.saveButton.setAttribute('aria-busy', 'true');
    renderFooter();
    const formData = new FormData(editor.form);
    draft.forEach((id) => formData.append('course_ids', id));
    serverSelected.forEach((id) => { if (!draft.has(id)) formData.append('removed_ids', id); });
    try {
      const response = await fetch(editor.form.action, {
        method: 'POST',
        body: formData,
        headers: { 'X-Requested-With': 'XMLHttpRequest' },
        credentials: 'same-origin',
      });
      // 登入過期時會被轉到登入頁，而登入頁對背景請求也會回傳 JSON
      if (response.redirected) {
        showError('登入已過期，這次的修改沒有儲存。請重新整理頁面並登入後再試一次。');
        return;
      }
      const result = await response.json().catch(() => ({}));
      if (!response.ok || !result.ok) {
        const conflictText = (result.conflicts || []).map((conflict) =>
          `${conflict.day} 第${conflict.period}節：${conflict.courses.join('、')}`,
        ).join('；');
        showError([result.error || '儲存失敗，請重新整理頁面後再試一次。', conflictText].filter(Boolean).join(' '));
        return;
      }
      if (result.reload) {
        try { localStorage.removeItem(STORAGE_KEY); } catch (error) {}
        window.location.reload();
        return;
      }
      serverSelected.clear();
      result.selectedIds.forEach((id) => serverSelected.add(id));
      selected = new Set(serverSelected);
      missingGroups = result.missingGroups;
      legacySelected.clear();
      try { localStorage.removeItem(STORAGE_KEY); } catch (error) {}
      renderMain();
      editor.dialog.close();
      main.saveMessage.hidden = false;
      main.saveMessage.textContent = '課表已儲存到你的帳號。';
    } catch (error) {
      showError('儲存失敗，請確認網路連線後再試一次。');
    } finally {
      saving = false;
      editor.saveButton.textContent = saveLabel;
      editor.saveButton.removeAttribute('aria-busy');
      renderFooter();
    }
  }

  function initEditor() {
    data.classes.forEach((item) => {
      const option = el('option', '', item.name);
      option.value = item.id;
      editor.classSelect.append(option);
    });
    editor.openButton.addEventListener('click', openEditor);
    editor.cancelButton.addEventListener('click', () => closeEditor(false));
    editor.saveButton.addEventListener('click', saveEditor);
    // 在搜尋框按 Enter 會觸發瀏覽器原生送出，但課程清單只有 saveEditor 會帶上
    editor.form.addEventListener('submit', (event) => event.preventDefault());
    editor.clearButton.addEventListener('click', () => {
      draft = new Set(data.requiredIds);
      showError('');
      renderEditor();
      editor.tabs[1].tab.focus();
    });
    editor.classSelect.addEventListener('change', renderCourseList);
    editor.courseSearch.addEventListener('input', renderCourseList);
    editor.dialog.addEventListener('cancel', (event) => {
      event.preventDefault();
      closeEditor(false);
    });

    editor.tabs.forEach(({ name, tab }, index) => {
      tab.addEventListener('click', () => setTab(name));
      tab.addEventListener('keydown', (event) => {
        const visible = editor.tabs.filter((item) => !(wide.matches && item.name === 'preview'));
        const position = visible.findIndex((item) => item.name === name);
        const step = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
        if (!step) return;
        event.preventDefault();
        setTab(visible[(position + step + visible.length) % visible.length].name, true);
      });
    });
    wide.addEventListener('change', syncLayout);
  }

  initEditor();
  syncLayout();
  renderMain();
})();
