(function () {
  'use strict';

  const btn = document.getElementById('btn-clockin');
  if (!btn) return;

  const originalHTML = btn.innerHTML;
  let busy = false;

  btn.addEventListener('click', async function () {
    if (busy) return;
    const ok = await CD.confirm({
      title: '确认打卡',
      message: '确认现在向考勤系统提交打卡吗？打卡地点：逗号立方购物公园（内勤）。提交后无法撤销。',
      okLabel: '确认打卡',
      danger: false
    });
    if (!ok) return;

    busy = true;
    btn.disabled = true;
    btn.textContent = '打卡中…';
    try {
      const res = await CD.api('/api/clockin', { method: 'POST', json: {} });
      CD.toast(res.message || '打卡成功', 'success');
    } catch (err) {
      CD.toast(err && err.message ? err.message : '打卡失败，请稍后重试', 'error', 6000);
    } finally {
      busy = false;
      btn.disabled = false;
      btn.innerHTML = originalHTML;
    }
  });
})();
