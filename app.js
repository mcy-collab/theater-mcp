"use strict";
const q=id=>document.getElementById(id);
const fval=(form,k)=>new FormData(form).get(k);
const run=async (path,body,token)=>{const headers={};if(body!==undefined)headers["Content-Type"]="application/json";if(token)headers.Authorization="Bearer "+token;const response=await fetch(path,{method:body===undefined?"GET":"POST",headers,body:body===undefined?undefined:JSON.stringify(body)});const data=await response.json();if(!response.ok||!data.ok){const e=new Error(data.error?.message||"操作没有确认");e.code=data.error?.code;throw e}return data};
const notice=(text,err=false)=>{const el=q("notice");el.hidden=false;el.dataset.error=err;el.textContent=text};
const show=(name)=>{for(const k of ["loginPanel","agentPanel","desk"])q(k).hidden=k!==name};
const event=(id,fn,type="click")=>q(id).addEventListener(type,async ev=>{ev.preventDefault();const button=ev.submitter||ev.currentTarget;button.disabled=true;try{await fn(ev.currentTarget)}catch(e){notice(e.message,true)}finally{button.disabled=false;if(id==="confirmRole"||id==="returnRole")updateRole()}});
const form=(id,fn)=>event(id,fn,"submit");
const option=(value,text)=>{const el=document.createElement("option");el.value=value;el.textContent=text;return el};
const list=(id,rows,make)=>{const el=q(id);el.replaceChildren(...rows.map(row=>{const li=document.createElement("li");make(li,row);return li}))};
const makeBtn=(txt,fn)=>{const b=document.createElement("button");b.className="ghost";b.type="button";b.textContent=txt;b.onclick=async()=>{b.disabled=true;try{await fn()}catch(e){notice(e.message,true)}finally{b.disabled=false}};return b};
let scene="",script="",activeRole="",admin=false,agentToken="",claimed=null,dispatchID=null,dispatchBody="",state=null;
function select(id,rows,selected,name,empty){const st=q(id);st.replaceChildren(...rows.map(r=>option(r.id,name(r))));if(!rows.length)st.append(option("",empty));if(rows.some(r=>r.id===selected))st.value=selected;return st.value}
function clearLoginToken(){q("newToken").hidden=true;q("newToken").textContent=""}
function sceneNeeded(){if(!scene)throw new Error("先创建或选一幕");return scene}
async function load(pickScript,pickScene){
  if(pickScript!==undefined)script=pickScript;
  if(pickScene!==undefined)scene=pickScene;
  let data=await run("/api/state"+(scene?"?scene_id="+encodeURIComponent(scene):""));
  const prev=scene;
  script=select("scripts",data.scripts,script,r=>r.title,"尚无剧目");
  const ss=data.scenes.filter(x=>x.script===script);
  scene=select("scenes",ss,scene,r=>(r.parent?"子幕 · ":"")+r.title,"尚无幕");
  if(prev!==scene&&scene)data=await run("/api/state?scene_id="+encodeURIComponent(scene));
  state=data;
  const current=ss.find(r=>r.id===scene);
  q("sceneTitle").textContent=current?.title||"尚未选幕";
  q("sceneSetup").textContent=current?.setup||"";
  q("lines").replaceChildren(...data.lines.map(l=>{const div=document.createElement("div");div.className="line";const who=document.createElement("strong");who.textContent=l.speaker;div.append(who,document.createTextNode(l.text));return div}));
  const choices=new Set(Array.from(q("agentChoices").querySelectorAll("input:checked")).map(x=>x.value));
  q("agentChoices").replaceChildren(...data.agents.filter(a=>a.active).map(a=>{const l=document.createElement("label");l.className="tick";const cb=document.createElement("input");cb.type="checkbox";cb.name="agent";cb.value=a.id;cb.checked=choices.has(a.id);l.append(cb,document.createTextNode(a.name));return l}));
  if(!q("agentChoices").children.length)q("agentChoices").textContent="还没有可用小机，请先登记。";
  list("registered",data.agents,(li,a)=>{li.textContent=a.name+(a.active?"":" · 已撤销");if(a.active)li.append(makeBtn("撤销令牌",async()=>{await run("/api/agents/revoke",{agent_id:a.id});clearLoginToken();await load();notice("令牌已撤销")}))});
  const status={queued:"待领取",claimed:"已领取",submitted:"已回稿"};
  list("receipts",data.jobs,(li,j)=>li.textContent=j.name+" · "+status[j.status]+" · "+j.id.slice(0,8));
  q("providerState").textContent=data.provider_configured?"模型已配置；仅在主动选「使用已配置模型」时请求。":"历史角色模型未配置；仍可用预置角色卡和模拟回幕。";
  activeRole=select("roles",data.roles,activeRole,r=>r.name+" · "+r.scene_title+" · "+(r.status==="draft"?"待确认":"已入场"),"尚无角色卡");
  updateRole();
}
function updateRole(){const r=state?.roles.find(x=>x.id===activeRole);q("roleInfo").textContent=r?(r.bio+"\n"+(r.voice||"")+"\n原幕："+r.scene_title+" · "+(r.mode==="demo"?"示例角色卡":"模型角色卡")):"";q("confirmRole").disabled=!r||r.status!=="draft";q("returnRole").querySelector("button").disabled=!r||r.status!=="active"}
event("showOperator",async()=>{show(admin?"desk":"loginPanel")});
event("showAgent",async()=>{clearLoginToken();show("agentPanel")});
form("login",async f=>{await run("/api/login",{key:fval(f,"key")});f.reset();admin=true;await load();show("desk");notice("已进入后台")});
event("logout",async()=>{await run("/api/logout",{});admin=false;clearLoginToken();state=null;scene="";script="";q("lines").replaceChildren();show("loginPanel");notice("后台已锁住")});
q("scripts").addEventListener("change",()=>load(q("scripts").value,"").catch(e=>notice(e.message,true)));
q("scenes").addEventListener("change",()=>load(undefined,q("scenes").value).catch(e=>notice(e.message,true)));
q("roles").addEventListener("change",()=>{activeRole=q("roles").value;updateRole()});
form("createScript",async f=>{const x=await run("/api/scripts",{title:fval(f,"title")});f.reset();await load(x.script_id,x.scene_id);notice("剧目已建好")});
form("createScene",async f=>{if(!script)throw new Error("先创建或选一部剧目");const x=await run("/api/scenes",{script_id:script,parent_id:fval(f,"branch")?sceneNeeded():null,title:fval(f,"title"),setup:fval(f,"setup")});f.reset();await load(script,x.scene_id);notice("已进入新一幕")});
form("writeLine",async f=>{await run("/api/lines",{scene_id:sceneNeeded(),speaker:fval(f,"speaker"),text:fval(f,"text")});f.reset();await load();notice("台词已记下")});
form("register",async f=>{clearLoginToken();const a=await run("/api/agents",{name:fval(f,"name")});const p=q("newToken");p.textContent="登记成功。仅当前显示，请留好自己的令牌：\n"+a.token;p.hidden=false;f.reset();await load();notice("小机已登记；令牌仅当前显示")});
form("dispatch",async f=>{
  const ids=Array.from(f.querySelectorAll("input[name=agent]:checked")).map(x=>x.value);
  if(!ids.length)throw new Error("至少点选一台小机");
  const b={scene_id:sceneNeeded(),agent_ids:ids,instruction:fval(f,"instruction")};const encoded=JSON.stringify(b);
  if(!dispatchID||encoded!==dispatchBody){dispatchID=Array.from(crypto.getRandomValues(new Uint8Array(15)),x=>x.toString(16).padStart(2,"0")).join("");dispatchBody=encoded}
  const r=await run("/api/dispatch",{...b,request_id:dispatchID});dispatchID=null;dispatchBody="";f.reset();await load();notice("已确认 "+r.jobs.length+" 单，均锁定当前幕");
});
event("refresh",async()=>{await load();notice("本幕台词和回执已刷新")});
form("makeRole",async f=>{const r=await run("/api/roles/generate",{scene_id:sceneNeeded(),mode:fval(f,"mode"),seed:fval(f,"seed")});activeRole=r.role_id;f.reset();await load();notice("角色卡已保存为草稿，等你确认入场")});
event("confirmRole",async()=>{const r=await run("/api/roles/confirm",{role_id:activeRole});await load(scene===r.scene_id?script:state.scenes.find(x=>x.id===r.scene_id)?.script,r.scene_id);notice("角色已进入它的原幕")});
form("returnRole",async f=>{if(!activeRole)throw new Error("先选一个已入场角色");const r=await run("/api/roles/return",{role_id:activeRole,mode:fval(f,"mode")});const dest=state.scenes.find(x=>x.id===r.scene_id);await load(dest?.script,r.scene_id);notice((r.mode==="demo"?"模拟回稿":"模型回稿")+"已写入角色原幕")});
event("export",async()=>{if(!script)throw new Error("先选一部剧目");const data=await run("/api/export?script_id="+encodeURIComponent(script));const url=URL.createObjectURL(new Blob([JSON.stringify(data.archive,null,2)],{type:"application/json"}));const a=document.createElement("a");a.href=url;a.download="剧场存档.json";a.click();setTimeout(()=>URL.revokeObjectURL(url),3000);notice("已准备剧目存档；不含小机令牌或任务")});
form("importArchive",async f=>{const file=fval(f,"archive");if(!file||file.size>2*1024*1024)throw new Error("需要不超过 2 MiB 的 JSON 存档");const r=await run("/api/import",{archive:JSON.parse(await file.text())});f.reset();await load(r.script_id,r.scene_id);notice("存档已导入为独立新剧目")});
form("importText",async f=>{const r=await run("/api/import/text",{title:fval(f,"title"),text:fval(f,"text")});f.reset();await load(r.script_id,r.scene_id);notice("文本已导入新剧目")});
const ownToken=()=>{if(!agentToken)throw new Error("先输入小机独立令牌");return agentToken};
async function poll(){const data=await run("/api/agent/poll",undefined,ownToken());const map={queued:"待领取",claimed:"已领取",submitted:"已提交"};list("agentJobs",data.jobs,(li,j)=>li.textContent=map[j.status]+" · "+j.job_id.slice(0,8));return data}
form("agentLogin",async f=>{const token=String(fval(f,"token")||"").trim();await run("/api/agent/poll",undefined,token);agentToken=token;claimed=null;q("claimed").hidden=true;q("submit").reset();f.reset();await poll();notice("已显示自己的任务列表")});
event("claim",async()=>{const r=await run("/api/agent/claim",{},ownToken());if(!r.job){claimed=null;q("claimed").hidden=true;notice("没有待领任务");return}claimed=r.job;const ctx=claimed.context;q("claimTitle").textContent=ctx.script_title+" / "+ctx.scene_title;q("claimSetup").textContent=ctx.scene_setup;q("claimInstruction").textContent=ctx.instruction;list("claimLines",ctx.lines,(li,l)=>li.textContent=l.speaker+"："+l.text);q("claimed").hidden=false;await poll();notice("已领取，回稿会写进原幕")});
form("submit",async f=>{if(!claimed)throw new Error("请先领取");const r=await run("/api/agent/submit",{job_id:claimed.job_id,claim_token:claimed.claim_token,text:fval(f,"text")},ownToken());claimed=null;f.reset();q("claimed").hidden=true;await poll();notice(r.replayed?"原稿早已入幕，未重复写入":"回稿已写入原幕")});
run("/api/state").then(()=>{admin=true;return load()}).then(()=>show("desk")).catch(()=>{show("loginPanel")});

