"""1단계 테스트: PDF 에 적힌 정답값과, 독립 레퍼런스(llvm-mc)와 비교한다."""
import os
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from asm import (AsmError, encode_b, encode_i, encode_j, encode_line,  # noqa: E402
                 encode_s, encode_u, reg)


class PdfAnswers(unittest.TestCase):
    """PDF 8쪽, 9쪽에 적힌 값"""

    def test_sw_t0_8_sp(self):                      # PDF 8쪽
        # sw t0, 8(sp): rs2=t0(5), rs1=sp(2), imm=8, funct3=010, opcode=0100011
        self.assertEqual(encode_s(8, reg("t0"), reg("sp"), 0b010, 0b0100011), 0x00512423)

    def test_beq_plus_8(self):                      # PDF 8쪽
        self.assertEqual(encode_b(8, reg("a1"), reg("a0"), 0b000, 0b1100011), 0x00B50463)

    def test_lui_ledr(self):                        # PDF 19쪽 리스팅
        self.assertEqual(encode_u(0xFF200, reg("t0"), 0b0110111), 0xFF2002B7)

    def test_addi_nop(self):                        # PDF 11쪽: nop = 0x00000013
        self.assertEqual(encode_i(0, 0, 0b000, 0, 0b0010011), 0x00000013)

    def test_j_minus_16(self):                      # PDF 19쪽 리스팅 'j loop'
        self.assertEqual(encode_j(-16, 0), 0xFF1FF06F)


class Ranges(unittest.TestCase):
    def test_branch_odd(self):
        with self.assertRaises(AsmError):
            encode_b(3, 0, 0, 0, 0b1100011)

    def test_branch_far(self):
        with self.assertRaises(AsmError):
            encode_b(4096, 0, 0, 0, 0b1100011)

    def test_bad_register(self):
        with self.assertRaises(AsmError):
            reg("x32")


@unittest.skipUnless(shutil.which("llvm-mc"), "llvm-mc 없음")
class AgainstLlvm(unittest.TestCase):
    """R-type 18개를 llvm-mc 결과와 비교 (독립 레퍼런스)."""

    def llvm_word(self, src):
        out = subprocess.run(
            ["llvm-mc", "-triple=riscv32", "-mattr=+m", "-show-encoding"],
            input=src + "\n", capture_output=True, text=True, check=True).stdout
        b = out.split("encoding: [")[1].split("]")[0].split(",")
        return int.from_bytes(bytes(int(x, 16) for x in b), "little")

    def test_all_r_type(self):
        from asm import R_TABLE
        for name in R_TABLE:
            src = f"{name} t0, a0, a1"
            with self.subTest(src):
                self.assertEqual(encode_line(src), self.llvm_word(src))


if __name__ == "__main__":
    unittest.main(verbosity=2)
