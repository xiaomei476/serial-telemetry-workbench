from functools import reduce
from operator import xor

from stm32_uart import ACK, DEVICES, FLASH_BASE, BootError, Bootloader, make_plan, parse_hex


class RomSimulator:
    def __init__(self, product_id=0x410, capacity=64, extended=False):
        self.product_id = product_id
        self.capacity = capacity
        self.extended = extended
        self.data = bytearray(b"\x21") * (capacity * 1024)
        self.response = bytearray()
        self.state = "sync"
        self.address = 0
        self.erased = []
        self.corrupt = False
        self.reject_erase = False

    def reset_input_buffer(self):
        self.response.clear()

    def read(self, size):
        size = min(size, 3)
        result = bytes(self.response[:size])
        del self.response[:size]
        return result

    def write(self, packet):
        if self.state == "sync":
            assert packet == b"\x7f"
            self.response += ACK
            self.state = "command"
            return len(packet)
        if self.state == "command":
            self.on_command(packet)
            return len(packet)
        assert reduce(xor, packet, 0) == (255 if self.state == "read" else 0)
        payload = packet[:-1]
        if self.state == "address":
            assert len(payload) == 4
            self.address = int.from_bytes(payload, "big")
            self.state = "read" if self.code == 0x11 else "write"
            self.response += ACK
        elif self.state == "erase":
            self.erase(payload)
            self.state = "command"
        elif self.state == "read":
            assert len(payload) == 1
            register = DEVICES[self.product_id][1]
            if self.address == register & ~3:
                count = register % 4
                result = bytes(count) + self.capacity.to_bytes(2, "little") + bytes(2 - count)
            else:
                relative = self.address - FLASH_BASE
                result = bytes(self.data[relative:relative + 1 + payload[0]])
                if self.corrupt:
                    result = bytes((result[0] ^ 1,)) + result[1:]
            self.response += ACK + result
            self.state = "command"
        elif self.state == "write":
            assert len(payload) == payload[0] + 2 and self.address % 4 == 0 and (len(payload) - 1) % 4 == 0
            relative = self.address - FLASH_BASE
            for index, byte in enumerate(payload[1:]):
                self.data[relative + index] &= byte
            self.response += ACK
            self.state = "command"
        return len(packet)

    def on_command(self, packet):
        code, inverse = packet
        assert inverse == code ^ 255
        self.code = code
        self.response += ACK
        if code == 0x00:
            erase = 0x44 if self.extended else 0x43
            commands = bytes((0x31, 0, 2, 0x11, 0x31, erase))
            self.response += bytes((len(commands) - 1,)) + commands + ACK
        elif code == 2:
            self.response += b"\x01" + self.product_id.to_bytes(2, "big") + ACK
        elif code in (0x43, 0x44):
            self.state = "erase"
        else:
            assert code in (0x11, 0x31)
            self.state = "address"

    def erase(self, payload):
        if self.reject_erase:
            self.response += b"\x1f"
            return
        width = 2 if self.extended else 1
        count = int.from_bytes(payload[:width], "big") + 1
        assert count * width == len(payload) - width
        geometry = DEVICES[self.product_id][3]
        for index in range(width, len(payload), width):
            sector = int.from_bytes(payload[index:index + width], "big")
            start = 1024 * sum(geometry[:sector])
            length = 1024 * geometry[sector]
            self.data[start:start + length] = b"\xff" * length
            self.erased.append(sector)
        self.response += ACK


def sample_hex():
    return ":020000040800F2\n:0400010001020304F1\n:00000001FF"


def test_programming():
    for target, capacity, extended, offset, expected_sectors in (
        (0x410, 64, False, 1023, (0, 1)),
        (0x413, 1024, True, 65535, (3, 4)),
        (0x431, 512, True, 16383, (0, 1)),
    ):
        device = RomSimulator(target, capacity, extended)
        loader = Bootloader(device)
        chip = loader.connect()
        assert (chip.product_id, chip.size_kib) == (target, capacity)
        firmware = bytes(range(256)) + b"\x44"
        plan = make_plan(chip, [(FLASH_BASE + offset, firmware)])
        assert plan.sectors == expected_sectors
        updates = []
        loader.program(plan, lambda stage, percent: updates.append(percent))
        assert updates[-1] == 100
        assert device.erased == list(expected_sectors)
        assert device.data[offset:offset + len(firmware)] == firmware
        assert device.data[-1] == 0x21


def test_validation():
    device = RomSimulator()
    loader = Bootloader(device)
    chip = loader.connect()
    parsed = parse_hex(sample_hex())
    assert parsed == [(FLASH_BASE + 1, b"\x01\x02\x03\x04")]
    plan = make_plan(chip, parsed)
    assert plan.blocks == ((FLASH_BASE, b"\xff\x01\x02\x03\x04\xff\xff\xff"),)
    for bad in (sample_hex().replace("F1", "F0"), sample_hex().splitlines()[0], sample_hex() + "\n:00000001FF"):
        try:
            parse_hex(bad)
        except ValueError:
            pass
        else:
            raise AssertionError("Invalid HEX accepted")
    try:
        make_plan(chip, [(FLASH_BASE + chip.size_kib * 1024, b"x")])
    except ValueError:
        assert not device.erased
    else:
        raise AssertionError("Outside flash accepted")
    device.reject_erase = True
    try:
        loader.program(plan, lambda *_: None)
    except BootError as error:
        assert "NACK" in str(error) and not device.erased
    else:
        raise AssertionError("Erase NACK accepted")
    device.reject_erase = False
    device.corrupt = True
    try:
        loader.program(plan, lambda *_: None)
    except BootError as error:
        assert "0x08000000" in str(error)
    else:
        raise AssertionError("Corrupted readback accepted")


if __name__ == "__main__":
    test_validation()
    test_programming()
