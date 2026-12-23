const { chromium } = require('playwright');
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const output = path.join(__dirname, '..', 'instance', 'ads_polish_screenshots', 'after');
fs.mkdirSync(output, { recursive: true });

(async () => {
  const browser = await chromium.launch({
    executablePath: 'C:/Users/user/AppData/Local/ms-playwright/chromium-1260/chrome-win64/chrome.exe',
  });
  try {
    const width = Number(process.argv[2] || 390);
    const context = await browser.newContext({ viewport: { width, height: 900 } });
    await context.route('**/api/ads/*', async route => {
      if (route.request().method() === 'POST')
        await route.fulfill({ status: 200, contentType: 'application/json', body: '{"success":true,"counted":false}' });
      else await route.continue();
    });
    const page = await context.newPage();
    await page.goto('http://127.0.0.1:5055/login', { waitUntil: 'domcontentloaded' });
    await page.locator('#email').fill('demo-viewer@kimbela.local');
    await page.locator('#password').fill('DemoViewer123!');
    await page.locator('#loginSubmitButton').click();
    await page.waitForURL(/dashboard/);
    const topIds = new Set();
    const feedIds = new Set();
    for (let attempt = 0; attempt < 24 && (topIds.size < 2 || feedIds.size < 3); attempt++) {
      await page.goto('http://127.0.0.1:5055/user_dashboard', { waitUntil: 'domcontentloaded' });
      const top = page.locator('[data-ad-placement="dashboard-top"]');
      const topId = await top.getAttribute('data-ad-id');
      if (topId && !topIds.has(topId)) {
        await page.locator('#kbWelcomeCarousel .kb-carousel-dot').last().click();
        await top.screenshot({ path: path.join(output, `top-campaign-${topId}-${width}.png`) });
        topIds.add(topId);
      }
      const feed = page.locator('.sponsored-feed-card[data-ad-kind="campaign"]').first();
      const feedId = await feed.getAttribute('data-ad-id');
      if (feedId && !feedIds.has(feedId)) {
        await feed.scrollIntoViewIfNeeded();
        await page.waitForTimeout(350);
        await feed.screenshot({ path: path.join(output, `feed-campaign-${feedId}-${width}.png`) });
        feedIds.add(feedId);
      }
    }
    assert.equal(topIds.size, 2, 'Did not see both rotating top campaigns');
    assert.equal(feedIds.size, 3, 'Did not see all three rotating feed campaigns');
    console.log('Top campaigns:', [...topIds].join(', '));
    console.log('Feed campaigns:', [...feedIds].join(', '));
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
