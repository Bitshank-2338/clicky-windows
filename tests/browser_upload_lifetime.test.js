const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const assert = require('node:assert/strict');
const {pathToFileURL} = require('node:url');

const playwrightModule = process.env.CLICKY_PLAYWRIGHT_MODULE;
const executablePath = process.env.CLICKY_CHROMIUM_PATH;
if (!playwrightModule || !executablePath) {
  console.log('Live upload lifetime test skipped: set CLICKY_PLAYWRIGHT_MODULE and CLICKY_CHROMIUM_PATH.');
  process.exit(0);
}

const {chromium} = require(playwrightModule);
(async () => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'clicky-upload-lifetime-'));
  const stagedFile = path.join(directory, 'approved.txt');
  fs.writeFileSync(stagedFile, 'approved fixture bytes');
  const browser = await chromium.launch({headless:true, executablePath});
  try {
    const page = await browser.newPage();
    await page.goto(pathToFileURL(path.resolve('tests/fixtures/browser_upload_lifetime.html')).href);
    const cdp = await page.context().newCDPSession(page);
    const document = await cdp.send('DOM.getDocument');
    const input = await cdp.send('DOM.querySelector', {nodeId:document.root.nodeId, selector:'#upload'});
    await cdp.send('DOM.setFileInputFiles', {nodeId:input.nodeId, files:[stagedFile]});
    await page.locator('#read').click();
    await page.waitForFunction(() => document.querySelector('#result').textContent !== '');
    assert.equal(await page.locator('#result').textContent(), 'approved fixture bytes');
    assert.equal(fs.readFileSync(stagedFile, 'utf8'), 'approved fixture bytes');
    console.log('Live Chromium upload lifetime: delayed page read succeeded while approved snapshot remained staged.');
  } finally {
    await browser.close();
    const resolved = fs.realpathSync(directory);
    assert.equal(path.dirname(resolved), fs.realpathSync(os.tmpdir()));
    assert.ok(path.basename(resolved).startsWith('clicky-upload-lifetime-'));
    fs.rmSync(resolved, {recursive:true, force:true});
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
