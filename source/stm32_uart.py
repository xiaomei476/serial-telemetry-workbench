from dataclasses import dataclass
from functools import reduce
from operator import xor
from time import monotonic


FLASH_BASE = 0x08000000
MAX_IMAGE = 1024 * 1024
ACK = b"\x79"
NACK = b"\x1f"
F4_SECTORS = (16, 16, 16, 16, 64, *([128] * 7))
# ID, size-register address, supported flash sizes in KiB, erase unit layout.
DEVICES = {
    0x410: ("STM32F1 中容量", 0x1FFFF7E0, (64, 128), (1,) * 128),
    0x414: ("STM32F1 大容量", 0x1FFFF7E0, (256, 384, 512), (2,) * 256),
    0x413: ("STM32F405/407/415/417", 0x1FFF7A22, (512, 1024), F4_SECTORS),
    0x423: ("STM32F401xB/C", 0x1FFF7A22, (128, 256), F4_SECTORS),
    0x433: ("STM32F401xD/E", 0x1FFF7A22, (384, 512), F4_SECTORS),
    0x431: ("STM32F411xC/E", 0x1FFF7A22, (256, 512), F4_SECTORS),
}


class BootError(Exception):
    pass


@dataclass(frozen=True)
class Chip:
    product_id: int
    name: str
    version: int
    size_kib: int
    sectors: tuple


@dataclass(frozen=True)
class Plan:
    sectors: tuple
    blocks: tuple
    payload_size: int


def load_firmware(path, binary_address):
    limit = MAX_IMAGE if path.suffix.lower() == ".bin" else 5 * MAX_IMAGE
    with path.open("rb") as file:
        data = file.read(limit + 1)
    if not data or len(data) > limit:
        raise ValueError("固件为空或文件过大")
    if path.suffix.lower() == ".bin":
        return [(binary_address, data)]
    if path.suffix.lower() != ".hex":
        raise ValueError("请选择 Intel HEX 或 BIN 固件")
    return parse_hex(data.decode("ascii"))


def parse_hex(content):
    base = 0
    address_blocks = []
    data_size = 0
    eof = False
    for number, line in enumerate(content.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            if eof or not line.startswith(":") or len(line) > 521:
                raise ValueError
            record = bytes.fromhex(line[1:])
            if len(record) < 5 or len(record) != record[0] + 5 or sum(record) & 255:
                raise ValueError
            length, address, kind = record[0], int.from_bytes(record[1:3], "big"), record[3]
            payload = record[4:-1]
            if kind == 0:
                if address + length > 0x10000:
                    raise ValueError
                if payload:
                    address_blocks.append((base + address, payload))
                    data_size += length
                    if data_size > MAX_IMAGE:
                        raise ValueError
            elif address == 0 and kind == 1 and length == 0:
                eof = True
            elif address == 0 and kind in (2, 4) and length == 2:
                base = int.from_bytes(payload, "big") << (4 if kind == 2 else 16)
            elif address != 0 or kind not in (3, 5) or length != 4:
                raise ValueError
        except ValueError as error:
            raise ValueError(f"Intel HEX 第 {number} 行格式或校验错误") from error
    if not eof or not address_blocks:
        raise ValueError("Intel HEX 缺结束记录或数据记录")
    return address_blocks


def make_plan(chip, segments):
    flash_size = chip.size_kib * 1024
    contents = bytearray(b"\xff") * flash_size
    ranges = []
    end = size = 0
    for address, data in sorted(segments):
        start = address - FLASH_BASE
        if not data or start < end or start + len(data) > flash_size:
            raise ValueError("固件越出芯片 Flash 范围，或固件记录重叠")
        end = start + len(data)
        size += len(data)
        contents[start:end] = data
        aligned = start & ~3
        upper = (end + 3) & ~3
        if ranges and aligned <= ranges[-1][1]:
            ranges[-1] = (ranges[-1][0], upper)
        else:
            ranges.append((aligned, upper))
    if not ranges:
        raise ValueError("固件没有可写入的数据")
    sectors = []
    offset = 0
    for index, length in enumerate(chip.sectors):
        next_offset = offset + length * 1024
        if any(start < next_offset and finish > offset for start, finish in ranges):
            sectors.append(index)
        offset = next_offset
    blocks = tuple((FLASH_BASE + pos, bytes(contents[pos:min(pos + 256, finish)]))
                   for start, finish in ranges for pos in range(start, finish, 256))
    return Plan(tuple(sectors), blocks, size)


def xor_packet(data):
    return data + bytes((reduce(xor, data, 0),))


class Bootloader:
    def __init__(self, port):
        self.port = port
        self.commands = b""

    def write(self, data):
        if self.port.write(data) != len(data):
            raise BootError("串口写入不完整")

    def read(self, size, label, timeout=2):
        deadline = monotonic() + timeout
        received = bytearray()
        while len(received) < size and monotonic() < deadline:
            received.extend(self.port.read(size - len(received)))
        if len(received) != size:
            raise BootError(f"{label}超时。检查 BOOT0、复位、TX/RX 和共地。")
        return bytes(received)

    def ack(self, label, timeout=2):
        response = self.read(1, label, timeout)
        if response == NACK:
            raise BootError(f"{label}被芯片拒绝（NACK）")
        if response != ACK:
            raise BootError(f"{label}收到异常响应 0x{response.hex().upper()}")

    def command(self, code, label):
        self.write(bytes((code, code ^ 255)))
        self.ack(label)

    def response(self, code, label):
        self.command(code, label)
        size = self.read(1, label)[0] + 1
        data = self.read(size, label)
        self.ack(label)
        return data

    def connect(self):
        self.port.reset_input_buffer()
        self.write(b"\x7f")
        self.ack("Bootloader 握手")
        version, *commands = self.response(0x00, "读取 Bootloader 命令")
        self.commands = bytes(commands)
        if 0x02 not in commands:
            raise BootError("Bootloader 未提供识别芯片命令")
        product_id = int.from_bytes(self.response(0x02, "读取芯片 ID"), "big")
        if product_id not in DEVICES:
            raise BootError(f"芯片 ID 0x{product_id:03X} 未列入本工具支持范围")
        if not {0x11, 0x31}.issubset(commands) or not ({0x43, 0x44} & set(commands)):
            raise BootError("芯片未提供读回、写入或擦除命令")
        name, register, capacities, layout = DEVICES[product_id]
        shift = register % 4
        raw = self.read_memory(register - shift, 4)
        kib = int.from_bytes(raw[shift:shift + 2], "little")
        if kib not in capacities:
            raise BootError(f"芯片报告 Flash {kib} KiB，与 ID 0x{product_id:03X} 不匹配")
        sectors = []
        remaining = kib
        for length in layout:
            if length > remaining:
                break
            sectors.append(length)
            remaining -= length
        if remaining:
            raise BootError("无法确定完整 Flash 分区")
        return Chip(product_id, name, version, kib, tuple(sectors))

    def address(self, address):
        self.write(xor_packet(address.to_bytes(4, "big")))
        self.ack(f"发送地址 0x{address:08X}")

    def read_memory(self, address, size):
        self.command(0x11, "读取内存")
        self.address(address)
        self.write(bytes((size - 1, (size - 1) ^ 255)))
        self.ack("读取长度")
        return self.read(size, f"回读 0x{address:08X}")

    def erase(self, sectors):
        extended = 0x44 in self.commands
        code, width, limit = (0x44, 2, 128) if extended else (0x43, 1, 64)
        for offset in range(0, len(sectors), limit):
            group = sectors[offset:offset + limit]
            indices = (len(group) - 1).to_bytes(width, "big")
            indices += b"".join(index.to_bytes(width, "big") for index in group)
            self.command(code, "进入 Flash 擦除")
            self.write(xor_packet(indices))
            self.ack("擦除 Flash", timeout=max(12, len(group) * 2))

    def program(self, plan, progress):
        progress("正在擦除固件覆盖的扇区…", 0)
        self.erase(plan.sectors)
        total = len(plan.blocks)
        for index, (address, data) in enumerate(plan.blocks):
            self.command(0x31, "写入 Flash")
            self.address(address)
            self.write(xor_packet(bytes((len(data) - 1,)) + data))
            self.ack(f"写入 0x{address:08X}", timeout=5)
            progress("写入固件", (index + 1) * 50 // total)
        for index, (address, expected) in enumerate(plan.blocks):
            actual = self.read_memory(address, len(expected))
            if actual != expected:
                mismatch = next(pos for pos, pair in enumerate(zip(actual, expected)) if pair[0] != pair[1])
                raise BootError(f"回读校验失败。首个差异地址 0x{address + mismatch:08X}")
            progress("回读校验", 50 + (index + 1) * 50 // total)
