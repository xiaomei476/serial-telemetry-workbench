CHECKSUMS = ("无", "SUM", "XOR", "CRC8", "CRC16")


def reflected_crc(data, value, polynomial):
    for byte in data:
        value ^= byte
        for _ in range(8):
            value = (value >> 1) ^ (polynomial if value & 1 else 0)
    return value


def checksum(data, method):
    if method == "无":
        return b"\x00"
    if method == "SUM":
        return bytes((-sum(data) & 255,))
    if method == "XOR":
        value = 0
        for byte in data:
            value ^= byte
        return bytes((value,))
    if method == "CRC8":
        return bytes((reflected_crc(data, 0, 0x8C),))
    if method == "CRC16":
        return reflected_crc(data, 0xFFFF, 0xA001).to_bytes(2, "big")
    raise ValueError("未知校验方式")


def frame(address, function, sequence, payload, method):
    data = bytes((address, function, sequence, len(payload))) + payload
    return data + checksum(data, method)


class Replies:
    def __init__(self, method):
        self.method = method
        self.pending = bytearray()

    def feed(self, incoming, sequence):
        self.pending.extend(incoming)
        size = 2 if self.method == "CRC16" else 1
        end = len(self.pending) - 4 - size
        for start in range(end + 1):
            if self.pending[start + 2] != sequence:
                continue
            payload_end = start + 4 + self.pending[start + 3]
            if payload_end + size > len(self.pending):
                continue
            body = self.pending[start:payload_end]
            check = self.pending[payload_end:payload_end + size]
            if self.method == "无" or check == checksum(body, self.method):
                del self.pending[:payload_end + size]
                return bytes(body[4:]), bytes(body + check)
        if len(self.pending) > 260:
            del self.pending[:-260]
        return None
