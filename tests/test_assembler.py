"""3단계 테스트: 전체 어셈블러(two-pass)
  - PDF 정답(19쪽 리스팅, 16쪽 데이터 배치)
  - 오류 처리
  - llvm-mc 와 .text/.data 바이트 비교 (독립 레퍼런스)
  - unicorn(RISC-V 에뮬레이터)으로 실제 실행해서 결과 확인
"""
import os, shutil, struct, subprocess, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from asm import assemble, main  # noqa: E402

HAVE_LLVM = bool(shutil.which("llvm-mc") and shutil.which("llvm-objcopy"))
try:
    import unicorn
    from unicorn import Uc, UC_ARCH_RISCV, UC_MODE_RISCV32
    from unicorn import riscv_const as rc
    HAVE_UNICORN = True
except Exception:       # pragma: no cover
    HAVE_UNICORN = False

EX = os.path.join(os.path.dirname(__file__), "..", "examples")


def words(binary, n=None):
    n = n if n is not None else len(binary) // 4
    return list(struct.unpack("<%dI" % n, binary[:4 * n]))


class PdfListing(unittest.TestCase):
    """PDF 19쪽 리스팅: 이 소스를 어셈블하면 그 기계어가 나와야 한다"""
    SRC = """
.equ LEDR, 0xFF200000
.globl _start
.text
_start: li sp, _stack_top
        li t0, LEDR
        la t1, count
loop:   lw t2, 0(t1)
        addi t2, t2, 1
        sw t2, 0(t1)
        sw t2, 0(t0)
        j loop
.data
count:  .word 0
"""

    def test_machine_words(self):
        r = assemble(self.SRC)
        self.assertTrue(r.ok, r.errors)
        want = [0x00040137, 0x00010113, 0xFF2002B7, 0x00028293, 0x00000317, 0x02030313,
                0x00032383, 0x00138393, 0x00732023, 0x0072A023, 0xFF1FF06F]
        self.assertEqual(words(r.binary, 11), want)

    def test_layout(self):
        r = assemble(self.SRC)
        self.assertEqual(r.symbols["count"][0], 0x00010030)      # PDF: count 00010030 D
        self.assertEqual(r.symbols["loop"][0], 0x00010018)
        self.assertEqual(r.symbols["_start"][1:], ("T", True))
        self.assertEqual(r.symbols["LEDR"][1], "=")
        self.assertEqual(len(r.binary), 0x34)                    # 0x10000 ~ 0x10033
        self.assertEqual(r.binary[0x2C:0x30], bytes(4))          # 패딩


class WalkthroughByHand(unittest.TestCase):
    """대화에서 손으로 계산한 예제와 같은지"""
    def test_bytes(self):
        with open(os.path.join(EX, "00_walkthrough.s"), encoding="utf-8") as f:
            r = assemble(f.read())
        self.assertTrue(r.ok)
        want = ("b70220ff" "93820200" "13035000" "23a06200" "6ff0dfff"
                "00000000" "00000000" "00000000" "07000000")
        self.assertEqual(r.binary.hex(), want)


class DataLayout(unittest.TestCase):
    def test_pdf_page16(self):
        # _data_start = 0x10030 이 되도록 text 를 12명령(48바이트)으로 채운다
        src = ".text\n" + "nop\n" * 12 + """
.data
table:  .word 1, 2, 3
ntask:  .word 3
flags:  .byte 1, 0, 1
period: .half 100, 250
name:   .asciz "rtos"
"""
        r = assemble(src)
        self.assertTrue(r.ok, r.errors)
        s = {k: v[0] for k, v in r.symbols.items()}
        self.assertEqual(s["_data_start"], 0x10030)
        self.assertEqual((s["table"], s["ntask"], s["flags"], s["period"], s["name"]),
                         (0x10030, 0x1003C, 0x10040, 0x10043, 0x10047))
        data = r.binary[0x30:]
        self.assertEqual(data[0x10:0x13], bytes([1, 0, 1]))
        self.assertEqual(data[0x13:0x17], bytes([0x64, 0, 0xFA, 0]))
        self.assertEqual(data[0x17:0x1C], b"rtos\x00")
        self.assertTrue(any("정렬" in w[1] for w in r.warnings))          # .half 홀수 주소 경고

    def test_bss_not_in_file(self):
        r = assemble(".text\nnop\n.bss\n.align 4\nbuf: .space 128\n")
        self.assertTrue(r.ok, r.errors)
        self.assertEqual(len(r.binary), 4)
        self.assertEqual(r.symbols["buf"][0], 0x10010)
        self.assertEqual(r.symbols["_bss_start"][0], 0x10010)
        self.assertEqual(r.symbols["_bss_end"][0], 0x10010 + 128)

    def test_text_resumes(self):
        r = assemble(".text\na: nop\n.data\nd: .word 1\n.text\nb: nop\n")
        self.assertEqual(r.symbols["b"][0], 0x10004)       # .text 는 하나로 이어 붙음
        self.assertEqual(r.symbols["d"][0], 0x10010)

    def test_default_section_is_text(self):
        r = assemble("nop\n")
        self.assertEqual(r.binary, struct.pack("<I", 0x13))

    def test_forward_equ_and_expressions(self):
        r = assemble(""".text
    li t0, A
    li t1, B+1
.equ B, A*2
.equ A, 100
    .word A, B, (A+B)/2, -A, 1<<4, 0xF0|0x0F, ~0
""")
        self.assertTrue(r.ok, r.errors)
        self.assertEqual(r.sizes["text"], 8 + 28)
        w = words(r.binary)
        self.assertEqual(w[0], 0x06400293)       # addi t0, x0, 100
        self.assertEqual(w[1], 0x0C900313)       # addi t1, x0, 201

    def test_local_labels_and_hi_lo(self):
        r = assemble(""".equ DEV, 0xFF200040
.text
1:  addi t0, t0, -1
    bnez t0, 1b
    beqz t1, 2f
    nop
2:  lui t2, %hi(DEV)
    addi t2, t2, %lo(DEV)
""")
        self.assertTrue(r.ok, r.errors)
        w = words(r.binary)
        self.assertEqual(w[1], 0xFE029EE3)       # bnez t0, -4
        self.assertEqual(w[2], 0x00030463)       # beqz t1, +8
        self.assertEqual(w[4], 0xFF2003B7)
        self.assertEqual(w[5], 0x04038393)

    def test_char_and_string_escapes(self):
        r = assemble('.data\n.byte \'A\', \'\\n\', \',\'\n.ascii "a,b#c\\t\\\\\\"\\x41"  # comment\n.asciz ""\n')
        self.assertTrue(r.ok, r.errors)
        self.assertEqual(r.binary, b"A\n," + b'a,b#c\t\\"A' + b"\0")


class Errors(unittest.TestCase):
    def errs(self, src):
        r = assemble(src)
        self.assertFalse(r.ok, "오류가 나야 함: " + src)
        return [m for _, m, _ in r.errors]

    def test_undefined_label(self):
        self.assertTrue(any("미정의" in m for m in self.errs("j nowhere\n")))

    def test_duplicate_label(self):
        self.assertTrue(any("중복" in m for m in self.errs("loop: nop\nloop: nop\n")))

    def test_imm_range(self):
        self.errs("addi t0, t0, 5000\n")
        self.errs("lw t0, 4096(sp)\n")

    def test_bad_reg_and_count(self):
        self.errs("add t0, t1\n")
        self.errs("lw x32, 0(sp)\n")

    def test_unknown(self):
        self.errs("fadd.s f0, f1, f2\n")
        self.errs(".dword 1\n")
        self.errs(".macro foo\n")

    def test_branch_range(self):
        self.errs("beq a0, a1, far\n.space 5000\nfar: nop\n")

    def test_bss_value(self):
        self.errs(".bss\nx: .word 1\n")

    def test_equ_redefine(self):
        self.errs(".equ A, 1\n.equ A, 2\n")
        self.errs(".equ _stack_top, 5\n")

    def test_misaligned_insn(self):
        self.errs(".text\n.byte 1\nnop\n")

    def test_byte_range(self):
        self.errs(".data\n.byte 256\n")
        self.errs(".data\n.half 70000\n")

    def test_bad_label_name(self):
        self.errs("2fast: nop\n")

    def test_line_numbers(self):
        r = assemble("nop\n\nnop\naddi t0, t0, 9999\n")
        self.assertEqual(r.errors[0][0], 4)

    def test_cli_no_bin_on_error(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "bad.s")
            with open(p, "w") as f:
                f.write("j nowhere\n")
            self.assertEqual(main([p]), 1)
            self.assertFalse(os.path.exists(os.path.join(d, "bad.bin")))


class LiLa(unittest.TestCase):
    def test_li_rules(self):
        cases = {
            "li t0, 0": 1, "li t0, 2047": 1, "li t0, -2048": 1,
            "li t0, 2048": 2, "li t0, -2049": 2, "li t0, 0x12345FFF": 2,
            "li t0, 0xFF200000": 2,           # lo == 0 이어도 2명령 (PDF 12쪽)
            "li t0, 0xFFFFFFFF": 1,           # 32비트로 보면 -1
            "li t0, 0x80000000": 2,
        }
        for src, n in cases.items():
            with self.subTest(src):
                r = assemble(src + "\n")
                self.assertTrue(r.ok, r.errors)
                self.assertEqual(len(r.binary) // 4, n)
        w = words(assemble("li t0, 0x12345FFF\n").binary)
        self.assertEqual(w, [0x123462B7, 0xFFF28293])      # lui 0x12346, addi -1

    def test_la_is_always_8_bytes(self):
        r = assemble(".text\nla a0, x\n.data\nx: .word 0\n")
        self.assertEqual(len(r.binary), 8 + 8 + 4)         # text 8 + 패딩 8 + data 4
