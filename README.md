# PDF Converter

Because most pdf converter websites have a limit to the uploaded files

- **Images → PDF**: PNG, JPG, BMP, GIF, TIFF and WEBP. Combine them into one PDF or make one PDF per image.
- **PDF → Images**: export pages as PNG or JPG.

## Run

```
pip install -r requirements.txt
python app.py
```

Or double-click `PDF Converter.pyw` to open it without a console window.

### macOS

Install Python 3 (with Tk support), then from this folder run:

```
python3 -m pip install -r requirements.txt
```

Double-click `Run on Mac.command` to start the app. The launcher opens Terminal while the app runs; you can also use `python3 app.py` from Terminal. On macOS, **⌘O** adds files, **⌘A** selects all, and **⌘↑ / ⌘↓** moves selected images. Double-clicked files and completed output open in their default macOS apps.

## Using it

- Add files with **Add files…** (Ctrl+O on Windows/Linux, ⌘O on macOS), or drag files and folders onto the window. PDFs go to the *PDF → Images* tab, and images go to *Images → PDF*.
- Switch between **List** and **Preview** (thumbnails) with the buttons at the top right.
- Select files with click, the platform's modifier-click (Ctrl on Windows/Linux, ⌘ on macOS), and Shift+click. Ctrl+A / ⌘A selects everything.
- Reorder by dragging, with **Move up / Move down** (Ctrl+↑ / Ctrl+↓ on Windows/Linux, ⌘↑ / ⌘↓ on macOS), or with **Sort A–Z**. PDF pages follow the list order.
- **Include: Selected only** converts just the files you selected.
- Delete removes the selected files from the list. Double-click opens a file.
- Existing files are never overwritten. New files get a ` (2)` suffix instead.

## Quality

- **Images → PDF adds no compression loss.** JPEGs are embedded byte-for-byte. PNGs and other formats are stored as lossless (Flate) data, so transparency is kept. Each page is the size of its image, and phone photos are rotated using their EXIF orientation.
- **PDF → Images, "Original quality"**: a page that is just a single image is written out exactly as stored, with no re-rendering. Other pages are rendered at the native resolution of their main image, or at 300 DPI if they are mostly text. You can also choose a fixed 150, 300 or 600 DPI.
- PNG export is lossless. JPG export uses quality 95, except that original JPEGs are copied out untouched.
