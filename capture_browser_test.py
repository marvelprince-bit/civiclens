import json, os, sys, threading, time, shutil, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import capture as CP, merkle as M, witness as WT
WPRIV, WPUB = WT.keygen()
from playwright.sync_api import sync_playwright
"""Real-browser test of the capture page (optional; needs: pip install playwright && playwright install chromium).
Captures one unit online, one with the network off, then turns the network on and checks the queued capture is sent. Writes screenshots to OUT."""
from PIL import Image, ImageDraw, ImageFilter
OUT = tempfile.mkdtemp()
im = Image.new("RGB", (1600, 1100), (228, 226, 218)); dr = ImageDraw.Draw(im)
for i in range(40): dr.text((30, 20 + 26 * i), "APC %d  LP %d  PDP %d  NNPP %d" % (i * 91, i * 7, i * 13, i), fill=(30, 30, 40))
dr.ellipse((1000, 300, 1300, 600), fill=(255, 255, 255))
FORM = os.path.join(OUT, "form.jpg"); im.save(FORM, quality=92)
BLUR = os.path.join(OUT, "blurry.jpg"); im.resize((400, 280)).filter(ImageFilter.GaussianBlur(3)).save(BLUR)
d = tempfile.mkdtemp(); json.dump({"publisher": "t"}, open(os.path.join(d, "sources.json"), "w"))
srv = CP.Server(("127.0.0.1", 0), d, env={CP.KEY_ENV: "5a" * 32, M.ENV: "6b" * 32, WT.PUB_ENV: WPUB}, seal=False)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = "http://127.0.0.1:%d/" % srv.server_address[1]
out = {}
with sync_playwright() as p:
    b = p.chromium.launch()
    ctx = b.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2, bypass_csp=True)
    pg = ctx.new_page(); errs = []
    pg.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
    pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.goto(base); pg.wait_for_selector("input[name=how]")
    pg.fill("#pu", "13/02/03/005"); pg.check("input[value=posted]")
    pg.set_input_files("#pick", [FORM, BLUR])
    pg.wait_for_function("document.querySelectorAll('#thumbs li .mono').length==2 && ![...document.querySelectorAll('#thumbs li .mono')].some(e=>e.textContent.includes('fingerprinting'))", timeout=20000)
    pg.wait_for_timeout(800)
    out["thumb_text"] = pg.inner_text("#thumbs")
    pg.screenshot(path=os.path.join(OUT, "capture_s1.png"), full_page=True)
    pg.check("#wit"); pg.fill("#wname", "Test Witness"); pg.fill("#wphone", "08030000000"); pg.select_option("#wrole", "observer"); pg.check("#wconsent")
    pg.click("#send"); pg.wait_for_selector("#receiptBox:not([hidden])", timeout=20000)
    out["done1"] = pg.inner_text("#done")
    pg.screenshot(path=os.path.join(OUT, "capture_s2.png"), full_page=True)
    # offline capture
    pg.wait_for_timeout(1500)
    ctx.set_offline(True)
    pg.fill("#pu", "13/02/03/006"); pg.check("input[value=handed]")
    pg.set_input_files("#pick", [FORM])
    pg.wait_for_function("document.querySelectorAll('#thumbs li .mono').length==1 && !document.querySelector('#thumbs li .mono').textContent.includes('fingerprinting')", timeout=20000)
    pg.wait_for_timeout(500)
    pg.click("#send"); pg.wait_for_function("document.querySelector('#doneTitle').textContent.includes('Saved on this phone')", timeout=20000)
    out["offline"] = pg.inner_text("#done") + " || " + pg.inner_text("#queueInfo")
    ctx.set_offline(False)
    pg.evaluate("window.dispatchEvent(new Event('online'))")
    pg.wait_for_function("document.querySelector('#queueInfo').textContent===''", timeout=30000)
    out["after_online"] = pg.inner_text("#mine")
    pg.screenshot(path=os.path.join(OUT, "capture_s3.png"), full_page=True)
    out["errors"] = errs
    pg.click("#mine li:last-child button:has-text('Check status')"); pg.wait_for_timeout(1500)
    out["status_text"] = pg.inner_text("#mine")
    b.close()
db = CP.open_db(d); out["captures"] = [tuple(r) for r in db.execute("SELECT s.pu_code, c.how_seen, c.clock_skew_seconds IS NOT NULL, json_array_length(c.files) FROM captures c JOIN submissions s ON s.id=c.submission_id")]; db.close()
out["witness_opened"] = WT.open_one(d, 1, "browser test", {WT.PRIV_ENV: WPRIV}); q = CP.show(d, 1); out["phone_q"] = q["phone_quality"]; out["server_q"] = q["server_quality"]; out["client"] = q["client"]
print(json.dumps(out, indent=1, default=str)); print("screenshots in", OUT)
