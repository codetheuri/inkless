"""Pretend cat printers, for fake_bluez.py. Written from the descriptions of
the two languages rather than from inkless/core/cat.py, and picky: anything
that isn't exactly right is logged as "wrong"."""

import binascii


def crc8(data):
    # CRC-8 (polynomial 7) is the remainder of a long division.
    value = int.from_bytes(data, "big") << 8
    for bit in range(value.bit_length() - 1, 7, -1):
        if value >> bit & 1:
            value ^= 0x107 << (bit - 8)
    return value


class Cat:
    preamble = b""

    def __init__(self, say, log, later, *, status=None, silent=False, short=False):
        self.say, self.log, self.later = say, log, later
        self.status, self.silent, self.short = status, silent, short
        self.data = b""

    def answer(self, command, payload):
        if not self.silent:
            end = b"" if self.short else bytes([crc8(payload), 0xFF])
            self.say(self.preamble + bytes([command, 1, len(payload), 0]) + payload + end)

    def hears(self, channel, data):
        if channel == "ae03":
            self.picture(data)
            return
        if not self.data and not data.startswith(self.preamble):
            return  # the other language
        self.data += data
        while len(self.data) >= 8 + (length := int.from_bytes(self.data[4:6], "little")):
            head, payload, end = self.data[:6], self.data[6:6 + length], self.data[6 + length:8 + length]
            self.data = self.data[8 + length:]
            if head[:2] != self.preamble or head[3] or end != bytes([crc8(payload), 0xFF]):
                self.log("wrong", data=binascii.hexlify(head + payload + end).decode())
            self.command(head[2], payload)
            if len(self.data) < 6:
                break

    def row(self, data):
        self.log("row", data=data.hex())


class Classic(Cat):
    """Prints a line every few milliseconds from a small memory."""

    preamble = b"\x51\x78"

    def __init__(self, *args, memory=60, slow=False, stop_after=None, never_resumes=False, switched_off=False,
                 **more):
        super().__init__(*args, **more)
        self.slow, self.switched_off = slow, switched_off
        self.memory, self.stop_after, self.never_resumes = memory, stop_after, never_resumes
        self.waiting, self.printing, self.paused, self.lines, self.printed = [], False, False, False, 0

    def command(self, command, payload):
        if command == 0xA3:
            self.answer(0xA3, bytes([self.status or (0x80 if self.waiting else 0), 0, 0x27]))
        elif command == 0xA2:
            if len(payload) != 48 or not self.lines:
                self.log("wrong", data=payload.hex())
            if len(self.waiting) >= self.memory:
                self.log("lost")
                return
            self.waiting.append(payload)
            if len(self.waiting) > self.memory * 2 // 3 and not self.paused:
                self.paused = True
                if self.switched_off:
                    self.say(b"")
                    return
                self.log("pause")
                self.answer(0xAE, b"\x10")
            if not self.printing:
                self.printing = True
                self.later(25 if self.slow else 2, self.print)
        else:
            if command == 0xA6:
                self.lines = payload[3] != 0
            self.log("command", command=command, data=payload.hex())

    def print(self):
        for _ in range(1 if self.slow else 4):
            if self.waiting:
                self.row(self.waiting.pop(0))
                self.printed += 1
                if self.printed == self.stop_after:
                    self.status = 0x01
                    self.answer(0xA3, bytes([0x01, 0, 0x27]))
        if self.paused and len(self.waiting) < self.memory // 3 and not self.never_resumes:
            self.paused = False
            self.answer(0xAE, b"\x00")
        self.printing = bool(self.waiting)
        return self.printing


class New(Cat):
    """Takes a whole picture, then prints it."""

    preamble = b"\x22\x21"

    def __init__(self, *args, busy=0, refuses=False, **more):
        super().__init__(*args, **more)
        self.busy, self.refuses, self.rows, self.image = busy, refuses, 0, b""

    def command(self, command, payload):
        if command == 0xA1:
            error = [1, self.status] if self.status else [0, 0]
            self.answer(0xA1, bytes([0, 0, 0, 80, 25, 0, *error]))
        elif command == 0xA9:
            self.busy -= 1
            answer = 2 if self.refuses else 1 if self.busy >= 0 else 0
            if not answer:
                self.rows, self.image = int.from_bytes(payload[:2], "little"), b""
                self.log("command", command=command, data=payload.hex())
            self.answer(0xA9, bytes([answer]))
        elif command == 0xAD:
            if len(self.image) != self.rows * 48 or self.rows < 90:
                self.log("wrong", rows=self.rows, bytes=len(self.image))
            for i in range(0, len(self.image), 48):
                self.row(self.image[i:i + 48])
            self.later(200, lambda: (self.log("done"), self.answer(0xAA, b"\0"), False)[2])
        else:
            self.log("command", command=command, data=payload.hex())

    def picture(self, data):
        self.image += data
