import cmath
import math
import tkinter as tk
from bisect import bisect_left
from itertools import islice
from sys import float_info
from tkinter import ttk


COLORS = (
    "#43d5bc", "#ffd47e", "#87a7ff", "#fb8ea7", "#a7e782", "#e7a2ff", "#69ceff", "#ffad91",
    "#77edac", "#d8beff", "#ffdba9", "#95b9cc", "#ffb5ce", "#d8f480", "#b1a8ff", "#ffc18b",
)
DISPLAY_MODES = ("时域", "X–Y", "FFT", "直方图", "条形图")
BG = "#101f30"
FG = "#c6d8e8"
GRID = "#2b4256"


def frequencies(values, period, limit):
    n = min(len(values), limit)
    if n < 4:
        return []
    length = 1 << (n.bit_length() - 1)
    tail = values[-length:]
    scale = max(map(abs, tail)) or 1.0
    tail = [value / scale for value in tail]
    average = sum(tail) / length
    window = [0.5 - 0.5 * math.cos(math.tau * i / (length - 1)) for i in range(length)]
    data = [complex((value - average) * weight) for value, weight in zip(tail, window)]
    j = 0
    for i in range(1, length):
        bit = length >> 1
        while j & bit:
            j ^= bit
            bit >>= 1
        j ^= bit
        if i < j:
            data[i], data[j] = data[j], data[i]
    span = 2
    while span <= length:
        half = span // 2
        roots = [cmath.rect(1.0, -math.tau * index / span) for index in range(half)]
        for start in range(0, length, span):
            for k, root in enumerate(roots):
                upper, lower = data[start + k], root * data[start + k + half]
                data[start + k], data[start + k + half] = upper + lower, upper - lower
        span *= 2
    gain = sum(window)
    return [(index / (length * period), min(float_info.max,
             abs(value) * (1 if index in (0, length // 2) else 2) / gain * scale))
            for index, value in enumerate(data[:length // 2 + 1])]


def histogram(values, count):
    scale = max(map(abs, values)) or 1
    values = [value / scale for value in values]
    lower, upper = min(values), max(values)
    if lower == upper:
        offset = abs(lower) * 0.05 or 0.5
        lower, upper = lower - offset, upper + offset
    width = (upper - lower) / count
    hits = [0] * count
    for value in values:
        index = min(count - 1, max(0, int((value - lower) / width)))
        hits[index] += 1
    return [(max(-float_info.max, min(float_info.max, (lower + width * (index + 0.5)) * scale)), hits[index])
            for index in range(count)]


def envelope(points, pixels):
    if len(points) <= 2 * pixels:
        return points
    stride = max(1, math.ceil(len(points) / pixels))
    retained = []
    for start in range(0, len(points), stride):
        group = points[start:start + stride]
        low = min(range(len(group)), key=lambda i: group[i][1])
        high = max(range(len(group)), key=lambda i: group[i][1])
        for index in sorted({0, low, high, len(group) - 1}):
            retained.append(group[index])
    return retained


def high_fraction(points, start, end, threshold):
    low, high = sorted((start, end))
    if high <= low:
        return None
    duration = 0.0
    for (x0, y0), (x1, y1) in zip(points, islice(points, 1, None)):
        begin, finish = max(low, x0), min(high, x1)
        if finish <= begin:
            continue
        first, second = y0 >= threshold, y1 >= threshold
        if first and second:
            duration += finish - begin
        elif first != second:
            scale = max(abs(y0), abs(y1), abs(threshold)) or 1.0
            crossing = x0 + (x1 - x0) * (threshold / scale - y0 / scale) / (y1 / scale - y0 / scale)
            duration += max(0, (min(finish, crossing) - begin) if first else (finish - max(begin, crossing)))
    return duration / (high - low)


class ScopeView:
    def __init__(self, parent, changed):
        self.mode = tk.StringVar(value=DISPLAY_MODES[0])
        self.x_channel = tk.StringVar(value="0")
        self.period_ms = tk.StringVar(value="0")
        self.fft_length = tk.StringVar(value="1024")
        self.bins = tk.StringVar(value="24")
        self.threshold = tk.StringVar(value="0")
        self.window = 600
        self.paused = None
        self.position = tk.DoubleVar(value=1000)
        self.x_cursor = []
        self.last_series = []
        self.bounds = None
        self.changed = changed
        self.measurement = tk.StringVar()
        self.toolbar = ttk.Frame(parent)
        self.toolbar.pack(fill="x", pady=(0, 4))
        ttk.Label(self.toolbar, text="实时波形", style="SectionTitle.TLabel").pack(side="left", padx=(0, 12))
        self.option("视图", self.mode, DISPLAY_MODES, 8).pack(side="left", padx=(0, 8))
        self.view_options = ttk.Frame(self.toolbar)
        self.view_options.pack(side="left")
        self.mode_options = (
            (("X–Y",), self.option("X 通道", self.x_channel, tuple(str(i) for i in range(16)), 4, self.view_options)),
            (("时域", "FFT"), self.option("Δt ms（0 自动）", self.period_ms, (), 5, self.view_options)),
            (("FFT",), self.option("FFT 点", self.fft_length, ("64", "128", "256", "512", "1024", "2048", "4096"), 6,
                                    self.view_options)),
            (("直方图",), self.option("分箱", self.bins, ("8", "16", "24", "32", "64", "128"), 4, self.view_options)),
        )
        self.pause_button = ttk.Button(self.toolbar, text="暂停", command=self.toggle_pause)
        self.pause_button.pack(side="right", padx=3)
        ttk.Button(self.toolbar, text="复位", command=self.reset_view).pack(side="right", padx=3)
        timeline = ttk.Frame(parent)
        timeline.pack(fill="x", pady=(0, 4))
        ttk.Label(timeline, text="历史").pack(side="left")
        ttk.Scale(timeline, from_=0, to=1000, variable=self.position, length=130,
                  command=lambda _value: changed()).pack(side="left", padx=6)
        self.threshold_field = self.option("高电平阈值", self.threshold, (), 5, timeline)
        self.measurement_label = ttk.Label(timeline, textvariable=self.measurement, style="Subtle.TLabel")
        self.measurement_label.pack(side="left", fill="x", expand=True)
        self.canvas = tk.Canvas(parent, background=BG, highlightthickness=0, height=96)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda _event: changed())
        self.canvas.bind("<MouseWheel>", self.zoom)
        self.canvas.bind("<Button-1>", self.cursor)
        self.canvas.bind("<Double-Button-1>", self.clear_cursors)
        self.rows = ()
        self.period_ms.trace_add("write", lambda *_: changed())
        self.threshold.trace_add("write", lambda *_: changed())
        self.mode.trace_add("write", self.update_mode)
        self.update_mode()

    def option(self, label, var, values, width, parent=None):
        container = ttk.Frame(parent if parent is not None else self.toolbar)
        ttk.Label(container, text=label, style="Subtle.TLabel").pack(side="left", padx=(0, 5))
        if values:
            widget = ttk.Combobox(container, textvariable=var, values=values, width=width, state="readonly")
            widget.bind("<<ComboboxSelected>>", self.clear_cursors)
        else:
            widget = ttk.Entry(container, textvariable=var, width=width)
        widget.pack(side="left")
        return container

    def update_mode(self, *_):
        mode = self.mode.get()
        for modes, widget in self.mode_options:
            widget.pack_forget()
            if mode in modes:
                widget.pack(side="left", padx=(0, 8))
        self.threshold_field.pack_forget()
        if mode == "时域":
            self.threshold_field.pack(side="left", padx=(0, 8), before=self.measurement_label)
        self.clear_cursors()

    def reset_view(self):
        self.window = 600
        self.paused = None
        self.position.set(1000)
        self.pause_button.configure(text="暂停")
        self.clear_cursors()

    def clear_cursors(self, _event=None):
        self.x_cursor.clear()
        self.changed()

    def toggle_pause(self):
        self.paused = list(self.rows) if self.paused is None else None
        self.pause_button.configure(text="继续" if self.paused is not None else "暂停")
        self.changed()

    def zoom(self, event):
        self.window = min(20000, max(20, int(self.window * (0.8 if event.delta > 0 else 1.25))))
        self.changed()

    def cursor(self, event):
        if self.bounds is None or self.mode.get() not in ("时域", "FFT"):
            return
        left, right, low, high = self.bounds
        if not left <= event.x <= right:
            return
        position = low + (event.x - left) / (right - left) * (high - low)
        series = next(iter(self.last_series), [])
        if not series:
            return
        xs = [point[0] for point in series]
        index = min(len(xs) - 1, bisect_left(xs, position))
        if index > 0 and position - xs[index - 1] < xs[index] - position:
            index -= 1
        if len(self.x_cursor) == 2:
            self.x_cursor.clear()
        self.x_cursor.append(series[index])
        self.changed()

    def selection(self, rows, selected, latest):
        mode = self.mode.get()
        try:
            period = float(self.period_ms.get()) / 1000
            if not 0 < period <= 60:
                period = 0
        except ValueError:
            period = 0
        if mode == "条形图":
            return [[(index + 1.0, latest[index])] if index < len(latest) else [] for index in selected], "通道", True
        if mode == "X–Y":
            x = int(self.x_channel.get())
            return [[(row[x], row[ch]) for _, row in rows if x < len(row) and ch < len(row)]
                    for ch in selected], f"CH{x}", False
        if mode in ("FFT", "直方图"):
            vectors = [[row[ch] for _, row in rows if ch < len(row)] for ch in selected]
            if mode == "直方图":
                return [histogram(vector, int(self.bins.get())) if vector else [] for vector in vectors], "值 / 计数", True
            if period <= 0:
                return [], "FFT 需要填写实际采样间隔 Δt", False
            return [frequencies(vector, period, int(self.fft_length.get())) for vector in vectors], "Hz", False
        x_values = [rows[0][0] + index * period if period else seconds
                    for index, (seconds, _) in enumerate(rows)]
        return [[(x, row[ch]) for x, (_, row) in zip(x_values, rows) if ch < len(row)]
                for ch in selected], "秒（固定 Δt）" if period else "秒（电脑接收）", False

    def draw(self, rows, selected, transform):
        self.rows = rows
        source = self.paused if self.paused is not None else rows
        offset = int(max(0, len(source) - self.window) * (1 - self.position.get() / 1000))
        recent = [(stamp, transform(row)) for stamp, row in islice(reversed(source), offset, offset + self.window)]
        recent.reverse()
        graph = self.canvas
        graph.delete("all")
        self.bounds = None
        self.measurement.set("")
        if not recent:
            width, height = graph.winfo_width(), graph.winfo_height()
            for n in range(1, 10):
                x = width * n / 10
                graph.create_line(x, 0, x, height, fill="#192e42")
            for n in range(1, 5):
                y = height * n / 5
                graph.create_line(0, y, width, y, fill="#192e42")
            graph.create_text(width / 2, height / 2, text="连接设备或开始演示",
                              fill=FG, font=("Microsoft YaHei UI", 12))
            return
        series, axis, bars = self.selection(recent, selected, recent[-1][1])
        self.last_series = [points for points in series if points]
        if not self.last_series:
            graph.create_text(graph.winfo_width() / 2, graph.winfo_height() / 2, text=axis if not series else "没有选中的数据",
                              fill=FG, font=("Microsoft YaHei UI", 12))
            return
        left, top = 62, 12
        right = max(left + 1, graph.winfo_width() - 18)
        bottom = max(top + 1, graph.winfo_height() - 28)
        x_low = min(min(x for x, _ in points) for points in self.last_series)
        x_high = max(max(x for x, _ in points) for points in self.last_series)
        y_low = min(min(y for _, y in points) for points in self.last_series)
        y_high = max(max(y for _, y in points) for points in self.last_series)
        if bars:
            y_low, y_high = min(y_low, 0), max(y_high, 0)
            x_low, x_high = x_low - 0.5, x_high + 0.5
        x_scale = max(abs(x_low), abs(x_high)) or 1.0
        y_scale = max(abs(y_low), abs(y_high)) or 1.0
        x_min, x_max = x_low / x_scale, x_high / x_scale
        y_min, y_max = y_low / y_scale, y_high / y_scale
        if x_min == x_max:
            x_min, x_max = x_min - 0.5, x_max + 0.5
        if y_min == y_max:
            y_min, y_max = y_min - 0.5, y_max + 0.5

        def xpos(x):
            return left + (x / x_scale - x_min) / (x_max - x_min) * (right - left)

        def ypos(y):
            return bottom - (y / y_scale - y_min) / (y_max - y_min) * (bottom - top)

        self.bounds = left, right, x_min * x_scale, x_max * x_scale
        for gridline in range(5):
            fraction = gridline / 4
            y = bottom - fraction * (bottom - top)
            x = left + fraction * (right - left)
            graph.create_line(left, y, right, y, fill=GRID)
            graph.create_line(x, top, x, bottom, fill=GRID)
            graph.create_text(left - 7, y, anchor="e", text=f"{(y_min + fraction * (y_max - y_min)) * y_scale:.4g}", fill=FG)
            graph.create_text(x, bottom + 3, anchor="n", text=f"{(x_min + fraction * (x_max - x_min)) * x_scale:.4g}", fill=FG)
        for ch, points in zip(selected, series):
            color = COLORS[ch % len(COLORS)]
            if bars:
                half = max(1, min(15, (right - left) / max(len(points), len(series)) / 2.5))
                for x, y in points:
                    at = xpos(x)
                    graph.create_rectangle(at - half, ypos(0), at + half, ypos(y), fill=color, outline="")
            else:
                # Preserve peaks when more samples are visible than there are screen pixels.
                plot = envelope(points, right - left)
                positions = [coord for x, y in plot for coord in (xpos(x), ypos(y))]
                if len(positions) >= 4:
                    graph.create_line(*positions, fill=color, width=2, tags="trace")
                elif positions:
                    x, y = positions
                    graph.create_oval(x - 2, y - 2, x + 2, y + 2, fill=color, outline="", tags="trace")
        for x, y in self.x_cursor:
            if x_low <= x <= x_high:
                graph.create_line(xpos(x), top, xpos(x), bottom, fill="#e8edf3", dash=(3, 3), tags="cursor")
                graph.create_oval(xpos(x) - 3, ypos(y) - 3, xpos(x) + 3, ypos(y) + 3, outline="#e8edf3")
        info = f"{axis} · {len(recent):,} 点"
        if self.x_cursor:
            x, y = self.x_cursor[0]
            info += f"    A ({x:.6g}, {y:.6g})"
            if len(self.x_cursor) == 2:
                bx, by = self.x_cursor[1]
                info += f"    B ({bx:.6g}, {by:.6g})    ΔX {bx - x:.6g}    ΔY {by - y:.6g}"
                if self.mode.get() == "时域" and x != bx:
                    try:
                        cutoff = float(self.threshold.get())
                        if math.isfinite(cutoff):
                            duty = high_fraction(self.last_series[0], x, bx, cutoff)
                            if duty is not None:
                                info += f"    占空比 {duty:.1%}"
                    except ValueError:
                        pass
        self.measurement.set(info)
