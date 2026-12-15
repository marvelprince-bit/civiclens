(function () {
  "use strict";
  var box = document.getElementById("calc");
  if (!box) { return; }
  function esc(s) { return String(s).replace(/[&<>"]/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]; }); }
  function num(v) { var n = Number(String(v).replace(/[,\s]/g, "")); return isFinite(n) && String(v).trim() !== "" ? n : null; }
  function fmt(n) { return n.toLocaleString("en-US", { maximumFractionDigits: 2 }); }
  box.innerHTML = "<p><label>Total records (the whole set)<br><input id=ct inputmode=numeric></label></p>" +
    "<p><label>How many of them are flagged, removed or invalid<br><input id=cf inputmode=numeric></label></p><div id=co aria-live=polite></div>";
  var t = document.getElementById("ct"), f = document.getElementById("cf"), o = document.getElementById("co");
  function run() {
    var a = num(t.value), b = num(f.value);
    if (a === null || b === null) { o.innerHTML = "<p class=m>Enter both figures.</p>"; return; }
    if (a <= 0 || b < 0 || b > a) { o.innerHTML = "<p class=box>The flagged figure cannot be bigger than the total, and the total must be above zero.</p>"; return; }
    o.innerHTML = "<table><tr><th>Step</th><th class=n>Result</th></tr>" +
      "<tr><td>Share flagged = " + esc(fmt(b)) + " / " + esc(fmt(a)) + " x 100</td><td class=n>" + esc(fmt(b / a * 100)) + "%</td></tr>" +
      "<tr><td>Remainder = " + esc(fmt(a)) + " - " + esc(fmt(b)) + "</td><td class=n>" + esc(fmt(a - b)) + "</td></tr></table>" +
      "<p class=m>The remainder is a calculation. It does not confirm that the remaining records are valid.</p>";
  }
  t.addEventListener("input", run); f.addEventListener("input", run); run();
  fetch("data/calc_defaults.json", { cache: "no-cache" }).then(function (r) { if (!r.ok) { throw 0; } return r.json(); }).then(function (j) {
    var h = "";
    (j.sets || []).forEach(function (s, i) {
      h += "<p><button type=button data-i=" + i + ">Use: " + esc(s.label) + "</button> <small>Source: " + (/^https?:\/\//.test(s.source_url || "") ? "<a href=\"" + esc(s.source_url) + "\" rel=noopener>" + esc(s.source_name || "link") + "</a>" : esc(s.source_name || "not given")) + "</small></p>";
    });
    document.getElementById("defaults").innerHTML = h;
    Array.prototype.forEach.call(document.querySelectorAll("#defaults button"), function (b) {
      b.addEventListener("click", function () { var s = j.sets[Number(b.getAttribute("data-i"))]; t.value = s.total; f.value = s.flagged; run(); });
    });
  }).catch(function () {});
})();
