#!/usr/bin/env python3
"""정적 검사: 어셈블한 .text 를 capstone(독립 디스어셈블러)으로 한 워드씩 풀어서
  1) 디코딩이 안 되는 워드가 없는지 (.align 으로 생긴 0 패딩은 따로 센다)
  2) 분기/jal 의 목적지가 모두 라벨 주소와 정확히 맞는지
를 확인한다.  사용: python tools/static_check.py prog.s ..."""
import os, struct, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from capstone import Cs, CS_ARCH_RISCV, CS_MODE_RISCV32
from asm import assemble, TEXT_START

BRANCHES = {"beq", "bne", "blt", "bge", "bltu", "bgeu", "beqz", "bnez", "bltz", "bgez",
            "blez", "bgtz", "bgt", "ble", "bgtu", "bleu", "j", "jal"}


def check(path):
    with open(path, encoding="utf-8") as f:
        r = assemble(f.read(), os.path.basename(path))
    assert r.ok, r.errors
    text = r.binary[:r.sizes["text"]]
    md = Cs(CS_ARCH_RISCV, CS_MODE_RISCV32)
    labels = {v[0] for k, v in r.symbols.items() if v[1] in "TDB"}
    bad, targets, zero_pad, n = [], 0, 0, 0
    for off in range(0, len(text), 4):
        addr = TEXT_START + off
        w = struct.unpack_from("<I", text, off)[0]
        ins = list(md.disasm(text[off:off + 4], addr))
        if not ins:
            if w == 0:
                zero_pad += 1
            else:
                bad.append((hex(addr), hex(w), "디코딩 실패"))
            continue
        n += 1
        i = ins[0]
        if i.mnemonic in BRANCHES:
            t = addr + int(i.op_str.split(",")[-1].strip(), 0)
            targets += 1
            if t not in labels:
                bad.append((hex(addr), hex(w), f"{i.mnemonic} {i.op_str} -> {t:#x} 는 라벨 주소가 아님"))
    return n, targets, zero_pad, bad


if __name__ == "__main__":
    rc = 0
    for p in sys.argv[1:]:
        n, t, z, bad = check(p)
        print(f"{os.path.basename(p)}: 명령 {n}개 디코딩 OK, 분기/점프 목적지 {t}개가 라벨과 일치, "
              f"0 패딩 {z}개, 문제 {len(bad)}개")
        for b in bad:
            print("   !", *b)
            rc = 1
    sys.exit(rc)
