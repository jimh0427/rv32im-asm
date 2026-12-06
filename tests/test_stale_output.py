"""오류가 나면 이전 실행의 .bin/.lst 가 남아 있지 않아야 한다."""
import os, sys, tempfile, unittest, contextlib, io
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from asm import main  # noqa: E402


def run(args):
    err = io.StringIO()
    with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
        rc = main(args)
    return rc, err.getvalue()


class Stale(unittest.TestCase):
    def test_error_removes_old_outputs(self):
        with tempfile.TemporaryDirectory() as d:
            s = os.path.join(d, "prog.s")
            open(s, "w").write("nop\n")
            self.assertEqual(run([s])[0], 0)
            self.assertTrue(os.path.exists(os.path.join(d, "prog.bin")))
            open(s, "w").write("j nowhere\n")           # 정의 안 된 라벨
            rc, err = run([s])
            self.assertEqual(rc, 1)
            self.assertIn("error", err)
            self.assertFalse(os.path.exists(os.path.join(d, "prog.bin")))
            self.assertFalse(os.path.exists(os.path.join(d, "prog.lst")))
            self.assertIn("이전 출력 삭제", err)

    def test_custom_output_path_and_no_tmp_left(self):
        with tempfile.TemporaryDirectory() as d:
            s = os.path.join(d, "a.s"); o = os.path.join(d, "out", "x.bin")
            os.makedirs(os.path.dirname(o))
            open(s, "w").write("nop\n")
            self.assertEqual(run([s, "-o", o, "--no-lst"])[0], 0)
            open(s, "w").write("addi t0, t0, 99999\n")  # 범위 초과
            self.assertEqual(run([s, "-o", o, "--no-lst"])[0], 1)
            self.assertFalse(os.path.exists(o))
            self.assertEqual([f for f in os.listdir(d) if f.endswith(".tmp")], [])

    def test_no_old_files_ok(self):
        with tempfile.TemporaryDirectory() as d:
            s = os.path.join(d, "p.s"); open(s, "w").write("bogus x\n")
            self.assertEqual(run([s])[0], 1)


if __name__ == "__main__":
    unittest.main()
