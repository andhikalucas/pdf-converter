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

## Using it

- Add files with **Add files…** (Ctrl+O), or drag files and folders onto the window. PDFs go to the *PDF → Images* tab, and images go to *Images → PDF*.
- Switch between **List** and **Preview** (thumbnails) with the buttons at the top right.
- Select files with click, Ctrl+click and Shift+click. Ctrl+A selects everything.
- Reorder by dragging, with **Move up / Move down** (Ctrl+↑ / Ctrl+↓), or with **Sort A–Z**. PDF pages follow the list order.
- **Include: Selected only** converts just the files you selected.
- Delete removes the selected files from the list. Double-click opens a file.
- Existing files are never overwritten. New files get a ` (2)` suffix instead.

## Quality

- **Images → PDF adds no compression loss.** JPEGs are embedded byte-for-byte. PNGs and other formats are stored as lossless (Flate) data, so transparency is kept. Each page is the size of its image, and phone photos are rotated using their EXIF orientation.
- **PDF → Images, "Original quality"**: a page that is just a single image is written out exactly as stored, with no re-rendering. Other pages are rendered at the native resolution of their main image, or at 300 DPI if they are mostly text. You can also choose a fixed 150, 300 or 600 DPI.
- PNG export is lossless. JPG export uses quality 95, except that original JPEGs are copied out untouched.
