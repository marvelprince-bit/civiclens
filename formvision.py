"""Prepare a single evidence image without changing the archived original."""
import hashlib
import io
import threading
from PIL import Image, ImageOps, ImageFilter

try:
    import pillow_heif
    pillow_heif.register_heif_opener()
except ImportError:
    pass

EXTS = (".jpeg", ".jpg", ".png", ".webp", ".heic", ".heif", ".avif", ".bmp", ".tif", ".tiff", ".gif", ".pdf")
_slots = threading.BoundedSemaphore(2)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def prepare(data, enhanced=False):
    with _slots:
        if data.startswith(b"%PDF-"):
            import ai_reader
            data = ai_reader.pdf_first_page_png(data)
        with Image.open(io.BytesIO(data), formats=["JPEG", "PNG", "WEBP", "HEIF", "AVIF", "BMP", "TIFF", "GIF"]) as src:
            if src.width * src.height > 44000000 or max(src.size) > 16000:
                raise ValueError("oversized scan: split or resize a working copy for review")
            if getattr(src, "n_frames", 1) != 1:
                raise ValueError("multiple frames: separate each form before reading")
            src.load()
            if (not enhanced and src.format in ("JPEG", "PNG") and src.mode in ("L", "RGB")
                    and not src.getexif() and not src.info.get("exif") and "transparency" not in src.info
                    and len(data) < 12000000 and max(src.size) <= 5000):
                return data, Image.MIME[src.format]
            im = ImageOps.exif_transpose(src)
            im.thumbnail((5000, 5000), Image.Resampling.LANCZOS)
            if "A" in im.getbands() or "transparency" in im.info:
                rgba = im.convert("RGBA")
                im = Image.new("RGB", rgba.size, "white")
                im.paste(rgba, mask=rgba.getchannel("A"))
            else:
                im = im.convert("RGB")
            if enhanced:
                im = ImageOps.autocontrast(im.convert("L"), cutoff=0.3)
                if max(im.size) < 1800:
                    im = im.resize((im.width*2, im.height*2), Image.Resampling.LANCZOS)
                im = im.filter(ImageFilter.UnsharpMask(radius=1.4, percent=95, threshold=4))
            im.info.clear()
            out = io.BytesIO()
            im.save(out, format="PNG")
            if out.tell() <= 12000000:
                return out.getvalue(), "image/png"
            out = io.BytesIO()
            im.save(out, format="JPEG", quality=95, subsampling=0)
            if out.tell() > 16000000:
                raise ValueError("working copy too large: split for review")
            return out.getvalue(), "image/jpeg"


def retry(data, task, readers, first, final, read, skip=()):
    """Only fill unresolved cells. A prior contrary digit vetoes the proposed recovery. The second reader (the paid one) is asked only for the cells where the first
    now proposes a number, because a cell is filled only when both agree; it is not told what the first one read."""
    keys = [k for k, v in final.items() if type(v) is not int and k not in skip]
    if not keys:
        return None
    log = {"keys": keys, "recovered": [], "reads": []}

    def compatible(v, a):
        return v is None or (len(str(v)) == len(str(a)) and all(x == "?" or x == y for x, y in zip(str(v), str(a))))

    try:
        image, mime = prepare(data, enhanced=True)
        log["sha256"] = digest(image)
        open_ = keys
        for reader in readers:
            vals, raw, _ = read(reader, image, mime, task, keys=open_)
            log["reads"].append({"model": reader.model, "values": vals, "raw": raw})
            open_ = [k for k in open_ if type(vals.get(k)) is int and all(compatible(v.get(k), vals[k]) for v in first if v)]
            if not open_:
                break
        if len(log["reads"]) == 2:
            for k in open_:
                a, b = [x["values"].get(k) for x in log["reads"]]
                if a == b:
                    final[k] = a
                    log["recovered"].append(k)
    except Exception as exc:
        log["error"] = type(exc).__name__
    return log
