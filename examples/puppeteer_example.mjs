// Open a page in the shared Chrome with Puppeteer and print its title.
//
// Run on the host, or on your machine while `periscope tunnel start` is running:
//
//   npm install puppeteer-core     # puppeteer-core doesn't download its own Chromium
//   node examples/puppeteer_example.mjs https://example.com
//
// Set PERISCOPE_CDP_URL if DevTools isn't at http://127.0.0.1:9222.

import puppeteer from "puppeteer-core";

const browserURL = process.env.PERISCOPE_CDP_URL ?? "http://127.0.0.1:9222";
const url = process.argv[2] ?? "https://example.com";

const browser = await puppeteer.connect({ browserURL });
const page = await browser.newPage();
try {
  await page.goto(url);
  console.log(await page.title());
} finally {
  await page.close(); // close only our tab
  // disconnect(), never close(): close() would shut down the shared Chrome for everyone.
  await browser.disconnect();
}
