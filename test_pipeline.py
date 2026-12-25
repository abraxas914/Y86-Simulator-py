"""验证流水线与顺序版的一致性，以及仅看最终状态会漏掉的转发和停顿。"""

import json
import unittest
from pathlib import Path

from cpu import ADR, AOK, INS, Y86Simulator
from pipe import PipelineSimulator


ROOT = Path(__file__).resolve().parent


def run_pipeline(program, *, forwarding=True, mem_size=8192):
    cpu = PipelineSimulator(mem_size, forwarding=forwarding)
    cpu.load_program(program.splitlines())
    for _ in range(1000):
        cpu.step()
        if cpu.STAT != AOK:
            return cpu
    raise AssertionError("pipeline did not halt within 1000 cycles")


class PipelineTests(unittest.TestCase):
    def fixture(self, name):
        return (ROOT / "test" / f"{name}.yo").read_text()

    def test_final_state_and_pc_sequence(self):
        for path in sorted((ROOT / "test").glob("*.yo")):
            expected = json.loads((ROOT / "answer" / f"{path.stem}.json").read_text())
            for forwarding in (True, False):
                with self.subTest(program=path.stem, forwarding=forwarding):
                    cpu = run_pipeline(path.read_text(), forwarding=forwarding)
                    self.assertEqual(cpu.machine_state(), expected[-1])
                    self.assertEqual(cpu.completed_pcs, [0] + [state["PC"] for state in expected[:-1]])

    def test_alu_uses_younger_producer(self):
        cpu = run_pipeline(self.fixture("prog8"))
        # rrmovq 位于 0x14，两个更早的 irmovq 都写 %rdx。
        consumer = next(row for row in cpu.cycle_trace if row["D"] == 0x14)
        self.assertIn(("A", "rdx", "E.valE"), consumer["forwarding"])
        self.assertEqual(cpu.machine_state()["REG"]["rax"], 3)
        self.assertEqual(cpu.summary()["data_stalls"], 0)

    def test_load_use_stalls_once_and_then_forwards(self):
        cpu = run_pipeline(self.fixture("prog5"))
        stalls = [i for i, row in enumerate(cpu.cycle_trace) if row["stall"] == "load-use"]
        self.assertEqual(len(stalls), 1)
        stall = cpu.cycle_trace[stalls[0]]
        resumed = cpu.cycle_trace[stalls[0] + 1]
        self.assertEqual((stall["F"], stall["D"]), (resumed["F"], resumed["D"]))
        self.assertIsNone(resumed["E"])
        self.assertIn(("B", "rax", "M.valM"), resumed["forwarding"])

    def test_pop_rsp_forwards_memory_value(self):
        # irmovq $0x100,%rsp; irmovq $0x40,%rax; pushq %rax;
        # popq %rsp; rrmovq %rsp,%rbx; halt
        cpu = run_pipeline("0: 30f40001000000000000 30f04000000000000000 a00f b04f 2043 00")
        self.assertEqual(cpu.machine_state()["REG"]["rbx"], 0x40)
        self.assertTrue(any(("A", "rsp", "M.valM") in row["forwarding"] for row in cpu.cycle_trace))

    def test_fetch_faults_preserve_older_writes(self):
        cases = [
            ("0: 30f02a00000000000000 ff", 11, INS, 0xA),
            ("0: 30f02a00000000000000 30f1", 12, ADR, 0xA),
            ("0: 30f02a00000000000000 701300000000000000", 19, ADR, 0x13),
        ]
        for program, mem_size, status, fault_pc in cases:
            for forwarding in (True, False):
                with self.subTest(program=program, forwarding=forwarding):
                    seq = Y86Simulator(mem_size)
                    seq.load_program(program.splitlines())
                    seq.simulate()
                    pipe = run_pipeline(program, forwarding=forwarding, mem_size=mem_size)
                    self.assertEqual(seq.STAT, status)
                    self.assertEqual(seq.PC, fault_pc)
                    self.assertEqual(seq.machine_state()["REG"]["rax"], 42)
                    self.assertEqual(pipe.machine_state(), seq.machine_state())

    def test_forwarding_reduces_asum_stalls(self):
        program = self.fixture("asum")
        with_forwarding = run_pipeline(program)
        without_forwarding = run_pipeline(program, forwarding=False)
        self.assertEqual(with_forwarding.machine_state(), without_forwarding.machine_state())
        self.assertEqual(with_forwarding.summary()["load_use_stalls"], 4)
        self.assertLess(with_forwarding.summary()["data_stalls"], without_forwarding.summary()["data_stalls"])
        self.assertLess(with_forwarding.summary()["cycles"], without_forwarding.summary()["cycles"])


if __name__ == "__main__":
    unittest.main()
