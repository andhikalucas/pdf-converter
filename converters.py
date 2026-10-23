"""Image <-> PDF conversion helpers. No GUI code in here.

Quality rules:
- Images -> PDF never adds lossy compression. JPEG files are embedded
  byte-for-byte; PNG (and other formats) are stored as lossless Flate data.
- PDF -> images in "original" mode (dpi=None) writes a page's embedded image
  back out untouched when the page is just that image, and otherwise renders
  at the image's native resolution so nothing is resampled down.
"""
import io
import os
import re

import pymupdf
from PIL import Image, ImageOps

IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tif", ".tiff", ".webp")
ORIENTATION = 0x0112  # EXIF tag
# EXIF orientations that are plain rotations -> counter-clockwise degrees for insert_image
EXIF_ROTATE = {1: 0, 3: 180, 6: 270, 8: 90}
FALLBACK_DPI = 300  # pages that aren't mostly one image (e.g. text)
JPG_QUALITY = 95


def natural_key(text):
    """Sort key so 'page2' comes before 'page10'."""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", text)]


def unique_path(path):
    """path, or 'name (2).ext', 'name (3).ext', ... if it already exists."""
    base, ext = os.path.splitext(path)
    n = 2
    while os.path.exists(path):
        path = f"{base} ({n}){ext}"
        n += 1
    return path


def flatten(im):
    """RGB copy of im with any transparency composited onto white."""
    if im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info:
        im = im.convert("RGBA")
        bg = Image.new("RGB", im.size, "white")
        bg.paste(im, mask=im.getchannel("A"))
        return bg
    return im.convert("RGB")


def image_size(path):
    """(width, height) as displayed, i.e. after EXIF rotation. Raises if not an image."""
    with Image.open(path) as im:
        w, h = im.size
        return (h, w) if im.getexif().get(ORIENTATION) in (5, 6, 7, 8) else (w, h)


def pdf_page_count(path):
    with pymupdf.open(path) as doc:
        if doc.needs_pass:
            raise ValueError("password-protected PDFs are not supported")
        return doc.page_count


def thumbnail(path, page=None, size=160):
    """Small RGB PIL image of an image file, or of one page of a PDF."""
    if page is None:
        with Image.open(path) as im:
            im.draft("RGB", (size, size))  # fast reduced-size JPEG decode
            im = ImageOps.exif_transpose(im)
        im.thumbnail((size, size))
        return flatten(im)
    with pymupdf.open(path) as doc:
        p = doc[page]
        zoom = size / max(p.rect.width, p.rect.height)
        pix = p.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
        return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)


# ---------------------------------------------------------------- images -> PDF

def _add_image_page(doc, path):
    with Image.open(path) as im:
        fmt, (w, h) = im.format, im.size
        try:
            dpi = [max(float(d), 72.0) for d in im.info.get("dpi", (72, 72))[:2]]
        except (TypeError, ValueError):
            dpi = [72.0, 72.0]
        orientation = im.getexif().get(ORIENTATION, 1)
        if fmt in ("JPEG", "PNG") and orientation in EXIF_ROTATE:
            # embed the original file: JPEG stays byte-identical, PNG becomes lossless Flate
            with open(path, "rb") as f:
                data = f.read()
            rotate = EXIF_ROTATE[orientation]
        else:
            # other formats (or mirrored EXIF): re-encode as PNG, which is lossless
            im = ImageOps.exif_transpose(im)
            if im.mode not in ("1", "L", "LA", "RGB", "RGBA"):
                im = im.convert("RGBA" if im.has_transparency_data else "RGB")
            buf = io.BytesIO()
            im.save(buf, "PNG")
            data, (w, h), rotate = buf.getvalue(), im.size, 0
    # page size in points; 72 dpi (the default) means 1 pixel = 1 point
    pw, ph = w * 72 / dpi[0], h * 72 / dpi[1]
    if rotate in (90, 270):
        pw, ph = ph, pw
    page = doc.new_page(width=pw, height=ph)
    page.insert_image(page.rect, stream=data, rotate=rotate)


def images_to_pdf(paths, out, progress=None):
    """Combine images into one PDF, one page per image, in the given order."""
    doc = pymupdf.open()
    try:
        for i, path in enumerate(paths, 1):
            _add_image_page(doc, path)
            if progress:
                progress(i, len(paths))
        doc.save(out, garbage=3, deflate=True)
    finally:
        doc.close()
    return [out]


def images_to_pdfs(paths, folder, progress=None):
    """One PDF per image, named after the image. Never overwrites existing files."""
    outputs = []
    for i, path in enumerate(paths, 1):
        stem = os.path.splitext(os.path.basename(path))[0]
        outputs += images_to_pdf([path], unique_path(os.path.join(folder, stem + ".pdf")))
        if progress:
            progress(i, len(paths))
    return outputs


# ---------------------------------------------------------------- PDF -> images

def _main_image(page):
    """Info dict of the largest image on the page if it covers most of it, else None."""
    infos = page.get_image_info(xrefs=True)
    if not infos:
        return None
    best = max(infos, key=lambda i: abs(pymupdf.Rect(i["bbox"]) & page.rect))
    if abs(pymupdf.Rect(best["bbox"]) & page.rect) < 0.5 * abs(page.rect):
        return None
    best["count"] = len(infos)
    return best


def _native_dpi(info):
    box = pymupdf.Rect(info["bbox"])
    dpi = 72 * max(info["width"], info["height"]) / max(box.width, box.height)
    return min(max(round(dpi), 72), 600)


def _write_original(doc, page, info, out, fmt):
    """Save the page's embedded image as-is, without re-rendering. False if not possible."""
    a, b, c, d = info["transform"][:4]
    fills = all(abs(x - y) < 1.5 for x, y in zip(info["bbox"], page.rect))
    if (info["count"] != 1 or not info.get("xref") or page.rotation or b or c or a <= 0 or d <= 0
            or not fills or page.get_text().strip()):
        return False
    try:
        raw = doc.extract_image(info["xref"])
        if fmt == "jpg":
            # only a plain JPEG can be written out without re-encoding
            if raw["ext"] in ("jpeg", "jpg") and not raw["smask"] and raw["colorspace"] in (1, 3):
                with open(out, "wb") as f:
                    f.write(raw["image"])
                return True
            return False
        pix = pymupdf.Pixmap(doc, info["xref"])
        if raw["smask"]:
            pix = pymupdf.Pixmap(pix, pymupdf.Pixmap(doc, raw["smask"]))
        if pix.colorspace and pix.colorspace.n not in (1, 3):
            pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
        pix.save(out)
        return True
    except Exception:
        return False


def _export_page(doc, page, out, fmt, dpi):
    if dpi is None:
        dpi = FALLBACK_DPI
        info = _main_image(page)
        if info:
            if _write_original(doc, page, info, out, fmt):
                return
            dpi = _native_dpi(info)
    page.get_pixmap(dpi=dpi, alpha=False).save(out, jpg_quality=JPG_QUALITY)


def pdf_to_images(pages, folder, fmt="png", dpi=None, progress=None):
    """Export (pdf_path, page_index) pairs as fmt ('png' or 'jpg') files in folder.

    dpi=None keeps original image quality; a number renders every page at that DPI.
    """
    outputs, docs = [], {}
    try:
        for n, (path, index) in enumerate(pages, 1):
            if path not in docs:
                docs[path] = pymupdf.open(path)
            doc = docs[path]
            stem = os.path.splitext(os.path.basename(path))[0]
            width = len(str(doc.page_count))
            out = unique_path(os.path.join(folder, f"{stem}_page{index + 1:0{width}d}.{fmt}"))
            _export_page(doc, doc[index], out, fmt, dpi)
            outputs.append(out)
            if progress:
                progress(n, len(pages))
    finally:
        for doc in docs.values():
            doc.close()
    return outputs
