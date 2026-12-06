import csv
import io
import math
import queue
import socket
import struct
import sys
import tempfile
import time
import tkinter as tk
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from dashboard import Card, card_command, decode_image, model_mesh, quaternion_rotate
from monitor import Monitor, read_csv, write_csv
from scope import envelope, frequencies, high_fraction, histogram
from stc_flasher import StcFlasher
from stc_verify import test_stc_approval, test_stc_engine, test_stc_plan
from stm32_flasher import Flasher
from stm32_uart import FLASH_BASE
from stm32_verify import RomSimulator, test_programming, test_validation
from telemetry import FLOAT_TAIL, Connection, Decoder, ImageFrame, SerialOptions, SetLine, Settings
from terminal import Preset, command_bytes, read_presets, save_presets
from xcom_protocol import Replies, checksum, frame


def event(connection, expected):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        try:
            kind, value = connection.events.get(timeout=0.1)
        except queue.Empty:
            continue
        if kind == "error":
            raise RuntimeError(value)
        if kind == expected:
            return value
    raise TimeoutError(expected)


def test_frames():
    text = Decoder("FireWater")
    assert text.feed(b"d:1.25,") == []
    assert text.feed(b"2\r\ninvalid log\n3,4\n") == [(1.25, 2.0), (3.0, 4.0)]
    assert text.feed(b"a" * 5000) == []
    assert text.feed(b"7\n1\n") == [(1.0,)]
    binary = Decoder("JustFloat")
    frame = struct.pack("<2f", 0.5, -2) + FLOAT_TAIL
    assert binary.feed(frame[:-2]) == []
    assert binary.feed(frame[-2:] + frame) == [(0.5, -2.0), (0.5, -2.0)]
    assert binary.feed(b"1" * 72) == []
    assert binary.feed(FLOAT_TAIL + frame) == [(0.5, -2.0)]
    crossing = b"\x01\x00\x00\x80\x7f\x01\x01\x00"
    assert binary.feed(crossing[:6]) == []
    assert binary.feed(crossing[6:] + FLOAT_TAIL) == [struct.unpack("<2f", crossing)]
    assert Decoder("RawData").feed(b"1,2\n") == []


def test_serial_loopback():
    conn = Connection(Settings("串口", "FireWater", "loop://", 115200, serial=SerialOptions(7, "E", 2)))
    conn.start()
    try:
        label, token = event(conn, "ready")
        assert label.endswith("7E2")
        initial = event(conn, "signals")
        conn.commands.put((token, SetLine("rts", False)))
        assert initial[0] and not event(conn, "signals")[0]
        data = b"d:1,2\n"
        conn.commands.put((token, data))
        assert event(conn, "tx") == data
        received = receive_events(conn, len(data))
        assert Decoder("FireWater").feed(received) == [(1.0, 2.0)]
    finally:
        conn.stopping.set()


def receive_exact(peer, size):
    received = bytearray()
    while len(received) < size:
        part = peer.recv(size - len(received))
        if not part:
            raise EOFError("TCP peer closed during verification")
        received.extend(part)
    return bytes(received)


def receive_events(connection, size):
    received = bytearray()
    while len(received) < size:
        received.extend(event(connection, "rx")[1])
    return bytes(received)


def test_tcp_client():
    with socket.socket() as peer:
        peer.bind(("127.0.0.1", 0))
        peer.listen(1)
        peer.settimeout(3)
        conn = Connection(Settings("TCP 客户端", "FireWater", "127.0.0.1", peer.getsockname()[1]))
        conn.start()
        try:
            wire, _ = peer.accept()
            with wire:
                wire.settimeout(3)
                _, token = event(conn, "ready")
                wire.sendall(b"1,2\n")
                assert receive_events(conn, 4) == b"1,2\n"
                conn.commands.put((token, b"kp:1\n"))
                assert receive_exact(wire, 5) == b"kp:1\n"
            event(conn, "closed")
        finally:
            conn.stopping.set()


def test_tcp_server():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    conn = Connection(Settings("TCP 服务端", "FireWater", "127.0.0.1", port))
    conn.start()
    try:
        event(conn, "waiting")
        with socket.create_connection(("127.0.0.1", port), timeout=3) as peer:
            _, old = event(conn, "ready")
            peer.sendall(b"3,4\n")
            assert receive_events(conn, 4) == b"3,4\n"
        event(conn, "waiting")
        conn.commands.put((old, b"old\n"))
        with socket.create_connection(("127.0.0.1", port), timeout=3) as peer:
            _, new = event(conn, "ready")
            conn.commands.put((new, b"new\n"))
            assert receive_exact(peer, 4) == b"new\n"
    finally:
        conn.stopping.set()


def test_udp():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as peer:
        peer.bind(("127.0.0.1", 0))
        peer.settimeout(3)
        conn = Connection(Settings("UDP", "JustFloat", "127.0.0.1", peer.getsockname()[1]))
        conn.start()
        try:
            _, token = event(conn, "ready")
            conn.commands.put((token, b"ping"))
            data, address = peer.recvfrom(64)
            assert data == b"ping"
            peer.sendto(struct.pack("<2f", 3.5, -1.0) + FLOAT_TAIL, address)
            assert Decoder("JustFloat").feed(event(conn, "rx")[1]) == [(3.5, -1.0)]
        finally:
            conn.stopping.set()


def until(root, condition):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        root.update()
        if condition():
            return
        time.sleep(0.01)
    raise TimeoutError("UI condition not reached")


def test_ui(output):
    root = tk.Tk()
    root.withdraw()
    app = Monitor(root)
    try:
        app.connect_button.invoke()
        until(root, lambda: app.samples > 5)
        assert any(app.graph.type(item) == "line" for item in app.graph.find_all())
        assert len(app.latest) == 3
        app.command.set("kp:1")
        app.send_button.invoke()
        until(root, lambda: app.transmitted == 5)
        assert "TX  kp:1" in app.console.get("1.0", "end")
        with tempfile.TemporaryDirectory(dir=output) as folder:
            path = Path(folder) / "test.csv"
            write_csv(path, list(app.rows))
            with path.open(newline="", encoding="utf-8-sig") as report:
                reader = csv.reader(report)
                assert next(reader) == ["receive_elapsed_s", "CH0", "CH1", "CH2"]
                assert len(list(reader)) >= 6
            assert len(read_csv(path, 1000)) >= 6
        app.scope.mode.set("X–Y")
        app.mark_dirty()
        until(root, lambda: not app.dirty)
        assert app.graph.find_withtag("trace")
        app.scope.toggle_pause()
        assert app.scope.paused
        app.scope.mode.set("FFT")
        app.scope.period_ms.set("20")
        until(root, lambda: "Hz" in app.scope.measurement.get())
        app.scope.mode.set("条形图")
        app.mark_dirty()
        until(root, lambda: any(app.graph.type(item) == "rectangle" for item in app.graph.find_all()))
        app.connect_button.invoke()
        assert app.connection is None
    finally:
        app.close()


def test_flasher_handoff():
    root = tk.Tk()
    root.withdraw()
    app = Monitor(root)
    try:
        assert app.nav_buttons["stc"].cget("text") == "STC 烧录"
        assert app.nav_buttons["stm32"].cget("text") == "STM32 烧录"
        assert app.nav_buttons["monitor"].instate(["selected"])
        serial = SimpleNamespace(stopping=Event(), finished=Event())
        app.connection = app.serial_connection = serial
        app.nav_buttons["stm32"].invoke()
        assert serial.stopping.is_set()
        assert app.connection is None and app.launch_pending and not app.flashers
        serial.finished.set()
        until(root, lambda: not app.launch_pending)
        flasher = app.flashers["stm32"]
        assert isinstance(flasher, Flasher) and flasher.root.winfo_toplevel() is root
        assert app.nav_buttons["stm32"].instate(["selected"])
        flasher.busy = True
        app.nav_buttons["stc"].invoke()
        assert app.active_page == "stm32" and "stc" not in app.flashers
        app.close()
        assert root.winfo_exists()
        flasher.busy = False
        flasher.destination.set("0x08001000")

        app.nav_buttons["stc"].invoke()
        programmer = app.flashers["stc"]
        assert isinstance(programmer, StcFlasher) and programmer.root.winfo_toplevel() is root
        assert not [child for child in root.winfo_children() if isinstance(child, tk.Toplevel)]
        programmer.phase = "writing"
        app.nav_buttons["monitor"].invoke()
        assert app.active_page == "stc"
        programmer.phase = "idle"
        app.mode.set("串口")
        app.toggle()
        assert app.connection is None
        app.nav_buttons["stm32"].invoke()
        assert app.flashers["stm32"] is flasher and flasher.destination.get() == "0x08001000"
        app.nav_buttons["monitor"].invoke()
        assert app.active_page == "monitor" and app.status.get() == "未连接"
    finally:
        app.close()


def test_flasher_ui(output):
    root = tk.Tk()
    root.withdraw()
    app = Flasher(root)
    try:
        device = RomSimulator()
        device.open = lambda: None
        device.close = lambda: None
        app.device.set("COM99")
        with tempfile.TemporaryDirectory(dir=output) as folder:
            folder = Path(folder)
            firmware = folder / "fixture.bin"
            firmware.write_bytes(b"firmware-test")
            app.filename.set(str(firmware))
            with patch("serial.Serial", return_value=device) as serial:
                app.connect_button.invoke()
                until(root, lambda: app.chip is not None and not app.busy)
                assert serial.call_args.kwargs["parity"] == "E"
            with patch("stm32_flasher.messagebox.askyesno", return_value=False):
                app.write_button.invoke()
                assert not app.busy and not device.erased
            app.destination.set(f"0x{FLASH_BASE + 1024:08X}")
            with patch("stm32_flasher.messagebox.askyesno", return_value=True):
                app.write_button.invoke()
                until(root, lambda: not app.busy)
            assert app.progress.get() == 100 and device.erased == [1]
            assert device.data[1024:1037] == b"firmware-test"
            assert list(folder.iterdir()) == [firmware]
    finally:
        app.close()


def test_picture_frames():
    from PIL import Image

    output = io.BytesIO()
    Image.new("RGB", (3, 2), (20, 60, 120)).save(output, "PNG")
    blob = output.getvalue()
    headers = (("FireWater", f"image:1,{len(blob)},-1,-1,28\r\n".encode(), b"9,10\n"),
               ("JustFloat", struct.pack("<5i", 1, len(blob), -1, -1, 28) + FLOAT_TAIL * 2,
                struct.pack("<2f", 9, 10) + FLOAT_TAIL))
    for protocol, head, sample in headers:
        parser = Decoder(protocol)
        results = []
        for byte in head + blob + sample:
            results.extend(parser.feed(bytes((byte,))))
        assert results == [(9.0, 10.0)]
        assert decode_image(parser.images[1]).getpixel((0, 0)) == (20, 60, 120, 255)
    raw = ImageFrame(1, 2, 2, 24, b"\x00\x01\x00\x00\x02\x03\x00\x00")
    assert list(decode_image(raw).get_flattened_data()) == [0, 1, 2, 3]
    rgb565 = ImageFrame(1, 1, 1, 7, b"\x00\xf8")
    assert decode_image(rgb565).getpixel((0, 0)) == (255, 0, 0)


def test_scope_math():
    points = [2 * math.sin(math.tau * 32 * n / 1024) for n in range(1024)]
    peak, amplitude = max(frequencies(points, 1 / 1024, 1024), key=lambda item: item[1])
    assert peak == 32 and abs(amplitude - 2) < 0.01
    assert sum(y for _, y in histogram(points, 32)) == len(points)
    thin = envelope([(n, 1000 if n == 21 else -1) for n in range(1000)], 25)
    assert (21, 1000) in thin and len(thin) <= 100
    assert high_fraction([(0, 0), (1, 1), (2, 0)], 0, 2, 0.5) == 0.5


def test_terminal_data(output):
    assert command_bytes(" 01 a0", True, "UTF-8", "CRLF") == b"\x01\xa0\r\n"
    assert command_bytes("测试", False, "GB18030", "无").decode("GB18030") == "测试"
    with tempfile.TemporaryDirectory(dir=output) as folder:
        path = Path(folder) / "commands.csv"
        values = [Preset("测试", "AT+X=12", False, "CRLF", True),
                  Preset("Raw", "AA 00", True, "无", False)]
        save_presets(path, values)
        assert read_presets(path) == values


def test_xcom_vectors():
    assert checksum(b"123456789", "CRC8") == b"\xa1"
    assert checksum(b"123456789", "CRC16") == b"\x4b\x37"
    assert frame(1, 1, 5, b"\x01\x02", "SUM") == bytes.fromhex("01 01 05 02 01 02 f4")
    for method in ("SUM", "XOR", "CRC8", "CRC16", "无"):
        reply = frame(1, 2, 5, b"\x11\x22", method)
        parser = Replies(method)
        assert parser.feed(reply[:3], 5) is None
        assert parser.feed(reply[3:], 5) == (b"\x11\x22", reply)


def test_protocol_retry():
    root = tk.Tk()
    root.withdraw()
    app = Monitor(root)
    try:
        with socket.socket() as host:
            host.bind(("127.0.0.1", 0))
            host.listen(1)
            host.settimeout(3)
            app.mode.set("TCP 客户端")
            app.mode_changed()
            app.port.set(str(host.getsockname()[1]))
            app.toggle()
            wire, _ = host.accept()
            with wire:
                wire.setblocking(False)
                until(root, lambda: app.online)
                app.terminal.start_protocol("01", "02", "CRC16", "80", "2", "128", "AA", "single")
                received = bytearray()

                def get(count):
                    try:
                        received.extend(wire.recv(128))
                    except BlockingIOError:
                        pass
                    return len(received) >= count

                expected = frame(1, 2, 1, b"\xaa", "CRC16")
                until(root, lambda: get(len(expected)))
                assert received[:len(expected)] == expected
                wire.sendall(frame(1, 2, 0, b"", "CRC16"))
                until(root, lambda: get(len(expected) * 2))
                assert received[:len(expected) * 2] == expected * 2
                wire.sendall(frame(1, 2, 1, b"\x05", "CRC16"))
                until(root, lambda: app.terminal.task is None)
                assert "收到应答" in app.terminal.task_label.get()
    finally:
        app.close()


def test_serial_workflow(output):
    root = tk.Tk()
    root.withdraw()
    app = Monitor(root)
    try:
        app.mode.set("串口")
        app.mode_changed()
        app.address.set("loop://")
        app.protocol.set("RawData")
        app.toggle()
        until(root, lambda: app.online)
        with tempfile.TemporaryDirectory(dir=output) as folder:
            output = Path(folder)
            source = output / "send.bin"
            receive = output / "receive.bin"
            data = bytes(range(256)) * 14
            source.write_bytes(data)
            with patch.object(app.terminal, "output_path", return_value=str(receive)):
                app.terminal.toggle_record()
            with patch.object(app.terminal, "pick_file", return_value=source):
                app.terminal.send_file()
            until(root, lambda: app.terminal.task is None and app.received == len(data))
            assert app.transmitted == len(data)
            app.terminal.stop_record()
            assert receive.read_bytes() == data
            app.receive_hex.set(True)
            app.terminal.redraw()
            assert "00 01 02" in app.console.get("1.0", "end")

            app.command.set("OK")
            app.terminal.interval.set("30")
            app.terminal.repeat_single()
            until(root, lambda: app.transmitted >= len(data) + 6)
            app.terminal.stop()
            assert app.terminal.task is None
    finally:
        app.close()


def test_dashboard(output):
    root = tk.Tk()
    root.withdraw()
    app = Monitor(root)
    try:
        button = Card("按钮", "发送", (), "AA %% 55", True)
        assert card_command(button, 1.0) == b"\xaa\x00\x00\x80\x3f\x55"
        assert card_command(Card("滑条", "KP", (), r"kp:%%\n"), 1.25) == b"kp:1.25\n"
        q = math.sqrt(0.5)
        x, y, z = quaternion_rotate((1, 0, 0), (0, 0, q, q))
        assert abs(x) < 1e-10 and abs(y - 1) < 1e-10 and z == 0
        with tempfile.TemporaryDirectory(dir=output) as folder:
            model = Path(folder) / "test.obj"
            model.write_text("v 0 0 0\nv 2 0 0\nv 0 2 0\nf 1 2 3\n", encoding="utf-8")
            points, faces = model_mesh(model)
            assert len(points) == 3 and faces == [(0, 1, 2)]
            app.dashboard.specs = [Card("数值", "实际值", (0,)), Card("状态灯", "运行", (1,)),
                                   Card("欧拉角 °", "姿态", (0, 1, 2), model=str(model)), button,
                                   Card("图像", "摄像头", (0,))]
            app.latest = (1, 2, 3)
            app.images[0] = ImageFrame(0, 2, 1, 24, b"\x00\xff")
            app.dashboard.open()
            root.update()
            app.dashboard.update(app.latest, app.images)
            assert app.dashboard.views[0]["label"].cget("text") == "1"
            assert app.dashboard.views[2]["canvas"].find_all()
            assert app.dashboard.views[4]["photo"] is not None
            layout = Path(folder) / "layout.json"
            with patch.object(app.terminal, "output_path", return_value=str(layout)):
                app.dashboard.save()
            with patch("dashboard.filedialog.askopenfilename", return_value=str(layout)):
                app.dashboard.load()
            assert len(app.dashboard.specs) == 5
    finally:
        app.close()


if __name__ == "__main__":
    for name, check in (
        ("FireWater/JustFloat/RawData, split and oversized frames", test_frames),
        ("pyserial software loopback", test_serial_loopback),
        ("TCP client", test_tcp_client),
        ("TCP server, reconnect and command isolation", test_tcp_server),
        ("UDP command and sample", test_udp),
        ("Tk controls, live plot, command log and CSV", lambda: test_ui(sys.argv[1])),
        ("In-window STC/STM32 navigation, serial handoff and exit protection", test_flasher_handoff),
        ("STC Intel HEX ranges and MCS-251 addressing", test_stc_plan),
        ("STC handshake approval, simulated erase and update", test_stc_approval),
        ("Installed STC engine and pipe-only worker without file logs", lambda: test_stc_engine(sys.argv[1])),
        ("STM32 HEX validation, flash bounds, erase NACK and readback error", test_validation),
        ("STM32 ROM handshake, selective erase, write and verify", test_programming),
        ("STM32 GUI confirms erase and completes without writing log files", lambda: test_flasher_ui(sys.argv[1])),
        ("FireWater/JustFloat fragmented image frames and raster decoding", test_picture_frames),
        ("FFT peak, histogram conservation and peak-preserving plot", test_scope_math),
        ("Terminal command bytes and preset CSV", lambda: test_terminal_data(sys.argv[1])),
        ("XCOM checksum vectors and fragmented replies", test_xcom_vectors),
        ("XCOM operational retry and exact reply handling", test_protocol_retry),
        ("Serial file send, raw capture, HEX display and timed send", lambda: test_serial_workflow(sys.argv[1])),
        ("Dashboard controls, model, camera and layout", lambda: test_dashboard(sys.argv[1])),
    ):
        check()
        print(f"PASS {name}")
