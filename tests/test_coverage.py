"""커버리지 테스트: PDF 가 요구한 항목을 하나도 빠짐없이 센다.

SPEC_* 목록은 asm.py 를 보지 않고 PDF(4쪽, 6~10쪽, 11쪽, 14~17쪽)에서 옮겨 적은 것이다.
  - 실제 명령 56개: 어셈블이 되고, 그 기계어를 llvm 디코더가 '진짜 그 명령'으로 읽는지 확인
  - 가상 명령 20개: 어떤 실제 명령으로 바뀌는지(llvm 디코더 기준) 확인
  - 지시어: 한 번씩 써서 어셈블이 되고 바이트가 맞는지 확인
목록의 개수도 assert 해서, 항목을 빼먹으면 이 테스트가 먼저 실패한다."""
import os, re, shutil, subprocess, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from asm import assemble  # noqa: E402

HAVE = bool(shutil.which("llvm-mc"))

# (이름, 예제 한 줄)  -- 분기/jal 은 라벨 L 이 바로 뒤에 있다고 가정
SPEC_REAL = [
    # R-type 18 (정수 10 + M 8)
    ("add", "add t0, a0, a1"), ("sub", "sub t0, a0, a1"), ("sll", "sll t0, a0, a1"),
    ("slt", "slt t0, a0, a1"), ("sltu", "sltu t0, a0, a1"), ("xor", "xor t0, a0, a1"),
    ("srl", "srl t0, a0, a1"), ("sra", "sra t0, a0, a1"), ("or", "or t0, a0, a1"),
    ("and", "and t0, a0, a1"),
    ("mul", "mul t0, a0, a1"), ("mulh", "mulh t0, a0, a1"), ("mulhsu", "mulhsu t0, a0, a1"),
    ("mulhu", "mulhu t0, a0, a1"), ("div", "div t0, a0, a1"), ("divu", "divu t0, a0, a1"),
    ("rem", "rem t0, a0, a1"), ("remu", "remu t0, a0, a1"),
    # I-type 15 (연산 9 + 로드 5 + jalr)
    ("addi", "addi t0, a0, -5"), ("slti", "slti t0, a0, -5"), ("sltiu", "sltiu t0, a0, 5"),
    ("xori", "xori t0, a0, 5"), ("ori", "ori t0, a0, 5"), ("andi", "andi t0, a0, 5"),
    ("slli", "slli t0, a0, 5"), ("srli", "srli t0, a0, 5"), ("srai", "srai t0, a0, 5"),
    ("lb", "lb t0, 4(a0)"), ("lh", "lh t0, 4(a0)"), ("lw", "lw t0, 4(a0)"),
    ("lbu", "lbu t0, 4(a0)"), ("lhu", "lhu t0, 4(a0)"), ("jalr", "jalr ra, 4(a0)"),
    # S-type 3
    ("sb", "sb t0, 4(a0)"), ("sh", "sh t0, 4(a0)"), ("sw", "sw t0, 4(a0)"),
    # B-type 6
    ("beq", "beq a0, a1, L"), ("bne", "bne a0, a1, L"), ("blt", "blt a0, a1, L"),
    ("bge", "bge a0, a1, L"), ("bltu", "bltu a0, a1, L"), ("bgeu", "bgeu a0, a1, L"),
    # U-type 2, J-type 1
    ("lui", "lui t0, 0x12345"), ("auipc", "auipc t0, 0x12345"), ("jal", "jal ra, L"),
    # 시스템 3
    ("ecall", "ecall"), ("ebreak", "ebreak"), ("fence", "fence"),
    # CSR 6 + 특권 2
    ("csrrw", "csrrw t0, mtvec, a0"), ("csrrs", "csrrs t0, mstatus, a0"),
    ("csrrc", "csrrc t0, mie, a0"), ("csrrwi", "csrrwi t0, mscratch, 31"),
    ("csrrsi", "csrrsi t0, mstatus, 8"), ("csrrci", "csrrci t0, mstatus, 8"),
    ("mret", "mret"), ("wfi", "wfi"),
]

# (가상 명령, 예제, 바뀌어야 하는 실제 명령 이름 목록)
SPEC_PSEUDO = [
    ("li", "li t0, 5", ["addi"]), ("li", "li t0, 0x12345678", ["lui", "addi"]),
    ("la", "la t0, L", ["auipc", "addi"]),
    ("mv", "mv t0, a0", ["addi"]), ("nop", "nop", ["addi"]),
    ("not", "not t0, a0", ["xori"]), ("neg", "neg t0, a0", ["sub"]),
    ("j", "j L", ["jal"]), ("jr", "jr a0", ["jalr"]), ("call", "call L", ["jal"]),
    ("jal", "jal L", ["jal"]), ("ret", "ret", ["jalr"]),
    ("beqz", "beqz a0, L", ["beq"]), ("bnez", "bnez a0, L", ["bne"]),
    ("bgt", "bgt a0, a1, L", ["blt"]), ("ble", "ble a0, a1, L", ["bge"]),
    ("bgtu", "bgtu a0, a1, L", ["bltu"]), ("bleu", "bleu a0, a1, L", ["bgeu"]),
    ("csrr", "csrr t0, mepc", ["csrrs"]), ("csrw", "csrw mtvec, t0", ["csrrw"]),
    ("csrsi", "csrsi mstatus, 8", ["csrrsi"]), ("csrci", "csrci mstatus, 8", ["csrrci"]),
]

CSR_NAMES = {"mstatus": 0x300, "mie": 0x304, "mtvec": 0x305, "mscratch": 0x340, "mepc": 0x341,
             "mcause": 0x342, "mtval": 0x343, "mip": 0x344, "mhartid": 0xF14}

# 지시어: (이름, 소스, 기대 파일 내용(hex) 또는 None)
SPEC_DIRECTIVES = [
    (".text", ".text\nnop\n", "13000000"),
    (".data", ".data\n.byte 7\n", "07"),
    (".bss", ".text\nnop\n.bss\nb: .space 8\n", "13000000"),
    (".globl", ".globl _start\n_start: nop\n", "13000000"),
    (".global", ".global _start\n_start: nop\n", "13000000"),
    (".equ", ".equ N, 3\n.data\n.byte N\n", "03"),
    (".byte", ".data\n.byte 1, -1, 255, 'A'\n", "01ffff41"),
    (".half", ".data\n.half 1, -2, 65535\n", "0100feffffff"),
    (".word", ".data\n.word 1, -1, 0x12345678\n", "01000000ffffffff78563412"),
    (".ascii", '.data\n.ascii "ab"\n', "6162"),
    (".asciz", '.data\n.asciz "ab"\n', "616200"),
    (".space", ".data\n.space 3\n.byte 9\n", "00000009"),
    (".align", ".data\n.byte 1\n.align 2\n.byte 2\n", "0100000002"),
]


def mnemonics(words):
    """워드 목록을 llvm 으로 디스어셈블(별칭 없이)해서 이름 목록을 돌려준다"""
    text = "\n".join(" ".join(f"0x{(w >> (8 * i)) & 0xFF:02x}" for i in range(4)) for w in words)
    p = subprocess.run(["llvm-mc", "--disassemble", "-triple=riscv32", "-mattr=+m", "-M", "no-aliases"],
                       input=text, capture_output=True, text=True)
    out = [m.group(1) for m in (re.match(r"\s+([a-z][a-z0-9._]*)\b", l) for l in p.stdout.splitlines()) if m]
    return out


def words_of(r, n=None):
    import struct
    b = r.binary[:r.sizes["text"]]
    return list(struct.unpack("<%dI" % (len(b) // 4), b))


class Counts(unittest.TestCase):
    """PDF 에 적힌 개수와 이 파일의 목록이 같은지"""
    def test_counts(self):
        self.assertEqual(len(SPEC_REAL), 56)                       # PDF 4쪽: CPU 명령 56개
        self.assertEqual(len({n for n, _ in SPEC_REAL}), 56)       # 중복 없음
        names = {n for n, _, _ in SPEC_PSEUDO}
        # PDF 4쪽 표지는 "가상 명령 20개"라 하지만 11쪽 표에 실제로 적힌 이름은 21개
        # (li la mv nop not neg j jr jal call ret beqz bnez bgt ble bgtu bleu csrr csrw csrsi csrci).
        # 표의 21개를 모두 구현해 두면 20개 어느 쪽으로 세어도 빠지지 않는다.
        self.assertEqual(len(names), 21)
        self.assertEqual(len(CSR_NAMES), 9)                        # PDF 10쪽: CSR 이름 9개


@unittest.skipUnless(HAVE, "llvm-mc 없음")
class RealInstructions(unittest.TestCase):
    def test_each_of_56(self):
        for name, line in SPEC_REAL:
            with self.subTest(name):
                src = f"{line}\nL: nop\n" if " L" in line or line.endswith("L") else line + "\n"
                r = assemble(src)
                self.assertTrue(r.ok, r.errors)
                first = words_of(r)[0]
                self.assertEqual(mnemonics([first]), [name], f"{line} -> {first:08X}")

    def test_fixed_encodings(self):
        for line, w in [("ecall", 0x73), ("ebreak", 0x00100073), ("fence", 0x0FF0000F),
                        ("mret", 0x30200073), ("wfi", 0x10500073), ("nop", 0x13)]:
            self.assertEqual(words_of(assemble(line + "\n"))[0], w, line)

    def test_csr_names_and_numbers(self):
        for name, num in CSR_NAMES.items():
            w = words_of(assemble(f"csrrs t0, {name}, zero\n"))[0]
            self.assertEqual(w >> 20, num, name)
        self.assertEqual(words_of(assemble("csrrs t0, 0xB00, zero\n"))[0] >> 20, 0xB00)   # 숫자 직접
        self.assertFalse(assemble("csrrs t0, nosuchcsr, zero\n").ok)


@unittest.skipUnless(HAVE, "llvm-mc 없음")
class PseudoInstructions(unittest.TestCase):
    def test_each_of_20(self):
        for name, line, expect in SPEC_PSEUDO:
            with self.subTest(line):
                r = assemble(f"{line}\nL: nop\n")
                self.assertTrue(r.ok, r.errors)
                ws = words_of(r)
                self.assertEqual(mnemonics(ws[:len(expect)]), expect, line)
                self.assertEqual(len(ws), len(expect) + 1, "예상한 명령 개수와 다름: " + line)


class Directives(unittest.TestCase):
    def test_each_directive(self):
        for name, src, want in SPEC_DIRECTIVES:
            with self.subTest(name):
                r = assemble(src)
                self.assertTrue(r.ok, r.errors)
                got = r.binary
                if name == ".data":
                    pass
                self.assertEqual(got.hex() if name not in (".data", ".byte", ".half", ".word", ".ascii",
                                                           ".asciz", ".space", ".align", ".equ") else got.hex(),
                                 want)

    def test_text_start_and_bss_not_in_file(self):
        r = assemble(".text\nnop\n.bss\nb: .space 8\n")
        self.assertEqual(len(r.binary), 4)
        self.assertEqual(r.symbols["b"][1], "B")


class Predefined(unittest.TestCase):
    def test_five_symbols(self):
        r = assemble(".text\nnop\n.data\nd: .word 1\n.bss\nb: .space 4\n")
        s = {k: v[0] for k, v in r.symbols.items()}
        self.assertEqual(s["TEXT_START"], 0x00010000)
        self.assertEqual(s["_data_start"], 0x00010010)
        self.assertEqual(s["_bss_start"], 0x00010020)
        self.assertEqual(s["_bss_end"], 0x00010024)
        self.assertEqual(s["_stack_top"], 0x00040000)
        # 소스에서 라벨처럼 쓸 수 있다 (la / li / .word)
        r = assemble("la a0, _data_start\nli a1, _stack_top\n.data\nw: .word _bss_start, TEXT_START\n")
        self.assertTrue(r.ok, r.errors)


class Unsupported(unittest.TestCase):
    """PDF 18쪽 '구현하지 않아도 되는 것'은 오류로 알려야 한다 (조용히 틀린 결과를 내면 안 됨)"""
    def test_error_not_silent(self):
        for line in ["fadd.s f0, f1, f2", "lr.w t0, (a0)", "c.addi t0, 1", "fence.i", "sret",
                     "sfence.vma", ".dword 1", ".float 1.0", ".org 0x100", ".include \"x\"",
                     ".macro m", ".comm x, 4", ".type f, @function"]:
            with self.subTest(line):
                r = assemble(line + "\n")
                self.assertFalse(r.ok, line)
                self.assertTrue(any("지원하지 않는" in m for _, m, _ in r.errors), r.errors)


if __name__ == "__main__":
    unittest.main(verbosity=2)
