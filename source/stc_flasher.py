import json
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from contextlib import suppress
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from stc_worker import PROTOCOLS
from workbench_ui import programmer_layout


WORKER = Path(__file__).with_name("stc_worker.py")
STC_BAUD = ("9600", "19200", "38400", "57600", "115200", "230400")


class StcFlasher:
    def __init__(self, root):
        self.root = root
        self.device = tk.StringVar()
        self.baud = tk.StringVar(value="115200")
        self.protocol = tk.StringVar(value="auto")
        self.firmware = tk.StringVar()
        self.status = tk.StringVar(value="选择串口和固件。")
        self.chip_label = tk.StringVar(value="尚未识别芯片")
        self.progress = tk.IntVar()
        self.events = queue.Queue()
        self.process = None
        self.phase = "idle"
        self.result = False
        self.deadline = 0.0
        self.poll_id = None
        self.build()
        self.refresh()
        self.poll()

    def build(self):
        shell = programmer_layout(self.root, "STC 串口烧录",
                                  "先识别芯片，再给目标板重新上电。支持 HEX / BIN。",
                                  self.chip_label, self.status, self.progress)
        ttk.Label(shell, text="串口").grid(row=1, column=0, sticky="w", padx=(0, 12))
        self.port_box = ttk.Combobox(shell, textvariable=self.device, postcommand=self.refresh)
        self.port_box.grid(row=1, column=1, sticky="ew", pady=6)
        self.refresh_button = ttk.Button(shell, text="刷新串口", command=self.refresh)
        self.refresh_button.grid(row=1, column=2, padx=(8, 0), sticky="ew")
        ttk.Label(shell, text="传输波特率").grid(row=2, column=0, sticky="w", padx=(0, 12))
        self.baud_box = ttk.Combobox(shell, textvariable=self.baud, values=STC_BAUD, state="readonly")
        self.baud_box.grid(row=2, column=1, sticky="ew", pady=6)
        ttk.Label(shell, text="ISP 协议").grid(row=3, column=0, sticky="w", padx=(0, 12))
        self.protocol_box = ttk.Combobox(shell, textvariable=self.protocol, values=PROTOCOLS, state="readonly")
        self.protocol_box.grid(row=3, column=1, sticky="ew", pady=6)
        ttk.Label(shell, text="固件").grid(row=4, column=0, sticky="w", padx=(0, 12))
        self.file_entry = ttk.Entry(shell, textvariable=self.firmware)
        self.file_entry.grid(row=4, column=1, sticky="ew", pady=6)
        self.file_button = ttk.Button(shell, text="选择文件", command=self.pick_firmware)
        self.file_button.grid(row=4, column=2, padx=(8, 0), sticky="ew")
        ttk.Separator(shell).grid(row=5, columnspan=3, sticky="ew", pady=(13, 13))
        buttons = ttk.Frame(shell)
        buttons.grid(row=6, columnspan=3, sticky="ew")
        self.start_button = ttk.Button(buttons, text="识别芯片", command=self.start, style="Primary.TButton")
        self.start_button.pack(side="left")
        self.write_button = ttk.Button(buttons, text="烧录", command=self.confirm, state="disabled", style="Primary.TButton")
        self.write_button.pack(side="left", padx=7)
        self.cancel_button = ttk.Button(buttons, text="取消", command=self.cancel, state="disabled")
        self.cancel_button.pack(side="left")

    def refresh(self):
        from serial.tools.list_ports import comports

        try:
            ports = tuple(item.device for item in sorted(comports()))
        except OSError as error:
            self.status.set(f"无法枚举串口：{error}")
            return
        self.port_box.configure(values=ports)
        if not self.device.get() and ports:
            self.device.set(ports[0])
        if not ports:
            self.status.set("未检测到串口。接入 USB 转串口后刷新。")

    def pick_firmware(self):
        filename = filedialog.askopenfilename(parent=self.root, filetypes=[("固件", "*.hex *.ihx *.ihex *.bin")])
        if filename:
            self.firmware.set(filename)

    def set_phase(self, phase):
        self.phase = phase
        idle = phase == "idle"
        for widget in (self.start_button, self.refresh_button, self.port_box, self.file_entry, self.file_button):
            widget.configure(state="normal" if idle else "disabled")
        for widget in (self.baud_box, self.protocol_box):
            widget.configure(state="readonly" if idle else "disabled")
        self.write_button.configure(state="normal" if phase == "ready" else "disabled")
        self.cancel_button.configure(state="normal" if phase in ("detecting", "ready") else "disabled")

    def start(self):
        if self.process:
            return
        port = self.device.get().strip().upper()
        image = Path(self.firmware.get().strip())
        if not port.startswith("COM") or not port[3:].isdigit() or not image.is_file():
            messagebox.showerror("需要串口和固件", "请输入有效的 COM 口，并选择固件文件。", parent=self.root)
            return
        try:
            python = Path(sys.executable).with_name("python.exe")
            self.process = subprocess.Popen(
                [str(python), "-B", "-u", str(WORKER), port, self.baud.get(), self.protocol.get(), str(image.resolve())],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, encoding="utf-8", creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except OSError as error:
            self.status.set(f"无法启动 STC 引擎：{error}")
            return
        self.progress.set(0)
        self.chip_label.set("尚未识别芯片")
        self.status.set("等待芯片应答，请重新上电。")
        self.result = False
        self.deadline = time.monotonic() + 30
        self.set_phase("detecting")
        threading.Thread(target=self.read_worker, args=(self.process,), daemon=True).start()

    def read_worker(self, process):
        with process.stdout:
            for line in process.stdout:
                try:
                    kind, value = json.loads(line)
                except (ValueError, TypeError):
                    continue
                self.events.put((process, kind, value))
        self.events.put((process, "exit", process.wait()))

    def confirm(self):
        if self.phase != "ready":
            return
        process = self.process
        question = (f"{self.chip_label.get()}\n\n"
                    "将擦除并写入程序 Flash。部分型号可能同时擦除 EEPROM 或更新 ISP 选项。继续？")
        if not messagebox.askyesno("确认擦写 STC", question, parent=self.root, default="no"):
            return
        if self.phase != "ready" or self.process is not process or process.poll() is not None:
            return
        self.set_phase("writing")
        try:
            process.stdin.write("program\n")
            process.stdin.flush()
            self.status.set("已确认，开始烧录。请保持连接。")
        except OSError as error:
            self.status.set(f"无法向烧录引擎发送确认：{error}")

    def cancel(self, reason="已取消，未执行擦写"):
        if self.phase in ("detecting", "ready"):
            self.set_phase("stopping")
            self.result = True
            self.status.set(reason)
            self.stop_worker()

    def stop_worker(self):
        if self.process is not None and self.process.poll() is None:
            try:
                self.process.terminate()
            except OSError:
                pass

    def poll(self):
        for _ in range(100):
            try:
                process, kind, value = self.events.get_nowait()
            except queue.Empty:
                break
            if process is not self.process:
                continue
            if kind == "exit":
                if not self.result:
                    self.status.set(f"STC 引擎已退出，未收到完成结果（{value}）。")
                with suppress(OSError):
                    self.process.stdin.close()
                self.process = None
                self.set_phase("idle")
            elif self.phase == "stopping":
                continue
            elif kind == "ready":
                self.chip_label.set(f"{value['name']} · {value['capacity']:,} B · {value['protocol']} · {value['version']}")
                self.status.set(f"拟写入 {value['size']:,} B，确认芯片和固件后点击烧录。")
                self.set_phase("ready")
            elif kind == "progress":
                title, percent = value
                self.status.set(title)
                self.progress.set(percent)
            elif kind in ("done", "error", "cancelled"):
                self.result = True
                self.status.set(value)
                if kind == "done":
                    self.progress.set(100)
        if self.phase == "detecting" and time.monotonic() >= self.deadline:
            self.cancel("30 秒内未识别芯片。检查串口、接线和重新上电时机。")
        self.poll_id = self.root.after(35, self.poll)

    def leave(self):
        if self.phase == "writing":
            self.status.set("烧录进行中，请保持连接并等待操作结束。")
            return False
        if self.process is not None:
            self.stop_worker()
            try:
                self.process.wait(timeout=0.4)
            except subprocess.TimeoutExpired:
                self.status.set("正在释放串口，请稍后关闭。")
                return False
            with suppress(OSError):
                self.process.stdin.close()
            self.process = None
            self.set_phase("idle")
            self.chip_label.set("尚未识别芯片")
            self.status.set("已退出识别，串口已释放。")
        return True

    def close(self):
        if not self.leave():
            return False
        if self.poll_id is not None:
            self.root.after_cancel(self.poll_id)
        self.root.destroy()
        return True
