"""五级 Y86-64 流水线，支持数据转发和逐周期轨迹。"""

import argparse
import json
from dataclasses import dataclass
from pathlib import Path

from cpu import AOK, I_CALL, I_JMP, I_RET, RNONE, Instruction, Y86Simulator
from show_trace import STATUS, assembly_by_pc


@dataclass(frozen=True)
class ExecuteLatch:
    instruction: Instruction
    valA: int
    valB: int


@dataclass(frozen=True)
class MemoryLatch:
    instruction: Instruction
    valA: int
    valE: int
    dstE: int
    dstM: int
    next_pc: int


@dataclass(frozen=True)
class WriteBackLatch:
    instruction: Instruction
    valE: int
    valM: int
    dstE: int
    dstM: int
    next_pc: int
    stat: int


class PipelineSimulator(Y86Simulator):
    def __init__(self, mem_size=8192, *, forwarding=True):
        super().__init__(mem_size)
        self.forwarding = forwarding
        self.fetch_pc = 0
        # None 表示该阶段为空。D 保存原始译码字段，E/M/W 各保存阶段间的结果。
        self.D = None
        self.E = None
        self.M = None
        self.W = None
        self.cycle_trace = []
        self.completed_pcs = []

    def execute_latch(self, stage):
        instr = stage.instruction
        valE, dstE, dstM, next_pc = 0, RNONE, RNONE, instr.valP
        if instr.stat == AOK:
            valE, cnd, cc = self.execute_instruction(
                instr.icode, instr.ifun, stage.valA, stage.valB, instr.valC
            )
            if cc is not None:
                self.CC.update(cc)
            dstE, dstM = self.destination_registers(instr.icode, instr.rA, instr.rB, cnd)
            next_pc = self.next_pc(instr.icode, cnd, instr.valP, instr.valC, 0)
        return MemoryLatch(instr, stage.valA, valE, dstE, dstM, next_pc)

    def memory_latch(self, stage):
        instr = stage.instruction
        valM, stat, next_pc = 0, instr.stat, stage.next_pc
        if stat == AOK:
            valM, stat = self.access_memory(instr.icode, stage.valA, stage.valE, instr.valP)
            if instr.icode == I_RET:
                next_pc = valM
        return WriteBackLatch(instr, stage.valE, valM, stage.dstE, stage.dstM, next_pc, stat)

    def commit(self, stage):
        self.write_registers(stage.dstE, stage.valE, stage.dstM, stage.valM)
        self.completed_pcs.append(stage.instruction.pc)
        self.STAT = stage.stat
        self.PC = stage.next_pc if stage.stat == AOK else stage.instruction.pc

    def decode_stall(self, srcA, srcB, execute_result, memory_result):
        sources = {srcA, srcB} - {RNONE}
        if self.forwarding:
            # E 的 dstM 需要等到 M 才有值，连 E 的 dstE 恰好同名也得等。
            if execute_result and execute_result.dstM in sources:
                return "load-use"
        else:
            for producer in (execute_result, memory_result):
                if producer and sources.intersection((producer.dstE, producer.dstM)):
                    return "raw"
        return None

    def read_operand(self, src, execute_result, memory_result):
        # E 是较新的指令。M 内部 valM 的优先级高于 valE，例如 popq %rsp。
        if self.forwarding and src != RNONE:
            if execute_result and src == execute_result.dstE:
                return execute_result.valE, "E.valE"
            if memory_result and src == memory_result.dstM:
                return memory_result.valM, "M.valM"
            if memory_result and src == memory_result.dstE:
                return memory_result.valE, "M.valE"
        # 当前拍的 W 先写回，D 从寄存器文件读取时可以直接看到它。
        return self.REG[src], "REG"

    def step(self):
        """根据当前流水线寄存器计算一拍，然后同时更新它们。"""
        D, E, M, W = self.D, self.E, self.M, self.W
        row = {
            "cycle": len(self.cycle_trace) + 1,
            "F": self.fetch_pc,
            "D": D.pc if D else None,
            "E": E.instruction.pc if E else None,
            "M": M.instruction.pc if M else None,
            "W": W.instruction.pc if W else None,
            "forwarding": [],
            "stall": None,
            "control": None,
        }
        self.cycle_trace.append(row)

        if W:
            self.commit(W)
            if self.STAT != AOK:
                row["control"] = STATUS[self.STAT]
                self.fetch_pc = self.D = self.E = self.M = self.W = None
                return

        next_W = self.memory_latch(M) if M else None
        if next_W and next_W.stat != AOK:
            # 保留出错指令的写回。更年轻的 E 指令不能更新条件码。
            row["control"] = f"{STATUS[next_W.stat]} -> W"
            self.fetch_pc = self.D = self.E = self.M = None
            self.W = next_W
            return

        next_M = self.execute_latch(E) if E else None
        next_E = None
        if D:
            srcA, srcB = RNONE, RNONE
            if D.stat == AOK:
                srcA, srcB = self.source_registers(D.icode, D.rA, D.rB)
            row["stall"] = self.decode_stall(srcA, srcB, next_M, next_W)
            if not row["stall"]:
                valA, fromA = self.read_operand(srcA, next_M, next_W)
                valB, fromB = self.read_operand(srcB, next_M, next_W)
                next_E = ExecuteLatch(D, valA, valB)
                for operand, src, origin in (("A", srcA, fromA), ("B", srcB, fromB)):
                    if origin != "REG":
                        row["forwarding"].append((operand, self.REG_NAMES[src], origin))

        next_pc = self.fetch_pc
        if row["stall"]:
            next_D = D
        else:
            next_D = None
            if self.fetch_pc is not None:
                next_D = self.fetch_instruction(self.fetch_pc)
                next_pc = next_D.valP
                if next_D.stat != AOK or next_D.icode in (I_JMP, I_CALL, I_RET):
                    next_pc = None
                    row["control"] = "hold F"
            if (
                next_M
                and next_M.instruction.stat == AOK
                and next_M.instruction.icode in (I_JMP, I_CALL)
            ):
                next_pc = next_M.next_pc
                row["control"] = f"E -> {next_pc:#x}"
            if next_W and next_W.instruction.icode == I_RET:
                next_pc = next_W.next_pc
                row["control"] = f"M -> {next_pc:#x}"

        self.fetch_pc = next_pc
        self.D, self.E, self.M, self.W = next_D, next_E, next_M, next_W

    def simulate(self):
        while self.STAT == AOK:
            self.step()

    def run(self):
        """运行至停机并输出适合脚本读取的逐拍轨迹。"""
        self.simulate()
        result = self.summary()
        result["trace"] = self.cycle_trace
        print(json.dumps(result, indent=2))

    def summary(self):
        return {
            "cycles": len(self.cycle_trace),
            "data_stalls": sum(row["stall"] is not None for row in self.cycle_trace),
            "load_use_stalls": sum(row["stall"] == "load-use" for row in self.cycle_trace),
            "forwarded_operands": sum(len(row["forwarding"]) for row in self.cycle_trace),
            "completed_pcs": self.completed_pcs,
            "state": self.machine_state(),
        }


def print_cycle_trace(cpu, assembly):
    def label(pc):
        if pc is None:
            return "-"
        text = assembly.get(pc, "")
        mnemonic = text.split(maxsplit=1)[0] if text else ""
        return f"{pc:03x} {mnemonic}".rstrip()

    print(f"{'Cycle':>5}  {'F':<13} {'D':<13} {'E':<13} {'M':<13} {'W':<13}  Events")
    for row in cpu.cycle_trace:
        stages = " ".join(f"{label(row[stage]):<13}" for stage in ("F", "D", "E", "M", "W"))
        events = [f"{operand} %{reg} <- {origin}" for operand, reg, origin in row["forwarding"]]
        if row["stall"]:
            events.append(f"{row['stall']}: hold F/D, bubble E")
        if row["control"]:
            events.append(row["control"])
        print(f"{row['cycle']:5}  {stages}  {', '.join(events)}")

    result = cpu.summary()
    state = result["state"]
    print(f"Cycles: {result['cycles']} | Data stalls: {result['data_stalls']} "
          f"| Load-use stalls: {result['load_use_stalls']} "
          f"| Forwarded operands: {result['forwarded_operands']}")
    print(f"STAT={STATUS[state['STAT']]} PC={state['PC']:#x} "
          f"%rax={state['REG']['rax']:#x} %rsp={state['REG']['rsp']:#x}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("program", type=Path, help="Y86 .yo file")
    parser.add_argument("--no-forwarding", action="store_true", help="wait for write-back")
    parser.add_argument("--json", action="store_true", help="print the cycle trace and final state as JSON")
    args = parser.parse_args()

    program = args.program.read_text()
    cpu = PipelineSimulator(forwarding=not args.no_forwarding)
    cpu.load_program(program.splitlines())
    if args.json:
        cpu.run()
    else:
        cpu.simulate()
        print_cycle_trace(cpu, assembly_by_pc(program))


if __name__ == "__main__":
    main()
