(function () {
  'use strict';

  const data = window.CD && CD.readJSON('calendar-data');
  if (!data) return;

  const WEEKDAYS = ['星期日', '星期一', '星期二', '星期三', '星期四', '星期五', '星期六'];
  const dayDialog = document.getElementById('day-dialog');
  const titleEl = document.getElementById('day-dialog-title');
  const relationEl = document.getElementById('day-dialog-relation');
  const bodyEl = document.getElementById('day-dialog-body');
  const calDays = document.getElementById('cal-days');
  const agendaEl = document.getElementById('cal-agenda');
  const mobileMq = window.matchMedia ? window.matchMedia('(max-width: 767.98px)') : null;
  const editDialog = document.getElementById('edit-plan-dialog');
  const editForm = document.getElementById('edit-plan-form');

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function parseIso(iso) {
    const parts = String(iso).split('-').map(Number);
    const dt = new Date(parts[0], parts[1] - 1, parts[2]);
    return { y: parts[0], m: parts[1], d: parts[2], weekday: WEEKDAYS[dt.getDay()], dow: dt.getDay() };
  }

  function pad2(n) {
    return n < 10 ? '0' + n : String(n);
  }

  function isoWeekday(iso) {
    const dow = parseIso(iso).dow;
    return dow === 0 ? 7 : dow;
  }

  function makePostForm(action, fields, label, className) {
    const form = document.createElement('form');
    form.method = 'post';
    form.action = action;
    const csrf = document.createElement('input');
    csrf.type = 'hidden';
    csrf.name = 'csrf_token';
    csrf.value = CD.csrfToken;
    form.appendChild(csrf);
    Object.keys(fields).forEach(function (name) {
      const input = document.createElement('input');
      input.type = 'hidden';
      input.name = name;
      input.value = fields[name];
      form.appendChild(input);
    });
    const button = document.createElement('button');
    button.type = 'submit';
    button.className = className || 'btn btn-outline-secondary btn-sm';
    button.textContent = label;
    form.appendChild(button);
    return form;
  }

  function planById(planId) {
    return (data.plans || []).find(function (plan) { return Number(plan.id) === Number(planId); }) || null;
  }

  function eventStatusLabel(ev) {
    if (ev.kind === 'future') return '计划中';
    if (ev.status === 'done') return '已完成';
    if (ev.status === 'missed') return '未完成';
    if (ev.status === 'today') return '今日任务';
    return '已安排';
  }

  function eventPillClass(ev) {
    if (ev.kind === 'future') return 'pill-upcoming';
    if (ev.status === 'done') return 'pill-done';
    if (ev.status === 'missed') return 'pill-missed';
    if (ev.status === 'today') return 'pill-today';
    return 'pill-soft';
  }

  function episodeStateText(ep, ev) {
    if (ep.status === 'done') return '已完成';
    if (ep.status === 'skipped') return '已跳过';
    if (ep.status === 'late') return '延期完成';
    if (ev.kind === 'future') return '';
    if (ev.status === 'missed') return '未完成';
    return '待学习';
  }

  function buildEventCard(ev, iso) {
    const future = iso > data.today;
    const card = el('div', 'day-event');

    const head = el('div', 'day-event-head');
    const titleWrap = el('div', 'day-event-title');
    const courseLink = el('a', '', ev.course_title);
    courseLink.href = '/courses/' + ev.course_id;
    titleWrap.appendChild(courseLink);
    head.appendChild(titleWrap);

    const badges = el('div', 'day-event-badges');
    badges.appendChild(el('span', 'pill ' + eventPillClass(ev), eventStatusLabel(ev)));
    if (ev.source === 'manual') badges.appendChild(el('span', 'pill pill-today', '今日加餐'));
    head.appendChild(badges);
    card.appendChild(head);

    const episodeCount = ev.episodes.length;
    const metaParts = [];
    if (ev.range_label) metaParts.push(ev.range_label);
    metaParts.push('共 ' + episodeCount + ' 集');
    metaParts.push('预计 ' + CD.formatDurationCn(ev.total_duration));
    if (ev.kind !== 'future') {
      if (ev.extra_count > 0) {
        if (ev.planned_count > 0) metaParts.push('计划 ' + ev.planned_done_count + '/' + ev.planned_count);
        metaParts.push('加餐 ' + ev.extra_done_count + '/' + ev.extra_count);
      } else if (ev.total_count > ev.pending_count) {
        metaParts.push('已完成 ' + ev.done_count + '/' + ev.total_count);
      }
    }
    card.appendChild(el('div', 'day-event-meta', metaParts.join(' · ')));

    const list = el('div', 'day-episodes');
    ev.episodes.forEach(function (ep, index) {
      const dur = Number(ep.duration) || 0;
      const pos = Number(ep.position) || 0;
      let pct = 0;
      if (ep.status === 'pending' && dur > 0 && pos > 0) pct = Math.min(100, (pos / dur) * 100);
      const hasProgress = pct >= 1;
      const link = el('a', 'day-ep is-' + ep.status + (hasProgress ? ' has-progress' : ''));
      link.href = '/courses/' + ev.course_id + '?ep=' + ep.id;
      if (hasProgress) {
        link.style.setProperty('--day-progress', pct.toFixed(1) + '%');
        link.title = '已看 ' + CD.formatTime(pos) + ' / ' + CD.formatTime(dur);
      }
      link.appendChild(el('span', 'day-ep-index', pad2(ep.index || (index + 1))));
      link.appendChild(el('span', 'day-ep-title', ep.title));
      link.appendChild(el('span', 'day-ep-dur', CD.formatTime(ep.duration)));
      if (ep.is_extra) link.appendChild(el('span', 'day-ep-extra', '加餐'));
      let stateText = episodeStateText(ep, ev);
      if (hasProgress && stateText === '待学习') stateText = '已看 ' + Math.min(99, Math.round(pct)) + '%';
      if (stateText) link.appendChild(el('span', 'day-ep-state', stateText));
      list.appendChild(link);
    });
    card.appendChild(list);

    const actions = el('div', 'day-event-actions');
    const plan = planById(ev.plan_id);
    if (plan && plan.status === 'active') {
      if (iso === data.today && ev.kind !== 'future') {
        actions.appendChild(makePostForm(
          '/plans/' + plan.id + '/today/add',
          { next: data.current_url, count: '' },
          '再学几集',
          'btn btn-outline-secondary btn-sm'
        ));
      }
      if (future && ev.kind === 'future') {
        const restDays = plan.rest_days || [];
        const isRest = restDays.indexOf(iso) >= 0;
        if (isRest) {
          actions.appendChild(makePostForm(
            '/plans/' + plan.id + '/rest-days',
            { rest_date: iso, action: 'remove', next: data.current_url },
            '取消休息日',
            'btn btn-outline-secondary btn-sm'
          ));
        } else {
          actions.appendChild(makePostForm(
            '/plans/' + plan.id + '/rest-days',
            { rest_date: iso, action: 'add', next: data.current_url },
            '设为休息日',
            'btn btn-outline-secondary btn-sm'
          ));
        }
      }
    }
    if (actions.childNodes.length) card.appendChild(actions);

    if (ev.kind === 'future') {
      const note = el('div', 'day-note');
      note.appendChild(el('span', 'day-note-mark', 'i'));
      note.appendChild(el('span', '', '按当前进度动态预测；完成情况、课程顺序或休息日变化后会自动重算。'));
      card.appendChild(note);
    } else if (ev.status === 'missed') {
      const note = el('div', 'day-note');
      note.appendChild(el('span', 'day-note-mark', '!'));
      note.appendChild(el('span', '', '有未完成的任务，未看完的内容已自动回到之后的安排。'));
      card.appendChild(note);
    } else if (ev.status === 'done' && ev.extra_pending_count > 0) {
      const note = el('div', 'day-note');
      note.appendChild(el('span', 'day-note-mark', 'i'));
      note.appendChild(el('span', '', '计划任务已完成；未完成的加餐会自动顺延到之后的安排。'));
      card.appendChild(note);
    }
    return card;
  }

  function dayRelationText(iso) {
    if (iso === data.today) return '今天';
    return iso > data.today ? '按当前计划预测' : '历史记录';
  }

  function renderDayInto(iso, container) {
    const info = data.days[iso] || { events: [], rest: false };
    const isFuture = iso > data.today;
    const isToday = iso === data.today;
    container.innerHTML = '';

    const events = info.events || [];
    if (events.length) {
      const totalCount = events.reduce(function (sum, ev) { return sum + ev.total_count; }, 0);
      const totalDuration = events.reduce(function (sum, ev) { return sum + ev.total_duration; }, 0);
      const summary = el('div', 'day-summary');
      summary.appendChild(el('span', '', '共 ' + events.length + ' 门课程 · ' + totalCount + ' 集 · 预计 ' + CD.formatDurationCn(totalDuration)));
      if (!isFuture) summary.appendChild(el('span', 'day-summary-note', isToday ? '今天任务已固定' : '当日计划快照'));
      else summary.appendChild(el('span', 'day-summary-note', '动态预测'));
      container.appendChild(summary);
      events.forEach(function (ev) { container.appendChild(buildEventCard(ev, iso)); });
    } else {
      let emptyText = '这一天没有安排学习任务。';
      if (info.rest) emptyText = '这一天是休息日。';
      else if (isToday) emptyText = '今天没有安排学习任务。';
      container.appendChild(el('div', 'day-empty', emptyText));
    }

    if (isFuture) {
      const restPlans = (data.plans || []).filter(function (plan) {
        return plan.status === 'active' && (plan.rest_days || []).indexOf(iso) >= 0;
      });
      restPlans.forEach(function (plan) {
        const card = el('div', 'day-event');
        const head = el('div', 'day-event-head');
        const titleWrap = el('div', 'day-event-title');
        const link = el('a', '', plan.course_title);
        link.href = '/courses/' + plan.course_id;
        titleWrap.appendChild(link);
        head.appendChild(titleWrap);
        const badges = el('div', 'day-event-badges');
        badges.appendChild(el('span', 'pill pill-skipped', '休息日'));
        head.appendChild(badges);
        card.appendChild(head);
        card.appendChild(el('div', 'day-event-meta', '这一天已设为休息日，课程计划会自动顺延。'));
        const actions = el('div', 'day-event-actions');
        actions.appendChild(makePostForm(
          '/plans/' + plan.id + '/rest-days',
          { rest_date: iso, action: 'remove', next: data.current_url },
          '取消休息日',
          'btn btn-outline-secondary btn-sm'
        ));
        card.appendChild(actions);
        container.appendChild(card);
      });

      const toggleCandidates = (data.plans || []).filter(function (plan) {
        return plan.status === 'active'
          && events.every(function (ev) { return Number(ev.plan_id) !== Number(plan.id); })
          && (plan.weekdays || []).indexOf(isoWeekday(iso)) >= 0
          && (plan.rest_days || []).indexOf(iso) < 0;
      });
      if (toggleCandidates.length && events.length) {
        const restWrap = el('div', 'day-rest-options');
        toggleCandidates.forEach(function (plan) {
          const row = el('div', 'day-rest-option');
          row.appendChild(el('span', 'day-rest-name', plan.course_title));
          row.appendChild(makePostForm(
            '/plans/' + plan.id + '/rest-days',
            { rest_date: iso, action: 'add', next: data.current_url },
            '设为休息日',
            'btn btn-outline-secondary btn-sm'
          ));
          restWrap.appendChild(row);
        });
        container.appendChild(restWrap);
      }
    }
  }

  function openDay(iso) {
    const parsed = parseIso(iso);
    titleEl.textContent = parsed.m + '月' + parsed.d + '日 ' + parsed.weekday;
    if (relationEl) relationEl.textContent = dayRelationText(iso);
    renderDayInto(iso, bodyEl);
    CD.openDialog(dayDialog);
  }

  function isCompactLayout() {
    return !!(mobileMq && mobileMq.matches);
  }

  let selectedIso = null;

  function selectDay(iso, scrollToAgenda) {
    if (!agendaEl) return;
    selectedIso = iso;
    const parsed = parseIso(iso);
    agendaEl.innerHTML = '';
    const head = el('div', 'cal-agenda-head');
    head.appendChild(el('h3', 'cal-agenda-title', parsed.m + '月' + parsed.d + '日 ' + parsed.weekday));
    head.appendChild(el('span', 'day-relation text-secondary', dayRelationText(iso)));
    agendaEl.appendChild(head);
    const body = el('div', 'cal-agenda-body');
    renderDayInto(iso, body);
    agendaEl.appendChild(body);
    if (calDays) {
      calDays.querySelectorAll('.cal-cell.is-selected').forEach(function (c) { c.classList.remove('is-selected'); });
      const cell = calDays.querySelector('.cal-cell[data-date="' + iso + '"]');
      if (cell) cell.classList.add('is-selected');
    }
    if (scrollToAgenda && typeof agendaEl.scrollIntoView === 'function') {
      agendaEl.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    }
  }

  function initCompactAgenda() {
    if (!agendaEl || !isCompactLayout() || !calDays) return;
    const cell = calDays.querySelector('.cal-cell.is-today:not(.is-outside)[data-date]')
      || calDays.querySelector('.cal-cell:not(.is-outside)[data-date]');
    if (cell) selectDay(cell.dataset.date, false);
  }

  if (calDays) {
    calDays.addEventListener('click', function (event) {
      const cell = event.target.closest('.cal-cell[data-date]');
      if (!cell) return;
      if (isCompactLayout()) selectDay(cell.dataset.date, true);
      else openDay(cell.dataset.date);
    });
  }

  initCompactAgenda();
  if (mobileMq && typeof mobileMq.addEventListener === 'function') {
    mobileMq.addEventListener('change', function () {
      if (isCompactLayout() && !selectedIso) initCompactAgenda();
    });
  }

  document.querySelectorAll('.btn-edit-plan').forEach(function (button) {
    button.addEventListener('click', function () {
      if (!editForm) return;
      editForm.action = '/plans/' + button.dataset.planId + '/update';
      document.getElementById('edit-plan-next').value = button.dataset.next || data.current_url;
      document.getElementById('edit-plan-course').textContent = '正在调整：' + (button.dataset.title || '');
      const selected = new Set((button.dataset.weekdays || '').split(',').map(function (s) { return s.trim(); }));
      editForm.querySelectorAll('input[name="weekdays"]').forEach(function (checkbox) {
        checkbox.checked = selected.has(checkbox.value);
      });
      document.getElementById('edit-plan-per-day').value = button.dataset.perDay || '1';
      CD.openDialog(editDialog);
    });
  });

  if (editForm) {
    editForm.addEventListener('submit', function (event) {
      const checked = editForm.querySelectorAll('input[name="weekdays"]:checked');
      if (!checked.length) {
        event.preventDefault();
        CD.toast('请至少选择一个学习日', 'error');
      }
    });
  }
})();
