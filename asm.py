#!/usr/bin/env python3
"""RV32IM 어셈블러 (two-pass, 단일 파일)

사용법:  python asm.py prog.s [-o prog.bin] [-l prog.lst] [--no-lst]

구조 (위에서 아래 순서)
  1. 표        레지스터, CSR 이름, 명령 표
  2. 인코더     encode_r/i/s/b/u/j : 필드 -> 32비트 정수
  3. 수식       숫자, 심볼, + - * / % << >> & | ^ ~ ( ), %hi %lo, 지역 라벨 1b/1f
  4. 명령 변환   encode_insn(): 한 문장(가상 명령 포함) -> 32비트 워드 목록
  5. 어셈블러    Assembler: 파싱 -> equ 사전 훑기 -> Pass 1 -> 배치 -> Pass 2 -> 출력
  6. main       명령줄 처리

심볼은 두 테이블에 따로 둔다.
  consts : .equ 와 미리 정의된 심볼. 이름 -> 정수 (영역 배치와 무관)
  labels : 라벨. 이름 -> (영역, 영역 안 오프셋). 배치 후 절대 주소로 바꿔 쓴다.
"""
import argparse
import os
import re
import struct
import sys

TEXT_START = 0x00010000
STACK_TOP = 0x00040000
MASK32 = 0xFFFFFFFF
RESERVED = {"TEXT_START", "_data_start", "_bss_start", "_bss_end", "_stack_top"}


# ================================================================ 1. 표
ABI_NAMES = [
    "zero", "ra", "sp", "gp", "tp", "t0", "t1", "t2",   # x0 ~ x7
    "s0",   "s1", "a0", "a1", "a2", "a3", "a4", "a5",   # x8 ~ x15
    "a6",   "a7", "s2", "s3", "s4", "s5", "s6", "s7",   # x16 ~ x23
    "s8",   "s9", "s10", "s11", "t3", "t4", "t5", "t6", # x24 ~ x31
]
REGS = {f"x{i}": i for i in range(32)}
REGS.update({name: i for i, name in enumerate(ABI_NAMES)})
REGS["fp"] = 8  # fp 는 s0 의 다른 이름

CSR_NAMES = {
    "mstatus": 0x300, "mie": 0x304, "mtvec": 0x305, "mscratch": 0x340,
    "mepc": 0x341, "mcause": 0x342, "mtval": 0x343, "mip": 0x344, "mhartid": 0xF14,
    # 아래는 PDF 밖의 덤(자주 쓰는 것)
    "misa": 0x301, "mcycle": 0xB00, "minstret": 0xB02, "mcycleh": 0xB80,
    "minstreth": 0xB82, "mvendorid": 0xF11, "marchid": 0xF12, "mimpid": 0xF13,
}


class AsmError(Exception):
    """어셈블 중 발견한 오류. 줄 번호는 호출한 쪽에서 붙인다."""


class Unresolved(AsmError):
    """지금은 값을 알 수 없음 (Pass 1 에서 아직 모르는 심볼 등)."""


def reg(name):
    n = REGS.get(name.strip().lower())
    if n is None:
        raise AsmError(f"잘못된 레지스터: '{name}'")
    return n


def sign12(v):
    return ((v & 0xFFF) ^ 0x800) - 0x800


def sign32(v):
    v &= MASK32
    return v - (1 << 32) if v & 0x80000000 else v


def hi20(v):
    """addi 의 imm 이 부호 있는 12비트라서, 하위 12비트가 0x800 이상이면 상위에 1을 더한다."""
    return ((v + 0x800) >> 12) & 0xFFFFF


def check_range(value, lo, hi, what):
    if not lo <= value <= hi:
        raise AsmError(f"{what} 범위 초과: {value} (허용 {lo} ~ {hi})")
    return value


# ================================================================ 2. 인코더
def encode_r(funct7, rs2, rs1, funct3, rd, opcode):
    return (funct7 << 25) | (rs2 << 20) | (rs1 << 15) | (funct3 << 12) | (rd << 7) | opcode


def encode_i(imm, rs1, funct3, rd, opcode):
    return ((imm & 0xFFF) << 20) | (rs1 << 15) | (funct3 << 12) | (rd << 7) | opcode


def encode_s(imm, rs2, rs1, funct3, opcode):
    # imm[11:5] -> 31..25,  imm[4:0] -> 11..7
    return (((imm >> 5) & 0x7F) << 25) | (rs2 << 20) | (rs1 << 15) \
        | (funct3 << 12) | ((imm & 0x1F) << 7) | opcode


def encode_b(offset, rs2, rs1, funct3, opcode):
    # offset = 분기 대상 - 이 명령의 주소. 2바이트 단위라 bit0 은 저장하지 않는다.
    if offset % 2:
        raise AsmError(f"분기 오프셋이 홀수: {offset}")
    if not -4096 <= offset <= 4094:
        raise AsmError(f"분기 거리 초과(±4KiB): {offset}")
    return (((offset >> 12) & 0x1) << 31) | (((offset >> 5) & 0x3F) << 25) \
        | (rs2 << 20) | (rs1 << 15) | (funct3 << 12) \
        | (((offset >> 1) & 0xF) << 8) | (((offset >> 11) & 0x1) << 7) | opcode


def encode_u(imm20, rd, opcode):
    return ((imm20 & 0xFFFFF) << 12) | (rd << 7) | opcode


def encode_j(offset, rd, opcode=0b1101111):
    if offset % 2:
        raise AsmError(f"jal 오프셋이 홀수: {offset}")
    if not -(1 << 20) <= offset <= (1 << 20) - 2:
        raise AsmError(f"jal 거리 초과(±1MiB): {offset}")
    return (((offset >> 20) & 0x1) << 31) | (((offset >> 1) & 0x3FF) << 21) \
        | (((offset >> 11) & 0x1) << 20) | (((offset >> 12) & 0xFF) << 12) \
        | (rd << 7) | opcode


# ---------------------------------------------------------------- 명령 표
OP_R = 0b0110011
R_TABLE = {   # 이름 -> (funct7, funct3)
    "add":    (0b0000000, 0b000), "sub":    (0b0100000, 0b000),
    "sll":    (0b0000000, 0b001), "slt":    (0b0000000, 0b010),
    "sltu":   (0b0000000, 0b011), "xor":    (0b0000000, 0b100),
    "srl":    (0b0000000, 0b101), "sra":    (0b0100000, 0b101),
    "or":     (0b0000000, 0b110), "and":    (0b0000000, 0b111),
    # M 확장: funct7 = 0000001 만 다르다
    "mul":    (0b0000001, 0b000), "mulh":   (0b0000001, 0b001),
    "mulhsu": (0b0000001, 0b010), "mulhu":  (0b0000001, 0b011),
    "div":    (0b0000001, 0b100), "divu":   (0b0000001, 0b101),
    "rem":    (0b0000001, 0b110), "remu":   (0b0000001, 0b111),
}

OP_IMM, OP_LOAD, OP_STORE, OP_BRANCH = 0b0010011, 0b0000011, 0b0100011, 0b1100011
OP_LUI, OP_AUIPC, OP_JALR, OP_JAL = 0b0110111, 0b0010111, 0b1100111, 0b1101111
OP_SYSTEM, OP_FENCE = 0b1110011, 0b0001111

I_ARITH = {"addi": 0b000, "slti": 0b010, "sltiu": 0b011,
           "xori": 0b100, "ori": 0b110, "andi": 0b111}
I_SHIFT = {"slli": (0b0000000, 0b001),     # 이름 -> (imm[11:5], funct3)
           "srli": (0b0000000, 0b101),
           "srai": (0b0100000, 0b101)}     # srli 와 imm[10] 비트로만 구분
LOADS = {"lb": 0b000, "lh": 0b001, "lw": 0b010, "lbu": 0b100, "lhu": 0b101}
STORES = {"sb": 0b000, "sh": 0b001, "sw": 0b010}
BRANCHES = {"beq": 0b000, "bne": 0b001, "blt": 0b100,
            "bge": 0b101, "bltu": 0b110, "bgeu": 0b111}
U_TYPE = {"lui": OP_LUI, "auipc": OP_AUIPC}
CSR_F3 = {"csrrw": 0b001, "csrrs": 0b010, "csrrc": 0b011,
          "csrrwi": 0b101, "csrrsi": 0b110, "csrrci": 0b111}
SYSTEM_FIXED = {"ecall": 0x00000073, "ebreak": 0x00100073,
                "mret": 0x30200073, "wfi": 0x10500073}

# 가상 명령 중 이름만 나열 (실제 변환은 encode_insn 안에서)
PSEUDO = {"li", "la", "lla", "mv", "nop", "not", "neg", "seqz", "snez", "sltz", "sgtz",
          "j", "jr", "call", "tail", "ret", "beqz", "bnez", "bltz", "bgez", "blez", "bgtz",
          "bgt", "ble", "bgtu", "bleu", "csrr", "csrw", "csrs", "csrc",
          "csrwi", "csrsi", "csrci", "zext.b"}
REAL_OTHER = {"jal", "jalr", "fence"}
KNOWN_INSNS = (set(R_TABLE) | set(I_ARITH) | set(I_SHIFT) | set(LOADS) | set(STORES)
               | set(BRANCHES) | set(U_TYPE) | set(CSR_F3) | set(SYSTEM_FIXED)
               | PSEUDO | REAL_OTHER)


# ================================================================ 3. 수식
_TOKEN_RE = re.compile(r"""
    (?P<lref>\d+[bf])(?![0-9A-Za-z_.$])
  | (?P<num>0[xX][0-9a-fA-F]+|0[bB][01]+|\d+)
  | (?P<chr>'(?:\\.|[^'\\])')
  | (?P<func>%[a-z_]+)(?=\s*\()
  | (?P<sym>[A-Za-z_.$][A-Za-z0-9_.$]*)
  | (?P<op><<|>>|[-+*/%&|^~()])
""", re.X)
_CHAR_RE = re.compile(r"'(?:\\.|[^'\\])'")

_ESC = {"n": 10, "t": 9, "r": 13, "a": 7, "b": 8, "f": 12, "v": 11,
        "\\": 92, '"': 34, "'": 39}


def unescape(s):
    """문자열 안의 이스케이프(\\n \\t \\0 \\\\ \\" \\xHH ...)를 풀어 bytes 로."""
    out = bytearray()
    i = 0
    while i < len(s):
        c = s[i]
        if c != "\\":
            out += c.encode("utf-8")
            i += 1
            continue
        i += 1
        if i >= len(s):
            raise AsmError("문자열이 백슬래시로 끝남")
        c = s[i]
        if c in "01234567":                       # 8진수 1~3자리 (\0 포함)
            j = i
            while j < len(s) and j < i + 3 and s[j] in "01234567":
                j += 1
            out.append(int(s[i:j], 8) & 0xFF)
            i = j
        elif c == "x":
            j = i + 1
            while j < len(s) and j < i + 3 and s[j] in "0123456789abcdefABCDEF":
                j += 1
            if j == i + 1:
                raise AsmError("\\x 뒤에 16진수가 없음")
            out.append(int(s[i + 1:j], 16))
            i = j
        elif c in _ESC:
            out.append(_ESC[c])
            i += 1
        else:
            raise AsmError(f"알 수 없는 이스케이프: \\{c}")
    return bytes(out)


def parse_number(t):
    tl = t.lower()
    if tl.startswith("0x"):
        return int(t, 16)
    if tl.startswith("0b"):
        return int(t[2:], 2)
    if len(t) > 1 and t[0] == "0":                # GNU as 와 같이 앞이 0 이면 8진수
        try:
            return int(t, 8)
        except ValueError:
            raise AsmError(f"잘못된 8진수: {t}")
    return int(t)


def tokenize(text):
    toks, pos, n = [], 0, len(text)
    while True:
        while pos < n and text[pos].isspace():
            pos += 1
        if pos >= n:
            return toks
        m = _TOKEN_RE.match(text, pos)
        if not m:
            raise AsmError(f"수식 해석 오류: '{text.strip()}'")
        toks.append((m.lastgroup, m.group(m.lastgroup)))
        pos = m.end()


class Ctx:
    """수식 계산에 필요한 환경: 심볼 조회, 현재 PC, 지역 라벨.
    기본 구현은 심볼이 하나도 없는 환경이다 (encode_line 용)."""

    def __init__(self, pc=0):
        self.pc = pc
        self.seq = None
        self.pcrel = {}      # %pcrel_hi 가 계산한 delta 를 auipc 주소별로 저장

    def lookup(self, name):
        raise AsmError(f"미정의 라벨/심볼: '{name}'")

    def local(self, num, direction):
        raise AsmError(f"지역 라벨 {num}{direction} 를 찾을 수 없음")

    def ev(self, text):
        return evaluate(text, self)


class _Parser:
    LEVELS = [("|",), ("^",), ("&",), ("<<", ">>"), ("+", "-"), ("*", "/", "%")]

    def __init__(self, toks, ctx, text):
        self.toks, self.ctx, self.text, self.i = toks, ctx, text, 0

    def peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else (None, None)

    def take(self):
        t = self.peek()
        self.i += 1
        return t

    def is_op(self, *ops):
        k, v = self.peek()
        return k == "op" and v in ops

    def fail(self):
        raise AsmError(f"수식 해석 오류: '{self.text.strip()}'")

    def expr(self):
        v = self.binary(0)
        return v

    def binary(self, lvl):
        if lvl == len(self.LEVELS):
            return self.unary()
        v = self.binary(lvl + 1)
        while self.is_op(*self.LEVELS[lvl]):
            o = self.take()[1]
            r = self.binary(lvl + 1)
            v = self.apply(o, v, r)
        return v

    @staticmethod
    def apply(o, a, b):
        if o == "|":
            return a | b
        if o == "^":
            return a ^ b
        if o == "&":
            return a & b
        if o in ("<<", ">>"):
            if not 0 <= b <= 64:
                raise AsmError(f"시프트 양이 범위 밖: {b}")
            return a << b if o == "<<" else a >> b
        if o == "+":
            return a + b
        if o == "-":
            return a - b
        if o == "*":
            return a * b
        if b == 0:
            raise AsmError("0 으로 나눔")
        q = abs(a) // abs(b)                       # C 처럼 0 방향으로 절사
        q = q if (a < 0) == (b < 0) else -q
        return q if o == "/" else a - q * b

    def unary(self):
        if self.is_op("-"):
            self.take()
            return -self.unary()
        if self.is_op("+"):
            self.take()
            return self.unary()
        if self.is_op("~"):
            self.take()
            return ~self.unary()
        return self.primary()

    def primary(self):
        kind, val = self.take()
        if kind == "num":
            return parse_number(val)
        if kind == "chr":
            inner = val[1:-1]
            if inner.startswith("\\"):
                b = unescape(inner)
                if len(b) != 1:
                    raise AsmError(f"문자 상수 오류: {val}")
                return b[0]
            return ord(inner)
        if kind == "sym":
            if val == ".":
                if self.ctx.pc is None:
                    raise Unresolved("현재 위치(.)는 지금 알 수 없음")
                return self.ctx.pc
            return self.ctx.lookup(val)
        if kind == "lref":
            return self.ctx.local(int(val[:-1]), val[-1])
        if kind == "func":
            if not self.is_op("("):
                self.fail()
            self.take()
            v = self.expr()
            if not self.is_op(")"):
                self.fail()
            self.take()
            return self.func(val, v)
        if kind == "op" and val == "(":
            v = self.expr()
            if not self.is_op(")"):
                self.fail()
            self.take()
            return v
        self.fail()

    def func(self, name, v):
        if name == "%hi":
            return hi20(v)
        if name == "%lo":
            return sign12(v)
        if name == "%pcrel_hi":
            delta = sign32(v - self.ctx.pc)
            self.ctx.pcrel[self.ctx.pc] = delta
            return hi20(delta)
        if name == "%pcrel_lo":
            if v not in self.ctx.pcrel:
                raise AsmError("%pcrel_lo 의 라벨이 앞쪽의 %pcrel_hi 명령을 가리키지 않음")
            return sign12(self.ctx.pcrel[v])
        raise AsmError(f"지원하지 않는 함수: {name}")


def evaluate(text, ctx):
    toks = tokenize(text)
    if not toks:
        raise AsmError("값이 비어 있음")
    p = _Parser(toks, ctx, text)
    v = p.expr()
    if p.i != len(toks):
        p.fail()
    return v


# ================================================================ 4. 명령 변환
def split_operands(s):
    """쉼표로 피연산자를 나눈다. 따옴표 안과 괄호 안의 쉼표는 건드리지 않는다."""
    out, cur, depth, i, n = [], [], 0, 0, len(s)
    while i < n:
        c = s[i]
        if c == '"':
            j = i + 1
            while j < n and s[j] != '"':
                j += 2 if s[j] == "\\" else 1
            cur.append(s[i:j + 1])
            i = j + 1
            continue
        if c == "'":
            m = _CHAR_RE.match(s, i)
            if m:
                cur.append(m.group(0))
                i = m.end()
                continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        if c == "," and depth == 0:
            out.append("".join(cur).strip())
            cur = []
        else:
            cur.append(c)
        i += 1
    last = "".join(cur).strip()
    if last or out:
        out.append(last)
    if any(o == "" for o in out):
        raise AsmError("빈 피연산자 (쉼표가 잘못 놓임)")
    return out


def split_mem(text):
    """'imm(rs1)' -> ('imm', 'rs1').  메모리 형식이 아니면 None.
    %lo(sym) 처럼 함수 호출로 끝나는 식은 메모리 형식이 아니다."""
    t = text.strip()
    if not t.endswith(")"):
        return None
    depth = 0
    for i in range(len(t) - 1, -1, -1):
        if t[i] == ")":
            depth += 1
        elif t[i] == "(":
            depth -= 1
            if depth == 0:
                inner, prefix = t[i + 1:-1].strip(), t[:i].strip()
                if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", inner) and \
                        not re.search(r"%[a-z_]+$", prefix):
                    return prefix, inner
                return None
    return None


def need(mnemonic, ops, *counts):
    if len(ops) not in counts:
        want = "또는 ".join(str(c) for c in counts)
        raise AsmError(f"{mnemonic}: 피연산자 {want}개 필요 (현재 {len(ops)})")


def encode_insn(m, ops, pc, ctx, size=None):
    """명령 하나(가상 명령 포함)를 32비트 워드 목록으로.
    size: Pass 1 이 정한 바이트 수 (li 가 1개인지 2개인지 따를 때 사용)."""
    ctx.pc = pc
    ev = ctx.ev

    def imm12(text, what="즉시값"):
        return check_range(ev(text), -2048, 2047, what)

    def mem(text):
        sm = split_mem(text)
        if sm is None:
            raise AsmError(f"메모리 피연산자는 imm(rs1) 형식이어야 함: '{text}'")
        imm_text, rs = sm
        imm = ev(imm_text) if imm_text else 0
        return check_range(imm, -2048, 2047, "오프셋"), reg(rs)

    def target(text):
        """분기/점프 목적지 -> (목적지 - 현재 PC).
        +8, -4 처럼 부호가 붙은 순수 숫자는 상대 오프셋으로 본다 (PDF 8쪽 표기)."""
        if re.fullmatch(r"\s*[+-]\s*(0[xX][0-9a-fA-F]+|0[bB][01]+|\d+)\s*", text):
            return ev(text)
        return ev(text) - pc

    def branch(name, rs1, rs2, tgt):
        return [encode_b(target(tgt), rs2, rs1, BRANCHES[name], OP_BRANCH)]

    def addi(rd, rs1, imm):
        return encode_i(imm, rs1, 0b000, rd, OP_IMM)

    def csr_number(text):
        name = text.strip().lower()
        if name in CSR_NAMES:
            return CSR_NAMES[name]
        return check_range(ev(text), 0, 0xFFF, "CSR 번호")

    def csr_op(name, rd, csr, src_text, imm_form):
        if imm_form:
            u = check_range(ev(src_text), 0, 31, "uimm5")
            return [encode_i(csr, u, CSR_F3[name], rd, OP_SYSTEM)]
        return [encode_i(csr, reg(src_text), CSR_F3[name], rd, OP_SYSTEM)]

    def pc_rel_pair(addr):
        delta = sign32(addr - pc)
        return hi20(delta), sign12(delta)

    # ---------------------------------------------------------- 실제 명령
    if m in R_TABLE:
        need(m, ops, 3)
        f7, f3 = R_TABLE[m]
        return [encode_r(f7, reg(ops[2]), reg(ops[1]), f3, reg(ops[0]), OP_R)]

    if m in I_ARITH:
        need(m, ops, 3)
        return [encode_i(imm12(ops[2]), reg(ops[1]), I_ARITH[m], reg(ops[0]), OP_IMM)]

    if m in I_SHIFT:
        need(m, ops, 3)
        top7, f3 = I_SHIFT[m]
        shamt = check_range(ev(ops[2]), 0, 31, "shamt")
        return [encode_i((top7 << 5) | shamt, reg(ops[1]), f3, reg(ops[0]), OP_IMM)]

    if m in LOADS:
        need(m, ops, 2)
        rd = reg(ops[0])
        if split_mem(ops[1]) is None:             # lw rd, symbol  ->  auipc + lw
            hi, lo = pc_rel_pair(ev(ops[1]))
            return [encode_u(hi, rd, OP_AUIPC), encode_i(lo, rd, LOADS[m], rd, OP_LOAD)]
        imm, rs1 = mem(ops[1])
        return [encode_i(imm, rs1, LOADS[m], rd, OP_LOAD)]

    if m in STORES:
        need(m, ops, 2, 3)
        rs2 = reg(ops[0])
        if len(ops) == 3:                         # sw rs, symbol, rt  ->  auipc rt + sw
            rt = reg(ops[2])
            hi, lo = pc_rel_pair(ev(ops[1]))
            return [encode_u(hi, rt, OP_AUIPC), encode_s(lo, rs2, rt, STORES[m], OP_STORE)]
        imm, rs1 = mem(ops[1])
        return [encode_s(imm, rs2, rs1, STORES[m], OP_STORE)]

    if m in BRANCHES:
        need(m, ops, 3)
        return branch(m, reg(ops[0]), reg(ops[1]), ops[2])

    if m in U_TYPE:
        need(m, ops, 2)
        imm20 = check_range(ev(ops[1]), -(1 << 19), (1 << 20) - 1, "imm20")
        return [encode_u(imm20, reg(ops[0]), U_TYPE[m])]

    if m == "jal":
        need(m, ops, 1, 2)
        rd, tgt = (1, ops[0]) if len(ops) == 1 else (reg(ops[0]), ops[1])
        return [encode_j(target(tgt), rd)]

    if m == "jalr":
        need(m, ops, 1, 2, 3)
        if len(ops) == 1:
            return [encode_i(0, reg(ops[0]), 0, 1, OP_JALR)]
        if len(ops) == 2:
            imm, rs1 = mem(ops[1])
            return [encode_i(imm, rs1, 0, reg(ops[0]), OP_JALR)]
        return [encode_i(imm12(ops[2]), reg(ops[1]), 0, reg(ops[0]), OP_JALR)]

    if m in SYSTEM_FIXED:
        need(m, ops, 0)
        return [SYSTEM_FIXED[m]]

    if m == "fence":
        need(m, ops, 0, 2)
        if not ops:
            return [0x0FF0000F]

        def bits(s):
            v = 0
            for ch in s.strip().lower():
                if ch not in "iorw":
                    raise AsmError(f"fence 인자는 i o r w 조합이어야 함: '{s}'")
                v |= {"i": 8, "o": 4, "r": 2, "w": 1}[ch]
            return v
        return [(bits(ops[0]) << 24) | (bits(ops[1]) << 20) | OP_FENCE]

    if m in CSR_F3:
        need(m, ops, 3)
        imm_form = m.endswith("i")
        return csr_op(m, reg(ops[0]), csr_number(ops[1]), ops[2], imm_form)

    # ---------------------------------------------------------- 가상 명령
    if m == "nop":
        need(m, ops, 0)
        return [0x00000013]
    if m == "li":
        need(m, ops, 2)
        rd = reg(ops[0])
        v = ev(ops[1])
        check_range(v, -(1 << 31), (1 << 32) - 1, "32비트 상수")
        v = sign32(v)
        if size == 4 or (size is None and -2048 <= v <= 2047):
            return [addi(rd, 0, check_range(v, -2048, 2047, "즉시값"))]
        return [encode_u(hi20(v), rd, OP_LUI), addi(rd, rd, sign12(v))]
    if m in ("la", "lla"):
        need(m, ops, 2)
        rd = reg(ops[0])
        hi, lo = pc_rel_pair(ev(ops[1]))
        return [encode_u(hi, rd, OP_AUIPC), addi(rd, rd, lo)]
    if m == "mv":
        need(m, ops, 2)
        return [addi(reg(ops[0]), reg(ops[1]), 0)]
    if m == "not":
        need(m, ops, 2)
        return [encode_i(-1, reg(ops[1]), 0b100, reg(ops[0]), OP_IMM)]
    if m == "neg":
        need(m, ops, 2)
        return [encode_r(0b0100000, reg(ops[1]), 0, 0b000, reg(ops[0]), OP_R)]
    if m == "seqz":
        need(m, ops, 2)
        return [encode_i(1, reg(ops[1]), 0b011, reg(ops[0]), OP_IMM)]
    if m == "snez":
        need(m, ops, 2)
        return [encode_r(0, reg(ops[1]), 0, 0b011, reg(ops[0]), OP_R)]
    if m == "sltz":
        need(m, ops, 2)
        return [encode_r(0, 0, reg(ops[1]), 0b010, reg(ops[0]), OP_R)]
    if m == "sgtz":
        need(m, ops, 2)
        return [encode_r(0, reg(ops[1]), 0, 0b010, reg(ops[0]), OP_R)]
    if m == "zext.b":
        need(m, ops, 2)
        return [encode_i(255, reg(ops[1]), 0b111, reg(ops[0]), OP_IMM)]
    if m in ("j", "tail"):
        need(m, ops, 1)
        return [encode_j(target(ops[0]), 0)]
    if m == "call":
        need(m, ops, 1)
        return [encode_j(target(ops[0]), 1)]
    if m == "jr":
        need(m, ops, 1)
        return [encode_i(0, reg(ops[0]), 0, 0, OP_JALR)]
    if m == "ret":
        need(m, ops, 0)
        return [encode_i(0, 1, 0, 0, OP_JALR)]
    if m in ("beqz", "bnez", "bltz", "bgez"):
        need(m, ops, 2)
        real = {"beqz": "beq", "bnez": "bne", "bltz": "blt", "bgez": "bge"}[m]
        return branch(real, reg(ops[0]), 0, ops[1])
    if m == "blez":
        need(m, ops, 2)
        return branch("bge", 0, reg(ops[0]), ops[1])
    if m == "bgtz":
        need(m, ops, 2)
        return branch("blt", 0, reg(ops[0]), ops[1])
    if m in ("bgt", "ble", "bgtu", "bleu"):      # 피연산자 순서를 바꾼다
        need(m, ops, 3)
        real = {"bgt": "blt", "ble": "bge", "bgtu": "bltu", "bleu": "bgeu"}[m]
        return branch(real, reg(ops[1]), reg(ops[0]), ops[2])
    if m == "csrr":
        need(m, ops, 2)
        return csr_op("csrrs", reg(ops[0]), csr_number(ops[1]), "x0", False)
    if m in ("csrw", "csrs", "csrc"):
        need(m, ops, 2)
        real = {"csrw": "csrrw", "csrs": "csrrs", "csrc": "csrrc"}[m]
        if ops[1].strip().lower() in REGS:
            return csr_op(real, 0, csr_number(ops[0]), ops[1], False)
        return csr_op(real + "i", 0, csr_number(ops[0]), ops[1], True)   # 숫자면 ...i 형식
    if m in ("csrwi", "csrsi", "csrci"):
        need(m, ops, 2)
        real = {"csrwi": "csrrwi", "csrsi": "csrrsi", "csrci": "csrrci"}[m]
        return csr_op(real, 0, csr_number(ops[0]), ops[1], True)

    raise AsmError(f"지원하지 않는 명령: {m}")


def encode_line(line, pc=0):
    """한 줄(라벨 없음, 심볼 없음)을 기계어로. 한 워드면 정수, 여러 워드면 목록.
    1~2단계의 단위 테스트가 쓰는 간단한 입구다."""
    line = line.split("#")[0].strip()
    parts = line.split(None, 1)
    if not parts:
        raise AsmError("빈 줄")
    ops = split_operands(parts[1]) if len(parts) > 1 else []
    words = encode_insn(parts[0].lower(), ops, pc, Ctx(pc))
    return words[0] if len(words) == 1 else words


# ================================================================ 5. 어셈블러
_LABEL_DEF_RE = re.compile(r"\s*([A-Za-z_.$][A-Za-z0-9_.$]*|\d+)\s*:")
_ASSIGN_RE = re.compile(r"\s*([A-Za-z_.$][A-Za-z0-9_.$]*)\s*=(?!=)\s*(.+)$")
_NAME_RE = re.compile(r"[A-Za-z_.$][A-Za-z0-9_.$]*")
SECTIONS = ("text", "data", "bss")


def strip_comment(line):
    out, i, n = [], 0, len(line)
    while i < n:
        c = line[i]
        if c == "#":
            break
        if c == '"':
            j = i + 1
            while j < n and line[j] != '"':
                j += 2 if line[j] == "\\" else 1
            out.append(line[i:j + 1])
            i = j + 1
            continue
        if c == "'":
            m = _CHAR_RE.match(line, i)
            if m:
                out.append(m.group(0))
                i = m.end()
                continue
        out.append(c)
        i += 1
    return "".join(out)


class Stmt:
    """소스의 한 줄 (비어 있지 않은 줄만 만든다)"""
    def __init__(self, lineno, raw):
        self.lineno = lineno
        self.raw = raw
        self.labels = []        # 이 줄 앞에 붙은 라벨들
        self.name = None        # 명령 또는 지시어 이름 (없으면 라벨만 있는 줄)
        self.kind = None        # 'insn' | 'dir'
        self.ops = []
        self.section = "text"   # Pass 1 에서 채움
        self.off = 0            # 영역 안 오프셋
        self.size = 0           # 차지하는 바이트 수
        self.data = b""         # 문자열 지시어의 바이트
        self.seq = 0
        self.failed = False


class Result:
    def __init__(self):
        self.ok = False
        self.binary = b""
        self.listing = ""
        self.errors = []        # (줄번호, 메시지, 소스)
        self.warnings = []
        self.symbols = {}       # 이름 -> (주소, 종류, 공개 여부)
        self.sizes = {}


class Assembler:
    def __init__(self, source, filename="<input>"):
        self.filename = filename
        self.lines = source.splitlines()
        self.errors, self.warnings = [], []
        self.stmts = []
        self.consts = {"TEXT_START": TEXT_START, "_stack_top": STACK_TOP}
        self.equ_exprs = {}     # .equ 이름 -> (식, 문장)
        self.late_equ = {}      # 사전 훑기에서 값을 못 정한 .equ (라벨 등에 의존)
        self.labels = {}        # 이름 -> (영역, 오프셋)
        self.locals = {}        # 지역 라벨 번호 -> [(seq, 영역, 오프셋)]
        self.globals = set()
        self.base = {}
        self._visiting = set()

    # ------------------------------------------------------------ 오류 기록
    def err(self, st, msg):
        self.errors.append((st.lineno, msg, st.raw.strip()))
        st.failed = True

    def warn(self, st, msg):
        self.warnings.append((st.lineno, msg))

    # ------------------------------------------------------------ 0. 줄 파싱
    def parse(self):
        for no, raw in enumerate(self.lines, 1):
            text = strip_comment(raw).strip()
            if not text:
                continue
            st = Stmt(no, raw)
            st.seq = len(self.stmts)
            try:
                rest = text
                while True:
                    m = _LABEL_DEF_RE.match(rest)
                    if not m:
                        break
                    st.labels.append(m.group(1))
                    rest = rest[m.end():]
                rest = rest.strip()
                if rest:
                    am = _ASSIGN_RE.match(rest)
                    if am:                                   # NAME = 식   (.equ 와 같음)
                        st.name, st.kind, st.ops = ".equ", "dir", [am.group(1), am.group(2).strip()]
                    else:
                        parts = rest.split(None, 1)
                        name = parts[0].lower()
                        if name.endswith(":"):
                            raise AsmError(f"잘못된 라벨 이름: '{parts[0][:-1]}' "
                                           "(영문자·숫자·_·. 만, 숫자로 시작 불가)")
                        st.name = name
                        st.kind = "dir" if name.startswith(".") else "insn"
                        st.ops = split_operands(parts[1]) if len(parts) > 1 else []
            except AsmError as e:
                self.err(st, str(e))
            self.stmts.append(st)

    # ------------------------------------------------------------ 1. .equ 사전 훑기
    def prescan_equ(self):
        for st in self.stmts:
            if st.name not in (".equ", ".set"):
                continue
            if len(st.ops) != 2:
                self.err(st, f"{st.name}: 'NAME, 값' 두 개가 필요")
                continue
            name = st.ops[0]
            if not _NAME_RE.fullmatch(name):
                self.err(st, f"잘못된 이름: '{name}'")
            elif name in self.consts or name in self.equ_exprs or name in RESERVED:
                self.err(st, f"'{name}' 은(는) 이미 정의됨 (.equ 는 재정의 불가)")
            else:
                self.equ_exprs[name] = (st.ops[1], st)
        for name, (expr, st) in list(self.equ_exprs.items()):
            try:
                self.resolve_equ(name, ())
            except Unresolved:
                self.late_equ[name] = (expr, st)       # 배치가 끝난 뒤에 계산
            except AsmError as e:
                self.err(st, str(e))
                self.consts[name] = 0

    def resolve_equ(self, name, stack):
        if name in self.consts:
            return self.consts[name]
        if name in stack:
            raise AsmError(f"'{name}' 정의가 순환함")
        expr, _ = self.equ_exprs[name]
        v = evaluate(expr, SizeCtx(self, stack + (name,)))
        self.consts[name] = v
        return v

    def resolve_late(self, name):
        if name in self.consts:
            return self.consts[name]
        if name in self._visiting:
            raise AsmError(f"'{name}' 정의가 순환함")
        expr, st = self.late_equ[name]
        self._visiting.add(name)
        try:
            ctx = AsmCtx(self)
            ctx.pc = self.base[st.section] + st.off
            v = evaluate(expr, ctx)
        finally:
            self._visiting.discard(name)
        self.consts[name] = v
        return v

    def lookup(self, name):
        """배치가 끝난 뒤의 심볼 조회: consts -> 늦은 equ -> 라벨"""
        if name in self.consts:
            return self.consts[name]
        if name in self.late_equ:
            return self.resolve_late(name)
        if name in self.labels:
            sec, off = self.labels[name]
            return self.base[sec] + off
        raise AsmError(f"미정의 라벨/심볼: '{name}'")

    def const_eval(self, text):
        """Pass 1 에서 값이 확정되는 식만 계산한다. 아니면 Unresolved."""
        return evaluate(text, SizeCtx(self, ()))

    # ------------------------------------------------------------ 2. Pass 1
    def pass1(self):
        self.cur = "text"
        self.cursor = {s: 0 for s in SECTIONS}
        for st in self.stmts:
            sec = self.cur
            for lab in st.labels:
                self.define_label(st, lab, sec, self.cursor[sec])
            st.section, st.off = sec, self.cursor[sec]
            if st.name is None or st.failed:
                continue
            try:
                if st.kind == "dir":
                    st.size = self.size_directive(st)
                else:
                    st.size = self.size_insn(st)
            except AsmError as e:
                self.err(st, str(e))
                st.size = 0
            if st.name in (".text", ".data", ".bss", ".section"):
                st.section = self.cur                       # 영역 지시어 줄은 새 영역에 붙임
            self.cursor[self.cur] += st.size
        # ---- 배치 확정 (Pass 1 과 Pass 2 사이)
        align16 = lambda a: (a + 15) & ~15
        text_end = TEXT_START + self.cursor["text"]
        data_start = align16(text_end)
        data_end = data_start + self.cursor["data"]
        bss_start = align16(data_end)
        bss_end = bss_start + self.cursor["bss"]
        self.base = {"text": TEXT_START, "data": data_start, "bss": bss_start}
        self.text_end, self.data_end, self.bss_end = text_end, data_end, bss_end
        self.consts.update({"_data_start": data_start, "_bss_start": bss_start,
                            "_bss_end": bss_end})

    def define_label(self, st, name, sec, off):
        if name.isdigit():                                   # 지역 라벨 1: 2: ...
            self.locals.setdefault(int(name), []).append((st.seq, sec, off))
            return
        if name in self.labels or name in self.consts or name in self.equ_exprs \
                or name in RESERVED:
            self.err(st, f"라벨 '{name}' 중복 정의")
            return
        self.labels[name] = (sec, off)

    def size_insn(self, st):
        m, ops = st.name, st.ops
        if m not in KNOWN_INSNS:
            raise AsmError(f"지원하지 않는 명령: {m}")
        if st.section == "bss":
            raise AsmError(".bss 에는 명령을 둘 수 없음")
        if st.off % 4:
            raise AsmError("명령이 4바이트 경계에 있지 않음 (.align 2 필요)")
        if m == "li":
            if len(ops) == 2:
                try:
                    v = sign32(self.const_eval(ops[1]))
                    return 4 if -2048 <= v <= 2047 else 8
                except AsmError:
                    pass                    # 값을 모르면(라벨 등) 항상 2개로 잡는다
            return 8
        if m in ("la", "lla"):
            return 8
        if m in LOADS and len(ops) == 2 and split_mem(ops[1]) is None:
            return 8
        if m in STORES and len(ops) == 3:
            return 8
        return 4

    def size_directive(self, st):
        d, ops = st.name, st.ops
        if d in (".text", ".data", ".bss"):
            self.cur = d[1:]
            return 0
        if d == ".section":
            if len(ops) < 1:
                raise AsmError(".section 에 이름이 필요")
            n = ops[0].strip().lower()
            if n.startswith(".text"):
                self.cur = "text"
            elif n.startswith((".data", ".rodata", ".sdata", ".srodata")):
                self.cur = "data"
            elif n.startswith((".bss", ".sbss")):
                self.cur = "bss"
            else:
                raise AsmError(f"지원하지 않는 영역: {ops[0]}")
            return 0
        if d in (".globl", ".global"):
            if not ops:
                raise AsmError(f"{d} 에 심볼 이름이 필요")
            self.globals.update(ops)
            return 0
        if d in (".equ", ".set"):
            return 0                                          # prescan_equ 가 처리함
        if st.section == "bss" and d not in (".space", ".skip", ".zero",
                                              ".align", ".balign", ".p2align"):
            raise AsmError(f".bss 에는 {d} 를 쓸 수 없음 (.space/.align 만 허용)")
        if d in (".byte", ".half", ".word"):
            if not ops:
                raise AsmError(f"{d} 에 값이 필요")
            unit = {".byte": 1, ".half": 2, ".word": 4}[d]
            if unit > 1 and st.off % unit:
                self.warn(st, f"{d} 가 {unit}바이트 정렬이 안 된 주소(영역 오프셋 {st.off})에 놓임")
            return unit * len(ops)
        if d in (".ascii", ".asciz", ".string"):
            if not ops:
                raise AsmError(f"{d} 에 문자열이 필요")
            data = b""
            for o in ops:
                if len(o) < 2 or o[0] != '"' or o[-1] != '"':
                    raise AsmError(f"문자열은 \"...\" 형식이어야 함: {o}")
                data += unescape(o[1:-1]) + (b"\0" if d != ".ascii" else b"")
            st.data = data
            return len(data)
        if d in (".space", ".skip", ".zero"):
            if not 1 <= len(ops) <= 2:
                raise AsmError(f"{d} 크기 [, 채울 값]")
            try:
                n = self.const_eval(ops[0])
            except Unresolved:
                raise AsmError(f"{d} 크기는 .equ 상수나 숫자로 정해져 있어야 함")
            check_range(n, 0, 1 << 24, "크기")
            return n
        if d in (".align", ".p2align", ".balign"):
            need(d, ops, 1)
            try:
                k = self.const_eval(ops[0])
            except Unresolved:
                raise AsmError(f"{d} 인자는 숫자여야 함")
            if d == ".balign":
                if k <= 0 or k & (k - 1):
                    raise AsmError(".balign 은 2의 거듭제곱이어야 함")
                n = k
            else:
                check_range(k, 0, 12, "정렬 지수")
                n = 1 << k
            if n > 16:
                self.warn(st, "16바이트보다 큰 정렬은 영역 시작 기준으로만 보장됨")
            return (-st.off) % n
        raise AsmError(f"지원하지 않는 지시어: {d}")

    # ------------------------------------------------------------ 3. Pass 2
    def pass2(self):
        self.text, self.data = bytearray(), bytearray()
        self.rows = {s: [] for s in SECTIONS}
        ctx = AsmCtx(self)
        for st in self.stmts:
            sec = st.section
            addr = self.base[sec] + st.off
            src = st.raw.strip()
            if st.name is None:
                if st.labels:
                    self.rows[sec].append(f"{addr:08X} {'':8} {src}")
                continue
            if st.failed:
                b = bytes(st.size)
                words = None
            else:
                try:
                    ctx.seq = st.seq
                    if st.kind == "insn":
                        words = encode_insn(st.name, st.ops, addr, ctx, st.size)
                        b = b"".join(struct.pack("<I", w & MASK32) for w in words)
                        if len(b) != st.size:
                            raise AsmError(f"내부 오류: 크기 불일치 {len(b)} != {st.size}")
                    else:
                        words = None
                        b = self.directive_bytes(st, addr, ctx)
                except AsmError as e:
                    self.err(st, str(e))
                    b = bytes(st.size)
                    words = None
            if sec == "text":
                self.text += b
            elif sec == "data":
                self.data += b
            self.add_rows(st, sec, addr, b, words, src)

    def directive_bytes(self, st, addr, ctx):
        d, ops = st.name, st.ops
        if d in (".byte", ".half", ".word"):
            unit, lo, hi = {".byte": (1, -128, 255), ".half": (2, -32768, 65535),
                            ".word": (4, -(1 << 31), (1 << 32) - 1)}[d]
            out = bytearray()
            for i, o in enumerate(ops):
                ctx.pc = addr + i * unit
                v = check_range(ctx.ev(o), lo, hi, f"{d} 값")
                out += (v & ((1 << (8 * unit)) - 1)).to_bytes(unit, "little")
            return bytes(out)
        if d in (".ascii", ".asciz", ".string"):
            return st.data
        if d in (".space", ".skip", ".zero"):
            fill = 0
            if len(ops) == 2:
                if st.section == "bss":
                    raise AsmError(".bss 의 .space 에는 채울 값을 줄 수 없음")
                fill = check_range(ctx.ev(ops[1]), -128, 255, "채울 값") & 0xFF
            return bytes([fill]) * st.size
        if d in (".align", ".p2align", ".balign"):
            return bytes(st.size)
        return b""

    def add_rows(self, st, sec, addr, b, words, src):
        rows = self.rows[sec]
        if st.kind == "insn" and words is not None:
            for i, w in enumerate(words):
                rows.append(f"{addr + 4 * i:08X} {w & MASK32:08X}" + (f" {src}" if i == 0 else ""))
            return
        if st.kind == "dir" and (st.name in (".equ", ".set", ".globl", ".global", ".text", ".data",
                                              ".bss", ".section")):
            rows.append(f"{'':8} {'':8} {src}")
            return
        if sec == "bss":
            rows.append(f"{addr:08X} {'--------':8} {src}")
            return
        if not b:
            rows.append(f"{addr:08X} {'':8} {src}")
            return
        for i in range(0, len(b), 4):
            chunk = b[i:i + 4].hex().upper()
            rows.append(f"{addr + i:08X} {chunk:<8}" + (f" {src}" if i == 0 else ""))

    def local_addr(self, num, direction, seq):
        defs = self.locals.get(num, [])
        if direction == "b":
            c = [d for d in defs if d[0] <= seq]
            pick = c[-1] if c else None
        else:
            c = [d for d in defs if d[0] > seq]
            pick = c[0] if c else None
        if pick is None:
            raise AsmError(f"지역 라벨 {num}{direction} 를 찾을 수 없음")
        return self.base[pick[1]] + pick[2]

    # ------------------------------------------------------------ 4. 출력 만들기
    def build_result(self):
        res = Result()
        res.errors = sorted(self.errors, key=lambda e: e[0])
        res.warnings = sorted(self.warnings)
        pad = self.base["data"] - self.text_end
        binary = bytes(self.text)
        if self.data:
            binary += bytes(pad) + bytes(self.data)
        res.binary = binary
        res.ok = not self.errors
        res.sizes = {"text": len(self.text), "data": len(self.data),
                     "bss": self.cursor["bss"], "file": len(binary)}
        # 심볼 테이블
        syms = {}
        for name, (sec, off) in self.labels.items():
            syms[name] = (self.base[sec] + off, {"text": "T", "data": "D", "bss": "B"}[sec],
                          name in self.globals)
        for name in list(self.consts) + list(self.late_equ):
            try:
                syms[name] = (sign32(self.lookup(name)) & MASK32, "=", name in self.globals)
            except AsmError:
                pass
        res.symbols = syms
        # 리스팅
        out = [f"; {self.filename}   text={res.sizes['text']}  data={res.sizes['data']}  "
               f"bss={res.sizes['bss']}  file={res.sizes['file']} bytes", ""]
        out += self.rows["text"]
        if self.data and pad:
            for i in range(0, pad, 4):
                n = min(4, pad - i)
                out.append(f"{self.text_end + i:08X} {'00' * n:<8} (패딩)")
        out += self.rows["data"] + self.rows["bss"]
        out += ["", "SYMBOLS"]
        labels = sorted((v[0], k) for k, v in syms.items() if v[1] != "=")
        consts = sorted(k for k, v in syms.items() if v[1] == "=")
        for addr, name in labels:
            _, kind, g = syms[name]
            out.append(f"{name:<24} {addr:08X} {kind}{' G' if g else ''}")
        for name in consts:
            addr, _, g = syms[name]
            out.append(f"{name:<24} {addr:08X} ={' G' if g else ''}")
        res.listing = "\n".join(out) + "\n"
        return res

    def run(self):
        self.parse()
        self.prescan_equ()
        self.pass1()
        for name, (_, st) in self.late_equ.items():     # 늦은 equ 의 오류를 먼저 모은다
            try:
                self.resolve_late(name)
            except AsmError as e:
                self.err(st, str(e))
                self.consts[name] = 0
        self.pass2()
        if "_start" in self.labels:
            sec, off = self.labels["_start"]
            if self.base[sec] + off != TEXT_START:
                self.warnings.append((0, "_start 가 .text 의 첫 명령이 아님: "
                                      "실행은 항상 0x00010000 부터 시작함"))
        return self.build_result()


class AsmCtx(Ctx):
    """Pass 2 용: 모든 심볼을 알고 있는 환경"""
    def __init__(self, a):
        super().__init__(0)
        self.a = a

    def lookup(self, name):
        return self.a.lookup(name)

    def local(self, num, direction):
        return self.a.local_addr(num, direction, self.seq)


class SizeCtx(Ctx):
    """Pass 1 / .equ 사전 훑기 용: .equ 상수만 알고, 나머지는 Unresolved"""
    def __init__(self, a, stack):
        super().__init__(None)
        self.a, self.stack = a, stack

    def lookup(self, name):
        a = self.a
        if name in a.consts:
            return a.consts[name]
        if name in a.equ_exprs and name not in a.late_equ:
            return a.resolve_equ(name, self.stack)
        raise Unresolved(f"'{name}' 의 값을 지금은 알 수 없음")

    def local(self, num, direction):
        raise Unresolved("지역 라벨은 배치 후에 알 수 있음")


def assemble(source, filename="<input>"):
    return Assembler(source, filename).run()


# ================================================================ 6. main
def main(argv=None):
    ap = argparse.ArgumentParser(description="RV32IM 어셈블러 (prog.s -> prog.bin, prog.lst)")
    ap.add_argument("source", help="어셈블리 소스 파일 (.s)")
    ap.add_argument("-o", "--output", help="출력 .bin 경로 (기본: 입력과 같은 이름 .bin)")
    ap.add_argument("-l", "--listing", help="출력 .lst 경로 (기본: 입력과 같은 이름 .lst)")
    ap.add_argument("--no-lst", action="store_true", help=".lst 를 만들지 않음")
    args = ap.parse_args(argv)

    try:
        with open(args.source, encoding="utf-8") as f:
            src = f.read()
    except OSError as e:
        print(f"입력 파일을 열 수 없음: {e}", file=sys.stderr)
        return 2

    stem = os.path.splitext(args.source)[0]
    out_bin = args.output or stem + ".bin"
    out_lst = None if args.no_lst else (args.listing or stem + ".lst")

    res = assemble(src, os.path.basename(args.source))
    for line, msg in res.warnings:
        print(f"{args.source}:{line}: warning: {msg}", file=sys.stderr)
    if not res.ok:
        for line, msg, text in res.errors:
            print(f"{args.source}:{line}: error: {msg}\n    | {text}", file=sys.stderr)
        print(f"오류 {len(res.errors)}개: .bin 을 만들지 않음", file=sys.stderr)
        # 이전 실행에서 남은 출력은 '지금 소스'와 맞지 않으므로 지운다
        # (남겨 두면 오류를 못 본 채 옛날 prog.bin 을 CPUlator 에 올리게 됨)
        for p in (out_bin, out_lst):
            if p and os.path.exists(p):
                try:
                    os.remove(p)
                    print(f"이전 출력 삭제: {p}", file=sys.stderr)
                except OSError as e:
                    print(f"경고: 이전 출력 {p} 를 지우지 못함 ({e}); 이 파일은 낡았으니 쓰지 말 것",
                          file=sys.stderr)
        return 1

    write_atomic(out_bin, res.binary, "wb")
    msg = (f"{out_bin}: text {res.sizes['text']} + data {res.sizes['data']} 바이트 "
           f"(파일 {res.sizes['file']} 바이트, bss {res.sizes['bss']} 바이트는 파일에 없음)")
    if out_lst:
        write_atomic(out_lst, res.listing, "w")
        msg += f"\n{out_lst}"
    print(msg)
    return 0


def write_atomic(path, data, mode):
    """임시 파일에 쓰고 교체: 쓰는 도중 실패해도 반쯤 쓰인 파일이 남지 않는다"""
    tmp = path + ".tmp"
    kw = {} if "b" in mode else {"encoding": "utf-8"}
    try:
        with open(tmp, mode, **kw) as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


if __name__ == "__main__":
    sys.exit(main())
