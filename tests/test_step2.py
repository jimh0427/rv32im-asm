"""2단계 테스트: R/I/S/B/U 명령을 llvm-mc(독립 레퍼런스)와 비교하고, 오류 케이스를 확인한다."""
import os, shutil, subprocess, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from asm import AsmError, encode_line  # noqa: E402

HAVE = shutil.which("llvm-mc") and shutil.which("llvm-objcopy")


def llvm_words(src):
    """소스를 llvm-mc 로 어셈블해 .text 의 32비트 워드 목록을 돌려준다."""
    with tempfile.TemporaryDirectory() as d:
        o, b = os.path.join(d, "a.o"), os.path.join(d, "a.bin")
        subprocess.run(["llvm-mc", "-triple=riscv32", "-mattr=+m", "-filetype=obj", "-o", o],
                       input=src, text=True, check=True, capture_output=True)
        subprocess.run(["llvm-objcopy", "-O", "binary", "-j", ".text", o, b], check=True)
        with open(b, "rb") as f:
            data = f.read()
    return [int.from_bytes(data[i:i + 4], "little") for i in range(0, len(data), 4)]


SIMPLE = """
add t0, a0, a1
sub a0, a1, a2
mul s1, s1, t2
mulh a0, a1, a2
mulhsu a0, a1, a2
mulhu a0, a1, a2
div a0, a1, a2
divu a0, a1, a2
rem a0, a1, a2
remu a0, a1, a2
sll t0, t1, t2
slt t0, t1, t2
sltu t0, t1, t2
xor t0, t1, t2
srl t0, t1, t2
sra t0, t1, t2
or t0, t1, t2
and t0, t1, t2
addi sp, sp, -16
addi t0, zero, 2047
addi t0, zero, -2048
slti t0, t1, -1
sltiu t0, t1, 1
xori t0, t1, -1
ori t0, t1, 255
andi t0, t1, 0x7f
slli t0, t1, 0
slli t0, t1, 31
srli t0, t1, 5
srai t0, t1, 31
lb t0, -4(sp)
lh t0, 2(a0)
lw ra, 12(sp)
lw t0, (a0)
lbu t0, 0(a0)
lhu t0, 2046(a0)
jalr zero, 0(ra)
jalr ra, 8(t0)
sb t0, 0(a0)
sh t0, -2(a0)
sw t0, 8(sp)
sw t2, -2048(t1)
sw t2, 2047(t1)
lui t0, 0xFF200
lui t0, 0
lui t0, 0xFFFFF
auipc t1, 0
auipc t1, 0x12345
"""

# 분기는 목적지 라벨이 필요하다: 오프셋 off 만큼 떨어진 곳에 라벨을 두고 llvm 으로 어셈블한다.
BRANCH_OFFSETS = [4, 8, 12, 4092, 4094, -4, -8, -4096, -2048, 2048]


def branch_source(name, off):
    if off >= 4:      # 앞으로 분기: 분기(4바이트) + 빈 공간 + 라벨
        return f"{name} a0, a1, L\n.skip {off - 4}\nL: nop\n"
    # 뒤로 분기: 라벨 + 빈 공간(-off 바이트) + 분기
    return f"L: nop\n.skip {-off - 4}\n{name} a0, a1, L\n"


@unittest.skipUnless(HAVE, "llvm-mc 없음")
class AgainstLlvm(unittest.TestCase):
    def test_simple_instructions(self):
        lines = SIMPLE.strip().splitlines()
        words = llvm_words("\n".join(lines) + "\n")
        self.assertEqual(len(words), len(lines))
        for line, want in zip(lines, words):
            with self.subTest(line):
                self.assertEqual(encode_line(line), want)

    def test_branches(self):
        for name in ["beq", "bne", "blt", "bge", "bltu", "bgeu"]:
            for off in BRANCH_OFFSETS:
                with self.subTest(f"{name} {off}"):
                    words = llvm_words(branch_source(name, off))
                    want = words[0] if off >= 4 else words[-1]
                    self.assertEqual(encode_line(f"{name} a0, a1, {off}"), want)


class Errors(unittest.TestCase):
    def bad(self, line):
        with self.assertRaises(AsmError, msg=line):
            encode_line(line)

    def test_imm_out_of_range(self):
        for l in ["addi t0, t0, 5000", "addi t0, t0, -2049", "addi t0, t0, 2048",
                  "lw t0, 4096(sp)", "sw t0, -2049(sp)", "slli t0, t0, 32",
                  "slli t0, t0, -1", "lui t0, 0x100000"]:
            self.bad(l)

    def test_bad_register(self):
        for l in ["lw x32, 0(sp)", "add t0, t1, q9", "addi foo, t0, 1"]:
            self.bad(l)

    def test_operand_count(self):
        for l in ["add t0, t1", "addi t0, t1", "lw t0", "lui t0", "beq a0, a1"]:
            self.bad(l)

    def test_branch_range_and_odd(self):
        for l in ["beq a0, a1, 4096", "beq a0, a1, -4098", "beq a0, a1, 3"]:
            self.bad(l)

    def test_unknown(self):
        for l in ["fadd.s f0, f1, f2", "foo t0, t1"]:
            self.bad(l)


if __name__ == "__main__":
    unittest.main(verbosity=2)
