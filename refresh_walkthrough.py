"""Refresh the offline SEQ page from cpu.py and the repository's test/answer pairs."""
import inspect
import json
import re
import sys
from pathlib import Path

import cpu

ROOT = Path(__file__).resolve().parent
STAGES = ['fetch', 'decode', 'execute', 'memory_stage', 'write_back', 'update_pc']
FIELDS = 'PC icode ifun rA rB valC valP valA valB valE valM Cnd STAT'.split()


def collect(path):
    machine = cpu.Y86Simulator()
    with path.open() as stream:
        machine.load_program(stream)
    listing = {}
    for line in path.read_text().splitlines():
        match = re.match(r'\s*(0x\w+):\s*([a-fA-F0-9]+)\s*\|(.*)', line)
        if match:
            address, raw, text = match.groups()
            asm = text.split('#')[0].split(':')[-1]
            asm = re.sub(r',\s*', ', ', ' '.join(asm.split()))
            listing[int(address, 16)] = dict(pc=int(address, 16), asm=asm,
                                            bytes=bytes.fromhex(raw).hex(' ').upper().split())
    program, frames, hits, events = [], [], {}, []
    source = cpu.Y86Simulator.fetch.__code__.co_filename

    def capture(phase):
        state = {k: getattr(machine, k) for k in FIELDS}
        state.update(machine.CC)
        state.update({name.upper(): str(machine.REG[i]) for i, name in machine.REG_NAMES.items()})
        for key in ('valA', 'valB', 'valC', 'valE', 'valM'):
            state[key] = str(state[key])
        frames.append(dict(idx=max(0, len(program)-1), phase=phase, s=state, hits=hits.copy(), events=events.copy()))

    def record(frame, event, arg):
        if frame.f_code.co_filename != source or event not in ('line', 'return'):
            return record
        name = frame.f_code.co_name
        if event == 'line':
            lines = hits.setdefault(name, [])
            if frame.f_lineno not in lines:
                lines.append(frame.f_lineno)
        values = {k: str(v) for k, v in frame.f_locals.items() if isinstance(v, (int, bool))}
        if name == 'write_registers':
            for key in ('dstE', 'dstM'):
                target = frame.f_locals[key]
                if target != cpu.RNONE:
                    values['%'+machine.REG_NAMES[target]] = str(machine.REG[target])
        if event == 'return' and arg is not None:
            values['return'] = str(arg)
        events.append([name, frame.f_lineno, event, values])
        return record

    def wrap(phase, method):
        def stage():
            hits.clear()
            events.clear()
            pc = machine.PC
            if phase == 1:
                row = listing[pc].copy()
                if machine.memory[pc:pc+len(row['bytes'])] != bytes.fromhex(''.join(row['bytes'])):
                    raise ValueError(f'{path}:{pc} code changed')
                program.append(row)
            old_trace = sys.gettrace()
            try:
                sys.settrace(record)
                method()
            finally:
                sys.settrace(old_trace)
            row = program[-1]
            if phase == 2:
                row['src'] = machine.source_registers(machine.icode, machine.rA, machine.rB)
            if phase == 5:
                row['dst'] = machine.destination_registers(machine.icode, machine.rA, machine.rB, machine.Cnd)
            capture(phase)
        return stage

    capture(0)
    for phase, name in enumerate(STAGES, 1):
        setattr(machine, name, wrap(phase, getattr(machine, name)))
    machine.simulate()
    expected = json.loads((ROOT / 'answer' / (path.stem+'.json')).read_text())
    if machine.trace != expected or len(expected) != len(program):
        raise ValueError(f'{path}: instruction snapshots differ from answer')
    return dict(program=program, frames=frames)


def main():
    paths = sorted((ROOT/'test').glob('*.yo'), key=lambda p: (not p.stem.startswith('prog'), len(p.name), p.name))
    cases = {p.name: collect(p) for p in paths}
    methods = {}
    for name, method in inspect.getmembers(cpu.Y86Simulator, inspect.isfunction):
        lines, start = inspect.getsourcelines(method)
        methods[name] = [[i, line[4:].rstrip()] for i, line in enumerate(lines, start)]
    data = json.dumps(dict(cases=cases, methods=methods), ensure_ascii=False, separators=(',', ':'))
    page = ROOT/'seq-walkthrough.html'
    html = page.read_text()
    start = html.index('>', html.index('<script id="reference"')) + 1
    end = html.index('</script>', start)
    page.write_text(html[:start] + data.replace('<', r'\u003c') + html[end:])
    print(len(cases), 'programs,', sum(len(c['program']) for c in cases.values()), 'instructions,',
          sum(len(c['frames']) for c in cases.values()), 'frames verified')


if __name__ == '__main__':
    main()
