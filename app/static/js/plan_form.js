(function () {
  'use strict';

  const form = document.getElementById('plan-form');
  if (!form) return;

  const warning = document.getElementById('replace-plan-warning');
  const radios = Array.from(form.querySelectorAll('input[name="course_id"]'));
  const startInput = document.getElementById('plan-start-date');
  const perDayInput = document.getElementById('episodes-per-day');
  const weekdayInputs = Array.from(form.querySelectorAll('input[name="weekdays"]'));

  const previewEmpty = document.getElementById('plan-preview-empty');
  const previewContent = document.getElementById('plan-preview-content');
  const pvCourse = document.getElementById('plan-preview-course');
  const pvRemaining = document.getElementById('plan-preview-remaining');
  const pvPace = document.getElementById('plan-preview-pace');
  const pvDaysCount = document.getElementById('plan-preview-days-count');
  const pvDays = document.getElementById('plan-preview-days');
  const pvFinish = document.getElementById('plan-preview-finish');

  const DAY_NAMES = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];
  const WEEKDAY_LABELS = ['', '周一', '周二', '周三', '周四', '周五', '周六', '周日'];

  function selectedCourse() {
    return radios.find(function (radio) { return radio.checked; }) || null;
  }

  function checkedWeekdays() {
    const set = new Set();
    weekdayInputs.forEach(function (checkbox) {
      if (checkbox.checked) set.add(Number(checkbox.value));
    });
    return set;
  }

  function weekdaysLabel(set) {
    if (set.size === 7) return '每天';
    if (set.size === 5 && [1, 2, 3, 4, 5].every(function (d) { return set.has(d); })) return '周一至周五';
    if (set.size === 2 && set.has(6) && set.has(7)) return '周末';
    return WEEKDAY_LABELS.filter(function (_, index) { return set.has(index); }).join('、');
  }

  function parseDate(value) {
    const parts = String(value || '').split('-').map(Number);
    if (parts.length !== 3 || !parts[0] || !parts[1] || !parts[2]) return null;
    const dt = new Date(parts[0], parts[1] - 1, parts[2]);
    if (dt.getFullYear() !== parts[0] || dt.getMonth() !== parts[1] - 1 || dt.getDate() !== parts[2]) return null;
    return dt;
  }

  function isoWeekday(dt) {
    const day = dt.getDay();
    return day === 0 ? 7 : day;
  }

  function md(dt) {
    return (dt.getMonth() + 1) + '月' + dt.getDate() + '日';
  }

  function updateWarning() {
    if (!warning) return;
    const selected = selectedCourse();
    warning.hidden = !(selected && selected.dataset.hasPlan === '1');
  }

  function showPreviewEmpty(message) {
    if (previewEmpty) {
      previewEmpty.textContent = message || '选择课程、开始日期和学习日，这里会显示预计排期。';
      previewEmpty.hidden = false;
    }
    if (previewContent) previewContent.hidden = true;
  }

  function updatePreview() {
    if (!previewEmpty || !previewContent) return;
    const course = selectedCourse();
    const rawPerDay = parseInt(perDayInput ? perDayInput.value : '1', 10);
    const perDay = Math.min(50, Math.max(1, Number.isFinite(rawPerDay) ? rawPerDay : 1));
    const days = checkedWeekdays();
    const start = parseDate(startInput ? startInput.value : '');
    const remaining = course ? Math.max(0, Number(course.dataset.remaining) || 0) : 0;

    if (!course || !start || !days.size) {
      showPreviewEmpty();
      return;
    }
    if (remaining <= 0) {
      showPreviewEmpty('这门课程没有待学剧集，请换一门课程。');
      return;
    }

    const sessions = [];
    let left = remaining;
    const cursor = new Date(start.getFullYear(), start.getMonth(), start.getDate());
    let guard = 0;
    while (left > 0 && guard < 3700) {
      if (days.has(isoWeekday(cursor))) {
        const count = Math.min(perDay, left);
        sessions.push({ date: new Date(cursor.getTime()), count: count });
        left -= count;
      }
      cursor.setDate(cursor.getDate() + 1);
      guard += 1;
    }
    if (!sessions.length) {
      showPreviewEmpty();
      return;
    }

    previewEmpty.hidden = true;
    previewContent.hidden = false;
    if (pvCourse) pvCourse.textContent = course.dataset.title || '';
    if (pvRemaining) pvRemaining.textContent = remaining + ' 集';
    if (pvPace) {
      const paceLabel = weekdaysLabel(days);
      pvPace.textContent = '每天 ' + perDay + ' 集' + (paceLabel === '每天' ? '' : ' · ' + paceLabel);
    }
    if (pvDaysCount) pvDaysCount.textContent = sessions.length + ' 个学习日';

    if (pvDays) {
      pvDays.innerHTML = '';
      sessions.slice(0, 3).forEach(function (session) {
        const li = document.createElement('li');
        const dateEl = document.createElement('span');
        dateEl.textContent = md(session.date) + ' ' + DAY_NAMES[session.date.getDay()];
        const countEl = document.createElement('span');
        countEl.className = 'pp-day-count';
        countEl.textContent = session.count + ' 集';
        li.appendChild(dateEl);
        li.appendChild(countEl);
        pvDays.appendChild(li);
      });
      if (sessions.length > 3) {
        const more = document.createElement('li');
        more.className = 'pp-day-more';
        more.textContent = '还有 ' + (sessions.length - 3) + ' 个学习日';
        pvDays.appendChild(more);
      }
    }

    if (pvFinish) {
      const last = sessions[sessions.length - 1].date;
      pvFinish.textContent = '预计 ' + md(last) + '（' + DAY_NAMES[last.getDay()] + '）学完';
    }
  }

  radios.forEach(function (radio) {
    radio.addEventListener('change', function () {
      updateWarning();
      updatePreview();
    });
  });
  if (startInput) {
    startInput.addEventListener('input', updatePreview);
    startInput.addEventListener('change', updatePreview);
  }
  if (perDayInput) {
    perDayInput.addEventListener('input', updatePreview);
    perDayInput.addEventListener('change', updatePreview);
  }
  weekdayInputs.forEach(function (checkbox) {
    checkbox.addEventListener('change', updatePreview);
  });

  form.querySelectorAll('.weekday-quick [data-weekdays]').forEach(function (button) {
    button.addEventListener('click', function () {
      const selected = new Set((button.dataset.weekdays || '').split(',').filter(Boolean));
      weekdayInputs.forEach(function (checkbox) {
        checkbox.checked = selected.has(checkbox.value);
      });
      updatePreview();
    });
  });

  form.addEventListener('submit', function (event) {
    const checked = weekdayInputs.filter(function (checkbox) { return checkbox.checked; });
    if (!checked.length) {
      event.preventDefault();
      CD.toast('请至少选择一个学习日', 'error');
      return;
    }
    if (!selectedCourse()) {
      event.preventDefault();
      CD.toast('请选择一门课程', 'error');
    }
  });

  updateWarning();
  updatePreview();
})();
