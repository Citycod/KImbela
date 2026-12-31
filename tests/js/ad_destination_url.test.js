const assert = require('node:assert/strict');
const test = require('node:test');

const normalizeAdDestinationUrl = require('../../static/assets/js/ad_destination_url.js');

test('adds HTTPS only to bare domains', () => {
  assert.equal(normalizeAdDestinationUrl('kimbela.com'), 'https://kimbela.com');
  assert.equal(normalizeAdDestinationUrl('kimbela.com/offer'), 'https://kimbela.com/offer');
  assert.equal(normalizeAdDestinationUrl('https://kimbela.com'), 'https://kimbela.com');
  assert.equal(normalizeAdDestinationUrl('http://kimbela.com'), 'http://kimbela.com');
  assert.equal(normalizeAdDestinationUrl('http://127.0.0.1/offer'), 'http://127.0.0.1/offer');
  assert.equal(normalizeAdDestinationUrl('https://[2001:db8::1]/offer'), 'https://[2001:db8::1]/offer');
});

test('rejects malformed, unsupported and unsafe destinations', () => {
  for (const value of [
    'javascript:alert(1)', 'data:text/html,x', 'ftp://kimbela.com',
    'http:kimbela.com', '//kimbela.com', 'kimbela.com bad',
    ' kimbela.com', 'kimbela.com\\evil', 'kimbela..com',
    'https://user@kimbela.com', 'https://@kimbela.com',
    'https://kimbela..com', 'https://kimbela.com:abc',
    'localhost', 'http://localhost', 'https://intranet',
    '127.0.0.1', '[::1]', 'http://999.999.999.999',
    'https://[not:ipv6]', 'https://kimbela.com:',
  ]) {
    assert.equal(normalizeAdDestinationUrl(value), null, value);
  }
});
