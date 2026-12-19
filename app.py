"""PDF Converter: images -> PDF and PDF -> images, with a list view and a preview view."""
import base64
import io
import os
import platform
import subprocess
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import converters as cv

try:  # drag-and-drop from Explorer is optional
    from tkinterdnd2 import DND_FILES, TkinterDnD
    BaseTk = TkinterDnD.Tk
except ImportError:
    DND_FILES, BaseTk = None, tk.Tk

THUMB = 150
TILE_W, TILE_H = THUMB + 30, THUMB + 46
ACCENT, SEL_BG = "#2f6fdf", "#dce8fb"
IMAGE_TYPES = [("Images", " ".join("*" + e for e in cv.IMAGE_EXTS)), ("PNG", "*.png"),
               ("JPEG", "*.jpg *.jpeg"), ("All files", "*.*")]
RESOLUTIONS = {"Original quality (recommended)": None, "150 DPI": 150, "300 DPI": 300, "600 DPI": 600}
IS_MAC = platform.system() == "Darwin"
MOD_MASK = 0x8 if IS_MAC else 0x4
SHORTCUT = "Command" if IS_MAC else "Control"
UI_FONT = "TkDefaultFont" if IS_MAC else "Segoe UI"


import stat

def open_path(path, expect_dir=False, allowed_exts=None):
    """Open a validated non-symlink file or folder with the platform's default application."""
    full = os.path.abspath(path)
    st = os.lstat(full)
    if stat.S_ISLNK(st.st_mode):
        raise ValueError("Refusing to open a symlink.")
    if expect_dir:
        if not stat.S_ISDIR(st.st_mode):
            raise ValueError("Target is not a regular folder.")
    else:
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("Target is not a regular file.")
        if allowed_exts and not full.lower().endswith(allowed_exts):
            raise ValueError("Target file type is not allowed.")
    if IS_MAC:
        subprocess.Popen(["open", full])
    elif os.name == "nt":
        os.startfile(full)
    else:
        subprocess.Popen(["xdg-open", full])


def plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


def short(text, limit=24):
    return text if len(text) <= limit else text[: limit - 10] + "…" + text[-9:]


def human_size(n):
    for unit in ("B", "KB", "MB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def to_photo(im):
    """PIL image -> tk.PhotoImage via PNG data (Pillow's Tk bridge DLL can be blocked by Windows policy)."""
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return tk.PhotoImage(data=base64.b64encode(buf.getvalue()))


def option_row(parent, row, label, var, choices, command):
    ttk.Label(parent, text=label + ":").grid(row=row, column=0, sticky="w", padx=(0, 10), pady=2)
    for col, (text, value) in enumerate(choices, 1):
        ttk.Radiobutton(parent, text=text, value=value, variable=var,
                        command=command).grid(row=row, column=col, sticky="w", padx=(0, 14))


class Item:
    """One row/tile: an image file, or a single page of a PDF."""

    def __init__(self, path, info, page=None):
        self.path, self.info, self.page = path, info, page
        self.name = os.path.basename(path)
        self.key = (path, page)

    @property
    def caption(self):
        return short(self.name) if self.page is None else f"{short(self.name, 18)} · p{self.page + 1}"


def image_items(path):
    w, h = cv.image_size(path)
    return [Item(path, f"{w} × {h}   {human_size(os.path.getsize(path))}")]


def pdf_items(path):
    n = cv.pdf_page_count(path)
    return [Item(path, f"Page {i + 1} of {n}", page=i) for i in range(n)]


class FilePanel(ttk.Frame):
    """Files shown as a list or as preview thumbnails, with multi-select and drag-to-reorder."""

    def __init__(self, master, app, *, noun, filetypes, exts, make_items, reorderable, on_change):
        super().__init__(master)
        self.app, self.noun, self.filetypes, self.exts = app, noun, filetypes, exts
        self.make_items, self.reorderable, self.on_change = make_items, reorderable, on_change
        self.items, self.selected, self.anchor = [], set(), None
        self.thumbs, self.pumping, self.drag = {}, False, None
        self.cols, self.xoff = 1, 0
        self.view = tk.StringVar(value="list")

        bar = ttk.Frame(self)
        bar.pack(fill="x", pady=(0, 6))
        ttk.Button(bar, text="Add files…", command=self.add_dialog).pack(side="left")
        ttk.Button(bar, text="Remove", command=self.remove).pack(side="left", padx=(6, 0))
        ttk.Button(bar, text="Clear", command=self.clear).pack(side="left", padx=(6, 0))
        if reorderable:
            ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=10)
            ttk.Button(bar, text="Move up", command=lambda: self.move(-1)).pack(side="left")
            ttk.Button(bar, text="Move down", command=lambda: self.move(1)).pack(side="left", padx=(6, 0))
            ttk.Button(bar, text="Sort A–Z", command=self.sort).pack(side="left", padx=(6, 0))
        for text, value in (("Preview", "grid"), ("List", "list")):
            ttk.Radiobutton(bar, text=text, value=value, variable=self.view, style="Toolbutton",
                            command=self.show_view).pack(side="right")
        ttk.Label(bar, text="View:").pack(side="right", padx=(0, 6))

        body = ttk.Frame(self)
        body.pack(fill="both", expand=True)
        body.rowconfigure(0, weight=1)
        body.columnconfigure(0, weight=1)
        cols = ("n", "name", "info", "folder")
        self.tree = t = ttk.Treeview(body, columns=cols, show="headings", selectmode="extended",
                                     displaycolumns=cols if reorderable else cols[1:])
        for col, text, width, stretch in (("n", "#", 44, False), ("name", "Name", 260, True),
                                          ("info", "Details", 170, False), ("folder", "Folder", 260, True)):
            t.heading(col, text=text, anchor="w")
            t.column(col, width=width, stretch=stretch, anchor="w")
        self.canvas = c = tk.Canvas(body, bg="white", highlightthickness=0, yscrollincrement=24)
        self.scroll = ttk.Scrollbar(body, orient="vertical")
        self.marker = tk.Frame(t, bg=ACCENT, height=2)
        hint = (f"Drop {noun} here, or click “Add files…”" if DND_FILES
                else f"Click “Add files…” to add {noun}")
        self.empty = tk.Label(body, text=hint, bg="white", fg="#8a8a8a", font=(UI_FONT, 11))

        t.bind("<<TreeviewSelect>>", self.tree_selected)
        t.bind("<ButtonPress-1>", self.tree_press)
        t.bind("<B1-Motion>", self.tree_motion)
        t.bind("<ButtonRelease-1>", self.tree_release)
        t.bind("<Double-1>", lambda e: self.open_item(self.tree_index(e.y)))
        c.bind("<ButtonPress-1>", self.grid_press)
        c.bind("<B1-Motion>", self.grid_motion)
        c.bind("<ButtonRelease-1>", self.grid_release)
        c.bind("<Double-1>", lambda e: self.open_item(self.grid_index(e)))
        c.bind("<Configure>", lambda e: self.draw_grid())
        def _on_mousewheel(e):
            if IS_MAC:
                step = -e.delta if e.delta else 0
            else:
                step = -e.delta // 40
                if step == 0 and e.delta:
                    step = -1 if e.delta > 0 else 1
            if step:
                c.yview_scroll(step, "units")

        c.bind("<MouseWheel>", _on_mousewheel)
        if not IS_MAC and os.name != "nt":
            c.bind("<Button-4>", lambda e: c.yview_scroll(-1, "units"))
            c.bind("<Button-5>", lambda e: c.yview_scroll(1, "units"))
        for w in (t, c):
            w.bind("<Delete>", lambda e: self.remove())
            w.bind("<BackSpace>", lambda e: self.remove())
            w.bind(f"<{SHORTCUT}-a>", lambda e: self.select(self.items))
            if reorderable:
                w.bind(f"<{SHORTCUT}-Up>", lambda e: (self.move(-1), "break")[1])
                w.bind(f"<{SHORTCUT}-Down>", lambda e: (self.move(1), "break")[1])
        self.show_view()

    # ---- views

    def show_view(self):
        grid = self.view.get() == "grid"
        shown, hidden = (self.canvas, self.tree) if grid else (self.tree, self.canvas)
        hidden.grid_remove()
        hidden.configure(yscrollcommand="")
        shown.grid(row=0, column=0, sticky="nsew")
        shown.configure(yscrollcommand=self.scroll.set)
        self.scroll.configure(command=shown.yview)
        self.scroll.grid(row=0, column=1, sticky="ns")
        if grid:
            self.after_idle(self.draw_grid)
        self.update_empty()

    def refresh(self):
        """Rebuild both views from self.items / self.selected."""
        self.selected &= set(self.items)
        self.tree.delete(*self.tree.get_children())
        for i, it in enumerate(self.items):
            self.tree.insert("", "end", iid=str(i),
                             values=(i + 1, it.name, it.info, os.path.dirname(it.path)))
        self.tree.selection_set([str(i) for i, it in enumerate(self.items) if it in self.selected])
        if self.view.get() == "grid":
            self.draw_grid()
        self.update_empty()
        self.on_change()

    def update_empty(self):
        if self.items:
            self.empty.place_forget()
        else:
            self.empty.place(relx=0.5, rely=0.5, anchor="center")
            self.empty.lift()

    def reveal(self, i):
        if not 0 <= i < len(self.items):
            return
        self.tree.see(str(i))
        if self.view.get() == "grid":
            total = -(-len(self.items) // self.cols) * TILE_H + 12
            top, bottom = (f * total for f in self.canvas.yview())
            y = (i // self.cols) * TILE_H
            if y < top or y + TILE_H > bottom:
                self.canvas.yview_moveto(y / total)

    # ---- preview grid

    def grid_cols(self):
        return max(1, self.canvas.winfo_width() // TILE_W)

    def tile_xy(self, i):
        return self.xoff + (i % self.cols) * TILE_W, (i // self.cols) * TILE_H + 6

    def draw_grid(self):
        c = self.canvas
        c.delete("all")
        self.cols = self.grid_cols()
        self.xoff = max(0, (c.winfo_width() - self.cols * TILE_W) // 2)
        for i, it in enumerate(self.items):
            x, y = self.tile_xy(i)
            on = it in self.selected
            c.create_rectangle(x + 4, y, x + TILE_W - 4, y + TILE_H - 6, width=2, tags=f"bg{i}",
                               fill=SEL_BG if on else "white", outline=ACCENT if on else "white")
            self.draw_thumb(i, it)
            label = (f"{i + 1}. " if self.reorderable else "") + it.caption
            c.create_text(x + TILE_W / 2, y + THUMB + 22, text=label, font=(UI_FONT, 9), fill="#333")
        rows = -(-len(self.items) // self.cols)
        c.configure(scrollregion=(0, 0, c.winfo_width(), rows * TILE_H + 12))
        self.pump_thumbs()

    def draw_thumb(self, i, it):
        x, y = self.tile_xy(i)
        cx, cy = x + TILE_W / 2, y + 8 + THUMB / 2
        img = self.thumbs.get(it.key)
        self.canvas.delete(f"th{i}")
        if img:
            w, h = img.width(), img.height()
            self.canvas.create_rectangle(cx - w / 2 - 1, cy - h / 2 - 1, cx + w / 2, cy + h / 2,
                                         outline="#d0d0d0", tags=f"th{i}")
            self.canvas.create_image(cx, cy, image=img, tags=f"th{i}")
        else:  # still loading, or failed to load
            self.canvas.create_text(cx, cy, text="…" if it.key not in self.thumbs else "?",
                                    fill="#aaa", font=(UI_FONT, 18), tags=f"th{i}")

    def paint_selection(self):
        if self.view.get() != "grid":
            return
        for i, it in enumerate(self.items):
            on = it in self.selected
            self.canvas.itemconfigure(f"bg{i}", fill=SEL_BG if on else "white",
                                      outline=ACCENT if on else "white")

    def pump_thumbs(self):
        if not self.pumping:
            self.pumping = True
            self.after(10, self._pump)

    def _pump(self):
        """Load one missing thumbnail per tick, starting from the visible rows, so the UI stays live."""
        if self.view.get() != "grid":
            self.pumping = False
            return
        if self.app.working:
            self.after(200, self._pump)
            return
        first = min(int(self.canvas.canvasy(0) // TILE_H) * self.cols, len(self.items))
        order = list(range(first, len(self.items))) + list(range(first))
        todo = next((i for i in order if self.items[i].key not in self.thumbs), None)
        if todo is None:
            self.pumping = False
            return
        it = self.items[todo]
        try:
            self.thumbs[it.key] = to_photo(cv.thumbnail(it.path, it.page, THUMB))
        except Exception:
            self.thumbs[it.key] = None
        self.draw_thumb(todo, it)
        self.after(1, self._pump)

    def grid_index(self, e):
        x, y = self.canvas.canvasx(e.x) - self.xoff, self.canvas.canvasy(e.y) - 6
        col, row = int(x // TILE_W), int(y // TILE_H)
        i = row * self.cols + col
        return i if x >= 0 and y >= 0 and col < self.cols and i < len(self.items) else None

    def grid_slot(self, e):
        """Insertion index for a drop at the pointer, and where to draw the marker."""
        x, y = self.canvas.canvasx(e.x) - self.xoff, self.canvas.canvasy(e.y) - 6
        col = min(max(round(x / TILE_W), 0), self.cols)
        row = max(int(y // TILE_H), 0)
        slot = min(row * self.cols + col, len(self.items))
        if slot == len(self.items):
            row, col = divmod(slot, self.cols)
            if col == 0 and slot:
                row, col = row - 1, self.cols
        return slot, (self.xoff + col * TILE_W, row * TILE_H + 6)

    def grid_press(self, e):
        self.canvas.focus_set()
        self.drag = None
        i = self.grid_index(e)
        ctrl, shift = e.state & MOD_MASK, e.state & 0x1
        if i is None:
            if not (ctrl or shift):
                self.select(())
            return
        it = self.items[i]
        if shift and self.anchor is not None:
            a, b = sorted((min(self.anchor, len(self.items) - 1), i))
            self.select(self.items[a:b + 1])
        elif ctrl:
            self.anchor = i
            self.select(self.selected ^ {it})
        else:
            self.anchor = i
            if it not in self.selected:
                self.select([it])
            self.drag = {"x": e.x, "y": e.y, "active": False, "item": it}

    def grid_motion(self, e):
        d = self.drag
        if not d or not self.reorderable:
            return
        if not d["active"] and abs(e.x - d["x"]) + abs(e.y - d["y"]) < 8:
            return
        d["active"] = True
        if e.y < 30:
            self.canvas.yview_scroll(-1, "units")
        elif e.y > self.canvas.winfo_height() - 30:
            self.canvas.yview_scroll(1, "units")
        d["slot"], (mx, my) = self.grid_slot(e)
        self.canvas.delete("marker")
        self.canvas.create_line(mx, my + 6, mx, my + TILE_H - 12, fill=ACCENT, width=4, tags="marker")

    def grid_release(self, _e):
        d, self.drag = self.drag, None
        self.canvas.delete("marker")
        if not d:
            return
        if d["active"]:
            self.move_to(d["slot"])
        else:  # plain click inside a multi-selection: select just that one
            self.select([d["item"]])

    # ---- list view

    def tree_index(self, y):
        row = self.tree.identify_row(y)
        return int(row) if row else None

    def tree_selected(self, _e):
        self.selected = {self.items[int(i)] for i in self.tree.selection() if int(i) < len(self.items)}
        self.paint_selection()
        self.on_change()

    def tree_press(self, e):
        self.drag = None
        row = self.tree.identify_row(e.y)
        if not row or (e.state & (MOD_MASK | 0x1)) or self.tree.identify_region(e.x, e.y) != "cell":
            return  # let the Treeview handle modified clicks and headings itself
        self.drag = {"y": e.y, "active": False, "row": None}
        if row in self.tree.selection() and len(self.tree.selection()) > 1:
            # keep the multi-selection so the whole group can be dragged
            self.drag["row"] = row
            self.tree.focus_set()
            self.tree.focus(row)
            return "break"

    def tree_slot(self, y):
        row = self.tree.identify_row(y)
        if row:
            i = int(row)
            _, by, _, bh = self.tree.bbox(row)
            return (i, by) if y < by + bh / 2 else (i + 1, by + bh)
        box = self.tree.bbox(str(len(self.items) - 1))
        if box and y > box[1]:
            return len(self.items), box[1] + box[3]
        return (0 if y < 30 else len(self.items)), None

    def tree_motion(self, e):
        d = self.drag
        if not d or not self.reorderable or not self.items:
            return
        if not d["active"] and abs(e.y - d["y"]) < 6:
            return
        d["active"] = True
        if e.y < 30:
            self.tree.yview_scroll(-1, "units")
        elif e.y > self.tree.winfo_height() - 20:
            self.tree.yview_scroll(1, "units")
        d["slot"], y = self.tree_slot(e.y)
        if y is None:
            self.marker.place_forget()
        else:
            self.marker.place(x=0, y=y - 1, relwidth=1, height=2)
        return "break"

    def tree_release(self, _e):
        d, self.drag = self.drag, None
        self.marker.place_forget()
        if not d:
            return
        if d["active"] and "slot" in d:
            self.move_to(d["slot"])
        elif d["row"]:  # plain click inside a multi-selection: select just that one
            self.tree.selection_set(d["row"])

    # ---- actions

    def select(self, items):
        self.selected = set(items)
        self.tree.selection_set([str(i) for i, it in enumerate(self.items) if it in self.selected])
        self.paint_selection()
        self.on_change()

    def targets(self, only_selected):
        return [it for it in self.items if not only_selected or it in self.selected]

    def open_item(self, i):
        if i is not None:
            try:
                open_path(self.items[i].path, expect_dir=False, allowed_exts=self.exts)
            except Exception as ex:
                messagebox.showerror("Cannot open file", str(ex), parent=self)

    def add_dialog(self):
        if not self.app.working:
            paths = filedialog.askopenfilenames(parent=self, title=f"Add {self.noun}", filetypes=self.filetypes)
            if paths:
                self.add_paths(paths)

    def add_paths(self, paths):
        """Add files (folders are expanded). Returns True if anything was added."""
        if self.app.working:
            return False
        files, skipped = [], []
        for p in map(os.path.abspath, paths):
            if os.path.isdir(p):
                try:
                    entries = os.listdir(p)
                except OSError as ex:
                    skipped.append(f"{os.path.basename(p)}: {ex}")
                    continue
                files += sorted(
                    (os.path.join(p, f) for f in entries
                     if f.lower().endswith(self.exts) and os.path.isfile(os.path.join(p, f))),
                    key=cv.natural_key)
            else:
                files.append(p)
        new = []
        self.app.config(cursor="watch")
        self.app.update_idletasks()
        for f in files:
            if not f.lower().endswith(self.exts):
                skipped.append(f"{os.path.basename(f)}: not a supported file type")
                continue
            try:
                new += self.make_items(f)
            except Exception as ex:
                skipped.append(f"{os.path.basename(f)}: {ex}")
        self.app.config(cursor="")
        if new:
            self.items += new
            self.refresh()
            self.reveal(len(self.items) - 1)
        if skipped:
            more = "\n…" if len(skipped) > 12 else ""
            messagebox.showwarning("Some files were skipped", "\n".join(skipped[:12]) + more, parent=self)
        return bool(new)

    def remove(self):
        idx = [i for i, it in enumerate(self.items) if it in self.selected]
        if not idx:
            return
        self.items = [it for it in self.items if it not in self.selected]
        # select the item that moved into the gap, so Delete can be pressed repeatedly
        self.selected = set(self.items[idx[0]:idx[0] + 1])
        self.refresh()

    def clear(self):
        self.items, self.selected = [], set()
        self.thumbs.clear()
        self.refresh()

    def move(self, d):
        idx = [i for i, it in enumerate(self.items) if it in self.selected]
        if not idx or idx[0] + d < 0 or idx[-1] + d >= len(self.items):
            return
        for i in (idx if d < 0 else reversed(idx)):
            self.items[i], self.items[i + d] = self.items[i + d], self.items[i]
        self.refresh()
        self.reveal(idx[0] + d if d < 0 else idx[-1] + d)

    def move_to(self, slot):
        moving = [it for it in self.items if it in self.selected]
        head = [it for it in self.items[:slot] if it not in self.selected]
        tail = [it for it in self.items[slot:] if it not in self.selected]
        self.items = head + moving + tail
        self.refresh()
        self.reveal(len(head))

    def sort(self):
        self.items.sort(key=lambda it: (cv.natural_key(it.name), it.page or 0))
        self.refresh()


class ImagesTab(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master, padding=10)
        self.app = app
        self.panel = FilePanel(self, app, noun="images", filetypes=IMAGE_TYPES, exts=cv.IMAGE_EXTS,
                               make_items=image_items, reorderable=True, on_change=self.update_ui)
        self.panel.pack(fill="both", expand=True)
        self.mode, self.scope = tk.StringVar(value="combine"), tk.StringVar(value="all")

        opts = ttk.Frame(self)
        opts.pack(fill="x", pady=(10, 0))
        option_row(opts, 0, "Output", self.mode,
                   [("One combined PDF", "combine"), ("One PDF per image", "each")], self.update_ui)
        option_row(opts, 1, "Include", self.scope,
                   [("All images", "all"), ("Selected only", "selected")], self.update_ui)
        self.status = ttk.Label(opts, foreground="gray")
        self.status.grid(row=2, column=0, columnspan=4, sticky="w", pady=(6, 0))
        self.go = ttk.Button(opts, style="Accent.TButton", command=self.convert)
        self.go.grid(row=0, column=4, rowspan=3, sticky="e")
        opts.columnconfigure(3, weight=1)
        self.update_ui()

    def update_ui(self):
        p = self.panel
        self.status["text"] = (f"{plural(len(p.items), 'image')} · {len(p.selected)} selected"
                               "   —   PDF pages follow the list order. Drag to reorder, double-click to open.")
        n = len(p.targets(self.scope.get() == "selected"))
        text = f"Create PDF ({plural(n, 'page')})" if self.mode.get() == "combine" else f"Create {plural(n, 'PDF')}"
        self.go.configure(text=text if n else "Create PDF")
        self.go.state(["!disabled"] if n else ["disabled"])

    def convert(self):
        items = self.panel.targets(self.scope.get() == "selected")
        if not items or self.app.working:
            return
        paths = [it.path for it in items]
        start = os.path.dirname(paths[0])
        if self.mode.get() == "combine":
            name = os.path.splitext(items[0].name)[0] + ".pdf" if len(paths) == 1 else "combined.pdf"
            out = filedialog.asksaveasfilename(parent=self, title="Save PDF as", initialdir=start,
                                               initialfile=name, defaultextension=".pdf",
                                               filetypes=[("PDF", "*.pdf")])
            if out:
                out = os.path.normpath(out)
                self.app.run_task(lambda progress: cv.images_to_pdf(paths, out, progress), out)
        else:
            folder = filedialog.askdirectory(parent=self, title="Choose a folder for the PDFs", initialdir=start)
            if folder:
                folder = os.path.normpath(folder)
                self.app.run_task(lambda progress: cv.images_to_pdfs(paths, folder, progress), folder)


class PdfTab(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master, padding=10)
        self.app = app
        self.panel = FilePanel(self, app, noun="PDFs", filetypes=[("PDF files", "*.pdf")], exts=(".pdf",),
                               make_items=pdf_items, reorderable=False, on_change=self.update_ui)
        self.panel.pack(fill="both", expand=True)
        self.fmt, self.scope = tk.StringVar(value="png"), tk.StringVar(value="all")
        self.res = tk.StringVar(value=next(iter(RESOLUTIONS)))

        opts = ttk.Frame(self)
        opts.pack(fill="x", pady=(10, 0))
        option_row(opts, 0, "Format", self.fmt, [("PNG (lossless)", "png"), ("JPG (smaller)", "jpg")], self.update_ui)
        ttk.Label(opts, text="Quality:").grid(row=1, column=0, sticky="w", pady=2)
        ttk.Combobox(opts, textvariable=self.res, values=list(RESOLUTIONS), state="readonly",
                     width=30).grid(row=1, column=1, columnspan=2, sticky="w")
        option_row(opts, 2, "Include", self.scope,
                   [("All pages", "all"), ("Selected pages", "selected")], self.update_ui)
        self.status = ttk.Label(opts, foreground="gray")
        self.status.grid(row=3, column=0, columnspan=4, sticky="w", pady=(6, 0))
        self.go = ttk.Button(opts, style="Accent.TButton", command=self.convert)
        self.go.grid(row=0, column=4, rowspan=4, sticky="e")
        opts.columnconfigure(3, weight=1)
        self.update_ui()

    def update_ui(self):
        p = self.panel
        docs = len({it.path for it in p.items})
        self.status["text"] = (f"{plural(len(p.items), 'page')} from {plural(docs, 'PDF')} · "
                               f"{len(p.selected)} selected   —   Original quality keeps embedded images untouched.")
        n = len(p.targets(self.scope.get() == "selected"))
        self.go.configure(text=f"Export {plural(n, 'page')} as {self.fmt.get().upper()}" if n else "Export pages")
        self.go.state(["!disabled"] if n else ["disabled"])

    def convert(self):
        items = self.panel.targets(self.scope.get() == "selected")
        if not items or self.app.working:
            return
        folder = filedialog.askdirectory(parent=self, title="Choose a folder for the images",
                                         initialdir=os.path.dirname(items[0].path))
        if folder:
            folder = os.path.normpath(folder)
            pages = [(it.path, it.page) for it in items]
            fmt, dpi = self.fmt.get(), RESOLUTIONS[self.res.get()]
            self.app.run_task(lambda progress: cv.pdf_to_images(pages, folder, fmt, dpi, progress), folder)


class ProgressDialog(tk.Toplevel):
    def __init__(self, master):
        super().__init__(master)
        self.title("Working…")
        self.resizable(False, False)
        self.transient(master)
        self.protocol("WM_DELETE_WINDOW", lambda: None)
        self.label = ttk.Label(self, text="Converting…")
        self.label.pack(padx=24, pady=(18, 8), anchor="w")
        self.bar = ttk.Progressbar(self, length=320)
        self.bar.pack(padx=24, pady=(0, 22))
        self.update_idletasks()
        x = master.winfo_rootx() + (master.winfo_width() - self.winfo_width()) // 2
        y = master.winfo_rooty() + (master.winfo_height() - self.winfo_height()) // 3
        self.geometry(f"+{x}+{y}")
        def _safe_grab():
            try:
                if self.winfo_exists():
                    self.grab_set()
            except tk.TclError:
                pass
        self.after_idle(_safe_grab)

    def set(self, i, n):
        self.bar.configure(maximum=n, value=i)
        self.label.configure(text=f"Converting… {i} of {n}")


class App(BaseTk):
    def __init__(self):
        super().__init__()
        self.title("PDF Converter")
        self.geometry("1000x680")
        self.minsize(760, 500)
        self.working = False
        style = ttk.Style(self)
        if IS_MAC:
            style.configure("Accent.TButton", padding=(18, 10))
        else:
            style.configure("Accent.TButton", font=("Segoe UI", 10, "bold"), padding=(18, 10))
        style.configure("TNotebook.Tab", padding=(14, 6))

        self.nb = ttk.Notebook(self)
        self.nb.pack(fill="both", expand=True, padx=10, pady=10)
        self.images, self.pdfs = ImagesTab(self.nb, self), PdfTab(self.nb, self)
        self.nb.add(self.images, text="Images → PDF")
        self.nb.add(self.pdfs, text="PDF → Images")
        self.bind(f"<{SHORTCUT}-o>", lambda e: self.nametowidget(self.nb.select()).panel.add_dialog())
        if DND_FILES:
            targets = [self]
            for panel in (self.images.panel, self.pdfs.panel):
                targets += [panel.tree, panel.canvas, panel.empty]
            for w in targets:
                w.drop_target_register(DND_FILES)
                w.dnd_bind("<<Drop>>", self.on_drop)

    def on_drop(self, e):
        """Files dropped anywhere go to the right tab: PDFs to 'PDF → Images', the rest to 'Images → PDF'."""
        paths = self.tk.splitlist(e.data)
        dirs = [p for p in paths if os.path.isdir(p)]
        pdfs = [p for p in paths if p.lower().endswith(".pdf") and p not in dirs]
        others = [p for p in paths if p not in dirs and p not in pdfs]
        if (others or dirs) and self.images.panel.add_paths(others + dirs):
            self.nb.select(self.images)
        if (pdfs or dirs) and self.pdfs.panel.add_paths(pdfs + dirs):
            self.nb.select(self.pdfs)
        return e.action

    def run_task(self, fn, target):
        """Run fn(progress) on a worker thread; show a progress dialog if it takes more than a moment."""
        self.working = True
        self.config(cursor="watch")
        state = {"progress": (0, 1), "done": False, "result": None, "error": None,
                 "start": time.monotonic(), "dialog": None}

        def work():
            try:
                state["result"] = fn(lambda i, n: state.update(progress=(i, n)))
            except Exception as ex:
                state["error"] = ex
            state["done"] = True

        threading.Thread(target=work, daemon=True).start()
        self.poll_task(state, target)

    def poll_task(self, state, target):
        if not self.winfo_exists():
            return
        dialog = state["dialog"]
        if not state["done"]:
            if dialog is None and time.monotonic() - state["start"] > 0.3:
                dialog = state["dialog"] = ProgressDialog(self)
            if dialog:
                dialog.set(*state["progress"])
            self.after(60, self.poll_task, state, target)
            return
        if dialog:
            try:
                dialog.grab_release()
                dialog.destroy()
            except tk.TclError:
                pass
        self.config(cursor="")
        self.working = False
        if state["error"]:
            messagebox.showerror("Conversion failed", str(state["error"]), parent=self)
            return
        is_pdf = target.lower().endswith(".pdf")
        what = "the PDF" if is_pdf else "the folder"
        if messagebox.askyesno("Done", f"Saved {plural(len(state['result']), 'file')} to:\n{target}\n\n"
                                       f"Open {what} now?", parent=self):
            try:
                open_path(target, expect_dir=not is_pdf, allowed_exts=(".pdf",) if is_pdf else None)
            except Exception as ex:
                messagebox.showerror("Cannot open output", str(ex), parent=self)


def main():
    App().mainloop()


if __name__ == "__main__":
    main()
