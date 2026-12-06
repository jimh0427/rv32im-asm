"""독립 레퍼런스와의 교차 검증
  1) llvm-mc: 같은 소스를 어셈블해 .text/.data 바이트가 같은지
  2) unicorn : 어셈블한 .bin 을 0x00010000 에 올려 실제로 실행하고 결과를 확인
"""
import os, shutil, struct, subprocess, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from asm import assemble  # noqa: E402

HAVE_LLVM = bool(shutil.which("llvm-mc") and shutil.which("llvm-objcopy"))
try:
    from unicorn import Uc, UC_ARCH_RISCV, UC_MODE_RISCV32
    from unicorn import riscv_const as rc
    HAVE_UNICORN = True
except Exception:
    HAVE_UNICORN = False


def llvm_section(src, section):
    with tempfile.TemporaryDirectory() as d:
        o, b = os.path.join(d, "a.o"), os.path.join(d, "a.bin")
        subprocess.run(["llvm-mc", "-triple=riscv32", "-mattr=+m", "-filetype=obj", "-o", o],
                       input=src, text=True, check=True, capture_output=True)
        subprocess.run(["llvm-objcopy", "-O", "binary", "-j", section, o, b], check=True)
        with open(b, "rb") as f:
            return f.read()


# li 큰 값 / la / call 은 llvm 과 확장 방식이 달라서(PDF 규칙) 여기서 제외하고 unicorn 으로 본다.
TEXT_SRC = """
.text
start:
    add t0, t1, t2
    sub a0, a1, a2
    mulh a0, a1, a2
    remu s1, s2, s3
    addi sp, sp, -16
    slli t0, t1, 31
    srai t0, t1, 7
    lw ra, 12(sp)
    lbu t0, (a0)
    sh t1, -2(a0)
    sw t2, 8(sp)
    lui t0, 0xFF200
    auipc t1, 0x12345
    beq a0, a1, fwd
    bne a0, a1, start
    blt a0, a1, fwd
    bge a0, a1, start
    bltu a0, a1, fwd
    bgeu a0, a1, start
    beqz a0, fwd
    bnez a0, start
    bltz a0, fwd
    bgez a0, start
    blez a0, fwd
    bgtz a0, start
    bgt a0, a1, fwd
    ble a0, a1, start
    bgtu a0, a1, fwd
    bleu a0, a1, start
    jal ra, fwd
    jal fwd
    j fwd
    j start
    jr ra
    jalr t0
    jalr ra, 4(t0)
    ret
    mv a0, a1
    not a0, a1
    neg a0, a1
    seqz a0, a1
    snez a0, a1
    sltz a0, a1
    sgtz a0, a1
    nop
    li t0, 5
    li t0, -2048
    li t0, 2047
    csrrw x0, mtvec, t0
    csrrs t1, mstatus, t0
    csrrc t1, mie, t0
    csrrwi t1, mscratch, 31
    csrrsi x0, mstatus, 8
    csrrci x0, mstatus, 8
    csrr t0, mepc
    csrw mtvec, t0
    csrs mie, t0
    csrc mie, t0
    csrsi mstatus, 8
    csrci mstatus, 8
    csrwi mscratch, 3
    csrr a0, mhartid
    mret
    wfi
    ecall
    ebreak
    fence
fwd:
    nop
"""

DATA_SRC = """
.data
a:  .byte 1, -1, 255, 'A', '\\n'
b:  .half 100, 250, -2, 65535
    .align 2
c:  .word 0x12345678, -1, 0xFFFFFFFF, 7
d:  .asciz "hello, world"
e:  .ascii "ab\\tc\\\\d\\"e\\0f"
    .align 3
f:  .space 5
    .space 3, 0xAB
    .byte 9
    .balign 4
    .word 1+2*3
"""


@unittest.skipUnless(HAVE_LLVM, "llvm-mc 없음")
class LlvmCross(unittest.TestCase):
    def test_text_bytes(self):
        r = assemble(TEXT_SRC)
        self.assertTrue(r.ok, r.errors)
        ref = llvm_section(TEXT_SRC, ".text")
        mine = r.binary[:r.sizes["text"]]
        self.assertEqual(len(mine), len(ref))
        diffs = [(i * 4, struct.unpack_from("<I", mine, i * 4)[0], struct.unpack_from("<I", ref, i * 4)[0])
                 for i in range(len(ref) // 4)
                 if mine[i * 4:i * 4 + 4] != ref[i * 4:i * 4 + 4]]
        self.assertEqual(diffs, [], "처음 다른 곳(오프셋, 내 값, llvm 값)")

    def test_data_bytes(self):
        r = assemble(DATA_SRC)
        self.assertTrue(r.ok, r.errors)
        ref = llvm_section(DATA_SRC, ".data")
        self.assertEqual(r.binary, ref)       # text 가 비어 있으니 파일 = data


def run_program(src, regs=(), mem=(), max_steps=200000):
    """src 를 어셈블해 0x10000 에서 실행. 'done:' 라벨에 도착하면 멈춘다.
    regs: 읽을 레지스터 번호 목록, mem: (주소, 길이) 목록."""
    r = assemble(src)
    assert r.ok, r.errors
    uc = Uc(UC_ARCH_RISCV, UC_MODE_RISCV32)
    uc.mem_map(0, 0x100000)
    uc.mem_write(0x10000, r.binary)
    done = r.symbols["done"][0]
    uc.emu_start(0x10000, done, count=max_steps)
    rv = {n: uc.reg_read(getattr(rc, f"UC_RISCV_REG_X{n}")) for n in regs}
    mv = {a: bytes(uc.mem_read(a, n)) for a, n in mem}
    return r, rv, mv


def s32(v):
    v &= 0xFFFFFFFF
    return v - (1 << 32) if v & 0x80000000 else v


@unittest.skipUnless(HAVE_UNICORN, "unicorn 없음")
class Execute(unittest.TestCase):
    def test_li_values(self):
        vals = [0, 1, -1, 2047, 2048, -2048, -2049, 0x7FF, 0x800, 0xFFF, 0x1000, 0x12345FFF,
                0x12345800, 0xFF200000, 0x7FFFFFFF, 0x80000000, 0xFFFFFFFF, -0x80000000]
        src = ".text\n"
        for i, v in enumerate(vals[:15]):          # t0..t6, a0..a7 중 15개
            reg = ["t0", "t1", "t2", "t3", "t4", "t5", "t6", "a0", "a1", "a2", "a3", "a4",
                   "a5", "a6", "a7"][i]
            src += f"li {reg}, {v}\n"
        src += "done: j done\n"
        order = [5, 6, 7, 28, 29, 30, 31, 10, 11, 12, 13, 14, 15, 16, 17]
        _, rv, _ = run_program(src, order)
        for v, n in zip(vals[:15], order):
            self.assertEqual(rv[n], v & 0xFFFFFFFF, f"li x{n}, {v}")
        # 나머지 값은 한 번 더
        src = ".text\n" + "".join(f"li t0, {v}\nmv a{i}, t0\n" for i, v in enumerate(vals[15:])) + "done: j done\n"
        _, rv, _ = run_program(src, [10, 11, 12])
        for i, v in enumerate(vals[15:]):
            self.assertEqual(rv[10 + i], v & 0xFFFFFFFF)

    def test_loop_sum_and_data(self):
        src = """
.equ N, 10
.text
_start: li sp, _stack_top
        li t0, 0
        li t1, 1
        li t2, N
loop:   add t0, t0, t1
        addi t1, t1, 1
        ble t1, t2, loop
        la a0, result
        sw t0, 0(a0)
        lw a1, 0(a0)
        la a2, msg
        lbu a3, 1(a2)
done:   j done
.data
result: .word 0
msg:    .asciz "hello"
"""
        r, rv, mv = run_program(src, [5, 11, 13], [(0, 0)])
        self.assertEqual(rv[5], 55)
        self.assertEqual(rv[11], 55)
        self.assertEqual(rv[13], ord("e"))

    def test_call_ret_stack(self):
        src = """
.text
_start: li sp, _stack_top
        li a0, 6
        call fact
        mv s1, a0
        j done
fact:   addi sp, sp, -8
        sw ra, 4(sp)
        sw a0, 0(sp)
        li t0, 1
        ble a0, t0, base
        addi a0, a0, -1
        call fact
        lw t1, 0(sp)
        mul a0, a0, t1
        j out
base:   li a0, 1
out:    lw ra, 4(sp)
        addi sp, sp, 8
        ret
done:   j done
"""
        _, rv, _ = run_program(src, [9, 2])
        self.assertEqual(rv[9], 720)
        self.assertEqual(rv[2], 0x40000)

    def test_m_extension(self):
        def ref(op, a, b):
            A, B = s32(a), s32(b)
            ua, ub = a & 0xFFFFFFFF, b & 0xFFFFFFFF
            if op == "mul":    return (A * B) & 0xFFFFFFFF
            if op == "mulh":   return ((A * B) >> 32) & 0xFFFFFFFF
            if op == "mulhsu": return ((A * ub) >> 32) & 0xFFFFFFFF
            if op == "mulhu":  return ((ua * ub) >> 32) & 0xFFFFFFFF
            if op == "div":
                if B == 0: return 0xFFFFFFFF
                if A == -(1 << 31) and B == -1: return 0x80000000
                q = abs(A) // abs(B); q = q if (A < 0) == (B < 0) else -q
                return q & 0xFFFFFFFF
            if op == "divu":  return 0xFFFFFFFF if ub == 0 else ua // ub
            if op == "rem":
                if B == 0: return ua
                if A == -(1 << 31) and B == -1: return 0
                q = abs(A) // abs(B); q = q if (A < 0) == (B < 0) else -q
                return (A - q * B) & 0xFFFFFFFF
            if op == "remu":  return ua if ub == 0 else ua % ub
        pairs = [(-7, 2), (7, -2), (-7, -2), (0x80000000, -1), (5, 0), (0xFFFFFFFF, 0xFFFFFFFF),
                 (123456789, 1000), (-123456789, 1000)]
        for op in ["mul", "mulh", "mulhsu", "mulhu", "div", "divu", "rem", "remu"]:
            for a, b in pairs:
                with self.subTest(f"{op} {a} {b}"):
                    src = f".text\nli t0, {a}\nli t1, {b}\n{op} a0, t0, t1\ndone: j done\n"
                    _, rv, _ = run_program(src, [10])
                    self.assertEqual(rv[10], ref(op, a, b))

    def test_load_store_widths(self):
        src = """
.text
_start: la t0, buf
        li t1, 0x8081F2F3
        sw t1, 0(t0)
        lb  a0, 0(t0)
        lbu a1, 0(t0)
        lh  a2, 2(t0)
        lhu a3, 2(t0)
        li t2, 0x1234
        sh t2, 4(t0)
        sb t2, 6(t0)
        lw a4, 4(t0)
done:   j done
.data
buf:    .word 0, 0
"""
        _, rv, _ = run_program(src, [10, 11, 12, 13, 14])
        self.assertEqual(rv[10], 0xFFFFFFF3)      # lb 0xF3 부호 확장
        self.assertEqual(rv[11], 0xF3)
        self.assertEqual(rv[12], 0xFFFF8081)      # lh 0x8081 부호 확장
        self.assertEqual(rv[13], 0x8081)
        self.assertEqual(rv[14], 0x00341234)

    def test_branch_directions_and_slt(self):
        src = """
.text
        li a0, -1
        li a1, 1
        li s0, 0
        blt a0, a1, L1      # 부호 비교: -1 < 1 → 점프
        addi s0, s0, 100
L1:     bltu a0, a1, L2     # 무부호 비교: 0xFFFFFFFF < 1 아님 → 점프 안 함
        addi s0, s0, 1
L2:     bgt a1, a0, L3      # 1 > -1 → 점프
        addi s0, s0, 100
L3:     slt s1, a0, a1
        sltu s2, a0, a1
        sltiu s3, a1, -1
        seqz s4, zero
        snez s5, a1
done:   j done
"""
        _, rv, _ = run_program(src, [8, 9, 18, 19, 20, 21])
        self.assertEqual(rv[8], 1)
        self.assertEqual((rv[9], rv[18], rv[19], rv[20], rv[21]), (1, 0, 1, 1, 1))


if __name__ == "__main__":
    unittest.main(verbosity=2)
