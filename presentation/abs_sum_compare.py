"""对照 test/abs-asum-jmp.yo 的两种 Python 写法。

直接运行 python3 presentation/abs_sum_compare.py。
示例按给定四个有符号数讲解控制流。Python 管理调用栈，整数不模拟
64 位回绕，精确的 PC、条件码和内存访问以 cpu.py 的执行轨迹为准。
"""

array = [
    0x0000000d000d000d,
    -0x000000c000c000c0,
    0x00000b000b000b00,
    -0x0000a000a000a000,
]


# 1. 按数组元素遍历
def abs_sum(arr):
    total = 0
    for x in arr:
        if x < 0:
            x = -x
        total += x
    return total


# 2. 按 .yo 的寄存器名和指令地址重写
# 每个键是一个八字节整数的起始地址，值是整个整数。
MEM = {
    0x018: array[0],
    0x020: array[1],
    0x028: array[2],
    0x030: array[3],
}


def abs_sum_regs(rdi, rsi):
    r8 = 8                 # 0x056  irmovq $8, %r8
    r9 = 1                 # 0x060  irmovq $1, %r9
    rax = 0                # 0x06a  xorq %rax, %rax

    # 0x06c  andq %rsi, %rsi  保留计数值，按其是否为零设置 ZF
    # 0x06e  jmp test         先到 0x096，长度为零时不会读数组
    # 0x096  jne loop         第一次读 andq 的 ZF，以后读 0x094 的 ZF
    while rsi != 0:
        r10 = MEM[rdi]     # 0x077  mrmovq (%rdi), %r10
        r11 = 0            # 0x081  xorq %r11, %r11
        r11 = r11 - r10    # 0x083  subq %r10, %r11，计算 -x 并更新 CC

        # 0x085  jle pos   若 -x <= 0，跳到 0x090，跳过下面的赋值
        if r11 > 0:        # 这里写的是 jle 没有跳转的条件
            r10 = r11      # 0x08e  rrmovq %r11, %r10

        rax += r10         # 0x090  addq %r10, %rax
        rdi += r8          # 0x092  addq %r8, %rdi，每次跨过 8 字节
        rsi -= r9          # 0x094  subq %r9, %rsi，随后到 test

    return rax             # 0x09f  ret 回到 0x055，结果已经在 %rax


def main():
    rdi = 0x018            # 0x038  irmovq array, %rdi
    rsi = 4                # 0x042  irmovq $4, %rsi
    result = abs_sum_regs(rdi, rsi)  # 0x04c  call absSum
    return result          # 0x055  ret 回到 0x013


if __name__ == "__main__":
    # 0x000 设置 %rsp，0x00a 调用 main，0x013 停机。打印仅供对照。
    by_array = abs_sum(array)
    by_register = main()
    assert by_array == by_register == 0xabcdabcdabcd
    print("按数组遍历  ", hex(by_array))
    print("按寄存器遍历", hex(by_register))
