"""Private, pipe-only worker for the STC programmer."""
import argparse
import io
import json
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace

from stm32_uart import parse_hex


PROTOCOLS = ("auto", "stc89", "stc89a", "stc12a", "stc12b", "stc12", "stc15a", "stc15", "stc8", "stc8d", "stc8g")
WHEELS = ("pyserial-3.5-py2.py3-none-any.whl", "stcgal-1.10-py3-none-any.whl",
          "tqdm-4.70.1-py3-none-any.whl", "colorama-0.4.6-py2.py3-none-any.whl")
MAX_CODE = 128 * 1024


def load_engine():
    project = Path(__file__).resolve().parents[1]
    folder = project / "work" / "vofa-monitor" / "wheels"
    for name in reversed(WHEELS):
        wheel = folder / name
        if wheel.is_file() and str(wheel) not in sys.path:
            sys.path.insert(0, str(wheel))
    from stcgal.frontend import StcGal, StcAutoProtocol

    return StcGal, StcAutoProtocol


def load_segments(path):
    suffix = path.suffix.lower()
    if suffix not in (".hex", ".ihx", ".ihex", ".bin"):
        raise ValueError("请选择 HEX 或 BIN 固件")
    limit = MAX_CODE if suffix == ".bin" else MAX_CODE * 8
    with path.open("rb") as file:
        data = file.read(limit + 1)
    if not data or len(data) > limit:
        raise ValueError("固件为空或超过工具容量")
    return ([(0, data)], False) if suffix == ".bin" else (parse_hex(data.decode("ascii")), True)


def prepare_image(segments, is_hex, model, split, has_split):
    capacity = min(split, model.code) if model.iap and split and has_split else model.code
    if not 0 < capacity <= MAX_CODE:
        raise ValueError("无法确认目标的程序 Flash 容量")
    # STC32/MCS-251 code records occupy the 0xFF0000 code window.
    if model.mcs251 and not is_hex:
        raise ValueError("STC32/MCS-251 请使用带扩展线性地址的 HEX")
    if model.mcs251:
        capacity = min(capacity, 0x10000)
    base = 0xFF0000 if model.mcs251 else 0
    result = bytearray()
    for address, data in sorted(segments):
        offset = address - base
        end = offset + len(data)
        if offset < len(result) or end > capacity:
            raise ValueError("固件地址越出程序 Flash、进入 EEPROM，或数据记录重叠")
        result.extend(b"\xff" * (offset - len(result)))
        result.extend(data)
    size = len(result)
    if size == 0:
        raise ValueError("固件无可写入的数据")
    result.extend(b"\xff" * (-size % 512))
    if len(result) > capacity:
        raise ValueError("固件按 ISP 块对齐后超出程序区")
    return bytes(result), capacity, size


def program_stc(frontend, auto_type, settings, segments, is_hex, approve, send):
    protocol = frontend.protocol
    base = None
    destructive = False
    try:
        protocol.connect(autoreset=False, resetcmd=False, resetpin=False)
        if isinstance(protocol, auto_type):
            if not protocol.protocol_name:
                raise ValueError("无法自动识别 ISP 协议。可按型号手动选择。")
            base = protocol
            settings.protocol = protocol.protocol_name
            frontend.initialize_protocol(settings)
            protocol = frontend.protocol
        protocol.initialize(base)
        protocol.ser.write_timeout = 5
        model = protocol.model
        payload, capacity, size = prepare_image(segments, is_hex, model, protocol.split_code, protocol.split_eeprom is not None)
        send("ready", {"name": model.name, "capacity": capacity, "size": size, "protocol": settings.protocol,
                       "version": str(protocol.mcu_bsl_version)})
        if not approve():
            send("cancelled", "已取消，未执行擦写")
            return
        send("progress", ["正在握手并切换传输波特率", 0])
        protocol.handshake()
        destructive = True
        send("progress", ["正在擦除 Flash", 2])
        protocol.erase_flash(len(payload), capacity)
        protocol.progress_cb = lambda current, written, total: send(
            "progress", ["正在写入程序 Flash", min(98, 5 + (current + written) * 93 // max(1, total))])
        protocol.program_flash(payload)
        send("progress", ["正在完成芯片选项与复位", 98])
        protocol.program_options()
        protocol.disconnect()
        send("done", "烧录完成，芯片已应答。")
    except Exception as error:
        detail = str(error) or type(error).__name__
        if destructive:
            detail += "。Flash 可能处于部分写入状态。"
        send("error", detail)
    finally:
        port = getattr(protocol, "ser", None) or getattr(base, "ser", None)
        if port is not None and port.is_open:
            port.close()


class QuietStream(io.TextIOBase):
    """stcgal expects writable streams. Progress goes through the event pipe."""

    def write(self, data):
        return len(data)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("port")
    parser.add_argument("baud", type=int)
    parser.add_argument("protocol", choices=PROTOCOLS)
    parser.add_argument("firmware", type=Path)
    options = parser.parse_args()
    output = sys.stdout

    def send(kind, value):
        print(json.dumps((kind, value), ensure_ascii=True), file=output, flush=True)

    try:
        frontend, auto = load_engine()
        segments, is_hex = load_segments(options.firmware)
        settings = SimpleNamespace(port=options.port, baud=options.baud, protocol=options.protocol, handshake=2400,
                                   trim=0.0, debug=False)
        stream = QuietStream()
        with redirect_stdout(stream), redirect_stderr(stream):
            program_stc(frontend(settings), auto, settings, segments, is_hex,
                        lambda: sys.stdin.readline().strip() == "program", send)
    except Exception as error:
        send("error", str(error) or type(error).__name__)


if __name__ == "__main__":
    main()
