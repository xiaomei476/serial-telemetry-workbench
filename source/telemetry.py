import math
import queue
import socket
import struct
import threading
import time
from dataclasses import dataclass


PROTOCOLS = ("FireWater", "JustFloat", "RawData")
MODES = ("演示", "串口", "TCP 客户端", "TCP 服务端", "UDP")
MAX_CHANNELS = 16
FLOAT_TAIL = b"\x00\x00\x80\x7f"
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_IMAGE_CHANNELS = 16


@dataclass(frozen=True)
class ImageFrame:
    channel: int
    width: int
    height: int
    format: int
    data: bytes


def image_header(parts):
    if len(parts) != 5:
        return None
    channel, size, width, height, kind = parts
    if (0 <= channel < MAX_IMAGE_CHANNELS and 0 < size <= MAX_IMAGE_BYTES
            and 0 < kind <= 34 and -1 <= width <= 8192 and -1 <= height <= 8192):
        return channel, size, width, height, kind
    return None


class Decoder:
    def __init__(self, protocol):
        self.protocol = protocol
        self.pending = bytearray()
        self.discarding = False
        self.image = None
        self.images = {}

    def feed(self, data):
        if self.protocol == "RawData":
            return []
        delimiter = b"\n" if self.protocol == "FireWater" else FLOAT_TAIL
        limit = 4096 if self.protocol == "FireWater" else MAX_CHANNELS * 4
        self.pending.extend(data)
        frames = []
        while True:
            if self.image is not None:
                channel, size, width, height, kind = self.image
                if len(self.pending) < size:
                    return frames
                self.images[channel] = ImageFrame(channel, width, height, kind, bytes(self.pending[:size]))
                del self.pending[:size]
                self.image = None
                continue
            end = self.find_delimiter(delimiter, limit)
            if end < 0:
                break
            frame = bytes(self.pending[:end])
            consumed = end + len(delimiter)
            if not self.discarding:
                header, extra = self.detect_image(frame, consumed)
                if extra is None:
                    return frames
                if header is not None:
                    self.image = header
                    del self.pending[:consumed + extra]
                    continue
            del self.pending[:consumed]
            if self.discarding:
                self.discarding = False
                continue
            if not 0 < len(frame) <= limit:
                continue
            values = self.decode(frame)
            if values and all(math.isfinite(value) for value in values):
                frames.append(values)
        if len(self.pending) > limit + len(delimiter) - 1:
            keep = len(delimiter) - 1
            del self.pending[:len(self.pending) - keep]
            self.discarding = True
        return frames

    def find_delimiter(self, delimiter, limit):
        first = self.pending.find(delimiter)
        if self.protocol != "JustFloat" or self.discarding or first < 0:
            return first
        end = first
        while end >= 0 and end % 4:
            end = self.pending.find(delimiter, end + 1)
        if end < 0 and len(self.pending) > limit + 3:
            self.discarding = True
            return first
        return end

    def detect_image(self, frame, consumed):
        if self.protocol == "JustFloat":
            if len(frame) != 20:
                return None, 0
            header = image_header(struct.unpack("<5i", frame))
            if header is None:
                return None, 0
            tail = self.pending[consumed:consumed + 4]
            if len(tail) < 4 and FLOAT_TAIL.startswith(tail):
                return None, None
            return (header, 4) if tail == FLOAT_TAIL else (None, 0)
        prefix, _, payload = frame.partition(b":")
        if prefix.strip().lower() != b"image":
            return None, 0
        try:
            return image_header(tuple(int(item) for item in payload.split(b","))), 0
        except ValueError:
            return None, 0

    def decode(self, frame):
        if self.protocol == "JustFloat":
            if len(frame) % 4 == 0:
                return struct.unpack(f"<{len(frame) // 4}f", frame)
            return ()
        prefix, separator, values = frame.partition(b":")
        if separator and prefix.strip().lower() == b"image":
            return ()
        fields = (values if separator else prefix).split(b",")
        if len(fields) > MAX_CHANNELS:
            return ()
        try:
            return tuple(float(field) for field in fields)
        except ValueError:
            return ()


@dataclass(frozen=True)
class SerialOptions:
    data_bits: int = 8
    parity: str = "N"
    stop_bits: float = 1
    flow: str = "无"
    rts: bool = True
    dtr: bool = True


@dataclass(frozen=True)
class SetLine:
    name: str
    value: bool


@dataclass(frozen=True)
class Settings:
    mode: str
    protocol: str
    address: str
    port: int
    local_port: int = 0
    serial: SerialOptions = SerialOptions()


class Connection:
    def __init__(self, settings):
        self.settings = settings
        self.events = queue.Queue(maxsize=256)
        self.commands = queue.Queue(maxsize=32)
        self.stopping = threading.Event()
        self.finished = threading.Event()

    def start(self):
        threading.Thread(target=self.run, daemon=True).start()

    def emit(self, kind, value):
        while not self.stopping.is_set():
            try:
                self.events.put((kind, value), timeout=0.05)
                return
            except queue.Full:
                continue

    def run(self):
        try:
            mode = self.settings.mode
            if mode == "演示":
                self.demo()
            elif mode == "串口":
                self.serial()
            else:
                self.network()
        except (OSError, ValueError, ImportError) as error:
            self.emit("error", str(error))
        finally:
            self.finished.set()
            self.emit("closed", None)

    def drain_commands(self, send, set_line=None):
        for _ in range(8):
            if self.stopping.is_set():
                return
            try:
                target, data = self.commands.get_nowait()
            except queue.Empty:
                return
            if target is not self.command_target:
                continue
            if isinstance(data, SetLine):
                if set_line is not None:
                    set_line(data)
                continue
            send(data)
            self.emit("tx", data)

    def ready(self, label):
        self.command_target = object()
        self.emit("ready", (label, self.command_target))

    def read_stream(self, receive, send, *, eof_is_empty, set_line=None):
        while not self.stopping.is_set():
            self.drain_commands(send, set_line)
            try:
                data = receive()
            except TimeoutError:
                continue
            if data:
                self.emit("rx", (time.monotonic(), data))
            elif eof_is_empty:
                return

    def serial(self):
        try:
            import serial
        except ImportError as error:
            raise ImportError("串口需要 pyserial。请按项目 README 安装依赖。") from error
        config = self.settings
        options = config.serial
        parameters = dict(baudrate=config.port, bytesize=options.data_bits, parity=options.parity,
                          stopbits=options.stop_bits, timeout=0.03, write_timeout=0.75,
                          xonxoff=options.flow == "XON/XOFF", rtscts=options.flow == "RTS/CTS",
                          dsrdtr=options.flow == "DTR/DSR")
        if config.address == "loop://":
            port = serial.serial_for_url(config.address, do_not_open=True, **parameters)
        else:
            port = serial.Serial(**parameters)
            port.port = config.address
        port.rts, port.dtr = options.rts, options.dtr
        with port:
            self.ready(f"{config.address} · {config.port} baud · {options.data_bits}{options.parity}{options.stop_bits:g}")
            last_signals = None
            checked_at = 0.0

            def receive():
                nonlocal last_signals, checked_at
                now = time.monotonic()
                if now - checked_at >= 0.25:
                    checked_at = now
                    try:
                        signals = (port.cts, port.dsr, port.cd, port.ri)
                    except OSError:
                        signals = None
                    if signals != last_signals:
                        self.emit("signals", signals)
                        last_signals = signals
                return port.read(min(port.in_waiting or 1, 16384))

            def set_line(change):
                if change.name == "rts" and not port.rtscts:
                    port.rts = change.value
                if change.name == "dtr" and not port.dsrdtr:
                    port.dtr = change.value

            self.read_stream(receive, port.write, eof_is_empty=False, set_line=set_line)

    def network(self):
        config = self.settings
        endpoint = (config.address, config.port)
        if config.mode == "TCP 客户端":
            with socket.create_connection(endpoint, timeout=2) as client:
                self.tcp_stream(client, endpoint)
            return
        if config.mode == "TCP 服务端":
            with socket.socket() as server:
                server.bind(endpoint)
                server.listen(1)
                server.settimeout(0.1)
                self.emit("waiting", f"监听 {config.address}:{config.port}")
                while not self.stopping.is_set():
                    try:
                        client, peer = server.accept()
                    except TimeoutError:
                        continue
                    with client:
                        self.tcp_stream(client, peer)
                    self.emit("waiting", "客户端已断开，等待下一次连接")
            return
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
            udp.bind(("0.0.0.0", config.local_port))
            udp.connect(endpoint)
            udp.settimeout(0.05)
            self.ready(f"本地 UDP {udp.getsockname()[1]} · 对端 {config.address}:{config.port}")
            self.read_stream(lambda: udp.recv(65535), udp.send, eof_is_empty=False)

    def tcp_stream(self, client, peer):
        client.settimeout(0.05)
        self.ready(f"TCP · {peer[0]}:{peer[1]}")
        self.read_stream(lambda: client.recv(4096), client.sendall, eof_is_empty=True)

    def demo(self):
        self.ready("本机模拟 · 约 50 Hz")
        started = time.monotonic()
        while not self.stopping.wait(0.02):
            self.drain_commands(lambda _data: None)
            phase = (time.monotonic() - started) * 3
            values = (math.sin(phase), 0.7 * math.cos(phase - 0.5), 0.35 * math.sin(phase * 2))
            if self.settings.protocol == "JustFloat":
                data = struct.pack("<3f", *values) + FLOAT_TAIL
            else:
                data = ("demo:" + ",".join(f"{value:.4f}" for value in values) + "\n").encode()
            self.emit("rx", (time.monotonic(), data))
