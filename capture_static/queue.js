/* CivicLens offline queue, shared by the page and the service worker. Captures are kept on the phone until the server confirms them. */
(function (g) {
  'use strict';
  var DB = 'civiclens-capture', VER = 1;
  function open() {
    return new Promise(function (res, rej) {
      var r = indexedDB.open(DB, VER);
      r.onupgradeneeded = function () {
        var db = r.result;
        if (!db.objectStoreNames.contains('jobs')) db.createObjectStore('jobs', { keyPath: 'code' });
        if (!db.objectStoreNames.contains('receipts')) db.createObjectStore('receipts', { keyPath: 'code' });
      };
      r.onsuccess = function () { res(r.result); };
      r.onerror = function () { rej(r.error); };
    });
  }
  function tx(store, mode, fn) {
    return open().then(function (db) {
      return new Promise(function (res, rej) {
        var t = db.transaction(store, mode), s = t.objectStore(store), out;
        Promise.resolve(fn(s)).then(function (v) { out = v; });
        t.oncomplete = function () { db.close(); res(out); };
        t.onerror = function () { db.close(); rej(t.error); };
        t.onabort = function () { db.close(); rej(t.error); };
      });
    });
  }
  function all(store) {
    return tx(store, 'readonly', function (s) {
      return new Promise(function (res) { var r = s.getAll(); r.onsuccess = function () { res(r.result); }; });
    });
  }
  var Q = {
    putJob: function (j) { return tx('jobs', 'readwrite', function (s) { s.put(j); }); },
    delJob: function (code) { return tx('jobs', 'readwrite', function (s) { s.delete(code); }); },
    jobs: function () { return all('jobs'); },
    putReceipt: function (r) { return tx('receipts', 'readwrite', function (s) { s.put(r); }); },
    receipts: function () { return all('receipts'); },
    running: false,
    /* Sends every waiting capture. Returns {sent, waiting, rejected}. Network failure leaves the job for later; a refusal by the server is kept and shown. */
    process: function () {
      if (Q.running) return Promise.resolve({ busy: true });
      Q.running = true;
      var result = { sent: 0, waiting: 0, rejected: 0 };
      return Q.jobs().then(function (jobs) {
        var chain = Promise.resolve();
        jobs.forEach(function (job) {
          chain = chain.then(function () {
            if (job.state === 'rejected') { result.rejected++; return; }
            return Q.sendJob(job).then(function (ok) { if (ok === true) result.sent++; else if (ok === 'rejected') result.rejected++; else result.waiting++; });
          });
        });
        return chain;
      }).then(function () { Q.running = false; return result; }, function (e) { Q.running = false; throw e; });
    },
    sendJob: function (job) {
      var files = job.files.slice();
      function up(i) {
        if (i >= files.length) return Promise.resolve(true);
        var f = files[i], h = { 'Content-Type': 'application/octet-stream', 'X-Role': f.role };
        if (f.sha256) h['X-Content-SHA256'] = f.sha256;
        return fetch('/api/blob', { method: 'POST', headers: h, body: f.blob }).then(function (r) {
          return r.json().then(function (j) {
            if (!r.ok) { var e = new Error(j.error || ('upload refused ' + r.status)); e.permanent = r.status >= 400 && r.status < 500 && r.status !== 429; throw e; }
            if (f.sha256 && j.sha256 !== f.sha256) { var e2 = new Error('fingerprint mismatch'); e2.permanent = true; throw e2; }
            f.sha256 = j.sha256;
            return up(i + 1);
          });
        });
      }
      return up(0).then(function () {
        var body = Object.assign({}, job.meta, { receipt_code: job.code, files: files.map(function (f) { return { sha256: f.sha256, role: f.role }; }) });
        return fetch('/api/submit', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
      }).then(function (r) {
        return r.json().then(function (j) {
          if (!r.ok) { var e = new Error(j.error || ('refused ' + r.status)); e.permanent = r.status >= 400 && r.status < 500 && r.status !== 429; throw e; }
          return Q.putReceipt({ code: job.code, receipt: j.receipt, savedAt: new Date().toISOString(), pu: job.meta.pu_code, thumb: job.thumb || null })
            .then(function () { return Q.delJob(job.code); }).then(function () { return true; });
        });
      }).catch(function (e) {
        job.tries = (job.tries || 0) + 1;
        job.lastError = String(e && e.message || e);
        if (e && e.permanent) job.state = 'rejected';
        return Q.putJob(job).then(function () { return e && e.permanent ? 'rejected' : false; });
      });
    }
  };
  g.CLQ = Q;
})(typeof self !== 'undefined' ? self : this);
