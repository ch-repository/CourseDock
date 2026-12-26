(function () {
  'use strict';

  const data = window.CD && CD.readJSON('manage-data');
  if (!data) return;

  const courseId = Number(data.course_id);
  const maxBytes = Number(data.max_upload_bytes) || 0;
  const allowedExts = new Set((data.allowed_exts || []).map(function (e) { return String(e).toLowerCase(); }));
  const listEl = document.getElementById('episode-list');
  const queueEl = document.getElementById('upload-queue');
  const resumeEl = document.getElementById('resume-box');
  const dropzone = document.getElementById('dropzone');
  const fileInput = document.getElementById('file-input');
  const editDialog = document.getElementById('edit-episode-dialog');
  const editForm = document.getElementById('edit-episode-form');

  const queue = [];
  const stateMap = new Map();
  (data.episodes || []).forEach(function (ep) {
    stateMap.set(ep.id, { id: ep.id, status: ep.status, title: ep.title, status_message: ep.status_message || '', height: null });
  });
  let resumeSessions = (data.active_sessions || []).slice();
  let queueSeq = 0;
  let processingQueue = false;
  let pollTimer = null;
  let dragRow = null;
  let dragAllowed = false;
  let orderSaving = false;
  let orderDirty = false;
  let readyToastShown = new Set();

  function sleep(ms) {
    return new Promise(function (resolve) { window.setTimeout(resolve, ms); });
  }

  function uuid() {
    if (window.crypto && typeof window.crypto.randomUUID === 'function') return window.crypto.randomUUID();
    return 'id-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 10);
  }

  function extOf(name) {
    const idx = name.lastIndexOf('.');
    return idx >= 0 ? name.slice(idx + 1).toLowerCase() : '';
  }

  function stripExt(name) {
    const idx = name.lastIndexOf('.');
    return idx > 0 ? name.slice(0, idx) : name;
  }

  function formatBytes(bytes) {
    const value = Number(bytes) || 0;
    if (value >= 1073741824) return (value / 1073741824).toFixed(2) + ' GB';
    if (value >= 1048576) return (value / 1048576).toFixed(1) + ' MB';
    if (value >= 1024) return (value / 1024).toFixed(1) + ' KB';
    return value + ' B';
  }

  /* ---------------------------------------------------------------- upload queue */

  function statusText(item) {
    if (item.cancelRequested && (item.status === 'uploading' || item.status === 'waiting')) return '正在取消…';
    switch (item.status) {
      case 'waiting': return '等待上传';
      case 'uploading':
        return '上传中 ' + item.percent + '%' + (item.totalChunks ? ' · ' + item.received + '/' + item.totalChunks + ' 块' : '');
      case 'completing': return '正在合并并校验…';
      case 'done': return '已上传，等待后台处理';
      case 'cancelled': return '已取消';
      case 'error': return '上传失败';
      default: return '';
    }
  }

  function renderQueue() {
    if (!queueEl) return;
    queueEl.innerHTML = '';
    if (!queue.length) {
      queueEl.hidden = true;
      return;
    }
    queueEl.hidden = false;

    const anyDone = queue.some(function (item) { return item.status === 'done'; });
    if (anyDone) {
      const bar = document.createElement('div');
      bar.className = 'uq-toolbar';
      const refresh = document.createElement('button');
      refresh.type = 'button';
      refresh.className = 'btn btn-ghost btn-xs';
      refresh.textContent = '刷新页面查看新剧集';
      refresh.addEventListener('click', function () { window.location.reload(); });
      bar.appendChild(refresh);
      queueEl.appendChild(bar);
    }

    queue.forEach(function (item) {
      const el = document.createElement('div');
      el.className = 'uq-item is-' + item.status;

      const head = document.createElement('div');
      head.className = 'uq-head';
      const name = document.createElement('span');
      name.className = 'uq-name';
      name.textContent = item.name;
      name.title = item.name;
      const status = document.createElement('span');
      status.className = 'uq-status';
      status.textContent = statusText(item);
      head.appendChild(name);
      head.appendChild(status);
      el.appendChild(head);

      const bar = document.createElement('div');
      bar.className = 'uq-bar';
      const fill = document.createElement('span');
      const pct = item.status === 'done' || item.status === 'completing' ? 100 : Math.max(0, Math.min(100, Number(item.percent) || 0));
      fill.style.width = pct + '%';
      bar.appendChild(fill);
      el.appendChild(bar);

      if (item.error) {
        const err = document.createElement('div');
        err.className = 'uq-error';
        err.textContent = item.error;
        el.appendChild(err);
      }

      const actions = [];
      if (item.status === 'waiting' || (item.status === 'uploading' && !item.cancelRequested)) {
        actions.push({
          label: item.cancelRequested ? '正在取消…' : '取消上传',
          onClick: function () { cancelQueueItem(item); }
        });
      }
      if (item.status === 'error' || item.status === 'cancelled') {
        actions.push({
          label: '移除',
          onClick: function () {
            const idx = queue.indexOf(item);
            if (idx >= 0) queue.splice(idx, 1);
            renderQueue();
            renderResume();
          }
        });
      }
      if (actions.length) {
        const actWrap = document.createElement('div');
        actWrap.className = 'uq-actions';
        actions.forEach(function (action) {
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'link-btn';
          btn.textContent = action.label;
          btn.disabled = Boolean(item.cancelRequested && item.status === 'uploading');
          btn.addEventListener('click', action.onClick);
          actWrap.appendChild(btn);
        });
        el.appendChild(actWrap);
      }
      queueEl.appendChild(el);
    });
  }

  function cancelQueueItem(item) {
    if (item.status === 'waiting') {
      item.cancelRequested = true;
      item.status = 'cancelled';
      renderQueue();
      return;
    }
    if (item.status === 'uploading') {
      if (!item.cancelRequested) {
        item.cancelRequested = true;
        CD.toast('正在取消上传，当前分块完成后停止…', 'info');
        renderQueue();
      }
    }
  }

  async function cancelItemOnServer(item) {
    try {
      if (item.sessionId) await CD.api('/api/upload-sessions/' + item.sessionId, { method: 'DELETE' });
      item.status = 'cancelled';
      item.error = '';
    } catch (err) {
      item.status = 'error';
      item.error = err && err.message ? err.message : '取消上传失败';
    }
    renderQueue();
  }

  function handleFiles(fileList) {
    const files = Array.from(fileList || []);
    if (!files.length) return;
    files.forEach(function (file) {
      const ext = extOf(file.name);
      if (!allowedExts.has(ext)) {
        CD.toast('不支持的视频格式：' + file.name + '（.' + (ext || '无扩展名') + '）', 'error', 5500);
        return;
      }
      if (file.size <= 0) {
        CD.toast('文件为空：' + file.name, 'error');
        return;
      }
      if (maxBytes && file.size > maxBytes) {
        CD.toast('文件超过服务器允许的最大上传大小：' + file.name, 'error', 5500);
        return;
      }
      queue.push({
        key: 'q' + (++queueSeq),
        uploadKey: 'web-' + uuid(),
        sessionId: null,
        existing: null,
        file: file,
        name: file.name,
        size: file.size,
        title: stripExt(file.name).slice(0, 200),
        status: 'waiting',
        percent: 0,
        received: 0,
        totalChunks: 0,
        error: '',
        cancelRequested: false
      });
    });
    renderQueue();
    renderResume();
    processQueue();
  }

  async function putChunk(sessionId, index, buffer) {
    let lastError = null;
    for (let attempt = 0; attempt < 4; attempt += 1) {
      try {
        return await CD.api('/api/upload-sessions/' + sessionId + '/chunks/' + index, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/octet-stream' },
          body: buffer
        });
      } catch (err) {
        lastError = err;
        const retryable = !(err instanceof CD.ApiError) || err.status === 0 || err.status === 429 || err.status >= 500;
        if (!retryable || attempt === 3) throw err;
        await sleep(800 * Math.pow(2, attempt));
      }
    }
    throw lastError;
  }

  async function completeSession(sessionId) {
    let lastError = null;
    for (let attempt = 0; attempt < 6; attempt += 1) {
      try {
        return await CD.api('/api/upload-sessions/' + sessionId + '/complete', { method: 'POST', json: {} });
      } catch (err) {
        lastError = err;
        const message = err && err.message ? err.message : '';
        if (err instanceof CD.ApiError && err.status === 409 && message.indexOf('合并') >= 0) {
          await sleep(3000);
          continue;
        }
        const retryable = !(err instanceof CD.ApiError) || err.status === 0 || err.status === 429 || err.status >= 500;
        if (retryable && attempt < 5) {
          await sleep(1200 * Math.pow(2, Math.min(attempt, 3)));
          continue;
        }
        throw err;
      }
    }
    throw lastError;
  }

  async function runItem(item) {
    item.status = 'uploading';
    item.error = '';
    item.percent = 0;
    item.cancelRequested = false;
    renderQueue();
    try {
      let info;
      if (item.existing) {
        info = item.existing;
        item.existing = null;
        item.sessionId = info.id;
      } else {
        info = await CD.api('/api/upload-sessions', {
          method: 'POST',
          json: {
            course_id: courseId,
            upload_key: item.uploadKey,
            filename: item.name,
            size: item.size,
            title: item.title
          }
        });
        if (info.result === 'exists' || info.status === 'completed') {
          item.status = 'done';
          item.percent = 100;
          item.episodeId = info.episode_id;
          item.totalChunks = info.total_chunks || 0;
          item.received = item.totalChunks;
          renderQueue();
          return;
        }
        item.sessionId = info.id;
      }

      let fullAttempts = 0;
      while (fullAttempts < 2) {
        fullAttempts += 1;
        const sid = info.id;
        item.sessionId = sid;
        const chunkSize = Number(info.chunk_size) || Number(data.chunk_size);
        const totalChunks = Number(info.total_chunks) || 1;
        const received = new Set(info.received_chunks || []);
        item.totalChunks = totalChunks;
        item.received = received.size;

        if (info.status === 'uploading') {
          item.status = 'uploading';
          item.percent = Math.min(99, Math.floor((received.size / totalChunks) * 100));
          renderQueue();
          for (let index = 0; index < totalChunks; index += 1) {
            if (received.has(index)) continue;
            if (item.cancelRequested) {
              await cancelItemOnServer(item);
              return;
            }
            const start = index * chunkSize;
            const end = Math.min(item.size, start + chunkSize);
            const buffer = await item.file.slice(start, end).arrayBuffer();
            await putChunk(sid, index, buffer);
            received.add(index);
            item.received = received.size;
            item.percent = Math.min(99, Math.floor((Math.min(item.size, received.size * chunkSize) / item.size) * 100));
            renderQueue();
          }
        } else {
          item.received = totalChunks;
        }

        if (item.cancelRequested) {
          await cancelItemOnServer(item);
          return;
        }

        item.status = 'completing';
        item.percent = 100;
        renderQueue();
        try {
          const done = await completeSession(sid);
          item.status = 'done';
          item.percent = 100;
          item.episodeId = done.episode_id;
          item.received = totalChunks;
          renderQueue();
          startPolling();
          return;
        } catch (err) {
          if (err instanceof CD.ApiError && err.status === 422 && fullAttempts < 2) {
            info = await CD.api('/api/upload-sessions/' + sid);
            item.status = 'uploading';
            renderQueue();
            continue;
          }
          throw err;
        }
      }
    } catch (err) {
      if (item.status === 'cancelled') return;
      item.status = 'error';
      item.error = err && err.message ? err.message : '上传失败，请检查网络后重试';
      renderQueue();
    } finally {
      await refreshResumeSessions();
    }
  }

  async function processQueue() {
    if (processingQueue) return;
    processingQueue = true;
    try {
      while (true) {
        const next = queue.find(function (item) { return item.status === 'waiting'; });
        if (!next) break;
        await runItem(next);
      }
    } finally {
      processingQueue = false;
    }
    const anyDone = queue.some(function (item) { return item.status === 'done'; });
    const anyFailed = queue.some(function (item) { return item.status === 'error'; });
    if (anyDone && !anyFailed) {
      CD.toast('所有视频已上传完成，正在刷新页面…', 'success');
      window.setTimeout(function () { window.location.reload(); }, 950);
    } else if (anyDone && anyFailed) {
      CD.toast('部分视频上传成功；可以点击「刷新页面查看新剧集」，失败项可移除后重试。', 'info', 6500);
    }
  }

  /* ---------------------------------------------------------------- resume unfinished sessions */

  function renderResume() {
    if (!resumeEl) return;
    resumeEl.innerHTML = '';
    const sessions = resumeSessions.filter(function (session) {
      return !queue.some(function (item) {
        return item.sessionId === session.id && (item.status === 'waiting' || item.status === 'uploading' || item.status === 'completing');
      });
    });
    if (!sessions.length) {
      resumeEl.hidden = true;
      return;
    }
    resumeEl.hidden = false;
    const head = document.createElement('div');
    head.className = 'resume-head';
    head.textContent = '有 ' + sessions.length + ' 个未完成的上传，可以继续';
    resumeEl.appendChild(head);

    sessions.forEach(function (session) {
      const row = document.createElement('div');
      row.className = 'resume-item';
      const name = document.createElement('span');
      name.className = 'resume-name';
      name.textContent = session.filename;
      name.title = session.filename;
      const meta = document.createElement('span');
      meta.className = 'resume-meta';
      const receivedCount = (session.received_chunks || []).length;
      meta.textContent = receivedCount + '/' + session.total_chunks + ' 块 · ' + formatBytes(session.total_size);
      const resumeBtn = document.createElement('button');
      resumeBtn.type = 'button';
      resumeBtn.className = 'btn btn-ghost btn-sm';
      resumeBtn.textContent = '选择同一文件继续';
      resumeBtn.addEventListener('click', function () { pickFileForResume(session); });
      const cancelBtn = document.createElement('button');
      cancelBtn.type = 'button';
      cancelBtn.className = 'btn btn-ghost btn-sm';
      cancelBtn.textContent = '取消';
      cancelBtn.addEventListener('click', async function () {
        const ok = await CD.confirm({
          title: '取消未完成的上传',
          message: '确定取消「' + session.filename + '」的上传吗？已上传的分块会被清理。',
          okLabel: '取消上传'
        });
        if (!ok) return;
        cancelBtn.disabled = true;
        try {
          await CD.api('/api/upload-sessions/' + session.id, { method: 'DELETE' });
          resumeSessions = resumeSessions.filter(function (s) { return s.id !== session.id; });
          renderResume();
          CD.toast('已取消该上传', 'info');
        } catch (err) {
          CD.toast(err && err.message ? err.message : '取消上传失败', 'error');
          cancelBtn.disabled = false;
        }
      });
      row.appendChild(name);
      row.appendChild(meta);
      row.appendChild(resumeBtn);
      row.appendChild(cancelBtn);
      resumeEl.appendChild(row);
    });
  }

  function pickFileForResume(session) {
    const input = document.createElement('input');
    input.type = 'file';
    input.hidden = true;
    input.accept = 'video/*,.mp4,.m4v,.mkv,.mov,.webm,.flv,.ts,.avi,.wmv,.mpg,.mpeg';
    document.body.appendChild(input);
    input.addEventListener('change', function () {
      const file = input.files && input.files[0];
      input.remove();
      if (!file) return;
      if (file.name !== session.filename || file.size !== session.total_size) {
        CD.toast('请选择同一个文件：' + session.filename + '（' + formatBytes(session.total_size) + '）', 'error', 5800);
        return;
      }
      queue.push({
        key: 'q' + (++queueSeq),
        uploadKey: session.upload_key,
        sessionId: session.id,
        existing: session,
        file: file,
        name: file.name,
        size: file.size,
        title: stripExt(file.name).slice(0, 200),
        status: 'waiting',
        percent: 0,
        received: (session.received_chunks || []).length,
        totalChunks: session.total_chunks,
        error: '',
        cancelRequested: false
      });
      renderQueue();
      renderResume();
      processQueue();
    });
    input.click();
  }

  async function refreshResumeSessions() {
    try {
      const res = await CD.api('/api/courses/' + courseId + '/upload-sessions');
      resumeSessions = res.sessions || [];
    } catch (_err) {
      /* keep previous list */
    }
    renderResume();
  }

  /* ---------------------------------------------------------------- dropzone & file input */

  if (dropzone && fileInput) {
    dropzone.addEventListener('click', function () { fileInput.click(); });
    dropzone.addEventListener('keydown', function (event) {
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        fileInput.click();
      }
    });
    fileInput.addEventListener('change', function () {
      handleFiles(fileInput.files);
      fileInput.value = '';
    });
    ['dragenter', 'dragover'].forEach(function (name) {
      dropzone.addEventListener(name, function (event) {
        event.preventDefault();
        event.stopPropagation();
        dropzone.classList.add('is-dragover');
      });
    });
    dropzone.addEventListener('dragleave', function (event) {
      if (!dropzone.contains(event.relatedTarget)) dropzone.classList.remove('is-dragover');
    });
    dropzone.addEventListener('drop', function (event) {
      event.preventDefault();
      event.stopPropagation();
      dropzone.classList.remove('is-dragover');
      if (event.dataTransfer && event.dataTransfer.files) handleFiles(event.dataTransfer.files);
    });
    window.addEventListener('dragover', function (event) {
      if (event.dataTransfer && Array.from(event.dataTransfer.types || []).indexOf('Files') >= 0) event.preventDefault();
    });
    window.addEventListener('drop', function (event) {
      if (event.dataTransfer && Array.from(event.dataTransfer.types || []).indexOf('Files') >= 0) event.preventDefault();
    });
  }

  /* ---------------------------------------------------------------- episode list: edit / delete / retry / move */

  function pad2(n) {
    return n < 10 ? '0' + n : String(n);
  }

  function updateOrderUi() {
    if (!listEl) return;
    const rows = Array.from(listEl.querySelectorAll('.em-item'));
    rows.forEach(function (row, index) {
      const num = row.querySelector('.em-index');
      if (num) num.textContent = pad2(index + 1);
      const up = row.querySelector('.btn-move-up');
      const down = row.querySelector('.btn-move-down');
      if (up) up.disabled = index === 0;
      if (down) down.disabled = index === rows.length - 1;
    });
  }

  async function saveOrder() {
    orderDirty = true;
    if (orderSaving) return;
    orderSaving = true;
    let failed = false;
    while (orderDirty) {
      orderDirty = false;
      updateOrderUi();
      const ids = Array.from(listEl.querySelectorAll('.em-item')).map(function (row) { return Number(row.dataset.episodeId); });
      try {
        await CD.api('/api/courses/' + courseId + '/episodes/reorder', { method: 'POST', json: { episode_ids: ids } });
      } catch (err) {
        failed = true;
        orderDirty = false;
        CD.toast(err && err.message ? err.message : '保存顺序失败', 'error');
        window.setTimeout(function () { window.location.reload(); }, 1000);
      }
    }
    orderSaving = false;
    if (!failed) CD.toast('剧集顺序已保存', 'success', 2200);
  }

  function cleanupDrag() {
    if (dragRow) dragRow.classList.remove('is-dragging');
    dragRow = null;
    dragAllowed = false;
    if (listEl) {
      listEl.querySelectorAll('.is-drop-target').forEach(function (el) { el.classList.remove('is-drop-target'); });
    }
  }

  if (listEl) {
    listEl.addEventListener('pointerdown', function (event) {
      if (event.target.closest('.em-grip')) dragAllowed = true;
    });
    document.addEventListener('pointerup', function () { window.setTimeout(function () { dragAllowed = false; }, 0); });

    listEl.addEventListener('dragstart', function (event) {
      const row = event.target.closest ? event.target.closest('.em-item') : null;
      if (!row || !dragAllowed) {
        event.preventDefault();
        return;
      }
      dragRow = row;
      row.classList.add('is-dragging');
      if (event.dataTransfer) {
        event.dataTransfer.effectAllowed = 'move';
        try { event.dataTransfer.setData('text/plain', row.dataset.episodeId); } catch (_err) { /* ignore */ }
      }
    });

    listEl.addEventListener('dragover', function (event) {
      if (!dragRow) return;
      event.preventDefault();
      if (event.dataTransfer) event.dataTransfer.dropEffect = 'move';
      const target = event.target.closest ? event.target.closest('.em-item') : null;
      listEl.querySelectorAll('.is-drop-target').forEach(function (el) { if (el !== target) el.classList.remove('is-drop-target'); });
      if (target && target !== dragRow) target.classList.add('is-drop-target');
    });

    listEl.addEventListener('dragleave', function (event) {
      if (event.target.classList && event.target.classList.contains('em-item')) event.target.classList.remove('is-drop-target');
    });

    listEl.addEventListener('drop', function (event) {
      if (!dragRow) return;
      event.preventDefault();
      const target = event.target.closest ? event.target.closest('.em-item') : null;
      if (target && target !== dragRow) {
        const rect = target.getBoundingClientRect();
        const after = event.clientY > rect.top + rect.height / 2;
        if (after) target.after(dragRow);
        else target.before(dragRow);
      }
      cleanupDrag();
      saveOrder();
    });

    listEl.addEventListener('dragend', cleanupDrag);

    listEl.addEventListener('click', async function (event) {
      const editBtn = event.target.closest('.btn-edit-episode');
      if (editBtn) {
        document.getElementById('edit-episode-id').value = editBtn.dataset.id;
        document.getElementById('edit-episode-name').value = editBtn.dataset.title || '';
        document.getElementById('edit-episode-desc').value = editBtn.dataset.description || '';
        CD.openDialog(editDialog);
        window.setTimeout(function () { document.getElementById('edit-episode-name').focus(); }, 30);
        return;
      }

      const moveUp = event.target.closest('.btn-move-up');
      if (moveUp) {
        const row = moveUp.closest('.em-item');
        const prev = row ? row.previousElementSibling : null;
        if (prev && prev.classList.contains('em-item')) {
          row.parentNode.insertBefore(row, prev);
          saveOrder();
        }
        return;
      }
      const moveDown = event.target.closest('.btn-move-down');
      if (moveDown) {
        const row = moveDown.closest('.em-item');
        const next = row ? row.nextElementSibling : null;
        if (next && next.classList.contains('em-item')) {
          row.parentNode.insertBefore(next, row);
          saveOrder();
        }
        return;
      }

      const retryBtn = event.target.closest('.btn-retry-episode');
      if (retryBtn) {
        const id = Number(retryBtn.dataset.id);
        retryBtn.disabled = true;
        try {
          await CD.api('/api/episodes/' + id + '/retry', { method: 'POST', json: {} });
          const local = stateMap.get(id) || { id: id };
          local.status = 'queued';
          local.status_message = '';
          stateMap.set(id, local);
          const row = listEl.querySelector('.em-item[data-episode-id="' + id + '"]');
          if (row) updateRow(row, local);
          CD.toast('已重新加入处理队列', 'success');
          startPolling();
        } catch (err) {
          CD.toast(err && err.message ? err.message : '重试失败', 'error');
          retryBtn.disabled = false;
        }
        return;
      }

      const deleteBtn = event.target.closest('.btn-delete-episode');
      if (deleteBtn) {
        const id = Number(deleteBtn.dataset.id);
        const title = deleteBtn.dataset.title || '这一集';
        const ok = await CD.confirm({
          title: '删除剧集',
          message: '确定删除《' + title + '》吗？这一集的观看进度也会一并删除，媒体文件会进入回收站保留一段时间。',
          okLabel: '删除剧集'
        });
        if (!ok) return;
        deleteBtn.disabled = true;
        try {
          await CD.api('/api/episodes/' + id + '/delete', { method: 'POST', json: {} });
          CD.toast('剧集已删除', 'success');
          window.setTimeout(function () { window.location.reload(); }, 650);
        } catch (err) {
          CD.toast(err && err.message ? err.message : '删除失败', 'error');
          deleteBtn.disabled = false;
        }
      }
    });
  }

  if (editForm) {
    editForm.addEventListener('submit', async function (event) {
      event.preventDefault();
      const id = Number(document.getElementById('edit-episode-id').value);
      const title = document.getElementById('edit-episode-name').value.trim();
      const description = document.getElementById('edit-episode-desc').value.trim();
      if (!title) {
        CD.toast('剧集标题不能为空', 'error');
        return;
      }
      const submitBtn = editForm.querySelector('button[type="submit"]');
      if (submitBtn) submitBtn.disabled = true;
      try {
        const res = await CD.api('/api/episodes/' + id + '/edit', { method: 'POST', json: { title: title, description: description } });
        const row = listEl ? listEl.querySelector('.em-item[data-episode-id="' + id + '"]') : null;
        if (row) {
          const titleEl = row.querySelector('.em-title');
          if (titleEl) titleEl.textContent = res.episode.title;
          const editBtn = row.querySelector('.btn-edit-episode');
          if (editBtn) {
            editBtn.dataset.title = res.episode.title;
            editBtn.dataset.description = res.episode.description || '';
          }
          const delBtn = row.querySelector('.btn-delete-episode');
          if (delBtn) delBtn.dataset.title = res.episode.title;
        }
        CD.closeDialog(editDialog);
        CD.toast('剧集信息已保存', 'success');
      } catch (err) {
        CD.toast(err && err.message ? err.message : '保存失败', 'error');
      } finally {
        if (submitBtn) submitBtn.disabled = false;
      }
    });
  }

  /* ---------------------------------------------------------------- status polling */

  function statusLabel(ep) {
    switch (ep.status) {
      case 'ready': return '可播放' + (ep.height ? ' · ' + ep.height + 'p' : '');
      case 'failed': return '处理失败';
      case 'uploading': return '上传中';
      case 'queued': return '等待处理';
      case 'processing': return '处理中';
      default: return ep.status || '';
    }
  }

  function updateRow(row, ep) {
    row.dataset.status = ep.status;
    const titleRow = row.querySelector('.em-title-row');
    if (titleRow) {
      let chip = titleRow.querySelector('.status-chip');
      if (!chip) {
        chip = document.createElement('span');
        titleRow.appendChild(chip);
      }
      chip.className = 'status-chip status-' + ep.status;
      chip.textContent = statusLabel(ep);
    }
    const main = row.querySelector('.em-main');
    if (main) {
      let errEl = main.querySelector('.em-error');
      const showError = ep.status === 'failed' && ep.status_message;
      if (showError) {
        if (!errEl) {
          errEl = document.createElement('div');
          errEl.className = 'em-error';
          errEl.dataset.errorFor = String(ep.id);
          const mark = document.createElement('span');
          mark.className = 'em-err-mark';
          mark.textContent = '!';
          const text = document.createElement('span');
          errEl.appendChild(mark);
          errEl.appendChild(text);
          main.appendChild(errEl);
        }
        errEl.hidden = false;
        const textSpan = errEl.querySelector('span:last-child');
        if (textSpan) textSpan.textContent = ep.status_message;
      } else if (errEl) {
        errEl.hidden = true;
      }
    }
    const retryBtn = row.querySelector('.btn-retry-episode');
    if (retryBtn) retryBtn.hidden = ep.status !== 'failed';
  }

  function reconcileState(episodes) {
    if (!episodes) return;
    episodes.forEach(function (ep) {
      const prev = stateMap.get(ep.id);
      const prevStatus = prev ? prev.status : null;
      const prevMessage = prev ? (prev.status_message || '') : '';
      stateMap.set(ep.id, {
        id: ep.id,
        status: ep.status,
        title: ep.title,
        status_message: ep.status_message || '',
        height: ep.height
      });
      const row = listEl ? listEl.querySelector('.em-item[data-episode-id="' + ep.id + '"]') : null;
      if (!row) {
        if (prevStatus === null) startPolling();
        return;
      }
      if (prevStatus !== ep.status || prevMessage !== (ep.status_message || '') || prev.height !== ep.height) {
        updateRow(row, ep);
      }
      if (prevStatus && prevStatus !== 'ready' && ep.status === 'ready' && !readyToastShown.has(ep.id)) {
        readyToastShown.add(ep.id);
        CD.toast('有剧集处理完成，刷新页面即可在学习页观看', 'success', 5200);
      }
    });
  }

  async function pollOnce() {
    pollTimer = null;
    try {
      const res = await CD.api('/api/courses/' + courseId + '/manage-state');
      reconcileState(res.episodes || []);
    } catch (_err) {
      /* transient polling errors are ignored; retried below while work remains */
    }
    const anyActive = Array.from(stateMap.values()).some(function (ep) {
      return ep.status === 'uploading' || ep.status === 'queued' || ep.status === 'processing';
    }) || queue.some(function (item) {
      return item.status === 'uploading' || item.status === 'waiting' || item.status === 'completing';
    });
    if (anyActive) {
      if (!pollTimer) pollTimer = window.setTimeout(pollOnce, 2500);
    } else if (resumeSessions.length) {
      refreshResumeSessions();
    }
  }

  function startPolling() {
    if (pollTimer) return;
    pollTimer = window.setTimeout(pollOnce, 800);
  }

  /* ---------------------------------------------------------------- boot */

  renderQueue();
  renderResume();
  refreshResumeSessions().then(function () {
    const anyActive = Array.from(stateMap.values()).some(function (ep) {
      return ep.status === 'uploading' || ep.status === 'queued' || ep.status === 'processing';
    });
    if (anyActive) startPolling();
  });
})();
