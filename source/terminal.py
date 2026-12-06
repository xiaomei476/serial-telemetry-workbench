import codecs
import csv
import tkinter as tk
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from time import monotonic, strftime
from tkinter import filedialog, messagebox, ttk

from telemetry import SerialOptions, SetLine
from xcom_protocol import CHECKSUMS, Replies, frame


ENCODINGS = ("UTF-8", "GB18030", "ASCII", "Latin-1")
LINE_ENDINGS = {"无": b"", "LF": b"\n", "CR": b"\r", "CRLF": b"\r\n", "LFCR": b"\n\r"}
FILE_CHUNK = 1024
HISTORY_BYTES = 2 * 1024 * 1024


def command_bytes(text, hexadecimal, encoding, ending):
    return (bytes.fromhex(text) if hexadecimal else text.encode(encoding)) + LINE_ENDINGS[ending]


@dataclass(frozen=True)
class Preset:
    label: str
    text: str
    hex: bool
    ending: str
    enabled: bool


def save_presets(path, values):
    with open(path, "x", newline="", encoding="utf-8-sig") as output:
        writer = csv.writer(output)
        writer.writerow(("label", "data", "hex", "ending", "enabled"))
        for item in values:
            writer.writerow((item.label, item.text, int(item.hex), item.ending, int(item.enabled)))


def read_presets(path):
    with open(path, newline="", encoding="utf-8-sig") as handle:
        result = []
        for row in csv.DictReader(handle):
            if len(result) >= 1000 or row["ending"] not in LINE_ENDINGS:
                raise ValueError("条目数量或换行格式不正确")
            result.append(Preset(row["label"], row["data"], bool(int(row["hex"])),
                                 row["ending"], bool(int(row["enabled"]))))
        return result


class Terminal:
    def __init__(self, app, work):
        self.app = app
        self.root = app.root
        self.work = work
        self.parity = tk.StringVar(value="N")
        self.data_bits = tk.StringVar(value="8")
        self.stop_bits = tk.StringVar(value="1")
        self.flow = tk.StringVar(value="无")
        self.rts = tk.BooleanVar(value=True)
        self.dtr = tk.BooleanVar(value=True)
        self.lines = tk.StringVar()
        self.encoding = tk.StringVar(value=ENCODINGS[0])
        self.ending = tk.StringVar(value="LF")
        self.timestamp = tk.BooleanVar()
        self.dark = tk.BooleanVar(value=True)
        self.interval = tk.StringVar(value="500")
        self.task_label = tk.StringVar()
        self.record_label = tk.StringVar()
        self.history = deque()
        self.history_bytes = 0
        self.recording = None
        self.task = None
        self.sequence = 0
        self.presets = []
        self.numpad = tk.BooleanVar()
        self.preset_dialog = None
        self.protocol_dialog = None
        self.text_decoders = {}
        self.line_start = {}
        self.log_buffer = []

    def options(self):
        return SerialOptions(int(self.data_bits.get()), self.parity.get(), float(self.stop_bits.get()),
                             self.flow.get(), self.rts.get(), self.dtr.get())

    def settings_dialog(self):
        dialog = tk.Toplevel(self.root)
        dialog.title("串口参数")
        dialog.transient(self.root)
        panel = ttk.Frame(dialog, padding=14)
        panel.pack(fill="both")
        rows = (("数据位", self.data_bits, ("5", "6", "7", "8")),
                ("校验 N/E/O/M/S", self.parity, ("N", "E", "O", "M", "S")),
                ("停止位", self.stop_bits, ("1", "1.5", "2")),
                ("流控", self.flow, ("无", "RTS/CTS", "DTR/DSR", "XON/XOFF")))
        active = bool(self.app.serial_connection and self.app.connection is self.app.serial_connection)
        for index, (label, var, values) in enumerate(rows):
            ttk.Label(panel, text=label).grid(row=index, column=0, sticky="w", padx=(0, 12), pady=4)
            ttk.Combobox(panel, textvariable=var, values=values, width=12,
                         state="disabled" if active else "readonly").grid(row=index, column=1, sticky="ew")
        self.line_check(panel, "RTS", self.rts, "rts").grid(row=4, column=0, sticky="w")
        self.line_check(panel, "DTR", self.dtr, "dtr").grid(row=4, column=1, sticky="w")
        ttk.Label(panel, textvariable=self.lines).grid(row=5, columnspan=2, sticky="w", pady=4)
        ttk.Button(panel, text="完成", command=dialog.destroy).grid(row=6, column=1, sticky="e")

    def line_check(self, parent, label, var, key):
        return ttk.Checkbutton(parent, text=label, variable=var,
                               command=lambda: self.change_line(key, var.get()))

    def change_line(self, name, value):
        if self.app.connection and self.app.connection is self.app.serial_connection:
            self.app.submit(SetLine(name, value))

    def set_signals(self, signals):
        pairs = zip(("CTS", "DSR", "DCD", "RI"), signals or ())
        self.lines.set("  ".join(f"{name}={int(value)}" for name, value in pairs))

    def build_options(self, parent):
        line = ttk.Frame(parent)
        line.pack(fill="x", pady=(4, 5))
        ttk.Label(line, text="编码").pack(side="left")
        encoding = ttk.Combobox(line, values=ENCODINGS, textvariable=self.encoding, width=8, state="readonly")
        encoding.pack(side="left", padx=4)
        encoding.bind("<<ComboboxSelected>>", self.redraw)
        ttk.Checkbutton(line, text="行时间戳", variable=self.timestamp, command=self.redraw).pack(side="left")
        ttk.Checkbutton(line, text="深色终端", variable=self.dark, command=self.redraw).pack(side="left")
        ttk.Button(line, text="保存窗口", command=self.save_window).pack(side="left", padx=3)
        ttk.Button(line, textvariable=self.record_label, command=self.toggle_record).pack(side="left", padx=3)
        ttk.Label(line, textvariable=self.lines).pack(side="right")
        self.record_label.set("录制 RX")
        return line

    def build_send_options(self, parent):
        line = ttk.Frame(parent)
        line.pack(fill="x", pady=(5, 0))
        ttk.Combobox(line, values=tuple(LINE_ENDINGS), textvariable=self.ending, width=5,
                     state="readonly").pack(side="left", padx=(0, 6))
        ttk.Label(line, text="周期 ms").pack(side="left")
        ttk.Entry(line, textvariable=self.interval, width=6).pack(side="left", padx=4)
        for text, callback in (("定时发送", self.repeat_single), ("指令库", self.open_presets),
                               ("发送文件", self.send_file), ("应答协议", self.open_protocol),
                               ("停止发送", self.stop)):
            ttk.Button(line, text=text, command=callback).pack(side="left", padx=3)
        ttk.Label(line, textvariable=self.task_label).pack(side="left", padx=6, fill="x", expand=True)
        self.root.bind("<Control-Return>", lambda _event: self.app.send())
        for index in range(10):
            self.root.bind(f"<KP_{index}>", lambda _event, number=index: self.send_key(number))

    def build_current(self):
        ending = self.ending.get() if self.app.newline.get() else "无"
        return command_bytes(self.app.command.get(), self.app.send_hex.get(), self.encoding.get(), ending)

    def need_online(self):
        if self.app.active_page != "monitor":
            return False
        if not self.app.online:
            self.task_label.set("请先连接设备")
            return False
        if self.task is not None:
            self.task_label.set("请先停止正在运行的发送任务")
            return False
        return True

    def repeat_period(self):
        milliseconds = int(self.interval.get())
        if not 20 <= milliseconds <= 3600000:
            raise ValueError("周期范围为 20–3600000 ms")
        return milliseconds / 1000

    def repeat_single(self):
        if not self.need_online():
            return
        try:
            data = self.build_current()
            self.start_repeat([data] if data else [])
        except ValueError as error:
            self.error(error)

    def start_repeat(self, payloads):
        if not payloads or any(not data or len(data) > 4096 for data in payloads):
            raise ValueError("请选择非空指令，每条最多 4096 字节")
        self.task = {"kind": "repeat", "payloads": payloads, "index": 0, "period": self.repeat_period(), "next": 0.0}
        self.task_label.set("定时发送中")

    def pick_file(self):
        chosen = filedialog.askopenfilename(parent=self.root, title="选择要发送的文件")
        return Path(chosen) if chosen else None

    def send_file(self):
        if not self.need_online():
            return
        path = self.pick_file()
        if path:
            try:
                size = path.stat().st_size
                self.task = {"kind": "file", "source": path.open("rb"), "pending": None, "size": size, "sent": 0}
                self.task_label.set(f"发送文件 0/{size:,} B")
            except OSError as error:
                self.error(error)

    def start_protocol(self, address, function, check, timeout, retries, chunk, command, mode):
        if not self.need_online():
            return
        try:
            target, operation = int(address, 16), int(function, 16)
            if not 0 <= target <= 255 or not 0 <= operation <= 255:
                raise ValueError("地址和功能码须是 00–FF 的十六进制")
            interval, limit, block = int(timeout), int(retries), int(chunk)
            if not 50 <= interval <= 60000 or not 0 <= limit <= 50 or not 1 <= block <= 255:
                raise ValueError("超时 50–60000 ms，重试 0–50 次，每帧 1–255 字节")
            payload = bytes.fromhex(command)
            if len(payload) > 255 and mode != "file":
                raise ValueError("协议负载最多 255 字节")
            job = {"kind": "ack", "mode": mode, "address": target, "function": operation, "method": check,
                   "timeout": interval / 1000, "retries": limit, "chunk": block, "payload": payload,
                   "pending": None, "responses": Replies(check), "next": 0.0, "sent": 0, "size": 0}
            if mode == "file":
                path = self.pick_file()
                if not path:
                    return
                job["size"] = path.stat().st_size
                job["source"] = path.open("rb")
            self.task = job
            self.task_label.set("应答协议传输中")
        except (ValueError, OSError) as error:
            self.error(error)

    def open_protocol(self):
        if self.protocol_dialog and self.protocol_dialog.winfo_exists():
            self.protocol_dialog.lift()
            return
        dialog = self.protocol_dialog = tk.Toplevel(self.root)
        dialog.title("应答协议传输")
        panel = ttk.Frame(dialog, padding=14)
        panel.pack(fill="both", expand=True)
        rows = (("地址（HEX）", "01"), ("功能（HEX）", "01"), ("超时 ms", "500"),
                ("最多重传", "3"), ("文件块字节数", "128"), ("数据（HEX）", ""))
        fields = []
        for index, (label, default) in enumerate(rows):
            ttk.Label(panel, text=label).grid(row=index, column=0, sticky="w")
            var = tk.StringVar(value=default)
            ttk.Entry(panel, textvariable=var, width=32).grid(row=index, column=1, sticky="ew", pady=3)
            fields.append(var)
        check = tk.StringVar(value="CRC16")
        ttk.Label(panel, text="校验").grid(row=6, column=0, sticky="w")
        ttk.Combobox(panel, textvariable=check, values=CHECKSUMS, state="readonly").grid(row=6, column=1, sticky="ew")
        buttons = ttk.Frame(panel)
        buttons.grid(row=7, columnspan=2, sticky="ew", pady=8)

        def start(mode):
            self.start_protocol(fields[0].get(), fields[1].get(), check.get(), fields[2].get(),
                                fields[3].get(), fields[4].get(), fields[5].get(), mode)

        for label, mode in (("发送一次", "single"), ("循环发送", "repeat"), ("发送文件", "file")):
            ttk.Button(buttons, text=label, command=lambda kind=mode: start(kind)).pack(side="left", padx=3)
        ttk.Button(buttons, text="停止", command=self.stop).pack(side="left", padx=3)
        ttk.Label(panel, textvariable=self.task_label, wraplength=480).grid(row=8, columnspan=2, sticky="w")

    def open_presets(self):
        if self.preset_dialog and self.preset_dialog.winfo_exists():
            self.preset_dialog.lift()
            return
        dialog = self.preset_dialog = tk.Toplevel(self.root)
        dialog.title("指令库")
        dialog.geometry("650x420")
        panel = ttk.Frame(dialog, padding=12)
        panel.pack(fill="both", expand=True)
        table = ttk.Treeview(panel, columns=("label", "data", "args"), show="headings", selectmode="browse")
        for name, label, width in (("label", "名称", 120), ("data", "指令", 310), ("args", "格式", 100)):
            table.heading(name, text=label)
            table.column(name, width=width)
        table.pack(fill="both", expand=True)
        name = tk.StringVar()
        data = tk.StringVar()
        mode = tk.BooleanVar()
        line = tk.StringVar(value="LF")
        enabled = tk.BooleanVar(value=True)

        def refresh():
            table.delete(*table.get_children())
            for index, value in enumerate(self.presets):
                label = ("✓ " if value.enabled else "") + value.label
                table.insert("", "end", iid=str(index), values=(label, value.text, ("HEX" if value.hex else "文本") + " " + value.ending))

        def selected():
            item = table.selection()
            return int(item[0]) if item else None

        def edit(_event=None):
            index = selected()
            if index is not None:
                value = self.presets[index]
                name.set(value.label)
                data.set(value.text)
                mode.set(value.hex)
                line.set(value.ending)
                enabled.set(value.enabled)

        def update(replace=False):
            text = data.get()
            if not text:
                return
            value = Preset(name.get() or f"指令 {len(self.presets) + 1}", text, mode.get(), line.get(), enabled.get())
            index = selected() if replace else None
            if index is None:
                self.presets.append(value)
            else:
                self.presets[index] = value
            refresh()

        def remove():
            index = selected()
            if index is not None:
                del self.presets[index]
                refresh()

        def send_selected():
            index = selected()
            if index is not None:
                self.send_key(index, require_numpad=False)

        def cycle():
            if self.need_online():
                try:
                    self.start_repeat([self.preset_bytes(item) for item in self.presets if item.enabled])
                except ValueError as error:
                    self.error(error)

        def load():
            path = filedialog.askopenfilename(parent=dialog, filetypes=[("CSV 指令库", "*.csv")])
            if path:
                try:
                    self.presets = read_presets(path)
                    refresh()
                except (KeyError, TypeError, ValueError, OSError) as error:
                    self.error(error)

        def save():
            path = self.output_path("commands", ".csv")
            if path:
                try:
                    save_presets(path, self.presets)
                except OSError as error:
                    self.error(error)

        row = ttk.Frame(panel)
        row.pack(fill="x", pady=4)
        ttk.Entry(row, textvariable=name, width=15).pack(side="left")
        ttk.Entry(row, textvariable=data).pack(side="left", padx=4, fill="x", expand=True)
        ttk.Checkbutton(row, text="HEX", variable=mode).pack(side="left")
        ttk.Combobox(row, textvariable=line, state="readonly", values=tuple(LINE_ENDINGS), width=5).pack(side="left")
        ttk.Checkbutton(row, text="参与循环", variable=enabled).pack(side="left")
        row = ttk.Frame(panel)
        row.pack(fill="x")
        for label, callback in (("新增", update), ("更新", lambda: update(True)), ("删除", remove),
                                ("发送选中", send_selected), ("循环", cycle), ("停止", self.stop),
                                ("导入", load), ("导出", save)):
            ttk.Button(row, text=label, width=7, command=callback).pack(side="left", padx=2)
        ttk.Checkbutton(panel, text="启用小键盘 0–9 发送对应条目", variable=self.numpad).pack(anchor="w", pady=4)
        table.bind("<<TreeviewSelect>>", edit)
        refresh()

    def preset_bytes(self, item):
        return command_bytes(item.text, item.hex, self.encoding.get(), item.ending)

    def send_key(self, index, require_numpad=True):
        if (require_numpad and not self.numpad.get()) or index >= len(self.presets) or not self.need_online():
            return
        try:
            self.app.send_payload(self.preset_bytes(self.presets[index]))
        except ValueError as error:
            self.error(error)

    def stop(self, caption="已停止发送"):
        job, self.task = self.task, None
        if job:
            if "source" in job:
                job["source"].close()
            self.task_label.set(caption)

    def advance(self):
        job = self.task
        if job is None or not self.app.online:
            return
        now = monotonic()
        try:
            if job["kind"] == "repeat" and now >= job["next"]:
                index = job["index"]
                if self.app.submit(job["payloads"][index]):
                    job["index"] = (index + 1) % len(job["payloads"])
                    job["next"] = now + job["period"]
            elif job["kind"] == "file":
                if job["pending"] is None and job["sent"] == job["size"]:
                    self.stop(f"已发送 {job['sent']:,} B")
                elif job["pending"] is None:
                    data = job["source"].read(min(FILE_CHUNK, job["size"] - job["sent"]))
                    if not data:
                        raise OSError("文件在发送期间被截断")
                    if self.app.submit(data):
                        job["pending"] = data
                    else:
                        job["source"].seek(-len(data), 1)
            elif job["kind"] == "ack":
                self.advance_ack(job, now)
        except OSError as error:
            self.stop(f"发送中断：{error}")

    def advance_ack(self, job, now):
        if now < job["next"]:
            return
        if job["pending"] is None:
            if job["mode"] == "file":
                payload = job["source"].read(min(job["chunk"], job["size"] - job["sent"]))
                if not payload:
                    if job["sent"] != job["size"]:
                        raise OSError("文件在发送期间被截断")
                    self.stop(f"应答传输完成 {job['sent']:,} B")
                    return
            else:
                payload = job["payload"]
            self.sequence = (self.sequence + 1) & 255
            job.update(pending=frame(job["address"], job["function"], self.sequence, payload, job["method"]),
                       length=len(payload), attempts=0)
            job["responses"].pending.clear()
        if job["attempts"] > job["retries"]:
            self.stop(f"等待序号 {self.sequence} 应答超时")
        elif self.app.submit(job["pending"]):
            job["attempts"] += 1
            job["next"] = now + job["timeout"]

    def accept(self, kind, data):
        job = self.task
        if job and kind == "tx" and job["kind"] == "file" and job["pending"] == data:
            job["sent"] += len(data)
            job["pending"] = None
            self.task_label.set(f"发送文件 {job['sent']:,}/{job['size']:,} B")
        if job and kind == "rx" and job["kind"] == "ack" and job["pending"] is not None:
            reply = job["responses"].feed(data, self.sequence)
            if reply is not None:
                payload, raw = reply
                detail = " ".join(raw.hex(" ").upper().split()[:20])
                if job["mode"] == "single":
                    self.stop(f"收到应答 · {len(payload)} B · {detail}")
                else:
                    job["sent"] += job["length"]
                    job["pending"] = None
                    job["next"] = monotonic() + (job["timeout"] if job["mode"] == "repeat" else 0)
                    self.task_label.set(f"应答序号 {self.sequence} · 累计 {job['sent']:,} B · {detail}")
        if kind == "rx" and self.recording is not None:
            try:
                self.recording.write(data)
            except OSError as error:
                self.stop_record()
                self.task_label.set(f"录制中断：{error}")
        stamp = strftime("%H:%M:%S")
        self.history.append((kind, data, stamp))
        self.history_bytes += len(data)
        while self.history_bytes > HISTORY_BYTES or len(self.history) > 2500:
            self.history_bytes -= len(self.history.popleft()[1])
        self.log_buffer.append(self.render(kind, data, stamp))

    def render(self, kind, data, stamp):
        if self.app.receive_hex.get():
            prefix = f"[{stamp}] " if self.timestamp.get() else ""
            return f"{prefix}{kind.upper()}  {data[:768].hex(' ').upper()}{' …' if len(data) > 768 else ''}\n"
        decoder = self.text_decoders.get(kind)
        if decoder is None:
            decoder = self.text_decoders[kind] = codecs.getincrementaldecoder(self.encoding.get())(errors="replace")
        decoded = decoder.decode(data)
        text = decoded.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "\\x00")
        parts = text.splitlines(keepends=True)
        result = []
        last_kind = getattr(self, "last_kind", None)
        for part in parts:
            if self.line_start.get(kind, True) or last_kind != kind:
                if last_kind is not None and last_kind != kind and not self.line_start.get(last_kind, True):
                    result.append("\n")
                result.append((f"[{stamp}] " if self.timestamp.get() else "") + f"{kind.upper()}  ")
            result.append(part)
            self.line_start[kind] = part.endswith("\n")
            last_kind = kind
        self.last_kind = last_kind
        return "".join(result)

    def flush_ui(self):
        if not self.log_buffer:
            return
        console = self.app.console
        console.configure(state="normal")
        console.insert("end", "".join(self.log_buffer))
        console.delete("1.0", "end-1201lines")
        count = console.count("1.0", "end", "chars")
        end = int(count[0]) if count else 0
        if end > 500000:
            console.delete("1.0", f"end-{500000}chars")
        console.see("end")
        console.configure(state="disabled")
        self.log_buffer.clear()

    def reset_display(self):
        self.log_buffer.clear()
        self.text_decoders.clear()
        self.line_start.clear()
        self.last_kind = None
        console = self.app.console
        console.configure(state="normal", background="#14212e" if self.dark.get() else "#ffffff",
                          foreground="#e2eef2" if self.dark.get() else "#222222")
        console.delete("1.0", "end")
        console.configure(state="disabled")

    def clear(self):
        self.history.clear()
        self.history_bytes = 0
        self.reset_display()

    def redraw(self, _event=None):
        self.reset_display()
        for kind, data, stamp in self.history:
            self.log_buffer.append(self.render(kind, data, stamp))
        self.flush_ui()

    def output_path(self, prefix, suffix):
        self.work.mkdir(parents=True, exist_ok=True)
        return filedialog.asksaveasfilename(parent=self.root, initialdir=self.work, defaultextension=suffix,
                                            initialfile=strftime(prefix + "-%Y%m%d-%H%M%S") + suffix)

    def save_window(self):
        path = self.output_path("console", ".txt")
        if path:
            try:
                with open(path, "x", encoding=self.encoding.get(), errors="backslashreplace") as file:
                    file.write(self.app.console.get("1.0", "end-1c"))
                self.task_label.set(f"已保存 {Path(path).name}")
            except OSError as error:
                self.error(error)

    def toggle_record(self):
        if self.recording is not None:
            self.stop_record()
            return
        path = self.output_path("raw-rx", ".bin")
        if path:
            try:
                self.recording = open(path, "xb")
                self.record_label.set("停止录制")
            except OSError as error:
                self.error(error)

    def stop_record(self):
        if self.recording is not None:
            try:
                self.recording.close()
            except OSError as error:
                self.task_label.set(f"结束录制失败：{error}")
            finally:
                self.recording = None
                self.record_label.set("录制 RX")

    def error(self, error):
        messagebox.showerror("串口调试", str(error), parent=self.root)
