"""Runs the machine code of the patch: a simulator of the AEON R2 instructions it uses.

Anything else stops the test. Functions of the original firmware are replaced by Python functions.
The encoding was compared with a disassembler, see NOTES.md.
"""

from lgmonitor.models import PROGRAM_BASE

MASK = 0xFFFFFFFF
STACK_TOP = 0x7000000
RETURN_ADDRESS = 0x1234  # reaching it ends the run
MAX_INSTRUCTIONS = 3000
STACK, FIRST_ARGUMENT, LINK = 1, 3, 9


def signed(value, bits):
    return value - (1 << bits) if value >> (bits - 1) & 1 else value


class Memory:
    """RAM. Bytes that were never written read as 0."""

    def __init__(self):
        self._bytes = {}

    def write(self, address, value, size):
        for index in range(size):
            self._bytes[address + index] = value >> 8 * index & 0xFF

    def read(self, address, size):
        return sum(self._bytes.get(address + i, 0) << 8 * i for i in range(size))


class Cpu:
    def __init__(self, program, code_start, code_size):
        self.program = program
        self.code = range(code_start, code_start + code_size)
        self.memory = Memory()
        self.registers = [0] * 32
        self.pc = 0

    def run(self, address, arguments, functions):
        """Calls a function and returns its result.

        functions: address -> Python function(registers), instead of the original firmware's
        functions
        """
        self.registers = [0] * 32
        self.registers[STACK] = STACK_TOP
        self.registers[LINK] = RETURN_ADDRESS
        for index, value in enumerate(arguments):
            self.registers[FIRST_ARGUMENT + index] = value
        self.pc = address
        for _ in range(MAX_INSTRUCTIONS):
            if self.pc == RETURN_ADDRESS:
                return self.registers[FIRST_ARGUMENT]
            if self.pc in functions:
                self.registers[FIRST_ARGUMENT] = functions[self.pc](self.registers) or 0
                self.pc = self.registers[LINK]
            else:
                self._step()
        raise AssertionError("endless loop")

    def _step(self):
        assert self.pc in self.code, "jump out of the new code: %x" % self.pc
        offset = self.pc - PROGRAM_BASE
        first = self.program[offset]
        # the first bits tell the length
        if first >> 5 == 0b100:
            size, execute = 2, self._execute_short
        elif first >> 7 == 0:
            size, execute = 3, self._execute_medium
        else:
            size, execute = 4, self._execute_long
        word = int.from_bytes(self.program[offset : offset + size], "big")
        # an instruction returns the address to jump to, or None
        target = execute(word)
        self.pc = self.pc + size if target is None else target

    def _set(self, register, value):
        self.registers[register] = value & MASK

    @staticmethod
    def _unknown(opcode):
        raise AssertionError("unknown instruction %02x" % opcode)

    def _execute_short(self, word):
        """2 bytes: opcode 6 bits, d 5 bits, b 5 bits"""
        r = self.registers
        opcode, d, b = word >> 10, word >> 5 & 31, word & 31
        if word == 0x8529:  # ret
            return r[LINK]
        if opcode == 0x22:  # mov
            self._set(d, r[b])
        elif opcode == 0x23:  # add
            self._set(d, r[d] + r[b])
        elif opcode == 0x26:  # movi
            self._set(d, signed(b, 5))
        else:
            self._unknown(opcode)
        return None

    def _execute_medium(self, word):
        """3 bytes: opcode 6 bits, d 5 bits, a 5 bits, low 8 bits"""
        r, memory = self.registers, self.memory
        opcode, d, a, low = word >> 18, word >> 13 & 31, word >> 8 & 31, word & 0xFF
        if opcode == 0x03 and low & 3 == 0:  # sw
            memory.write(r[a] + low, r[d], 4)
        elif opcode == 0x03:  # lwz
            assert low & 3 == 2
            self._set(d, memory.read(r[a] + (low & ~3), 4))
        elif opcode == 0x04:  # lbz
            self._set(d, memory.read(r[a] + low, 1))
        elif opcode == 0x06:  # sb
            memory.write(r[a] + low, r[d], 1)
        elif opcode == 0x07:  # addi
            self._set(d, r[a] + signed(low, 8))
        elif opcode == 0x08:  # beqz, bnez
            condition = word & 3
            assert condition in (0, 2)
            if (r[d] == 0) == (condition == 0):
                return self.pc + signed(word >> 2 & 0xFF, 8)
        elif opcode == 0x10:
            self._calculate(d, r[a], r[low >> 3], low & 7)
        elif opcode == 0x13:  # slli, srli
            assert low & 7 in (0, 1)
            self._set(d, r[a] >> (low >> 3) if low & 7 else r[a] << (low >> 3))
        elif opcode == 0x14:  # ori
            self._set(d, r[a] | low)
        elif opcode == 0x15:  # andi
            self._set(d, r[a] & low)
        else:
            self._unknown(opcode)
        return None

    def _calculate(self, d, a, b, operation):
        if operation == 1:  # divu
            self._set(d, a // b)
        elif operation == 3:  # mul
            self._set(d, a * b)
        elif operation == 5:  # sub
            self._set(d, a - b)
        else:
            raise AssertionError("unknown operation %d" % operation)

    def _execute_long(self, word):
        """4 bytes: opcode 6 bits, d 5 bits, a 5 bits, low 16 bits"""
        r, memory = self.registers, self.memory
        opcode, d, a, low = word >> 26, word >> 21 & 31, word >> 16 & 31, word & 0xFFFF
        if opcode == 0x30:  # movhi
            self._set(d, (word >> 5 & 0xFFFF) << 16)
        elif opcode == 0x32:  # ori
            self._set(d, r[a] | low)
        elif opcode == 0x35:
            return self._compare_and_branch(r[d], r[a], low)
        elif opcode == 0x39:  # j, jal
            if not word & 1:
                r[LINK] = self.pc + 4
            return self.pc + signed(word & 0x3FFFFFE, 26) // 2
        elif opcode == 0x3A:  # lhz, the lowest bit belongs to the opcode
            self._set(d, memory.read(r[a] + signed(low & ~1, 16) & MASK, 2))
        elif opcode == 0x3B:  # sh, the same
            memory.write(r[a] + signed(low & ~1, 16) & MASK, r[d], 2)
        elif opcode == 0x3C:  # lbz
            self._set(d, memory.read(r[a] + signed(low, 16) & MASK, 1))
        elif opcode == 0x3E:  # sb
            memory.write(r[a] + signed(low, 16) & MASK, r[d], 1)
        elif opcode == 0x3F:  # addi
            self._set(d, r[a] + signed(low, 16))
        else:
            self._unknown(opcode)
        return None

    def _compare_and_branch(self, a, b, low):
        condition = {1: a <= b, 2: a == b, 5: a > b, 6: a != b}[low & 7]
        return self.pc + signed(low >> 3, 13) if condition else None
