#!/usr/bin/env python3
"""빠진 명령 찾기: RV32 인코딩 공간을 훑어서 llvm-mc 디코더가 인식하는 명령 이름을 전부 모은 뒤,
이 어셈블러가 모르는 이름을 보여 준다.  (PDF 목록과 상관없이, '실제 ISA 에 있는데 우리가 모르는 것'을 찾는다)

  python tools/find_missing.py

주 오피코드마다 funct3(8) x funct7(128) 을 전부 넣고, SYSTEM 은 imm12 4096개를 전부 넣는다.
llvm-mc 는 '-M no-aliases' 로 별칭(mv, ret, nop ...)이 아닌 진짜 명령 이름으로 출력하게 한다."""
import os, re, subprocess, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from asm import KNOWN_INSNS, PSEUDO

MAJOR = {0b0110011: "OP", 0b0010011: "OP-IMM", 0b0000011: "LOAD", 0b0100011: "STORE",
         0b1100011: "BRANCH", 0b0110111: "LUI", 0b0010111: "AUIPC", 0b1101111: "JAL",
         0b1100111: "JALR", 0b1110011: "SYSTEM", 0b0001111: "MISC-MEM"}
# 이 주 오피코드 밖(F/D 의 0000111·1010011, A 의 0101111 등)은 PDF 가 제외한 확장이다.


def words():
    for op in MAJOR:
        for f3 in range(8):
            for f7 in range(128):
                yield (f7 << 25) | (11 << 20) | (10 << 15) | (f3 << 12) | (5 << 7) | op
    for imm in range(4096):                       # SYSTEM funct3=0 : ecall/ebreak/mret/wfi/sret/sfence...
        yield (imm << 20) | 0b1110011
    for imm in range(4096):                       # rs1 가 있는 SYSTEM (sfence.vma 등)
        yield (imm << 20) | (10 << 15) | 0b1110011
    for f3 in range(8):                           # fence 류는 rd = rs1 = 0 이어야 유효한 인코딩이다
        for imm in range(4096):
            yield (imm << 20) | (f3 << 12) | 0b0001111


def decode(ws, mattr):
    text = "\n".join(" ".join(f"0x{(w >> (8 * i)) & 0xFF:02x}" for i in range(4)) for w in ws)
    p = subprocess.run(["llvm-mc", "--disassemble", "-triple=riscv32", f"-mattr={mattr}",
                        "-M", "no-aliases"], input=text, capture_output=True, text=True)
    names = set()
    for line in p.stdout.splitlines():
        m = re.match(r"\s+([a-z][a-z0-9._]*)\b", line)
        if m:
            names.add(m.group(1))
    return names


# PDF 18쪽 "구현하지 않아도 되는 것"에 해당하는 것들 (이름 -> 이유)
OUT_OF_SCOPE = {
    "sret": "S 모드 명령 (PDF 18쪽: sret, S-모드 CSR 제외)",
    "sfence.vma": "가상 메모리 (PDF 18쪽: fence.i, sfence.vma 제외)",
    "dret": "디버그 모드 명령 (PDF 목록에 없음)",
    "fence.i": "PDF 18쪽: fence.i 제외 (Zifencei 확장)",
    "fence.tso": "PDF 9쪽: 인자 없는 fence 만 지원, 그 변형은 목록에 없음",
}


def main():
    ws = sorted(set(words()))
    base = decode(ws, "+m")
    extra = decode(ws, "+m,+zifencei,+zihintpause,+zicbom,+zicbop,+zicboz,+zicond")
    real_known = KNOWN_INSNS - PSEUDO
    print(f"인코딩 {len(ws)}개를 훑음: llvm 디코더가 인식한 명령 {len(base)}개 (RV32IM + Zicsr + 특권 기본)")
    missing = sorted(base - real_known)
    ours_only = sorted(real_known - base)
    print(f"\n[A] 디코더는 아는데 이 어셈블러가 모르는 명령: {len(missing)}개")
    unexplained = []
    for m in missing:
        why = OUT_OF_SCOPE.get(m)
        print(f"    {m:<12} {'-> 제외 대상: ' + why if why else '-> 설명 없음: 구현이 빠졌을 수 있음!'}")
        if not why:
            unexplained.append(m)
    print(f"\n[B] 이 어셈블러만 아는 (디코더가 인식 못 한) 이름: {len(ours_only)}개", ours_only)
    print(f"\n[C] 확장(zifencei/zihintpause/zicbo*/zicond)을 켜면 더 인식되는 명령: {sorted(extra - base)}")
    print(f"\n이 어셈블러가 알고 있는 실제 명령: {len(real_known)}개, 가상 명령: {len(PSEUDO)}개")
    print("\n결과:", "빠진 명령 없음 (모르는 것은 모두 PDF 제외 대상)" if not unexplained
          else f"설명 없는 누락: {unexplained}")
    return 1 if unexplained else 0


if __name__ == "__main__":
    sys.exit(main())
