"use strict";
(function () {
  const $ = (id) => document.getElementById(id);
  const hex = (buf) => Array.from(new Uint8Array(buf)).map((b) => b.toString(16).padStart(2, "0")).join("");
  async function post(path, body) {
    const r = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.error || ("error " + r.status));
    return j;
  }
  function say(el, text, bad) { el.textContent = text; el.className = "out" + (bad ? " bad" : ""); }
  fetch("/api/config").then((r) => r.json()).then((c) => {
    for (const sel of [$("c_el"), $("h_el")]) {
      for (const [k, v] of Object.entries(c.elections || {})) { const o = document.createElement("option"); o.value = k; o.textContent = v; sel.appendChild(o); }
    }
  });
  $("c_send").addEventListener("click", async () => {
    const out = $("c_out");
    try {
      const body = { election: $("c_el").value, pu_code: $("c_pu").value.trim(), url: $("c_url").value.trim() || undefined, note: $("c_note").value };
      const f = $("c_file").files[0];
      if (f) {
        say(out, "Uploading...");
        const buf = await f.arrayBuffer();
        const sha = hex(await crypto.subtle.digest("SHA-256", buf));
        const r = await fetch("/api/blob", { method: "POST", headers: { "X-Content-SHA256": sha, "X-Role": "form" }, body: buf });
        const j = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(j.error || "upload failed");
        body.sha256 = sha;
      }
      const res = await post("/api/claim", body);
      say(out, res.statement + " Reference: claim " + res.claim + (body.sha256 ? ", picture fingerprint " + body.sha256.slice(0, 16) : "") + ".");
    } catch (e) { say(out, e.message, true); }
  });
  $("h_send").addEventListener("click", async () => {
    const out = $("h_out");
    try {
      const res = await post("/api/challenge", { election: $("h_el").value, pu_code: $("h_pu").value.trim(), photo: $("h_photo").value.trim(), row: $("h_row").value.trim(), note: $("h_note").value });
      say(out, res.statement + " Reference: challenge " + res.challenge + ".");
    } catch (e) { say(out, e.message, true); }
  });
})();
