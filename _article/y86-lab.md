学 CS:APP 的时候，讲到一个程序是怎么跑起来的，我一直有一段没想明白。

前面我大概能讲清楚。编译、汇编，得到可重定位目标文件，链接器把它们链接成可执行文件，加载器把程序映射到进程的虚拟地址空间。再往后，假设连入口地址都已经放进 PC（在 x86-64 里叫 RIP）了。

**我现在知道第一条指令在哪儿了。第二条呢？**

这个问题放到 Arm 的 A64 指令集里，如果顺序执行，PC 加 4 就可以了。可 x86-64 的指令是变长的。哪怕只实现一个简化了很多的 Y86-64，我在写取指的时候也得先想清楚，我凭什么知道这一次该读几个字节？等到最后更新 PC 的时候，还要再判断一遍吗？

这次 pre 我用来演示的是一个给四个数取绝对值再求和的[小程序](https://github.com/abraxas914/Y86-Simulator-py/blob/19f9a47291378117f2e81b890bb03717fc56f100/test/abs-asum-jmp.yo)。有个地方我觉得挺有意思。[第 3 步](https://abraxas914.github.io/Y86-Simulator-py/#step=3)，PC 指向 `0x038`，程序开始执行 `main`。[第 43 步](https://abraxas914.github.io/Y86-Simulator-py/#step=43)，遍历数组的指针也走到了 `0x038`。

也就是说，我要是再多读一个数，就要把 `main` 的前八个字节当成数组元素来求绝对值了。

## 取指的时候，已经知道该加几了 {#fetch}

把这个程序开头的三行抄下来。

~~~text
0x000: 30f40002000000000000 | irmovq stack, %rsp
0x00a: 803800000000000000   | call main
0x013: 00                   | halt
~~~

我看这个文件的时候，其实有点作弊。第二行开头写着 `0x00a`，两行地址一减，第一条指令有多长就出来了。但我们写的模拟器省去了链接和加载的大部分细节，[load_program()](https://github.com/abraxas914/Y86-Simulator-py/blob/19f9a47291378117f2e81b890bb03717fc56f100/cpu.py#L444-L461) 按地址把机器码填进内存，PC 从 0 开始。留给取指阶段的就只有这些字节。

~~~text
30 f4 00 02 00 00 00 00 00 00 80 38 00 00 00 00 00 00 00 00
~~~

第三个字节和最后一个字节都是 `00`。为什么一个是栈地址的一部分，另一个就成了 `halt`？

### 两个独立的 if {#length}

先读 `30`。一个字节写成两个十六进制位，高四位是 `icode`，低四位是 `ifun`。这里的 3 已经告诉我这条指令是 `irmovq`。既然是把一个立即数送进寄存器，后面就得交代两件事。送到哪个寄存器？送进去的数是多少？

接着读一个字节 `f4`，低四位的 4 代表 `%rsp`，高四位的 F 表示这个位置不用寄存器。再读八个字节，按小端序解出来是 `0x200`。刚才那个 `00` 正好是这个数的最低字节。

所以我觉得 Y86-64 的编码很巧。**首字节里没有专门留几位写长度，可只看高四位，就已经能把整条合法指令的长度推出来了。** 真正的 x86-64 要复杂得多，还可能涉及前缀、多字节操作码和不同的寻址方式。

[fetch()](https://github.com/abraxas914/Y86-Simulator-py/blob/19f9a47291378117f2e81b890bb03717fc56f100/cpu.py#L157-L231) 里跟长度有关的逻辑，抽出来就这么几行。

~~~python
cursor = self.PC + 1

if self.icode in REG_BYTE:
    reg_byte = self.read_mem(cursor, 1)
    cursor += 1

if self.icode in CONSTANT:
    self.valC = self.read_mem(cursor, 8)
    cursor += 8

self.valP = cursor
~~~

第一个 `if` 问的是编码里有没有寄存器字节。这里措辞得很小心。比如 `call` 明明要用栈指针，但只要说了是 `call`，用哪个寄存器就已经确定了，没必要再花一个字节写一遍。

第二个 `if` 问有没有八字节的常数 `valC`。同样这八个字节，在 `irmovq` 里是立即数，在 `mrmovq` 里是相对于基址的位移，到了 `call` 里又成了目标地址。

| 寄存器字节 | 常数字段 | 总长 | 例子 |
|:---:|:---:|:---:|:---|
| 无 | 无 | 1 | `ret` |
| 有 | 无 | 2 | `addq %rax, %rbx` |
| 无 | 有 | 9 | `call main` |
| 有 | 有 | 10 | `irmovq stack, %rsp` |

这两个条件可以同时成立，所以是两个 `if`。第一条指令取完，游标从 0 走到 1，再到 2，最后停在 10，也就是 `0x00a`。我最开始想找的那个「第二行行首」，就是这么算出来的。

## 到了更新 PC 的时候，还剩什么要做？ {#return}

再往下走一条就知道了。

[第 2 步](https://abraxas914.github.io/Y86-Simulator-py/#step=2)，`call main` 从 `0x00a` 开始，占九个字节。取完以后，`valP = 0x013`，`valC = 0x038`。如果我问「下一条指令在哪儿」，说的是紧挨着这条指令排在内存里的那一条，答案是 `0x013`。说的是 CPU 下一条要执行的指令，答案又成了 `0x038`。

前面我一直把这两件事混在一起，才会觉得更新 PC 的时候还得再加一次。其实加法在取指的时候就做完了。到了 [update_pc()](https://github.com/abraxas914/Y86-Simulator-py/blob/19f9a47291378117f2e81b890bb03717fc56f100/cpu.py#L395-L412)，剩下的是选择。

~~~python
if self.icode == I_CALL or (self.icode == I_JMP and self.Cnd):
    self.PC = self.valC
elif self.icode == I_RET:
    self.PC = self.valM
else:
    self.PC = self.valP
~~~

光看这几行，很容易漏掉 `call` 对 `valP` 的使用。得往前翻到[访存阶段](https://github.com/abraxas914/Y86-Simulator-py/blob/19f9a47291378117f2e81b890bb03717fc56f100/cpu.py#L350-L358)才能看到它。

~~~python
data = self.valP if self.icode == I_CALL else self.valA
~~~

我们平时说「调用函数的时候把返回地址压栈」，这个返回地址具体从哪儿来？就是刚刚为了搞清楚一条变长指令有多长，一路往后挪的那个游标，最后停下来的位置。

| 步 | 指令 | 栈上的八个字节 | 更新后的 PC |
|---:|:---|:---|:---|
| [2](https://abraxas914.github.io/Y86-Simulator-py/#step=2) | `call main` | 往 `0x1f8` 写入 `0x013` | `0x038` |
| [5](https://abraxas914.github.io/Y86-Simulator-py/#step=5) | `call absSum` | 往 `0x1f0` 写入 `0x055` | `0x056` |
| [46](https://abraxas914.github.io/Y86-Simulator-py/#step=46) | `ret` | 从 `0x1f0` 读出 `0x055` | `0x055` |
| [47](https://abraxas914.github.io/Y86-Simulator-py/#step=47) | `ret` | 从 `0x1f8` 读出 `0x013` | `0x013` |

最后这条 `ret` 在 `0x055`，自己只有一个字节。它算出来的 `valP` 恰好是 `0x056`，也就是刚刚返回的那个函数的入口。真要顺着往下走，`absSum` 又要算一遍了。

### 除了 ret，valP 都会用到吗？ {#branch}

我 pre 完给自己记的第一条 comment 就是「除了 ret 之外，所有的 valP 都会被用到」。当时我想的是，连 `call` 都用到了啊。

还有一个很容易忽略的例子，就在开头那个数组的循环里。

~~~text
0x092  addq %r8, %rdi    # 指针往后挪 8 个字节
0x094  subq %r9, %rsi    # 剩下的元素个数减 1
0x096  jne  loop
0x09f  ret
~~~

[第 36 步](https://abraxas914.github.io/Y86-Simulator-py/#step=36)，还剩一个数，`jne` 跳回 `0x077`。这一次算出的 `0x09f` 既没写进 PC，也没像 `call` 那样存起来。无条件的 `jmp` 每次都这样。

最后一轮，数组指针从 `0x030` 加到 `0x038`。紧接着，计数从 1 减到 0，置位了零标志 ZF。[第 45 步](https://abraxas914.github.io/Y86-Simulator-py/#step=45)，同一条 `jne` 这次才选了 `valP = 0x09f`，开始返回。（至于 `halt`，我们的实现读到它就停了，连新的 `valP` 都没算。）

所以为什么没把 `main` 当成第五个数读进来？从头到尾都没有人检查过 `%rdi` 有没有越过数组末尾。只是这一次，**PC 没再回到那条读内存的指令上去。**

## 把 %rsp 自己压栈，再把栈顶弹给 %rsp {#stack}

我记的第二条 comment 跟栈有关。原来准备 pre 的时候，`pushq %rsp` 和 `popq %rsp` 我是当成两道特例题分开准备的。后来把两条指令的机器码写在一起看，发现有意思的地方恰好在那个没变的字节上。

~~~text
a0 4f    pushq %rsp
b0 4f    popq  %rsp
~~~

### 同一个 rA，方向正好相反 {#decode}

先把 `%rsp` 换成 `%rax`。压栈要把 `%rax` 里的数搬到内存里，弹栈要把内存里的数搬到 `%rax` 里。两次 `%rax` 都写在 `rA` 这个字段里，一次是源操作数，一次是目的操作数。

换回 `%rsp`，麻烦在于它还兼了一份差事。无论我显式写的是哪个寄存器，栈指针自己都得跟着减八或者加八。

拿[压栈测试](https://github.com/abraxas914/Y86-Simulator-py/blob/19f9a47291378117f2e81b890bb03717fc56f100/test/pushtest.yo)来说，原来 `%rsp = 0x100`。我得先知道新栈顶是 `0xf8`，才知道往哪儿写。那等我知道往哪儿写的时候，`%rsp` 会不会已经变成 `0xf8` 了？

在 SEQ 里，译码时两个读口都去读 `%rsp`，读出来的 `valA` 和 `valB` 都是 `0x100`。接下来分两路走。

~~~text
valA = 0x100  ──────────────────► 往内存里写的数
valB = 0x100  ── 减 8 ──► 0xf8  ─► 写到内存的哪个地址
~~~

减八只发生在第二路。测试里紧接着用 `popq %rdx` 把刚才压进去的数取回来，读出来的确实是 `0x100`。

### 弹栈时的「覆写」 {#duality}

反过来，[弹栈测试](https://github.com/abraxas914/Y86-Simulator-py/blob/19f9a47291378117f2e81b890bb03717fc56f100/test/poptest.yo)先在 `0xf8` 放了一个 `0xabcd`。执行 `popq %rsp`，从旧栈顶读出来的 `valM` 是 `0xabcd`，栈指针加八算出来的 `valE` 是 `0x100`。两个结果都要写回 `%rsp`。

这就是我在 [write_back()](https://github.com/abraxas914/Y86-Simulator-py/blob/19f9a47291378117f2e81b890bb03717fc56f100/cpu.py#L363-L393) 里特意留意的两行赋值。

~~~python
if dstE != RNONE:
    self.REG[dstE] = self.valE
if dstM != RNONE:
    self.REG[dstM] = self.valM
~~~

普通的 `popq %rax` 两处都得写，一处更新 `%rsp`，一处更新 `%rax`。碰巧两个目的寄存器相同，后一次赋值就把前一次盖掉，最后 `%rsp = 0xabcd`。单看寄存器和内存的效果，相当于一条 `mrmovq 0(%rsp), %rsp`。

我讲的时候用了「覆写」这个词。回头想想，这个先后顺序是 Python 带来的。硬件上完全可以在写入前判断两个端口是不是选中了同一个寄存器，冲突时让 M 口优先。到了时钟沿，`%rsp` 从 `0xf8` 直接变成 `0xabcd`，中间根本不用存一次 `0x100`。

把这两件事放在一起，我觉得记一句话就够了。

**指令附带的 ±8 不能干扰它显式写出的操作数。**

压栈时，拿旧栈顶的地址，写到新栈顶指向的内存里。减八不能改掉要压进去的源操作数。弹栈时，从旧栈顶指向的内存里读出一个数，拿它当新的栈指针。加八不能盖过目的操作数。一个从寄存器到内存，一个从内存到寄存器，这就是我说的对偶。

## Python 的整数到底有多少位？ {#bits}

写这个 Lab 还有一个收获，跟第四章关系倒没那么大。

第二章讲数据表示的时候，我们花了很多时间学无符号数、有符号数、补码。怎么算我会，但一直觉得隔了一层雾。比如说负数高位可以看成有无限多个 1。那我就把 1 一个一个往左添。

~~~text
       1     1
      11     3
     111     7
    1111    15
   11111    31
~~~

怎么算都离 $-1$ 越来越远了。

### 一串 1 怎么会趋向负一？ {#minus-one}

后来我发现，如果关心的是低位，这件事恰好可以反过来看。比如 15 和 $-1$，只看低四位，已经分不出来了。再往左添一个 1 得到 31，这次连低五位都分不出来了。

数学上真有这样一种距离。两个不同的整数 $x,y$，如果从最低位起连续有 $m$ 位相同，第 $m+1$ 位不同，也就是 $x-y$ 恰好含有 $m$ 个因子 2，就定义 $d_2(x,y)=2^{-m}$。两个数相等时距离为零。这就是 2-adic 距离。

在这个距离下，$2^n$ 是趋向于零的。于是连续 $n$ 个 1 和 $-1$ 之间的距离是

$$d_2(2^n-1,-1)=d_2(2^n,0)=2^{-n}\longrightarrow 0.$$

我很喜欢这个解释。每往左添一个 1，按平时的距离算，离 $-1$ 远一倍。按 2-adic 距离算，离 $-1$ 近一半。

其他负数也一样。比如 $-3=-1-2$，从全 1 里减掉二进制的 `10`，就得到 `…111101`。[Python 的整数位运算](https://docs.python.org/3/library/stdtypes.html#bitwise-operations-on-integer-types)可以按这种无限符号扩展的方式理解。真要往寄存器里写，截到第 64 位就好了。

### 哪些信息可以放心截掉？ {#ring}

我用 Python 模拟 64 位加减法，真正依赖的是剩余类环 $\mathbb Z/2^{64}\mathbb Z$ 的一个性质。低 64 位相同的整数代表同一个元素，拿其中任何一个去做加、减、乘，结果的低 64 位都一样。

比如把 $x$ 换成 $x+k\cdot 2^{64}$，加上同一个 $y$，两份结果仍然差 $k\cdot 2^{64}$。乘上 $y$，差就变成 $ky\cdot 2^{64}$，还是会被掩码整个截掉。

那为什么我在 [execute()](https://github.com/abraxas914/Y86-Simulator-py/blob/19f9a47291378117f2e81b890bb03717fc56f100/cpu.py#L305-L329) 里还得留着截断前的 `result`？看两次加法就很清楚。

| 按有符号数做加法 | 写回的 64 位 | 溢出标志 OF |
|:---|:---|:---:|
| $(2^{63}-1)+1$ | `0x8000000000000000` | 1 |
| $(-2^{63})+0$ | `0x8000000000000000` | 0 |

两次写回去的每一位都一样。光看结果，已经没法知道刚才有没有溢出了。

所以做 `addq`、`subq` 的时候，我先把两个输入按补码解释成有符号数，让 Python 放开了算。以减法为例，核心就是这么三行。

~~~python
result = b - a
valE = result & ((1 << 64) - 1)
OF = not -(1 << 63) <= result < (1 << 63)
~~~

回到求绝对值的程序里，`subq` 算完 $0-x$，下一条就是 `jle`。用来判断小于等于的是 `(SF ^ OF) | ZF`。这里要是只留下低 64 位，又没另外算出溢出标志，连下一步 PC 该去哪儿都可能判错。

## self.valP 在硬件里有个寄存器吗？ {#state}

最后还有一个我写 Python 的时候才会问出来的问题。`self.PC` 和 `self.valP`，在构造函数里都是一句赋值，写法一模一样。画到电路图上去，为什么 PC 要画一个框，`valP` 只标在线旁边？

### 单周期里，哪些东西要留到下一个周期？ {#wires}

还是看 `call main`。假如这条指令刚执行完，就把 `self.valP` 清掉，过四十多步，`main` 还能正常返回吗？

能。要是把栈里从 `0x1f8` 开始的八个字节清掉，那就真回不来了。

在单周期 SEQ 里，`valP` 是地址加法器的输出，`valC` 来自指令里的常数字段，`valA`、`valB` 是寄存器文件两个读口的输出，`valE` 从 ALU 出来，`valM` 从数据内存读出来。说得直白一点，**这些名字标的是线。** 比如 `valE`，可以把它想成从 ALU 接出来的 64 根线。

我在 Python 里顺着写了六个函数，前一个函数算完，得找个变量放着，后一个函数才能接着用。对应到 SEQ，六个阶段合起来才占一个时钟周期。信号沿着组合逻辑传播，等到时钟沿，该写寄存器的写寄存器，该写内存的写内存，PC 也锁存选好的地址。模拟器跨指令要保留的是 PC、寄存器文件、内存、条件码和运行状态。

### 加上流水线以后 {#pipeline}

现在把取指和访存拆到不同的周期。等 `call main` 走到访存阶段，取指端早就在给别的指令算 `valP` 了。如果我还从取指端直接拉 64 根线过来，这时候压进栈的是谁的返回地址？

这才需要寄存器。课本里的 PIPE 先把 `valP` 锁存在 D 流水线寄存器里。对 `call` 来说，译码时 A 口正好空着，可以把 `D_valP` 选作 `valA`，经由 `E_valA`、`M_valA` 一路带到访存阶段。

我们仓库的 [pipeline 分支](https://github.com/abraxas914/Y86-Simulator-py/blob/6eb721935d0ce13160d8dbbffae1d7c449546e8b/pipe.py#L12-L73) 写得更直接一点。`ExecuteLatch`、`MemoryLatch` 都带着这条指令的 `Instruction` 对象，访存时取它自己的 `instr.valP`。这些跨周期保存的字段，汇编程序看不到，也没法像用 `%rax` 那样去用它们。

我觉得把这两个时间跨度分开看，流水线寄存器和栈各自在干什么就特别清楚了。同一个 `0x013`，从取指等到访存，靠流水线寄存器。从调用等到返回，靠栈。

再回来看最开始那三行。以前我读到 `call main`，就顺着 `main` 这个标签往下找。这次我才注意到，紧挨着它的那行 `halt`，虽然要等到[第 48 步](https://abraxas914.github.io/Y86-Simulator-py/#step=48)才执行，它的地址在第 2 步就已经被当作数据，写进内存里了。

---

## 自己跑一遍 {#reproduce}

文中的步号可以直接点开看[模拟器](https://abraxas914.github.io/Y86-Simulator-py/)里的寄存器和内存。想看完整的 PC 轨迹，在[仓库主分支](https://github.com/abraxas914/Y86-Simulator-py/tree/19f9a47291378117f2e81b890bb03717fc56f100)下运行这三条命令就可以了。

~~~bash
python3 show_trace.py test/abs-asum-jmp.yo
python3 show_trace.py test/pushtest.yo
python3 show_trace.py test/poptest.yo
~~~
