(() => {
  const tracked = new WeakMap();
  const timers = new WeakMap();
  const token = document.querySelector('meta[name="csrf-token"]')?.content || '';

  function send(adId, eventType, keepalive = false) {
    if (!adId || !token) return;
    fetch(`/api/ads/${encodeURIComponent(adId)}/${eventType}`, {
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
    if (!root || !root.matches || !root.matches('[data-ad-id][data-ad-placement]')) return;
    const adId = root.dataset.adId;
    if (tracked.get(root) === adId) return;
    if (tracked.has(root)) {
      observer.unobserve(root);
      delete root.dataset.adImpressionSent;
    }
    tracked.set(root, adId);
    observer.observe(root);
  }

  if (!('IntersectionObserver' in window)) return;

  const observer = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      const element = entry.target;
      if (entry.isIntersecting && entry.intersectionRatio >= 0.5) {
        if (timers.has(element) || element.dataset.adImpressionSent === 'true') continue;
        const timer = window.setTimeout(() => {
          timers.delete(element);
          if (!element.isConnected || element.dataset.adImpressionSent === 'true') return;
          element.dataset.adImpressionSent = 'true';
          send(element.dataset.adId, 'impression');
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
    root.querySelectorAll('[data-ad-id][data-ad-placement]').forEach(observe);
  }

  document.querySelectorAll('[data-ad-id][data-ad-placement]').forEach(observe);
  document.addEventListener('click', (event) => {
    const placement = event.target.closest?.('[data-ad-id][data-ad-placement]');
    if (placement) send(placement.dataset.adId, 'click', true);
  }, true);

  new MutationObserver((mutations) => {
    for (const mutation of mutations) {
      mutation.addedNodes.forEach(observeTree);
    }
  }).observe(document.documentElement, { childList: true, subtree: true });

  window.KimbelaAdTracking = { observe };
})();
