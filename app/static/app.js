const $ = id => document.getElementById(id);
async function j(url, opts={}){ const r=await fetch(url,{headers:{'Content-Type':'application/json'},...opts}); return r.json(); }
function fmt(n,d=2){ return n==null?'—':Number(n).toFixed(d); }

async function refresh(){
  try{
    const h = await j('/api/health');
    $('hdr-meta').textContent = `DRY_RUN=${h.dry_run} · TRADING_ENABLED=${h.trading_enabled} · ${h.symbol} · magic ${h.magic}`;
    $('dry-banner').style.display = h.dry_run ? '' : 'none';
    const t = await j('/api/tick');
    const tk=t.tick||{};
    $('bid').textContent=fmt(tk.bid); $('ask').textContent=fmt(tk.ask);
    $('spread').textContent=tk.spread_points??'—';
    $('atr').textContent=t.atr?.atr??'—'; $('tickage').textContent=fmt(t.tick_age_s,1);
    $('conn').textContent = tk? 'Bridge: connected (mock/live)':'Bridge: DOWN — showing last state';
    const m = await j('/api/macro');
    const b=$('macro-banner'); b.className='banner '+(m.status||'').toLowerCase();
    b.textContent=`Macro: ${m.status}${m.next_event?` · ${m.next_event} in ${Math.round((m.countdown_s||0)/60)}m`:''} · ${m.myt||''}`;
    const p = await j('/api/positions');
    $('netpnl').textContent = '$'+fmt(p.net_pnl_after_fees);
    $('positions').textContent = p.positions?.length? JSON.stringify(p.positions,null,2) : 'No open magic-scoped positions.';
    if(h.state?.armed) $('armed-box').textContent='ARMED: '+JSON.stringify(h.state.armed,null,2);
  }catch(e){ $('conn').textContent='Error: '+e; }
}
async function doPreview(){
  const body={direction:$('direction').value, range_low:+$('range_low').value, range_high:+$('range_high').value,
    entry_price:$('entry_price').value?+$('entry_price').value:null, volume:+$('volume').value};
  const r=await j('/api/preview',{method:'POST',body:JSON.stringify(body)});
  $('preview').textContent=
`Entry ${r.entry_price} (${r.direction})  Bid ${r.bid} Ask ${r.ask} Spread ${r.spread_points}pts
Margin/layer $${r.required_margin} · Risk $${r.risk_usd} · SL $${r.sl_distance} → ${r.sl_price}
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
  $('arm-result').textContent=JSON.stringify(r,null,2);
  $('armed-box').textContent=r.preview?`ARMED ${dir} @ ${r.preview.entry_price} · TP1 ${r.preview.tp1_price} TP2 ${r.preview.tp2_price} SL ${r.preview.sl_price}`:'';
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
document.querySelectorAll('.scen').forEach(b=>b.onclick=async()=>{
  const s=b.dataset.scen;
  const msgs={
    best:'BEST CASE: Price trends +$12 → L1 hits TP1 (1R net) closes 0.01, rest → BE+fees, TP2 (2R) closes next 0.01, last 0.01 trails 1.5×ATR. Net ≈ +$8+$16+trail − fees. No Layer 4.',
    worst:'WORST CASE: $120 adverse spike → L1 −$8 risk cap, basket SL −$25 trips before L3 completes, DAILY_LOSS_CAP −$25 blocks re-entry. Max exposure 3×0.01. Fees ≈ $0.34 round-turn/layer subtracted first.',
    spread:'SPREAD 150pts (>50 max): evaluate_entry blocks entry — “Spread 150pts > max 50pts”. Existing positions untouched.',
    stale:'STALE TICK 60s (>10s max): entry blocked + tick_stale Telegram (active hours only, cooldown 900s).',
  };
  $('scen-result').textContent=msgs[s]+'\n(See tests T1–T7 for executable proof.)';
});
['direction','range_low','range_high','entry_price'].forEach(id=>$(id).addEventListener('change',doPreview));
refresh(); doPreview(); setInterval(refresh,1000);
