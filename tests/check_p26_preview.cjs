// 运行页面自己的启动、会话选择与恢复代码，禁止发起请求。
const assert = require("node:assert/strict");
const { randomUUID } = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const html = fs.readFileSync(path.join(__dirname, "../kb/web/query.html"), "utf8");
const startup = html.slice(html.indexOf("    const $ ="), html.indexOf("    let historyAvailable"));
const ids = html.slice(html.indexOf("    function storageRead"), html.indexOf("    function readSessionId"));
const func = name => html.match(new RegExp("^    function " + name + "\\(.*?\\) \\{[\\s\\S]*?^    \\}", "m"))[0];
const storage = () => {
    const store = new Map();
    return {getItem: key => store.get(key), setItem: (key, value) => store.set(key, value),
            removeItem: key => store.delete(key)};
};
const window = {localStorage: storage(), sessionStorage: storage()};
function open(pathname) {
    const notice = {replaceChildren(...items) { this.items = items; }};
    const document = {querySelector: key => key === ".notice" ? notice : {}, createElement: () => ({})};
    return vm.runInNewContext([startup, ids, func("readSessionId"), func("readSavedTask"),
        "({sessionId, SESSION_KEY, ACTIVE_KEY, sameMode, readSavedTask, notice, memoryPrefix})"].join("\n"),
        {crypto: {randomUUID}, window, document, location: {pathname}, notice});
}
const base = open("/query.html"), trial = open("/p26.html"), p27 = open("/p27.html");
assert.equal(p27.notice.items[1].href, "/query.html");
assert.ok(p27.sessionId.startsWith("p27_"));
assert.equal(open("/p27.html").sessionId, p27.sessionId);
assert.equal(open("/chat.html").sessionId, base.sessionId);
const p32 = open("/p32.html"), pages = [base, trial, p27, p32];
assert.match(p32.notice.items[0], /分开保存/);
assert.equal(p32.notice.items[1].href, "/query.html");
assert.ok(p32.sessionId.startsWith("p32_"));
assert.equal(open("/p32.html").sessionId, p32.sessionId);
assert.equal(new Set(pages.map(r=>r.SESSION_KEY)).size, 4);
assert.equal(new Set(pages.map(r=>r.ACTIVE_KEY)).size, 4);
for (const page of pages) {
    assert.equal(page.memoryPrefix, page===p32 ? '/p32' : '');
    for (const sid of ['p27_bad', 'p26_bad', 'P27_'+randomUUID(), 'p32_bad', 'P32_'+randomUUID()]) assert.ok(!page.sameMode(sid));
    for (const other of pages) assert.equal(page.sameMode(other.sessionId),page===other);
}
assert.equal(trial.notice.items[1].href, "/query.html");
assert.notEqual(base.SESSION_KEY, trial.SESSION_KEY);
assert.notEqual(base.ACTIVE_KEY, trial.ACTIVE_KEY);
assert.ok(trial.sessionId.startsWith("p26_"));
assert.ok(!base.sameMode(trial.sessionId) && !trial.sameMode(base.sessionId));
assert.equal(open("/query.html").sessionId, base.sessionId);
assert.equal(open("/p26.html").sessionId, trial.sessionId);
for (const from of pages) for (const to of pages) {
    if (from === to) continue;
    const task = {session_id: from.sessionId, query_id: randomUUID(), question: "q", stream: true};
    window.sessionStorage.setItem(from.ACTIVE_KEY, JSON.stringify(task));
    window.sessionStorage.setItem(to.ACTIVE_KEY, JSON.stringify(task));
    assert.equal(from.readSavedTask().session_id, from.sessionId);
    assert.equal(to.readSavedTask(), null);
}
const host = {element:(tag,cls,text)=>({tag,cls,text,children:[],append(child){this.children.push(child);}})};
vm.runInNewContext(func("renderMemoryRefs"), host);
let rendered;
host.renderMemoryRefs({after:node=>{rendered=node;}},[
    {marker:"M1",text:"该条记忆已失效",cited:true},
    {marker:"M2",text:"测试条件",cited:false}
]);
assert.match(rendered.children[0].text,/本轮引用 1 条/);
assert.match(rendered.children[1].text,/\[M1\] 本轮引用 · 该条记忆已失效/);
assert.match(rendered.children[2].text,/\[M2\] 候选召回 · 测试条件/);
console.log("PASS: separate sessions, task recovery, preview notice, reference order and return link");
