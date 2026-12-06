import io
import json
import math
import struct
import tkinter as tk
from dataclasses import asdict, dataclass
from pathlib import Path
from time import monotonic
from tkinter import filedialog, messagebox, ttk


KINDS = ("数值", "状态灯", "按钮", "滑条", "图像", "欧拉角 °", "欧拉角 rad", "四元数")
POSE_MODES = KINDS[5:]
DEFAULT_CUBE = [(-1, -1, -1), (1, -1, -1), (1, 1, -1), (-1, 1, -1),
                (-1, -1, 1), (1, -1, 1), (1, 1, 1), (-1, 1, 1)]
DEFAULT_FACES = [(0, 1, 2, 3), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
POSE_COLORS = ("#149e95", "#2c6bac", "#638ade", "#20718d", "#3fba8e", "#7863a8")


@dataclass(frozen=True)
class Card:
    kind: str
    name: str
    channels: tuple
    command: str = ""
    hex: bool = False
    minimum: float = 0
    maximum: float = 100
    model: str = ""


def card_from(data):
    channels = tuple(int(value) for value in data.get("channels", ()))
    card = Card(data["kind"], str(data["name"])[:64], channels, str(data.get("command", ""))[:4096],
                bool(data.get("hex", False)), float(data.get("minimum", 0)), float(data.get("maximum", 100)),
                str(data.get("model", "")))
    counts = {"数值": 1, "状态灯": 1, "图像": 1, "欧拉角 °": 3, "欧拉角 rad": 3, "四元数": 4}
    if card.kind not in KINDS or len(channels) != counts.get(card.kind, 0) or any(not 0 <= i < 16 for i in channels):
        raise ValueError("检查控件类型与通道数。数值、灯、图像填 1 路，欧拉角填 3 路，四元数填 4 路。")
    if card.kind == "滑条" and (not all(map(math.isfinite, (card.minimum, card.maximum)))
                               or not 0 < card.maximum - card.minimum <= 1e9):
        raise ValueError("滑条最大值必须大于最小值，范围最多十亿")
    return card


def card_command(card, value):
    if card.hex:
        replacement = struct.pack("<f", value).hex(" ")
        return bytes.fromhex(card.command.replace("%%", replacement))
    return card.command.replace("%%", format(value, ".6g")).replace(r"\r", "\r").replace(r"\n", "\n").encode()


def decode_image(frame):
    from PIL import Image

    if 25 <= frame.format <= 33:
        with Image.open(io.BytesIO(frame.data)) as source:
            if source.width * source.height > 8_388_608:
                raise ValueError("图像分辨率过大")
            return source.convert("RGBA")
    raw_modes = {
        1: ("1", "1", 1), 2: ("1", "1;R", 1), 3: ("L", "L", 8),
        4: ("RGB", "BGRX", 32), 5: ("RGBA", "BGRA", 32),
        6: ("RGBA", "BGRa", 32), 7: ("RGB", "BGR;16", 16),
        11: ("RGB", "BGR;15", 16), 13: ("RGB", "RGB", 24),
        16: ("RGB", "RGBX", 32), 17: ("RGBA", "RGBA", 32),
        18: ("RGBA", "RGBa", 32), 23: ("L", "L", 8), 24: ("L", "L", 8),
    }
    if frame.format not in raw_modes:
        raise ValueError(f"暂不支持 Qt 像素格式 {frame.format}")
    width, height = frame.width, frame.height
    if width < 1 or height < 1 or width * height > 8_388_608:
        raise ValueError("图像宽高超出范围")
    mode, raw, bits = raw_modes[frame.format]
    minimum = (width * bits + 7) // 8
    stride, remainder = divmod(len(frame.data), height)
    if remainder or not minimum <= stride <= minimum + 3:
        raise ValueError("图像长度与尺寸或像素格式不符")
    return Image.frombytes(mode, (width, height), frame.data, "raw", raw, stride, 1)


def model_mesh(path):
    if not path:
        return DEFAULT_CUBE, DEFAULT_FACES
    model = Path(path)
    if model.stat().st_size > 4 * 1024 * 1024:
        raise ValueError("模型文件最多 4 MiB")
    data = model.read_bytes()
    points = []
    faces = []
    if model.suffix.lower() == ".obj":
        for line in data.decode("utf-8-sig", errors="replace").splitlines():
            columns = line.partition("#")[0].split()
            if columns[:1] == ["v"] and len(columns) >= 4:
                points.append(tuple(map(float, columns[1:4])))
            if columns[:1] == ["f"] and 4 <= len(columns) <= 65:
                indices = tuple(int(item.split("/")[0]) for item in columns[1:])
                indices = tuple(i - 1 if i > 0 else len(points) + i if i < 0 else -1 for i in indices)
                faces.append(indices)
    elif model.suffix.lower() == ".stl":
        triangles = struct.unpack_from("<I", data, 80)[0] if len(data) >= 84 else 0
        if triangles and len(data) == 84 + 50 * triangles:
            if triangles > 3500:
                raise ValueError("实时视图最多 3500 面")
            for offset in range(84, len(data), 50):
                values = struct.unpack_from("<9f", data, offset + 12)
                points.extend((values[0:3], values[3:6], values[6:9]))
        else:
            for line in data.decode("ascii", errors="strict").splitlines():
                columns = line.split()
                if columns[:1] == ["vertex"] and len(columns) == 4:
                    points.append(tuple(map(float, columns[1:])))
        if len(points) % 3:
            raise ValueError("STL 顶点数量无效")
        faces = [(i, i + 1, i + 2) for i in range(0, len(points), 3)]
    else:
        raise ValueError("请选择 OBJ 或 STL 模型")
    if (not points or not faces or len(faces) > 3500 or len(points) > 12000 or
            any(not all(math.isfinite(n) and abs(n) < 1e12 for n in point) for point in points) or
            any(not all(0 <= index < len(points) for index in face) for face in faces)):
        raise ValueError("模型为空、索引无效或超出实时预览限制")
    dimensions = list(zip(*points))
    center = tuple((max(axis) + min(axis)) * 0.5 for axis in dimensions)
    extent = max(max(axis) - min(axis) for axis in dimensions) * 0.5 or 1
    return [tuple((n - midpoint) / extent for n, midpoint in zip(point, center)) for point in points], faces


def rotate(point, radians):
    x, y, z = point
    a, b, c = radians
    y, z = y * math.cos(a) - z * math.sin(a), y * math.sin(a) + z * math.cos(a)
    x, z = x * math.cos(b) + z * math.sin(b), -x * math.sin(b) + z * math.cos(b)
    return x * math.cos(c) - y * math.sin(c), x * math.sin(c) + y * math.cos(c), z


def quaternion_rotate(point, values):
    qx, qy, qz, w = values
    magnitude = math.hypot(qx, qy, qz, w)
    if magnitude == 0:
        return point
    qx, qy, qz, w = (q / magnitude for q in values)
    x, y, z = point
    tx, ty, tz = 2 * (qy * z - qz * y), 2 * (qz * x - qx * z), 2 * (qx * y - qy * x)
    return x + w * tx + qy * tz - qz * ty, y + w * ty + qz * tx - qx * tz, z + w * tz + qx * ty - qy * tx


class Dashboard:
    def __init__(self, app, work):
        self.app = app
        self.work = work
        self.window = None
        self.specs = []
        self.views = []

    def open(self):
        if self.window and self.window.winfo_exists():
            self.window.lift()
            return
        self.window = tk.Toplevel(self.app.root)
        self.window.title("遥测台 · 调参面板")
        self.window.geometry("900x590")
        shell = ttk.Frame(self.window, padding=12)
        shell.pack(fill="both", expand=True)
        toolbar = ttk.Frame(shell)
        toolbar.pack(fill="x", pady=(0, 7))
        for name, cmd in (("添加控件", self.edit), ("打开布局", self.load), ("保存布局", self.save)):
            ttk.Button(toolbar, text=name, command=cmd).pack(side="left", padx=(0, 4))
        self.canvas = tk.Canvas(shell, background="#eaf0f4", highlightthickness=0)
        bar = ttk.Scrollbar(shell, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.canvas.pack(fill="both", expand=True)
        self.body = ttk.Frame(self.canvas, padding=4)
        item = self.canvas.create_window((0, 0), window=self.body, anchor="nw")
        self.canvas.bind("<Configure>", lambda event: self.canvas.itemconfigure(item, width=event.width))
        self.body.bind("<Configure>", lambda _event: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        for col in range(3):
            self.body.columnconfigure(col, weight=1, uniform="cards")
        self.rebuild()

    def rebuild(self):
        for child in self.body.winfo_children():
            child.destroy()
        self.views = []
        for index, spec in enumerate(self.specs):
            card = ttk.Frame(self.body, padding=9, relief="groove")
            card.grid(row=index // 3, column=index % 3, sticky="nsew", padx=4, pady=4)
            title = ttk.Label(card, text=spec.name, cursor="fleur", font=("Microsoft YaHei UI", 10, "bold"))
            title.pack(side="top", fill="x", pady=(0, 5))
            title.bind("<ButtonRelease-1>", lambda event, i=index: self.reorder(event, i))
            menu = tk.Menu(title, tearoff=False)
            menu.add_command(label="编辑", command=lambda i=index: self.edit(i))
            menu.add_command(label="移除", command=lambda i=index: self.remove(i))
            if spec.kind == "图像":
                menu.add_command(label="保存当前图片", command=lambda channel=spec.channels[0]: self.save_image(channel))
            title.bind("<Button-3>", lambda event, m=menu: m.tk_popup(event.x_root, event.y_root))
            state = {"frame": card, "last": None}
            self.views.append(state)
            if spec.kind == "按钮":
                ttk.Button(card, text=spec.name, command=lambda item=spec: self.send(item, 1)).pack(fill="x", pady=14)
            elif spec.kind == "滑条":
                value = tk.DoubleVar(value=spec.minimum)
                state["value"] = value
                scale = ttk.Scale(card, from_=spec.minimum, to=spec.maximum, variable=value)
                scale.pack(fill="x", pady=6)
                control = ttk.Frame(card)
                control.pack(fill="x")
                ttk.Entry(control, textvariable=value, width=10).pack(side="left")
                ttk.Button(control, text="下发", command=lambda item=spec, var=value: self.send_slider(item, var)).pack(side="right")
            elif spec.kind == "数值":
                state["label"] = ttk.Label(card, text="—", font=("Consolas", 20))
                state["label"].pack(pady=10)
            elif spec.kind == "图像":
                state["label"] = ttk.Label(card, text="等待图像")
                state["label"].pack(fill="x")
            else:
                drawing = tk.Canvas(card, width=190, height=130 if spec.kind in POSE_MODES else 60,
                                    background="#14212e", highlightthickness=0)
                state["canvas"] = drawing
                drawing.pack(fill="both", expand=True)
                if spec.kind in POSE_MODES:
                    state["camera"] = [-0.3, 0.5, 1.0]
                    state["drag"] = None
                    try:
                        state["mesh"] = model_mesh(spec.model)
                    except (OSError, ValueError) as error:
                        state["mesh"] = DEFAULT_CUBE, DEFAULT_FACES
                        ttk.Label(card, text=f"模型加载失败：{error}", wraplength=220).pack()
                    drawing.bind("<ButtonPress-1>", lambda event, s=state: s.update(drag=(event.x, event.y)))
                    drawing.bind("<B1-Motion>", lambda event, s=state: self.move_camera(event, s))
                    drawing.bind("<MouseWheel>", lambda event, s=state: self.zoom_camera(event, s))
                drawing.bind("<Configure>", lambda _event, s=state: s.update(last=None))
        self.update(self.app.latest, self.app.images)

    def reorder(self, event, first):
        for position, view in enumerate(self.views):
            card = view["frame"]
            x, y = card.winfo_rootx(), card.winfo_rooty()
            if position != first and x <= event.x_root < x + card.winfo_width() and y <= event.y_root < y + card.winfo_height():
                self.specs.insert(position, self.specs.pop(first))
                self.rebuild()
                break

    def remove(self, index):
        del self.specs[index]
        self.rebuild()

    def edit(self, index=None):
        if index is None and len(self.specs) >= 36:
            return
        old = self.specs[index] if index is not None else Card("数值", "CH0", (0,), r"kp:%%\n")
        dialog = tk.Toplevel(self.window)
        dialog.title("编辑控件")
        dialog.transient(self.window)
        body = ttk.Frame(dialog, padding=12)
        body.pack(fill="both", expand=True)
        kind, title, channels = (tk.StringVar(value=old.kind), tk.StringVar(value=old.name),
                                 tk.StringVar(value=",".join(map(str, old.channels))))
        command = tk.StringVar(value=old.command)
        minimum, maximum = tk.StringVar(value=str(old.minimum)), tk.StringVar(value=str(old.maximum))
        hexadecimal, model = tk.BooleanVar(value=old.hex), tk.StringVar(value=old.model)
        options = (("类型", kind, KINDS), ("名称", title, ()), ("通道号，逗号分隔", channels, ()),
                   ("按钮/滑条命令（%%=值）", command, ()), ("滑条最小值", minimum, ()),
                   ("滑条最大值", maximum, ()), ("姿态模型路径", model, ()))
        for row, (label, var, choices) in enumerate(options):
            ttk.Label(body, text=label).grid(row=row, column=0, sticky="w", padx=(0, 8))
            field = (ttk.Combobox(body, textvariable=var, values=choices, state="readonly", width=27)
                     if choices else ttk.Entry(body, textvariable=var, width=30))
            field.grid(row=row, column=1, sticky="ew", pady=3)

        def pick():
            path = filedialog.askopenfilename(parent=dialog, filetypes=[("模型", "*.obj *.stl")])
            if path:
                model.set(path)

        def apply():
            try:
                selected = kind.get()
                feeds = [] if selected in ("按钮", "滑条") else [int(item.strip()) for item in channels.get().split(",")]
                spec = card_from(dict(kind=selected, name=title.get() or selected, channels=feeds, hex=hexadecimal.get(),
                                      command=command.get(), minimum=minimum.get(), maximum=maximum.get(), model=model.get()))
                if selected in ("按钮", "滑条"):
                    card_command(spec, spec.minimum if selected == "滑条" else 1)
                if spec.kind in POSE_MODES and spec.model:
                    model_mesh(spec.model)
                if index is None:
                    self.specs.append(spec)
                else:
                    self.specs[index] = spec
                dialog.destroy()
                self.rebuild()
            except (OSError, ValueError, OverflowError) as error:
                messagebox.showerror("控件配置", str(error), parent=dialog)

        ttk.Button(body, text="选择", command=pick).grid(row=6, column=2)
        ttk.Checkbutton(body, text="HEX 模板（%% 为小端 float32）", variable=hexadecimal).grid(row=7, columnspan=2, sticky="w")
        ttk.Button(body, text="应用", command=apply).grid(row=8, column=1, sticky="e", pady=4)

    def send_slider(self, spec, value):
        try:
            number = float(value.get())
            if not spec.minimum <= number <= spec.maximum:
                raise ValueError("滑条值超出配置范围")
            self.send(spec, number)
        except (ValueError, tk.TclError) as error:
            messagebox.showerror("调参控件", str(error), parent=self.window)

    def send(self, spec, value):
        try:
            self.app.send_payload(card_command(spec, value))
        except (ValueError, OverflowError) as error:
            messagebox.showerror("调参控件", str(error), parent=self.window)

    def move_camera(self, event, state):
        if state["drag"] is not None:
            x, y = state["drag"]
            state["camera"][0] += (event.y - y) / 130
            state["camera"][1] += (event.x - x) / 130
        state.update(drag=(event.x, event.y), last=None)

    def zoom_camera(self, event, state):
        state["camera"][2] = max(0.35, min(4, state["camera"][2] * (1.1 if event.delta > 0 else 0.9)))
        state["last"] = None

    def draw_pose(self, state, spec, values):
        drawing = state["canvas"]
        drawing.delete("all")
        if values is None:
            drawing.create_text(drawing.winfo_width() / 2, drawing.winfo_height() / 2, text="等待姿态数据", fill="#c5d9e1")
            return
        pitch, yaw, zoom = state["camera"]
        points, faces = state["mesh"]
        angles = tuple(map(math.radians, values)) if spec.kind == "欧拉角 °" else values
        rotated = [quaternion_rotate(point, values) if spec.kind == "四元数" else rotate(point, angles) for point in points]
        positions = [rotate(point, (pitch, yaw, 0)) for point in rotated]
        width, height = drawing.winfo_width(), drawing.winfo_height()
        scale = min(width, height) * zoom * .29
        depth = sorted(enumerate(faces), key=lambda item: sum(positions[i][2] for i in item[1]) / len(item[1]))
        for idx, face in depth:
            drawing.create_polygon(*(axis for i in face for axis in (width / 2 + positions[i][0] * scale,
                                    height / 2 - positions[i][1] * scale)),
                                   fill=POSE_COLORS[idx % len(POSE_COLORS)], outline="#172a43")

    def update(self, values, images):
        if not self.window or not self.window.winfo_exists():
            return
        for spec, state in zip(self.specs, self.views):
            if spec.kind in ("按钮", "滑条"):
                continue
            if spec.kind == "图像":
                frame = images.get(spec.channels[0])
                if frame is not state["last"]:
                    state["last"] = frame
                    self.refresh_picture(state, frame)
                continue
            sample = tuple(values[i] for i in spec.channels) if all(i < len(values) for i in spec.channels) else None
            display = (sample,) if sample is None else sample
            if state["last"] == display:
                continue
            if spec.kind in POSE_MODES:
                now = monotonic()
                if state["last"] is not None and now < state.get("draw_after", 0):
                    continue
                state["draw_after"] = now + 0.08
            state["last"] = display
            if spec.kind == "数值":
                state["label"].configure(text=f"{sample[0]:.6g}" if sample else "—")
            elif spec.kind == "状态灯":
                drawing = state["canvas"]
                drawing.delete("all")
                color = "#697986" if sample is None else "#24b991" if sample[0] else "#d06d63"
                drawing.create_oval(13, 11, 46, 44, fill=color, outline="")
                drawing.create_text(56, 27, anchor="w", text="等待" if sample is None else f"{sample[0]:.6g}", fill="#e1eef5")
            else:
                self.draw_pose(state, spec, sample)

    def refresh_picture(self, state, frame):
        label = state["label"]
        label.configure(image="", text="等待图像")
        state["photo"] = None
        if frame is None:
            return
        try:
            from PIL import ImageTk

            decoded = decode_image(frame)
            decoded.thumbnail((330, 240))
            state["photo"] = ImageTk.PhotoImage(decoded, master=self.window)
            label.configure(image=state["photo"], text="")
        except (ImportError, ValueError, OSError) as error:
            label.configure(text=f"图像读取失败：{error}", wraplength=245)

    def save_image(self, channel):
        frame = self.app.images.get(channel)
        if frame is None:
            return
        name = self.app.terminal.output_path(f"image-{channel}", ".png")
        if name:
            try:
                image = decode_image(frame)
                with open(name, "xb") as file:
                    image.save(file, "PNG")
            except (ImportError, OSError, ValueError) as error:
                messagebox.showerror("保存图像", str(error), parent=self.window)

    def save(self):
        name = self.app.terminal.output_path("dashboard", ".json")
        if name:
            try:
                with open(name, "x", encoding="utf-8") as file:
                    json.dump([asdict(spec) for spec in self.specs], file, ensure_ascii=False, indent=2)
            except OSError as error:
                messagebox.showerror("保存布局", str(error), parent=self.window)

    def load(self):
        name = filedialog.askopenfilename(parent=self.window, filetypes=[("布局 JSON", "*.json")])
        if name:
            try:
                raw = json.loads(Path(name).read_text(encoding="utf-8-sig"))
                if not isinstance(raw, list) or len(raw) > 36:
                    raise ValueError("布局最多包含 36 个控件")
                self.specs = [card_from(data) for data in raw]
                self.rebuild()
            except (OSError, KeyError, TypeError, AttributeError, ValueError) as error:
                messagebox.showerror("打开布局", str(error), parent=self.window)
