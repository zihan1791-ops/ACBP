"""Silver surfaces and cobalt folds for the analysis tools."""

import ctypes
from ctypes import wintypes
from io import BytesIO
import tkinter as tk
from tkinter import ttk

import pygame

from .app_icon import icon

PAPER = "#f3f5fb"
WHITE = "#ffffff"
INK = "#1b2743"
MUTED = "#556580"
LINE = "#ccd6e9"
BLUE = "#3458b9"
NAVY = "#182541"
FONT = "Microsoft YaHei UI"
MONO = "Consolas"


def pixel_scale(window):
    """Map 96-DPI layout pixels to Tk pixels. Point-sized fonts already scale."""
    factor = window.winfo_fpixels("1i") / 96
    return lambda value: round(value * factor)


def fit_window(window, preferred, minimum):
    px = pixel_scale(window)
    width, height = window.winfo_screenwidth(), window.winfo_screenheight()
    if window.tk.call("tk", "windowingsystem") == "win32":
        work = wintypes.RECT()
        if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(work), 0):
            width, height = work.right - work.left, work.bottom - work.top
    # Leave space for the native window frame, title bar and desktop margins.
    width = max(1, width - px(32))
    height = max(1, height - px(64))
    window.minsize(min(width, px(minimum[0])), min(height, px(minimum[1])))
    window.geometry(f"{min(width, px(preferred[0]))}x{min(height, px(preferred[1]))}")


def _photo(window, size):
    data = BytesIO()
    pygame.image.save(icon(size), data, "icon.png")
    return tk.PhotoImage(master=window, data=data.getvalue())


def install(window):
    px = pixel_scale(window)
    window.iconphoto(True, _photo(window, px(32)), _photo(window, px(16)))
    style = ttk.Style(window)
    style.theme_use("clam")
    style.configure(".", font=(FONT, 10), background=PAPER, foreground=INK,
                    bordercolor=LINE, lightcolor=PAPER, darkcolor=PAPER,
                    troughcolor="#dce3ef", focuscolor=BLUE)
    style.configure("TButton", background=WHITE, padding=(px(10), px(5)), borderwidth=1)
    style.map("TButton", background=[("pressed", "#d6e1fd"), ("active", "#e6ecfc")])
    style.configure("Primary.TButton", background=BLUE, foreground=WHITE, bordercolor=BLUE)
    style.map("Primary.TButton", background=[("active", "#26479f")], foreground=[("active", WHITE)])
    style.configure("TCombobox", arrowsize=px(13), padding=px(4))
    style.map("TCombobox", fieldbackground=[("readonly", WHITE)], foreground=[("readonly", INK)])
    style.configure("Treeview", background=WHITE, fieldbackground=WHITE,
                    foreground=INK, rowheight=px(29), borderwidth=0)
    style.map("Treeview", background=[("selected", "#dce6ff")], foreground=[("selected", "#183785")])
    style.configure("Treeview.Heading", font=(FONT, 10, "bold"), padding=(px(7), px(6)),
                    background="#e5ebf7", foreground=INK, relief="flat")
    style.configure("Section.TLabel", font=(FONT, 12, "bold"))
    style.configure("Muted.TLabel", foreground=MUTED)
    style.configure("TScrollbar", background="#c3cfe4", arrowsize=px(12), gripcount=0)
    window.configure(bg=PAPER)


def masthead(parent, title):
    px = pixel_scale(parent)
    canvas = tk.Canvas(parent, height=px(66), bg=NAVY, highlightthickness=0)
    canvas.logo = _photo(canvas, px(36))
    canvas.pack(fill="x")

    def paint(event):
        factor = event.height / 66
        w = event.width / factor
        canvas.delete("all")
        canvas.create_polygon(w-246,66,w-165,0,w-82,0,w-156,66,fill="#233965",outline="")
        canvas.create_polygon(w-165,0,w-82,0,w-156,66,fill="#304984",outline="")
        canvas.create_arc(w-177,-62,w+66,98,start=184,extent=133,style="arc",outline="#7284ae")
        canvas.create_text(64,33,text=title,anchor="w",fill="#f5f7ff",font=(FONT,18,"bold"))
        canvas.create_image(34, 33, image=canvas.logo)
        canvas.create_oval(w-55,32,w-51,36,fill="#dce9ff",outline="")
        canvas.scale("all", 0, 0, factor, factor)
    canvas.bind("<Configure>", paint)
