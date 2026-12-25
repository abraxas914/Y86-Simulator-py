"""把 SEQ 的逐指令快照和 .yo 的汇编栏排成一张表。"""

import argparse
import contextlib
import io
import json
from pathlib import Path

from cpu import ADR, AOK, HLT, INS, Y86Simulator


STATUS = {AOK: "AOK", HLT: "HLT", ADR: "ADR", INS: "INS"}


def assembly_by_pc(program):
    assembly = {}
    for line in program.splitlines():
        machine_code, _, comment = line.partition("|")
        address, colon, data = machine_code.partition(":")
        if colon and data.strip():
            comment = comment.split("#", 1)[0].strip()
            label, separator, instruction = comment.partition(":")
            if separator and label and not any(char.isspace() for char in label):
                comment = instruction.strip()
            assembly[int(address, 16)] = " ".join(comment.split()) or data.strip()
    return assembly


def state_changes(before, after):
    changes = [
        f"%{reg}={value:#x}"
        for reg, value in after["REG"].items()
        if before["REG"][reg] != value
    ]
    changes.extend(
        f"{flag}={value}"
        for flag, value in after["CC"].items()
        if before["CC"][flag] != value
    )
    addresses = before["MEM"].keys() | after["MEM"].keys()
    for addr in sorted(addresses, key=int):
        old_word = before["MEM"].get(addr, 0)
        new_word = after["MEM"].get(addr, 0)
        if old_word != new_word:
            changes.append(f"M[{int(addr):#x}]={new_word:#x}")
    if before["STAT"] != after["STAT"]:
        changes.append(STATUS[after["STAT"]])
    return ", ".join(changes) or "-"


def print_instruction_trace(assembly, initial, states):
    print(f"{'Step':>4}  {'PC':>6}  {'Instruction':<31}  {'Next PC':>7}  Changes")
    before = initial
    for index, after in enumerate(states, 1):
        pc = before["PC"]
        instruction = assembly.get(pc, "(no listing)")
        changes = state_changes(before, after)
        print(f"{index:4}  {pc:#06x}  {instruction:<31}   {after['PC']:#06x}  {changes}")
        before = after


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("program", type=Path, help="Y86 .yo file")
    parser.add_argument("--states", type=Path, help="use an existing SEQ JSON trace")
    args = parser.parse_args()

    program = args.program.read_text()
    cpu = Y86Simulator()
    cpu.load_program(program.splitlines())
    cpu.dump_state()
    initial = cpu.trace.pop()
    if args.states:
        states = json.loads(args.states.read_text())
    else:
        with contextlib.redirect_stdout(io.StringIO()):
            cpu.run()
        states = cpu.trace
    print_instruction_trace(assembly_by_pc(program), initial, states)


if __name__ == "__main__":
    main()
