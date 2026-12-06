import csv
import math
import queue
import time
import tkinter as tk
from collections import deque
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from dashboard import Dashboard
from scope import COLORS, ScopeView
from stc_flasher import StcFlasher
from stm32_flasher import Flasher
from telemetry import Connection, Decoder, MAX_CHANNELS, MODES, PROTOCOLS, Settings
from terminal import Terminal
from workbench_ui import MONO, install_style, page_heading


PROJECT_DIR = Path(__file__).resolve().parents[1]
WORK_DIR = PROJECT_DIR / "work" / "vofa-monitor"
APP_ICON = PROJECT_DIR / "source" / "Telemetry-Monitor.ico"


class Monitor:
    def __init__(self, root):
        self.root = root
        root.title("遥测台")
        root.geometry("1180x790")
        root.minsize(860, 680)
        install_style(root)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.connection = None
        self.serial_connection = None
        self.active_page = "monitor"
        self.flashers = {}
        self.launch_pending = False
        self.launch_task = None
        self.tick_task = None
        self.decoder = None
        self.rows = deque(maxlen=20000)
        self.images = {}
        self.started = time.monotonic()
        self.samples = 0
        self.received = 0
        self.transmitted = 0
        self.latest = ()
        self.online = False
        self.command_target = None
        self.dirty = True
        self.draw_at = 0.0
        self.mode = tk.StringVar(value=MODES[0])
        self.protocol = tk.StringVar(value=PROTOCOLS[0])
        self.address = tk.StringVar()
        self.port = tk.StringVar()
        self.local_port = tk.StringVar(value="2334")
        self.status = tk.StringVar(value="未连接")
        self.counters = tk.StringVar()
        self.command = tk.StringVar()
        self.send_hex = tk.BooleanVar()
        self.receive_hex = tk.BooleanVar()
        self.newline = tk.BooleanVar(value=True)
        self.chosen = [tk.BooleanVar(value=True) for _ in range(MAX_CHANNELS)]
        self.channel_buttons = []
        self.channel_settings = [(f"CH{index}", 1.0, 0.0, 4) for index in range(MAX_CHANNELS)]
        self.terminal = Terminal(self, WORK_DIR)
        self.dashboard = Dashboard(self, WORK_DIR)
        self.build()
        self.mode_changed()
        self.tick()

    def build(self):
        masthead = ttk.Frame(self.root, style="Masthead.TFrame", padding=(20, 12))
        masthead.pack(fill="x")
        self.brand_image = None
        try:
            from PIL import Image, ImageTk

            with Image.open(PROJECT_DIR / "source" / "assets" / "telemetry-icon.png") as image:
                self.brand_image = ImageTk.PhotoImage(image.resize((38, 38), Image.Resampling.LANCZOS), master=self.root)
        except (ImportError, OSError, tk.TclError):
            pass
        if self.brand_image is not None:
            ttk.Label(masthead, image=self.brand_image, style="Brand.TLabel").pack(side="left", padx=(0, 8))
        ttk.Label(masthead, text="遥测台", style="Brand.TLabel").pack(side="left", padx=(0, 27))
        self.nav_buttons = {}
        for name, title in (("monitor", "监测与调试"), ("stc", "STC 烧录"), ("stm32", "STM32 烧录")):
            tab = ttk.Button(masthead, text=title, width=12, style="Navigation.TButton",
                             command=lambda route=name: self.show_page(route))
            tab.pack(side="left", padx=(0, 8))
            self.nav_buttons[name] = tab
        self.nav_buttons["monitor"].state(["selected"])
        self.deck = ttk.Frame(self.root, style="Workbench.TFrame", padding=(20, 14))
        self.deck.pack(fill="both", expand=True)
        self.pages = {"monitor": ttk.Frame(self.deck, style="Workbench.TFrame")}
        self.pages["monitor"].pack(fill="both", expand=True)
        self.build_monitor(self.pages["monitor"])

    def build_monitor(self, shell):
        heading = page_heading(shell, "监测与调试")
        ttk.Button(heading, text="调参面板", command=self.dashboard.open).pack(side="right")
        ttk.Label(heading, textvariable=self.status, style="PageHint.TLabel", wraplength=330,
                  justify="right").pack(side="right", padx=(10, 14))

        sections = ttk.Frame(shell, style="Workbench.TFrame")
        sections.pack(fill="both", expand=True)
        sections.columnconfigure(0, weight=1)
        sections.rowconfigure(1, weight=1)
        controls = ttk.Frame(sections, padding=(12, 7))
        controls.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        ttk.Label(controls, text="连接", style="SectionTitle.TLabel").pack(side="left", padx=(0, 12))
        self.mode_box = ttk.Combobox(controls, textvariable=self.mode, values=MODES, width=11, state="readonly")
        self.mode_box.pack(side="left", padx=(0, 6))
        self.mode_box.bind("<<ComboboxSelected>>", self.mode_changed)
        self.protocol_box = ttk.Combobox(controls, textvariable=self.protocol, values=PROTOCOLS, width=10, state="readonly")
        self.protocol_box.pack(side="left", padx=(0, 10))
        self.address_label = ttk.Label(controls)
        self.address_box = ttk.Combobox(controls, textvariable=self.address, width=15, postcommand=self.refresh_ports)
        self.port_label = ttk.Label(controls)
        self.port_box = ttk.Entry(controls, textvariable=self.port, width=8)
        self.local_label = ttk.Label(controls, text="本地端口")
        self.local_box = ttk.Entry(controls, textvariable=self.local_port, width=6)
        self.connect_button = ttk.Button(controls, text="开始", command=self.toggle, style="Primary.TButton")
        self.connect_button.pack(side="right")
        self.serial_button = ttk.Button(controls, text="串口参数", command=self.terminal.settings_dialog)

        plot = ttk.Frame(sections, padding=(12, 8))
        plot.grid(row=1, column=0, sticky="nsew", pady=(0, 8))
        plot.columnconfigure(0, weight=1)
        plot.rowconfigure(0, weight=1)
        wave = ttk.Frame(plot)
        wave.grid(row=0, column=0, sticky="nsew")
        self.scope = ScopeView(wave, self.mark_dirty)
        self.graph = self.scope.canvas
        self.channels = ttk.Frame(plot)
        self.channels.grid(row=1, column=0, sticky="ew", pady=(3, 0))
        style = ttk.Style(self.root)
        for index, var in enumerate(self.chosen):
            style_name = f"Channel{index}.TCheckbutton"
            style.map(style_name, indicatorcolor=[("selected", COLORS[index])])
            button = ttk.Checkbutton(self.channels, variable=var, command=self.mark_dirty, style=style_name)
            button.bind("<Button-3>", lambda _event, channel=index: self.configure_channel(channel))
            self.channel_buttons.append(button)

        terminal = ttk.Frame(sections, padding=(12, 8))
        terminal.grid(row=2, column=0, sticky="ew")
        logs = ttk.Frame(terminal)
        logs.pack(fill="x")
        ttk.Label(logs, text="串口终端", style="SectionTitle.TLabel").pack(side="left", padx=(0, 12))
        ttk.Label(logs, textvariable=self.counters, style="Subtle.TLabel").pack(side="left")
        ttk.Button(logs, text="保存 CSV", command=self.export).pack(side="right")
        ttk.Button(logs, text="读 CSV", command=self.import_csv).pack(side="right", padx=5)
        ttk.Button(logs, text="清空", command=self.clear).pack(side="right", padx=5)
        options = self.terminal.build_options(terminal)
        ttk.Checkbutton(options, text="HEX 显示", variable=self.receive_hex,
                        command=self.terminal.redraw).pack(side="left", padx=4)
        console_frame = ttk.Frame(terminal)
        console_frame.pack(fill="x", pady=(0, 6))
        self.console = tk.Text(console_frame, height=4, wrap="word", state="disabled", font=(MONO, 10),
                               relief="flat", borderwidth=0, padx=6, pady=4)
        bar = ttk.Scrollbar(console_frame, command=self.console.yview)
        self.console.configure(yscrollcommand=bar.set, background="#14212e", foreground="#e2eef2")
        bar.pack(side="right", fill="y")
        self.console.pack(side="left", fill="x", expand=True)

        commands = ttk.Frame(terminal)
        commands.pack(fill="x")
        self.send_button = ttk.Button(commands, text="发送", command=self.send, state="disabled", style="Primary.TButton")
        self.send_button.pack(side="right")
        ttk.Checkbutton(commands, text="追加换行", variable=self.newline).pack(side="right", padx=5)
        ttk.Checkbutton(commands, text="十六进制发送", variable=self.send_hex).pack(side="right", padx=5)
        entry = ttk.Entry(commands, textvariable=self.command)
        entry.pack(side="left", fill="x", expand=True, padx=(0, 6))
        entry.bind("<Return>", self.send_from_entry)
        self.terminal.build_send_options(terminal)

    def mode_changed(self, _event=None):
        mode = self.mode.get()
        fields = (self.address_label, self.address_box, self.port_label, self.port_box, self.local_label, self.local_box)
        for field in fields:
            field.pack_forget()
        self.serial_button.pack_forget()
        if mode != "演示":
            serial = mode == "串口"
            self.address_label.configure(text="串口" if serial else "地址")
            self.port_label.configure(text="波特率" if serial else "端口")
            self.address.set("COM1" if serial else "127.0.0.1")
            self.port.set("115200" if serial else "2333")
            self.address_box.configure(values=())
            for field in fields[:6 if mode == "UDP" else 4]:
                field.pack(side="left", padx=(0, 5))
            if serial:
                self.serial_button.pack(side="left", padx=5)
        self.connect_button.configure(text="开始演示" if mode == "演示" else "连接")

    def refresh_ports(self):
        if self.mode.get() != "串口":
            return
        try:
            from serial.tools.list_ports import comports
        except ImportError:
            return
        self.address_box.configure(values=[port.device for port in comports()])

    def toggle(self):
        if self.launch_pending or self.active_page != "monitor":
            return
        if self.connection:
            self.disconnect()
            return
        mode = self.mode.get()
        if mode == "串口" and self.serial_connection and not self.serial_connection.finished.is_set():
            self.status.set("正在释放上一次的串口连接")
            return
        try:
            address = self.address.get().strip() if mode != "演示" else ""
            port = int(self.port.get()) if mode != "演示" else 0
            local = int(self.local_port.get()) if mode == "UDP" else 0
            if mode != "演示" and (not address or port < 1 or (mode != "串口" and port > 65535)):
                raise ValueError
            if not 0 <= local <= 65535:
                raise ValueError
        except ValueError:
            messagebox.showerror("参数有误", "检查地址、端口和波特率。网络端口范围为 1–65535。")
            return
        self.clear()
        self.decoder = Decoder(self.protocol.get())
        self.connection = Connection(Settings(mode, self.protocol.get(), address, port, local, self.terminal.options()))
        if mode == "串口":
            self.serial_connection = self.connection
        self.controls_active(False)
        self.status.set("连接中…")
        self.connection.start()

    def controls_active(self, active):
        for widget in (self.mode_box, self.protocol_box):
            widget.configure(state="readonly" if active else "disabled")
        for widget in (self.address_box, self.port_box, self.local_box):
            widget.configure(state="normal" if active else "disabled")
        start = "开始演示" if self.mode.get() == "演示" else "连接"
        self.connect_button.configure(text=start if active else "断开")

    def disconnect(self, status="未连接"):
        if self.connection:
            self.connection.stopping.set()
        self.connection = None
        self.online = False
        self.command_target = None
        self.terminal.stop("连接已关闭")
        self.terminal.stop_record()
        self.terminal.set_signals(None)
        self.controls_active(True)
        self.status.set(status)
        self.send_button.configure(state="disabled")

    def show_page(self, name):
        if self.launch_task is not None:
            self.root.after_cancel(self.launch_task)
            self.launch_task = None
            self.launch_pending = False
            if self.status.get() == "正在释放串口…":
                self.status.set("未连接")
        if self.active_page == name:
            return
        previous = self.flashers.get(self.active_page)
        if previous and not previous.leave():
            return
        if name == "monitor":
            self.activate_page(name)
            return
        if self.connection is not None and self.connection is self.serial_connection:
            self.disconnect("正在释放串口…")
        self.launch_pending = True
        self.launch_when_released(name, time.monotonic() + 3)

    def launch_when_released(self, name, deadline):
        self.launch_task = None
        if self.serial_connection and not self.serial_connection.finished.is_set():
            if time.monotonic() < deadline:
                self.launch_task = self.root.after(50, self.launch_when_released, name, deadline)
                return
            self.launch_pending = False
            self.status.set("串口仍在释放，请稍后再打开工具")
            return
        self.launch_pending = False
        if self.status.get() == "正在释放串口…":
            self.status.set("未连接")
        if name not in self.pages:
            page = ttk.Frame(self.deck, style="Workbench.TFrame")
            try:
                self.flashers[name] = (StcFlasher if name == "stc" else Flasher)(page)
            except (ImportError, OSError, tk.TclError) as error:
                page.destroy()
                messagebox.showerror("打开烧录页面失败", str(error), parent=self.root)
                return
            self.pages[name] = page
        self.activate_page(name)

    def activate_page(self, name):
        self.pages[self.active_page].pack_forget()
        self.nav_buttons[self.active_page].state(["!selected"])
        self.active_page = name
        self.nav_buttons[name].state(["selected"])
        self.pages[name].pack(fill="both", expand=True)
        if name == "monitor":
            self.mark_dirty()

    def send(self):
        try:
            self.send_payload(self.terminal.build_current())
        except ValueError as error:
            messagebox.showerror("发送格式有误", str(error))

    def send_from_entry(self, _event):
        self.send()
        return "break"

    def send_payload(self, data):
        if len(data) > 4096:
            raise ValueError("单次命令最多 4096 字节")
        if data and self.terminal.need_online():
            return self.submit(data)
        return False

    def submit(self, data):
        if self.connection is None or not self.online:
            return False
        try:
            self.connection.commands.put_nowait((self.command_target, data))
        except queue.Full:
            self.terminal.task_label.set("发送队列已满")
            return False
        return True

    def tick(self):
        for _ in range(64):
            if self.connection is None:
                break
            try:
                kind, value = self.connection.events.get_nowait()
            except queue.Empty:
                break
            if kind in ("rx", "tx"):
                if kind == "rx":
                    observed_at, value = value
                    self.received += len(value)
                    elapsed = max(0.0, observed_at - self.started)
                    for values in self.decoder.feed(value):
                        self.rows.append((elapsed, values))
                        self.samples += 1
                        self.latest = values
                        self.dirty = True
                    self.images = self.decoder.images
                else:
                    self.transmitted += len(value)
                self.terminal.accept(kind, value)
            elif kind in ("ready", "waiting"):
                self.online = kind == "ready"
                if self.online:
                    value, self.command_target = value
                else:
                    self.command_target = None
                    self.terminal.stop("对端已断开")
                self.send_button.configure(state="normal" if self.online else "disabled")
                self.status.set(value)
                self.decoder = Decoder(self.protocol.get())
                self.images = {}
            elif kind == "signals":
                self.terminal.set_signals(value)
            elif kind == "error":
                self.disconnect(value)
            else:
                self.disconnect("连接已关闭")
        self.terminal.flush_ui()
        self.terminal.advance()
        self.counters.set(f"接收 {self.received:,} B   发送 {self.transmitted:,} B   采样 {self.samples:,} 帧")
        now = time.monotonic()
        if self.active_page == "monitor" and self.dirty and now >= self.draw_at:
            self.draw()
            self.draw_at = now + (0.13 if self.scope.mode.get() == "FFT" else 0.04)
        self.dashboard.update(self.latest, self.images)
        self.tick_task = self.root.after(20, self.tick)

    def mark_dirty(self):
        self.dirty = True

    def draw(self):
        self.dirty = False
        latest = self.scaled(self.latest)
        for index, button in enumerate(self.channel_buttons):
            if index < len(latest):
                name, _, _, digits = self.channel_settings[index]
                button.configure(text=f"{name} {latest[index]:.{digits}g}")
                button.grid(row=index // 8, column=index % 8, sticky="w", padx=(0, 5))
            else:
                button.grid_remove()
        selected = [index for index, chosen in enumerate(self.chosen) if chosen.get()]
        self.scope.draw(self.rows, selected, self.scaled)

    def scaled(self, values):
        result = []
        for sample, (_, scale, offset, _) in zip(values, self.channel_settings):
            adjusted = sample * scale + offset
            result.append(adjusted if math.isfinite(adjusted) else sample)
        return tuple(result)

    def configure_channel(self, index):
        name, scale, offset, digits = self.channel_settings[index]
        spec = simpledialog.askstring("通道配置", "名称,倍率,Y 偏置,有效位数", initialvalue=f"{name},{scale},{offset},{digits}",
                                      parent=self.root)
        if spec is None:
            return
        try:
            name, gain, bias, digits = (part.strip() for part in spec.split(","))
            scale, offset, digits = float(gain), float(bias), int(digits)
            if not name or not 1 <= digits <= 12 or not all(math.isfinite(x) for x in (scale, offset)):
                raise ValueError
            self.channel_settings[index] = name[:16], scale, offset, digits
            self.mark_dirty()
        except ValueError:
            messagebox.showerror("通道配置", "请输入名称、有限数值倍率、偏置和 1–12 的有效位数。", parent=self.root)

    def clear(self):
        self.rows.clear()
        self.images = {}
        if self.decoder is not None:
            self.decoder.images.clear()
        self.latest = ()
        self.samples = self.received = self.transmitted = 0
        self.started = time.monotonic()
        self.terminal.clear()
        self.scope.reset_view()
        self.mark_dirty()

    def export(self):
        if not self.rows:
            self.status.set("当前没有可导出的采样帧")
            return
        folder = WORK_DIR
        folder.mkdir(parents=True, exist_ok=True)
        name = filedialog.asksaveasfilename(initialdir=folder, initialfile=time.strftime("telemetry-%Y%m%d-%H%M%S"),
                                            defaultextension=".csv", filetypes=[("CSV", "*.csv")])
        if name:
            try:
                write_csv(name, list(self.rows))
                self.status.set(f"已保存 {Path(name).name}")
            except OSError as error:
                messagebox.showerror("保存失败", str(error))

    def import_csv(self):
        if self.connection:
            self.status.set("请先断开连接再查看 CSV")
            return
        path = filedialog.askopenfilename(parent=self.root, filetypes=[("采样 CSV", "*.csv")])
        if not path:
            return
        try:
            rows = read_csv(path, self.rows.maxlen)
            self.clear()
            self.rows.extend(rows)
            self.latest = rows[-1][1]
            self.samples = len(rows)
            self.status.set(f"已打开 {Path(path).name}")
        except (OSError, ValueError) as error:
            messagebox.showerror("读取 CSV 失败", str(error), parent=self.root)

    def close(self):
        active = self.flashers.get(self.active_page)
        if active and not active.leave():
            return
        for flasher in self.flashers.values():
            flasher.close()
        self.disconnect()
        for task in (self.tick_task, self.launch_task):
            if task is not None:
                self.root.after_cancel(task)
        self.root.destroy()


def write_csv(path, rows):
    count = max(len(values) for _, values in rows)
    with open(path, "x", encoding="utf-8-sig", newline="") as output:
        writer = csv.writer(output)
        writer.writerow(["receive_elapsed_s", *(f"CH{i}" for i in range(count))])
        for elapsed, values in rows:
            writer.writerow([f"{elapsed:.6f}", *values, *([""] * (count - len(values)))])


def read_csv(path, limit):
    rows = deque(maxlen=limit)
    with open(path, newline="", encoding="utf-8-sig") as file:
        reader = csv.reader(file)
        header = next(reader, [])
        if len(header) < 2 or header[0] != "receive_elapsed_s":
            raise ValueError("请选择遥测台导出的采样 CSV")
        previous = -math.inf
        for line in reader:
            if not line:
                continue
            numbers = list(line[1:MAX_CHANNELS + 1])
            while numbers and not numbers[-1]:
                numbers.pop()
            elapsed, values = float(line[0]), tuple(map(float, numbers))
            if not values or not all(map(math.isfinite, (elapsed, *values))) or elapsed < previous:
                raise ValueError("采样值或时间顺序无效")
            rows.append((elapsed, values))
            previous = elapsed
    if not rows:
        raise ValueError("文件没有采样数据")
    return rows


def main():
    root = tk.Tk()
    if APP_ICON.is_file():
        root.iconbitmap(default=str(APP_ICON))
    Monitor(root)
    root.mainloop()


if __name__ == "__main__":
    main()
