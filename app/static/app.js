const $ = id => document.getElementById(id);
// Auth is a server-side session cookie (set by POST /login). Nothing secret
// is kept here — no token in localStorage, no prompt() (unusable on phones,
// and it re-prompted every poll tick when the value was rejected).
let sessionLost=false;
let pollTimer=null;
function authBanner(msg){
  const b=$('grid-banner');
  if(!b) return;
  b.className='banner imminent';
  b.textContent='🔒 '+msg;
}
async function j(url, opts={}){
  const headers={'Content-Type':'application/json',...(opts.headers||{})};
  const r=await fetch(url,{...opts,headers,credentials:'same-origin'});
  if(r.status===401){
    if(!sessionLost){
      sessionLost=true;
      authBanner('Not signed in (session expired) — reload the page and sign in again.');
      if(pollTimer){ clearInterval(pollTimer); pollTimer=null; }
      const meta=$('hdr-meta'); if(meta) meta.textContent='SIGNED OUT';
    }
    return {error:'unauthorized'};
  }
  return r.json();
}
function fmt(n,d=2){ return n==null?'—':Number(n).toFixed(d); }

const GRID_BANNER_CLASS = {
  IDLE:'', WAITING_FOR_RANGE:'approaching', ACTIVE_GRID:'clear',
  PAUSED:'warn', STOPPED:'imminent',
};

async function refresh(){
  try{
    const h = await j('/api/health');
    if(h.error){ authBanner('Not signed in — reload the page and sign in again.'); return; }
    $('hdr-meta').textContent = `DRY_RUN=${h.dry_run} · TRADING_ENABLED=${h.trading_enabled} · ${h.symbol} · magic ${h.magic}`;
    $('dry-banner').style.display = h.dry_run ? '' : 'none';
    const t = await j('/api/tick');
    const tk=t.tick||{};
    $('bid').textContent=fmt(tk.bid); $('ask').textContent=fmt(tk.ask);
    $('spread').textContent=tk.spread_points??'—';
    $('atr').textContent=t.atr?.atr??'—'; $('tickage').textContent=fmt(t.tick_age_s,1);
    $('conn').textContent = tk? `Bridge: connected (${tk.mock?'MOCK':'live'})`:'Bridge: DOWN — showing last state';
    const m = await j('/api/macro');
    const b=$('macro-banner'); b.className='banner '+(m.status||'').toLowerCase();
    b.textContent=`Macro: ${m.status}${m.next_event?` · ${m.next_event} in ${Math.round((m.countdown_s||0)/60)}m`:''} · ${m.myt||''}`;
    const p = await j('/api/positions');
    $('netpnl').textContent = '$'+fmt(p.net_pnl_after_fees);
    $('positions').textContent = p.positions?.length?
      p.positions.map(x=>`${x.simulated?'[paper] ':''}#${x.ticket} ${x.type===0?'BUY':'SELL'} ${x.volume} @ ${x.price_open} · P&L ${fmt(x.profit)} · SL ${x.sl??'—'}`).join('\n')
      : 'No open magic-scoped positions.';
    renderManager(await j('/api/manager'), h.state);
  }catch(e){ $('conn').textContent='Error: '+e; }
}

function renderManager(mgr, state){
  const m = mgr.manager||{};
  const status = mgr.status||'IDLE';
  const gb = $('grid-banner');
  gb.className = 'banner ' + (GRID_BANNER_CLASS[status]||'');
  gb.textContent = m.banner ? `Grid: ${m.banner}` : `Grid: ${status}`;
  if(m.status){
    $('mgr-box').textContent =
`Status:        ${status}${m.dry_run?'  (DRY RUN)':''}
Range:         ${m.direction||'—'} [${fmt(m.range_low)}, ${fmt(m.range_high)}]  in_range=${m.in_range??'—'}
Price:         entry-side ${fmt(m.entry_price)} · spread ${m.spread_points}pts · tick age ${m.tick_age_s}s${m.stale?' ⚠ STALE':''}
Layers:        ${m.layers_filled}/${m.max_layers} · ${fmt(m.total_volume)} lots · avg ${fmt(m.avg_entry)}
Protection:    ${m.sl_mode}
  BE+fees ${fmt(m.be_price)} · TP1 ${fmt(m.tp1_price)}${m.tp1_hit?' ✓':''} · TP2 ${fmt(m.tp2_price)}${m.tp2_hit?' ✓':''} · trail SL ${fmt(m.trail_sl)}
Basket P&L:    ${fmt(m.basket_net_pnl)} USD   (Basket SL $${m.basket_sl_usd})
Daily P&L:     ${fmt(m.daily_pnl_usd)} USD   (cap $${m.daily_loss_cap_usd})${m.circuit_breaker?' 🛑 BREAKER TRIPPED':''}${m.paused?' ⏸ PAUSED':''}
${m.banner||''}`;
  } else {
    $('mgr-box').textContent = `Status: ${status} — no armed grid. Enter a range and arm.`;
  }
  $('mgr-events').textContent = (mgr.events||[]).slice().reverse()
    .map(e=>`· ${e.time.slice(11,19)} ${e.type}: ${e.detail}`).join('\n');
  if(state?.armed) $('armed-box').textContent='ARMED: '+JSON.stringify(state.armed,null,2);
  else $('armed-box').textContent='';
}

async function doPreview(){
  const body={direction:$('direction').value, range_low:+$('range_low').value, range_high:+$('range_high').value,
    entry_price:$('entry_price').value?+$('entry_price').value:null, volume:+$('volume').value};
  const r=await j('/api/preview',{method:'POST',body:JSON.stringify(body)});
  if(r.error){ $('preview').textContent='Not signed in — reload and sign in again.'; return r; }
  $('preview').textContent=
`Live entry-side price ${r.live_entry_price}  (in range: ${r.in_range ? 'YES' : 'NO'})
${r.entry_note}
Levels computed at ${r.entry_price}${r.projected_entry_only?' (projected first-touch — NOT a clamped entry)':''} (${r.direction})  Bid ${r.bid} Ask ${r.ask} Spread ${r.spread_points}pts
Margin/layer $${r.required_margin} · Risk $${r.risk_usd} · SL distance $${r.sl_distance} (R-reference)
SL mode: ${r.sl_mode}${r.sl_price!=null?` · SL price ${r.sl_price}`:''} — ${r.sl_note}
Fee buffer $${r.fee_buffer_usd} · Breakeven ${r.breakeven_price}
TP1 ${r.tp1_price} · TP2 ${r.tp2_price} · Trail ${r.trail_distance}
ATR ${r.atr?.atr} · Layers: ${r.layers.map(l=>`L${l.layer}@${l.price}`).join(', ')}
OK=${r.ok} · ${r.reason} · DRY_RUN=${r.dry_run}`;
  return r;
}
async function arm(dir){
  if(!confirm(`Arm ${dir} grid? In DRY RUN this is simulation only.`)) return;
  const body={direction:dir, range_low:+$('range_low').value, range_high:+$('range_high').value,
    entry_price:$('entry_price').value?+$('entry_price').value:null, volume:+$('volume').value, confirm:true};
  const r=await j('/api/arm',{method:'POST',body:JSON.stringify(body)});
  $('arm-result').textContent=JSON.stringify({ok:r.ok,status:r.status,message:r.message,reason:r.reason},null,2);
  refresh();
}
$('btn-preview').onclick=doPreview;
$('btn-buy').onclick=()=>arm('BUY');
$('btn-sell').onclick=()=>arm('SELL');
$('btn-pause').onclick=async()=>{ const r=await j('/control/pause-entries',{method:'POST'}); $('control-result').textContent=JSON.stringify(r,null,2); refresh(); };
$('btn-stop').onclick=async()=>{
  const c=confirm('Stop All? This persists TRADING_ENABLED=false. Click OK again to also CLOSE magic-scoped positions.', 'Stop All');
  const doClose = c && confirm('ALSO CLOSE all magic-scoped positions now? (Manual phone trades untouched)');
  const r=await j('/control/stop-all',{method:'POST',body:JSON.stringify({confirm:!!doClose})});
  $('control-result').textContent=JSON.stringify(r,null,2); refresh();
};

// --- Dry-run scenario controls: actually drive the mock bridge. ---
async function mock(action, body){ return j(`/api/mock/${action}`,{method:'POST',body:JSON.stringify(body||{})}); }
let trendTimer=null;
document.querySelectorAll('.scen').forEach(b=>b.onclick=async()=>{
  const s=b.dataset.scen; const out=$('scen-result');
  if(s==='enter'){
    const lo=+$('range_low').value||3661, hi=+$('range_high').value||3667;
    await mock('price',{price:(lo+hi)/2});
    out.textContent=`Mock price moved INTO the range (${(lo+hi)/2}). Manager should switch WAITING_FOR_RANGE → ACTIVE_GRID and fill L1 (watch the banner).`;
  } else if(s==='best'){
    if(trendTimer){ clearInterval(trendTimer); trendTimer=null; out.textContent='Trend stopped.'; return; }
    out.textContent='Trending price down $1.5/step… TP1 → BE+fees → TP2 → ATR trail (manager does the work). Click again to stop.';
    trendTimer=setInterval(async()=>{
      const t=await j('/api/tick'); const bid=t.tick?.bid; if(bid==null) return;
      const mgr=await j('/api/manager');
      if(mgr.status==='IDLE' && mgr.events?.some(e=>e.type==='grid_complete')){ clearInterval(trendTimer); trendTimer=null; out.textContent='Grid complete — see events.'; return; }
      await mock('price',{price:Math.max(3500, bid-1.5)});
    },600);
  } else if(s==='worst'){
    const t=await j('/api/tick'); const bid=t.tick?.bid??3660;
    await mock('price',{price:bid+30});
    out.textContent='Adverse +$30 spike. Watch: Basket SL $25 closes everything (no per-leg SLs to fire), and the daily cap judges the realized loss.';
  } else if(s==='spread'){
    const cur=(await j('/api/tick')).tick?.spread_points;
    if(cur>50){ await mock('spread',{spread_points:25}); out.textContent='Spread back to 25pts — entries unblocked.'; }
    else { await mock('spread',{spread_points:150}); out.textContent='Spread 150pts (>50): new L1/L2/L3 blocked with banner — protective exits (TP/BE/trail/Basket SL/Daily Cap) keep running. Click again to restore.'; }
  } else if(s==='stale'){
    const age=(await j('/api/tick')).tick_age_s;
    if(age>10){ await mock('tick-age',{age_s:0}); out.textContent='Tick fresh again — entries unblocked.'; }
    else { await mock('tick-age',{age_s:60}); out.textContent='Tick aged 60s (>10s): entries blocked (banner) — protective exits still run on last known price. Click again to restore.'; }
  } else if(s==='reset'){
    if(trendTimer){ clearInterval(trendTimer); trendTimer=null; }
    await j('/control/stop-all',{method:'POST',body:JSON.stringify({confirm:true})});
    await j('/control/pause-entries',{method:'POST'}); // clear the paused flag stop-all set
    await mock('reset');
    out.textContent='Mock reset (price 3637, spread 25, fresh tick) + Stop All + positions closed. Status STOPPED until you arm again.';
  }
  refresh();
});
['direction','range_low','range_high','entry_price'].forEach(id=>$(id).addEventListener('change',doPreview));
refresh(); doPreview(); pollTimer=setInterval(refresh,1000);
