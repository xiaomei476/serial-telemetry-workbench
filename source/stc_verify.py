import json
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

from stc_worker import load_engine, prepare_image, program_stc


class StubProtocol:
    def __init__(self):
        self.model = SimpleNamespace(name="STC89C52RC", code=8192, iap=False, mcs251=False)
        self.split_code = self.split_eeprom = None
        self.ser = SimpleNamespace(is_open=True, close=lambda: setattr(self.ser, "is_open", False))
        self.mcu_bsl_version = "7.2"
        self.calls = []

    def connect(self, *, autoreset, resetcmd, resetpin):
        assert not autoreset and not resetcmd and not resetpin
        self.calls.append("connect")

    def initialize(self, base):
        assert base is None
        self.calls.append("initialize")

    def handshake(self):
        self.calls.append("handshake")

    def erase_flash(self, size, capacity):
        assert size == 512 and capacity == 8192
        self.calls.append("erase")

    def program_flash(self, payload):
        assert payload[:4] == b"\xff\x01\x02\x03" and len(payload) == 512
        self.calls.append("write")
        self.progress_cb(0, 512, 512)

    def program_options(self):
        self.calls.append("options")

    def disconnect(self):
        self.calls.append("disconnect")
        self.ser.close()


def test_stc_plan():
    model = SimpleNamespace(code=8192, iap=True, mcs251=False)
    data, capacity, size = prepare_image([(1, b"\x21"), (400, b"x")], True, model, 4096, True)
    assert (capacity, size, len(data)) == (4096, 401, 512)
    assert data[:3] == b"\xff\x21\xff" and data[400] == ord("x")
    for segments in ([(4096, b"x")], [(0, b"xy"), (1, b"z")], [(0x08000000, b"x")]):
        try:
            prepare_image(segments, True, model, 4096, True)
        except ValueError:
            pass
        else:
            raise AssertionError("Out of range or overlapping STC firmware accepted")
    model = SimpleNamespace(code=65536, iap=False, mcs251=True)
    data, capacity, _ = prepare_image([(0xFF0001, b"\xab")], True, model, None, False)
    assert data[:3] == b"\xff\xab\xff" and capacity == 65536


def test_stc_approval():
    for approved in (False, True):
        protocol = StubProtocol()
        reports = []

        def send(kind, value):
            reports.append((kind, value))

        def confirm():
            assert [name for name, _ in reports] == ["ready"]
            assert protocol.calls == ["connect", "initialize"]
            return approved

        program_stc(SimpleNamespace(protocol=protocol), type("NotAuto", (), {}),
                    SimpleNamespace(protocol="stc89"), [(1, b"\x01\x02\x03")], True, confirm, send)
        assert not protocol.ser.is_open
        if approved:
            assert reports[-1][0] == "done"
            assert protocol.calls == ["connect", "initialize", "handshake", "erase", "write", "options", "disconnect"]
        else:
            assert reports[-1][0] == "cancelled" and protocol.calls == ["connect", "initialize"]


def test_stc_engine(output):
    frontend, auto = load_engine()
    programmer = frontend(SimpleNamespace(protocol="auto", port="COM99", handshake=2400, baud=115200, debug=False))
    assert isinstance(programmer.protocol, auto)
    with tempfile.TemporaryDirectory(dir=output) as folder:
        folder = Path(folder)
        image = folder / "invalid.hex"
        image.write_text("invalid firmware", encoding="ascii")
        worker = Path(__file__).with_name("stc_worker.py")
        task = subprocess.run([sys.executable, "-B", "-u", str(worker), "COM99", "115200", "auto", str(image)],
                              cwd=folder, capture_output=True, text=True, timeout=8, check=True)
        category, message = json.loads(task.stdout)
        assert category == "error" and "Intel HEX" in message
        assert list(folder.iterdir()) == [image]
