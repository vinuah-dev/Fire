/* =========================================================================
   SAFEX AI — emergency dispatch: admin approval popup (10 s countdown),
   dispatch status per channel, latency proof, offline queue.
   ========================================================================= */
(() => {
  const $ = id => document.getElementById(id);
  const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
  const ms = v => v == null ? '—' : (v >= 1000 ? (v/1000).toFixed(1)+' s' : v+' ms');

  /* ---- approval popup ---- */
  const pop = document.createElement('div');
  pop.id = 'approvalPop'; pop.className = 'appr hidden';
  document.body.appendChild(pop);
  let popFor = '', busy = false;

  async function act(id, what){
    if(busy) return; busy = true;
    try{
      const r = await SAFEX.post(`/api/dispatch/${id}/${what}`, {});
      SAFEX.toast(r.ok ? (what==='approve' ? 'Approved — dispatching to fire station' :
                  (r.stand_down ? 'False alarm — stand-down sent' : 'Marked false alarm'))
                  : (r.error || 'already decided'), what==='approve' ? '🚒' : '✋');
    } finally { busy = false; }
  }

  function renderPopup(d){
    const p = (d.pending || [])[0];
    if(!p){ pop.classList.add('hidden'); popFor = ''; return; }
    pop.classList.remove('hidden');
    const pct = Math.max(0, Math.min(100, p.remaining_s / p.timeout_s * 100));
    if(popFor !== p.incident_id){
      popFor = p.incident_id;
      pop.innerHTML = `
        <div class="appr-head"><span class="appr-blink">●</span> ${p.drill?'DRILL · ':''}${esc(p.hazard).toUpperCase()} DETECTED — ADMIN APPROVAL</div>
        <div class="appr-body">
          <img class="appr-img" alt="camera snapshot">
          <div class="appr-info">
            <div class="appr-zone">${esc(p.zone_name)} <small>${esc(p.zone_id)}</small></div>
            <div class="appr-meta">${esc(p.incident_id)} · ${esc(p.severity)} · score ${p.score} · ${esc(p.detected_clock)}</div>
            <div class="appr-gem"></div>
            <div class="appr-count"><b class="appr-sec"></b> auto-dispatch to fire station on timeout</div>
            <div class="appr-bar"><i></i></div>
          </div>
        </div>
        <div class="appr-actions">
          <button class="btn appr-ok">✔ Approve & dispatch</button>
          <button class="btn btn-danger appr-no">✖ False alarm</button>
        </div>`;
      pop.querySelector('.appr-ok').onclick = () => act(p.incident_id, 'approve');
      pop.querySelector('.appr-no').onclick = () => act(p.incident_id, 'dismiss');
    }
    const img = pop.querySelector('.appr-img');
    if(p.has_snapshot && !img.dataset.ok){
      img.src = `/api/dispatch/${p.incident_id}/snapshot?t=${Date.now()}`;
      img.dataset.ok = 1;
    }
    img.style.display = p.has_snapshot ? '' : 'none';
    pop.querySelector('.appr-sec').textContent = `${p.remaining_s.toFixed(1)} s`;
    pop.querySelector('.appr-bar i').style.width = pct + '%';
    const g = p.gemini;
    pop.querySelector('.appr-gem').innerHTML = g
      ? `<b>Gemini:</b> ${esc(g.verdict)} ${g.confidence?Math.round(g.confidence*100)+'%':''} — ${esc(g.reason||'')}`
      : (d.google && d.google.gemini ? '<i>Gemini checking image…</i>' : '');
  }

  /* ---- dispatch card ---- */
  const CH_ICON = {whatsapp:'WA', fcm:'FCM', pubsub:'Pub/Sub'};
  const ST_CLASS = s => ({delivered:'ok', read:'ok', sent:'ok', dry_run:'dry',
                          queued:'wait', sending:'wait', failed:'bad', skipped:'dry'}[s] || '');
  let sig = '';
  function renderCard(d){
    const ob = d.outbox || {}, wa = d.whatsapp || {};
    const net = $('dspNet');
    if(net){
      const down = ob.simulated_outage || ob.online === false;
      net.textContent = (ob.simulated_outage ? 'OUTAGE (SIM)' : down ? 'OFFLINE' : 'ONLINE')
                        + (ob.queued ? ` · ${ob.queued} queued` : '');
      net.className = 'pill ' + (down ? 'pill-danger' : 'pill-accent');
    }
    const pv = $('dspProvider');
    if(pv){ pv.textContent = `WA · ${wa.provider||'—'}${wa.misconfigured?' ⚠':''}`;
            pv.title = `image: ${wa.image_route||''} · recipients: ${wa.recipients}`; }
    const oc = $('dspOutage'); if(oc && oc.checked !== !!ob.simulated_outage) oc.checked = !!ob.simulated_outage;

    const ls = d.latency_summary || {};
    const L = $('dspLatency');
    if(L) L.innerHTML = ls.incidents ? [
        ['Detect→alert', ls.detect_to_alert_ms], ['Decision→sent', ls.decision_to_sent_ms],
        ['Sent→delivered', ls.sent_to_delivered_ms], ['Detect→delivered', ls.detect_to_delivered_ms],
        ['Detect→responder', ls.detect_to_responder_ack_ms]]
      .map(([k,v]) => `<div><span>${k}</span><b>${v?ms(v.median):'—'}</b></div>`).join('') : '';

    const G = $('dspGoogle');
    if(G && d.google) G.innerHTML = Object.entries(d.google)
      .map(([k,v]) => `<span class="g ${v?'on':''}">${k.replace('_',' ')}</span>`).join('');

    const s = JSON.stringify((d.recent||[]).map(a => [a.incident_id, a.status,
      a.channels.map(c=>c.status).join(), a.latency.detect_to_sent_ms,
      a.latency.detect_to_delivered_ms, !!a.responder_ack, !!a.gemini]));
    if(s === sig) return; sig = s;
    const list = $('dspList'); if(!list) return;
    list.innerHTML = (d.recent||[]).length ? d.recent.map(a => `
      <div class="dsp-row st-${a.status}">
        <div class="dsp-top"><b>${esc(a.incident_id)}</b> ${a.drill?'<span class="dsp-drill">DRILL</span>':''}
          <span class="dsp-st">${a.status.replace('_',' ')}</span></div>
        <div class="dsp-sub">${esc(a.zone_name)} · ${esc(a.hazard)} · ${a.decided_by?('by '+esc(a.decided_by)+' '+esc(a.decided_clock)):esc(a.detected_clock)}</div>
        ${a.note?`<div class="dsp-note">${esc(a.note)}</div>`:''}
        <div class="dsp-ch">${a.channels.map(c => `<span class="${ST_CLASS(c.status)}" title="${esc(c.error||c.note||'')}">${CH_ICON[c.channel]||c.channel}: ${c.status.replace('_',' ')}</span>`).join('')}</div>
        ${a.latency.detect_to_sent_ms!=null?`<div class="dsp-l">detect→sent <b>${ms(a.latency.detect_to_sent_ms)}</b>${a.latency.detect_to_delivered_ms!=null?` · delivered <b>${ms(a.latency.detect_to_delivered_ms)}</b>`:''}${a.responder_ack?` · responder ack <b>${ms(a.latency.detect_to_responder_ack_ms)}</b>`:''}</div>`:''}
        ${['APPROVED','AUTO_ESCALATED'].includes(a.status)?`<button class="btn btn-ghost dsp-fa" data-id="${a.incident_id}">False alarm → stand down</button>`:''}
      </div>`).join('') : `<div class="empty">◇ No fire/smoke dispatches yet</div>`;
    list.querySelectorAll('.dsp-fa').forEach(b => b.onclick = () => act(b.dataset.id, 'dismiss'));
  }

  $('dspOutage')?.addEventListener('change', async e => {
    await SAFEX.post('/api/dispatch/outage', {on: e.target.checked});
    SAFEX.toast(e.target.checked ? 'Uplink cut (simulated) — events will queue' : 'Uplink restored — syncing queue',
                e.target.checked ? '📴' : '📶');
  });
  $('dspTest')?.addEventListener('click', async () => {
    const r = await SAFEX.post('/api/dispatch/test', {});
    SAFEX.toast(r.ok ? `Test queued via ${r.provider}` : (r.error||'failed'), r.ok ? '✉' : '⚠');
  });

  SAFEX.on(s => { if(s.dispatch){ renderPopup(s.dispatch); renderCard(s.dispatch); } });
})();
