import sys
import json
import struct # 专门用来在 原始字节流（bytes / bytearray） 和 Python 数值（整数、浮点数等） 之间互相转换

# --- 常量定义 ---
# 处理器状态码（Stat）：
# AOK=1 正常运行；HLT=2 遇到 halt 停机；ADR=3 内存地址越界；INS=4 非法指令编码
AOK, HLT, ADR, INS = 1, 2, 3, 4

# 15 个通用寄存器编号（0~14）+ 哨兵编号 RNONE（0xF = 15，表示“不读写任何寄存器”）
RAX, RCX, RDX, RBX, RSP, RBP, RSI, RDI = 0, 1, 2, 3, 4, 5, 6, 7
R8, R9, R10, R11, R12, R13, R14, RNONE = 8, 9, 10, 11, 12, 13, 14, 15

# 12 类指令主操作码（icode，占指令首字节高 4 位）
I_HALT, I_NOP, I_RRMOVQ, I_IRMOVQ = 0, 1, 2, 3
I_RMMOVQ, I_MRMOVQ, I_ALU, I_JMP = 4, 5, 6, 7
I_CALL, I_RET, I_PUSHQ, I_POPQ = 8, 9, 10, 11

# 指令格式分类表（只用来声明 ISA 规则，避免在各阶段反复手写相同的指令元组）：
# - REG_BYTE：编码中包含 1 字节寄存器指示符 (rA:rB) 的指令（对应硬件信号 need_regids）
# - CONSTANT：编码中包含 8 字节常数字段 (valC) 的指令（对应硬件信号 need_valC）
# - STACK：   隐式读写栈指针 %rsp 的四类栈操作指令
REG_BYTE = (I_RRMOVQ, I_IRMOVQ, I_RMMOVQ, I_MRMOVQ, I_ALU, I_PUSHQ, I_POPQ)
CONSTANT = (I_IRMOVQ, I_RMMOVQ, I_MRMOVQ, I_JMP, I_CALL)
STACK = (I_PUSHQ, I_POPQ, I_CALL, I_RET)


class Y86Simulator:
    def __init__(self, mem_size=8192):  # 默认 8 KiB（0x0000 ~ 0x1FFF）虚拟内存空间
        self.REG_NAMES = {
            0: "rax", 1: "rcx", 2: "rdx", 3: "rbx", 4: "rsp", 5: "rbp", 6: "rsi", 7: "rdi",
            8: "r8", 9: "r9", 10: "r10", 11: "r11", 12: "r12", 13: "r13", 14: "r14"
        }
        self.mem_size = mem_size
        self.memory = bytearray(mem_size)
        self.PC = 0
        self.STAT = AOK  # 初始状态为 All OK

        # 寄存器文件（Register File）：键 0~14 对应 15 个真实 64 位寄存器。
        # 为什么额外塞一个 self.REG[RNONE] = 0？
        #   像 irmovq、nop 这类指令不需要读源寄存器，译码阶段会把 srcA/srcB 设为 RNONE(15)。
        #   有了这个哨兵键，译码时直接查 self.REG[srcA] 就能安全拿到占位值 0，不会抛 KeyError；
        #   写回阶段有 if dstE != RNONE: 拦截，导出快照时也过滤掉了 RNONE，所以它永远保持 0。
        self.REG = {i: 0 for i in range(15)}
        self.REG[RNONE] = 0

        # 条件码寄存器（Condition Codes）：
        # ZF 初始为 1（按 Y86-64 约定，初始视为最近一次运算结果为 0），SF=0，OF=0。
        self.CC = {"ZF": 1, "SF": 0, "OF": 0}

        # 单周期 SEQ 阶段间暂存变量（对应 CS:APP 数据通路图里的内部信号线）：
        # 顺序 CPU 同一时刻只有 1 条指令在执行，因此可以直接挂在 self 上，
        # 让 fetch → decode → execute → memory_stage → write_back → update_pc 依次接力。
        # 注意：它们不是跨指令保存的架构状态，每条新指令都会把它们重新算一遍。
        # 单周期 SEQ 中，valA/valB/valC/valP/valE/valM（还有 icode、rA、srcA、Cnd 等）都是组合逻辑输出的信号线（wire），本身不存储任何东西。
        # 硬件里各级组合逻辑是并行连在一起的，信号自动往下传。Python 只能顺序执行，所以 fetch() 把结果存在 self.valP，decode() 再去读它。
        # 变量起的作用是模拟导线：上游写进去，下游读出来。
        # 在 PIPE 中，相邻的阶段之间插入了流水线寄存器（F、D、E、M、W），由触发器构成，每个时钟沿锁存一次：
        # Fetch ─┤D├─ Decode ─┤E├─ Execute ─┤M├─ Memory ─┤W├─ Write-back
        # D_valC        E_valA        M_valE       W_valE
        # D_valP        E_valB        M_valA       W_valM
        # D_rA ...      E_valC ...    M_Cnd ...    W_dstE ...
        # 因为五条指令同时在流水线里，每条指令的 valA、valE 等必须跟着这条指令一起往后走，所以需要真正存下来。这时可以把它们叫作"临时寄存器"，更准确的名字是流水线寄存器。
        # 它们属于微架构，对程序员不可见（汇编里没法访问 M_valE），这一点和 %rax 这种程序员可见的架构寄存器不同。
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
        """将无符号 64 位整数截断并转换为有符号补码整数（范围 -2^63 ~ 2^63-1）。

        Python 的 int 是任意精度的，不会自动按 64 位截断或溢出。
        这里先用 & 0xFFFFFFFFFFFFFFFF 只保留低 64 位，再检查最高位（第 63 位符号位）：
        如果符号位是 1，就减去 2^64，得到它在二进制补码下的负数表示。
        """
        val = val & 0xFFFFFFFFFFFFFFFF
        if val & 0x8000000000000000:
            val -= 0x10000000000000000
        return val

    def sign_extend(self, val, bits=64):
        """将指定位宽的无符号整数按二进制补码解释为有符号整数。

        当 bits=64 时，结果与 to_signed64(val) 数学上完全等价；
        保留它以与实验模板一致，供 execute() 做有符号加减和溢出判定。
        原理：低 bits-1 位按正权累加，最高位 (sign_bit) 按负权 -2^(bits-1) 扣除。
        """
        sign_bit = 1 << (bits - 1)
        return (val & (sign_bit - 1)) - (val & sign_bit)

    def uint64(self, val):
        """只保留整数的低 64 位，得到 0 ~ 2^64-1 的无符号表示（模拟 64 位寄存器截断）。"""
        return val & 0xFFFFFFFFFFFFFFFF

    def read_mem(self, addr, size):
        """从指定内存地址读取 1 字节或 8 字节无符号整数（8 字节按小端序 '<Q' 解释）。

        若访问区间 [addr, addr + size) 越界，则直接将 self.STAT 置为 ADR 并返回 0。
        注意：0 也可能是内存中合法的数据，因此调用方必须通过检查 self.STAT 判断是否出错。
        """
        if addr < 0 or addr + size > self.mem_size:
            self.STAT = ADR
            return 0
        data = self.memory[addr : addr + size]
        if size == 1:
            return data[0]
        elif size == 8:
            # '<' 表示小端序（低字节存低地址），'Q' 表示 8 字节无符号整数（unsigned long long）
            return struct.unpack('<Q', data)[0] # 支持一次解出多个值（比如同时读一个整数和一个浮点数），所以它 永远返回一个元组（tuple），加上 [0] 才是把整数本身取出来。
            # 两个参数
            # '<'  小端序 (little-endian)，按标准大小解析，不做 C 结构体对齐填充
            # '>'  大端序 (big-endian)，高位字节放在低内存地址（网络传输常用）
            # '='  跟随当前电脑本机的字节序，按标准大小解析
            # '@'  默认值：本机字节序 + 本机 C 类型大小 + 自动内存对齐
            # 第二位的类型字母里，小写通常表示有符号，大写表示无符号。
            # 格式字符	    对应 C 类型	                  占字节数	      是否有符号	    记忆方式
            # b / B	    char / unsigned char	        1 字节	        有 / 无	        Byte
            # h / H	    short / unsigned short	        2 字节	        有 / 无	        Half word
            # i / I	    int / unsigned int	            4 字节	        有 / 无	        Int
            # q / Q	    long long / unsigned long long	8 字节	        有 / 无	        Quad word（64 位）

        return 0

    def write_mem(self, addr, size, val):
        """向指定内存地址写入 8 字节整数（取低 64 位按小端序写入）；越界时置 STAT 为 ADR。"""
        if addr < 0 or addr + size > self.mem_size:
            self.STAT = ADR
            return
        if size == 8:
            self.memory[addr : addr + size] = struct.pack('<Q', self.uint64(val))

    def check_cond(self, ifun):
        """根据上一次 OPq 留下的条件码 (ZF, SF, OF)，判断 jXX 或 cmovXX 的条件是否成立。

        三个标志位都是 0 或 1：
        - ZF (Zero Flag)：    结果为 0 时为 1
        - SF (Sign Flag)：    截断到 64 位后的结果为负时为 1
        - OF (Overflow Flag)：有符号加减的真实结果超出 64 位补码范围时为 1

        为什么有符号“小于 0”要用 SF ^ OF（按位异或，注意 ^ 不是乘方）？
        - 没溢出 (OF=0) 时，符号位可信，直接看 SF；
        - 发生溢出 (OF=1) 时，截断后的符号位恰好与真实结果相反，异或 1 把它翻转回来。
        - 用 8 位举个例子：127 - (-1) 真实值是 +128（不小于 0），截断后变成 -128，
          此时 SF=1、OF=1，SF ^ OF = 0，成功纠正了符号误判。

        如果前一条指令计算的是 A - B，各 ifun 含义如下：
            0: 无条件成立      True
            1: A <= B (le)    (SF ^ OF) | ZF
            2: A <  B (l)     SF ^ OF
            3: A == B (e)     ZF
            4: A != B (ne)    not ZF
            5: A >= B (ge)    not (SF ^ OF)
            6: A >  B (g)     not (SF ^ OF) and not ZF
        """
        zf, sf, of = self.CC["ZF"], self.CC["SF"], self.CC["OF"]
        if ifun == 0: return True
        if ifun == 1: return (sf ^ of) | zf
        if ifun == 2: return sf ^ of
        if ifun == 3: return zf
        if ifun == 4: return not zf
        if ifun == 5: return not (sf ^ of)
        if ifun == 6: return not (sf ^ of) and not zf
        return False

    # ---------------- 核心六阶段 SEQ 数据通路（对应 CS:APP 图 4.27–4.31） ----------------

    def fetch(self):
        """阶段 1：取指 (Fetch，对应图 4.27)

        一条 Y86-64 指令长度在 1 ~ 10 字节之间，由最多三段拼成：
        ┌──────────────┬──────────────────┬─────────────────┐
        │ 指令首字节    │ 寄存器字节(可选)  │ 常数字段(可选)   │
        │ icode : ifun │ rA : rB          │ valC (小端序)    │
        │ 1 字节       │ 1 字节           │ 8 字节          │
        └──────────────┴──────────────────┴─────────────────┘
        取指究竟按几位读在读之前无法决定，只有读完以后由第一个字节的 icode 才能决定用其中几位。
        valP 由一个简单的加法器算出来：PC 加上 1、加上寄存器字节（0 或 1）、再加上常数字节（0 或 8）。
        本阶段用游标 cursor 从 self.PC 出发依次跨过各段：
        - 拆出 icode、ifun 并校验指令合法性（越界→ADR，非法编码→INS，halt→HLT）；
        - 按指令格式决定要不要读 rA/rB 和 8 字节 valC；
        - 读完所有字段后，游标 cursor 正好落在下一条指令首地址，即 valP。
        注意：本阶段绝不修改 self.PC（例如 call 还要把 valP 压栈，真正跳转由 update_pc 决定）。
        """
        # 1. 读取首字节并拆出高 4 位 icode 和低 4 位 ifun（对应硬件模块 Split）
        if self.PC < 0 or self.PC >= self.mem_size:
            self.STAT = ADR
            return

        byte0 = self.read_mem(self.PC, 1)
        if self.STAT != AOK:
            return

        self.icode = byte0 >> 4
        self.ifun = byte0 & 0x0F

        # 2. 校验 icode 和 ifun 合法性（对应硬件信号 instr_valid）
        # 只有 rrmovq/cmovXX(0..6)、jXX(0..6)、OPq(0..3) 允许非零功能码，其余指令 ifun 必须为 0
        if not I_HALT <= self.icode <= I_POPQ:
            self.STAT = INS
            return

        if self.icode in (I_RRMOVQ, I_JMP):
            max_ifun = 6
        elif self.icode == I_ALU:
            max_ifun = 3
        else:
            max_ifun = 0

        if self.ifun > max_ifun:
            self.STAT = INS
            return

        # 合法 halt (0x00)：置为 HLT，外层 run() 会立刻保存快照并停机（PC 留在 halt 地址）
        if self.icode == I_HALT:
            self.STAT = HLT
            return

        # 3. 按格式读取可选字段并推进游标（对应硬件模块 Align + PC increment）
        cursor = self.PC + 1
        self.rA = RNONE
        self.rB = RNONE
        self.valC = 0

        if self.icode in REG_BYTE:
            reg_byte = self.read_mem(cursor, 1)
            if self.STAT != AOK: # 如果读内存不成功 立即退出取指函数（连到最后的 根据具体状态判断的逻辑）
                return
            self.rA = reg_byte >> 4
            self.rB = reg_byte & 0x0F
            cursor += 1

        # valC 在不同指令里扮演不同角色：
        # - irmovq：要装入寄存器的立即数
        # - rmmovq / mrmovq：内存有效地址的位移量 D
        # - jmp / jXX / call：绝对跳转或调用目标地址
        if self.icode in CONSTANT:
            self.valC = self.read_mem(cursor, 8) # 如果当前指令带有 8 字节常数字段，就把它读出来，保存到 valC。
            if self.STAT != AOK:
                return
            cursor += 8

        self.valP = cursor # 动态决定valP；只有三条涉及立即数的传送指令才二者皆有，长度为 10 字节
        # 对于 call，虽然实际会跳到 valC，但 valP 依然有用：它会作为返回地址压入栈中，供之后的 ret 使用。
        # 取指时只是算出 valP，此时还没有直接修改 PC。
        # 最终下一条从哪里执行，要等后面的 update_pc() 决定：
        # - 普通指令：通常令 PC = valP，顺序执行。
        # - 条件跳转成立，或执行 call：令 PC = valC，跳到目标地址。
        # - 条件跳转不成立：令 PC = valP。
        # - ret：使用从栈中取出的返回地址。

    def decode(self):
        """阶段 2：译码 (Decode，对应图 4.28 读端口)

        从指令里的 rA/rB（或隐式的 %rsp）选出寄存器文件的两个读端口编号 srcA、srcB，
        然后一次性从 self.REG 读出操作数 valA 和 valB。

        关键细节：
        - mrmovq D(rB), rA 只写不读 rA，所以 srcA=RNONE，只读基址 srcB=rB。
        - popq / ret 同时让 srcA=RSP、srcB=RSP：valA 保留旧栈顶供访存读数据，
          valB 交给执行阶段加 8 算新栈顶。
        - pushq %rsp 在这里就已经把旧的 %rsp 读进了 valA，所以压入栈的是旧值，符合 Y86-64 约定。
        """
        srcA = RNONE
        srcB = RNONE

        if self.icode in (I_RRMOVQ, I_RMMOVQ, I_ALU, I_PUSHQ):
            srcA = self.rA
        elif self.icode in (I_POPQ, I_RET):
            srcA = RSP

        if self.icode in (I_RMMOVQ, I_MRMOVQ, I_ALU):
            srcB = self.rB
        elif self.icode in STACK:
            srcB = RSP

        # RNONE(15) 在 __init__ 里预置为 0，直接查表不会越界
        self.valA = self.REG[srcA]
        self.valB = self.REG[srcB]

    def execute(self):
        """阶段 3：执行 (Execute，对应图 4.29)

        负责三件事：
        1. cond：针对 cmovXX / jXX 读取已有条件码 self.CC，算出布尔结果 self.Cnd。
           （区分：CC 是“上一次 OPq 留下的三个标志位”，Cnd 是“当前指令查表问出来的真/假”。）
        2. ALU：按指令选择两个输入 aluA、aluB 并完成计算，结果存入 self.valE：
           ┌───────────────────┬───────┬──────┬──────────────────────────┐
           │ 指令              │ aluA  │ aluB │ valE 含义                │
           ├───────────────────┼───────┼──────┼──────────────────────────┤
           │ rrmovq / cmovXX   │ valA  │  0   │ 透传 valA（写不写看 Cnd）│
           │ irmovq            │ valC  │  0   │ 透传立即数 valC          │
           │ rmmovq / mrmovq   │ valC  │ valB │ 有效地址 valB + valC     │
           │ OPq (add/sub/...) │ valA  │ valB │ valB op valA（注意顺序） │
           │ pushq / call      │  -8   │ valB │ 新栈顶 %rsp - 8          │
           │ popq / ret        │  +8   │ valB │ 新栈顶 %rsp + 8          │
           └───────────────────┴───────┴──────┴──────────────────────────┘
        3. Set CC：只有 OPq 允许更新 self.CC；地址计算和栈指针增减虽然也用 ALU 加法，
           但绝不能覆盖上一次比较留下的条件码！
        """
        self.valE = 0
        self.Cnd = False

        # 1. 条件判断 (cond)：仅对 rrmovq/cmovXX 和 jmp/jXX 求值
        if self.icode in (I_RRMOVQ, I_JMP):
            self.Cnd = bool(self.check_cond(self.ifun))

        # 2. 选择 ALU 两个输入端口 aluA 和 aluB
        aluA = 0
        aluB = 0

        if self.icode in (I_RRMOVQ, I_ALU):
            aluA = self.valA
        elif self.icode in (I_IRMOVQ, I_RMMOVQ, I_MRMOVQ):
            aluA = self.valC
        elif self.icode in (I_CALL, I_PUSHQ):
            aluA = -8
        elif self.icode in (I_RET, I_POPQ):
            aluA = 8

        if self.icode in (I_RMMOVQ, I_MRMOVQ, I_ALU) or self.icode in STACK:
            aluB = self.valB

        # 3. 执行 ALU 运算
        if self.icode == I_ALU:
            a = self.sign_extend(aluA)
            b = self.sign_extend(aluB)
            if self.ifun == 0:      # addq rA, rB: R[rB] <- R[rB] + R[rA]
                result = b + a
            elif self.ifun == 1:    # subq rA, rB: R[rB] <- R[rB] - R[rA]（切记是 B - A！）
                result = b - a
            elif self.ifun == 2:    # andq rA, rB
                result = aluB & aluA
            else:                   # xorq rA, rB (ifun == 3)
                result = aluB ^ aluA

            self.valE = self.uint64(result)

            # 4. 更新条件码 (Set CC)：
            # 为什么要拿未截断的 Python 大整数 result 来判 OF，而不是只看截断后的 valE？
            # 因为 (2^63 - 1) + 1 = +2^63（溢出）和 (-2^63) + 0 = -2^63（未溢出）
            # 截断到 64 位后得到的位串都是 0x8000000000000000，保留 result 才能区分！
            self.CC["ZF"] = int(self.valE == 0)
            self.CC["SF"] = int(self.sign_extend(self.valE) < 0)
            self.CC["OF"] = int(
                self.ifun in (0, 1) and not -(1 << 63) <= result < (1 << 63)
            )
        else:
            # 普通地址计算、栈指针加减、以及 rrmovq/irmovq 的 +0 透传，都不更新 CC
            self.valE = self.uint64(aluB + aluA)

    def memory_stage(self):
        """阶段 4：访存 (Memory，对应图 4.30)

        只有 6 条指令需要访问数据内存，对照表如下（M_8[x] 表示地址 x 起的 8 字节）：
        ┌────────┬──────┬──────────┬──────────────────────┐
        │ 指令   │ 方向 │ Mem.addr │ Mem.data / 接收去向  │
        ├────────┼──────┼──────────┼──────────────────────┤
        │ rmmovq │ 写   │ valE     │ valA → M_8[valE]     │
        │ pushq  │ 写   │ valE     │ valA → M_8[valE]     │
        │ call   │ 写   │ valE     │ valP → M_8[valE]     │
        │ mrmovq │ 读   │ valE     │ M_8[valE] → valM     │
        │ popq   │ 读   │ valA     │ M_8[valA] → valM     │
        │ ret    │ 读   │ valA     │ M_8[valA] → valM     │
        └────────┴──────┴──────────┴──────────────────────┘

        为什么 pushq/call 用 valE，而 popq/ret 用 valA？
        - 压栈是先减 8 再写新栈顶（valE = old_rsp - 8）；
        - 弹栈是先从旧栈顶（valA = old_rsp）把数据读出来，再把新栈顶（valE = old_rsp + 8）写回 %rsp。
        若地址越界，read_mem / write_mem 会将 self.STAT 置为 ADR 且不修改内存。
        """
        self.valM = 0

        if self.icode in (I_RMMOVQ, I_PUSHQ, I_CALL):
            # call 压入的是返回地址 valP（顺序下一条指令地址），其余写指令写入 valA
            data = self.valP if self.icode == I_CALL else self.valA
            self.write_mem(self.valE, 8, data)
        elif self.icode in (I_MRMOVQ, I_POPQ, I_RET):
            addr = self.valE if self.icode == I_MRMOVQ else self.valA
            self.valM = self.read_mem(addr, 8)

    def write_back(self):
        """阶段 5：写回 (Write Back，对应图 4.28 写端口)

        寄存器文件有两个独立写端口：
        - E 端口（dstE ← valE）：接收 ALU 结果（irmovq、OPq、条件成立的 cmovXX、栈指令的 %rsp）。
        - M 端口（dstM ← valM）：接收内存读出值（mrmovq、popq）。
          注：ret 虽然也读内存得到 valM，但 valM 去更新 PC，不写寄存器，所以 ret 的 dstM=RNONE。

        两个容易写错的坑：
        1. dstM 必须用独立的 if（不能用 elif），因为普通 popq %rax 需要同时写 %rsp(E) 和 %rax(M)！
        2. 必须先写 dstE 再写 dstM：当执行 popq %rsp 时，dstE 和 dstM 同时等于 RSP，
           按 CS:APP Y86-64 约定，从内存弹出的 valM 优先级更高，必须最终覆盖掉 valE (old_rsp + 8)。
        """
        dstE = RNONE
        dstM = RNONE

        # 1. 选择 E 写端口目标（cmovXX 条件不成立时保持 RNONE，绝不写入）
        if self.icode in (I_IRMOVQ, I_ALU) or (self.icode == I_RRMOVQ and self.Cnd):
            dstE = self.rB
        elif self.icode in STACK:
            dstE = RSP

        # 2. 独立选择 M 写端口目标
        if self.icode in (I_MRMOVQ, I_POPQ):
            dstM = self.rA

        # 3. 写入寄存器文件：先 E 后 M，保证 popq %rsp 时 valM 覆盖 valE
        if dstE != RNONE:
            self.REG[dstE] = self.valE
        if dstM != RNONE:
            self.REG[dstM] = self.valM

    def update_pc(self):
        """阶段 6：更新 PC (Update PC，对应图 4.31)

        相当于一个三选一多路选择器（New PC），在三个候选地址中选出下一轮取指地址：
        - valC：call 指令，或条件成立（self.Cnd 为真）的 jmp/jXX；
        - valM：ret 指令（刚从栈顶弹出的返回地址）；
        - valP：其余所有情况（含条件不成立的 jXX），顺序执行下一条指令。

        为什么不在 fetch 阶段直接改 PC？
        因为当时还不知道 jXX 的 Cnd（要等 execute）和 ret 的 valM（要等 memory_stage），
        而且如果本条指令异常停机，PC 必须停留在出错指令的地址上。
        """
        if self.icode == I_CALL or (self.icode == I_JMP and self.Cnd):
            self.PC = self.valC
        elif self.icode == I_RET:
            self.PC = self.valM
        else:
            self.PC = self.valP

    # ---------------- JSON 序列化输出 ----------------

    def dump_state(self):
        """捕获当前架构状态的独立快照字典，并追加到执行轨迹 self.trace。

        - REG：过滤掉哨兵 RNONE，按寄存器名输出 64 位有符号整数；
        - MEM：每 8 字节为一组按小端有符号整数解释，仅保留非零项（键为起始地址十进制字符串）；
        - CC / PC / STAT：复制当前条件码字典、程序计数器与处理器状态。
        """
        mem_dump = {}
        for addr in range(0, self.mem_size, 8):
            val = int.from_bytes(self.memory[addr : addr + 8], 'little', signed=True)
            if val != 0:
                mem_dump[str(addr)] = val

        state = {
            "CC": dict(self.CC),
            "MEM": mem_dump,
            "PC": self.PC,
            "REG": {
                self.REG_NAMES[k]: self.to_signed64(v)
                for k, v in sorted(self.REG.items())
                if k != RNONE
            },
            "STAT": self.STAT
        }
        self.trace.append(state)

    # ---------------- 入口流转 ----------------

    def load_program(self, file_obj):
        """解析 .yo 格式目标文件，把每行竖线 '|' 左侧的“地址:十六进制机器码”装入内存。"""
        for line in file_obj:
            # 每行格式如：0x000: 30f40002000000000000 | irmovq stack, %rsp
            # 先截断 '|' 右侧的汇编说明，只解析左侧的地址和机器码字节
            idx = line.find('|')
            code_part = line[:idx].strip() if idx != -1 else line.strip()
            if not code_part:
                continue
            if ':' in code_part:
                addr_str, data_str = code_part.split(':', 1)
                addr_str, data_str = addr_str.strip(), data_str.strip()
                if addr_str and data_str:
                    addr = int(addr_str, 16)
                    data_bytes = bytes.fromhex(data_str)
                    for i, b in enumerate(data_bytes):
                        if 0 <= addr + i < len(self.memory):
                            self.memory[addr + i] = b

    def run(self):
        """主循环：按顺序 CPU 的六个阶段逐条执行指令，直至 STAT 不再是 AOK，最后打印 JSON 轨迹。

        注意访存异常后的顺序（memory_stage → write_back → 检查 STAT）：
        这是课程模板与标准答案（见 test/prog10.yo 和 answer/prog10.json）锁定的行为，
        对应 CS:APP 单周期 SEQ 模型中“访存出错信号与寄存器写回在同一周期末并行提交”的简化设定：
        例如 %rsp=0 时执行 pushq %rax 会触发 ADR，PC 停在出错地址不推进，但 %rsp 仍会被写回为 -8。
        """
        while self.STAT == AOK:
            self.fetch()
            if self.STAT != AOK: # 每次访存都会立即接一个状态校验 和这里连上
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

        print(json.dumps(self.trace, indent=4))


if __name__ == "__main__":
    # 通常通过输入重定向或管道把 .yo 文件喂给标准输入，例如：
    #   python3 cpu.py < test/asum.yo
    #   python3 test.py --bin "python3 cpu.py"
    sim = Y86Simulator()
    sim.load_program(sys.stdin)
    sim.run()
