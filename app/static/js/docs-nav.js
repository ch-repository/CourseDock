(function () {
  'use strict';

  var reduceMotion = !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);

  function initDocsNav(nav) {
    if (!nav) return;
    var links = Array.prototype.slice.call(nav.querySelectorAll('a[href^="#"]'));
    var items = [];
    links.forEach(function (link) {
      var id = link.getAttribute('href').slice(1);
      var target = id ? document.getElementById(id) : null;
      if (target) items.push({ link: link, target: target });
    });
    if (!items.length) return;

    var activeLink = null;

    function updateFade() {
      var maxScroll = nav.scrollWidth - nav.clientWidth;
      var scrollable = maxScroll > 2;
      nav.classList.toggle('is-fade-left', scrollable && nav.scrollLeft > 2);
      nav.classList.toggle('is-fade-right', scrollable && nav.scrollLeft < maxScroll - 2);
    }

    function revealLink(link) {
      if (nav.scrollWidth - nav.clientWidth <= 2) return;
      var navRect = nav.getBoundingClientRect();
      var linkRect = link.getBoundingClientRect();
      var delta = (linkRect.left + linkRect.width / 2) - (navRect.left + navRect.width / 2);
      var maxScroll = nav.scrollWidth - nav.clientWidth;
      var targetLeft = Math.max(0, Math.min(nav.scrollLeft + delta, maxScroll));
      if (Math.abs(targetLeft - nav.scrollLeft) > 4) {
        nav.scrollTo({ left: targetLeft, behavior: reduceMotion ? 'auto' : 'smooth' });
      }
    }

    function setActive(item, reveal) {
      if (item.link === activeLink) return;
      if (activeLink) {
        activeLink.classList.remove('is-active');
        activeLink.removeAttribute('aria-current');
      }
      activeLink = item.link;
      activeLink.classList.add('is-active');
      activeLink.setAttribute('aria-current', 'location');
      if (reveal) revealLink(activeLink);
    }

    function updateActive() {
      var scrollY = window.pageYOffset || document.documentElement.scrollTop || 0;
      var viewport = window.innerHeight || document.documentElement.clientHeight;
      var root = document.documentElement;
      var docHeight = Math.max(root.scrollHeight, document.body ? document.body.scrollHeight : 0);
      var current = items[0];
      if (docHeight > viewport + 4 && scrollY + viewport >= docHeight - 4) {
        current = items[items.length - 1];
      } else {
        var threshold = Math.max(120, Math.min(viewport * 0.35, 320));
        for (var i = 0; i < items.length; i++) {
          var top = items[i].target.getBoundingClientRect().top + scrollY;
          if (top <= scrollY + threshold) current = items[i];
          else break;
        }
      }
      setActive(current, true);
    }

    items.forEach(function (item) {
      item.link.addEventListener('click', function () {
        setActive(item, false);
      });
    });

    window.addEventListener('scroll', updateActive, { passive: true });
    window.addEventListener('resize', function () {
      updateActive();
      updateFade();
    });
    nav.addEventListener('scroll', updateFade, { passive: true });

    updateFade();
    updateActive();
  }

  function init() {
    initDocsNav(document.querySelector('.manual-toc-list'));
    initDocsNav(document.querySelector('.settings-jump'));
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
