(() => {
  const tracked = new WeakMap();
  const timers = new WeakMap();
  const token = document.querySelector('meta[name="csrf-token"]')?.content || '';

  function send(adId, eventType, keepalive = false, adKind = 'campaign') {
    if (!adId || !token) return;
    const path = adKind === 'campaign'
      ? `/api/ads/${encodeURIComponent(adId)}/${eventType}`
      : `/api/feed-promotions/${encodeURIComponent(adKind)}/${encodeURIComponent(adId)}/${eventType}`;
    fetch(path, {
      method: 'POST',
      credentials: 'same-origin',
      keepalive,
      headers: {
        'Content-Type': 'application/json',
        'X-CSRFToken': token,
      },
      body: '{}',
    }).catch(() => {});
  }

  function observe(root) {
    if (!root || !root.matches || !root.matches('[data-sponsored-card], [data-ad-id][data-ad-placement]')) return;
    const adId = root.dataset.adKind + ':' + root.dataset.adId;
    if (tracked.get(root) === adId) return;
    if (tracked.has(root)) {
      observer.unobserve(root);
      delete root.dataset.adImpressionSent;
    }
    tracked.set(root, adId);
    if (root.dataset.adId && root.dataset.adPlacement) observer.observe(root);
    prefetchObserver.observe(root);
    entranceObserver.observe(root);
  }

  if (!('IntersectionObserver' in window)) return;

  const prefetchObserver = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      if (!entry.isIntersecting) continue;
      const element = entry.target;
      element.querySelectorAll('img').forEach((img) => {
        img.loading = 'eager';
        img.fetchPriority = 'high';
      });
      element.querySelectorAll('video').forEach((video) => {
        video.preload = 'auto';
      });
      prefetchObserver.unobserve(element);
    }
  }, { rootMargin: '700px 0px', threshold: 0.01 });

  const entranceObserver = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      if (!entry.isIntersecting) continue;
      entry.target.classList.add('ad-enter-visible');
      entranceObserver.unobserve(entry.target);
    }
  }, { threshold: 0.01 });

  const observer = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      const element = entry.target;
      if (entry.isIntersecting && entry.intersectionRatio >= 0.5) {
        if (timers.has(element) || element.dataset.adImpressionSent === 'true') continue;
        const timer = window.setTimeout(() => {
          timers.delete(element);
          if (!element.isConnected || element.dataset.adImpressionSent === 'true') return;
          element.dataset.adImpressionSent = 'true';
          send(element.dataset.adId, 'impression', false, element.dataset.adKind);
        }, 1000);
        timers.set(element, timer);
      } else if (timers.has(element)) {
        window.clearTimeout(timers.get(element));
        timers.delete(element);
      }
    }
  }, { threshold: [0.5] });

  function observeTree(root) {
    if (root.nodeType !== Node.ELEMENT_NODE) return;
    observe(root);
    root.querySelectorAll('[data-sponsored-card], [data-ad-id][data-ad-placement]').forEach(observe);
  }

  document.querySelectorAll('[data-sponsored-card], [data-ad-id][data-ad-placement]').forEach(observe);
  document.addEventListener('click', (event) => {
    const placement = event.target.closest?.('[data-ad-id][data-ad-placement]');
    if (placement) send(placement.dataset.adId, 'click', true, placement.dataset.adKind);
  }, true);

  new MutationObserver((mutations) => {
    for (const mutation of mutations) {
      mutation.addedNodes.forEach(observeTree);
    }
  }).observe(document.documentElement, { childList: true, subtree: true });

  window.KimbelaAdTracking = { observe };
})();
