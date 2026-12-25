const assert = require("node:assert/strict")
const fs = require("node:fs")
const vm = require("node:vm")
const page = fs.readFileSync("kb/web/query.html","utf8")
const fragment = page.slice(page.indexOf("function markedSources"), page.indexOf("function safeImageUrl"))
function element(tag, cls, text) {
  return {tag, cls, textContent:text||"", children:[], append(...nodes){this.children.push(...nodes)},
    replaceChildren(){this.children=[]},get childElementCount(){return this.children.length}}
}
const box = {element, safeHttpUrl:s=>s?.startsWith("https://") ? s : null}
vm.runInNewContext(fragment,box)
const view={sources:element("div"),images:element("div")}
const citations=[{file_title:"甲"},{file_title:"乙"},{file_title:"丙",source_url:"https://example.org/"}]
box.renderSources(view,citations,[],"[M1] [2] [2] 【3】 [99] `[1]`")
const [heading, used, other]=view.sources.children
assert.equal(heading.textContent,"回答标注的来源")
assert.equal(used.children.length,2)
assert.equal(used.children[0].textContent,"[2] 乙")
assert.equal(used.children[1].children[0].textContent,"[3] 丙")
assert.equal(other.tag,"details")
assert.equal(other.children[1].children[0].textContent,"[1] 甲")
assert.deepEqual([...box.markedSources("[1, 3] [2](url) [M1] [4]",3)],[1,3])
box.renderSources(view,citations,[],"没有依据 [M1]")
assert.equal(view.sources.children.length,1)
assert.equal(view.sources.children[0].tag,"details")
box.renderSources(view,[],[],"")
assert.equal(view.sources.hidden,true)
assert.match(page,/record\.image_urls \?\? record\.images, text\)/)
assert.match(page,/data\.image_urls \?\? data\.images, data\.answer\)/)
console.log("PASS: only answer markers highlighted, original numbering, expandable candidates, history and stream")
