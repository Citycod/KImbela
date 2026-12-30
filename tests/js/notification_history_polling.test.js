const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const template = fs.readFileSync(
  path.resolve(__dirname, '../../templates/notifications.html'), 'utf8',
);
const inline = template.match(/<script>\s*\(\(\) => \{[\s\S]*?\}\)\(\);\s*<\/script>/);
assert.ok(inline, 'notification history script exists');
const script = inline[0].replace(/^<script>/, '').replace(/<\/script>$/, '')
  .replace('{{ is_latest_page|tojson }}', 'true')
  .replace('{{ latest_notification_id|tojson }}', '0')
  .replace('{{ csrf_token|tojson }}', '"test-token"');

class Element {
  constructor(tag) {
    this.tag = tag;
    this.dataset = {};
    this.children = [];
    this.parent = null;
    this.classes = new Set();
    this.classList = {
      add: name => this.classes.add(name),
      remove: name => this.classes.delete(name),
      contains: name => this.classes.has(name),
      toggle: (name, enabled) => enabled ? this.classes.add(name) : this.classes.delete(name),
    };
  }
  set className(value) { this.classes = new Set(value.split(/\s+/)); }
  get className() { return [...this.classes].join(' '); }
  append(...items) { for (const item of items) this.insert(item, false); }
  prepend(...items) { for (const item of items.reverse()) this.insert(item, true); }
  insert(item, first) {
    if (item.tag === 'fragment') {
      for (const child of [...item.children]) this.insert(child, first);
      return;
    }
    if (item.parent) item.parent.children.splice(item.parent.children.indexOf(item), 1);
    item.parent = this;
    if (first) this.children.unshift(item);
    else this.children.push(item);
  }
  remove() {
    if (this.parent) this.parent.children.splice(this.parent.children.indexOf(this), 1);
    this.parent = null;
  }
  removeAttribute(name) { if (name === 'datetime') this.dateTime = undefined; }
  addEventListener() {}
  matches(selector) {
    if (selector === 'img' || selector === 'a' || selector === 'time') return this.tag === selector;
    if (selector === '.mark-notification-read') return this.classes.has('mark-notification-read');
    const id = selector.match(/^\[data-notification-id="(\d+)"\]$/);
    return Boolean(id && String(this.dataset.notificationId) === id[1]);
  }
  querySelector(selector) {
    for (const child of this.children) {
      if (child.matches(selector)) return child;
      const nested = child.querySelector(selector);
      if (nested) return nested;
    }
    return null;
  }
  querySelectorAll(selector) {
    const found = [];
    for (const child of this.children) {
      if (child.matches(selector)) found.push(child);
      found.push(...child.querySelectorAll(selector));
    }
    return found;
  }
}

test('polling adds new rows and refreshes coalesced text, time, and read state once', async () => {
  const list = new Element('div');
  const empty = new Element('div');
  const counts = new Element('p');
  const markAll = new Element('button');
  const elements = {
    'notification-history': list,
    'notification-empty': empty,
    'notification-counts': counts,
    'mark-all-notifications-read': markAll,
  };
  const requests = [];
  const responses = [
    {total: 1, unread: 1, updates: [], notifications: [item('First message', '2026-12-30T09:00:00Z', false)]},
    {total: 1, unread: 1, updates: [item('Second message', '2026-12-30T10:00:00Z', false)], notifications: []},
    {total: 1, unread: 0, updates: [item('Second message', null, true)], notifications: []},
    {total: 1, unread: 0, updates: [item('Second message', null, true)], notifications: []},
  ];
  let poll;
  const document = {
    visibilityState: 'visible',
    getElementById: id => elements[id],
    createElement: tag => new Element(tag),
    createDocumentFragment: () => new Element('fragment'),
    addEventListener() {},
  };
  vm.runInNewContext(script, {
    document, fetch: async url => {
      requests.push(url);
      return {ok: true, json: async () => responses.shift()};
    },
    setInterval: callback => { poll = callback; },
    setTimeout() {}, encodeURIComponent,
  });

  await poll();
  assert.equal(list.children.length, 1);
  assert.equal(list.children[0].querySelector('a').textContent, 'First message');
  assert.ok(list.children[0].querySelector('.mark-notification-read'));
  await poll();
  assert.equal(list.children.length, 1);
  assert.match(requests[1], /after=1&known=1/);
  assert.equal(list.children[0].querySelector('a').textContent, 'Second message');
  assert.equal(list.children[0].querySelector('time').textContent, 'Dec 30, 2026 at 10:00 AM');
  assert.ok(list.children[0].classList.contains('bg-orange-50'));
  await poll();
  await poll();
  assert.equal(list.children.length, 1);
  assert.equal(list.children[0].querySelector('time').textContent, 'Time unavailable');
  assert.equal(list.children[0].querySelector('.mark-notification-read'), null);
  assert.equal(list.children[0].classList.contains('bg-orange-50'), false);
  assert.match(counts.textContent, /0 unread/);
});

function item(message, createdAt, isRead) {
  return {
    id: 1, message, created_at: createdAt, is_read: isRead,
    display_time: createdAt ? `Dec 30, 2026 at ${createdAt.includes('09:') ? '09' : '10'}:00 AM` : null,
    display_time_iso: createdAt,
    actor_avatar: '/avatar.png', actor_name: 'Sender', url: '/notifications/1/open',
  };
}
