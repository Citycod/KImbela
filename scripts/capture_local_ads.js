// Local-only Playwright review of the disposable ad demo.
const { chromium } = require('playwright');
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const base = 'http://127.0.0.1:5055';
const label = process.argv[2] || 'after';
const output = path.join(__dirname, '..', 'instance', 'ads_polish_screenshots', label);
fs.mkdirSync(output, { recursive: true });

(async () => {
  const browser = await chromium.launch({
    headless: true,
    executablePath: 'C:/Users/user/AppData/Local/ms-playwright/chromium-1260/chrome-win64/chrome.exe',
  });
  try {
    const loginContext = await browser.newContext({ viewport: { width: 390, height: 844 } });
    const loginPage = await loginContext.newPage();
    await loginPage.goto(base + '/login', { waitUntil: 'domcontentloaded' });
    await loginPage.locator('#email').fill('demo-viewer@kimbela.local');
    await loginPage.locator('#password').fill('DemoViewer123!');
    await loginPage.locator('#loginSubmitButton').click();
    await loginPage.waitForURL(/user_dashboard|dashboard/, { timeout: 20000 });
    const state = await loginContext.storageState();
    await loginContext.close();

    for (const width of [360, 390, 430, 768, 1280]) {
      const context = await browser.newContext({ viewport: { width, height: 900 }, storageState: state });
      await context.route('**/api/ads/*', async route => {
        if (route.request().method() === 'POST') {
          await route.fulfill({ status: 200, contentType: 'application/json', body: '{"success":true,"counted":false}' });
        } else await route.continue();
      });
      const page = await context.newPage();
      await page.goto(base + '/user_dashboard', { waitUntil: 'domcontentloaded' });
      await page.waitForTimeout(700);
      if (label === 'after') {
        await page.locator('#kbWelcomeCarousel').screenshot({
          path: path.join(output, `carousel-community-${width}.png`),
        });
        const dots = page.locator('#kbWelcomeCarousel .kb-carousel-dot');
        await dots.last().click();
        assert.equal(await dots.last().getAttribute('aria-selected'), 'true');
        for (const placement of ['dashboard-top', 'dashboard-sidebar', 'dashboard-vertical', 'dashboard-spotlight', 'sponsored']) {
          const card = page.locator(`[data-ad-placement="${placement}"]`).first();
          assert(await card.count(), `${placement} missing at ${width}px`);
          await card.scrollIntoViewIfNeeded();
          await page.waitForTimeout(350);
          await card.screenshot({ path: path.join(output, `${placement}-${width}.png`) });
        }
        if (width === 390 || width === 1280) {
          for (let attempt = 0; attempt < 6; attempt++) {
            if (await page.locator('.sponsored-feed-card[data-ad-kind="campaign"]').count() >= 3) break;
            await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
            await page.waitForTimeout(700);
          }
          const feedCards = page.locator('.sponsored-feed-card[data-ad-kind="campaign"]');
          const count = await feedCards.count();
          for (let index = 0; index < count; index++) {
            const card = feedCards.nth(index);
            const id = await card.getAttribute('data-ad-id');
            await card.scrollIntoViewIfNeeded();
            await page.waitForTimeout(350);
            await card.screenshot({ path: path.join(output, `feed-campaign-${id}-${width}.png`) });
          }
          assert(count >= 3, `Only ${count} paid feed slots at ${width}px`);
        }
      }
      await page.screenshot({ path: path.join(output, `home-${width}.png`), fullPage: true });
      const metrics = await page.evaluate(() => ({
        viewport: innerWidth, scrollWidth: document.documentElement.scrollWidth,
        carousel: document.querySelector('#kbWelcomeCarousel')?.getBoundingClientRect().toJSON(),
        placements: [...document.querySelectorAll('[data-ad-placement]')].map(node => ({
          placement: node.dataset.adPlacement, id: node.dataset.adId,
          rect: node.getBoundingClientRect().toJSON(),
        })),
      }));
      fs.writeFileSync(path.join(output, `home-${width}.json`), JSON.stringify(metrics, null, 2));
      if (label === 'after') {
        assert(metrics.scrollWidth <= width + 1, `Horizontal overflow at ${width}px`);
        const compact = metrics.placements.filter(item => ['dashboard-sidebar', 'dashboard-vertical'].includes(item.placement));
        if (width <= 768) {
          assert(compact.every(item => item.rect.height <= 161), `Compact card too tall at ${width}px`);
          assert(compact.every(item => item.rect.width <= width), `Compact card too wide at ${width}px`);
        }
        if (width === 390) {
          const dots = page.locator('#kbWelcomeCarousel .kb-carousel-dot');
          const card = page.locator('.sponsored-feed-card').first();
          await card.evaluate(element => element.scrollIntoView({ block: 'center' }));
          await page.waitForTimeout(50);
          assert(await card.evaluate(element => element.classList.contains('ad-enter-visible')),
            'IntersectionObserver did not trigger ad entrance');
          await card.evaluate(element => {
            element.classList.remove('ad-enter-visible');
            void element.offsetWidth;
            element.classList.add('ad-enter-visible');
          });
          for (const [frame, delay] of [[0, 0], [125, 125], [300, 175]]) {
            if (delay) await page.waitForTimeout(delay);
            const state = await card.evaluate(element => ({
              opacity: getComputedStyle(element).opacity,
              transform: getComputedStyle(element).transform,
            }));
            fs.writeFileSync(path.join(output, `animation-${frame}.json`), JSON.stringify(state));
            await page.screenshot({ path: path.join(output, `animation-${frame}.png`) });
          }
          await dots.last().click();
          const carousel = page.locator('#kbWelcomeCarousel');
          await carousel.evaluate(element => {
            const start = new Touch({ identifier: 1, target: element, clientX: 260, clientY: 100 });
            const end = new Touch({ identifier: 1, target: element, clientX: 80, clientY: 100 });
            element.dispatchEvent(new TouchEvent('touchstart', { touches: [start], bubbles: true }));
            element.dispatchEvent(new TouchEvent('touchend', { changedTouches: [end], bubbles: true }));
          });
          assert.equal(await dots.first().getAttribute('aria-selected'), 'true', 'Swipe did not rotate carousel');
          await page.evaluate(() => {
            Object.defineProperty(document, 'hidden', { configurable: true, get: () => true });
            document.dispatchEvent(new Event('visibilitychange'));
          });
          await page.waitForTimeout(3000);
          assert.equal(await dots.first().getAttribute('aria-selected'), 'true', 'Hidden tab did not pause carousel');
        }
      }
      await page.goto(base + '/groups/1', { waitUntil: 'domcontentloaded' });
      await page.waitForTimeout(700);
      await page.screenshot({ path: path.join(output, `group-${width}.png`), fullPage: true });
      if (label === 'after') {
        const groupCard = page.locator('.sponsored-feed-card').first();
        assert(await groupCard.count(), `Group ad missing at ${width}px`);
        await groupCard.screenshot({ path: path.join(output, `group-ad-${width}.png`) });
      }
      await context.close();
      console.log(`${width}px: scrollWidth ${metrics.scrollWidth}, placements ${metrics.placements.length}`);
    }
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
