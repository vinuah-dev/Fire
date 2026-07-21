/* =========================================================================
   SAFEX AI — living plant-floor schematic (signature element).
   DOM zone grid (colour + click + drawer) with a canvas overlay that draws:
   ambient radar sweep, hazard bloom, animated evacuation routes, WORKER DOTS
   streaming toward exits, and FIRE PROPAGATION ember particles.
   ========================================================================= */
(() => {
  const floorEl = document.getElementById('floor');
  const canvas  = document.getElementById('fxCanvas');
  const ctx = canvas.getContext('2d');
  const drawer = document.getElementById('drawer');
  const drawerInner = document.getElementById('drawerInner');
  const scrim = document.getElementById('scrim');

  let cells = {};          // zone_id -> DOM element
  let centers = {};        // id (zone or exit) -> {x,y} in canvas px
  let built = false, selected = null, exitsMap = null;
  const camByZone = {};    // zone_id -> camera label (filled from /api/cameras)

  const SENSOR_MAX = {temperature:140, gas:900, smoke:100, vibration:20, noise:130};
  const SENSOR_UNIT = {temperature:'°C', gas:'ppm', smoke:'%', vibration:'mm/s', noise:'dB'};

  /* ---------- build DOM grid ---------- */
  function build(state){
    floorEl.innerHTML = ''; cells = {};
    const byCell = {};
    state.zones.forEach(z => byCell[`${z.grid[0]},${z.grid[1]}`] = z);
    const rows = state.floor.rows, cols = state.floor.cols;
    for(let r=0;r<rows;r++) for(let c=0;c<cols;c++){
      const z = byCell[`${r},${c}`];
      const cell = document.createElement('div');
      if(z){
        cell.className = 'zone' + (z.critical ? ' critical-asset':'');
        cell.dataset.zone = z.zone_id;
        cell.innerHTML =
          `<div class="z-fill"></div><div class="z-id">${z.zone_id}</div>
           <div class="z-cam"></div>
           <div><div class="z-name">${z.name}</div><div class="z-cat">${z.category}</div></div>
           <div class="z-bottom"><div class="z-score">0</div>
             <div class="z-occ">◍ <span>0</span></div></div>`;
        cell.addEventListener('click', () => openDrawer(z.zone_id));
        cells[z.zone_id] = cell;
      } else if(exitsMap && exitsMap[`${r},${c}`]){
        cell.className = 'zone exit';
        cell.innerHTML = `<div class="z-exit-label">▣ ${exitsMap[`${r},${c}`].name}</div>
          <div class="z-cat">Muster point</div><div class="z-exit-chev">⟶</div>`;
        cell.dataset.exit = exitsMap[`${r},${c}`].id;
      } else { cell.className = 'zone'; cell.style.opacity='.12'; cell.style.cursor='default'; }
      floorEl.appendChild(cell);
    }
    built = true;
    requestAnimationFrame(measure);
  }

  /* ---------- measure canvas + cell centers ---------- */
  function measure(){
    const wrap = canvas.parentElement.getBoundingClientRect();
    const dpr = Math.min(window.devicePixelRatio||1, 2);
    canvas.width = wrap.width*dpr; canvas.height = wrap.height*dpr;
    ctx.setTransform(dpr,0,0,dpr,0,0);
    centers = {};
    const base = canvas.parentElement.getBoundingClientRect();
    Object.entries(cells).forEach(([id,el])=>{
      const r = el.getBoundingClientRect();
      centers[id] = {x:r.left-base.left+r.width/2, y:r.top-base.top+r.height/2,
                     w:r.width, h:r.height};
    });
    floorEl.querySelectorAll('.zone.exit').forEach(el=>{
      const r = el.getBoundingClientRect();
      centers[el.dataset.exit] = {x:r.left-base.left+r.width/2, y:r.top-base.top+r.height/2,
                                  w:r.width, h:r.height};
    });
  }

  /* ---------- per-frame DOM colour update ---------- */
  function paint(state){
    state.zones.forEach(z => {
      const el = cells[z.zone_id]; if(!el) return;
      const col = SAFEX.BAND_COLOR[z.band] || '#25e08a';
      el.className = 'zone band-'+z.band + (z.critical?' critical-asset':'');
      el.querySelector('.z-fill').style.background = col;
      const sc = el.querySelector('.z-score'); sc.textContent = z.score.toFixed(0); sc.style.color = col;
      el.querySelector('.z-occ span').textContent = z.occupancy;
      el.querySelector('.z-occ').style.opacity = z.occupancy>0 ? .78 : .3;
      const cam = el.querySelector('.z-cam');
      cam.textContent = camByZone[z.zone_id] ? '◉' : '';
      cam.title = camByZone[z.zone_id] || '';
    });
  }

  /* ---------- particle systems ---------- */
  const workers = {};   // routeKey -> [{t, lane, spd}]
  const embers = {};    // zone_id -> [{x,y,vy,life,size}]

  function ensureWorkers(key, n){
    if(!workers[key]) workers[key] = [];
    const arr = workers[key];
    while(arr.length < n) arr.push({t: Math.random(), lane:(Math.random()-.5)*10, spd:0.05+Math.random()*0.04});
    while(arr.length > n) arr.pop();
    return arr;
  }

  function polyAt(pts, t){
    // t in [0,1] along polyline; returns {x,y,ang}
    if(pts.length<2) return {...pts[0], ang:0};
    const seg = 1/(pts.length-1);
    let i = Math.min(pts.length-2, Math.floor(t/seg));
    const lt = (t - i*seg)/seg;
    const a = pts[i], b = pts[i+1];
    return {x:a.x+(b.x-a.x)*lt, y:a.y+(b.y-a.y)*lt, ang:Math.atan2(b.y-a.y,b.x-a.x)};
  }

  /* ---------- main animation loop ---------- */
  let sweep = 0;
  function frame(){
    requestAnimationFrame(frame);
    const state = SAFEX.state;
    if(!built || !state){ ctx.clearRect(0,0,canvas.width,canvas.height); return; }
    const W = canvas.parentElement.clientWidth, H = canvas.parentElement.clientHeight;
    ctx.clearRect(0,0,W,H);

    /* radar sweep (ambient) */
    sweep += 0.004; if(sweep>1) sweep-=1;
    const sx = sweep*W;
    const g = ctx.createLinearGradient(sx-60,0,sx+8,0);
    g.addColorStop(0,'rgba(55,236,219,0)'); g.addColorStop(1,'rgba(55,236,219,0.06)');
    ctx.fillStyle = g; ctx.fillRect(sx-60,0,68,H);
    ctx.strokeStyle='rgba(55,236,219,0.18)'; ctx.lineWidth=1;
    ctx.beginPath(); ctx.moveTo(sx,0); ctx.lineTo(sx,H); ctx.stroke();

    /* hazard bloom + fire propagation */
    state.zones.forEach(z=>{
      const c = centers[z.zone_id]; if(!c) return;
      if(z.score > 30){
        const col = SAFEX.BAND_COLOR[z.band];
        const rad = (c.w*0.5) + z.score*0.9;
        const rg = ctx.createRadialGradient(c.x,c.y,4,c.x,c.y,rad);
        const a = Math.min(.5, z.score/220);
        rg.addColorStop(0, hexA(col,a)); rg.addColorStop(1, hexA(col,0));
        ctx.fillStyle = rg; ctx.beginPath(); ctx.arc(c.x,c.y,rad,0,7); ctx.fill();
      }
      // fire propagation: embers when flame present or CRITICAL fire
      const fireish = (z.flame && z.flame>0.15) || (z.band==='CRITICAL' && (z.drivers||[]).some(d=>/fire|flame/i.test(d)));
      if(fireish){
        const arr = embers[z.zone_id] || (embers[z.zone_id]=[]);
        const intensity = Math.min(1, (z.flame||0.6) + z.score/160);
        if(Math.random() < intensity){
          arr.push({x:c.x+(Math.random()-.5)*c.w*0.5, y:c.y+c.h*0.28,
                    vy:-(0.5+Math.random()*1.2), vx:(Math.random()-.5)*0.5,
                    life:1, size:2+Math.random()*3});
        }
        for(let i=arr.length-1;i>=0;i--){
          const p=arr[i]; p.x+=p.vx; p.y+=p.vy; p.vy*=0.99; p.life-=0.018;
          if(p.life<=0){ arr.splice(i,1); continue; }
          const col = p.life>0.5?'255,210,94':'255,110,40';
          ctx.fillStyle=`rgba(${col},${p.life*0.9})`;
          ctx.beginPath(); ctx.arc(p.x,p.y,p.size*p.life,0,7); ctx.fill();
        }
      } else if(embers[z.zone_id]) { embers[z.zone_id].length=0; }
    });

    /* evacuation routes + workers */
    const routes = state.evacuation?.routes || {};
    const t = performance.now()/1000;
    Object.entries(routes).forEach(([zid,rt])=>{
      if(rt.blocked || !rt.path || rt.path.length<2) return;
      const pts = rt.path.map(id=>centers[id]).filter(Boolean);
      if(pts.length<2) return;
      // dashed conduit
      ctx.save();
      ctx.setLineDash([7,7]); ctx.lineDashOffset = -(t*26)%14;
      ctx.strokeStyle='rgba(55,236,219,0.55)'; ctx.lineWidth=2.4;
      ctx.shadowColor='rgba(55,236,219,0.7)'; ctx.shadowBlur=6;
      ctx.beginPath(); ctx.moveTo(pts[0].x,pts[0].y);
      for(let i=1;i<pts.length;i++) ctx.lineTo(pts[i].x,pts[i].y);
      ctx.stroke(); ctx.restore();
      // exit node
      const ex = pts[pts.length-1];
      ctx.fillStyle='rgba(37,224,138,0.9)'; ctx.beginPath(); ctx.arc(ex.x,ex.y,4,0,7); ctx.fill();
      // workers streaming toward exit
      const n = Math.min(14, Math.max(1, rt.occupancy||1));
      const arr = ensureWorkers(zid, n);
      arr.forEach(w=>{
        w.t += w.spd*0.016*3; if(w.t>1){ w.t=0; }
        const p = polyAt(pts, w.t);
        const nx = Math.cos(p.ang+Math.PI/2)*w.lane, ny = Math.sin(p.ang+Math.PI/2)*w.lane;
        const x=p.x+nx, y=p.y+ny;
        ctx.fillStyle='rgba(55,236,219,0.95)';
        ctx.shadowColor='rgba(55,236,219,0.9)'; ctx.shadowBlur=8;
        ctx.beginPath(); ctx.arc(x,y,2.6,0,7); ctx.fill(); ctx.shadowBlur=0;
      });
    });
    // drop worker pools for routes no longer active
    Object.keys(workers).forEach(k=>{ if(!routes[k]||routes[k].blocked) delete workers[k]; });
  }

  function hexA(hex,a){
    const h=hex.replace('#',''); const n=parseInt(h,16);
    return `rgba(${(n>>16)&255},${(n>>8)&255},${n&255},${a})`;
  }

  /* ---------- zone drawer ---------- */
  function openDrawer(id){ selected=id; drawer.classList.add('on'); scrim.classList.add('on'); fillDrawer(SAFEX.state); }
  function closeDrawer(){ selected=null; drawer.classList.remove('on'); scrim.classList.remove('on'); }
  scrim.addEventListener('click', closeDrawer);
  document.addEventListener('keydown', e=>{ if(e.key==='Escape'){ closeDrawer();
    document.getElementById('camModal')?.classList.remove('on'); }});

  function fillDrawer(state){
    if(!state) return;
    const z = state.zones.find(x=>x.zone_id===selected); if(!z) return;
    const col = SAFEX.BAND_COLOR[z.band], ink = SAFEX.BAND_INK[z.band];
    const route = state.evacuation.routes[z.zone_id];
    const routeHtml = route && !route.blocked
      ? `<div class="dw-route">${route.path.join(' &nbsp;→&nbsp; ')}<br><span class="muted">exit ${route.exit} · cost ${route.cost}</span></div>`
      : (z.occupancy>0 ? `<div class="dw-route" style="color:var(--critical)">⚠ No safe route — egress blocked</div>`
                       : `<div class="muted mono" style="font-size:12px">Zone clear · no evacuation active</div>`);
    const sensors = Object.entries(z.sensors).map(([k,v])=>{
      const max=SENSOR_MAX[k]||100, pct=Math.min(100,(v/max)*100);
      const c = pct>70?'var(--critical)':pct>45?'var(--high)':pct>25?'var(--elevated)':'var(--normal)';
      return `<div class="sensor-row"><div class="sn">${k}</div>
        <div class="sbar"><div class="sfill" style="width:${pct}%;background:${c};color:${c}"></div></div>
        <div class="sval">${v} ${SENSOR_UNIT[k]||''}</div></div>`;
    }).join('');
    const factors=z.factors||{}, fcolors={gas:'#7bd88f',temperature:'#ff8f3f',smoke:'#9aa7c7',fire:'#ff4368',vibration:'#a78bfa',occupancy:'#37ecdb'};
    const total=Object.values(factors).reduce((a,b)=>a+b,0)||1;
    const segs=Object.entries(factors).filter(([,v])=>v>0.1).map(([k,v])=>`<div class="factor-seg" style="width:${(v/total)*100}%;background:${fcolors[k]||'#888'}"></div>`).join('');
    const legend=Object.entries(factors).filter(([,v])=>v>0.1).map(([k,v])=>`<span><i style="background:${fcolors[k]||'#888'}"></i>${k} ${v.toFixed(0)}</span>`).join('');
    const drivers=(z.drivers||[]).length?`<div class="dw-drivers">${z.drivers.map(d=>`<span>${d}</span>`).join('')}</div>`:`<div class="muted mono" style="font-size:12px">No significant hazard drivers</div>`;
    const camBlock = camByZone[z.zone_id]
      ? `<div class="dw-section"><h4>Camera · ${camByZone[z.zone_id]}</h4>
         <div class="dw-camfeed" data-cam-zone="${z.zone_id}"></div></div>` : '';

    drawerInner.innerHTML = `
      <button class="dw-close" aria-label="Close">✕</button>
      <div class="dw-name">${z.name}</div>
      <div class="dw-cat">${z.category}${z.critical?' · critical asset':''} · ${z.zone_id}</div>
      <div class="dw-score" style="color:${col}">${z.score.toFixed(0)}<span style="font-size:18px;color:var(--mut)"> /100</span></div>
      <span class="dw-band" style="background:${col};color:${ink}">${z.band}</span>
      <span class="mono muted" style="margin-left:10px">${z.trend>=0?'+':''}${z.trend}/tick · ${z.occupancy} present</span>
      ${camBlock}
      <div class="dw-section"><h4>Hazard drivers</h4>${drivers}</div>
      <div class="dw-section"><h4>Score composition</h4>
        <div class="factor-bar">${segs||'<div class="factor-seg" style="width:100%;background:var(--edge)"></div>'}</div>
        <div class="factor-legend">${legend}</div></div>
      <div class="dw-section"><h4>Live sensor telemetry</h4>${sensors}</div>
      <div class="dw-section"><h4>Evacuation route</h4>${routeHtml}</div>`;
    drawerInner.querySelector('.dw-close').addEventListener('click', closeDrawer);
    if(window.SAFEX_CAM) window.SAFEX_CAM.mountFeeds();
  }

  /* expose camera map setter for cameras.js */
  window.SAFEX_FLOOR = { setCamMap(map){ Object.assign(camByZone, map); } };

  /* ---------- init ---------- */
  fetch('/api/layout').then(r=>r.json()).then(d=>{
    exitsMap = {};
    d.zones.filter(z=>z.is_exit).forEach(z=>{ exitsMap[`${z.grid[0]},${z.grid[1]}`]={id:z.id,name:z.name}; });
  }).catch(()=>{ exitsMap = {}; });

  function render(state){
    if(!state) return;
    if(!built && exitsMap) build(state);
    if(!built) return;
    paint(state);
    if(selected) fillDrawer(state);
  }
  window.addEventListener('resize', ()=>{ if(built) measure(); });
  SAFEX.on(render);
  requestAnimationFrame(frame);
})();
