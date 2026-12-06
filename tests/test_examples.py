"""수업 예제 4개를 어셈블해서 RISC-V 에뮬레이터(unicorn)에서 실제로 실행한다.
CPUlator 의 장치(LEDR, HEX, KEY, SW, 타이머, JTAG UART, mtime, VGA 버퍼)는 메모리 훅으로 흉내 낸다.
인터럽트 자체는 걸 수 없어서, mcause 를 직접 써 넣고 핸들러를 호출해 본다."""
import os, struct, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from asm import assemble, ABI_NAMES  # noqa: E402
try:
    from unicorn import (Uc, UC_ARCH_RISCV, UC_MODE_RISCV32, UC_HOOK_MEM_READ,
                         UC_HOOK_MEM_WRITE, UC_HOOK_CODE)
    from unicorn import riscv_const as rc
    HAVE = True
except Exception:
    HAVE = False

EX = os.path.join(os.path.dirname(__file__), "..", "examples")
SENT = 0x100                       # 함수 호출이 끝나면 돌아올 가짜 주소
LEDR, HEX3_0, HEX5_4 = 0xFF200000, 0xFF200020, 0xFF200030
SWP, KEY = 0xFF200040, 0xFF200050
JTAG, TIMER, MTIME = 0xFF201000, 0xFF202000, 0xFF202100
SEG7 = [0x3F, 0x06, 0x5B, 0x4F, 0x66, 0x6D, 0x7D, 0x07, 0x7F, 0x6F, 0x77, 0x7C, 0x39, 0x5E, 0x79, 0x71]


class Board:
    def __init__(self, name):
        with open(os.path.join(EX, name), encoding="utf-8") as f:
            self.r = assemble(f.read(), name)
        assert self.r.ok, self.r.errors
        self.sym = {k: v[0] for k, v in self.r.symbols.items()}
        uc = self.uc = Uc(UC_ARCH_RISCV, UC_MODE_RISCV32)
        uc.mem_map(0, 0x10000000)               # SDRAM(+ 문자 버퍼 0x09000000)
        uc.mem_map(0xFF200000, 0x10000)         # 장치 영역
        uc.mem_write(0x10000, self.r.binary)
        self.writes, self.read_h, self.write_h, self.any_read = [], {}, {}, None
        uc.hook_add(UC_HOOK_MEM_WRITE, self._w, begin=0xFF200000, end=0xFF20FFFF)
        uc.hook_add(UC_HOOK_MEM_READ, self._r, begin=0xFF200000, end=0xFF20FFFF)
        self.uart = bytearray()
        self.edge = 0
        self.read_h[KEY + 12] = lambda: self.edge                     # Edgecapture: 1 을 쓰면 그 비트가 지워짐
        self.write_h[KEY + 12] = lambda v: setattr(self, "edge", self.edge & ~v)

    def _w(self, uc, access, addr, size, value, ud):
        self.writes.append((addr, value & ((1 << (8 * size)) - 1)))
        if addr == JTAG:
            self.uart.append(value & 0xFF)
        h = self.write_h.get(addr & ~3)
        if h:
            h(value)

    def _r(self, uc, access, addr, size, value, ud):
        if self.any_read:
            self.any_read(addr)
        h = self.read_h.get(addr & ~3)
        if h:
            uc.mem_write(addr & ~3, struct.pack("<I", h() & 0xFFFFFFFF))

    # ---- 보조
    def reg(self, n):
        n = ABI_NAMES.index(n) if isinstance(n, str) else n
        return self.uc.reg_read(getattr(rc, f"UC_RISCV_REG_X{n}"))

    def setreg(self, n, v):
        n = ABI_NAMES.index(n) if isinstance(n, str) else n
        self.uc.reg_write(getattr(rc, f"UC_RISCV_REG_X{n}"), v & 0xFFFFFFFF)

    def mem(self, addr, n=4):
        return bytes(self.uc.mem_read(addr, n))

    def w32(self, addr):
        return struct.unpack("<I", self.mem(addr))[0]

    def put32(self, addr, v):
        self.uc.mem_write(addr, struct.pack("<I", v & 0xFFFFFFFF))

    def last(self, addr):
        vals = [v for a, v in self.writes if a == addr]
        return vals[-1] if vals else None

    def run(self, count, start=None):
        self.uc.emu_start(self.sym["_start"] if start is None else start, 0, count=count)

    def call(self, label, count=200000, **regs):
        self.setreg("sp", 0x04000000)
        for k, v in regs.items():
            self.setreg(k, v)
        self.setreg("ra", SENT)
        self.uc.emu_start(self.sym[label], SENT, count=count)
        assert self.uc.reg_read(rc.UC_RISCV_REG_PC) == SENT, f"{label} 가 끝나지 않음"

    def trap(self, label, mcause, count=200000):
        """인터럽트가 걸린 것처럼 핸들러를 실행: mcause 설정, mret 이 가짜 주소로 돌아오게 함"""
        self.uc.reg_write(rc.UC_RISCV_REG_MCAUSE, mcause)
        self.uc.reg_write(rc.UC_RISCV_REG_MEPC, SENT)
        self.uc.reg_write(rc.UC_RISCV_REG_MSTATUS, 0x1880)   # MPP=M: mret 뒤에도 M 모드 유지(실제 하드웨어와 같음)
        self.setreg("sp", 0x04000000)
        self.uc.emu_start(self.sym[label], SENT, count=count)
        assert self.uc.reg_read(rc.UC_RISCV_REG_PC) == SENT, "mret 로 돌아오지 못함"


def seg2(n):
    return (SEG7[n // 10] << 8) | SEG7[n % 10]


@unittest.skipUnless(HAVE, "unicorn 없음")
class Stopwatch(unittest.TestCase):
    def board(self):
        b = Board("02_stopwatch.s")
        b.run(5000)                                   # 초기화 후 IDLE 루프까지
        return b

    def test_init(self):
        b = self.board()
        self.assertEqual(b.uc.reg_read(rc.UC_RISCV_REG_MTVEC), b.sym["HANDLER"])
        # (unicorn 은 mie 의 로컬 인터럽트 비트 16 이상을 저장하지 않아 mie 를 읽으면 0 이다.
        #  대신 csrs mie, t0 직전에 만든 t0 값이 맞는지 본다)
        self.assertEqual(b.reg("t0"), (1 << 16) | (1 << 18))
        self.assertTrue(b.uc.reg_read(rc.UC_RISCV_REG_MSTATUS) & 8)
        self.assertEqual(b.last(TIMER + 8), 500000)   # Periodl (장치가 하위 16비트만 저장)
        self.assertEqual(b.last(TIMER + 12), 7)       # Periodh
        self.assertEqual(b.last(TIMER + 4), 7)        # START|CONT|ITO
        self.assertEqual(b.last(KEY + 8), 3)
        self.assertEqual(b.last(HEX3_0), 0x3F3F3F3F)  # 00 00
        self.assertEqual(b.last(HEX5_4), 0x3F3F)
        self.assertEqual(b.reg("sp"), 0x04000000)

    def test_timer_trap_counts(self):
        b = self.board()
        run_, cs, sec, mn = (b.sym[n] for n in ("RUNNING", "CENTIS", "SECONDS", "MINUTES"))
        b.trap("HANDLER", 0x80000010)                 # 정지 상태: 변화 없음
        self.assertEqual(b.w32(cs), 0)
        b.put32(run_, 1)
        for _ in range(100):
            b.trap("HANDLER", 0x80000010)
        self.assertEqual((b.w32(cs), b.w32(sec)), (0, 1))
        self.assertEqual(b.last(HEX3_0), (seg2(1) << 16) | seg2(0))
        self.assertEqual(b.last(LEDR), 1)
        self.assertEqual(b.reg("sp"), 0x04000000)     # 핸들러가 스택을 원상복구
        b.put32(cs, 99); b.put32(sec, 59); b.put32(mn, 99)
        b.trap("HANDLER", 0x80000010)                 # 99:59.99 다음은 00:00.00
        self.assertEqual((b.w32(cs), b.w32(sec), b.w32(mn)), (0, 0, 0))
        b.put32(cs, 37); b.put32(sec, 12); b.put32(mn, 5)
        b.trap("HANDLER", 0x80000010)
        self.assertEqual(b.last(HEX3_0), (seg2(12) << 16) | seg2(38))
        self.assertEqual(b.last(HEX5_4), seg2(5))

    def test_key_trap(self):
        b = self.board()
        run_, sec = b.sym["RUNNING"], b.sym["SECONDS"]
        b.edge = 1
        b.trap("HANDLER", 0x80000012)                 # KEY0: 시작
        self.assertEqual(b.w32(run_), 1)
        b.edge = 1
        b.trap("HANDLER", 0x80000012)                 # KEY0: 정지
        self.assertEqual(b.w32(run_), 0)
        b.put32(run_, 1); b.put32(sec, 33); b.edge = 3
        b.trap("HANDLER", 0x80000012)                 # KEY1 이 같이 눌림: 리셋
        self.assertEqual((b.w32(run_), b.w32(sec)), (0, 0))
        self.assertEqual(b.last(KEY + 12), 3)         # 읽은 값을 그대로 써서 에지 비트를 지움
        self.assertEqual(b.edge, 0)


@unittest.skipUnless(HAVE, "unicorn 없음")
class Reaction(unittest.TestCase):
    def scenario(self, early):
        b = Board("03_reaction.s")
        st = dict(n=0, started=False, after=0, ledon=False, polls=0)
        mt = [0x1000]
        log = []

        def any_read(addr):
            mt[0] += 20000                              # 장치를 한 번 읽을 때마다 0.4 ms 흐름

        def mtime():
            log.append(("t", mt[0]))
            return mt[0]

        def edge():
            if not st["started"]:
                st["n"] += 1
                if st["n"] >= 3:
                    st["started"] = True
                    return 1
                return 0
            if early and not st["ledon"]:
                st["after"] += 1
                return 1 if st["after"] == 20 else 0
            if st["ledon"]:
                st["polls"] += 1
                if st["polls"] == 7:
                    log.append(("press",))
                    return 1
            return 0

        def ledw(v):
            st["ledon"] = bool(v & 0x200)
            if st["ledon"]:
                log.append(("led",))

        b.any_read = any_read
        b.read_h.update({MTIME: mtime, KEY + 12: edge, JTAG + 4: lambda: 0x00400000})
        b.write_h[LEDR] = ledw
        b.run(3_000_000)
        return b, log

    def test_measure(self):
        b, log = self.scenario(early=False)
        i_led = log.index(("led",))
        A = next(v for e in log[i_led:] if e[0] == "t" for v in [e[1]])
        i_press = log.index(("press",))
        B = next(e[1] for e in log[i_press:] if e[0] == "t")
        ms = (B - A) // 50000
        out = bytes(b.uart).decode()
        self.assertIn("Press KEY0 to start.\n", out)
        self.assertIn("Wait for LEDR9...\n", out)
        self.assertIn(f"Reaction time: {ms} ms\n", out)
        d = f"{ms:04d}"
        want = (SEG7[int(d[0])] << 24) | (SEG7[int(d[1])] << 16) | (SEG7[int(d[2])] << 8) | SEG7[int(d[3])]
        hex_writes = [v for a, v in b.writes if a == HEX3_0]
        self.assertIn(want, hex_writes)
        self.assertEqual(b.last(HEX5_4), 0)
        self.assertGreater(ms, 0)

    def test_too_early_fails(self):
        b, log = self.scenario(early=True)
        out = bytes(b.uart).decode()
        self.assertIn("FAIL: too early!\n", out)
        self.assertIn(0x71770638, [v for a, v in b.writes if a == HEX3_0])
        i_fail = [i for i, e in enumerate(log) if e == ("led",)]
        self.assertEqual(i_fail, [])                  # 일찍 눌렀으니 LEDR9 는 한 번도 켜지지 않았다


@unittest.skipUnless(HAVE, "unicorn 없음")
class Ball(unittest.TestCase):
    def test_frames(self):
        b = Board("04_bouncing_ball.s")
        b.put32(SWP, 5)                                # SW2-0 = 5 -> 속도 6
        main = b.sym["MAIN_LOOP"]
        frames = [0]

        def on_loop(uc, addr, size, ud):
            frames[0] += 1
            if frames[0] == 400:
                uc.emu_stop()
        b.uc.hook_add(UC_HOOK_CODE, on_loop, begin=main, end=main)
        b.run(3_000_000)
        self.assertEqual(frames[0], 400)
        x, y, bounces = b.reg("s1"), b.reg("s2"), b.reg("s6")
        self.assertTrue(0 <= x <= 152 and 0 <= y <= 112, (x, y))
        self.assertGreater(bounces, 0)
        self.assertEqual(b.reg("s8"), 6)               # 속도
        base = 0x03F00000
        for dy, dx in [(0, 0), (7, 7), (3, 4)]:        # 마지막으로 그린 공(8x8, 빨강 0xF800)
            px = base + ((y + dy) << 9) + ((x + dx) << 1)
            self.assertEqual(struct.unpack("<H", b.mem(px, 2))[0], 0xF800, (x, y, dx, dy))
        cb = 0x09000000
        self.assertEqual(b.mem(cb + (1 << 7) + 1, 7), b"BOUNCE:")
        self.assertEqual(b.mem(cb + (1 << 7) + 9, 4), f"{bounces:04d}".encode())
        self.assertEqual(b.mem(cb + (2 << 7) + 9, 1), b"6")
        self.assertEqual(b.mem(cb + (3 << 7) + 1, 36), b"KEY0 color  KEY1 reset  SW2-0 speed\0"[:36])


@unittest.skipUnless(HAVE, "unicorn 없음")
class Shell(unittest.TestCase):
    def session(self, text):
        b = Board("05_command_shell.s")
        q = list(text.encode())

        def data():
            if q:
                ch = q.pop(0)
                return 0x8000 | ch | (len(q) << 16)
            return 0
        b.read_h.update({JTAG: data, JTAG + 4: lambda: 0x00400000})
        b.put32(SWP, 0x2A5)
        b.run(4_000_000)
        return b, bytes(b.uart).decode(errors="replace")

    def test_commands(self):
        b, out = self.session(
            "HELP\rLED 0x155\rLED 7\rLED abc\rSW\rHEX 1234\rHEX ff00aa\rTIMER 500\rTIMER 0\rfoo\rSX\x7fW\r")
        self.assertIn("commands: HELP | LED <value> | HEX <digits> | SW | TIMER <ms>\n", out)
        self.assertIn("LEDR8-0 = 0x155\n", out)
        self.assertIn("LEDR8-0 = 0x7\n", out)
        self.assertIn("usage: LED <value>   e.g. LED 0x155\n", out)
        self.assertEqual(out.count("SW9-0 = 0x2A5 (677)\n"), 2)       # SW 와 백스페이스를 쓴 SX<DEL>W
        self.assertIn("LEDR9 toggles every 500 ms\n", out)
        self.assertIn("timer stopped\n", out)
        self.assertIn("unknown command: foo  (type HELP)\n", out)
        self.assertIn("\b \b", out)
        self.assertEqual(out.count("\n> "), 12)               # 명령 11개 + 마지막 대기 프롬프트
        led = [v for a, v in b.writes if a == LEDR]
        self.assertIn(0x155, led)
        hexw = [v for a, v in b.writes if a == HEX3_0]
        self.assertIn(0x065B4F66, hexw)                  # HEX 1234
        self.assertEqual(b.last(HEX3_0), 0x3F3F7777)     # HEX ff00aa
        self.assertEqual(b.last(HEX5_4), 0x7171)
        self.assertIn(24999999, [v for a, v in b.writes if a == TIMER + 8])
        self.assertIn(381, [v for a, v in b.writes if a == TIMER + 12])

    def test_timer_trap_toggles_led9(self):
        b, _ = self.session("")
        b.trap("HANDLER", 0x80000010)
        self.assertEqual(b.w32(b.sym["LED9"]), 1)
        self.assertEqual(b.last(LEDR) & 0x200, 0x200)
        b.trap("HANDLER", 0x80000010)
        self.assertEqual(b.w32(b.sym["LED9"]), 0)

    def test_helpers(self):
        b, _ = self.session("")
        for text, ok, val in [("0x1F", 1, 31), ("123", 1, 123), ("0xzz", 0, 0), ("12x", 0, 12),
                              ("", 0, 0), ("7 ", 1, 7)]:
            b.mem  # noqa
            addr = 0x200000
            b.uc.mem_write(addr, text.encode() + b"\0")
            b.call("PARSE_NUMBER", a0=addr)
            self.assertEqual((b.reg("a0"), b.reg("a1")), (ok, val), text)
        for ch, want in [("0", 0), ("9", 9), ("a", 10), ("F", 15), ("g", 0xFFFFFFFF), ("/", 0xFFFFFFFF)]:
            b.call("HEX_DIGIT", a0=ord(ch))
            self.assertEqual(b.reg("a0"), want, ch)
        for a, c, want in [("led", "LED", 1), ("LED", "LED", 1), ("LEDX", "LED", 0), ("hel", "HELP", 0)]:
            b.uc.mem_write(0x200000, a.encode() + b"\0")
            b.uc.mem_write(0x200100, c.encode() + b"\0")
            b.call("STR_EQ", a0=0x200000, a1=0x200100)
            self.assertEqual(b.reg("a0"), want, (a, c))


if __name__ == "__main__":
    unittest.main(verbosity=2)
