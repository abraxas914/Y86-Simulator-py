# Y86-64 Simulator (Python 框架)

## 简介

在本实验中，你将实现一个 Y86-64 指令集 CPU 模拟器。此仓库中，我们在 `cpu.py` 中已经为你搭建好了文件解析器（Parser）和主循环骨架。你的任务是补全各个执行阶段的核心数据通路逻辑。

```bash
.
├─ test/           # 测试指令文件 (.yo 机器码文件)
├─ answer/         # 指令执行的标准结果快照 (.json)
├─ test.py         # 自动化评测脚本：运行模拟器 + 严格比对结果
└─ cpu.py          # 你需要完善的模拟器源代码
```

## 测试方法

请确保在 Python 3 环境下运行。使用以下命令进行自动化测试与评分：

```bash
python test.py --bin "python cpu.py"
```

如果你只想测试单个文件以观察输出格式，可以使用标准输入重定向：
```bash
python cpu.py < test/abs-asum-cmov.yo
```

### 顺序版与流水线演示

```bash
python3 show_trace.py test/asum.yo
python3 pipe.py test/asum.yo
python3 pipe.py test/asum.yo --no-forwarding
python3 -m unittest -v test_pipeline
```

`show_trace.py` 按指令显示执行前后的 PC，以及寄存器、条件码和内存变化。
`pipe.py` 按时钟周期显示 F、D、E、M、W 里的指令。加 `--json` 可导出逐拍轨迹和最终状态。

建议先读 `cpu.py` 里的 `run()`、`simulate()` 和六个阶段，再看 `pipe.py` 的 `step()`。
流水线用与顺序版相同的指令规则。遇到跳转和调用就暂停取指，等 E 算出目标再继续；
返回地址由 M 从栈中读出。数据转发优先取较新的 E 结果，其次取 M 的结果，W 在同一拍先写回寄存器。
遇到紧跟加载指令的消费者时，F 和 D 保持一拍，向 E 插入一个气泡，下一拍从 M 转发加载值。

---

## 实验任务

为了通过所有测试用例，你需要在 `cpu.py` 相应的 `TODO` 处实现以下 Y86-64 核心指令集的逻辑：

- **数据传送指令**：`irmovq`, `rrmovq`, `mrmovq`, `rmmovq`
- **条件传送指令**：`cmovXX` (包括 `cmovle`, `cmovl`, `cmove`, `cmovne`, `cmovge`, `cmovg`)
- **算术与逻辑运算指令 (`OPq`)**：`addq`, `subq`, `andq`, `xorq`（需正确更新 `ZF`, `SF`, `OF` 条件码）
- **分支与跳转指令**：`jmp` (无条件跳转) 以及 `jXX` (条件跳转，如 `je`, `jne`, `jle` 等)
- **函数调用与栈操作**：`pushq`, `popq`, `call`, `ret`
- **系统控制**：`halt`, `nop`

完成后请把仓库链接提交至 E-Learning 平台。

你需要另行准备用于汇报的演示文稿，并单独提交到 E-Learning 平台的另一个作业上。
