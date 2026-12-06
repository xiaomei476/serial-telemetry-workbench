import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from stm32_uart import FLASH_BASE, BootError, Bootloader, load_firmware, make_plan
from workbench_ui import programmer_layout


class Flasher:
    def __init__(self, root):
        self.root = root
        self.device = tk.StringVar()
        self.baudrate = tk.StringVar(value="115200")
        self.filename = tk.StringVar()
        self.destination = tk.StringVar(value=f"0x{FLASH_BASE:08X}")
        self.status = tk.StringVar(value="等待连接")
        self.chip_label = tk.StringVar(value="尚未识别芯片")
        self.progress = tk.IntVar()
        self.events = queue.Queue()
        self.port = None
        self.loader = None
        self.chip = None
        self.busy = False
        self.poll_id = None
        self.build()
        self.refresh()
        self.update_controls()
        self.poll()

    def build(self):
        shell = programmer_layout(self.root, "STM32 串口烧录",
                                  "进入系统 Bootloader 后连接。支持 HEX / BIN 与回读校验。",
                                  self.chip_label, self.status, self.progress)

        ttk.Label(shell, text="串口").grid(row=1, column=0, sticky="w", padx=(0, 12))
        self.ports = ttk.Combobox(shell, textvariable=self.device, postcommand=self.refresh, width=17)
        self.ports.grid(row=1, column=1, sticky="ew", pady=6)
        self.refresh_button = ttk.Button(shell, text="刷新串口", command=self.refresh)
        self.refresh_button.grid(row=1, column=2, padx=(8, 0), sticky="ew")

        ttk.Label(shell, text="波特率 · 8E1").grid(row=2, column=0, sticky="w", padx=(0, 12))
        self.speed = ttk.Combobox(shell, textvariable=self.baudrate, values=("9600", "19200", "38400", "57600", "115200"))
        self.speed.grid(row=2, column=1, sticky="ew", pady=6)
        ttk.Label(shell, text="固件").grid(row=3, column=0, sticky="w", padx=(0, 12))
        self.file_entry = ttk.Entry(shell, textvariable=self.filename)
        self.file_entry.grid(row=3, column=1, sticky="ew", pady=6)
        self.file_button = ttk.Button(shell, text="选择文件", command=self.pick_firmware)
        self.file_button.grid(row=3, column=2, padx=(8, 0), sticky="ew")
        ttk.Label(shell, text="BIN 起始地址").grid(row=4, column=0, sticky="w", padx=(0, 12))
        self.address_entry = ttk.Entry(shell, textvariable=self.destination)
        self.address_entry.grid(row=4, column=1, sticky="ew", pady=6)
        ttk.Separator(shell).grid(row=5, columnspan=3, sticky="ew", pady=(13, 13))
        actions = ttk.Frame(shell)
        actions.grid(row=6, columnspan=3, sticky="ew")
        self.connect_button = ttk.Button(actions, command=self.toggle_port, style="Primary.TButton")
        self.connect_button.pack(side="left")
        self.write_button = ttk.Button(actions, text="烧录并校验", command=self.start_write, style="Primary.TButton")
        self.write_button.pack(side="left", padx=(8, 0))

    def refresh(self):
        from serial.tools.list_ports import comports

        try:
            ports = tuple(item.device for item in sorted(comports()))
        except OSError as error:
            self.status.set(f"无法枚举串口：{error}")
            return
        self.ports.configure(values=ports)
        if not self.device.get() and ports:
            self.device.set(ports[0])
        if not ports and not self.chip:
            self.status.set("未检测到串口。接入 USB 转串口后刷新。")

    def pick_firmware(self):
        value = filedialog.askopenfilename(parent=self.root, filetypes=[("固件", "*.hex *.bin")])
        if value:
            self.filename.set(value)

    def update_controls(self):
        available = self.chip is not None and not self.busy
        self.connect_button.configure(text="断开" if self.chip else "连接设备", state="disabled" if self.busy else "normal",
                                      style="TButton" if self.chip else "Primary.TButton")
        self.write_button.configure(state="normal" if available else "disabled")
        for widget in (self.ports, self.speed, self.refresh_button):
            widget.configure(state="normal" if not self.busy and not self.chip else "disabled")
        for widget in (self.file_entry, self.file_button, self.address_entry):
            widget.configure(state="disabled" if self.busy else "normal")

    def toggle_port(self):
        if self.chip:
            self.disconnect()
            self.status.set("已断开")
            return
        port_name = self.device.get().strip()
        try:
            speed = int(self.baudrate.get())
            if not port_name.upper().startswith("COM") or not port_name[3:].isdigit() or speed <= 0:
                raise ValueError
        except ValueError:
            messagebox.showerror("串口设置", "请输入有效 COM 口和波特率。", parent=self.root)
            return
        self.progress.set(0)
        self.run_worker(lambda: self.probe(port_name, speed), "正在握手…")

    def probe(self, address, speed):
        import serial

        port = serial.Serial(baudrate=speed, parity=serial.PARITY_EVEN, bytesize=8, stopbits=1,
                             timeout=0.12, write_timeout=2)
        port.port = address.upper()
        port.dtr = port.rts = False
        try:
            port.open()
            loader = Bootloader(port)
            chip = loader.connect()
        except (BootError, OSError, ValueError):
            port.close()
            raise
        self.events.put(("chip", (port, loader, chip)))

    def start_write(self):
        if self.busy or not self.chip:
            return
        try:
            path = Path(self.filename.get().strip())
            address = int(self.destination.get(), 16) if path.suffix.lower() == ".bin" else FLASH_BASE
            plan = make_plan(self.chip, load_firmware(path, address))
        except (OSError, ValueError) as error:
            messagebox.showerror("固件无效", str(error), parent=self.root)
            return
        start = plan.blocks[0][0]
        end = plan.blocks[-1][0] + len(plan.blocks[-1][1]) - 1
        question = (f"{self.chip.name} · {plan.payload_size:,} 字节\n"
                    f"范围 0x{start:08X}–0x{end:08X}，将擦除 {len(plan.sectors)} 个页或扇区。\n\n"
                    "这些扇区里的旧数据会被清除，包括固件文件没有覆盖的部分。继续烧录？")
        if not messagebox.askyesno("确认擦写 Flash", question, parent=self.root, default="no"):
            return
        self.progress.set(0)
        self.run_worker(lambda: self.program(plan), "准备擦写…")

    def program(self, plan):
        self.loader.program(plan, lambda stage, percent: self.events.put(("progress", (stage, percent))))
        self.events.put(("done", None))

    def run_worker(self, operation, caption):
        self.busy = True
        self.status.set(caption)
        self.update_controls()

        def run():
            try:
                operation()
            except (BootError, OSError, ValueError, ImportError) as error:
                self.events.put(("error", str(error)))

        threading.Thread(target=run, daemon=True).start()

    def poll(self):
        for _ in range(120):
            try:
                kind, value = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "progress":
                stage, percent = value
                self.status.set(stage)
                self.progress.set(percent)
                continue
            if kind == "chip":
                self.port, self.loader, self.chip = value
                chip = self.chip
                version = f"{chip.version >> 4}.{chip.version & 15}"
                self.chip_label.set(f"{chip.name} · 0x{chip.product_id:03X} · {chip.size_kib} KiB · BL {version}")
                self.status.set("已连接。选择固件后可烧录。")
            elif kind == "done":
                self.status.set("烧录完成，回读校验通过。恢复正常启动模式后复位。")
            else:
                during_write = self.chip is not None
                self.disconnect()
                self.status.set(value + ("。Flash 可能处于部分写入状态。" if during_write else ""))
            self.busy = False
            self.update_controls()
        self.poll_id = self.root.after(30, self.poll)

    def disconnect(self):
        if self.port:
            self.port.close()
        self.port = self.loader = self.chip = None
        self.chip_label.set("尚未识别芯片")
        self.update_controls()

    def leave(self):
        if self.busy:
            self.status.set("当前操作进行中，请等待结束。擦写期间请保持连接。")
            return False
        if self.port:
            self.disconnect()
        return True

    def close(self):
        if not self.leave():
            return False
        if self.poll_id is not None:
            self.root.after_cancel(self.poll_id)
        self.root.destroy()
        return True
