import tkinter as tk
from tkinter import ttk


FONT = "Microsoft YaHei UI"
MONO = "Consolas"
BACKGROUND = "#e9eff5"
PAPER = "#ffffff"
INK = "#162e42"
MUTED = "#4c657a"
LINE = "#c9d7e3"
NAVY = "#112538"
NIGHT = "#101f30"
ACCENT = "#006d66"


def install_style(root):
    root.configure(background=BACKGROUND)
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", font=(FONT, 10), background=PAPER, foreground=INK, bordercolor=LINE,
                    lightcolor=LINE, darkcolor=LINE, focuscolor=ACCENT)
    style.configure("TFrame", background=PAPER)
    style.configure("Workbench.TFrame", background=BACKGROUND)
    style.configure("Masthead.TFrame", background=NAVY)
    style.configure("Instrument.TFrame", background=NIGHT)
    style.configure("Brand.TLabel", background=NAVY, foreground=PAPER, font=(FONT, 19, "bold"))
    style.configure("PageTitle.TLabel", background=BACKGROUND, font=(FONT, 22, "bold"))
    style.configure("PageHint.TLabel", background=BACKGROUND, foreground=MUTED)
    style.configure("SectionTitle.TLabel", font=(FONT, 12, "bold"))
    style.configure("Subtle.TLabel", foreground=MUTED)
    style.configure("Data.TLabel", foreground=MUTED, font=(MONO, 11))
    style.configure("Instrument.TLabel", background=NIGHT, foreground="#d4e3ef")
    style.configure("InstrumentTitle.TLabel", background=NIGHT, foreground=PAPER, font=(FONT, 13, "bold"))
    style.configure("InstrumentValue.TLabel", background=NIGHT, foreground="#a9eee2", font=(FONT, 12, "bold"))
    style.configure("InstrumentData.TLabel", background=NIGHT, foreground="#d4e3ef", font=(MONO, 13))
    style.configure("TButton", background="#f5f8fb", padding=(9, 5), relief="flat", width=0)
    style.map("TButton", background=[("disabled", "#edf2f6"), ("pressed", "#d5e4ed"), ("active", "#e5eff7")],
              foreground=[("disabled", "#667e91")], bordercolor=[("focus", ACCENT)])
    style.configure("Primary.TButton", background=ACCENT, foreground=PAPER, padding=(16, 8),
                    bordercolor=ACCENT, lightcolor=ACCENT, darkcolor=ACCENT, font=(FONT, 10, "bold"))
    style.map("Primary.TButton",
              background=[("disabled", "#dde7ed"), ("pressed", "#075650"), ("active", "#075f59")],
              foreground=[("disabled", "#516b7d")],
              bordercolor=[("disabled", "#cbd9e2"), ("focus", "#153f4f")],
              lightcolor=[("disabled", "#cbd9e2")], darkcolor=[("disabled", "#cbd9e2")])
    style.configure("Navigation.TButton", padding=(20, 13), background="#233d52", foreground="#e0ecf2",
                    font=(FONT, 12, "bold"), bordercolor="#36536a", lightcolor="#36536a", darkcolor="#36536a",
                    focuscolor="#95e6d9")
    style.map("Navigation.TButton",
              background=[("selected", "#c9f0e8"), ("pressed", "#40637a"), ("active", "#31536b")],
              foreground=[("selected", "#073b39")],
              bordercolor=[("focus", "#91e3d1"), ("selected", "#c9f0e8")],
              lightcolor=[("selected", "#c9f0e8")], darkcolor=[("selected", "#c9f0e8")])
    style.configure("TEntry", padding=(7, 6), fieldbackground=PAPER, insertcolor=INK)
    style.configure("TCombobox", padding=(7, 6), fieldbackground=PAPER, background="#f4f8fb",
                    arrowcolor=INK, arrowsize=13)
    style.map("TCombobox", fieldbackground=[("disabled", "#eef2f6"), ("readonly", PAPER)],
              foreground=[("disabled", "#657a8a")], bordercolor=[("focus", ACCENT)])
    style.map("TEntry", fieldbackground=[("disabled", "#eef2f6")], bordercolor=[("focus", ACCENT)])
    style.configure("TCheckbutton", padding=(2, 3), indicatorcolor=PAPER)
    style.map("TCheckbutton", background=[("active", "#eaf5f4")],
              indicatorcolor=[("selected", "#77cbb7")])
    for direction in ("Vertical", "Horizontal"):
        style.configure(f"{direction}.TScrollbar", troughcolor="#e5edf3", background="#a9bdcd", arrowsize=10)
    style.configure("Horizontal.TScale", troughcolor="#e2ecf3", background="#89c2b9", sliderlength=13)
    style.configure("Program.Horizontal.TProgressbar", thickness=10, troughcolor="#2c4356",
                    background="#6fd8be", bordercolor="#2c4356", lightcolor="#6fd8be", darkcolor="#6fd8be")


def page_heading(parent, title, hint=None):
    heading = ttk.Frame(parent, style="Workbench.TFrame")
    heading.pack(fill="x", pady=(0, 12))
    ttk.Label(heading, text=title, style="PageTitle.TLabel").pack(side="left")
    if hint:
        ttk.Label(heading, text=hint, style="PageHint.TLabel", wraplength=500).pack(side="left", padx=(14, 0))
    return heading


def programmer_layout(parent, title, hint, chip, status, progress):
    page_heading(parent, title, hint)
    workspace = ttk.Frame(parent, style="Workbench.TFrame")
    workspace.pack(fill="x")
    workspace.columnconfigure(0, weight=1)
    workspace.columnconfigure(1, weight=0, minsize=270)

    form = ttk.Frame(workspace, padding=(22, 18))
    form.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
    form.columnconfigure(1, weight=1)
    ttk.Label(form, text="连接与固件", style="SectionTitle.TLabel").grid(row=0, columnspan=3, sticky="w", pady=(0, 13))

    panel = ttk.Frame(workspace, padding=(18, 18), style="Instrument.TFrame")
    panel.grid(row=0, column=1, sticky="nsew")
    ttk.Label(panel, text="烧录状态", style="InstrumentTitle.TLabel").pack(anchor="w", pady=(0, 16))
    ttk.Label(panel, textvariable=chip, style="InstrumentValue.TLabel", wraplength=234, justify="left").pack(anchor="w")
    ttk.Label(panel, textvariable=status, style="Instrument.TLabel", wraplength=234, justify="left").pack(
        fill="x", anchor="w", pady=(9, 18))
    indicator = ttk.Frame(panel, style="Instrument.TFrame")
    indicator.pack(side="bottom", fill="x")
    percent = ttk.Label(indicator, text="0%", style="InstrumentData.TLabel")
    percent.pack(anchor="e", pady=(0, 6))
    progress.trace_add("write", lambda *_: percent.configure(text=f"{progress.get()}%"))
    ttk.Progressbar(indicator, maximum=100, variable=progress, style="Program.Horizontal.TProgressbar").pack(fill="x")
    return form
