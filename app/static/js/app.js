(function () {
  'use strict';

  const csrfMeta = document.querySelector('meta[name="csrf-token"]');
  const csrfToken = csrfMeta ? csrfMeta.content : '';

  class ApiError extends Error {
    constructor(message, status, data) {
      super(message);
      this.name = 'ApiError';
      this.status = status || 0;
      this.data = data || null;
    }
  }

  async function api(url, options) {
    const opts = Object.assign({ method: 'GET', credentials: 'same-origin' }, options || {});
    const headers = Object.assign({ Accept: 'application/json' }, opts.headers || {});
    if (Object.prototype.hasOwnProperty.call(opts, 'json')) {
      opts.body = JSON.stringify(opts.json);
      delete opts.json;
      headers['Content-Type'] = 'application/json';
    }
    if (opts.body && typeof opts.body === 'string' && !headers['Content-Type'] && !(opts.body instanceof FormData)) {
      headers['Content-Type'] = 'application/json';
    }
    if (opts.method && opts.method.toUpperCase() !== 'GET' && csrfToken) {
      headers['X-CSRF-Token'] = csrfToken;
    }
    opts.headers = headers;

    let response;
    try {
      response = await fetch(url, opts);
    } catch (_err) {
      throw new ApiError('网络连接失败，请检查网络后重试', 0);
    }
    let data = null;
    const contentType = response.headers.get('content-type') || '';
    if (contentType.includes('application/json')) {
      try {
        data = await response.json();
      } catch (_err) {
        data = null;
      }
    }
    if (!response.ok || (data && data.ok === false)) {
      let message = data && data.error ? data.error : '请求失败（HTTP ' + response.status + '）';
      if (response.status === 401 && !data) message = '登录已过期，请重新登录';
      throw new ApiError(message, response.status, data);
    }
    return data;
  }

  function toast(message, type, duration) {
    const root = document.getElementById('toast-root');
    if (!root) return;
    const el = document.createElement('div');
    el.className = 'cd-toast is-' + (type || 'info');
    el.setAttribute('role', 'status');
    el.textContent = message;
    root.appendChild(el);
    const ms = duration || (type === 'error' ? 5200 : 3600);
    window.setTimeout(function () {
      el.classList.add('is-leaving');
      window.setTimeout(function () { el.remove(); }, 230);
    }, ms);
  }

  function openDialog(target) {
    const dialog = typeof target === 'string' ? document.getElementById(target) : target;
    if (!dialog) return null;
    if (typeof dialog.showModal === 'function') {
      if (!dialog.open) dialog.showModal();
    } else {
      dialog.setAttribute('open', '');
    }
    return dialog;
  }

  function closeDialog(target) {
    const dialog = typeof target === 'string' ? document.getElementById(target) : target;
    if (!dialog) return;
    if (typeof dialog.close === 'function') {
      if (dialog.open) dialog.close();
    } else {
      dialog.removeAttribute('open');
    }
  }

  function readJSON(id) {
    const el = document.getElementById(id);
    if (!el) return null;
    try {
      return JSON.parse(el.textContent || 'null');
    } catch (_err) {
      return null;
    }
  }

  function pad2(n) {
    return n < 10 ? '0' + n : String(n);
  }

  function formatTime(seconds) {
    const total = Math.max(0, Math.floor(Number(seconds) || 0));
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = total % 60;
    return h > 0 ? h + ':' + pad2(m) + ':' + pad2(s) : pad2(m) + ':' + pad2(s);
  }

  function formatDurationCn(seconds) {
    const total = Number(seconds) || 0;
    if (total <= 0) return '0 分钟';
    if (total < 60) return Math.max(1, Math.round(total)) + ' 秒';
    const minutes = Math.round(total / 60);
    if (minutes < 60) return minutes + ' 分钟';
    const h = Math.floor(minutes / 60);
    const m = minutes % 60;
    return m === 0 ? h + ' 小时' : h + ' 小时 ' + m + ' 分钟';
  }

  /* ---------------------------------------------------------------- confirm dialog */

  let confirmDialog = null;
  let pendingForm = null;
  let confirmResolver = null;

  function settleConfirm(accepted) {
    const form = pendingForm;
    const resolver = confirmResolver;
    pendingForm = null;
    confirmResolver = null;
    if (resolver) resolver(Boolean(accepted));
    if (accepted && form) form.submit();
  }

  function ensureConfirmDialog() {
    if (confirmDialog) return confirmDialog;
    confirmDialog = document.createElement('dialog');
    confirmDialog.className = 'cd-dialog';
    confirmDialog.id = 'confirm-dialog';
    confirmDialog.innerHTML =
      '<div class="cd-dialog-head">' +
      '<h2 class="h3 mb-0" id="confirm-dialog-title">确认操作</h2>' +
      '<button type="button" class="btn-close" data-confirm-cancel aria-label="关闭"></button>' +
      '</div>' +
      '<div class="cd-dialog-body">' +
      '<p class="cd-dialog-message" id="confirm-dialog-message"></p>' +
      '<div class="cd-dialog-actions">' +
      '<button type="button" class="btn btn-outline-secondary" data-confirm-cancel>取消</button>' +
      '<button type="button" class="btn btn-danger" id="confirm-dialog-ok">确认</button>' +
      '</div></div>';
    document.body.appendChild(confirmDialog);
    confirmDialog.addEventListener('click', function (event) {
      if (event.target === confirmDialog || event.target.closest('[data-confirm-cancel]')) {
        if (confirmDialog.open) closeDialog(confirmDialog);
        settleConfirm(false);
      }
    });
    confirmDialog.addEventListener('cancel', function () {
      settleConfirm(false);
    });
    confirmDialog.querySelector('#confirm-dialog-ok').addEventListener('click', function () {
      const accepted = true;
      if (confirmDialog.open) closeDialog(confirmDialog);
      settleConfirm(accepted);
    });
    return confirmDialog;
  }

  function confirmAction(options) {
    const opts = options || {};
    return new Promise(function (resolve) {
      const dialog = ensureConfirmDialog();
      pendingForm = null;
      confirmResolver = resolve;
      dialog.querySelector('#confirm-dialog-title').textContent = opts.title || '确认操作';
      dialog.querySelector('#confirm-dialog-message').textContent = opts.message || '';
      const ok = dialog.querySelector('#confirm-dialog-ok');
      ok.textContent = opts.okLabel || '确认';
      ok.className = 'btn ' + (opts.danger === false ? 'btn-primary' : 'btn-danger');
      openDialog(dialog);
    });
  }

  document.addEventListener('submit', function (event) {
    const form = event.target;
    if (!(form instanceof HTMLFormElement)) return;
    if (!form.dataset.confirm) return;
    if (form.dataset.confirmed === '1') {
      delete form.dataset.confirmed;
      return;
    }
    event.preventDefault();
    const dialog = ensureConfirmDialog();
    pendingForm = form;
    confirmResolver = null;
    dialog.querySelector('#confirm-dialog-title').textContent = form.dataset.confirmTitle || '确认操作';
    dialog.querySelector('#confirm-dialog-message').textContent = form.dataset.confirm;
    const ok = dialog.querySelector('#confirm-dialog-ok');
    ok.textContent = form.dataset.confirmOk || '确认';
    ok.className = 'btn btn-danger';
    openDialog(dialog);
  });

  /* ---------------------------------------------------------------- global click helpers */

  document.addEventListener('click', function (event) {
    const opener = event.target.closest('[data-open-dialog]');
    if (opener) {
      event.preventDefault();
      openDialog(opener.dataset.openDialog);
      return;
    }
    const closer = event.target.closest('[data-close-dialog]');
    if (closer) {
      event.preventDefault();
      closeDialog(closer.closest('dialog'));
      return;
    }
    const flashClose = event.target.closest('[data-dismiss-flash]');
    if (flashClose) {
      dismissFlash(flashClose.closest('.flash'));
      return;
    }
    const stepBtn = event.target.closest('.num-btn[data-step]');
    if (stepBtn) {
      const wrap = stepBtn.closest('.number-input');
      const input = wrap ? wrap.querySelector('input[type="number"]') : null;
      if (!input) return;
      const step = Number(stepBtn.dataset.step) || 1;
      const min = input.min !== '' ? Number(input.min) : -Infinity;
      const max = input.max !== '' ? Number(input.max) : Infinity;
      let value = Number(input.value) || 0;
      value = Math.min(max, Math.max(min, value + step));
      input.value = String(value);
      input.dispatchEvent(new Event('change', { bubbles: true }));
      return;
    }
    if (event.target instanceof HTMLDialogElement && event.target.classList.contains('cd-dialog')) {
      closeDialog(event.target);
    }
  });

  document.addEventListener('keydown', function (event) {
    if (event.key !== 'Escape') return;
    const open = document.querySelectorAll('dialog.cd-dialog[open]');
    open.forEach(function (dialog) {
      if (!dialog.querySelector('[data-confirm-cancel]') && dialog.id !== 'confirm-dialog') closeDialog(dialog);
    });
  });

  /* ---------------------------------------------------------------- flashes */

  function dismissFlash(el) {
    if (!el || el.classList.contains('is-leaving')) return;
    el.classList.add('is-leaving');
    window.setTimeout(function () { el.remove(); }, 240);
  }

  document.querySelectorAll('[data-flash]').forEach(function (el) {
    const isError = el.classList.contains('flash-error');
    window.setTimeout(function () { dismissFlash(el); }, isError ? 9500 : 6500);
  });

  /* ---------------------------------------------------------------- hash-opened dialogs */

  function openFromHash() {
    if (window.location.hash === '#create') {
      const dialog = document.getElementById('create-course-dialog');
      if (dialog) openDialog(dialog);
    }
  }
  window.addEventListener('hashchange', openFromHash);
  openFromHash();

  window.CD = {
    csrfToken: csrfToken,
    api: api,
    ApiError: ApiError,
    toast: toast,
    confirm: confirmAction,
    openDialog: openDialog,
    closeDialog: closeDialog,
    readJSON: readJSON,
    formatTime: formatTime,
    formatDurationCn: formatDurationCn
  };
})();
