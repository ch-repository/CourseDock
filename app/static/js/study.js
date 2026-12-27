(function () {
  'use strict';

  const data = window.CD && CD.readJSON('study-data');
  const video = document.getElementById('video');
  if (!data || !video) return;

  const shell = document.getElementById('player-shell');
  const loadingEl = document.getElementById('player-loading');
  const loadingText = loadingEl ? loadingEl.querySelector('span:last-child') : null;
  const bigPlay = document.getElementById('player-big-play');
  const resumeChip = document.getElementById('player-resume');
  const tapFeedback = document.getElementById('player-tap-feedback');
  const tapFeedbackIcon = document.getElementById('player-tap-icon');
  const tapFeedbackLabel = document.getElementById('player-tap-label');
  const errorEl = document.getElementById('player-error');
  const errorText = document.getElementById('player-error-text');
  const retryBtn = document.getElementById('btn-player-retry');
  const endcard = document.getElementById('player-endcard');
  const endcardNote = document.getElementById('endcard-note');
  const btnReplay = document.getElementById('btn-replay');
  const btnNext = document.getElementById('btn-next-episode');
  const controls = document.getElementById('player-controls');
  const progressEl = document.getElementById('pc-progress');
  const bufferedEl = document.getElementById('pc-buffered');
  const playedEl = document.getElementById('pc-played');
  const thumbEl = document.getElementById('pc-thumb');
  const tooltipEl = document.getElementById('pc-tooltip');
  const pcPlay = document.getElementById('pc-play');
  const pcPlayIcon = document.getElementById('pc-play-icon');
  const pcBack = document.getElementById('pc-back');
  const pcForward = document.getElementById('pc-forward');
  const pcMute = document.getElementById('pc-mute');
  const pcVolumeIcon = document.getElementById('pc-volume-icon');
  const pcCurrent = document.getElementById('pc-current');
  const pcDuration = document.getElementById('pc-duration');
  const speedBtn = document.getElementById('pc-speed-btn');
  const speedMenu = document.getElementById('pc-speed-menu');
  const fullscreenBtn = document.getElementById('pc-fullscreen');
  const playerNow = document.getElementById('player-now-title');
  const kicker = document.getElementById('episode-kicker');
  const epTitle = document.getElementById('episode-title');
  const epDesc = document.getElementById('episode-desc');
  const btnComplete = document.getElementById('btn-toggle-complete');
  const btnSkip = document.getElementById('btn-toggle-skip');
  const playlistEl = document.getElementById('playlist');
  const progressFill = document.getElementById('course-progress-fill');
  const progressText = document.getElementById('course-progress-text');
  const summaryText = document.getElementById('course-summary-text');

  const SEEK_STEP = 10;
  const HEARTBEAT_MS = 10000;
  const TAP_DELAY = 300;
  const TAP_SLOP = 12;
  const svg = function (size, inner) {
    return '<svg class="icon" width="' + size + '" height="' + size + '" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + inner + '</svg>';
  };
  const ICON_PLAY = svg(21, '<path d="M8 5.2v13.6L19 12z" fill="currentColor" stroke="none"/>');
  const ICON_PAUSE = svg(21, '<path d="M8 5v14M16 5v14"/>');
  const ICON_VOLUME = svg(19, '<path d="M4 9.5v5h3.5L12 18.5v-13L7.5 9.5z"/><path d="M15.5 9a4.2 4.2 0 0 1 0 6M18 6.5a8 8 0 0 1 0 11"/>');
  const ICON_MUTE = svg(19, '<path d="M4 9.5v5h3.5L12 18.5v-13L7.5 9.5z"/><path d="M16 9.5l5 5M21 9.5l-5 5"/>');
  const ICON_CHECK_CIRCLE = svg(18, '<circle cx="12" cy="12" r="9"/><path d="M8 12.3l2.7 2.7L16 9.5"/>');
  const ICON_PLAY_SMALL = svg(13, '<path d="M8 5.2v13.6L19 12z" fill="currentColor" stroke="none"/>');

  const episodes = data.episodes.map(function (ep) { return Object.assign({}, ep); });
  const episodeById = new Map(episodes.map(function (ep) { return [ep.id, ep]; }));

  const state = {
    courseTitle: data.course_title,
    currentId: null,
    summary: data.summary || {},
    speed: 1,
    autoplayNext: false,
    loading: false,
    ended: false,
    saving: null,
    lastSaveAt: 0,
    idleTimer: 0,
    resumeTimer: 0,
    seekSaveTimer: 0,
    watchPending: 0,
    watchLastT: null
  };

  let dragState = null;
  let tapStart = null;
  let lastTap = null;
  let singleTapTimer = 0;
  let tapFeedbackTimer = 0;

  function currentEpisode() {
    return state.currentId ? episodeById.get(state.currentId) || null : null;
  }

  function effectiveDuration() {
    const d = video.duration;
    if (Number.isFinite(d) && d > 0) return d;
    const ep = currentEpisode();
    return ep && Number.isFinite(ep.duration) ? ep.duration : 0;
  }

  function getNextEpisode() {
    const idx = episodes.findIndex(function (ep) { return ep.id === state.currentId; });
    return idx >= 0 && idx + 1 < episodes.length ? episodes[idx + 1] : null;
  }

  /* ---------------------------------------------------------------- UI helpers */

  function showLoading(text) {
    if (loadingText) loadingText.textContent = text || '正在加载视频…';
    if (loadingEl) loadingEl.hidden = false;
    shell.classList.add('is-loading');
  }

  function hideLoading() {
    if (loadingEl) loadingEl.hidden = true;
    shell.classList.remove('is-loading');
  }

  function showResume(text) {
    if (!resumeChip) return;
    resumeChip.textContent = text;
    resumeChip.hidden = false;
    window.clearTimeout(state.resumeTimer);
    state.resumeTimer = window.setTimeout(function () { resumeChip.hidden = true; }, 4500);
  }

  function setPlayIcon(playing) {
    if (pcPlayIcon) pcPlayIcon.innerHTML = playing ? ICON_PAUSE : ICON_PLAY;
    if (pcPlay) pcPlay.setAttribute('aria-label', playing ? '暂停' : '播放');
  }

  function updateVolumeIcon() {
    if (pcVolumeIcon) pcVolumeIcon.innerHTML = video.muted || video.volume === 0 ? ICON_MUTE : ICON_VOLUME;
    if (pcMute) pcMute.setAttribute('aria-label', video.muted ? '取消静音' : '静音');
  }

  function markActive() {
    shell.classList.remove('is-idle');
    window.clearTimeout(state.idleTimer);
    if (!video.paused && !state.ended) {
      state.idleTimer = window.setTimeout(function () {
        if (!video.paused && !state.ended && !dragState && speedMenu && speedMenu.hidden) {
          shell.classList.add('is-idle');
        }
      }, 2600);
    }
  }

  function hideControls() {
    window.clearTimeout(state.idleTimer);
    shell.classList.add('is-idle');
  }

  function showTapFeedback(paused) {
    if (!tapFeedback) return;
    if (tapFeedbackIcon) tapFeedbackIcon.innerHTML = paused ? ICON_PAUSE : ICON_PLAY;
    if (tapFeedbackLabel) tapFeedbackLabel.textContent = paused ? '已暂停' : '播放中';
    tapFeedback.hidden = false;
    tapFeedback.classList.remove('is-visible');
    void tapFeedback.offsetWidth;
    tapFeedback.classList.add('is-visible');
    window.clearTimeout(tapFeedbackTimer);
    tapFeedbackTimer = window.setTimeout(function () {
      tapFeedback.classList.remove('is-visible');
      tapFeedbackTimer = window.setTimeout(function () { tapFeedback.hidden = true; }, 200);
    }, 700);
  }

  function handleVideoTap(x, y, wasIdle) {
    if (!currentEpisode()) return;
    const now = Date.now();
    if (lastTap && now - lastTap.t <= TAP_DELAY && Math.abs(x - lastTap.x) <= 32 && Math.abs(y - lastTap.y) <= 32) {
      lastTap = null;
      window.clearTimeout(singleTapTimer);
      singleTapTimer = 0;
      togglePlay();
      showTapFeedback(video.paused);
      return;
    }
    lastTap = { x: x, y: y, t: now };
    // 控件原本隐藏时 pointerdown 已立即显示，不再安排自动隐藏
    if (wasIdle) return;
    window.clearTimeout(singleTapTimer);
    singleTapTimer = window.setTimeout(function () {
      singleTapTimer = 0;
      lastTap = null;
      if (state.ended || shell.classList.contains('is-ended') || shell.classList.contains('is-loading')) return;
      if (shell.classList.contains('is-idle')) return;
      hideControls();
    }, TAP_DELAY);
  }

  function applySummary(summary) {
    if (!summary) return;
    state.summary = summary;
    if (progressFill) progressFill.style.width = Math.max(0, Math.min(100, Number(summary.percent) || 0)) + '%';
    if (progressText) progressText.textContent = (Number(summary.percent) || 0) + '%';
    if (summaryText) summaryText.textContent = '已完成 ' + summary.completed_count + '/' + summary.ready_count + ' 集';
  }

  function renderEpisodeButtons() {
    const ep = currentEpisode();
    if (!ep || !btnComplete || !btnSkip) return;
    btnComplete.textContent = ep.completed ? '取消完成标记' : '标记本集完成';
    btnComplete.classList.toggle('is-completed', Boolean(ep.completed));
    btnSkip.hidden = Boolean(ep.completed);
    btnSkip.textContent = ep.skipped ? '取消跳过' : '跳过本集';
    btnSkip.classList.toggle('is-skipped', Boolean(ep.skipped));
  }

  function refreshPlaylistState(ep) {
    if (!playlistEl) return;
    const item = playlistEl.querySelector('.pl-item[data-episode-id="' + ep.id + '"]');
    if (!item) return;
    const isActive = ep.id === state.currentId;
    item.classList.toggle('is-active', isActive);
    item.classList.toggle('is-completed', Boolean(ep.completed));
    item.classList.toggle('is-skipped', Boolean(ep.skipped && !ep.completed));
    item.setAttribute('aria-current', isActive ? 'true' : 'false');
    const bar = item.querySelector('.pl-progress > span');
    if (bar) bar.style.width = Math.max(0, Math.min(100, (Number(ep.ratio) || 0) * 100)) + '%';
    const meta = item.querySelector('.pl-meta');
    if (meta) {
      meta.textContent = CD.formatTime(ep.duration) + (ep.completed ? ' · 已完成' : (ep.skipped ? ' · 已跳过' : ''));
    }
    const stateEl = item.querySelector('.pl-state');
    if (stateEl) {
      if (ep.completed) stateEl.innerHTML = ICON_CHECK_CIRCLE;
      else if (ep.skipped) stateEl.innerHTML = '<span class="pl-skip">跳过</span>';
      else stateEl.innerHTML = ICON_PLAY_SMALL;
    }
  }

  function applyProgress(episodeId, p) {
    const ep = episodeById.get(episodeId);
    if (!ep || !p) return;
    const completed = Boolean(p.completed);
    ep.position = Number(p.position_seconds) || 0;
    ep.max_position = Number(p.max_position_seconds) || 0;
    ep.completed = completed;
    ep.completed_at = p.completed_at || null;
    ep.skipped = Boolean(p.skipped) && !completed;
    ep.skipped_at = p.skipped_at || null;
    ep.last_watched_at = p.last_watched_at || ep.last_watched_at || null;
    const duration = Number(ep.duration) || 0;
    ep.ratio = completed ? 1 : (duration > 0 ? Math.min(1, ep.max_position / duration) : 0);
    refreshPlaylistState(ep);
    if (state.currentId === episodeId) renderEpisodeButtons();
  }

  function renderEpisodeMeta(ep) {
    if (kicker) kicker.textContent = '第 ' + ep.index + ' 集 / 共 ' + episodes.length + ' 集';
    if (epTitle) epTitle.textContent = ep.title;
    if (epDesc) {
      if (ep.description) {
        epDesc.textContent = ep.description;
        epDesc.hidden = false;
      } else {
        epDesc.textContent = '';
        epDesc.hidden = true;
      }
    }
    if (playerNow) playerNow.textContent = '第 ' + ep.index + ' 集 · ' + ep.title;
    renderEpisodeButtons();
    const next = getNextEpisode();
    if (btnNext) {
      btnNext.hidden = !next;
      btnNext.textContent = next ? '下一集 · 第 ' + next.index + ' 集' : '';
    }
    if (endcardNote) {
      endcardNote.textContent = next ? '进度已保存，可以接着看下一集。' : '这已经是最后一集，今天的进度已保存。';
    }
  }

  function refreshPlaylist(activeId) {
    episodes.forEach(function (ep) {
      if (activeId !== undefined) {
        if (ep.id === activeId) state.currentId = activeId;
      }
      refreshPlaylistState(ep);
    });
    const active = playlistEl ? playlistEl.querySelector('.pl-item.is-active') : null;
    // 仅当目录自身是滚动容器（≥1200px 侧栏）时才滚动列表，避免窄屏加载时把整页滚离播放器
    const playlistScrolls = playlistEl && playlistEl.scrollHeight > playlistEl.clientHeight + 1;
    if (playlistScrolls && active && typeof active.scrollIntoView === 'function') {
      active.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    }
  }

  /* ---------------------------------------------------------------- progress bar */

  function clampRatio(value) {
    return Math.min(1, Math.max(0, value));
  }

  function renderProgress(overrideRatio) {
    const ep = currentEpisode();
    const duration = effectiveDuration();
    const current = Number.isFinite(video.currentTime) ? video.currentTime : 0;
    const ratio = overrideRatio !== undefined ? overrideRatio : (duration > 0 ? clampRatio(current / duration) : 0);
    const shownTime = overrideRatio !== undefined ? ratio * duration : current;
    if (playedEl) playedEl.style.width = (ratio * 100) + '%';
    if (thumbEl) thumbEl.style.left = (ratio * 100) + '%';
    if (pcCurrent) pcCurrent.textContent = CD.formatTime(shownTime);
    if (pcDuration) pcDuration.textContent = CD.formatTime(duration);
    if (progressEl) {
      progressEl.setAttribute('aria-valuenow', String(Math.round(ratio * 100)));
      progressEl.setAttribute('aria-valuetext', CD.formatTime(shownTime) + ' / ' + CD.formatTime(duration));
    }
  }

  function renderBuffered() {
    if (!bufferedEl) return;
    const duration = effectiveDuration();
    if (!duration || !video.buffered || !video.buffered.length) {
      bufferedEl.style.width = '0%';
      return;
    }
    let end = 0;
    const current = video.currentTime || 0;
    for (let i = 0; i < video.buffered.length; i += 1) {
      if (video.buffered.start(i) <= current + 0.5 && video.buffered.end(i) >= current - 0.5) {
        end = Math.max(end, video.buffered.end(i));
      }
    }
    if (end === 0) end = video.buffered.end(video.buffered.length - 1);
    bufferedEl.style.width = (clampRatio(end / duration) * 100) + '%';
  }

  function ratioFromClientX(clientX) {
    if (!progressEl) return 0;
    const rect = progressEl.getBoundingClientRect();
    if (rect.width <= 0) return 0;
    return clampRatio((clientX - rect.left) / rect.width);
  }

  function updateTooltip(clientX) {
    if (!tooltipEl || !progressEl) return;
    const ratio = ratioFromClientX(clientX);
    const rect = progressEl.getBoundingClientRect();
    tooltipEl.textContent = CD.formatTime(ratio * effectiveDuration());
    tooltipEl.style.left = Math.min(rect.width, Math.max(0, clientX - rect.left)) + 'px';
    tooltipEl.hidden = false;
  }

  /* ---------------------------------------------------------------- saving */

  function trackWatchTime() {
    const t = Number.isFinite(video.currentTime) ? video.currentTime : null;
    const playing = !video.paused && !video.ended && !state.ended && !state.loading;
    if (t !== null && playing && state.watchLastT !== null) {
      const rate = Number(video.playbackRate) || 1;
      const delta = t - state.watchLastT;
      if (delta > 0 && delta <= Math.max(2.5, 3 * rate)) {
        state.watchPending += delta / rate;
      }
    }
    state.watchLastT = playing ? t : null;
  }

  function takeWatchPending() {
    const seconds = Math.round(state.watchPending * 10) / 10;
    state.watchPending = 0;
    return seconds;
  }

  function saveProgress(options) {
    const opts = options || {};
    const ep = currentEpisode();
    if (!ep) return Promise.resolve(null);
    if (!opts.force && (state.loading || video.readyState < 1)) return Promise.resolve(null);
    const epId = ep.id;
    let position = opts.ended ? (effectiveDuration() || video.currentTime || 0) : (Number.isFinite(video.currentTime) ? video.currentTime : 0);
    position = Math.max(0, Number(position) || 0);
    const watched = takeWatchPending();
    const payload = { position: position };
    if (opts.ended) payload.ended = true;
    if (watched > 0) payload.watched = watched;
    state.lastSaveAt = Date.now();
    let accepted = false;

    const request = CD.api('/api/episodes/' + epId + '/progress', { method: 'POST', json: payload })
      .then(function (res) {
        if (res) {
          accepted = true;
          applyProgress(epId, res.progress);
          if (res.summary) applySummary(res.summary);
          if (res.just_completed && !opts.silent) CD.toast('这一集已标记为完成', 'success');
        }
        return res;
      })
      .catch(function (err) {
        if (watched > 0 && !accepted) state.watchPending += watched;
        if (err instanceof CD.ApiError && err.status === 401) {
          if (!state.authExpired) {
            state.authExpired = true;
            CD.toast('登录已过期，观看进度未能保存，请重新登录', 'error');
          }
        } else if (!opts.silent) {
          CD.toast(err.message || '保存观看进度失败', 'error');
        }
        return null;
      })
      .finally(function () {
        if (state.saving === request) state.saving = null;
      });
    state.saving = request;
    return request;
  }

  function flushCurrentProgress() {
    const ep = currentEpisode();
    if (!ep || state.loading || video.readyState < 1) return;
    if (state.ended) return;
    saveProgress({ silent: true, force: true });
  }

  function beaconProgress() {
    const ep = currentEpisode();
    if (!ep || state.loading || video.readyState < 1 || !Number.isFinite(video.currentTime)) return;
    const pos = video.currentTime;
    if (pos <= 0.5) return;
    const watched = takeWatchPending();
    const payload = { position: pos, csrf_token: CD.csrfToken };
    if (watched > 0) payload.watched = watched;
    const url = '/api/episodes/' + ep.id + '/progress';
    const body = JSON.stringify(payload);
    if (navigator.sendBeacon) {
      try {
        const blob = new Blob([body], { type: 'application/json' });
        if (navigator.sendBeacon(url, blob)) return;
      } catch (_err) { /* fall through to fetch */ }
    }
    try {
      fetch(url, {
        method: 'POST',
        credentials: 'same-origin',
        keepalive: true,
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': CD.csrfToken },
        body: body
      }).catch(function () {});
    } catch (_err) { /* ignore */ }
  }

  function scheduleSeekSave() {
    window.clearTimeout(state.seekSaveTimer);
    state.seekSaveTimer = window.setTimeout(function () {
      if (!state.loading && !video.ended) saveProgress({ silent: true });
    }, 450);
  }

  /* ---------------------------------------------------------------- episode loading */

  function loadEpisode(episodeId, options) {
    const opts = options || {};
    const ep = episodeById.get(Number(episodeId));
    if (!ep) return;

    if (state.currentId && state.currentId !== ep.id) flushCurrentProgress();

    state.currentId = ep.id;
    state.autoplayNext = Boolean(opts.autoplay);
    state.loading = true;
    state.ended = false;
    state.authExpired = false;
    window.clearTimeout(state.idleTimer);
    window.clearTimeout(state.resumeTimer);
    window.clearTimeout(state.seekSaveTimer);
    state.watchLastT = null;

    shell.classList.remove('is-playing', 'is-ended', 'is-idle');
    if (errorEl) errorEl.hidden = true;
    if (endcard) endcard.hidden = true;
    if (resumeChip) resumeChip.hidden = true;
    if (speedMenu) speedMenu.hidden = true;
    if (speedBtn) speedBtn.setAttribute('aria-expanded', 'false');
    if (tooltipEl) tooltipEl.hidden = true;
    setPlayIcon(false);
    showLoading('正在加载视频…');

    if (opts.updateHistory !== false) {
      const url = new URL(window.location.href);
      url.searchParams.set('ep', String(ep.id));
      const nextUrl = url.pathname + url.search + url.hash;
      if (opts.replace) window.history.replaceState({ ep: ep.id }, '', nextUrl);
      else window.history.pushState({ ep: ep.id }, '', nextUrl);
    }
    document.title = ep.title + ' · ' + state.courseTitle + ' · 自习坞';

    renderEpisodeMeta(ep);
    refreshPlaylist(ep.id);
    renderProgress(0);
    if (pcCurrent) pcCurrent.textContent = '00:00';
    if (pcDuration) pcDuration.textContent = CD.formatTime(ep.duration);
    if (bufferedEl) bufferedEl.style.width = '0%';

    video.pause();
    if (ep.poster_url) video.poster = ep.poster_url;
    else video.removeAttribute('poster');
    video.src = ep.video_url;
    video.load();
  }

  function tryPlay() {
    const promise = video.play();
    if (promise && typeof promise.catch === 'function') {
      promise.catch(function (err) {
        if (err && err.name === 'NotAllowedError') {
          state.autoplayNext = false;
        }
      });
    }
  }

  function togglePlay() {
    if (!currentEpisode()) return;
    if (state.ended || shell.classList.contains('is-ended')) {
      hideEndcard();
      try { video.currentTime = 0; } catch (_err) { /* ignore */ }
      renderProgress();
      saveProgress({ silent: true });
    }
    markActive();
    if (video.paused) tryPlay();
    else video.pause();
  }

  function hideEndcard() {
    state.ended = false;
    if (endcard) endcard.hidden = true;
    shell.classList.remove('is-ended');
  }

  function seekBy(delta) {
    if (!currentEpisode()) return;
    const duration = effectiveDuration();
    if (!duration) return;
    const target = Math.min(Math.max(0, (video.currentTime || 0) + delta), Math.max(0, duration - 0.05));
    if (state.ended) hideEndcard();
    try { video.currentTime = target; } catch (_err) { /* ignore */ }
    renderProgress();
    markActive();
  }

  function toggleMute() {
    video.muted = !video.muted;
    updateVolumeIcon();
  }

  function toggleFullscreen() {
    if (document.fullscreenElement) {
      if (document.exitFullscreen) document.exitFullscreen().catch(function () {});
    } else if (shell.requestFullscreen) {
      shell.requestFullscreen().catch(function () {});
    } else if (video.webkitEnterFullscreen) {
      video.webkitEnterFullscreen();
    }
  }

  /* 全屏时自动横屏（仅支持 Screen Orientation API 的移动浏览器；桌面与不支持者静默忽略） */
  function lockFullscreenOrientation() {
    const orientation = window.screen && screen.orientation;
    if (!orientation || typeof orientation.lock !== 'function') return;
    if (video.videoWidth && video.videoHeight && video.videoWidth <= video.videoHeight) return;
    try {
      const result = orientation.lock('landscape');
      if (result && typeof result.catch === 'function') result.catch(function () {});
    } catch (_err) { /* ignore */ }
  }

  function unlockOrientation() {
    const orientation = window.screen && screen.orientation;
    if (!orientation || typeof orientation.unlock !== 'function') return;
    try { orientation.unlock(); } catch (_err) { /* ignore */ }
  }

  function setSpeed(speed, updateVideo) {
    state.speed = Number(speed) || 1;
    if (updateVideo) video.playbackRate = state.speed;
    if (speedBtn) speedBtn.textContent = (state.speed === 1 ? '1.0' : String(state.speed)) + '×';
    if (speedMenu) {
      speedMenu.querySelectorAll('.pc-speed-item').forEach(function (item) {
        item.classList.toggle('is-active', Number(item.dataset.speed) === state.speed);
      });
    }
  }

  /* ---------------------------------------------------------------- video events */

  video.addEventListener('loadedmetadata', function () {
    const ep = currentEpisode();
    state.loading = false;
    hideLoading();
    if (!ep) return;
    const duration = effectiveDuration();
    let resumeAt = 0;
    if (!ep.completed && ep.position > 2 && ep.position < duration - 2) resumeAt = ep.position;
    if (resumeAt > 0) {
      try { video.currentTime = resumeAt; } catch (_err) { /* ignore */ }
      showResume('已从 ' + CD.formatTime(resumeAt) + ' 继续播放');
    } else if (ep.completed && ep.max_position > 1) {
      showResume('本集已完成，从头开始播放');
    }
    video.playbackRate = state.speed;
    if (bufferedEl) bufferedEl.style.width = '0%';
    renderProgress();
    if (pcDuration) pcDuration.textContent = CD.formatTime(duration);
    if (state.autoplayNext) {
      state.autoplayNext = false;
      markActive();
      tryPlay();
    }
  });

  video.addEventListener('durationchange', function () {
    renderProgress();
    renderBuffered();
  });

  video.addEventListener('loadstart', function () {
    if (state.currentId) {
      state.loading = true;
      showLoading('正在加载视频…');
    }
  });

  video.addEventListener('canplay', function () {
    if (!state.loading) hideLoading();
  });

  video.addEventListener('waiting', function () {
    if (!state.ended && !video.paused) showLoading('正在缓冲…');
  });

  video.addEventListener('playing', function () {
    state.loading = false;
    state.ended = false;
    hideLoading();
    shell.classList.remove('is-ended');
    shell.classList.add('is-playing');
    setPlayIcon(true);
    markActive();
  });

  video.addEventListener('play', function () {
    if (!state.ended) {
      if (endcard) endcard.hidden = true;
      shell.classList.remove('is-ended');
    }
    shell.classList.add('is-playing');
    setPlayIcon(true);
    markActive();
  });

  video.addEventListener('pause', function () {
    shell.classList.remove('is-playing', 'is-idle');
    window.clearTimeout(state.idleTimer);
    setPlayIcon(false);
    if (!state.loading && !video.ended && !state.ended && currentEpisode() && video.readyState >= 2) {
      saveProgress({ silent: true, force: true });
    }
  });

  video.addEventListener('ended', function () {
    state.loading = false;
    state.ended = true;
    hideLoading();
    shell.classList.remove('is-playing', 'is-idle');
    shell.classList.add('is-ended');
    window.clearTimeout(state.idleTimer);
    setPlayIcon(false);
    renderProgress();
    renderEpisodeMeta(currentEpisode());
    if (endcard) endcard.hidden = false;
    saveProgress({ ended: true, force: true, silent: false });
  });

  video.addEventListener('timeupdate', function () {
    if (!dragState) renderProgress();
    trackWatchTime();
  });

  video.addEventListener('progress', renderBuffered);
  video.addEventListener('seeked', function () {
    state.watchLastT = null;
    renderProgress();
    renderBuffered();
    scheduleSeekSave();
  });

  video.addEventListener('error', function () {
    if (!state.currentId) return;
    state.loading = false;
    hideLoading();
    shell.classList.remove('is-playing', 'is-loading');
    setPlayIcon(false);
    if (errorEl) errorEl.hidden = false;
    if (errorText) {
      const code = video.error ? video.error.code : 0;
      if (code === 4) errorText.textContent = '视频格式无法播放，或文件暂时不可用。';
      else if (code === 2) errorText.textContent = '网络中断，视频没有完整加载，请检查网络后重试。';
      else errorText.textContent = '视频加载失败，请稍后重试；如果持续失败，可能是登录已过期。';
    }
  });

  video.addEventListener('volumechange', updateVolumeIcon);

  /* ---------------------------------------------------------------- controls */

  if (bigPlay) bigPlay.addEventListener('click', function (event) { event.stopPropagation(); togglePlay(); });
  /* 单击画面显示 / 隐藏控件；双击画面播放 / 暂停，避免手机上误触暂停 */
  if (video) {
    video.addEventListener('pointerdown', function (event) {
      if (event.pointerType === 'mouse' && event.button !== 0) return;
      tapStart = {
        id: event.pointerId,
        x: event.clientX,
        y: event.clientY,
        t: Date.now(),
        idle: shell.classList.contains('is-idle')
      };
    });
    video.addEventListener('pointerup', function (event) {
      if (!tapStart || event.pointerId !== tapStart.id) return;
      const start = tapStart;
      tapStart = null;
      if (Date.now() - start.t > 500) return;
      if (Math.abs(event.clientX - start.x) > TAP_SLOP || Math.abs(event.clientY - start.y) > TAP_SLOP) return;
      handleVideoTap(event.clientX, event.clientY, start.idle);
    });
    video.addEventListener('pointercancel', function () { tapStart = null; });
  }
  if (pcPlay) pcPlay.addEventListener('click', togglePlay);
  if (pcBack) pcBack.addEventListener('click', function () { seekBy(-SEEK_STEP); });
  if (pcForward) pcForward.addEventListener('click', function () { seekBy(SEEK_STEP); });
  if (pcMute) pcMute.addEventListener('click', toggleMute);
  if (fullscreenBtn) fullscreenBtn.addEventListener('click', toggleFullscreen);
  if (btnReplay) {
    btnReplay.addEventListener('click', function () {
      hideEndcard();
      try { video.currentTime = 0; } catch (_err) { /* ignore */ }
      renderProgress();
      markActive();
      tryPlay();
    });
  }
  if (btnNext) {
    btnNext.addEventListener('click', function () {
      const next = getNextEpisode();
      if (next) loadEpisode(next.id, { autoplay: true });
    });
  }
  if (retryBtn) {
    retryBtn.addEventListener('click', function () {
      if (state.currentId) loadEpisode(state.currentId, { autoplay: false, updateHistory: false });
    });
  }

  if (speedBtn && speedMenu) {
    speedBtn.addEventListener('click', function (event) {
      event.stopPropagation();
      const willOpen = speedMenu.hidden;
      speedMenu.hidden = !willOpen;
      speedBtn.setAttribute('aria-expanded', willOpen ? 'true' : 'false');
      markActive();
    });
    speedMenu.addEventListener('click', function (event) {
      const item = event.target.closest('.pc-speed-item');
      if (!item) return;
      setSpeed(item.dataset.speed, true);
      speedMenu.hidden = true;
      speedBtn.setAttribute('aria-expanded', 'false');
      markActive();
    });
  }

  document.addEventListener('click', function (event) {
    if (speedMenu && !speedMenu.hidden && !event.target.closest('.pc-speed-wrap')) {
      speedMenu.hidden = true;
      if (speedBtn) speedBtn.setAttribute('aria-expanded', 'false');
    }
  });

  /* progress slider drag */
  if (progressEl) {
    progressEl.addEventListener('pointerdown', function (event) {
      if (!currentEpisode() || !effectiveDuration()) return;
      event.preventDefault();
      event.stopPropagation();
      dragState = { pointerId: event.pointerId };
      progressEl.classList.add('is-dragging');
      try { progressEl.setPointerCapture(event.pointerId); } catch (_err) { /* ignore */ }
      markActive();
      const ratio = ratioFromClientX(event.clientX);
      renderProgress(ratio);
      updateTooltip(event.clientX);
    });
    progressEl.addEventListener('pointermove', function (event) {
      if (dragState) {
        const ratio = ratioFromClientX(event.clientX);
        renderProgress(ratio);
        updateTooltip(event.clientX);
      } else if (effectiveDuration()) {
        updateTooltip(event.clientX);
      }
    });
    var finishDrag = function (event) {
      if (!dragState) return;
      const ratio = ratioFromClientX(event.clientX);
      dragState = null;
      progressEl.classList.remove('is-dragging');
      if (tooltipEl) tooltipEl.hidden = true;
      try { progressEl.releasePointerCapture(event.pointerId); } catch (_err) { /* ignore */ }
      const duration = effectiveDuration();
      if (duration > 0) {
        if (state.ended) hideEndcard();
        try { video.currentTime = clampRatio(ratio) * duration; } catch (_err) { /* ignore */ }
        renderProgress();
        scheduleSeekSave();
      }
      markActive();
    };
    progressEl.addEventListener('pointerup', finishDrag);
    progressEl.addEventListener('pointercancel', function (event) {
      dragState = null;
      progressEl.classList.remove('is-dragging');
      if (tooltipEl) tooltipEl.hidden = true;
      try { progressEl.releasePointerCapture(event.pointerId); } catch (_err) { /* ignore */ }
      renderProgress();
    });
    progressEl.addEventListener('pointerleave', function () {
      if (!dragState && tooltipEl) tooltipEl.hidden = true;
    });
    progressEl.addEventListener('keydown', function (event) {
      if (event.key === 'ArrowLeft') {
        event.preventDefault();
        event.stopPropagation();
        seekBy(-5);
      } else if (event.key === 'ArrowRight') {
        event.preventDefault();
        event.stopPropagation();
        seekBy(5);
      } else if (event.key === 'Home') {
        event.preventDefault();
        if (currentEpisode()) { try { video.currentTime = 0; } catch (_err) { /* ignore */ } renderProgress(); }
      } else if (event.key === 'End') {
        event.preventDefault();
        if (currentEpisode()) { try { video.currentTime = Math.max(0, effectiveDuration() - 0.1); } catch (_err) { /* ignore */ } renderProgress(); }
      }
    });
  }

  /* activity & fullscreen */
  shell.addEventListener('mousemove', function () {
    if (state.ended) return;
    markActive();
  });
  shell.addEventListener('pointerdown', markActive);
  shell.addEventListener('touchstart', markActive, { passive: true });
  shell.addEventListener('mouseleave', function () {
    if (video.paused || state.ended) return;
    window.clearTimeout(state.idleTimer);
    state.idleTimer = window.setTimeout(function () {
      if (!video.paused && !state.ended && !dragState) shell.classList.add('is-idle');
    }, 900);
  });
  document.addEventListener('fullscreenchange', function () {
    markActive();
    if (document.fullscreenElement === shell) lockFullscreenOrientation();
    else unlockOrientation();
  });

  document.addEventListener('keydown', function (event) {
    if (document.querySelector('dialog[open]')) return;
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    const target = event.target;
    const tag = target && target.tagName ? target.tagName : '';
    if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || (target && target.isContentEditable)) return;
    const interactive = tag === 'BUTTON' || tag === 'A' || tag === 'SUMMARY';
    if (interactive) return;
    const key = event.key;
    if (key === ' ' || key === 'k' || key === 'K') {
      event.preventDefault();
      togglePlay();
    } else if (key === 'ArrowLeft') {
      event.preventDefault();
      seekBy(-SEEK_STEP);
    } else if (key === 'ArrowRight') {
      event.preventDefault();
      seekBy(SEEK_STEP);
    } else if (key === 'm' || key === 'M') {
      toggleMute();
    } else if (key === 'f' || key === 'F') {
      toggleFullscreen();
    }
  });

  /* playlist */
  if (playlistEl) {
    playlistEl.addEventListener('click', function (event) {
      const item = event.target.closest('.pl-item[data-episode-id]');
      if (!item) return;
      const id = Number(item.dataset.episodeId);
      if (id === state.currentId) {
        if (video.paused) tryPlay();
        return;
      }
      loadEpisode(id, { autoplay: true });
    });
  }

  window.addEventListener('popstate', function () {
    const params = new URLSearchParams(window.location.search);
    const epId = Number(params.get('ep'));
    if (epId && episodeById.has(epId) && epId !== state.currentId) {
      loadEpisode(epId, { autoplay: false, updateHistory: false });
    }
  });

  /* manual complete / skip */
  function postEpisodeAction(button, url, payload, onDone) {
    const ep = currentEpisode();
    if (!ep || !button) return;
    button.disabled = true;
    CD.api('/api/episodes/' + ep.id + '/' + url, { method: 'POST', json: payload })
      .then(function (res) {
        applyProgress(ep.id, res.progress);
        if (res.summary) applySummary(res.summary);
        onDone(ep, res);
      })
      .catch(function (err) {
        CD.toast(err.message || '操作失败，请稍后重试', 'error');
      })
      .finally(function () { button.disabled = false; });
  }

  if (btnComplete) {
    btnComplete.addEventListener('click', function () {
      const ep = currentEpisode();
      if (!ep) return;
      const target = !ep.completed;
      postEpisodeAction(btnComplete, 'complete', { completed: target }, function () {
        CD.toast(target ? '已标记本集完成' : '已取消完成标记，本集将从头开始记录进度', 'success');
      });
    });
  }

  if (btnSkip) {
    btnSkip.addEventListener('click', function () {
      const ep = currentEpisode();
      if (!ep) return;
      const target = !ep.skipped;
      postEpisodeAction(btnSkip, 'skip', { skipped: target }, function () {
        CD.toast(target ? '已跳过本集，后续学习计划会自动绕过它' : '已取消跳过本集', 'success');
      });
    });
  }

  /* heartbeat and page lifecycle */
  window.setInterval(function () {
    if (!state.loading && !video.paused && !video.ended && currentEpisode()) {
      saveProgress({ silent: true });
    }
  }, HEARTBEAT_MS);

  document.addEventListener('visibilitychange', function () {
    if (document.visibilityState === 'hidden') beaconProgress();
    else if (currentEpisode()) markActive();
  });
  window.addEventListener('pagehide', beaconProgress);

  /* boot */
  setSpeed(1, false);
  updateVolumeIcon();
  const initialId = Number(data.initial_episode_id) || episodes[0].id;
  loadEpisode(initialId, { autoplay: false, replace: true });
})();
