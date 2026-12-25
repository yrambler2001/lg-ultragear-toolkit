"""A small assembler for the AEON R2 processor of the scaler: only the instructions the patch needs.

The method names are the mnemonics of OpenRISC, which AEON is derived from. Registers are numbers;
r0 is always 0, r1 the stack pointer, r3-r8 are arguments and scratch registers, r9 the return
address, and r10 and up must be preserved by a function.
"""

R0, R1, R3, R4, R5, R6, R7, R8, R9, R10 = 0, 1, 3, 4, 5, 6, 7, 8, 9, 10
STACK = R1


def encode_call(from_address, to_address) -> bytes:
    """The 4 bytes of "jal": call a function."""
    return (0xE4000000 | (to_address - from_address) * 2 & 0x3FFFFFF).to_bytes(4, "big")


def upper_half(address) -> int:
    """Value for movhi, when the lower half is added as a signed number afterwards."""
    return address + 0x8000 >> 16


class Assembler:
    def __init__(self, address):
        self.start = address
        self.address = address
        self.labels = {}
        self._instructions = []

    def label(self, name):
        if name in self.labels:
            raise ValueError("label %s is used twice" % name)
        self.labels[name] = self.address

    def assemble(self) -> bytes:
        return b"".join(
            encode(address).to_bytes(size, "big") for address, size, encode in self._instructions
        )

    # --- instruction formats. The encoding is postponed until all labels are known.

    def _emit(self, size, encode):
        self._instructions.append((self.address, size, encode))
        self.address += size

    def _short(self, opcode, d, low):
        self._emit(2, lambda _: opcode << 10 | d << 5 | low & 0x1F)

    def _medium(self, opcode, d, a, low):
        self._emit(3, lambda _: opcode << 18 | d << 13 | a << 8 | low)

    def _long(self, opcode, d, a, low):
        self._emit(4, lambda _: opcode << 26 | d << 21 | a << 16 | low & 0xFFFF)

    def _resolve(self, target) -> int:
        return self.labels[target] if isinstance(target, str) else target

    # --- memory. "offset" is added to the address in register a

    def lbz(self, d, offset, a):
        """d = byte"""
        if offset < 256:
            self._medium(0x04, d, a, offset)
        else:
            self._long(0x3C, d, a, offset)

    def lhz(self, d, offset, a):
        """d = 16-bit value"""
        self._long(0x3A, d, a, offset | 1)

    def lwz(self, d, offset, a):
        """d = 32-bit value"""
        self._medium(0x03, d, a, offset | 2)

    def sb(self, offset, a, value):
        if offset < 256:
            self._medium(0x06, value, a, offset)
        else:
            self._long(0x3E, value, a, offset)

    def sh(self, offset, a, value):
        self._long(0x3B, value, a, offset | 1)

    def sw(self, offset, a, value):
        self._medium(0x03, value, a, offset)

    # --- constants and moves

    def li(self, d, value):
        """d = 0 to 65535"""
        self.ori(d, R0, value)

    def movi(self, d, value):
        """d = -16 to 15, in 2 bytes"""
        self._short(0x26, d, value)

    def movhi(self, d, value):
        """d = value << 16"""
        self._emit(4, lambda _: 0x30 << 26 | d << 21 | value << 5 | 1)

    def load_address(self, d, address):
        self.movhi(d, upper_half(address))
        self._long(0x3F, d, d, address)

    def mov(self, d, a):
        self._short(0x22, d, a)

    # --- arithmetic, all without sign

    def add(self, d, a):
        """d += a"""
        self._short(0x23, d, a)

    def addi(self, d, a, value):
        """d = a + value, -128 to 127"""
        self._medium(0x07, d, a, value & 0xFF)

    def addi_long(self, d, a, value):
        """d = a + value, -32768 to 32767"""
        self._long(0x3F, d, a, value)

    def sub(self, d, a, b):
        self._medium(0x10, d, a, b << 3 | 5)

    def mul(self, d, a, b):
        self._medium(0x10, d, a, b << 3 | 3)

    def divu(self, d, a, b):
        self._medium(0x10, d, a, b << 3 | 1)

    def ori(self, d, a, value):
        if value < 256:
            self._medium(0x14, d, a, value)
        else:
            self._long(0x32, d, a, value)

    def andi(self, d, a, value):
        self._medium(0x15, d, a, value)

    def slli(self, d, a, bits):
        self._medium(0x13, d, a, bits << 3)

    def srli(self, d, a, bits):
        self._medium(0x13, d, a, bits << 3 | 1)

    # --- jumps to a label or an address

    def _jump(self, target, low):
        self._emit(
            4,
            lambda address: 0x39 << 26 | (self._resolve(target) - address) * 2 & 0x3FFFFFE | low,
        )

    def j(self, target):
        """jump, any distance"""
        self._jump(target, 1)

    def jal(self, target):
        """call a function"""
        self._jump(target, 0)

    def ret(self):
        self._emit(2, lambda _: 0x8529)

    def _compare(self, a, b, label, condition):
        self._emit(
            4,
            lambda address: (
                0x35 << 26
                | a << 21
                | b << 16
                | (self.labels[label] - address << 3) & 0xFFFF
                | condition
            ),
        )

    def bleu(self, a, b, label):
        """if a <= b"""
        self._compare(a, b, label, 1)

    def beq(self, a, b, label):
        """if a == b"""
        self._compare(a, b, label, 2)

    def bgtu(self, a, b, label):
        """if a > b"""
        self._compare(a, b, label, 5)

    def bne(self, a, b, label):
        """if a != b"""
        self._compare(a, b, label, 6)

    def sfleui(self, a, value):
        """flag = a <= value, for bf"""
        self._emit(3, lambda _: 0x17 << 18 | a << 13 | value << 5 | 0x13)

    def bf(self, label):
        """if the flag is set"""
        self._compare_zero(R0, label, 1)

    def b(self, label):
        """always, for short distances"""
        self.beq(R0, R0, label)

    def _compare_zero(self, a, label, condition):
        def encode(address):
            distance = self.labels[label] - address
            if not -128 <= distance < 128:
                raise ValueError("%s is too far away" % label)
            return 0x08 << 18 | a << 13 | (distance & 0xFF) << 2 | condition

        self._emit(3, encode)

    def beqz(self, a, label):
        self._compare_zero(a, label, 0)

    def bnez(self, a, label):
        self._compare_zero(a, label, 2)
