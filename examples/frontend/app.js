"use strict";
const at = id => document.getElementById(id);
const say = message => { at("notice").textContent = message; };
let request = null;
async function call(path, payload) {
  const response = await fetch(path, {
    method: payload === undefined ? "GET" : "POST",
    credentials: "same-origin",
    headers: payload === undefined ? {} : {"Content-Type": "application/json"},
    body: payload === undefined ? undefined : JSON.stringify(payload),
    redirect: "error"
  });
  const data = await response.json();
  if (!response.ok || !data.ok) throw Error(data.error || "未能确认，先刷新检查。");
  return data;
}
function listing(id, entries) {
  at(id).replaceChildren(...entries.map(text => {
    const li = document.createElement("li");
    li.textContent = text;
    return li;
  }));
}
async function refresh() {
  const previous = at("scenes").value;
  let data = await call("/example/state" + (previous ? "?scene_id=" + encodeURIComponent(previous) : ""));
  at("scenes").replaceChildren(...data.scenes.map(s => {
    const option = document.createElement("option");
    option.value = s.id;
    const title = data.scripts.find(x => x.id === s.script)?.title || "剧目";
    option.textContent = title + " · " + s.title;
    return option;
  }));
  if (previous && data.scenes.some(s => s.id === previous)) at("scenes").value = previous;
  if (!previous && at("scenes").value) data = await call("/example/state?scene_id=" + encodeURIComponent(at("scenes").value));
  const chosen = new Set([...at("agents").querySelectorAll("input:checked")].map(x => x.value));
  at("agents").replaceChildren(...data.agents.filter(a => a.active).map(a => {
    const label = document.createElement("label");
    const input = document.createElement("input");
    input.type = "checkbox";
    input.value = a.id;
    input.checked = chosen.has(a.id);
    label.append(input, document.createTextNode(a.name + " "));
    return label;
  }));
  const labels = {queued: "待领取", claimed: "已领取", submitted: "已回稿"};
  listing("jobs", data.jobs.map(j => j.name + "：" + (labels[j.status] || j.status)));
  listing("lines", data.lines.map(l => l.speaker + "：" + l.text));
  if (!data.scenes.length) say("先到剧场原网页新建剧目和演员，再回来刷新。");
}
at("login").addEventListener("submit", async e => {
  e.preventDefault();
  try {
    await call("/example/session", {key: at("key").value});
    at("login").reset();
    at("login").hidden = true;
    at("desk").hidden = false;
    say("已连接。请先在原剧场中创建剧目、登记小机。");
    await refresh();
  } catch (err) { say(err.message); }
});
for (const [id,event] of [["refresh","click"],["scenes","change"]]) {
  at(id).addEventListener(event, () => refresh().catch(err => say(err.message)));
}
at("dispatch").addEventListener("submit", async e => {
  e.preventDefault();
  const action = {scene_id: at("scenes").value,
    agent_ids: [...at("agents").querySelectorAll("input:checked")].map(x => x.value).sort(),
    instruction: at("instruction").value.trim()};
  if (!action.scene_id || !action.agent_ids.length || !action.instruction) {
    say("请选择原幕和至少一只已登记的小机，再写接戏说明。");
    return;
  }
  const signature = JSON.stringify(action);
  if (!request || request.signature !== signature) request = {signature, id: crypto.randomUUID()};
  const btn = e.submitter;
  if (btn) btn.disabled = true;
  try {
    await call("/example/dispatch", {...action, request_id: request.id});
    request = null;
    at("instruction").value = "";
    say("已派单，尚不是已接戏。小机回稿后刷新这一幕。");
    await refresh();
  } catch (err) {
    say(err.message + " 未确认时不要往别幕重新派；先刷新查看，重试保留原请求。");
  } finally { if (btn) btn.disabled = false; }
});
