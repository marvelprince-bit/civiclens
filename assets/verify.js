/* CivicLens verifier. Runs only on your device. Nothing you choose is uploaded. */
(function (root) {
  'use strict';
  var K = [0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2];
  var GENESIS = new Array(65).join('0');

  function rotr(x, n) { return (x >>> n) | (x << (32 - n)); }

  function sha256Bytes(bytes) {
    var H = [0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19];
    var l = bytes.length, padLen = ((l + 9 + 63) >> 6) << 6;
    var buf = new Uint8Array(padLen); buf.set(bytes); buf[l] = 0x80;
    var dv = new DataView(buf.buffer);
    dv.setUint32(padLen - 8, Math.floor(l / 0x20000000)); dv.setUint32(padLen - 4, (l << 3) >>> 0);
    var w = new Uint32Array(64), i, off;
    for (off = 0; off < padLen; off += 64) {
      for (i = 0; i < 16; i++) w[i] = dv.getUint32(off + i * 4);
      for (i = 16; i < 64; i++) {
        var x = w[i - 15], y = w[i - 2];
        w[i] = (w[i - 16] + (rotr(x, 7) ^ rotr(x, 18) ^ (x >>> 3)) + w[i - 7] + (rotr(y, 17) ^ rotr(y, 19) ^ (y >>> 10))) >>> 0;
      }
      var a = H[0], b = H[1], c = H[2], d = H[3], e = H[4], f = H[5], g = H[6], h = H[7];
      for (i = 0; i < 64; i++) {
        var t1 = (h + (rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25)) + ((e & f) ^ (~e & g)) + K[i] + w[i]) >>> 0;
        var t2 = ((rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22)) + ((a & b) ^ (a & c) ^ (b & c))) >>> 0;
        h = g; g = f; f = e; e = (d + t1) >>> 0; d = c; c = b; b = a; a = (t1 + t2) >>> 0;
      }
      H[0] = (H[0] + a) >>> 0; H[1] = (H[1] + b) >>> 0; H[2] = (H[2] + c) >>> 0; H[3] = (H[3] + d) >>> 0;
      H[4] = (H[4] + e) >>> 0; H[5] = (H[5] + f) >>> 0; H[6] = (H[6] + g) >>> 0; H[7] = (H[7] + h) >>> 0;
    }
    return H.map(function (v) { return ('00000000' + v.toString(16)).slice(-8); }).join('');
  }

  function utf8(s) { return new TextEncoder().encode(s); }

  function hex(buffer) {
    return Array.prototype.map.call(new Uint8Array(buffer), function (b) { return ('0' + b.toString(16)).slice(-2); }).join('');
  }

  function sha256File(buffer) {
    var c = root.crypto && root.crypto.subtle;
    if (c && c.digest) { return c.digest('SHA-256', buffer).then(hex, function () { return sha256Bytes(new Uint8Array(buffer)); }); }
    return Promise.resolve(sha256Bytes(new Uint8Array(buffer)));
  }

  function canon(v) {
    if (v === null) return 'null';
    if (Array.isArray(v)) return '[' + v.map(canon).join(',') + ']';
    if (typeof v === 'object') return '{' + Object.keys(v).sort().map(function (k) { return JSON.stringify(k) + ':' + canon(v[k]); }).join(',') + '}';
    return JSON.stringify(v);
  }

  function link(prev, entry) {
    var core = {};
    Object.keys(entry).forEach(function (k) { if (k !== 'prev' && k !== 'hash') core[k] = entry[k]; });
    return sha256Bytes(utf8(prev + '\n' + canon(core)));
  }

  /* Same rule as verify_chain.py. */
  function checkChain(text, anchors, acknowledged) {
    var problems = [], heads = [], legacy = 0, prev = GENESIS, lines = text.split('\n'), known = [];
    var ack = {};
    (acknowledged || []).forEach(function (a) { if (a && typeof a === 'object' && a.line !== undefined) ack[parseInt(a.line, 10) + '|' + (a.prev == null ? '' : a.prev) + '|' + (a.hash == null ? '' : a.hash)] = a; });
    lines.forEach(function (raw, idx) {
      var i = idx + 1;
      if (!raw.trim()) return;
      var entry;
      try { entry = JSON.parse(raw); if (entry === null || typeof entry !== 'object' || Array.isArray(entry)) throw 0; }
      catch (e) { problems.push('line ' + i + ' is not valid JSON'); heads.push(prev); return; }
      var h = link(prev, entry);
      if (Object.prototype.hasOwnProperty.call(entry, 'hash')) {
        if (entry.prev !== prev) {
          /* Same rule as verify_chain.py: a break is accepted only if it was acknowledged openly for this exact line and the line is unchanged since. */
          if (ack[i + '|' + (entry.prev == null ? '' : entry.prev) + '|' + (entry.hash == null ? '' : entry.hash)] && entry.hash === link(entry.prev || '', entry)) known.push(i);
          else problems.push('line ' + i + ': the link to the previous entry is broken (an earlier line was changed, removed or moved)');
        }
        if (entry.hash !== h && entry.prev === prev) problems.push('line ' + i + ': the entry content does not match its hash (it was edited)');
        prev = entry.hash;
      } else { legacy++; prev = h; }
      heads.push(prev);
    });
    if (anchors !== null && anchors !== undefined) {
      var last = 0;
      anchors.split('\n').forEach(function (raw) {
        raw = raw.trim();
        if (!raw || raw.charAt(0) === '#') return;
        var p = raw.split(/\s+/);
        if (p.length !== 3 || !/^\d+$/.test(p[1])) { problems.push('anchor line not understood: ' + raw.slice(0, 80)); return; }
        var n = parseInt(p[1], 10);
        if (n < last) problems.push('anchor at ' + p[0] + ' goes backwards');
        last = Math.max(last, n);
        if (n > heads.length) problems.push('anchor at ' + p[0] + ' refers to ' + n + ' entries but the history has ' + heads.length + ' (entries were removed)');
        else if (n === 0 || heads[n - 1] !== p[2]) problems.push('anchor at ' + p[0] + ' does not match the history at entry ' + n + ' (the history was rewritten)');
      });
    }
    return { ok: problems.length === 0, length: heads.length, head: prev, legacy: legacy, problems: problems, acknowledged_lines: known, acknowledged: acknowledged || [] };
  }

  /* Where does this fingerprint appear in the published feed? */
  function lookup(hash, feed) {
    hash = String(hash || '').trim().toLowerCase();
    var out = { hash: hash, versions: [], findings: [], datasets: [] };
    if (!/^[0-9a-f]{64}$/.test(hash) || !feed) return out;
    (feed.sources || []).forEach(function (s) {
      (s.versions || []).forEach(function (v) {
        if (v.sha256 === hash) out.versions.push({ source: s.id, title: s.title || s.id, first_seen: v.first_seen, current: s.sha256 === hash, path: v.evidence_path });
      });
    });
    (feed.datasets || []).forEach(function (x) {
      if (x.sha256 === hash) out.datasets.push({ name: x.name, path: x.path, updated: x.updated, rows: x.rows });
    });
    (feed.findings || []).forEach(function (f) {
      if (f.status !== 'published') return;
      (f.operands || []).forEach(function (o) {
        if (o.source_sha256 === hash && !out.findings.some(function (x) { return x.id === f.id; })) out.findings.push({ id: f.id, title: f.title });
      });
    });
    return out;
  }

  var api = { sha256Bytes: sha256Bytes, sha256File: sha256File, checkChain: checkChain, lookup: lookup, link: link, canon: canon };
  if (typeof module !== 'undefined' && module.exports) { module.exports = api; }
  root.CivicLensVerify = api;

  /* ------------------------------------------------------------ page wiring */
  if (typeof document === 'undefined') return;
  function $(id) { return document.getElementById(id); }
  function el(tag, text, cls) { var n = document.createElement(tag); if (text !== undefined) n.textContent = text; if (cls) n.className = cls; return n; }
  function clear(n) { while (n.firstChild) n.removeChild(n.firstChild); }
  function getText(url) {
    return fetch(url, { cache: 'no-store', credentials: 'same-origin' }).then(function (r) { if (!r.ok) throw new Error(String(r.status)); return r.text(); });
  }
  function readFile(file, asText) {
    return new Promise(function (ok, bad) {
      var r = new FileReader(); r.onload = function () { ok(r.result); }; r.onerror = function () { bad(r.error); };
      if (asText) r.readAsText(file); else r.readAsArrayBuffer(file);
    });
  }
  function safeId(s) { return /^[A-Za-z0-9._-]+$/.test(String(s)); }

  function showFingerprint(hash) {
    var box = $('fp-result'); clear(box);
    box.appendChild(el('p', 'Fingerprint (SHA-256): ' + hash, 'mono'));
    box.appendChild(el('p', 'Looking in the published list of documents...'));
    getText('data/feed.json').then(function (t) {
      var m = lookup(hash, JSON.parse(t)); clear(box);
      box.appendChild(el('p', 'Fingerprint (SHA-256): ' + hash, 'mono'));
      if (!m.versions.length && !m.findings.length && !m.datasets.length) {
        var p = el('p', 'No match. This file is not in the archive of documents listed here, or it is a different version of one. '
          + 'A different fingerprint means the bytes differ; it does not say how or why. Compare it with the versions on the Evidence page.', 'warn');
        box.appendChild(p); return;
      }
      box.appendChild(el('p', 'Match. This is byte for byte a document CivicLens has archived.', 'ok'));
      m.versions.forEach(function (v) {
        var li = el('p', v.title + ' (first seen ' + String(v.first_seen || '').slice(0, 10) + (v.current ? ', the current version' : ', an earlier version') + ') ');
        if (safeId(v.path.replace(/^evidence\//, '').replace(/\//g, '')) && /^evidence\/[0-9a-f]{64}\.[A-Za-z0-9]+$/.test(v.path)) {
          var a = el('a', 'archived copy'); a.href = v.path; li.appendChild(a);
        }
        box.appendChild(li);
      });
      m.datasets.forEach(function (x) {
        var p = el('p', 'Data file: ' + x.name + ' (' + x.rows + ' rows, updated ' + String(x.updated || '').slice(0, 16) + ') ');
        if (/^(results|pvc)\/[A-Za-z0-9_.-]+\.csv$/.test(x.path)) { var a = el('a', 'file'); a.href = 'data/' + x.path; p.appendChild(a); }
        box.appendChild(p);
      });
      if (m.findings.length) {
        box.appendChild(el('p', 'Findings that rely on this document:'));
        m.findings.forEach(function (f) {
          if (!safeId(f.id)) return;
          var p = el('p'); var a = el('a', f.title); a.href = 'f/' + f.id + '.html'; p.appendChild(a); box.appendChild(p);
        });
      }
    }).catch(function () {
      clear(box); box.appendChild(el('p', 'Fingerprint (SHA-256): ' + hash, 'mono'));
      box.appendChild(el('p', 'The list of documents could not be loaded (the page must be opened from the website, not from a saved file). The fingerprint above can still be compared by eye with the Evidence page.', 'warn'));
    });
  }

  function showChain(res, label) {
    var box = $('ch-result'); clear(box);
    box.appendChild(el('p', res.ok ? 'The history is intact.' : 'The history is NOT intact.', res.ok ? 'ok' : 'bad'));
    box.appendChild(el('p', label + ': ' + res.length + ' entries. Head: ' + res.head, 'mono'));
    if (res.legacy) box.appendChild(el('p', res.legacy + ' older entries were written before chaining began and are included as they are.'));
    (res.acknowledged_lines || []).forEach(function (n) {
      var a = (res.acknowledged || []).filter(function (x) { return parseInt(x.line, 10) === n; })[0] || {};
      box.appendChild(el('p', 'Acknowledged break at line ' + n + ': this line does not link to the line before it. It was found and recorded openly (see known_breaks.json); nothing was edited or removed. Reason given: ' + String(a.reason || 'not stated') + '. This is not a hidden change, but you should still read it.', 'warn'));
    });
    res.problems.slice(0, 8).forEach(function (t) { box.appendChild(el('p', t, 'bad')); });
  }

  function runChain(histText, anchorsText, label, acknowledged) {
    showChain(checkChain(histText, anchorsText, acknowledged), label);
  }

  function init() {
    var file = $('fp-file');
    if (file) file.addEventListener('change', function () {
      var f = file.files && file.files[0]; if (!f) return;
      $('fp-result').textContent = 'Reading ' + f.name + ' on this device...';
      readFile(f, false).then(sha256File).then(showFingerprint);
    });
    var hb = $('fp-go');
    if (hb) hb.addEventListener('click', function () {
      var v = ($('fp-hash').value || '').trim().toLowerCase();
      if (!/^[0-9a-f]{64}$/.test(v)) { $('fp-result').textContent = 'Enter all 64 characters of the fingerprint (0 to 9 and a to f).'; return; }
      showFingerprint(v);
    });
    function fromHash() {
      var m = /^#([0-9a-fA-F]{64})$/.exec(location.hash || '');
      if (m) { $('fp-hash').value = m[1].toLowerCase(); showFingerprint(m[1].toLowerCase()); }
    }
    fromHash();
    window.addEventListener('hashchange', fromHash);

    var go = $('ch-go');
    if (go) go.addEventListener('click', function () {
      var mine = $('ch-anchors').files && $('ch-anchors').files[0];
      $('ch-result').textContent = 'Checking...';
      Promise.all([getText('data/changelog.jsonl'), mine ? readFile(mine, true) : getText('data/anchors.txt').catch(function () { return null; }),
                   getText('data/known_breaks.json').then(function (t) { return (JSON.parse(t).breaks || []); }).catch(function () { return []; })])
        .then(function (r) { runChain(r[0], r[1], mine ? 'Published history compared with your saved anchors' : 'Published history', r[2]); })
        .catch(function () { $('ch-result').textContent = 'The history could not be loaded. Open this page from the website.'; });
    });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
})(typeof window !== 'undefined' ? window : globalThis);
