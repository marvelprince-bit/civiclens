/* CivicLens capture page. Fingerprints each original file on the phone, checks quality (warns, never blocks), and queues the capture until the server confirms it. */
(function () {
  'use strict';
  var $ = function (s) { return document.querySelector(s); };
  var CODE = /^\d{1,2}\/\d{1,2}\/\d{1,2}\/\d{1,4}$/;
  var AREA = { EC8A: [CODE, 'Polling unit code', '13/02/03/005', 'Written on the form and at the unit: state/LGA/ward/unit.'],
               EC8B: [/^\d{1,2}\/\d{1,2}\/\d{1,2}$/, 'Ward code', '13/02/03', 'State/LGA/ward, as on the ward collation sheet.'],
               EC8C: [/^\d{1,2}\/\d{1,2}$/, 'Local government code', '13/02', 'State/LGA.'],
               EC8D: [/^\d{1,2}$/, 'State code', '13', 'The state number.'],
               EC8E: [/^NG$/, 'Country', 'NG', 'Enter NG for the national declaration form.'] };
  function ftype() { var f = document.querySelector('#ftype'); return (f && f.value) || 'EC8A'; }
  function setArea() { var a = AREA[ftype()]; $('#pulabel').textContent = a[1]; $('#pu').placeholder = a[2]; $('#puhint').textContent = a[3]; $('#puerr').textContent = 'The code must look like ' + a[2] + '.'; }
  var conf = { max_photos: 5, max_photo_mb: 30, max_video_mb: 250, elections: {}, how_seen: {} };
  var photos = [], video = null, stream = null, lastReceipt = null;

  function hex(buf) { return Array.prototype.map.call(new Uint8Array(buf), function (x) { return ('0' + x.toString(16)).slice(-2); }).join(''); }
  function fingerprint(blob) {
    if (!(self.crypto && crypto.subtle)) return Promise.resolve(null); // not a secure page: the server computes it instead
    return blob.arrayBuffer().then(function (b) { return crypto.subtle.digest('SHA-256', b); }).then(hex);
  }
  function quality(blob) {
    if (!self.createImageBitmap) return Promise.resolve({ warnings: ['could not be checked on this phone'] });
    return createImageBitmap(blob).then(function (bmp) {
      var W = bmp.width, H = bmp.height, s = Math.min(1, 512 / Math.max(W, H));
      var w = Math.max(8, Math.round(W * s)), h = Math.max(8, Math.round(H * s));
      var c = document.createElement('canvas'); c.width = w; c.height = h;
      var x = c.getContext('2d', { willReadFrequently: true }); x.drawImage(bmp, 0, 0, w, h);
      var d = x.getImageData(0, 0, w, h).data, g = new Float32Array(w * h), bright = 0, i;
      for (i = 0; i < w * h; i++) { var v = 0.299 * d[4 * i] + 0.587 * d[4 * i + 1] + 0.114 * d[4 * i + 2]; g[i] = v; if (v >= 254) bright++; }
      var sum = 0, sum2 = 0, n = 0;
      for (var y = 1; y < h - 1; y++) for (var xx = 1; xx < w - 1; xx++) { i = y * w + xx; var L = 4 * g[i] - g[i - 1] - g[i + 1] - g[i - w] - g[i + w]; sum += L; sum2 += L * L; n++; }
      var lap = n ? sum2 / n - Math.pow(sum / n, 2) : 0, glare = bright / (w * h), warn = [];
      if (lap < 60) warn.push('may be blurry: hold still, tap to focus, retake if the figures are not sharp');
      if (glare > 0.6) warn.push('overexposed: the whole photo is very bright; move out of direct sun');
      else if (glare > 0.01) warn.push('glare or very bright patches: tilt the phone or move out of direct light');
      if (Math.min(W, H) < 1000) warn.push('low resolution: move closer or use the phone camera');
      return { width: W, height: H, sharpness: Math.round(lap), clipped_highlights: Math.round(glare * 1000) / 1000, warnings: warn };
    }).catch(function () { return { warnings: ['could not be checked on this phone (the photo is still kept)'] }; });
  }
  function code() { var b = new Uint8Array(18); crypto.getRandomValues(b); return btoa(String.fromCharCode.apply(null, b)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, ''); }
  function el(tag, attrs, text) { var e = document.createElement(tag); for (var k in attrs || {}) e.setAttribute(k, attrs[k]); if (text != null) e.textContent = text; return e; }

  function addFile(blob, source) {
    if (photos.length >= conf.max_photos) { $('#err').textContent = 'At most ' + conf.max_photos + ' photos.'; return Promise.resolve(); }
    if (blob.size > conf.max_photo_mb * 1048576) { $('#err').textContent = 'That photo is larger than ' + conf.max_photo_mb + ' MB.'; return Promise.resolve(); }
    var item = { blob: blob, role: photos.length ? 'close-up' : 'form', source: source, sha256: null, quality: null, url: URL.createObjectURL(blob) };
    photos.push(item); render();
    return Promise.all([fingerprint(blob), quality(blob)]).then(function (r) { item.sha256 = r[0]; item.quality = r[1]; render(); });
  }
  function render() {
    var ul = $('#thumbs'); ul.textContent = '';
    photos.forEach(function (p, i) {
      var li = el('li'), img = el('img', { src: p.url, alt: 'photo ' + (i + 1) }), box = el('div');
      var sel = el('select', { 'aria-label': 'what this photo shows' });
      [['form', 'The whole form'], ['close-up', 'Close-up of figures'], ['angle', 'Another angle'], ['context', 'Where it is posted']].forEach(function (o) {
        var op = el('option', { value: o[0] }, o[1]); if (p.role === o[0]) op.selected = true; sel.appendChild(op);
      });
      sel.onchange = function () { if (sel.value === 'form') photos.forEach(function (q) { if (q.role === 'form') q.role = 'close-up'; }); p.role = sel.value; render(); };
      box.appendChild(sel);
      box.appendChild(el('div', { class: 'mono' }, p.sha256 ? 'fingerprint ' + p.sha256.slice(0, 16) + '...' : (self.crypto && crypto.subtle ? 'fingerprinting...' : 'fingerprint made by the server')));
      if (p.quality) {
        if (p.quality.warnings.length) p.quality.warnings.forEach(function (w) { box.appendChild(el('div', { class: 'warn' }, '! ' + w)); });
        else box.appendChild(el('div', { class: 'ok' }, 'sharp and readable (' + p.quality.width + ' x ' + p.quality.height + ')'));
      }
      var rm = el('button', { type: 'button', class: 'secondary' }, 'Remove'); rm.onclick = function () { URL.revokeObjectURL(p.url); photos.splice(i, 1); if (photos.length && !photos.some(function (q) { return q.role === 'form'; })) photos[0].role = 'form'; render(); };
      box.appendChild(rm); li.appendChild(img); li.appendChild(box); ul.appendChild(li);
    });
    if (video) {
      var li = el('li'), v = el('video', { src: video.url, muted: '', playsinline: '' }), box = el('div');
      box.appendChild(el('div', null, 'Video (' + Math.round(video.blob.size / 104857.6) / 10 + ' MB)'));
      box.appendChild(el('div', { class: 'mono' }, video.sha256 ? 'fingerprint ' + video.sha256.slice(0, 16) + '...' : 'fingerprinting...'));
      var rm = el('button', { type: 'button', class: 'secondary' }, 'Remove'); rm.onclick = function () { URL.revokeObjectURL(video.url); video = null; render(); };
      box.appendChild(rm); li.appendChild(v); li.appendChild(box); ul.appendChild(li);
    }
  }

  function openCam() {
    if (!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia)) { $('#pick').click(); return; }
    navigator.mediaDevices.getUserMedia({ video: { facingMode: 'environment', width: { ideal: 4096 }, height: { ideal: 3072 } }, audio: false }).then(function (s) {
      stream = s; var v = $('#camv'); v.srcObject = s; v.play(); $('#cam').classList.add('on');
    }).catch(function () { $('#pick').click(); });
  }
  function closeCam() { if (stream) stream.getTracks().forEach(function (t) { t.stop(); }); stream = null; $('#cam').classList.remove('on'); }
  function shoot() {
    var track = stream && stream.getVideoTracks()[0];
    var p;
    if (track && self.ImageCapture) { p = new ImageCapture(track).takePhoto().catch(function () { return frame(); }); }
    else p = frame();
    p.then(function (b) { closeCam(); return addFile(b, 'guided camera'); });
  }
  function frame() {
    var v = $('#camv'), c = document.createElement('canvas'); c.width = v.videoWidth; c.height = v.videoHeight;
    c.getContext('2d').drawImage(v, 0, 0);
    return new Promise(function (res) { c.toBlob(res, 'image/jpeg', 0.95); });
  }

  function refreshMine() {
    return Promise.all([CLQ.jobs(), CLQ.receipts()]).then(function (r) {
      var jobs = r[0], recs = r[1], ul = $('#mine'); ul.textContent = '';
      var waiting = jobs.filter(function (j) { return j.state !== 'rejected'; }).length;
      $('#queueInfo').textContent = waiting ? waiting + ' capture(s) saved on this phone, waiting for a connection. They will be sent automatically.' : (recs.length ? '' : 'None yet.');
      jobs.forEach(function (j) {
        var li = el('li'), box = el('div');
        box.appendChild(el('div', null, j.meta.pu_code + ' (' + (j.state === 'rejected' ? 'not accepted' : 'waiting to send') + ')'));
        box.appendChild(el('div', { class: 'mono' }, 'receipt code ' + j.code));
        if (j.lastError) box.appendChild(el('div', { class: j.state === 'rejected' ? 'bad' : 'hint' }, j.lastError));
        li.appendChild(box); ul.appendChild(li);
      });
      recs.sort(function (a, b) { return a.savedAt < b.savedAt ? 1 : -1; }).forEach(function (x) {
        var li = el('li'), box = el('div');
        box.appendChild(el('div', null, x.pu + ': received ' + x.receipt.body.received_at));
        box.appendChild(el('div', { class: 'mono' }, 'receipt code ' + x.code));
        var chk = el('button', { type: 'button', class: 'secondary' }, 'Check status'), out = el('div', { class: 'hint' });
        chk.onclick = function () {
          fetch('/api/status', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ code: x.code }) }).then(function (r) { return r.json(); }).then(function (s) {
            out.textContent = s.error ? s.error : ('Status: ' + s.status + '. ' + (s.public_history.recorded ? 'In the public record' + (s.public_history.signed_checkpoint ? ', covered by a signed checkpoint.' : ', checkpoint pending.') : 'Entering the public record within a few minutes.')
              + (s.witness === 'registered' ? ' You are registered as a witness.' : s.witness === 'withdrawn' ? ' You withdrew as a witness.' : ''));
            if (s.witness === 'registered' && !box.querySelector('.wd')) {
              var wd = el('button', { type: 'button', class: 'secondary wd' }, 'Withdraw as witness');
              wd.onclick = function () {
                if (!confirm('Withdraw as a witness for this capture? CivicLens will no longer open your details.')) return;
                fetch('/api/witness-withdraw', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ code: x.code }) }).then(function (r) { return r.json(); })
                  .then(function (w) { out.textContent = w.withdrawn ? 'You are no longer registered as a witness for this capture.' : (w.error || 'Already withdrawn.'); wd.remove(); });
              };
              box.appendChild(wd);
            }
          }).catch(function () { out.textContent = 'No connection right now.'; });
        };
        var dl = el('button', { type: 'button', class: 'secondary' }, 'Download receipt'); dl.onclick = function () { download(x); };
        box.appendChild(chk); box.appendChild(dl); box.appendChild(out); li.appendChild(box); ul.appendChild(li);
      });
    });
  }
  function download(x) {
    var b = new Blob([JSON.stringify({ receipt_code: x.code, receipt: x.receipt }, null, 1)], { type: 'application/json' });
    var a = el('a', { href: URL.createObjectURL(b), download: 'civiclens-receipt-' + x.receipt.body.submission + '.json' }); document.body.appendChild(a); a.click(); a.remove();
  }
  function showDone(job, rec) {
    $('#done').hidden = false; $('#code').textContent = job.code;
    if (rec) {
      lastReceipt = { code: job.code, receipt: rec };
      $('#doneTitle').textContent = 'Received'; $('#doneState').textContent = 'CivicLens has your capture. Its fingerprint enters the public record within a few minutes.';
      $('#doneState').className = 'status ok'; $('#receiptBox').hidden = false;
      $('#fp').textContent = 'Combined fingerprint ' + rec.body.fingerprint;
      $('#signedBy').textContent = 'Received ' + rec.body.received_at + ' (UTC). Signed by CivicLens key ' + rec.public_key.slice(0, 16) + '...';
    } else {
      $('#doneTitle').textContent = 'Saved on this phone'; $('#doneState').className = 'status';
      $('#doneState').textContent = 'No connection yet. It will be sent automatically when there is signal; keep this page or the app installed.';
      $('#receiptBox').hidden = true;
    }
    $('#done').scrollIntoView({ behavior: 'smooth' });
  }
  function pump() {
    return CLQ.process().then(function (r) { return refreshMine().then(function () { return r; }); }).catch(function () { return refreshMine(); });
  }

  function submit(ev) {
    ev.preventDefault(); $('#err').textContent = '';
    var pu = $('#pu').value.trim().toUpperCase(); $('#puerr').hidden = AREA[ftype()][0].test(pu);
    var how = document.querySelector('input[name=how]:checked');
    if (!AREA[ftype()][0].test(pu)) { $('#pu').focus(); return; }
    if (!how) { $('#err').textContent = 'Say how you saw the form.'; return; }
    if (!photos.length) { $('#nophoto').hidden = false; return; }
    if (photos.some(function (p) { return !p.quality; }) || (video && video.pending)) { $('#err').textContent = 'Still checking the photos, one moment.'; return; }
    var witness = null;
    if ($('#wit').checked && !$('#witnessBox').hidden) {
      var wn = $('#wname').value.trim(), wp = $('#wphone').value.replace(/[^\d+]/g, '');
      if (wn.length < 2 || !/^\+?\d{7,15}$/.test(wp) || !$('#wconsent').checked) {
        $('#witerr').hidden = false; $('#witerr').textContent = 'To register as a witness, give your full name and phone number and tick that CivicLens may contact you. Or untick the witness box.'; return;
      }
      $('#witerr').hidden = true;
      witness = { name: wn, phone: wp, email: $('#wemail').value.trim(), role: $('#wrole').value, took_photos_myself: true, consent: true };
    }
    $('#nophoto').hidden = true; $('#send').disabled = true;
    var job = {
      code: code(), state: 'waiting', tries: 0, created: new Date().toISOString(),
      meta: { election: $('#election').value, pu_code: pu, form_type: ftype(), capacity: $('#capacity').value || 'citizen',
              party: $('#capacity').value === 'party_agent' ? $('#party').value : null, how_seen: how.value, notes: $('#notes').value, phone_time: new Date().toISOString(), location: null,
              phone_quality: {}, witness: witness, client: { secure_page: !!(self.crypto && crypto.subtle), camera: photos.map(function (p) { return p.source; }), ua_mobile: /Mobi/.test(navigator.userAgent) } },
      files: photos.map(function (p) { return { blob: p.blob, sha256: p.sha256, role: p.role }; })
    };
    photos.forEach(function (p) { if (p.sha256) job.meta.phone_quality[p.sha256] = p.quality; });
    if (video) job.files.push({ blob: video.blob, sha256: video.sha256, role: 'video' });
    var locP = $('#loc').checked && navigator.geolocation ? new Promise(function (res) {
      navigator.geolocation.getCurrentPosition(function (p) { res({ lat: p.coords.latitude, lon: p.coords.longitude, accuracy_m: Math.round(p.coords.accuracy) }); }, function () { res(null); }, { enableHighAccuracy: true, timeout: 15000, maximumAge: 60000 });
    }) : Promise.resolve(null);
    locP.then(function (loc) { job.meta.location = loc; return CLQ.putJob(job); }).then(function () {
      if (navigator.serviceWorker && navigator.serviceWorker.ready) navigator.serviceWorker.ready.then(function (r) { if (r.sync) r.sync.register('civiclens-upload').catch(function () {}); });
      return CLQ.sendJob(job);
    }).then(function (ok) {
      return CLQ.receipts().then(function (rs) {
        var mine = rs.filter(function (x) { return x.code === job.code; })[0];
        if (ok === 'rejected') { $('#err').textContent = 'Not accepted: ' + job.lastError; }
        showDone(job, mine ? mine.receipt : null);
        if (mine) { photos.forEach(function (p) { URL.revokeObjectURL(p.url); }); photos = []; video = null; render(); $('#f').reset(); }
        return refreshMine();
      });
    }).catch(function (e) { $('#err').textContent = 'Could not save on this phone: ' + e.message; }).then(function () { $('#send').disabled = false; });
  }

  function init() {
    fetch('/api/config').then(function (r) { return r.json(); }).then(function (c) { conf = c; localStorage && localStorage.setItem && (function () { try { localStorage.setItem('civiclens-config', JSON.stringify(c)); } catch (e) {} })(); })
      .catch(function () { try { conf = JSON.parse(localStorage.getItem('civiclens-config')) || conf; } catch (e) {} })
      .then(function () {
        var s = $('#election'); s.textContent = '';
        Object.keys(conf.elections).forEach(function (k) { s.appendChild(el('option', { value: k }, conf.elections[k])); });
        if (conf.ai_reads_photos) { var nt = document.querySelector('.notice'); nt.appendChild(el('p', { style: 'margin:8px 0 0' }, 'Photos of the form (not other photos or videos) are read automatically by AI services to check the figures.')); }
        if (conf.witness_optin) {
          $('#witnessBox').hidden = false; var wr = $('#wrole'); wr.textContent = '';
          Object.keys(conf.witness_roles || {}).forEach(function (k) { wr.appendChild(el('option', { value: k }, conf.witness_roles[k])); });
        }
        var ft = $('#ftype'); ft.textContent = '';
        Object.keys(conf.form_types || { EC8A: 'Polling unit result (EC8A)' }).forEach(function (k) { ft.appendChild(el('option', { value: k }, (conf.form_types || {})[k] || k)); });
        ft.onchange = setArea; setArea();
        var cp = $('#capacity'); cp.textContent = '';
        Object.keys(conf.capacities || { citizen: 'A voter or member of the public' }).forEach(function (k) { cp.appendChild(el('option', { value: k }, (conf.capacities || {})[k] || k)); });
        var pt = $('#party'); pt.textContent = '';
        (conf.parties || []).forEach(function (k) { pt.appendChild(el('option', { value: k }, k)); });
        cp.onchange = function () { $('#partyBox').hidden = cp.value !== 'party_agent'; };
        // A link can open the page ready to use: /capture?form=EC8B&area=13/02/03&as=party_agent&election=pres2027
        var q = new URLSearchParams(location.search), pick = function (sel, v) { if (v && Array.prototype.some.call(sel.options, function (o) { return o.value === v; })) { sel.value = v; if (sel.onchange) sel.onchange(); } };
        pick(s, q.get('election')); pick(ft, q.get('form')); pick(cp, q.get('as'));
        if (/^(NG|\d{1,2}(\/\d{1,2}){0,2}(\/\d{1,4})?)$/.test(q.get('area') || '')) $('#pu').value = q.get('area');
        var h = $('#how'); h.textContent = '';
        Object.keys(conf.how_seen).forEach(function (k) { var l = el('label'), i = el('input', { type: 'radio', name: 'how', value: k }); l.appendChild(i); l.appendChild(document.createTextNode(conf.how_seen[k])); h.appendChild(l); });
      });
    $('#f').addEventListener('submit', submit);
    $('#pickBtn').onclick = function () { $('#pick').click(); };
    $('#pick').onchange = function (e) { var fs = Array.prototype.slice.call(e.target.files); e.target.value = ''; fs.reduce(function (p, f) { return p.then(function () { return addFile(f, 'phone camera or gallery'); }); }, Promise.resolve()); };
    $('#vidBtn').onclick = function () { $('#vid').click(); };
    $('#vid').onchange = function (e) {
      var f = e.target.files[0]; e.target.value = ''; if (!f) return;
      if (f.size > conf.max_video_mb * 1048576) { $('#err').textContent = 'The video is larger than ' + conf.max_video_mb + ' MB; record a shorter one.'; return; }
      video = { blob: f, url: URL.createObjectURL(f), sha256: null, pending: true }; render();
      fingerprint(f).then(function (h) { video.sha256 = h; video.pending = false; render(); });
    };
    $('#camBtn').onclick = openCam; $('#camClose').onclick = closeCam; $('#shot').onclick = shoot;
    $('#dl').onclick = function () { if (lastReceipt) download(lastReceipt); };
    $('#again').onclick = function () { $('#done').hidden = true; window.scrollTo(0, 0); };
    $('#pu').addEventListener('input', function () { $('#puerr').hidden = true; });
    $('#wit').addEventListener('change', function () { $('#witFields').hidden = !$('#wit').checked; });
    window.addEventListener('online', pump);
    setInterval(function () { if (navigator.onLine !== false) pump(); }, 30000);
    if ('serviceWorker' in navigator) navigator.serviceWorker.register('/sw.js').catch(function () {});
    pump();
  }
  init();
})();
