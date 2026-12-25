// 独立浏览器回归，仅监听临时回环端口。不使用真实业务服务或客户数据。
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {createServer} = require('node:http');
const {join} = require('node:path');
const {chromium} = require('playwright');

async function main() {
  const html = readFileSync(join(__dirname, '../kb/web/query.html'));
  const activeKey = 'zhanggui.query.active.v1';
  const query_id = '00000000-0000-4000-8000-000000000007';
  let session_id, records = [], streams = 0, probes = 0, probeStatus = 204, closeStream = false;
  const server = createServer(async (request, response) => {
    const url = new URL(request.url, 'http://localhost');
    const reply = (value, status = 200) => {
      response.writeHead(status, {'Content-Type': 'application/json'});
      response.end(JSON.stringify(value));
    };
    if (url.pathname === '/query.html') {
      response.writeHead(200, {'Content-Type': 'text/html; charset=utf-8'});
      return response.end(html);
    }
    if (url.pathname === '/health') return reply({ok:true});
    if (url.pathname === '/memories') return reply({items:[], total:0});
    if (url.pathname.startsWith('/history/')) return reply({items:records});
    if (url.pathname === '/query') {
      let body = '';
      for await (const chunk of request) body += chunk;
      session_id = JSON.parse(body).session_id;
      return reply({session_id, query_id}, 202);
    }
    if (url.pathname === '/stream/' + session_id && url.searchParams.get('query_id') === query_id) {
      if (request.method === 'HEAD') { probes++; return reply({}, probeStatus); }
      streams++;
      if (closeStream) return reply({}, 204);
      response.writeHead(200, {'Content-Type':'text/event-stream', 'Cache-Control':'no-cache'});
      const event = (type, data) => response.write('event: ' + type + '\ndata: ' +
          JSON.stringify({session_id, query_id, ...data}) + '\n\n');
      if (streams === 1) {
        response.write('retry: 60000\n');
        event('ready', {});
        setTimeout(() => response.destroy(), 150);
      } else {
        event('final', {status:'completed', answer:'回放结果'});
        response.end();
      }
      return;
    }
    reply({}, 404);
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  let browser;
  try {
    browser = await chromium.launch({executablePath: process.env.CHROME_PATH, headless:true,
      args:['--disable-background-networking']});
    const page = await browser.newPage();
    const origin = 'http://127.0.0.1:' + server.address().port;
    await page.route('**/*', route => new URL(route.request().url()).origin === origin
      ? route.continue() : route.abort());
    page.setDefaultTimeout(5000);
    const saved = () => page.evaluate(key => sessionStorage.getItem(key), activeKey);
    const reload = async marker => {
      if (marker) await page.evaluate(([k, v]) => sessionStorage.setItem(k, v), [activeKey, marker]);
      await page.reload();
      await page.waitForSelector('#send:enabled');
      assert.equal(await saved(), null);
      assert.equal(await page.locator('.message.user').count(), 1);
    };
    await page.goto(origin + '/query.html');
    await page.check('#stream');
    await page.fill('#question', '合成问题');
    await page.click('#send');
    await page.waitForFunction(() => document.querySelector('#connection-label').textContent.includes('中断'));
    const marker = await saved();
    assert.ok(marker);
    const user = {role:'user', query_id, text:'合成问题'};
    const answer = {role:'assistant', id:query_id + ':assistant', text:'归档结果'};
    records = [user, answer, {...answer, query_id}];
    for (const attempt of [null, marker]) {
      await reload(attempt);
      assert.deepEqual(await page.locator('.assistant .answer').allTextContents(), ['归档结果']);
      assert.equal(await page.locator('.message.assistant').count(), 1);
      assert.deepEqual([probes, streams], [0, 1]);
    }
    records = [user];
    await reload(marker);
    assert.equal(await page.locator('.assistant .answer').textContent(), '回放结果');
    assert.deepEqual([probes, streams], [1, 2]);
    probeStatus = 404;
    await reload(marker);
    assert.deepEqual([probes, streams], [2, 2]);
    assert.equal(await page.locator('.message.assistant').count(), 0);
    const foreignMarker = JSON.stringify({...JSON.parse(marker), session_id:'other-session'});
    await reload(foreignMarker);
    assert.deepEqual([probes, streams], [2, 2]);
    assert.equal(await page.evaluate(() => localStorage.getItem('zhanggui.query.session.v1')), session_id);
    const interrupt = async () => {
      closeStream = true;
      await page.check('#stream');
      await page.fill('#question', '合成问题');
      await page.click('#send');
      await page.waitForSelector('#retry:visible');
      assert.ok(await saved());
      closeStream = false;
    };
    await interrupt();
    await page.evaluate(key => sessionStorage.removeItem(key), activeKey);
    probeStatus = 503;
    await page.click('#retry');
    await page.waitForSelector('#send:enabled');
    assert.ok(await page.isVisible('#retry'));
    assert.deepEqual([probes, streams], [3, 3]);
    probeStatus = 204;
    await page.click('#retry');
    await page.waitForSelector('#send:enabled');
    assert.equal(await page.locator('.assistant .answer').textContent(), '回放结果');
    assert.deepEqual([probes, streams], [4, 4]);
    await interrupt();
    records = [];
    await Promise.all([page.waitForEvent('load'), page.click('#new-chat')]);
    await page.waitForSelector('#send:enabled');
    assert.equal(await saved(), null);
    assert.deepEqual([probes, streams], [4, 5]);
    assert.notEqual(await page.evaluate(() => localStorage.getItem('zhanggui.query.session.v1')), session_id);
    console.log('PASS Chrome SSE disconnect, archive, replay, expiry and new session');
  } finally {
    if (browser) await browser.close();
    server.closeAllConnections();
    server.close();
  }
}
main().catch(error => { console.error(error.name, /query_recovery_browser\.js:\d+/.exec(error.stack)?.[0]); process.exitCode = 1; });
