"""Silver surfaces, cobalt folds and a small orbital mark for the analysis tools."""

import tkinter as tk
from tkinter import ttk

PAPER = "#f3f5fb"
WHITE = "#ffffff"
INK = "#1b2743"
MUTED = "#556580"
LINE = "#ccd6e9"
BLUE = "#3458b9"
NAVY = "#182541"
FONT = "Microsoft YaHei UI"
MONO = "Consolas"


def install(window):
    style = ttk.Style(window)
    style.theme_use("clam")
    style.configure(".", font=(FONT, 10), background=PAPER, foreground=INK,
                    bordercolor=LINE, lightcolor=PAPER, darkcolor=PAPER,
                    troughcolor="#dce3ef", focuscolor=BLUE)
    style.configure("TButton", background=WHITE, padding=(10, 5), borderwidth=1)
    style.map("TButton", background=[("pressed", "#d6e1fd"), ("active", "#e6ecfc")])
    style.configure("Primary.TButton", background=BLUE, foreground=WHITE, bordercolor=BLUE)
    style.map("Primary.TButton", background=[("active", "#26479f")], foreground=[("active", WHITE)])
    style.configure("TCombobox", arrowsize=13, padding=4)
    style.map("TCombobox", fieldbackground=[("readonly", WHITE)], foreground=[("readonly", INK)])
    style.configure("Treeview", background=WHITE, fieldbackground=WHITE,
                    foreground=INK, rowheight=29, borderwidth=0)
    style.map("Treeview", background=[("selected", "#dce6ff")], foreground=[("selected", "#183785")])
    style.configure("Treeview.Heading", font=(FONT, 10, "bold"), padding=(7, 6),
                    background="#e5ebf7", foreground=INK, relief="flat")
    style.configure("Section.TLabel", font=(FONT, 12, "bold"))
    style.configure("Muted.TLabel", foreground=MUTED)
    style.configure("TScrollbar", background="#c3cfe4", arrowsize=12, gripcount=0)
    window.configure(bg=PAPER)


def masthead(parent, title):
    canvas = tk.Canvas(parent, height=66, bg=NAVY, highlightthickness=0)
    canvas.pack(fill="x")

    def paint(event):
        w = event.width
        canvas.delete("all")
        canvas.create_polygon(w-246,66,w-165,0,w-82,0,w-156,66,fill="#233965",outline="")
        canvas.create_polygon(w-165,0,w-82,0,w-156,66,fill="#304984",outline="")
        canvas.create_arc(w-177,-62,w+66,98,start=184,extent=133,style="arc",outline="#7284ae")
        canvas.create_text(64,33,text=title,anchor="w",fill="#f5f7ff",font=(FONT,18,"bold"))
        x, y = 34, 33
        canvas.create_polygon(x,y-14,x+3,y-3,x+12,y,x+3,y+3,x,y+14,x-3,y+3,x-12,y,x-3,y-3,
                              fill="#d6e6ff",outline="")
        canvas.create_oval(w-55,32,w-51,36,fill="#dce9ff",outline="")
    canvas.bind("<Configure>", paint)
