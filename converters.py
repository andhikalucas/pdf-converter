"""Image <-> PDF conversion helpers. No GUI code in here.

Quality rules:
- Images -> PDF never adds lossy compression. JPEG files are embedded
  byte-for-byte; PNG (and other formats) are stored as lossless Flate data.
- PDF -> images in "original" mode (dpi=None) writes a page's embedded image
  back out untouched when the page is just that image, and otherwise renders
  at the image's native resolution so nothing is resampled down.
"""
import io
import math
import os
import re
import stat
import tempfile

import pymupdf
from PIL import Image, ImageOps

IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tif", ".tiff", ".webp")
ORIENTATION = 0x0112  # EXIF tag
# EXIF orientations that are plain rotations -> counter-clockwise degrees for insert_image
EXIF_ROTATE = {1: 0, 3: 180, 6: 270, 8: 90}
FALLBACK_DPI = 300  # pages that aren't mostly one image (e.g. text)
JPG_QUALITY = 95
MAX_PDF_PAGES = 2000
MAX_RASTER_PIXELS = 50_000_000
MAX_IMAGE_BYTES = 100 * 1024 * 1024
MAX_DOC_CACHE = 16

Image.MAX_IMAGE_PIXELS = MAX_RASTER_PIXELS


def natural_key(text):
    """Sort key so 'page2' comes before 'page10'."""
    return [int(t) if t.isdecimal() else t.lower() for t in re.split(r"(\d+)", text)]


def unique_path(path):
    """path, or 'name (2).ext', 'name (3).ext', ... if it already exists (including dangling symlinks)."""
    base, ext = os.path.splitext(path)
    n = 2
    while os.path.lexists(path):
        path = f"{base} ({n}){ext}"
        n += 1
    return path


def _reserve_output_path(path, allow_overwrite=False):
    """Atomically reserve path without following symlinks. Returns (reserved_path, fd)."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    if not allow_overwrite:
        base, ext = os.path.splitext(path)
        n = 2
        candidate = path
        while True:
            try:
                fd = os.open(candidate, flags, 0o644)
                return candidate, fd
            except FileExistsError:
                candidate = f"{base} ({n}){ext}"
                n += 1
    if os.path.islink(path):
        raise ValueError("Refusing to overwrite a symlink")
    fd = os.open(path, flags, 0o644)
    return path, fd


def _atomic_write_bytes(path, data, allow_overwrite=False):
    """Write bytes to path without following symlinks or overwriting existing files unless allowed."""
    if allow_overwrite:
        directory = os.path.dirname(os.path.abspath(path))
        if os.path.islink(path):
            raise ValueError("Refusing to overwrite a symlink")
        fd, tmp = tempfile.mkstemp(dir=directory, prefix=".pdfconv_")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            if os.path.islink(path):
                raise ValueError("Refusing to overwrite a symlink")
            os.replace(tmp, path)
            return path
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    reserved, fd = _reserve_output_path(path, allow_overwrite=False)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        return reserved
    except Exception:
        try:
            os.unlink(reserved)
        except OSError:
            pass
        raise


def _open_pdf(path):
    """Open a file strictly as a PDF and reject encrypted documents."""
    doc = pymupdf.open(path, filetype="pdf")
    if doc.needs_pass:
        doc.close()
        raise ValueError("password-protected PDFs are not supported")
    return doc


def _read_regular_image(path):
    """Read a regular non-symlink image file once, enforcing MAX_IMAGE_BYTES."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("not a regular file")
        if st.st_size > MAX_IMAGE_BYTES:
            raise ValueError(f"image exceeds {MAX_IMAGE_BYTES // (1024 * 1024)} MB limit")
        with os.fdopen(fd, "rb") as f:
            fd = -1
            data = f.read(MAX_IMAGE_BYTES + 1)
    finally:
        if fd != -1:
            os.close(fd)
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError(f"image exceeds {MAX_IMAGE_BYTES // (1024 * 1024)} MB limit")
    return data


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
    with _open_pdf(path) as doc:
        if doc.page_count > MAX_PDF_PAGES:
            raise ValueError(f"PDF exceeds maximum supported page count ({MAX_PDF_PAGES})")
        return doc.page_count


def thumbnail(path, page=None, size=160):
    """Small RGB PIL image of an image file, or of one page of a PDF."""
    if page is None:
        with Image.open(path) as im:
            im.draft("RGB", (size, size))  # fast reduced-size JPEG decode
            im.thumbnail((size, size))
            im = ImageOps.exif_transpose(im)
        return flatten(im)
    with _open_pdf(path) as doc:
        p = doc[page]
        max_dim = max(p.rect.width, p.rect.height)
        if max_dim <= 0:
            raise ValueError("PDF page has zero dimensions")
        zoom = size / max_dim
        pix = p.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
        return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)


# ---------------------------------------------------------------- images -> PDF

def _parse_dpi(raw_dpi):
    try:
        if not isinstance(raw_dpi, (tuple, list)) or len(raw_dpi) < 2:
            return [72.0, 72.0]
        vals = []
        for d in raw_dpi[:2]:
            v = float(d)
            if not math.isfinite(v) or v <= 0:
                return [72.0, 72.0]
            vals.append(min(max(v, 72.0), 2400.0))
        return vals
    except (TypeError, ValueError):
        return [72.0, 72.0]


def _add_image_page(doc, path):
    raw_data = _read_regular_image(path)
    with Image.open(io.BytesIO(raw_data)) as im:
        fmt, (w, h) = im.format, im.size
        dpi = _parse_dpi(im.info.get("dpi", (72, 72)))
        orientation = im.getexif().get(ORIENTATION, 1)
        if fmt in ("JPEG", "PNG") and orientation in EXIF_ROTATE:
            # embed the original file: JPEG stays byte-identical, PNG becomes lossless Flate
            data = raw_data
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


def _save_pdf_safely(doc, out, allow_overwrite=False):
    """Save PDF via atomic temp file without following symlinks."""
    directory = os.path.dirname(os.path.abspath(out))
    if os.path.islink(out):
        raise ValueError("Refusing to write to a symlink")
    fd, tmp = tempfile.mkstemp(dir=directory, suffix=".pdf", prefix=".pdfconv_")
    os.close(fd)
    try:
        doc.save(tmp, garbage=3, deflate=True)
        if allow_overwrite:
            if os.path.islink(out):
                raise ValueError("Refusing to overwrite a symlink")
            os.replace(tmp, out)
            return out
        # Never overwrite an existing file or dangling symlink
        base, ext = os.path.splitext(out)
        n = 2
        candidate = out
        while True:
            if os.path.lexists(candidate):
                candidate = f"{base} ({n}){ext}"
                n += 1
                continue
            try:
                os.link(tmp, candidate)
                os.unlink(tmp)
                return candidate
            except FileExistsError:
                candidate = f"{base} ({n}){ext}"
                n += 1
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def images_to_pdf(paths, out, progress=None, allow_overwrite=True):
    """Combine images into one PDF, one page per image, in the given order."""
    doc = pymupdf.open()
    try:
        for i, path in enumerate(paths, 1):
            _add_image_page(doc, path)
            if progress:
                progress(i, len(paths))
        saved = _save_pdf_safely(doc, out, allow_overwrite=allow_overwrite)
    finally:
        doc.close()
    return [saved]


def images_to_pdfs(paths, folder, progress=None):
    """One PDF per image, named after the image. Never overwrites existing files."""
    outputs = []
    for i, path in enumerate(paths, 1):
        stem = os.path.splitext(os.path.basename(path))[0]
        outputs += images_to_pdf([path], unique_path(os.path.join(folder, stem + ".pdf")), allow_overwrite=False)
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
    max_box = max(box.width, box.height)
    if max_box <= 0:
        return FALLBACK_DPI
    dpi = 72 * max(info["width"], info["height"]) / max_box
    if not math.isfinite(dpi):
        return FALLBACK_DPI
    return min(max(round(dpi), 72), 600)


def _cap_dpi_for_page(page, dpi):
    w_pt, h_pt = abs(page.rect.width), abs(page.rect.height)
    if w_pt <= 0 or h_pt <= 0:
        raise ValueError("PDF page has zero dimensions")
    est_pixels = (w_pt * dpi / 72.0) * (h_pt * dpi / 72.0)
    if est_pixels > MAX_RASTER_PIXELS:
        scale = math.sqrt(MAX_RASTER_PIXELS / est_pixels)
        capped = int(dpi * scale)
        if capped < 18:
            raise ValueError("PDF page dimensions exceed maximum supported pixel budget")
        return capped
    return dpi


def _write_original(doc, page, info, out, fmt):
    """Save the page's embedded image as-is, without re-rendering. False if not possible."""
    a, b, c, d = info["transform"][:4]
    fills = all(abs(x - y) < 1.5 for x, y in zip(info["bbox"], page.rect))
    if (info["count"] != 1 or not info.get("xref") or page.rotation or b or c or a <= 0 or d <= 0
            or not fills or page.get_text().strip()):
        return None
    if info.get("width", 0) * info.get("height", 0) > MAX_RASTER_PIXELS:
        raise ValueError("Embedded image exceeds maximum supported pixel budget")
    try:
        raw = doc.extract_image(info["xref"])
        if len(raw.get("image", b"")) > MAX_IMAGE_BYTES:
            raise ValueError("Embedded image exceeds maximum byte limit")
        if fmt == "jpg":
            # only a plain JPEG can be written out without re-encoding
            if raw["ext"] in ("jpeg", "jpg") and not raw["smask"] and raw["colorspace"] in (1, 3):
                return _atomic_write_bytes(out, raw["image"], allow_overwrite=False)
            return None
        pix = pymupdf.Pixmap(doc, info["xref"])
        if pix.width * pix.height > MAX_RASTER_PIXELS:
            raise ValueError("Embedded image exceeds maximum supported pixel budget")
        if raw["smask"]:
            pix = pymupdf.Pixmap(pix, pymupdf.Pixmap(doc, raw["smask"]))
        if pix.colorspace and pix.colorspace.n not in (1, 3):
            pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
        data = pix.tobytes("png")
        return _atomic_write_bytes(out, data, allow_overwrite=False)
    except ValueError:
        raise
    except Exception:
        return None


def _export_page(doc, page, out, fmt, dpi):
    if dpi is None:
        dpi = FALLBACK_DPI
        info = _main_image(page)
        if info:
            saved = _write_original(doc, page, info, out, fmt)
            if saved:
                return saved
            dpi = _native_dpi(info)
    dpi = _cap_dpi_for_page(page, dpi)
    pix = page.get_pixmap(dpi=dpi, alpha=False)
    img_bytes = pix.tobytes("jpeg", jpg_quality=JPG_QUALITY) if fmt == "jpg" else pix.tobytes("png")
    return _atomic_write_bytes(out, img_bytes, allow_overwrite=False)


def pdf_to_images(pages, folder, fmt="png", dpi=None, progress=None):
    """Export (pdf_path, page_index) pairs as fmt ('png' or 'jpg') files in folder.

    dpi=None keeps original image quality; a number renders every page at that DPI.
    """
    outputs, docs = [], {}
    try:
        for n, (path, index) in enumerate(pages, 1):
            if path not in docs:
                if len(docs) >= MAX_DOC_CACHE:
                    oldest_key = next(iter(docs))
                    docs.pop(oldest_key).close()
                docs[path] = _open_pdf(path)
            doc = docs[path]
            stem = os.path.splitext(os.path.basename(path))[0]
            width = len(str(doc.page_count))
            out = unique_path(os.path.join(folder, f"{stem}_page{index + 1:0{width}d}.{fmt}"))
            saved = _export_page(doc, doc[index], out, fmt, dpi)
            outputs.append(saved)
            if progress:
                progress(n, len(pages))
    finally:
        for doc in docs.values():
            doc.close()
    return outputs
