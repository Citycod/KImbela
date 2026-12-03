const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const dashboardSource = fs.readFileSync(
  path.resolve(__dirname, '../../static/assets/js/dashboard.js'),
  'utf8',
);
const groupSource = fs.readFileSync(
  path.resolve(__dirname, '../../templates/group_detail.html'),
  'utf8',
);
const birthdaySource = fs.readFileSync(
  path.resolve(
    __dirname,
    '../../templates/partials/user_dashboard_body_scripts.html',
  ),
  'utf8',
);

function loadNotificationSystem() {
  const helpers = dashboardSource.slice(
    dashboardSource.indexOf('function isDashboardOnline()'),
    dashboardSource.indexOf('const MobileFeedAds ='),
  );
  const notificationCode = dashboardSource.slice(
    dashboardSource.indexOf('const NotificationSystem ='),
    dashboardSource.indexOf('// SEARCH SYSTEM'),
  );
  const requests = [];
  const intervals = [];
  const clearedIntervals = [];
  let online = false;
  let onlineHandler = null;
  let offlineHandler = null;
  let leadershipHandler = null;
  let leader = true;
  const elements = {
    notificationBadge: {
      classList: { add() {}, remove() {} },
      textContent: '',
    },
    notificationsList: { innerHTML: '' },
    notificationDropdown: { addEventListener() {} },
  };
  const context = {
    appState: { notificationCheckInterval: null },
    bootstrap: {},
    clearInterval(id) { clearedIntervals.push(id); },
    document: {
      hidden: false,
      visibilityState: 'visible',
      addEventListener() {},
      getElementById(id) { return elements[id] || null; },
    },
    navigator: { onLine: false },
    ProfileSystem: {},
    setInterval(callback) {
      const timer = { callback };
      intervals.push(timer);
      return timer;
    },
    TimeUtils: { formatNotificationTime() { return ''; } },
    Toast: {},
    window: {
      KimbelaPassivePolling: {
        isLeader() { return leader; },
        onLeadershipChange(callback) {
          leadershipHandler = callback;
          callback(leader);
          return () => {};
        },
        publish() {},
        subscribe() { return () => {}; },
      },
      KimbelaNetwork: {
        isOnline() { return online; },
        requestJson(key, url) {
          requests.push(url);
          return Promise.resolve(url === '/notifications/count' ? { count: 0 } : []);
        },
        onOnline(callback) {
          onlineHandler = callback;
          return () => {};
        },
        onOffline(callback) {
          offlineHandler = callback;
          return () => {};
        },
      },
    },
  };

  vm.runInNewContext(
    `${helpers}\nconst appState = globalThis.appState;\n${notificationCode}\nglobalThis.system = NotificationSystem;`,
    context,
  );

  return {
    clearedIntervals,
    intervals,
    requests,
    system: context.system,
    async restoreOnline() {
      online = true;
      context.navigator.onLine = true;
      onlineHandler();
      await new Promise(resolve => setImmediate(resolve));
    },
    goOffline() {
      online = false;
      context.navigator.onLine = false;
      offlineHandler();
    },
    async setLeader(value) {
      leader = value;
      leadershipHandler(value);
      await new Promise(resolve => setImmediate(resolve));
    },
  };
}

function loadAdSystem() {
  const helpers = dashboardSource.slice(
    dashboardSource.indexOf('function isDashboardOnline()'),
    dashboardSource.indexOf('const MobileFeedAds ='),
  );
  const adCode = dashboardSource.slice(
    dashboardSource.indexOf('const AdSystem ='),
    dashboardSource.indexOf('// GROUPS SYSTEM'),
  );
  const requests = [];
  const timeouts = [];
  let claimAvailable = true;
  const document = {
    hidden: false,
    visibilityState: 'visible',
    addEventListener() {},
    cookie: '',
    getElementById() { return null; },
    querySelector() { return null; },
  };
  const context = {
    clearInterval() {},
    clearTimeout() {},
    document,
    fetch(url) {
      requests.push(url);
      return Promise.resolve({ ok: true, json: async () => ({}) });
    },
    navigator: { onLine: true },
    setInterval() { return 1; },
    setTimeout(callback, delay) {
      const timer = { callback, delay };
      timeouts.push(timer);
      return timer;
    },
    window: {
      KimbelaPassivePolling: {
        claimOnce() {
          if (!claimAvailable) return false;
          claimAvailable = false;
          return true;
        },
        isLeader() { return true; },
      },
    },
  };
  vm.runInNewContext(
    `${helpers}\nconst csrfToken = 'token';\n${adCode}\nglobalThis.system = AdSystem;`,
    context,
  );
  return { document, requests, system: context.system, timeouts };
}

test('notification polling is gated, deduplicated, and has one recovery hook', () => {
  assert.match(dashboardSource, /if \(!isDashboardOnline\(\)\) return false;/);
  assert.match(dashboardSource, /if \(this\.badgeRequest\) return this\.badgeRequest;/);
  assert.match(dashboardSource, /'notification-count',\s*'\/notifications\/count'/);
  assert.match(dashboardSource, /if \(!this\.onlineUnsubscribe && window\.KimbelaNetwork\)/);
  assert.match(dashboardSource, /stopPolling\(\)/);
  assert.match(dashboardSource, /KimbelaNetwork\.onOffline/);
});

test('notification polling pauses offline and refreshes once after recovery', async () => {
  const runtime = loadNotificationSystem();

  runtime.system.init();
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(runtime.requests, []);
  assert.equal(runtime.intervals.length, 0);

  await runtime.restoreOnline();
  assert.equal(
    runtime.requests.filter(url => url === '/notifications/count').length,
    1,
  );
  assert.equal(runtime.intervals.length, 1);

  runtime.goOffline();
  assert.equal(runtime.clearedIntervals.length, 1);

  await runtime.restoreOnline();
  runtime.system.init();
  assert.ok(runtime.clearedIntervals.length >= 2);
  assert.equal(runtime.intervals.length, 2);
});

test('notification polling stops for a non-leader and refreshes once on takeover', async () => {
  const runtime = loadNotificationSystem();
  runtime.system.init();
  await runtime.restoreOnline();
  const requestsBeforeHandoff = runtime.requests.length;

  await runtime.setLeader(false);
  assert.ok(runtime.clearedIntervals.length >= 1);
  assert.equal(runtime.requests.length, requestsBeforeHandoff);

  await runtime.setLeader(true);
  assert.equal(runtime.requests.length, requestsBeforeHandoff + 1);
  assert.equal(runtime.intervals.length, 2);
});

test('dashboard comments use offline-aware requests and retry feedback', () => {
  assert.match(dashboardSource, /`post-comments-modal-\$\{postId\}`/);
  assert.match(dashboardSource, /PostSystem\.viewComments\(\$\{postId\}\)/);
  assert.match(dashboardSource, /Tap “View all” to retry\./);
  assert.match(dashboardSource, /data\.comments \|\| data/);
});

test('group comments use the same offline and retry behavior', () => {
  assert.match(groupSource, /`group-comments-\$\{postId\}`/);
  assert.match(groupSource, /KimbelaNetwork\.commentFeedback\(error\)/);
  assert.match(groupSource, /Tap “View all” to retry\./);
});

test('birthday bootstrap stays deduplicated and pauses while offline', () => {
  assert.match(birthdaySource, /this\.checkInFlight = null;/);
  assert.match(birthdaySource, /if \(this\.checkInFlight\) return this\.checkInFlight;/);
  assert.match(birthdaySource, /"birthdays-today",\s*"\/api\/birthdays\/today"/);
  assert.match(birthdaySource, /this\.checkBirthdays\(\{ passive: true \}\)/);
  assert.match(birthdaySource, /window\.KimbelaPassivePolling\.isLeader\(\)/);
  assert.match(birthdaySource, /this\.stopPolling\(\)/);
});

test('ad cycling and impressions are visibility-aware and cross-tab deduplicated', () => {
  assert.match(dashboardSource, /if \(!isDashboardVisible\(\)\) return;/);
  assert.match(dashboardSource, /claimAdImpression\(adId\)/);
  assert.match(dashboardSource, /30 \* 60 \* 1000/);
  assert.match(dashboardSource, /document\.addEventListener\('visibilitychange'/);
});

test('hidden ad system schedules no cycle and duplicate impression writes are suppressed', async () => {
  const runtime = loadAdSystem();
  runtime.system.state.activeAds = [{ id: 5 }];

  runtime.system.scheduleNextAd();
  assert.equal(runtime.timeouts.length, 1);

  runtime.document.hidden = true;
  runtime.document.visibilityState = 'hidden';
  runtime.system.scheduleNextAd();
  runtime.system.displayNextAd();
  await runtime.system.trackAdImpression(5);
  assert.deepEqual(runtime.requests, []);

  runtime.document.hidden = false;
  runtime.document.visibilityState = 'visible';
  await runtime.system.trackAdImpression(5);
  await runtime.system.trackAdImpression(5);
  assert.deepEqual(runtime.requests, ['/api/ads/5/impression']);
});

test('welcome carousel auto-slides on interval and ignores touch hover pauses', () => {
  const userDashboardHtml = fs.readFileSync(
    path.resolve(__dirname, '../../templates/user_dashboard.html'),
    'utf8',
  );
  const startIdx = userDashboardHtml.indexOf('(function initKimbelaCarouselBootstrap()');
  const endIdx = userDashboardHtml.indexOf('</script>', startIdx);
  const carouselScript = userDashboardHtml.slice(startIdx, endIdx);

  function createClassList(initial = []) {
    const classes = new Set(initial);
    return {
      toggle(name, force) {
        if (force === undefined) {
          if (classes.has(name)) {
            classes.delete(name);
            return false;
          }
          classes.add(name);
          return true;
        }
        if (force) classes.add(name);
        else classes.delete(name);
        return Boolean(force);
      },
      contains(name) {
        return classes.has(name);
      },
    };
  }

  function createMockEl(initialClasses = []) {
    const listeners = {};
    const attrs = {};
    return {
      dataset: {},
      style: {},
      classList: createClassList(initialClasses),
      setAttribute(k, v) { attrs[k] = String(v); },
      getAttribute(k) { return attrs[k]; },
      addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
      dispatch(type, event = {}) { (listeners[type] || []).forEach(fn => fn(event)); },
      contains() { return false; },
      matches() { return false; },
      blur() {},
    };
  }

  const track = createMockEl(['kb-carousel-track']);
  const slides = [createMockEl(['kb-carousel-slide']), createMockEl(['kb-carousel-slide'])];
  const dots = [createMockEl(['kb-carousel-dot', 'active']), createMockEl(['kb-carousel-dot'])];
  const prevBtn = createMockEl(['kb-carousel-arrow', 'prev']);
  const nextBtn = createMockEl(['kb-carousel-arrow', 'next']);
  const container = createMockEl(['kb-carousel-banner']);

  container.querySelector = (sel) => {
    if (sel === '.kb-carousel-track') return track;
    if (sel === '.kb-carousel-arrow.prev') return prevBtn;
    if (sel === '.kb-carousel-arrow.next') return nextBtn;
    return null;
  };
  container.querySelectorAll = (sel) => {
    if (sel === '.kb-carousel-slide') return slides;
    if (sel === '.kb-carousel-dot') return dots;
    return [];
  };

  const docListeners = {};
  const activeTimers = new Map();
  let nextTimerId = 1;

  const mockDocument = {
    readyState: 'complete',
    hidden: false,
    activeElement: null,
    getElementById(id) { return id === 'kbWelcomeCarousel' ? container : null; },
    addEventListener(type, fn) { (docListeners[type] = docListeners[type] || []).push(fn); },
  };

  const sandbox = {
    document: mockDocument,
    window: { PointerEvent: function PointerEvent() {} },
    setInterval(fn, ms) {
      const id = nextTimerId++;
      activeTimers.set(id, { fn, ms });
      return id;
    },
    clearInterval(id) {
      activeTimers.delete(id);
    },
  };
  sandbox.window.document = mockDocument;

  vm.runInNewContext(carouselScript, sandbox);

  assert.equal(activeTimers.size, 1);
  const [firstTimer] = Array.from(activeTimers.values());
  assert.equal(firstTimer.ms, 4000);

  // Touch pointerenter must NOT stop auto-sliding
  container.dispatch('pointerenter', { pointerType: 'touch' });
  assert.equal(activeTimers.size, 1);

  // Auto-advance advances slide 0 -> slide 1 -> slide 0
  firstTimer.fn();
  assert.equal(track.style.transform, 'translate3d(-50%, 0, 0)');
  assert.equal(slides[0].getAttribute('aria-hidden'), 'true');
  assert.equal(slides[1].getAttribute('aria-hidden'), 'false');
  assert.equal(dots[1].classList.contains('active'), true);

  firstTimer.fn();
  assert.equal(track.style.transform, 'translate3d(-0%, 0, 0)');
  assert.equal(dots[0].classList.contains('active'), true);

  // Mouse pointerenter pauses and pointerleave resumes
  container.dispatch('pointerenter', { pointerType: 'mouse' });
  assert.equal(activeTimers.size, 0);
  container.dispatch('pointerleave', { pointerType: 'mouse' });
  assert.equal(activeTimers.size, 1);

  // Hidden tab pauses and visible tab resumes
  mockDocument.hidden = true;
  (docListeners.visibilitychange || []).forEach(fn => fn());
  assert.equal(activeTimers.size, 0);
  mockDocument.hidden = false;
  (docListeners.visibilitychange || []).forEach(fn => fn());
  assert.equal(activeTimers.size, 1);
});

test('notification link with data-kb-toggle navigates when no dropdown menu exists', () => {
  const dropdownCode = dashboardSource.slice(
    dashboardSource.indexOf('const Dropdown ='),
    dashboardSource.indexOf('// POST SYSTEM'),
  );
  const docListeners = {};
  const otherClasses = new Set();
  const menuClasses = new Set(['hidden']);
  const menuEl = {
    id: 'postMenu',
    classList: {
      add(c) { menuClasses.add(c); },
      toggle(c) {
        if (menuClasses.has(c)) menuClasses.delete(c);
        else menuClasses.add(c);
      },
      contains(c) { return menuClasses.has(c); },
    },
  };
  const otherMenuEl = {
    id: 'otherMenu',
    classList: {
      add(c) { otherClasses.add(c); },
    },
  };

  const sandbox = {
    document: {
      addEventListener(type, fn) { docListeners[type] = fn; },
      querySelectorAll(sel) { return sel === '.dropdown-menu' ? [otherMenuEl, menuEl] : []; },
    },
    Groups: { load() {} },
  };
  vm.runInNewContext(`${dropdownCode}\nDropdown.init();`, sandbox);

  // Case 1: Bell link (#notificationDropdown) has no .dropdown / .dropdown-menu -> must NOT call preventDefault
  const bellTarget = {
    closest(sel) {
      if (sel === '[data-kb-toggle="dropdown"]') return bellTarget;
      return null;
    },
  };
  let bellPrevented = false;
  let bellStopped = false;
  docListeners.click({
    target: bellTarget,
    preventDefault() { bellPrevented = true; },
    stopPropagation() { bellStopped = true; },
  });
  assert.equal(bellPrevented, false);
  assert.equal(bellStopped, false);

  // Case 2: Actual dropdown button with .dropdown-menu still prevents default and toggles menu
  const dropdownContainer = {
    querySelector(sel) { return sel === '.dropdown-menu' ? menuEl : null; },
  };
  const menuToggleTarget = {
    closest(sel) {
      if (sel === '[data-kb-toggle="dropdown"]') return menuToggleTarget;
      if (sel === '.dropdown') return dropdownContainer;
      return null;
    },
  };
  let menuPrevented = false;
  let menuStopped = false;
  docListeners.click({
    target: menuToggleTarget,
    preventDefault() { menuPrevented = true; },
    stopPropagation() { menuStopped = true; },
  });
  assert.equal(menuPrevented, true);
  assert.equal(menuStopped, true);
  assert.equal(menuClasses.has('hidden'), false);
  assert.equal(otherClasses.has('hidden'), true);
});

function loadPostUploadHarness({ fetchImpl, xhrFactory } = {}) {
  const normalizedSource = dashboardSource.replace(/\r\n/g, '\n');
  const loaderCode = normalizedSource.slice(
    normalizedSource.indexOf('const Loader ='),
    normalizedSource.indexOf('// ========================================\n// TOAST NOTIFICATIONS'),
  );
  const uploadCode = normalizedSource.slice(
    normalizedSource.indexOf('// AJAX POST UPLOAD'),
    normalizedSource.indexOf('// ========================================\n// REACTION SYSTEM'),
  );
  const submitStart = normalizedSource.indexOf('    // Initialize post creation\n    const createPostForm');
  const submitEnd = normalizedSource.indexOf('\n\n});\n\n// Make functions globally available', submitStart);
  const normalizedSubmitCode = normalizedSource.slice(submitStart, submitEnd).trim();

  const makeEl = (id, initialClasses = []) => {
    const classSet = new Set(initialClasses);
    return {
      id,
      value: '',
      files: [],
      textContent: '',
      innerHTML: '',
      disabled: false,
      style: {},
      dataset: {},
      attributes: {},
      setAttribute(k, v) { this.attributes[k] = v; },
      removeAttribute(k) { delete this.attributes[k]; },
      classList: {
        add(...cs) { cs.forEach(c => classSet.add(c)); },
        remove(...cs) { cs.forEach(c => classSet.delete(c)); },
        toggle(c, force) {
          if (force === undefined) {
            if (classSet.has(c)) classSet.delete(c);
            else classSet.add(c);
          } else if (force) {
            classSet.add(c);
          } else {
            classSet.delete(c);
          }
        },
        contains(c) { return classSet.has(c); },
      },
    };
  };

  const toasts = [];
  let reloadCount = 0;
  const closedModals = [];
  const clearedIntervals = [];
  const clearedTimeouts = [];
  const formListeners = {};
  const submitBtn = makeEl('submitBtn');
  submitBtn.innerHTML = '<span>Post Now</span>';
  submitBtn.textContent = 'Post Now';

  const elements = {
    mediaInput: makeEl('mediaInput'),
    mediaPreview: makeEl('mediaPreview'),
    selectedGifUrl: makeEl('selectedGifUrl'),
    postLocationInput: makeEl('postLocationInput'),
    postFormError: makeEl('postFormError', ['hidden']),
    uploadProgressContainer: makeEl('uploadProgressContainer', ['hidden']),
    uploadFileName: makeEl('uploadFileName'),
    uploadPercentage: makeEl('uploadPercentage'),
    uploadCancelBtn: makeEl('uploadCancelBtn', ['hidden']),
    uploadProgressBar: makeEl('uploadProgressBar'),
    uploadStatus: makeEl('uploadStatus'),
    uploadSpeed: makeEl('uploadSpeed'),
    uploadTimeRemaining: makeEl('uploadTimeRemaining'),
    videoUploadDetails: makeEl('videoUploadDetails', ['hidden']),
    videoProcessingStatus: makeEl('videoProcessingStatus'),
    videoProcessingBar: makeEl('videoProcessingBar'),
  };

  const formEl = makeEl('createPostForm');
  formEl.action = '/user_dashboard';
  formEl.querySelector = (sel) => (sel === 'button[type="submit"]' ? submitBtn : null);
  formEl.addEventListener = (type, fn) => { formListeners[type] = fn; };
  formEl.reset = () => {
    elements.post_content_value = '';
    elements.selectedGifUrl.value = '';
  };
  elements.createPostForm = formEl;

  let formFields = { post_content: '', gif_url: '', media: null };
  class MockFormData {
    constructor() {
      this._map = new Map(Object.entries(formFields));
    }
    get(key) { return this._map.has(key) ? this._map.get(key) : null; }
    set(key, val) { this._map.set(key, val); }
  }

  let nextTimerId = 1;
  const scheduledTimeouts = [];
  const scheduledIntervals = [];

  const sandbox = {
    console,
    Date,
    Error,
    Number,
    Math,
    JSON,
    String,
    Object,
    Promise,
    AbortController,
    csrfToken: 'test-csrf',
    FormData: MockFormData,
    Toast: { show(message, type) { toasts.push({ message, type }); } },
    document: {
      getElementById(id) { return elements[id] || null; },
    },
    window: {
      closeModal(id) { closedModals.push(id); },
      clearPostLocation() { elements.postLocationInput.value = ''; },
    },
    location: {
      reload() { reloadCount += 1; },
    },
    fetch: fetchImpl || (async () => ({
      status: 200,
      redirected: false,
      url: '/user_dashboard',
      headers: { get() { return 'application/json'; } },
      async text() { return JSON.stringify({ success: true }); },
    })),
    XMLHttpRequest: xhrFactory,
    setTimeout(fn, delay) {
      const id = nextTimerId++;
      scheduledTimeouts.push({ id, fn, delay });
      return id;
    },
    clearTimeout(id) { clearedTimeouts.push(id); },
    setInterval(fn, delay) {
      const id = nextTimerId++;
      scheduledIntervals.push({ id, fn, delay });
      return id;
    },
    clearInterval(id) { clearedIntervals.push(id); },
  };
  sandbox.window.document = sandbox.document;
  sandbox.globalThis = sandbox;

  const script = `
    ${loaderCode}
    ${uploadCode}
    ${normalizedSubmitCode}
  `;
  vm.runInNewContext(script, sandbox);

  return {
    sandbox,
    elements,
    submitBtn,
    formEl,
    toasts,
    closedModals,
    clearedIntervals,
    scheduledTimeouts,
    scheduledIntervals,
    getReloadCount: () => reloadCount,
    setFields(fields) { formFields = { ...formFields, ...fields }; },
    submit() {
      return formListeners.submit.call(formEl, { preventDefault() {} });
    },
  };
}

test('video + text post tracks progress, completes cleanly, and prevents duplicate submission', async () => {
  const xhrs = [];
  class MockXHR {
    constructor() {
      this.listeners = {};
      this.uploadListeners = {};
      this.headers = {};
      this.upload = {
        addEventListener: (ev, fn) => { this.uploadListeners[ev] = fn; },
      };
      this.timeout = 0;
      xhrs.push(this);
    }
    addEventListener(ev, fn) { this.listeners[ev] = fn; }
    setRequestHeader(k, v) { this.headers[k] = v; }
    getResponseHeader(k) { return k.toLowerCase() === 'content-type' ? 'application/json' : ''; }
    open(method, url) { this.method = method; this.url = url; }
    send() {}
    abort() {
      if (this.listeners.abort) this.listeners.abort();
    }
  }

  const videoFile = { name: 'clip.mp4', size: 4 * 1024 * 1024, type: 'video/mp4' };
  const harness = loadPostUploadHarness({ xhrFactory: MockXHR });
  harness.elements.mediaInput.files = [videoFile];
  harness.setFields({ post_content: 'Check out my video!' });

  const firstSubmit = harness.submit();
  // Rapid second submit while active must be ignored and keep original button label intact
  await harness.submit();
  assert.equal(xhrs.length, 1);
  assert.equal(harness.submitBtn.disabled, true);
  assert.equal(harness.submitBtn.dataset.originalText, '<span>Post Now</span>');

  const xhr = xhrs[0];
  assert.equal(xhr.timeout, 180000);
  assert.equal(xhr.headers['X-File-Upload'], 'true');

  // Upload progress -> 50% and 100% triggers processing indicator once
  xhr.uploadListeners.progress({ lengthComputable: true, loaded: 2 * 1024 * 1024, total: 4 * 1024 * 1024 });
  assert.equal(harness.elements.uploadPercentage.textContent, '50%');
  xhr.uploadListeners.progress({ lengthComputable: true, loaded: 4 * 1024 * 1024, total: 4 * 1024 * 1024 });
  xhr.uploadListeners.progress({ lengthComputable: true, loaded: 4 * 1024 * 1024, total: 4 * 1024 * 1024 });
  assert.equal(harness.scheduledIntervals.length, 1);
  assert.equal(harness.elements.uploadPercentage.textContent, '100%');

  xhr.status = 200;
  xhr.responseText = JSON.stringify({ success: true, post_id: 101 });
  xhr.listeners.load();

  await firstSubmit;
  assert.equal(harness.clearedIntervals.length, 1);
  assert.equal(harness.closedModals.includes('postModal'), true);
  assert.equal(harness.toasts.some(t => t.type === 'success'), true);
  assert.equal(harness.elements.postFormError.classList.contains('hidden'), true);
});

test('failed or timed-out video upload stops loader, restores button, and surfaces error', async () => {
  const xhrs = [];
  class FailingXHR {
    constructor() {
      this.listeners = {};
      this.upload = { addEventListener() {} };
      xhrs.push(this);
    }
    addEventListener(ev, fn) { this.listeners[ev] = fn; }
    setRequestHeader() {}
    getResponseHeader() { return 'text/html'; }
    open() {}
    send() {}
  }

  const videoFile = { name: 'big.mp4', size: 15 * 1024 * 1024, type: 'video/mp4' };
  const harness = loadPostUploadHarness({ xhrFactory: FailingXHR });
  harness.elements.mediaInput.files = [videoFile];
  harness.setFields({ post_content: 'Failing video upload' });

  // 1. Server returns HTML 504 Gateway Timeout
  const p1 = harness.submit();
  xhrs[0].status = 504;
  xhrs[0].responseText = '<html>504 Gateway Time-out</html>';
  xhrs[0].listeners.load();
  await p1;

  assert.equal(harness.submitBtn.disabled, false);
  assert.equal(harness.submitBtn.innerHTML, '<span>Post Now</span>');
  assert.equal(harness.formEl.dataset.submitting, undefined);
  assert.equal(harness.elements.postFormError.classList.contains('hidden'), false);
  assert.match(harness.elements.postFormError.textContent, /timed out/i);
  assert.equal(harness.toasts.some(t => t.type === 'success'), false);

  // 2. Retry hits client XHR timeout -> also cleans up cleanly
  const p2 = harness.submit();
  assert.equal(xhrs.length, 2);
  xhrs[1].listeners.timeout();
  await p2;
  assert.equal(harness.submitBtn.disabled, false);
  assert.match(harness.elements.uploadStatus.textContent, /timed out/i);
});

test('cancelUpload aborts active XHR and unlocks submit button; GIF-only posts still submit via fetch', async () => {
  const fetchCalls = [];
  class AbortableXHR {
    constructor() {
      this.listeners = {};
      this.upload = { addEventListener() {} };
    }
    addEventListener(ev, fn) { this.listeners[ev] = fn; }
    setRequestHeader() {}
    open() {}
    send() {}
    abort() {
      if (this.listeners.abort) this.listeners.abort();
    }
  }

  const harness = loadPostUploadHarness({
    xhrFactory: AbortableXHR,
    fetchImpl: async (url, opts) => {
      fetchCalls.push({ url, opts });
      return {
        status: 200,
        redirected: false,
        url,
        headers: { get() { return 'application/json'; } },
        async text() { return JSON.stringify({ success: true }); },
      };
    },
  });

  // Video upload cancelled by user
  harness.elements.mediaInput.files = [{ name: 'clip.mp4', size: 2048, type: 'video/mp4' }];
  harness.setFields({ post_content: 'Cancelled video' });
  const uploadPromise = harness.submit();
  harness.sandbox.window.cancelUpload();
  await uploadPromise;
  assert.equal(harness.submitBtn.disabled, false);
  assert.equal(harness.formEl.dataset.submitting, undefined);

  // GIF-only post (no text, no file) submits through fetch cleanly
  harness.elements.mediaInput.files = [];
  harness.elements.selectedGifUrl.value = 'https://media.giphy.com/media/xyz/giphy.gif';
  harness.setFields({ post_content: '', gif_url: 'https://media.giphy.com/media/xyz/giphy.gif', media: null });
  await harness.submit();
  assert.equal(fetchCalls.length, 1);
  assert.equal(harness.toasts.some(t => t.type === 'success'), true);
});
