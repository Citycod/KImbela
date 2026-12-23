const { chromium } = require('playwright');
const assert = require('assert');

(async () => {
  const browser = await chromium.launch({
    executablePath: 'C:/Users/user/AppData/Local/ms-playwright/chromium-1260/chrome-win64/chrome.exe',
  });
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 900 } });
    await page.route('https://example.org/**', route => route.fulfill({ status: 200, body: 'Demo destination' }));
    await page.goto('http://127.0.0.1:5055/login', { waitUntil: 'domcontentloaded' });
    await page.locator('#email').fill('demo-viewer@kimbela.local');
    await page.locator('#password').fill('DemoViewer123!');
    await page.locator('#loginSubmitButton').click();
    await page.waitForURL(/dashboard/);
    const card = page.locator('.sponsored-feed-card[data-ad-kind="campaign"]').first();
    const id = await card.getAttribute('data-ad-id');
    const events = [];
    page.on('response', response => {
      if (response.url().includes(`/api/ads/${id}/`)) events.push(response.url());
    });
    await card.scrollIntoViewIfNeeded();
    await page.waitForTimeout(1500);
    assert(events.some(url => url.endsWith('/impression')), 'Visible impression was not sent');
    await card.locator('a[data-sponsored-ad-id]').click();
    await page.waitForTimeout(500);
    assert(events.some(url => url.endsWith('/click')), 'Click was not sent');
    console.log(`Paid feed ad ${id}: impression and click requests sent`);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
