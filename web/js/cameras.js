/* =========================================================================
   SAFEX AI — camera layer. Live-feed strip, full Camera Monitor grid with
   per-camera configuration (map a real USB / IP / RTSP camera to a room),
   drawer feeds, and demo triggers. Frames arrive as JPEGs from the server
   (real YOLO overlay on hardware, synthetic otherwise); detection stats ride
   the websocket snapshot (state.cameras).
   ========================================================================= */
(() => {
  const strip = document.getElementById('livecamStrip');
  const grid = document.getElementById('camGrid');
  const modal = document.getElementById('camModal');
  const sub = document.getElementById('camModalSub');
  let cams = [], sig = '', feeds = new Map(), zones = [];

  fetch('/api/layout').then(r => r.json())
    .then(d => { zones = d.zones.filter(z => !z.is_exit); })
    .catch(() => {});

  const zoneOptions = (sel) => zones.map(z =>
    `<option value="${z.id}" ${z.id === sel ? 'selected' : ''}>${z.name} (${z.id})</option>`).join('');

  /* ---- frame refresher: chained-onload keeps latency low, no pile-up ---- */
  function startFeed(img, camId){
    if(feeds.has(img)) return;
    let alive = true;
    const next = () => { if(!alive) return; img.src = `/api/camera/${camId}/frame?t=${Date.now()}`; };
    img.onload = () => setTimeout(next, 70);
    img.onerror = () => setTimeout(next, 600);
    feeds.set(img, () => { alive = false; });
    next();
  }

  const badge = (c) => c.status === 'live' ? '<span class="rec"></span>LIVE'
                     : c.status === 'offline' ? 'OFFLINE' : 'DEMO';
  const badgeCls = (c) => c.status === 'live' ? 'live' : c.status === 'offline' ? 'off' : 'demo';

  /* ---- build tiles when the camera set changes ---- */
  function build(){
    strip.innerHTML = cams.map(c => `
      <div class="livecam-mini" data-cam="${c.id}">
        <img data-cam-id="${c.id}" alt="${c.name}">
        <div class="lm-top"><span class="lm-zone">${c.zone_id}</span><span class="lm-fps" data-fps>–</span></div>
        <div class="lm-bot"><span class="lm-tag" data-fire>—</span><span class="lm-tag ppl" data-ppl>0</span></div>
      </div>`).join('');
    strip.querySelectorAll('img').forEach(img => startFeed(img, img.dataset.camId));
    strip.querySelectorAll('.livecam-mini').forEach(t => t.addEventListener('click', openModal));

    grid.innerHTML = cams.map(c => `
      <div class="cam-tile" data-cam="${c.id}">
        <div class="cam-view">
          <img data-cam-id="${c.id}" alt="${c.name}">
          <div class="cam-badge ${badgeCls(c)}" data-badge><span class="rec"></span>${badge(c)}</div>
          <div class="cam-fps" data-fps>– FPS</div>
          <div class="cam-scanline"></div>
        </div>
        <div class="cam-info">
          <div class="cam-title">
            <div><div class="cam-name">${c.name}</div>
              <div class="cam-zone">ZONE ${c.zone_id} · ${c.source_type}${c.status==='offline'?' · source offline':''}</div></div>
            <div style="display:flex;gap:6px">
              <button class="btn" data-cfg="${c.id}" style="padding:6px 9px;font-size:11px" title="Map a real camera to this room">⚙</button>
              <button class="btn" data-del="${c.id}" style="padding:6px 9px;font-size:11px" title="Delete this camera">🗑</button>
              <button class="btn" data-trigger="${c.id}" style="padding:6px 11px;font-size:11px">⚡ Fire</button>
            </div>
          </div>
          <div class="cam-cfg" data-cfgbox="${c.id}">
            <label>Camera source</label>
            <input data-src placeholder="0 = USB webcam · http://ip:8080/video · rtsp://…" value="${c.source||''}">
            <label>Assigned room</label>
            <select data-zone>${zoneOptions(c.zone_id)}</select>
            <div class="cam-cfg-row">
              <button class="btn" data-apply="${c.id}">Apply</button>
              <span class="cam-cfg-hint">USB index, IP-Webcam URL, RTSP, or a video file path</span>
            </div>
          </div>
          <div class="cam-stats">
            <div class="cam-stat fire" data-fire><div class="cs-val">–</div><div class="cs-lab">Fire</div></div>
            <div class="cam-stat people" data-ppl><div class="cs-val">0</div><div class="cs-lab">People</div></div>
            <div class="cam-stat smoke" data-smoke><div class="cs-val">–</div><div class="cs-lab">Smoke</div></div>
          </div>
        </div>
      </div>`).join('') + `
      <div class="cam-tile cam-add" id="camAddTile">
        <div class="cam-add-inner">
          <div class="cam-add-plus">＋</div>
          <div class="cam-add-lab">Add camera / room</div>
          <div class="cam-add-form" id="camAddForm">
            <input id="addName" placeholder="Camera name (e.g. Canteen Cam)">
            <select id="addZone">${zoneOptions('')}</select>
            <input id="addSrc" placeholder="Source: 0 / http://… / rtsp://… (blank = demo)">
            <button class="btn" id="addApply">Add camera</button>
          </div>
        </div>
      </div>`;

    grid.querySelectorAll('[data-trigger]').forEach(b => b.addEventListener('click', () => triggerCam(b.dataset.trigger)));
    grid.querySelectorAll('[data-cfg]').forEach(b => b.addEventListener('click', () => {
      const box = grid.querySelector(`[data-cfgbox="${b.dataset.cfg}"]`); box.classList.toggle('on'); }));
    grid.querySelectorAll('[data-del]').forEach(b => b.addEventListener('click', () => delCam(b.dataset.del)));
    grid.querySelectorAll('[data-apply]').forEach(b => b.addEventListener('click', () => applyCfg(b.dataset.apply)));
    const addTile = grid.querySelector('#camAddTile');
    addTile.querySelector('.cam-add-plus').addEventListener('click', () => addTile.classList.toggle('on'));
    addTile.querySelector('.cam-add-lab').addEventListener('click', () => addTile.classList.toggle('on'));
    grid.querySelector('#addApply').addEventListener('click', addCam);

    const map = {}; cams.forEach(c => map[c.zone_id] = c.name);
    if(window.SAFEX_FLOOR) window.SAFEX_FLOOR.setCamMap(map);
  }

  /* ---- per-tick stat update ---- */
  function update(state){
    cams = state.cameras || [];
    const newSig = cams.map(c => c.id + c.source_type + c.status).join('|');
    if(newSig !== sig){ sig = newSig; build(); }
    const modeLive = state.meta.mode === 'live';

    cams.forEach(c => {
      const mini = strip.querySelector(`.livecam-mini[data-cam="${c.id}"]`);
      if(mini){
        mini.classList.toggle('det-fire', c.fire);
        mini.querySelector('[data-fps]').textContent = c.fps;
        const f = mini.querySelector('[data-fire]');
        f.textContent = c.fire ? '🔥 FIRE' : c.smoke ? '💨 SMOKE' : 'CLEAR';
        f.classList.toggle('on', c.fire || c.smoke);
        mini.querySelector('[data-ppl]').textContent = '◍ ' + c.people;
      }
      const tile = grid.querySelector(`.cam-tile[data-cam="${c.id}"]`);
      if(tile){
        tile.classList.toggle('det-fire', c.fire);
        tile.querySelector('[data-fps]').textContent = c.fps + ' FPS';
        const fs = tile.querySelector('[data-fire]'), ss = tile.querySelector('[data-smoke]');
        fs.className = 'cam-stat fire' + (c.fire?'':' no');
        fs.querySelector('.cs-val').textContent = c.fire ? 'YES' : 'NO';
        ss.className = 'cam-stat smoke' + (c.smoke?'':' no');
        ss.querySelector('.cs-val').textContent = c.smoke ? 'YES' : 'NO';
        tile.querySelector('[data-ppl] .cs-val').textContent = c.people;
        const btn = tile.querySelector('[data-trigger]');
        const firing = c.fire || c.smoke;
        btn.textContent = firing ? '○ Clear' : '⚡ Fire';
        btn.dataset.firing = firing ? '1' : '';
        // demo trigger only makes sense for non-live feeds
        btn.style.display = c.status === 'live' ? 'none' : '';
      }
    });
    if(sub) sub.textContent = modeLive
      ? 'LIVE MODE · camera detections are driving the plant · YOLOv8 fire · classical smoke · person counting'
      : 'SIMULATION MODE · feeds mirror plant state · switch to ◉ LIVE CAM (top bar) to let real detections drive hazards';
  }

  async function applyCfg(id){
    const box = grid.querySelector(`[data-cfgbox="${id}"]`);
    const src = box.querySelector('[data-src]').value.trim();
    const zone = box.querySelector('[data-zone]').value;
    const r = await SAFEX.post('/api/cameras/config', {camera_id:id, source: src || 'synthetic', zone_id: zone});
    if(r.ok){ SAFEX.toast(`${id} → ${zone}${src?' · '+src:''}`, '⚙'); box.classList.remove('on'); sig=''; }
    else SAFEX.toast(r.error || 'Config failed', '⚠');
  }
  async function delCam(id){
    if(!confirm(`Delete camera ${id}? This removes it from the plant.`)) return;
    const r = await SAFEX.post('/api/cameras/remove', {camera_id:id});
    if(r.ok){ SAFEX.toast(`Camera ${id} deleted`, '🗑'); sig=''; }
    else SAFEX.toast(r.error || 'Delete failed', '⚠');
  }
  async function addCam(){
    const name = document.getElementById('addName').value.trim() || 'New Camera';
    const zone = document.getElementById('addZone').value;
    const src = document.getElementById('addSrc').value.trim() || 'synthetic';
    const r = await SAFEX.post('/api/cameras/add', {name, zone_id: zone, source: src});
    if(r.ok){ SAFEX.toast(`Camera added → ${zone}`, '＋'); sig=''; }
    else SAFEX.toast(r.error || 'Add failed', '⚠');
  }

  async function triggerCam(id){
    const t = grid.querySelector(`.cam-tile[data-cam="${id}"] [data-trigger]`);
    const firing = t && t.dataset.firing === '1';
    if(SAFEX.mode() !== 'live') SAFEX.toast('Tip: switch to ◉ LIVE CAM so detections drive hazards','◉');
    await SAFEX.post(`/api/camera/${id}/trigger`, {kind: firing ? 'clear' : 'fire'});
    SAFEX.toast(firing ? 'Detection cleared' : `🔥 Fire detection simulated on ${id}`, firing?'○':'🔥');
  }

  /* ---- drawer feeds ---- */
  function mountFeeds(){
    document.querySelectorAll('.dw-camfeed[data-cam-zone]').forEach(box => {
      const zone = box.dataset.camZone;
      const c = cams.find(x => x.zone_id === zone);
      if(!c){ box.innerHTML = '<div class="empty">No camera on this zone</div>'; return; }
      if(!box.querySelector('img')){
        const img = document.createElement('img'); img.dataset.camId = c.id;
        box.appendChild(img); startFeed(img, c.id);
      }
    });
  }
  window.SAFEX_CAM = { mountFeeds };

  function openModal(){ modal.classList.add('on'); }
  function closeModal(){ modal.classList.remove('on'); }
  document.getElementById('camMonitorBtn').addEventListener('click', openModal);
  document.getElementById('camExpandBtn').addEventListener('click', openModal);
  document.getElementById('camCloseBtn').addEventListener('click', closeModal);

  SAFEX.on(update);
})();
