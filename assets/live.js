(function () {
  var URL = "data/live.json", EVERY = 30000, STALE = 900;
  function $(id) { return document.getElementById(id); }
  function num(n) { return n == null ? "n/a" : Number(n).toLocaleString("en"); }
  function esc(s) { var d = document.createElement("div"); d.textContent = s == null ? "" : String(s); return d.innerHTML; }
  var last = null;
  function age() {
    if (!last) return;
    var s = Math.max(0, Math.round((Date.now() - Date.parse(last)) / 1000));
    var t = s < 90 ? s + " seconds" : s < 5400 ? Math.round(s / 60) + " minutes" : Math.round(s / 3600) + " hours";
    $("live-age").textContent = "Numbers taken " + t + " ago (" + last.replace("T", " ").slice(0, 19) + " UTC).";
    $("live-stale").hidden = s < STALE;
  }
  var PAL = ["#0072B2", "#E69F00", "#009E73", "#D55E00", "#CC79A7", "#56B4E9", "#7a6a00", "#444444"];
  var order = "votes", last_j = null;
  function pct(x) { return x == null ? "n/a" : Number(x).toFixed(2) + "%"; }
  function colorOf(p, all) { var i = all.slice().sort().indexOf(p); return PAL[(i < 0 ? 0 : i) % PAL.length]; }
  function barChart(a) {
    var all = a.shares_ranked.map(function (x) { return x.party; });
    var rows = a.shares_ranked.slice();
    if (order === "alpha") rows.sort(function (x, y) { return x.party < y.party ? -1 : 1; });
    var mx = Math.max.apply(null, rows.map(function (x) { return x.votes; })) || 1;
    return "<div role=img aria-label='Votes per party on the confirmed forms loaded so far'>" + rows.map(function (x) {
      return "<div style='margin:6px 0'><div style='display:flex;justify-content:space-between;gap:8px'><b>" + esc(x.party) + "</b><span class=n>" + num(x.votes) + " votes &middot; " + pct(x.share_of_valid_percent) + " of valid votes</span></div>" +
        "<div style='background:#eef1ee;border-radius:4px'><div style='height:14px;border-radius:4px;width:" + Math.max(1, Math.round(100 * x.votes / mx)) + "%;background:" + colorOf(x.party, all) + "'></div></div></div>";
    }).join("") + "</div><p><small>Order: <button type=button data-order=votes" + (order === "votes" ? " disabled" : "") + ">by votes</button> <button type=button data-order=alpha" + (order === "alpha" ? " disabled" : "") + ">alphabetical</button></small></p>";
  }
  function coverageBar(c) {
    var L = c.units_listed;
    if (!L) return "<p>" + num(c.units_confirmed) + " units confirmed. The number of units listed is not known yet, so coverage cannot be shown.</p>";
    var a = Math.min(100, 100 * c.units_confirmed / L), b = Math.min(100 - a, 100 * c.units_read_by_ai_unconfirmed / L);
    return "<div role=img aria-label='Coverage of listed units' style='background:#eef1ee;border-radius:4px;display:flex;height:16px;overflow:hidden'><div style='width:" + a + "%;background:#14532d'></div><div style='width:" + b + "%;background:#c89455'></div></div>" +
      "<p><b>" + num(c.units_confirmed) + " of " + num(L) + " listed units confirmed (" + pct(c.confirmed_percent_of_listed) + ")</b>, shown in green. " + num(c.units_read_by_ai_unconfirmed) + " more are read by AI and wait for a person, shown in amber and not in the numbers below.</p>";
  }
  function leadText(a) {
    var l = a.lead;
    if (!l) return "<p>A gap between the two highest needs at least two parties with votes.</p>";
    var core = l.tie ? esc(l.highest) + " and " + esc(l.second) + " have the same number of votes." : "Among the confirmed forms loaded so far, <b>" + esc(l.highest) + "</b> has <b>" + num(l.votes) + "</b> more votes than <b>" + esc(l.second) + "</b> (" + (l.points == null ? "n/a" : Number(l.points).toFixed(2)) + " percentage points of valid votes).";
    return "<p class=box>" + core + " This is arithmetic on the forms loaded so far, not a projection and not a call. Units differ in size and arrive in no set order, so it can move as more forms load. See the coverage above.</p>";
  }
  function trend(rows, parties) {
    if (!rows || rows.length < 2) return "<p><small>The trend appears once the numbers have changed at least twice.</small></p>";
    var W = 600, H = 220, P = 34, mx = 0, all = parties.slice().sort();
    var series = {};
    all.forEach(function (p) { series[p] = rows.map(function (r) { var s = r.valid ? 100 * (r.parties[p] || 0) / r.valid : 0; if (s > mx) mx = s; return s; }); });
    mx = Math.max(10, Math.ceil(mx / 10) * 10);
    var X = function (i) { return P + (W - P - 70) * i / (rows.length - 1); }, Y = function (v) { return H - 24 - (H - 40) * v / mx; };
    var svg = "<svg viewBox='0 0 " + W + " " + H + "' width='100%' role=img aria-label='Share of valid votes by party over time'>";
    for (var g = 0; g <= mx; g += mx / 4) svg += "<line x1=" + P + " x2=" + (W - 70) + " y1=" + Y(g) + " y2=" + Y(g) + " stroke='#e3e8e3'/><text x=2 y=" + (Y(g) + 4) + " font-size=11 fill='#566a62'>" + Math.round(g) + "%</text>";
    all.forEach(function (p) {
      var pts = series[p].map(function (v, i) { return X(i) + "," + Y(v); }).join(" ");
      svg += "<polyline fill=none stroke='" + colorOf(p, all) + "' stroke-width=2 points='" + pts + "'/><text x=" + (W - 66) + " y=" + (Y(series[p][series[p].length - 1]) + 4) + " font-size=12 fill='" + colorOf(p, all) + "'>" + esc(p) + "</text>";
    });
    svg += "<text x=" + P + " y=" + (H - 6) + " font-size=11 fill='#566a62'>" + esc(rows[0].t.slice(0, 16).replace("T", " ")) + " UTC</text><text x=" + (W - 70) + " y=" + (H - 6) + " font-size=11 text-anchor=end fill='#566a62'>" + esc(rows[rows.length - 1].t.slice(0, 16).replace("T", " ")) + " UTC</text></svg>";
    return "<h4>Share of valid votes over time</h4><div class=w>" + svg + "</div><p><small>Each point is a moment when the numbers changed. " + num(rows.length) + " points. The first points rest on few forms, so early swings are expected.</small></p>";
  }
  function stateTable(rows) {
    if (!rows || !rows.length) return "";
    return "<h4>By state, confirmed forms loaded so far</h4><div class=w><table style='min-width:560px'><tr><th>State</th><th>Units</th><th>Valid votes</th><th>Highest votes</th><th>Second</th><th>Gap</th></tr>" + rows.map(function (r) {
      return "<tr><td>" + esc(r.area) + "</td><td class=n>" + num(r.units) + "</td><td class=n>" + num(r.valid_votes) + "</td><td>" + (r.highest ? esc(r.highest.party) + " " + num(r.highest.votes) : "") + "</td><td>" + (r.second ? esc(r.second.party) + " " + num(r.second.votes) : "") + "</td><td class=n>" + (r.lead ? (r.lead.tie ? "tie" : num(r.lead.votes)) : "") + "</td></tr>";
    }).join("") + "</table></div>";
  }
  function tile(label, v) { return "<div class=tile><div class=tv>" + esc(v) + "</div><div>" + esc(label) + "</div></div>"; }
  document.addEventListener("click", function (ev) {
    var b = ev.target && ev.target.getAttribute && ev.target.getAttribute("data-order");
    if (b) { order = b; if (last_j) render(last_j); }
  });
  function render(j) {
    last_j = j;
    last = j.generated_at;
    var h = "", els = Object.keys(j.elections || {});
    if (!els.length) h = "<p>No election data has been loaded yet.</p>";
    els.forEach(function (el) {
      var e = j.elections[el], f = e.forms, r = e.results;
      h += "<article><h2>" + esc(el) + "</h2>";
      if (f) {
        h += "<h3>Result forms INEC's portal lists</h3><div class=tiles>" + tile("polling units listed", num(f.units_listed)) + tile("with a form link", num(f.with_form)) +
          tile("copies kept and fingerprinted", num(f.copies_kept)) + tile("units with a new version", num(f.units_with_new_version)) + "</div>" +
          "<p>Latest upload time listed: " + esc((f.latest_upload || "none").replace("T", " ").slice(0, 19)) + " UTC. Same link groups: " + num(f.same_link_groups) +
          ", same file groups: " + num(f.same_file_groups) + ", same document groups: " + num(f.same_document_groups) + ", link pattern differences: " + num(f.link_pattern_differences) + ".</p>";
        if (f.uploads_by_hour.length) {
          var mx = Math.max.apply(null, f.uploads_by_hour.map(function (x) { return x.forms; }));
          h += "<h4>Forms uploaded each hour (UTC)</h4><div class=w><table>" + f.uploads_by_hour.map(function (x) {
            return "<tr><td class=mono>" + esc(x.hour) + "</td><td class=n>" + num(x.forms) + "</td><td style='width:55%'><span class=hb style='width:" + Math.round(100 * x.forms / mx) + "%'></span></td></tr>";
          }).join("") + "</table></div>";
        }
      }
      if (r) {
        var t = r.totals, c = r.units_in_each_total;
        if (r.analysis && r.analysis.shares_ranked.length) {
          var an = r.analysis;
          h += "<h3>Votes, shares and gap</h3>" + coverageBar(an.coverage) + leadText(an) + barChart(an) + "<div class=tiles>" + tile("turnout (votes cast as a share of registered, " + num(an.units_behind_turnout) + " units)", pct(an.turnout_percent)) +
            tile("rejected as a share of votes cast", pct(an.rejected_percent_of_votes_cast)) + tile("valid votes behind the shares", num(an.valid_votes_behind_shares)) + "</div>" +
            trend((j.history || {})[el], an.shares_ranked.map(function (x) { return x.party; })) + stateTable(r.by_state);
        }
        h += "<h3>Figures printed on the forms loaded so far</h3><p>From " + num(r.units_with_figures) + " polling units. Plain sums of what each form says. Not a result and not a call.</p><div class=tiles>" +
          tile("registered (" + num(c.registered) + " units)", num(t.registered)) + tile("accredited (" + num(c.accredited) + " units)", num(t.accredited)) +
          tile("valid (" + num(c.valid) + " units)", num(t.valid)) + tile("rejected (" + num(c.rejected) + " units)", num(t.rejected)) +
          tile("units that do not add up as printed", num(r.units_whose_figures_do_not_add_up_as_printed)) + tile("units with changed figures", num(r.units_with_changed_figures)) + "</div>";
        var ai = r.read_by_ai_awaiting_confirmation;
        if (ai) {
          h += "<p class=warn><b>Read by AI, awaiting a person's confirmation: " + num(ai.units) + " units.</b> Not in the totals above. Valid " + num(ai.totals.valid) + ", rejected " + num(ai.totals.rejected) +
            ", votes cast " + num(ai.totals.votes_cast) + (ai.parties_alphabetical.length ? ". Party votes (alphabetical): " + ai.parties_alphabetical.map(function (p) { return esc(p.party) + " " + num(p.votes); }).join(", ") : "") + ".</p>";
        }
        if (r.parties_alphabetical.length) {
          h += "<h4>Party votes, listed alphabetically</h4><div class=w><table><tr><th>Party</th><th>Votes on forms loaded</th></tr>" + r.parties_alphabetical.map(function (p) {
            return "<tr><td>" + esc(p.party) + "</td><td class=n>" + num(p.votes) + "</td></tr>";
          }).join("") + "</table></div>";
        }
      } else {
        h += "<p>No figures from the forms have been loaded for this election. The forms are listed above, and figures appear here once they are loaded from INEC's published documents.</p>";
      }
      var fr = e.form_reading, dl = e.discrepancy_log, ch = e.chain;
      if (fr || dl || ch) {
        h += "<h3>Checks</h3><ul>";
        if (fr) h += "<li>Forms read: " + Object.keys(fr.states).map(function (k) { return num(fr.states[k]) + " " + esc(k.replace(/_/g, " ")); }).join(", ") + ". Where a person confirmed a form, the person differed from the AI's reading on " + num(fr.person_differed_from_ai) + " of " + num(fr.confirmed_with_an_ai_reading) + ".</li>";
        if (dl) h += "<li>Discrepancy log: " + num(dl.open) + " open (" + num(dl.established_open) + " established, " + num(dl.preliminary_open) + " preliminary), " + num(dl.cleared) + " cleared. <a href=\"discrepancies.html\">Open the log</a>. These are prompts to open documents, not proof.</li>";
        if (ch) h += "<li>Collation chain: " + Object.keys(ch).map(function (k) { return num(ch[k]) + " " + esc(k); }).join(", ") + ". <a href=\"chain.html\">Open the chain</a>.</li>";
        h += "</ul>";
      }
      var o = e.reported_by_others;
      if (o) {
        h += "<h3>Reported by others (not verified by CivicLens)</h3><p>" + num(o.figures_held) + " figures held from " + num(o.sources.length) + " sources. Each is what that source reported. " +
          "They are never added to INEC's figures. INEC's figure for the same place is shown beside it where forms are loaded.</p><ul>" +
          o.sources.map(function (s) { return "<li>" + esc(s.name) + " (" + esc(s.type) + "), " + num(s.figures) + " figures" + (s.latest_as_of ? ", as of " + esc(s.latest_as_of) : "") + "</li>"; }).join("") + "</ul>";
        if (o.headline_figures.length) {
          h += "<div class=w><table style=\"min-width:620px\"><tr><th>Reported by</th><th>Place</th><th>Figure</th><th>Value</th><th>As of</th><th>INEC forms loaded</th></tr>" + o.headline_figures.map(function (x) {
            return "<tr><td>" + esc(x.source) + "</td><td>" + esc(x.place) + "</td><td>" + esc(x.metric.replace(/_/g, " ") + (x.party ? " " + x.party : "")) + "</td><td class=n>" + num(x.value) +
              "</td><td>" + esc(x.as_of) + "</td><td class=n>" + (x.inec_loaded == null ? "none loaded" : num(x.inec_loaded) + " (" + num(x.inec_units) + " units)") + "</td></tr>";
          }).join("") + "</table></div>";
        }
        h += "<p><a href=\"others.html\">All reported figures, with sources and documents</a></p>";
      }
      h += "</article>";
    });
    var s = j.site || {};
    h += "<article><h2>The record</h2><div class=tiles>" + tile("entries in the public history", num(s.history_entries)) + tile("public evidence records", num(s.public_evidence_records)) +
      tile("press items", num(s.press_items)) + tile("other pages kept", num(s.other_pages_kept)) + tile("other pages looked at and left", num(s.other_pages_left)) + "</div>" +
      (s.history_head_sha256 ? "<p class=mono>Latest history fingerprint: " + esc(s.history_head_sha256) + "</p>" : "") + "</article>";
    var f = s.flag_numbers;
    if (f) {
      var st = f.by_status || {};
      h += "<article><h2>Flags on forms (preliminary)</h2><p class=m>Numbers only. The AI reader flags things worth a second look, such as overwriting or a missing stamp. A flag is not a finding. A person checks each one, and the number checked is shown here.</p><div class=tiles>" +
        tile("flags raised", num(f.flags_total)) + tile("forms with a flag", num(f.forms_with_a_flag)) + tile("not yet checked", num(st.unchecked || 0)) +
        tile("confirmed by a person", num(st.confirmed || 0)) + tile("dismissed by a person", num(st.dismissed || 0)) + "</div>";
      var k = f.by_kind || {}, names = Object.keys(k);
      if (names.length) {
        h += "<div class=sc><table><tr><th class=n>Kind</th><th>Flags</th><th>Forms</th><th>Confirmed</th><th>Dismissed</th></tr>" + names.map(function (n) {
          return "<tr><td>" + esc(n.replace(/_/g, " ")) + "</td><td>" + num(k[n].flags) + "</td><td>" + num(k[n].forms) + "</td><td>" + num(k[n].confirmed) + "</td><td>" + num(k[n].dismissed) + "</td></tr>";
        }).join("") + "</table></div>";
      }
      h += "</article>";
    }
    $("live-body").innerHTML = h;
    age();
  }
  function load() {
    fetch(URL, { cache: "no-cache" }).then(function (r) { if (!r.ok) throw 0; return r.json(); }).then(render).catch(function () {
      $("live-age").textContent = "Could not load the latest numbers. Trying again.";
    });
  }
  try { if (navigator.connection && navigator.connection.saveData) { EVERY = 120000; } } catch (e) {}
  function tick() { if (!document.hidden) { load(); } }
  load(); setInterval(tick, EVERY); setInterval(age, 1000);
  document.addEventListener("visibilitychange", function () { if (!document.hidden) { load(); } });
})();
