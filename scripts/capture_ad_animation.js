const { chromium } = require('playwright');
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const output = path.join(__dirname, '..', 'instance', 'ads_polish_screenshots', 'animation');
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
    const card = page.locator('.sponsored-feed-card').first();
    await card.scrollIntoViewIfNeeded();
    await page.waitForTimeout(100);
    assert(await card.evaluate(element => element.classList.contains('ad-enter-visible')),
      'Entrance observer did not activate');
    await page.evaluate(() => {
      const original = document.querySelector('.sponsored-feed-card');
      const host = document.createElement('div');
      host.id = 'demo-animation-stage';
      Object.assign(host.style, {
        position: 'fixed', inset: '0 auto auto 0', width: '390px', height: '320px',
        padding: '16px', background: '#f7f8fa', zIndex: '2147483647',
      });
      const clone = original.cloneNode(true);
      clone.classList.remove('ad-enter-visible');
      host.appendChild(clone);
      document.body.appendChild(host);
    });
    await page.waitForTimeout(100);
    for (const frame of [0, 125, 250]) {
      await page.evaluate(frame => {
        const host = document.querySelector('#demo-animation-stage');
        const clone = document.querySelector('.sponsored-feed-card').cloneNode(true);
        clone.classList.add('ad-enter-visible');
        clone.style.animation = 'kb-ad-enter 250ms ease-out both paused';
        clone.style.animationDelay = `-${frame}ms`;
        host.replaceChildren(clone);
      }, frame);
      await page.waitForTimeout(30);
      const style = await page.locator('#demo-animation-stage .sponsored-feed-card').evaluate(element => ({
        opacity: getComputedStyle(element).opacity,
        transform: getComputedStyle(element).transform,
      }));
      fs.writeFileSync(path.join(output, `frame-${frame}.json`), JSON.stringify(style));
      await page.screenshot({ path: path.join(output, `frame-${frame}.png`),
        clip: { x: 0, y: 0, width: 390, height: 320 } });
    }
    console.log('Animation frames captured at 0, 125 and 250 ms');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
