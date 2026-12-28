(function () {
  'use strict';

  const data = window.CD && CD.readJSON('settings-data');
  if (!data) return;

  const tokenForm = document.getElementById('token-form');
  const tokenName = document.getElementById('token-name');
  const createBtn = document.getElementById('btn-create-token');
  const tokenList = document.getElementById('token-list');
  const tokenDialog = document.getElementById('token-dialog');
  const tokenValue = document.getElementById('new-token-value');
  const tokenExample = document.getElementById('new-token-example');
  const copyBtn = document.getElementById('btn-copy-token');
  const doneBtn = document.getElementById('btn-token-done');
  const testBtn = document.getElementById('btn-test-reminder');

  function copyText(text) {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      return navigator.clipboard.writeText(text);
    }
    return new Promise(function (resolve, reject) {
      try {
        const area = document.createElement('textarea');
        area.value = text;
        area.setAttribute('readonly', '');
        area.style.position = 'fixed';
        area.style.opacity = '0';
        document.body.appendChild(area);
        area.select();
        const ok = document.execCommand('copy');
        area.remove();
        if (ok) resolve();
        else reject(new Error('copy failed'));
      } catch (err) {
        reject(err);
      }
    });
  }

  function showTokenDialog(token) {
    if (!tokenDialog) return;
    tokenValue.textContent = token;
    tokenExample.textContent =
      '[server]\n' +
      'url = "' + (data.site_url || '') + '"\n' +
      'token = "' + token + '"\n' +
      '# 其余选项见 downloader/config.example.toml';
    CD.openDialog(tokenDialog);
  }

  if (tokenDialog) {
    tokenDialog.addEventListener('cancel', function (event) {
      event.preventDefault();
    });
  }
  if (copyBtn) {
    copyBtn.addEventListener('click', function () {
      copyText(tokenValue.textContent || '').then(function () {
        CD.toast('Token 已复制到剪贴板', 'success');
      }).catch(function () {
        CD.toast('复制失败，请手动选中复制', 'error');
      });
    });
  }
  if (doneBtn) {
    doneBtn.addEventListener('click', function () {
      window.location.reload();
    });
  }

  if (tokenForm) {
    tokenForm.addEventListener('submit', async function (event) {
      event.preventDefault();
      const name = tokenName.value.trim();
      if (!name) {
        CD.toast('请填写 Token 名称', 'error');
        tokenName.focus();
        return;
      }
      createBtn.disabled = true;
      try {
        const res = await CD.api('/api/tokens', { method: 'POST', json: { name: name } });
        tokenName.value = '';
        showTokenDialog(res.token);
      } catch (err) {
        CD.toast(err && err.message ? err.message : '生成 Token 失败', 'error');
      } finally {
        createBtn.disabled = false;
      }
    });
  }

  if (tokenList) {
    tokenList.addEventListener('click', async function (event) {
      const button = event.target.closest('.btn-revoke-token');
      if (!button) return;
      const id = button.dataset.id;
      const name = button.dataset.name || '这个 Token';
      const ok = await CD.confirm({
        title: '撤销上传 Token',
        message: '确定撤销「' + name + '」吗？使用它的下载器将无法再上传，已经导入的课程不受影响。',
        okLabel: '撤销 Token'
      });
      if (!ok) return;
      button.disabled = true;
      try {
        await CD.api('/api/tokens/' + id + '/revoke', { method: 'POST', json: {} });
        const row = button.closest('.token-item');
        if (row) row.remove();
        const remaining = tokenList.querySelectorAll('.token-item[data-token-id]').length;
        const badge = document.getElementById('token-count-badge');
        if (badge) badge.textContent = remaining + ' 个有效';
        const jumpBadge = document.getElementById('jump-token-badge');
        if (jumpBadge) jumpBadge.textContent = remaining + ' 个有效';
        if (!remaining) {
          const empty = document.createElement('div');
          empty.className = 'empty-inline';
          empty.textContent = '还没有上传 Token。生成后即可用下载器导入本地视频。';
          tokenList.appendChild(empty);
        }
        CD.toast('Token 已撤销', 'success');
      } catch (err) {
        CD.toast(err && err.message ? err.message : '撤销失败', 'error');
        button.disabled = false;
      }
    });
  }

  if (testBtn) {
    testBtn.addEventListener('click', async function () {
      const original = testBtn.textContent;
      testBtn.disabled = true;
      testBtn.textContent = '发送中…';
      try {
        const res = await CD.api('/api/reminders/test', { method: 'POST', json: {} });
        CD.toast(res.message || '测试消息已发送', 'success');
      } catch (err) {
        CD.toast(err && err.message ? err.message : '发送测试提醒失败', 'error', 6000);
      } finally {
        testBtn.textContent = original;
        testBtn.disabled = false;
      }
    });
  }
})();
