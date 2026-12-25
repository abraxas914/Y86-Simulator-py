import sys
import json
import struct
from dataclasses import dataclass

# --- 常量定义 ---
AOK, HLT, ADR, INS = 1, 2, 3, 4

RAX, RCX, RDX, RBX, RSP, RBP, RSI, RDI = 0, 1, 2, 3, 4, 5, 6, 7
R8, R9, R10, R11, R12, R13, R14, RNONE = 8, 9, 10, 11, 12, 13, 14, 15

I_HALT, I_NOP, I_RRMOVQ, I_IRMOVQ = 0, 1, 2, 3
I_RMMOVQ, I_MRMOVQ, I_ALU, I_JMP = 4, 5, 6, 7
I_CALL, I_RET, I_PUSHQ, I_POPQ = 8, 9, 10, 11

# 这些指令格式和数据通路规则也供五级流水线使用。 都是tuple
REG_BYTE = (I_RRMOVQ, I_IRMOVQ, I_RMMOVQ, I_MRMOVQ, I_ALU, I_PUSHQ, I_POPQ)
CONSTANT = (I_IRMOVQ, I_RMMOVQ, I_MRMOVQ, I_JMP, I_CALL)
STACK = (I_PUSHQ, I_POPQ, I_CALL, I_RET)


@dataclass(frozen=True)
class Instruction:
    pc: int
    icode: int = I_NOP
    ifun: int = 0
    rA: int = RNONE
    rB: int = RNONE
    valC: int = 0
    valP: int = 0
    stat: int = AOK


class Y86Simulator:
    def __init__(self, mem_size=8192): # 8kb 的虚拟内存空间
        """初始化一台顺序执行的 Y86-64 模拟器。

        参数：
            mem_size: 模拟内存的字节数，默认 8192（8 KiB）。

        创建清零的内存和寄存器，将 PC 设为 0、状态设为 AOK，
        初始化条件码、阶段间暂存值和用于记录执行快照的 trace。"""
        self.REG_NAMES = {
            0: "rax", 1: "rcx", 2: "rdx", 3: "rbx", 4: "rsp", 5: "rbp", 6: "rsi", 7: "rdi",
            8: "r8", 9: "r9", 10: "r10", 11: "r11", 12: "r12", 13: "r13", 14: "r14"
        }
        self.mem_size = mem_size
        self.memory = bytearray(mem_size)
        self.PC = 0
        self.STAT = AOK # all okay
        
        self.REG = {i: 0 for i in range(15)} 
        '''
        实例属性：self.REG 就是挂在模拟器实例（self）上的一个 Python 字典（dict），写在 __init__ 初始化方法里，用来保存整个 CPU 的寄存器状态。
        代表硬件里的“寄存器文件”（Register File）：字典的键（key）是寄存器编号，值（value）是该寄存器当前存着的 64 位整数。
        按 Y86-64 的编号规则，0 到 14 刚好对应 15 个通用寄存器（0 是 %rax，2 是 %rdx，3 是 %rbx，4 是 %rsp，一直到 14 的 %r14）。
        像 irmovq、nop 这类指令不需要读源寄存器，source_registers() 会返回 RNONE。
        如果字典里没有 15 这个键，读阶段一旦直接执行 self.REG[srcA]，Python 就会直接抛出 KeyError: 15 崩溃。
        提前塞一个 self.REG[RNONE] = 0，就算直接查表也能拿到 0。
        写的时候也有校验再写的哨兵 if dstE != RNONE: 做拦截，所以 self.REG[15] 永远不会被改脏，一直保持为 0。
        '''
        self.REG[RNONE] = 0  # 再额外追加键 RNONE（通常是 0xF，即十进制 15），设为 0; 得到的是一个包含 16 个键（0 ~ 15）的字典，所有值都是 0。
        
        self.CC = {"ZF": 1, "SF": 0, "OF": 0}
        # ZF 初始为 1（表示上一次运算结果为 0）; 初始状态下 %rax 本就是 0、ZF 本就是 1，清零后没有任何状态发生改变。
        
        # CPU 内部暂存器 / 数据通路状态变量 (用于在多周期状态机的各阶段间传递当前指令的数据)
        self.icode = I_NOP
        self.ifun = 0
        self.rA = RNONE
        self.rB = RNONE
        self.valC = 0
        self.valP = 0
        self.valA = 0
        self.valB = 0
        self.valE = 0
        self.valM = 0
        self.Cnd = False

        self.trace = []

    # ---------------- 辅助方法 ----------------
    def to_signed64(self, val):
        """将整数的低 64 位解释为二进制补码有符号数。

        参数：val 为待转换的整数，超出 64 位的高位会被丢弃。
        返回：范围为 -2^63 到 2^63-1 的 Python 整数。"""
        val = val & 0xFFFFFFFFFFFFFFFF # Bitwise AND 任何数和它做 & 运算，只保留最低的 64 位，高位全部丢弃。
        # 强行给 Python 的整数套上固定位宽（如 64 位）和补码（Two's Complement）的规则
        if val & 0x8000000000000000:
            val -= 0x10000000000000000
        return val
    
    def sign_extend(self, val, bits=64):
        """将整数的低 bits 位按二进制补码解释为有符号数。

        参数：val 为待解释的整数；bits 为位宽，默认为 64。
        返回：相应的 Python 有符号整数。bits 应为正整数。"""
        sign_bit = 1 << (bits - 1)
        return (val & (sign_bit - 1)) - (val & sign_bit)
    
    def uint64(self, val):
        """取整数的低 64 位，得到无符号表示。

        参数：val 为待截断的整数，可以为负数。
        返回：范围为 0 到 2^64-1 的整数。"""
        return val & 0xFFFFFFFFFFFFFFFF
        
    def valid_address(self, addr, size):
        """检查从 addr 开始、长度为 size 字节的内存区域是否越界。

        参数：addr 为起始地址，size 为访问字节数；调用方应提供非负长度。
        返回：区域位于模拟内存范围内时为 True，否则为 False。"""
        return 0 <= addr and addr + size <= self.mem_size

    def read_mem(self, addr, size):
        """从模拟内存读取一个字节或一个 8 字节整数。

        参数：addr 为起始地址，size 为字节数（实际支持 1 或 8）。
        返回：读取到的无符号整数；8 字节数据按小端序解释。
        若地址越界，将 STAT 设为 ADR 并返回 0；其他长度也返回 0。"""
        if not self.valid_address(addr, size):
            self.STAT = ADR
            return 0
        data = self.memory[addr : addr+size]
        if size == 1:
            return data[0]
        elif size == 8:
            return struct.unpack('<Q', data)[0]
        return 0

    def write_mem(self, addr, size, val):
        """向模拟内存写入一个 8 字节整数。

        参数：addr 为起始地址，size 为字节数，val 为待写入的值。
        size 为 8 时，取 val 的低 64 位并按小端序写入；其他长度不写入。
        若地址越界，将 STAT 设为 ADR。无返回值。"""
        if not self.valid_address(addr, size):
            self.STAT = ADR
            return
        if size == 8:
            self.memory[addr : addr+size] = struct.pack('<Q', self.uint64(val))
            
    def check_cond(self, ifun):
        """根据上一次 OPq 设置的条件码，判断条件传送或跳转是否成立。

        参数：ifun 为指令功能码。返回条件判断结果（0/1 或布尔值）；
        不支持的功能码返回 False。本方法只读取条件码，不修改它们。

        三个条件码都是 0 或 1：
            ZF（zero flag）：结果为 0 时为 1。
            SF（sign flag）：截断到 64 位后的结果为负时为 1。
            OF（overflow flag）：有符号加减的真实结果超出 64 位范围时为 1。

        运算符 ^ 是按位异或：两个输入不同时结果为 1，相同时为 0；
        | 是按位或：至少一个输入为 1 时结果为 1；not 是逻辑取反，
        and 是逻辑与。由于这里的条件码只有 0 和 1，这些表达式可用于
        判断条件真假。注意 ^ 是异或，不是乘方（乘方使用 **）。

        有符号比较要用 SF ^ OF 判断结果是否小于 0：没有溢出时看 SF；
        发生溢出时，截断后的符号可能与真实结果相反，因此要翻转 SF。
        例如用 8 位演示：127 - (-1) 的真实结果为 128，超出范围，
        截断后是 -128，此时 SF=1、OF=1，SF ^ OF=0，表示真实结果不小于 0。

        如果此前计算的是 A - B，各功能码的含义为：
            0：无条件成立        True
            1：A <= B           (SF ^ OF) | ZF
            2：A <  B           SF ^ OF
            3：A == B           ZF
            4：A != B           not ZF
            5：A >= B           not (SF ^ OF)
            6：A >  B           not (SF ^ OF) and not ZF
        这些比较含义依赖此前执行的是 A - B；本方法本身不做减法。"""
        zf, sf, of = self.CC["ZF"], self.CC["SF"], self.CC["OF"]
        if ifun == 0: return True                  
        if ifun == 1: return (sf ^ of) | zf        
        if ifun == 2: return sf ^ of               
        if ifun == 3: return zf                    
        if ifun == 4: return not zf                
        if ifun == 5: return not (sf ^ of)         
        if ifun == 6: return not (sf ^ of) and not zf 
        return False

    # ---------------- 顺序 CPU 与流水线共用的单指令规则 ----------------

    def fetch_instruction(self, pc):
        """从给定 PC 读取并解析一条指令，供顺序版和流水线共用。

        参数：pc 为指令首字节在模拟内存中的地址。
        返回：Instruction 对象，包含 icode、ifun、寄存器编号、常数
            valC、顺序下一条地址 valP 以及指令状态 stat。
        地址越界、非法指令或 halt 分别通过 stat 返回 ADR、INS 或 HLT；
        本方法不更新模拟器的 PC。"""
        if not self.valid_address(pc, 1): # 先确认以 pc 为起点、长度为 1 字节的内存区域是否合法（没有越界或访问未分配地址）
            return Instruction(pc, stat=ADR)

        byte0 = self.read_mem(pc, 1)
        icode = byte0 >> 4
        ifun = byte0 & 0x0F

        if not I_HALT <= icode <= I_POPQ: # 本质上是数字代码比较 相当于：0 <= icode <= 11
            return Instruction(pc, icode, ifun, stat=INS)
        if icode in (I_RRMOVQ, I_JMP): # 这几条指令类型是有功能的；而且有范围限制 
            max_ifun = 6
        elif icode == I_ALU:
            max_ifun = 3
        else:
            max_ifun = 0
        if ifun > max_ifun:
            return Instruction(pc, icode, ifun, stat=INS)
        if icode == I_HALT: # 如果前面已经检查过 发现是一条合法的 halt 指令，就更新 stat
            return Instruction(pc, icode, ifun, stat=HLT)

        # 游标先跨过首字节，再依次跨过寄存器字节和常数。按顺序从左往右走，读完当前字段后把游标挪到它后面
        # advance the cursor past the first byte
        ''' 不是每条指令都有这三个部分，所以代码要根据 icode 判断该读哪些字段。
        ┌──────────────┬──────────────────┬─────────────────┐
        │ 指令首字节    │ 寄存器字节        │ 常数字段         │
        │ icode + ifun │ rA + rB          │ valC            │
        │ 1 字节       │ 可选，1 字节      │ 可选，8 字节    │
        └──────────────┴──────────────────┴─────────────────┘
        最后的 cursor 会作为 valP 保存。

        为什么它就是 valP？

        因为游标从指令开头开始，依次跨过了首字节、可能存在的寄存器字节和可能存在的常数。全部读完后，它正好指向当前指令后面的那个地址。
        这里的 valP 是顺序下一条地址；如果当前指令是跳转或者调用，最终 PC 可能会改为跳转目标，而不是 valP。
        '''
        cursor = pc + 1 # 在运行这一段之前，模拟器已经把地址 pc 上的第 1 个字节读走了（用来拆分操作码 icode 和功能码 ifun）
        rA = rB = RNONE # 根据指令类型，判断后面有没有寄存器字节和常数字段
        valC = 0
        if icode in REG_BYTE: # 一个 Python 元组，列出了指令编码中需要寄存器字节的指令大类。
            if not self.valid_address(cursor, 1):
                return Instruction(pc, icode, ifun, stat=ADR)
            reg_byte = self.read_mem(cursor, 1) # reg_byte：小写，是实际从内存里读出来的那个寄存器字节。
            rA = reg_byte >> 4
            rB = reg_byte & 0x0F
            cursor += 1
        if icode in CONSTANT: # 一个元组，列出指令编码中带有 8 字节常数字段的指令类型。
            if not self.valid_address(cursor, 8):
                return Instruction(pc, icode, ifun, stat=ADR)
            valC = self.read_mem(cursor, 8) # 把这个常数字段读出来，保存到：valC
            cursor += 8
        return Instruction(pc, icode, ifun, rA, rB, valC, cursor) # 这一行把解析好的信息打包成一个 Instruction 对象。
        # 这里叫“常数”，但它在不同指令中承担的角色不同：
        # 指令	valC 的作用
        # irmovq	要放进寄存器的立即数
        # rmmovq、mrmovq	内存地址计算中的位移
        # jmp、jXX	跳转目标地址
        # call	被调用函数的目标地址
        

    def source_registers(self, icode, rA, rB):
        """根据指令类型选择译码阶段需要读取的两个源寄存器。

        参数：icode 为操作码；rA、rB 为指令中编码的寄存器编号。
        返回：(srcA, srcB)，不需要的源寄存器用 RNONE 表示；
            栈操作所需的 %rsp 会在这里隐式选出。"""
        srcA = srcB = RNONE
        if icode in (I_RRMOVQ, I_RMMOVQ, I_ALU, I_PUSHQ):
            srcA = rA
        elif icode in (I_POPQ, I_RET):
            srcA = RSP

        if icode in (I_RMMOVQ, I_MRMOVQ, I_ALU):
            srcB = rB
        elif icode in STACK:
            srcB = RSP
        return srcA, srcB

    def execute_instruction(self, icode, ifun, valA, valB, valC):
        """计算一条指令的执行结果、条件判断及可能的新条件码。

        参数：icode、ifun 为操作码和功能码；valA、valB 是源操作数，
            valC 是指令中的常数或位移。
        返回：(valE, cnd, cc)。valE 是计算结果、有效地址或新栈指针；
            cnd 是条件传送或跳转的判断结果；cc 是 OPq 的新条件码字典，
            其他指令为 None。调用方负责将返回的条件码写入状态。"""
        cnd = bool(self.check_cond(ifun)) if icode in (I_RRMOVQ, I_JMP) else False
        if icode == I_ALU:
            if ifun == 0:
                result = self.sign_extend(valB) + self.sign_extend(valA)
            elif ifun == 1:
                result = self.sign_extend(valB) - self.sign_extend(valA)
            elif ifun == 2:
                result = valB & valA
            else:
                result = valB ^ valA

            valE = self.uint64(result)
            cc = {
                "ZF": int(valE == 0),
                "SF": int(self.sign_extend(valE) < 0),
                "OF": int(ifun in (0, 1) and not -(1 << 63) <= result < (1 << 63)),
            }
            return valE, cnd, cc

        valE = 0
        if icode == I_RRMOVQ:
            valE = valA
        elif icode == I_IRMOVQ:
            valE = valC
        elif icode in (I_RMMOVQ, I_MRMOVQ):
            valE = valB + valC
        elif icode in (I_PUSHQ, I_CALL):
            valE = valB - 8
        elif icode in (I_POPQ, I_RET):
            valE = valB + 8
        return self.uint64(valE), cnd, None

    def access_memory(self, icode, valA, valE, valP):
        """按指令类型访问内存，供顺序版和流水线共用。

        参数：icode 为操作码；valA 为源值或旧栈指针，valE 为有效地址
            或新栈指针，valP 为顺序下一条指令的地址。
        返回：(valM, stat)，valM 为读出的值，无读操作时为 0；
            stat 为 AOK 或地址越界时的 ADR。
        存储、压栈和调用指令会修改内存，调用方负责处理返回的状态。"""
        if icode in (I_RMMOVQ, I_PUSHQ, I_CALL):
            if not self.valid_address(valE, 8):
                return 0, ADR
            self.write_mem(valE, 8, valP if icode == I_CALL else valA)
        elif icode in (I_MRMOVQ, I_POPQ, I_RET):
            addr = valE if icode == I_MRMOVQ else valA
            if not self.valid_address(addr, 8):
                return 0, ADR
            return self.read_mem(addr, 8), AOK
        return 0, AOK

    def destination_registers(self, icode, rA, rB, cnd):
        """根据指令类型和条件判断结果选择写回目标寄存器。

        参数：icode 为操作码，rA、rB 为指令中的寄存器编号，
            cnd 表示条件传送是否成立。
        返回：(dstE, dstM)，分别接收 valE 和 valM；无需写入时为 RNONE。"""
        dstE = dstM = RNONE
        if icode in (I_IRMOVQ, I_ALU) or (icode == I_RRMOVQ and cnd):
            dstE = rB
        elif icode in STACK:
            dstE = RSP
        if icode in (I_MRMOVQ, I_POPQ):
            dstM = rA
        return dstE, dstM

    def write_registers(self, dstE, valE, dstM, valM):
        """将执行结果和访存结果写入各自的目标寄存器。

        参数：dstE、dstM 为目标寄存器编号；valE、valM 为对应的值。
        RNONE 不写入。先写 valE 再写 valM，使 popq %rsp 等两个目标
        相同时保留从内存读出的值。无返回值。"""
        if dstE != RNONE:
            self.REG[dstE] = valE
        # popq %rsp 同时写两个结果，访存读出的 valM 必须最后写。
        if dstM != RNONE:
            self.REG[dstM] = valM

    def next_pc(self, icode, cnd, valP, valC, valM):
        """按当前指令和条件判断结果选择下一条指令的地址。

        参数：icode 为操作码，cnd 为条件判断结果，valP 为顺序地址，
            valC 为跳转或调用目标，valM 为从内存读出的返回地址。
        返回：call 或满足条件的跳转使用 valC，ret 使用 valM，
            其他情况使用 valP。本方法不直接修改 PC。"""
        if icode == I_CALL or (icode == I_JMP and cnd):
            return valC
        if icode == I_RET:
            return valM
        return valP

    # ---------------- 核心 FSM 逻辑 ----------------

    def fetch(self):
        """执行顺序 CPU 的取指阶段。

        从当前 PC 解析指令，将操作码、寄存器编号、常数和顺序地址
        保存到阶段间暂存变量，并将指令状态写入 STAT。
        遇到 halt、非法指令或地址越界时，后续阶段由 simulate 跳过。
        无返回值。"""
        # 原始模板（注释留存）
        # """
        # 取指阶段 (Fetch)
        # 任务:
        # 1. 从 self.PC 指向的内存地址读取指令字节 (icode 和 ifun)。
        #    如果内存地址非法，将 self.STAT 置为 ADR 并 return。
        # 2. 验证 icode 的合法性。如果不属于标准指令集，将 self.STAT 置为 INS 并 return。
        #    如果遇到 halt 指令，将 self.STAT 置为 HLT 并 return。
        # 3. 根据 icode 判断该指令是否需要寄存器指示符字节 (need_reg) 和 8 字节常数 (need_valC)。
        # 4. 如果 need_reg，读取寄存器指示符并分别赋值给 self.rA 和 self.rB。
        # 5. 如果 need_valC，读取 8 字节常数赋值给 self.valC。
        # 6. 计算出下一条指令的地址，并赋值给 self.valP。
        #
        # 提示: 使用 read_mem(addr, size) 读取内存。注意更新地址偏移量。
        # """
        # if self.PC < 0 or self.PC >= self.mem_size:
        #     self.STAT = ADR
        #     return
        #
        # byte0 = self.read_mem(self.PC, 1)
        # if self.STAT != AOK: return
        #
        # # 已经为你提取出了当前指令的操作码，请保留下方两条赋值，继续向下实现
        # self.icode = byte0 >> 4
        # self.ifun = byte0 & 0x0F
        #
        # # TODO: 请在此处实现取指阶段的完整逻辑
        # pass

        instruction = self.fetch_instruction(self.PC)
        self.icode = instruction.icode
        self.ifun = instruction.ifun
        self.rA, self.rB = instruction.rA, instruction.rB
        self.valC, self.valP = instruction.valC, instruction.valP
        self.STAT = instruction.stat

    def decode(self):
        """执行顺序 CPU 的译码阶段。

        按当前指令选择源寄存器，将寄存器值保存到 valA 和 valB；
        RNONE 对应的值为 0，栈指令会按需要读取 %rsp。
        此方法修改阶段间暂存变量，无返回值。"""
        # 原始模板（注释留存）
        # """
        # 译码阶段 (Decode)
        # 任务:
        # 1. 根据 self.icode 判断需要读取哪些寄存器，设置 srcA 和 srcB。
        #    注意：某些指令（如 pushq, popq, call, ret）隐式使用 %rsp 作为源操作数，需特殊处理。
        # 2. 从寄存器文件 (self.REG) 中读取 srcA 和 srcB 的值，分别赋值给 self.valA 和 self.valB。
        #    如果 src 不存在 (RNONE)，则读取值为 0。
        # """
        # srcA = RNONE
        # srcB = RNONE
        #
        # # TODO: 请在此处实现译码阶段的完整逻辑，正确设置 srcA 和 srcB，并读取赋值给 valA 和 valB
        # pass

        srcA, srcB = self.source_registers(self.icode, self.rA, self.rB)
        self.valA = self.REG[srcA]
        self.valB = self.REG[srcB]

    def execute(self):
        """执行顺序 CPU 的执行阶段。

        根据当前指令及 valA、valB、valC 计算 valE 和条件结果 Cnd。
        OPq 还会更新 ZF、SF、OF 条件码；其他指令保留原条件码。
        此方法修改模拟器状态，无返回值。"""
        # 原始模板（注释留存）
        # """
        # 执行阶段 (Execute)
        # 任务:
        # 1. 初始化 self.valE = 0 和 self.Cnd = False。
        # 2. 为 ALU 运算准备操作数 aluA 和 aluB。它们的值取决于当前的指令 (self.icode)。
        #    例如：算术运算时，aluA 取 valA，aluB 取 valB；
        #          内存访问指令 (rmmovq, mrmovq) 需计算地址，aluA 取 valC，aluB 取 valB。
        #          栈操作时，需进行 +8 或 -8 运算。
        # 3. 执行 ALU 逻辑：
        #    - 如果是普通地址计算，直接 valE = aluB + aluA (需截断至64位无符号整数，可调用 uint64)。
        #    - 如果是 OPq 指令 (I_ALU)，根据 self.ifun 执行相应的加减或位运算，
        #      并将结果赋值给 self.valE。
        #      * 重要：如果是 OPq 指令，还需根据运算结果正确更新条件码寄存器 self.CC ("ZF", "SF", "OF")。
        #        请使用 self.sign_extend() 将无符号数转为有符号数进行带符号运算和溢出判定。
        # 4. 条件判断 (针对 jXX 和 cmovXX)：调用 self.check_cond(self.ifun) 获取条件是否成立，赋值给 self.Cnd。
        # """
        # self.valE = 0
        # self.Cnd = False
        #
        # aluA = 0
        # aluB = 0
        #
        # # TODO: 请在此处实现执行阶段的完整逻辑，包含 ALU 运算、条件码更新和分支跳转判定
        # pass

        self.valE, self.Cnd, cc = self.execute_instruction(
            self.icode, self.ifun, self.valA, self.valB, self.valC
        )
        if cc is not None:
            self.CC.update(cc)

    def memory_stage(self):
        """执行顺序 CPU 的访存阶段。

        按指令类型读取或写入 8 字节内存：访存地址来自 valE 或 valA，
        写入值来自 valA 或 valP。读出结果保存到 valM，状态写入 STAT；
        地址越界时 STAT 为 ADR。无返回值。"""
        # 原始模板（注释留存）
        # """
        # 访存阶段 (Memory)
        # 任务:
        # 1. 根据指令类型确定内存访问的地址 (addr)。通常为 valE 或 valA。
        # 2. 判断是否需要写内存 (I_RMMOVQ, I_PUSHQ, I_CALL)。
        #    如果是，调用 self.write_mem(addr, 8, value) 将相应的值写入内存。
        #    注意：不同的指令写入内存的数据不同 (例如 PUSHQ 写入 valA，CALL 写入 valP)。
        # 3. 判断是否需要读内存 (I_MRMOVQ, I_POPQ, I_RET)。
        #    如果是，调用 self.read_mem(addr, 8) 读取 8 字节数据，并赋值给 self.valM。
        # """
        # self.valM = 0
        #
        # # TODO: 请在此处实现访存阶段的完整读写逻辑
        # pass

        self.valM, self.STAT = self.access_memory(
            self.icode, self.valA, self.valE, self.valP
        )

    def write_back(self):
        """执行顺序 CPU 的寄存器写回阶段。

        根据指令和 Cnd 选择目标寄存器，依次写入 valE 和 valM；
        条件传送不成立时不会写入其目标寄存器。无返回值。"""
        # 原始模板（注释留存）
        # """
        # 写回阶段 (Write Back)
        # 任务:
        # 1. 确定 valE 的目标寄存器 (dstE)。通常为 rB，栈操作时为 %rsp。
        #    注意：如果是 cmovXX，只有当 self.Cnd 为 True 时，才将结果写回。
        # 2. 确定 valM 的目标寄存器 (dstM)。通常为 rA。
        # 3. 如果目标寄存器不是 RNONE，将对应的值 (valE 或 valM) 写入对应的寄存器。
        #    注意：依据 CS:APP Y86-64 异常栈语义，弹栈到 %rsp 时（如 popq %rsp），
        #    如果 dstE 和 dstM 同为 %rsp，需确保从内存读出的 valM 能最终覆盖掉运算得出的 valE。
        # """
        # dstE = RNONE
        # dstM = RNONE
        #
        # # TODO: 请在此处实现寄存器写回的完整逻辑
        # pass

        dstE, dstM = self.destination_registers(
            self.icode, self.rA, self.rB, self.Cnd
        )
        self.write_registers(dstE, self.valE, dstM, self.valM)

    def update_pc(self):
        """执行顺序 CPU 的 PC 更新阶段。

        根据指令类型和 Cnd，在顺序地址 valP、跳转或调用目标 valC、
        返回地址 valM 中选择下一条指令地址并写入 PC。无返回值。"""
        # 原始模板（注释留存）
        # """
        # 更新 PC 阶段 (Update PC)
        # 任务:
        # 根据指令类型和条件码决定下一个周期的 PC 值。
        # - call 指令：PC 更新为调用目标 (valC)。
        # - jXX 指令：当条件成立 (Cnd 为真) 时更新为目标地址 (valC)。
        # - ret 指令：PC 更新为从栈中弹出的返回地址 (valM)。
        # - 其它默认情况：PC 顺序更新为下一条指令的地址 (valP)。
        # """
        # # TODO: 请在此处实现 PC 更新逻辑
        # pass

        self.PC = self.next_pc(
            self.icode, self.Cnd, self.valP, self.valC, self.valM
        )

    # ---------------- JSON 序列化输出 ----------------
    def machine_state(self):
        """将当前机器状态整理成可用于 JSON 序列化的快照字典。

        返回：包含 CC、MEM、PC、REG、STAT 的字典。REG 以寄存器名
            为键，值按 64 位有符号数表示；MEM 每 8 字节分组，以起始
            地址的十进制字符串为键、按小端序解释的有符号整数为值，
            仅保留值非零的组。最后不足 8 字节时按实际字节数解释。
        快照独立于后续状态变化；本方法不修改模拟器。"""
        mem_dump = {}
        for addr in range(0, self.mem_size, 8):
            val = int.from_bytes(self.memory[addr:addr + 8], 'little', signed=True)
            if val != 0:
                mem_dump[str(addr)] = val

        return {
            "CC": dict(self.CC),
            "MEM": mem_dump,
            "PC": self.PC,
            "REG": {self.REG_NAMES[k]: self.to_signed64(v) for k, v in sorted(self.REG.items()) if k != RNONE},
            "STAT": self.STAT
        }

    def dump_state(self):
        """捕获当前机器状态，并将快照追加到执行轨迹 trace。

        每次调用追加一份 machine_state() 返回的字典，无返回值。"""
        self.trace.append(self.machine_state())

    # ---------------- 入口流转 ----------------
    def load_program(self, file_obj):
        """读取 .yo 格式文本，将其中的机器码按地址装入模拟内存。

        参数：file_obj 是可逐行迭代的文本对象，例如打开的文件、
            标准输入或字符串行列表。每行读取竖线前的“地址:十六进制字节”，
            其余汇编说明忽略；没有数据的行会跳过。
        地址范围外的字节会被忽略；已有内存不清空，装载也不重置机器状态。
        地址或十六进制字节格式错误时可能抛出 ValueError。无返回值。"""
        for line in file_obj:
            idx = line.find('|')
            code_part = line[:idx].strip() if idx != -1 else line.strip()
            # 意思是先找到 |，只取它左边的内容。然后把左边的地址和十六进制字节拆开：
            if not code_part: continue
            if ':' in code_part:
                addr_str, data_str = code_part.split(':', 1)
                addr_str, data_str = addr_str.strip(), data_str.strip()
                if addr_str and data_str:
                    addr = int(addr_str, 16)
                    data_bytes = bytes.fromhex(data_str)
                    for i, b in enumerate(data_bytes):
                        if 0 <= addr + i < len(self.memory):
                            self.memory[addr + i] = b

    def simulate(self):
        """从当前状态开始，逐条执行指令直到状态不再是 AOK。

        每轮依次进行取指、译码、执行、访存、写回和 PC 更新，
        并将每条指令后的状态追加到 trace。取指或访存出现非 AOK
        状态时也记录一次快照并停止；访存后仍会先执行写回。
        此方法不输出结果、无返回值；不会自动清空已有轨迹。"""
        while self.STAT == AOK:
            self.fetch()
            if self.STAT != AOK: 
                self.dump_state()
                break
                
            self.decode()
            self.execute()
            self.memory_stage()
            
            self.write_back()
            
            if self.STAT != AOK: 
                self.dump_state()
                break
                
            self.update_pc()
            self.dump_state()
            
    def run(self):
        """运行顺序模拟器并将完整执行轨迹输出到标准输出。

        调用 simulate() 直至停机或异常，再将 trace 序列化为缩进的
        JSON 数组并打印。程序应先通过 load_program() 装入内存。
        无返回值；已有轨迹不会在运行前自动清空。"""
        self.simulate()
        print(json.dumps(self.trace, indent=4))

if __name__ == "__main__":
    sim = Y86Simulator() # 在内存中实例化/创建一个名为 sim 的cpu模拟器对象
    # sim 内部就已经准备好了 8192 字节的空白内存（sim.memory）、清零的 15 个寄存器（sim.REG）、PC = 0 以及 STAT = AOK。
    sim.load_program(sys.stdin) # 从命令行里接收 loaded 对象的文件名
    '''
    通常会配合输入重定向或管道把编译好的 Y86 目标文件（.yo 文件）喂给它：
    Bash
    # 方式一：输入重定向（最常见）
    python y86_sim.py < sum.yo

    # 方式二：管道传输
    cat sum.yo | python y86_sim.py
    load_program 方法会逐行读取 sys.stdin 传进来的文本，解析出里面的内存地址和十六进制指令字节，然后按位置写入 sim.memory 字节数组中。
    '''
    sim.run() # sim.run() 正式启动 CPU 的取指—译码—执行循环（核心逻辑是一个 while self.STAT == AOK: 循环）
    # 每循环一次，模拟器就从 sim.PC 指向的位置取出一条指令执行，更新寄存器、内存和条件码，并打印出第一轮日志中的一行记录（Step、PC、Instruction、Next PC、Changes），直到执行到 halt 指令把 sim.STAT 改为 HLT（或遇到异常错误码）才退出循环、结束程序。
