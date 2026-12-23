const { chromium } = require('playwright');
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const output = path.join(__dirname, '..', 'instance', 'ads_polish_screenshots', 'fallback');
fs.mkdirSync(output, { recursive: true });

(async () => {
  const browser = await chromium.launch({
    executablePath: 'C:/Users/user/AppData/Local/ms-playwright/chromium-1260/chrome-win64/chrome.exe',
  });
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 900 } });
    await page.goto('http://127.0.0.1:5055/login', { waitUntil: 'domcontentloaded' });
    await page.locator('#email').fill('demo-viewer@kimbela.local');
    await page.locator('#password').fill('DemoViewer123!');
    await page.locator('#loginSubmitButton').click();
    await page.waitForURL(/dashboard/);
    for (const [url, name, expected] of [
      ['/user_dashboard', 'home', 3],
      ['/groups/1', 'group', 2],
    ]) {
      await page.goto('http://127.0.0.1:5055' + url, { waitUntil: 'domcontentloaded' });
      for (let attempt = 0; attempt < 8; attempt++) {
        if (await page.locator('.sponsored-feed-card[data-ad-kind]').count() >= expected) break;
        if (name === 'group') await page.locator('#group-posts-sentinel').scrollIntoViewIfNeeded();
        else await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
        await page.waitForTimeout(700);
      }
      const cards = page.locator('.sponsored-feed-card[data-ad-kind]');
      assert((await cards.count()) >= expected, `${name} fallback slots missing`);
      for (let index = 0; index < await cards.count(); index++) {
        const card = cards.nth(index);
        const kind = await card.getAttribute('data-ad-kind');
        assert(kind === 'admin' || kind === 'house', `Paid ad displaced fallback in ${name}`);
        const id = await card.getAttribute('data-ad-id');
        await card.scrollIntoViewIfNeeded();
        await page.waitForTimeout(350);
        await card.screenshot({ path: path.join(output, `${name}-${kind}-${id}.png`) });
      }
      console.log(name, await cards.evaluateAll(nodes => nodes.map(n => `${n.dataset.adKind}:${n.dataset.adId}`).join(', ')));
    }
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
