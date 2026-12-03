"""The launcher's PANEL: a local page for server settings and character editing.

Served at `http://127.0.0.1:<port>/panel` by the game server, or by `python -m ddo_offline panel` (a small
web server of its own on port 8081) when the game isn't running, so the panel opens straight from the
launcher. It edits the local player's account; Co-Op guests' copies on a host follow the guest's own
settings, which travel with their characters.
"""

from __future__ import annotations

import json
from http import HTTPStatus
from pathlib import Path
from typing import Any, Optional

from . import server_settings as ss

PANEL_PORT = 8081


def panel_state(account: str, db_path: Path) -> dict[str, Any]:
    return {
        "account": account,
        "settings": ss.get_settings(account, db_path),
        "characters": ss.list_characters(account, db_path),
        "entitlements": ss.entitlement_catalog(db_path),
        "past_life_options": {k: list(v) for k, v in ss.PAST_LIFE_KINDS.items()},
        "max_level": ss.MAX_LEVEL,
        "past_life_max": ss.PAST_LIFE_MAX_STACKS,
    }


def handle_panel_api(method: str, path: str, data: dict[str, Any], account: str, db_path: Path) -> Optional[tuple[int, str, str]]:
    """`/api/panel/*` for the web router. Returns None for other paths."""
    if not path.startswith("/api/panel"):
        return None
    try:
        if path == "/api/panel/ping":
            return HTTPStatus.OK, "application/json", json.dumps({"ok": True})
        if method == "GET" and path == "/api/panel/state":
            return HTTPStatus.OK, "application/json", json.dumps(panel_state(account, db_path))
        if method == "POST" and path == "/api/panel/settings":
            out = ss.save_settings(account, dict(data.get("changes") or {}), db_path)
            return HTTPStatus.OK, "application/json", json.dumps({"ok": True, "settings": out})
        if method == "POST" and path == "/api/panel/character":
            ch = ss.update_character(account, str(data.get("iid", "")), dict(data.get("changes") or {}), db_path)
            return HTTPStatus.OK, "application/json", json.dumps({"ok": True, "character": ch})
    except ValueError as exc:
        return HTTPStatus.BAD_REQUEST, "application/json", json.dumps({"error": str(exc)})
    return HTTPStatus.NOT_FOUND, "application/json", json.dumps({"error": "Unknown panel endpoint"})


PANEL_HTML = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>DDO Offline · Panel</title>
<style>
:root{--bg:#0c0a0a;--panel:#171112;--panel2:#1f1717;--line:#4a2c1c;--gold:#eed317;--gold2:#c9a24a;--text:#f2ece4;
--muted:#a89a8c;--red:#9c1616;--red2:#c8321e;--green:#2e9e46;--sel:#654321}
*{box-sizing:border-box}
body{margin:0;background:radial-gradient(ellipse at top,#2a1412 0,#0c0a0a 60%);color:var(--text);font:13px Tahoma,Verdana,Segoe UI,sans-serif;min-height:100vh}
header{display:flex;align-items:center;gap:16px;padding:14px 22px;border-bottom:2px solid var(--line);background:linear-gradient(#241615,#120c0c)}
header h1{margin:0;font:bold 20px Georgia,serif;color:var(--gold);letter-spacing:.5px;text-shadow:0 1px 0 #000}
header .acct{margin-left:auto;color:var(--muted)} header .acct b{color:var(--text)}
main{display:grid;grid-template-columns:250px 1fr;gap:16px;padding:16px 22px;max-width:1200px;margin:auto}
.box{background:var(--panel);border:1px solid var(--line);border-radius:4px;box-shadow:inset 0 0 0 1px #000}
.box h2{margin:0;padding:8px 12px;font:bold 12px Tahoma,sans-serif;text-transform:uppercase;letter-spacing:1px;color:var(--gold2);
 background:linear-gradient(#2b1a17,#1a1010);border-bottom:1px solid var(--line)}
.chars div{padding:8px 12px;border-bottom:1px solid #2a1c18;cursor:pointer}
.chars div:hover{background:#2a1d18} .chars div.sel{background:#006400}
.chars small{display:block;color:var(--muted)} .chars div.sel small{color:#d8f0d8}
nav.tabs{display:flex;gap:2px;margin-bottom:-1px}
nav.tabs button{background:#1a1111;color:var(--muted);border:1px solid var(--line);border-bottom:none;padding:8px 16px;cursor:pointer;font:bold 12px Tahoma}
nav.tabs button.on{background:var(--panel);color:var(--gold)}
.pane{padding:16px;display:none} .pane.on{display:block}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:10px}
label.f{display:block;color:var(--muted);margin-bottom:4px}
input[type=number],input[type=text],textarea,select{width:100%;background:#0a0707;color:var(--text);border:1px solid #5a3a24;padding:6px;font:13px Tahoma}
textarea{height:90px;resize:vertical}
.row{display:flex;gap:12px;align-items:center;flex-wrap:wrap}
.btn{background:linear-gradient(#cc3412,#760e0a);color:#fff;border:1px solid var(--gold2);padding:7px 18px;font:bold 12px Georgia,serif;cursor:pointer;text-transform:uppercase;letter-spacing:.5px}
.btn:hover{filter:brightness(1.15)} .btn.dark{background:linear-gradient(#3a2a26,#1a1212)}
.pl h3{margin:14px 0 6px;color:var(--gold);font:bold 13px Georgia,serif;border-bottom:1px solid var(--line);padding-bottom:4px}
.pl .item{display:flex;align-items:center;justify-content:space-between;padding:5px 8px;background:var(--panel2);border:1px solid #2c1d18}
.pips{display:flex;gap:4px} .pip{width:16px;height:16px;border:1px solid var(--gold2);background:#0a0707;cursor:pointer;transform:rotate(45deg)}
.pip.on{background:radial-gradient(circle,#ffe680,#c98d1c)}
.toggle{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:8px 10px;background:var(--panel2);border:1px solid #2c1d18}
.toggle>span:first-child{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.sw{position:relative;width:42px;height:20px;flex:none} .sw input{display:none}
.sw span{position:absolute;inset:0;background:#3a1010;border:1px solid #6a2a1a;cursor:pointer}
.sw span:after{content:"";position:absolute;width:14px;height:14px;left:2px;top:2px;background:#bbb;transition:.15s}
.sw input:checked+span{background:#0f4a14;border-color:#2e9e46} .sw input:checked+span:after{left:24px;background:#fff}
.ent{max-height:520px;overflow:auto;padding-right:4px}
.ent h3{margin:12px 0 6px;color:var(--gold2);font:bold 12px Tahoma;text-transform:uppercase}
.muted{color:var(--muted)} .ok{color:#6fdc84} .err{color:#ff7b6b}
#toast{position:fixed;right:18px;bottom:18px;background:#1b1210;border:1px solid var(--gold2);padding:10px 14px;display:none}
.rate{display:flex;gap:6px;flex-wrap:wrap} .rate button{background:#1a1111;border:1px solid var(--line);color:var(--text);padding:4px 10px;cursor:pointer}
.rate button.on{background:var(--sel);color:yellow}
::-webkit-scrollbar{width:16px} ::-webkit-scrollbar-track{background:#390a02;border:1px solid #363636} ::-webkit-scrollbar-thumb{background:#6b2614;border:1px solid #363636}
</style></head>
<body>
<header><h1>DDO Offline &mdash; Panel</h1><span class="muted">Server settings &amp; character editor</span>
<span class="acct">Account: <b id="acct">&hellip;</b></span></header>
<main>
 <section class="box"><h2>Characters</h2><div class="chars" id="chars"><div class="muted">Loading&hellip;</div></div></section>
 <section>
  <nav class="tabs">
   <button data-t="char" class="on">Character</button><button data-t="lives">Past Lives</button>
   <button data-t="server">Server Settings</button><button data-t="ent">Expansions &amp; Packs</button>
  </nav>
  <div class="box">
   <div class="pane on" id="p-char"></div>
   <div class="pane" id="p-lives"></div>
   <div class="pane" id="p-server"></div>
   <div class="pane" id="p-ent"></div>
  </div>
 </section>
</main>
<div id="toast"></div>
<script>
let S=null, sel=null;
const $=id=>document.getElementById(id);
const pretty=n=>String(n).replace(/^(Expansion|AdventurePack|Race|Class|VIP)_/,'').replace(/_/g,' ').replace(/([a-z])([A-Z])/g,'$1 $2');
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function toast(msg,bad){const t=$('toast');t.textContent=msg;t.className=bad?'err':'ok';t.style.display='block';clearTimeout(t._h);t._h=setTimeout(()=>t.style.display='none',2600)}
async function api(path,body){const r=await fetch(path,body?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{});
 const j=await r.json().catch(()=>({error:'Bad response'})); if(!r.ok||j.error) throw new Error(j.error||r.statusText); return j}
document.querySelectorAll('nav.tabs button').forEach(b=>b.onclick=()=>{document.querySelectorAll('nav.tabs button').forEach(x=>x.classList.toggle('on',x===b));
 document.querySelectorAll('.pane').forEach(p=>p.classList.toggle('on',p.id==='p-'+b.dataset.t))});
async function load(){S=await api('/api/panel/state');$('acct').textContent=S.account;
 if(!sel&&S.characters.length) sel=S.characters[0].iid; renderChars();renderChar();renderLives();renderServer();renderEnt()}
function cur(){return S.characters.find(c=>c.iid===sel)}
function renderChars(){const el=$('chars');
 if(!S.characters.length){el.innerHTML='<div class="muted" style="cursor:default">No characters yet. Create one in game, then come back.</div>';return}
 el.innerHTML=S.characters.map(c=>`<div data-i="${c.iid}" class="${c.iid===sel?'sel':''}"><b>${esc(c.name)}</b><small>Level ${c.level} ${esc(c.class_name)}</small></div>`).join('');
 el.querySelectorAll('[data-i]').forEach(d=>d.onclick=()=>{sel=d.dataset.i;renderChars();renderChar();renderLives()})}
function needChar(el){if(cur())return false;el.innerHTML='<p class="muted">Pick a character on the left.</p>';return true}
function renderChar(){const el=$('p-char');if(needChar(el))return;const c=cur();
 el.innerHTML=`<div class="grid">
  <div><label class="f">Level (1&ndash;${S.max_level})</label><input type="number" id="c-level" min="1" max="${S.max_level}" value="${c.level}"></div>
  <div><label class="f">Experience</label><input type="number" id="c-xp" min="0" value="${c.xp}"></div>
  <div><label class="f">Gold (pp/gp total)</label><input type="number" id="c-gold" min="0" value="${c.gold}"></div></div>
  <p><label class="f">Notes</label><textarea id="c-notes">${esc(c.notes)}</textarea></p>
  <div class="row"><button class="btn" id="c-save">Save character</button><span class="muted">Changes apply the next time ${esc(c.name)} enters the world.</span></div>`;
 $('c-save').onclick=()=>saveChar({level:+$('c-level').value,xp:+$('c-xp').value,gold:+$('c-gold').value,notes:$('c-notes').value})}
async function saveChar(changes){try{const r=await api('/api/panel/character',{iid:sel,changes});
 Object.assign(cur(),r.character);renderChars();renderChar();renderLives();toast('Saved '+r.character.name)}catch(e){toast(e.message,true)}}
const KIND={heroic:'Heroic Past Lives',racial:'Racial Past Lives',iconic:'Iconic Past Lives',epic:'Epic Past Lives'};
function renderLives(){const el=$('p-lives');if(needChar(el))return;const c=cur(),pl=c.past_lives||{};
 el.innerHTML='<div class="pl">'+Object.keys(KIND).map(k=>`<h3>${KIND[k]}</h3><div class="grid">`+
  S.past_life_options[k].map(n=>{const v=(pl[k]||{})[n]||0;return `<div class="item"><span>${esc(n)}</span><span class="pips" data-k="${k}" data-n="${esc(n)}">`+
   [1,2,3].map(i=>`<span class="pip ${i<=v?'on':''}" data-v="${i}" title="${i} life${i>1?'s':''}"></span>`).join('')+'</span></div>'}).join('')+'</div>').join('')+
  '<p class="row" style="margin-top:14px"><button class="btn dark" id="pl-clear">Clear all</button><span class="muted">Click a gem to set how many lives (click the top gem again to remove one).</span></p></div>';
 el.querySelectorAll('.pips').forEach(p=>p.querySelectorAll('.pip').forEach(g=>g.onclick=()=>{
  const k=p.dataset.k,n=p.dataset.n,next=JSON.parse(JSON.stringify(cur().past_lives||{}));next[k]=next[k]||{};
  const now=next[k][n]||0,v=+g.dataset.v;next[k][n]=(now===v)?v-1:v;saveChar({past_lives:next})}));
 $('pl-clear').onclick=()=>saveChar({past_lives:{}})}
function sw(id,on){return `<label class="sw"><input type="checkbox" id="${id}" ${on?'checked':''}><span></span></label>`}
function renderServer(){const s=S.settings,el=$('p-server');
 const rates=[0.5,1,2,3,5,10,25];
 el.innerHTML=`<div class="grid">
  <div><label class="f">Experience rate (&times;)</label><input type="number" id="s-xp" step="0.1" min="0" max="100" value="${s.xp_rate}">
   <div class="rate" style="margin-top:6px">${rates.map(r=>`<button data-r="${r}" class="${r==s.xp_rate?'on':''}">${r}&times;</button>`).join('')}</div></div>
  <div><label class="f">Gold rate (&times;)</label><input type="number" id="s-gold" step="0.1" min="0" max="100" value="${s.gold_rate}"></div>
  <div><label class="f">DDO Points</label><input type="number" id="s-dp" min="0" value="${s.ddo_points}">
   <div class="rate" style="margin-top:6px">${[1000,5000,25000].map(p=>`<button data-p="${p}">+${p.toLocaleString()}</button>`).join('')}</div></div></div>
  <div class="grid" style="margin-top:14px">
   <div class="toggle"><span>VIP subscription</span>${sw('s-vip',s.vip)}</div>
   <div class="toggle"><span>Premium account</span>${sw('s-prem',s.premium)}</div>
   <div class="toggle"><span>Store charges DDO Points</span>${sw('s-charge',s.store_charges_points)}</div></div>
  <p class="muted">The experience rate counts for monsters, quests and store tomes. In a Co-Op session each player keeps their own rates.
  VIP and unlock changes apply at your next login.</p>
  <div class="row"><button class="btn" id="s-save">Save settings</button></div>`;
 el.querySelectorAll('[data-r]').forEach(b=>b.onclick=()=>{$('s-xp').value=b.dataset.r;el.querySelectorAll('[data-r]').forEach(x=>x.classList.toggle('on',x===b))});
 el.querySelectorAll('[data-p]').forEach(b=>b.onclick=()=>{$('s-dp').value=(+$('s-dp').value||0)+(+b.dataset.p)});
 $('s-save').onclick=()=>saveSettings({xp_rate:+$('s-xp').value,gold_rate:+$('s-gold').value,ddo_points:+$('s-dp').value,
  vip:$('s-vip').checked,premium:$('s-prem').checked,store_charges_points:$('s-charge').checked})}
async function saveSettings(changes){try{const r=await api('/api/panel/settings',{changes});S.settings=r.settings;renderServer();renderEnt();toast('Settings saved')}catch(e){toast(e.message,true)}}
function renderEnt(){const el=$('p-ent'),off=new Set(S.settings.disabled_entitlements||[]);
 if(!S.entitlements.length){el.innerHTML='<p class="muted">The unlock list comes from your DDO client. Press PLAY once (it imports it), then reopen the Panel.</p>';return}
 const groups={};S.entitlements.forEach(e=>(groups[e.group]=groups[e.group]||[]).push(e));
 const order=['Expansions','Adventure Packs','Races','Classes','VIP','Storage','Builds','Other'];
 el.innerHTML=`<div class="row"><input type="text" id="e-q" placeholder="Filter unlocks&hellip;" style="max-width:280px">
  <button class="btn dark" id="e-all">All on</button><button class="btn" id="e-save">Save unlocks</button></div><div class="ent" id="e-list">`+
  order.filter(g=>groups[g]).map(g=>`<h3>${g} (${groups[g].length})</h3><div class="grid">`+groups[g].map(e=>
   `<div class="toggle" data-name="${esc(e.name.toLowerCase())}"><span title="${esc(e.name)}">${esc(pretty(e.name))}</span>${sw('e-'+e.id,!off.has(e.id))}</div>`).join('')+'</div>').join('')+'</div>';
 $('e-q').oninput=()=>{const q=$('e-q').value.toLowerCase();el.querySelectorAll('.toggle').forEach(t=>t.style.display=t.dataset.name.includes(q)?'':'none')};
 $('e-all').onclick=()=>el.querySelectorAll('#e-list input').forEach(i=>i.checked=true);
 $('e-save').onclick=()=>saveSettings({disabled_entitlements:S.entitlements.filter(e=>!$('e-'+e.id).checked).map(e=>e.id)})}
setInterval(()=>fetch('/api/panel/ping').catch(()=>{}),60000);
load().catch(e=>{document.querySelector('main').innerHTML='<p class="err">Could not load the panel: '+esc(e.message)+'</p>'});
</script></body></html>"""


def serve_panel(cfg, port: int = PANEL_PORT, idle_minutes: float = 30.0, open_browser: bool = True) -> int:
    """Run a panel-only web server on this PC until it sits unused for `idle_minutes`."""
    import threading
    import time
    import webbrowser

    import dataclasses

    from .gls_server import LocalGLSServer
    from .web_ui import OfflineWebRouter

    router = OfflineWebRouter(
        db_path=cfg.resolve_path(cfg.database_path),
        world_name=cfg.world_name,
        ddo_install_dir=cfg.find_ddo_install(),
        panel_account=cfg.subscription_name,
    )
    last = {"t": time.time()}
    real_get, real_post = router.handle_get, router.handle_post

    def touch_get(path):
        last["t"] = time.time()
        return real_get(path)

    def touch_post(path, body):
        last["t"] = time.time()
        return real_post(path, body)

    router.handle_get, router.handle_post = touch_get, touch_post
    server = LocalGLSServer(dataclasses.replace(cfg, bind_host="127.0.0.1", gls_http_port=port), quiet=True, web_router=router)
    try:
        server.start(background=True)
    except OSError:
        # Already running (an earlier PANEL click): just open it.
        if open_browser:
            webbrowser.open(f"http://127.0.0.1:{port}/panel")
        return 0
    if open_browser:
        threading.Timer(0.3, lambda: webbrowser.open(f"http://127.0.0.1:{port}/panel")).start()
    try:
        while time.time() - last["t"] < idle_minutes * 60:
            time.sleep(5)
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()
    return 0
