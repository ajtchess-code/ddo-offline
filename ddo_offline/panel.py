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


def handle_panel_api(method: str, path: str, data: dict[str, Any], account: str, db_path: Path,
                     ddo_install_dir: Optional[Path] = None) -> Optional[tuple[int, str, str]]:
    """`/api/panel/*` for the web router. Returns None for other paths."""
    if not path.startswith("/api/panel"):
        return None
    try:
        if path == "/api/panel/ping":
            return HTTPStatus.OK, "application/json", json.dumps({"ok": True})
        if path == "/api/panel/icons":
            from .panel_icons import icons_or_start_build

            return HTTPStatus.OK, "application/json", json.dumps(icons_or_start_build(db_path, ddo_install_dir))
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
/* Skinned with the player's own launcher artwork (themes\DDO + en\ButtonFont), same rules as DDO.qss. */
@font-face{font-family:DDOButton;src:url(/panel/theme/ButtonFont.ttf)}
:root{--gold:#eed317;--gold2:#c9a24a;--text:#fff;--muted:#b8ad9e;--sel:#006400;--hover:#654321;--line:#5a3418}
*{box-sizing:border-box}
html{background:#000}
body{margin:0;color:var(--text);font:8.5pt Tahoma,Verdana,"MS Shell Dlg 2",sans-serif;min-height:100vh;
 background:#000 url(/panel/theme/Mainform_background.png) center top/cover fixed}
body:before{content:"";position:fixed;inset:0;background:rgba(0,0,0,.72);z-index:-1}
.frame{max-width:1180px;margin:18px auto;border-style:solid;border-width:32px 40px 38px 40px;
 border-image:url(/panel/theme/CTL_BG.png) 32 82 38 85 fill stretch;background:#000;min-height:640px}
header{display:flex;align-items:center;gap:14px;height:26px;padding:0 12px;margin:-14px -12px 12px;
 background:#1a0c07 url(/panel/theme/Popup_TitleBar.png) center/100% 100%}
header h1{margin:0;font:bold 11pt Georgia,"Times New Roman",serif;color:rgb(255,209,0);text-shadow:0 1px 1px #000}
header .sub{color:#d8c9a8;font-size:8pt}
header .acct{margin-left:auto;color:#d8c9a8} header .acct b{color:#fff}
main{display:grid;grid-template-columns:230px 1fr;gap:14px}
.box{background:#000;border:1px solid #363636}
.box h2{margin:0;padding:5px 8px;font:bold 8.5pt Tahoma;color:#fff;background:#000;border-bottom:1px solid #363636}
.chars div{padding:3px 6px;cursor:pointer;line-height:15px}
.chars div:hover{background:var(--hover);color:yellow}
.chars div.sel{background:var(--sel);font-weight:bold;color:#fff}
.chars small{display:block;color:#c9c9c9;font-weight:normal}
nav.tabs{display:flex;gap:4px;margin-bottom:8px}
.btn,nav.tabs button{font-family:DDOButton,Georgia,serif;font-size:10pt;color:#fff;text-transform:uppercase;letter-spacing:.3px;
 min-width:109px;height:30px;padding:0 14px;border:0;cursor:pointer;text-shadow:1px 1px 1px #000;
 background:url(/panel/theme/Button_Normal.png) center/100% 100% no-repeat}
.btn:hover,nav.tabs button:hover{background-image:url(/panel/theme/Button_Over.png)}
.btn:active,nav.tabs button.on{background-image:url(/panel/theme/Button_Pressed.png)}
nav.tabs button.on{color:yellow}
.pane{padding:12px;display:none;border:1px solid #363636;min-height:520px;background:rgba(0,0,0,.88)} .pane.on{display:block}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:6px 12px}
label.f{display:block;color:#fff;margin-bottom:3px}
input[type=number],input[type=text],textarea{width:100%;background:#000;color:#fff;border:1px solid #666;padding:3px 5px;font:8.5pt Tahoma}
input:focus,textarea:focus{outline:1px solid var(--gold2)}
textarea{height:80px;resize:vertical}
.row{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.pl h3,.ent h3{margin:12px 0 4px;color:var(--gold);font:bold 9pt Tahoma}
.pl .item{display:flex;align-items:center;justify-content:space-between;padding:3px 6px;background:#000}
.pl .item:hover{background:var(--hover);color:yellow}
.gi{width:32px;height:32px;flex:none;border:1px solid #8a6a2a;box-shadow:0 0 0 1px #000;background:#140b06 center/cover;image-rendering:auto}
.gi.none{background:radial-gradient(circle at 50% 40%,#3a2614,#0a0604)}
.pl .item .nm{display:flex;align-items:center;gap:8px}
.pl .item.has .gi{border-color:var(--gold);box-shadow:0 0 6px rgba(238,211,23,.45)}
.pl .item:not(.has) .gi{filter:grayscale(.75) brightness(.6)}
.chars .ci{display:flex;align-items:center;gap:7px} .chars .gi{width:24px;height:24px}
#iconnote{margin-left:12px;color:#9e9f28;font-size:8pt}
.pips{display:flex;gap:5px} .pip{width:11px;height:11px;border:1px solid var(--gold2);background:#000;cursor:pointer;transform:rotate(45deg)}
.pip.on{background:radial-gradient(circle,#fff6b0,#d39b1d 70%)}
.toggle{display:flex;align-items:center;gap:6px;padding:2px 6px;cursor:pointer}
.toggle:hover{background:var(--hover);color:yellow}
.toggle>span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.toggle input{accent-color:#2e9e46;margin:0;flex:none}
.ent{max-height:470px;overflow:auto;padding-right:4px}
.muted{color:var(--muted)} .ok{color:#55aa00} .err{color:#ff4040}
.status{color:#9e9f28}
#toast{position:fixed;right:24px;bottom:24px;background:#000;border:2px solid gold;border-radius:5px;padding:8px 14px;display:none;font-weight:bold}
.rate{display:flex;gap:4px;flex-wrap:wrap;margin-top:4px}
.rate button{background:#333;border:1px solid #000;color:#fff;padding:2px 10px;cursor:pointer;font:8.5pt Tahoma}
.rate button:hover,.rate button.on{background:var(--hover);color:yellow}
::-webkit-scrollbar{width:16px;height:16px} ::-webkit-scrollbar-track{background:#390a02;border:1px solid #363636}
::-webkit-scrollbar-thumb{background:#6e2410;border:1px solid #363636} ::-webkit-scrollbar-button{background:#390a02;height:16px}
</style></head>
<body><div class="frame">
<header><h1>DDO Offline &mdash; Panel</h1><span class="sub">Server settings &amp; character editor</span>
<span id="iconnote"></span><span class="acct">Account: <b id="acct">&hellip;</b></span></header>
<nav class="tabs">
 <button data-t="char" class="on">Character</button><button data-t="lives">Past Lives</button>
 <button data-t="server">Server</button><button data-t="ent">Unlocks</button>
</nav>
<main>
 <section class="box"><h2>Characters:</h2><div class="chars" id="chars"><div class="muted">Loading&hellip;</div></div></section>
 <section>
  <div class="pane on" id="p-char"></div>
  <div class="pane" id="p-lives"></div>
  <div class="pane" id="p-server"></div>
  <div class="pane" id="p-ent"></div>
 </section>
</main>
</div>
<div id="toast"></div>
<script>
let S=null, sel=null, ICONS={};
function gi(label){const d=ICONS[label];return d?`<span class="gi" style="background-image:url(/api/store/icon/${d}.png)"></span>`:'<span class="gi none"></span>'}
async function loadIcons(){try{const r=await api('/api/panel/icons');ICONS=r.icons||{};
 $('iconnote').textContent=r.ready?'':'Loading icons from your DDO client\u2026';
 if(S){renderChars();renderLives()} if(!r.ready) setTimeout(loadIcons,4000)}catch(e){}}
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
 el.innerHTML=S.characters.map(c=>`<div data-i="${c.iid}" class="ci ${c.iid===sel?'sel':''}">${gi('class:'+c.class_name)}<span><b>${esc(c.name)}</b><small>Level ${c.level} ${esc(c.class_name)}</small></span></div>`).join('');
 el.querySelectorAll('[data-i]').forEach(d=>d.onclick=()=>{sel=d.dataset.i;renderChars();renderChar();renderLives()})}
function needChar(el){if(cur())return false;el.innerHTML='<p class="muted">Pick a character on the left.</p>';return true}
function renderChar(){const el=$('p-char');if(needChar(el))return;const c=cur();
 el.innerHTML=`<div class="grid">
  <div><label class="f">Level (1&ndash;${S.max_level})</label><input type="number" id="c-level" min="1" max="${S.max_level}" value="${c.level}"></div>
  <div><label class="f">Experience</label><input type="number" id="c-xp" min="0" value="${c.xp}"></div>
  <div><label class="f">Gold (pp/gp total)</label><input type="number" id="c-gold" min="0" value="${c.gold}"></div></div>
  <p><label class="f">Notes</label><textarea id="c-notes">${esc(c.notes)}</textarea></p>
  <div class="row"><button class="btn" id="c-save">Save character</button><span class="status">Changes apply the next time ${esc(c.name)} enters the world.</span></div>`;
 $('c-save').onclick=()=>saveChar({level:+$('c-level').value,xp:+$('c-xp').value,gold:+$('c-gold').value,notes:$('c-notes').value})}
async function saveChar(changes){try{const r=await api('/api/panel/character',{iid:sel,changes});
 Object.assign(cur(),r.character);renderChars();renderChar();renderLives();toast('Saved '+r.character.name)}catch(e){toast(e.message,true)}}
const KIND={heroic:'Heroic Past Lives',racial:'Racial Past Lives',iconic:'Iconic Past Lives',epic:'Epic Past Lives'};
function renderLives(){const el=$('p-lives');if(needChar(el))return;const c=cur(),pl=c.past_lives||{};
 el.innerHTML='<div class="pl">'+Object.keys(KIND).map(k=>`<h3>${KIND[k]}</h3><div class="grid">`+
  S.past_life_options[k].map(n=>{const v=(pl[k]||{})[n]||0;return `<div class="item ${v?'has':''}"><span class="nm">${gi(k+':'+n)}<span>${esc(n)}</span></span><span class="pips" data-k="${k}" data-n="${esc(n)}">`+
   [1,2,3].map(i=>`<span class="pip ${i<=v?'on':''}" data-v="${i}" title="${i} life${i>1?'s':''}"></span>`).join('')+'</span></div>'}).join('')+'</div>').join('')+
  '<p class="row" style="margin-top:14px"><button class="btn" id="pl-clear">Clear all</button><span class="status">Click a gem to set how many lives (click the top gem again to remove one).</span></p></div>';
 el.querySelectorAll('.pips').forEach(p=>p.querySelectorAll('.pip').forEach(g=>g.onclick=()=>{
  const k=p.dataset.k,n=p.dataset.n,next=JSON.parse(JSON.stringify(cur().past_lives||{}));next[k]=next[k]||{};
  const now=next[k][n]||0,v=+g.dataset.v;next[k][n]=(now===v)?v-1:v;saveChar({past_lives:next})}));
 $('pl-clear').onclick=()=>saveChar({past_lives:{}})}
function sw(id,on){return `<input type="checkbox" id="${id}" ${on?'checked':''}>`}
function renderServer(){const s=S.settings,el=$('p-server');
 const rates=[0.5,1,2,3,5,10,25];
 el.innerHTML=`<div class="grid">
  <div><label class="f">Experience rate (&times;)</label><input type="number" id="s-xp" step="0.1" min="0" max="100" value="${s.xp_rate}">
   <div class="rate" style="margin-top:6px">${rates.map(r=>`<button data-r="${r}" class="${r==s.xp_rate?'on':''}">${r}&times;</button>`).join('')}</div></div>
  <div><label class="f">Gold rate (&times;)</label><input type="number" id="s-gold" step="0.1" min="0" max="100" value="${s.gold_rate}"></div>
  <div><label class="f">DDO Points</label><input type="number" id="s-dp" min="0" value="${s.ddo_points}">
   <div class="rate" style="margin-top:6px">${[1000,5000,25000].map(p=>`<button data-p="${p}">+${p.toLocaleString()}</button>`).join('')}</div></div></div>
  <div class="grid" style="margin-top:14px">
   <label class="toggle">${sw('s-vip',s.vip)}<span>VIP subscription</span></label>
   <label class="toggle">${sw('s-prem',s.premium)}<span>Premium account</span></label>
   <label class="toggle">${sw('s-charge',s.store_charges_points)}<span>Store charges DDO Points</span></label>
   <label class="toggle">${sw('s-aggro',s.monster_aggro!==false)}<span>Monsters notice you when you come close</span></label>
   <label class="toggle">${sw('s-hit',!!s.modern_hit_chance)}<span>Modern hit chance (% instead of d20 vs AC)</span></label></div>
  <p class="status">The experience rate counts for monsters, quests and store tomes. In a Co-Op session each player keeps their own rates.
  VIP and unlock changes apply at your next login; combat options when you next enter a zone.</p>
  <div class="row"><button class="btn" id="s-save">Save settings</button></div>`;
 el.querySelectorAll('[data-r]').forEach(b=>b.onclick=()=>{$('s-xp').value=b.dataset.r;el.querySelectorAll('[data-r]').forEach(x=>x.classList.toggle('on',x===b))});
 el.querySelectorAll('[data-p]').forEach(b=>b.onclick=()=>{$('s-dp').value=(+$('s-dp').value||0)+(+b.dataset.p)});
 $('s-save').onclick=()=>saveSettings({xp_rate:+$('s-xp').value,gold_rate:+$('s-gold').value,ddo_points:+$('s-dp').value,
  vip:$('s-vip').checked,premium:$('s-prem').checked,store_charges_points:$('s-charge').checked,
  monster_aggro:$('s-aggro').checked,modern_hit_chance:$('s-hit').checked})}
async function saveSettings(changes){try{const r=await api('/api/panel/settings',{changes});S.settings=r.settings;renderServer();renderEnt();toast('Settings saved')}catch(e){toast(e.message,true)}}
function renderEnt(){const el=$('p-ent'),off=new Set(S.settings.disabled_entitlements||[]);
 if(!S.entitlements.length){el.innerHTML='<p class="muted">The unlock list comes from your DDO client. Press PLAY once (it imports it), then reopen the Panel.</p>';return}
 const groups={};S.entitlements.forEach(e=>(groups[e.group]=groups[e.group]||[]).push(e));
 const order=['Expansions','Adventure Packs','Races','Classes','VIP','Storage','Builds','Other'];
 el.innerHTML=`<div class="row"><input type="text" id="e-q" placeholder="Filter unlocks&hellip;" style="max-width:280px">
  <button class="btn" id="e-all">All on</button><button class="btn" id="e-save">Save unlocks</button></div><div class="ent" id="e-list">`+
  order.filter(g=>groups[g]).map(g=>`<h3>${g} (${groups[g].length})</h3><div class="grid">`+groups[g].map(e=>
   `<label class="toggle" data-name="${esc(e.name.toLowerCase())}">${sw('e-'+e.id,!off.has(e.id))}<span title="${esc(e.name)}">${esc(pretty(e.name))}</span></label>`).join('')+'</div>').join('')+'</div>';
 $('e-q').oninput=()=>{const q=$('e-q').value.toLowerCase();el.querySelectorAll('.toggle').forEach(t=>t.style.display=t.dataset.name.includes(q)?'':'none')};
 $('e-all').onclick=()=>el.querySelectorAll('#e-list input').forEach(i=>i.checked=true);
 $('e-save').onclick=()=>saveSettings({disabled_entitlements:S.entitlements.filter(e=>!$('e-'+e.id).checked).map(e=>e.id)})}
setInterval(()=>fetch('/api/panel/ping').catch(()=>{}),60000);
loadIcons();
load().catch(e=>{document.querySelector('main').innerHTML='<p class="err">Could not load the panel: '+esc(e.message)+'</p>'});
</script></body></html>"""


_THEME_FILES = {
    "Mainform_background.png": r"themes\DDO\Mainform_background.png",
    "CTL_BG.png": r"themes\DDO\CTL_BG.png",
    "Popup_TitleBar.png": r"themes\DDO\Popup_TitleBar.png",
    "Button_Normal.png": r"themes\DDO\Button_Normal.png",
    "Button_Over.png": r"themes\DDO\Button_Over.png",
    "Button_Pressed.png": r"themes\DDO\Button_Pressed.png",
    "ButtonFont.ttf": r"en\ButtonFont.en.ttf",
}


def theme_asset(ddo_install_dir: Optional[Path], name: str) -> Optional[tuple[str, bytes]]:
    """One of the launcher's own theme images/fonts from the player's DDO folder (fixed list only)."""
    rel = _THEME_FILES.get(name)
    if not rel or not ddo_install_dir:
        return None
    p = Path(ddo_install_dir).joinpath(*rel.split("\\"))
    try:
        data = p.read_bytes()
    except OSError:
        return None
    return ("font/ttf" if name.endswith(".ttf") else "image/png"), data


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
