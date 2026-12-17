<div align="center">

# Socratic Coder（苏格拉底式编程助教）

**由确定性安全沙箱驱动的本地 AI 编程教练：代码级防剧透、反贪心对抗反例 Hack、开源题库兼容与 MCP 插件化。**

[English](README.md) | **简体中文**

[项目展示页](https://kethermetatron.github.io/socratic-coder/) · [快速启动](#快速启动) · [MCP 插件接入](#mcp-插件接入) · [系统架构](#系统架构与测试)

</div>

---

**Socratic Coder** 通过**本地零 Docker 隔离 Python 沙箱**获取客观报错与边界结果，结合**代码级 L1–L4 防剧透状态机**与**对抗性反例 Hack 引擎**，引导学生独立思考并定位修复 Bug，彻底告别“模型幻觉判题”和“一问就吐出完整答案”。

---

## 实机界面预览（暗色调实录 · 力扣 #14 最长公共前缀）

### 1. 全流程实机演示（力扣直拉 → 对抗边界用例 → 防剧透拦截 → 越界报错引导 → 8/8 全绿 L4 复盘）

![Socratic Coder 实机完整演示](docs/assets/demo-lcp-live.gif)

### 2. 力扣链接一键导入 + 6 条沙箱真值校验的对抗隐藏用例

![力扣单题导入与对抗隐藏用例](docs/screenshots/ui-leetcode-import.png)

### 3. 防剧透拦截与沙箱客观报错引导

![L1 防剧透拒绝直接吐代码](docs/screenshots/ui-anti-spoiler.png)

![越界代码 5/8 沙箱报错与苏格拉底引导](docs/screenshots/ui-buggy-sandbox.png)

### 4. 修复后 8/8 全绿通过（4.6 ms）并解锁 L4 复杂度复盘

![8/8 全部通过与 L4 复杂度复盘](docs/screenshots/ui-pass-l4.png)

---

## 核心特性

### 1. 确定性隔离代码沙箱（`sandbox.py`）
- **AST 白名单与反射拦截**：仅放行算法常用标准库，拦截危险模块导入、`eval`/`exec`/`open` 以及双下划线反射逃逸（`__subclasses__`、`__globals__` 等）。
- **隔离进程零泄露**：使用 `python -I` 隔离运行，**清空子进程敏感环境变量（绝不泄露 `LLM_API_KEY`）**；重定向用户 `stdout` 防 JSON 污染；3 秒超时强杀；原生兼容独立函数与力扣 `class Solution:` 写法。
- **隐藏边界用例脱敏**：隐藏用例在前端表格与 LLM Prompt 中仅反馈场景类别与通过状态，不泄露输入与真值。

### 2. 四级防剧透状态机（`L1–L4`）+ 输出层物理拦截
状态流转完全由 Python 硬逻辑控制，LLM 无权越级：

| 等级 | 触发条件 | 教学策略 | 代码级 Guardrail |
| :--- | :--- | :--- | :--- |
| **`L1_CONCEPT`** | 默认初始态 | 仅指出失败边界类别与宏观思路方向 | 拦截全部代码块、`def` 定义及多行 Python 实现 |
| **`L2_LOCATE`** | 连续有效失败 ≥ 2 次或主动升级 | 结合 Unified Diff 与报错定位问题逻辑块 | 禁止贴代码；未改代码重复提交不增加失败计数（防刷级） |
| **`L3_PSEUDOCODE`** | 连续有效失败 ≥ 3 次或主动升级 | 允许 2–4 行中文自然语言步骤与数据结构建议 | AST 拦截可运行的完整 Python 函数实现 |
| **`L4_SOLUTION`** | 全量单测通过 或 显式点击“放弃并查看解析” | 时间/空间复杂度复盘与完整参考实现 | 主动解锁放行 |

若草稿触发防剧透规则，`guardrail.py` 立即拦截并执行一次轻量重写；若重写后仍违规，强制切换为**确定性无剧透安全模板**，确保零泄露。

### 3. 反贪心对抗反例 Hack 引擎（`adversarial.py`）
- **动态反例 Hack（`🎯 构造反例 Hack`）**：当学生的局部最优贪心代码恰好通过了公开示例时，引擎针对性构造反例输入（例如零钱兑换的 `[1, 3, 4], 6`），在隔离沙箱内执行**参考解 vs 学生代码双端对拍**。仅当沙箱实证 `student != oracle` 时才确认击穿，自动将该反例写入本题测试集并触发无剧透引导。
- **静态对抗隐藏用例生成**：导入力扣公开单题时，可选同步生成并经沙箱真值校验的反贪心/极端边界隐藏用例。

### 4. 独立写前对话窗 + 开源题库生态
- **独立思路引导与答疑栏**：动笔写代码前即可随时咨询审题切入点与边界陷阱，**不计入失败提交次数**，且同样受防剧透校验与多轮对话记忆保护。
- **多源题库兼容**：内置 6 道经典算法题，支持本地拖拽/CLI 导入 **MBPP / MBPP+**、**HumanEval / HumanEval+**、**LeetCode JSON/JSONL**，以及直接粘贴 **力扣 CN / LeetCode 官网链接**拉取单道公开题。

### 5. 系统级本地加密密钥保护（零明文 `.env`）
- 参照 Feynman Agent 的安全架构，支持在侧边栏或 CLI 配置任意 OpenAI 兼容模型（DeepSeek / OpenAI / Qwen / Ollama / vLLM）。
- 密钥通过 **Windows DPAPI + Fernet**（绑定当前系统账户，免密解锁）或可选 **PBKDF2-SHA256 口令**加密存储于 `.gitignore` 忽略的 `./data/secrets.enc.json` 中，**绝不落盘明文 `.env` 或进入 Git 历史**。

---

## 快速启动

需要 Python 3.11+。所有依赖严格安装于项目专属 `.venv` 中，绝不干扰系统 Python 或 Conda 环境。

```powershell
git clone https://github.com/kethermetatron/socratic-coder.git
cd socratic-coder

# 一键创建隔离 .venv 并启动双栏 Web IDE：
# Windows：双击 Start-Socratic.bat（或终端执行 .\Start-Socratic.bat）
# macOS / Linux：./start.sh

# 或手动创建项目虚拟环境启动：
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m socratic_coder.launcher
```

### 加密保存 API Key（推荐在 Web 侧边栏或 CLI 中设置）

```powershell
# 使用 Windows DPAPI + Fernet 本地加密保存（绝不写明文 .env）
.\.venv\Scripts\python.exe -m socratic_coder.adapters.cli config set `
  --base-url https://api.deepseek.com/v1 `
  --model deepseek-chat `
  --api-key "sk-your-api-key"

# 查看脱敏配置状态
.\.venv\Scripts\python.exe -m socratic_coder.adapters.cli config show

# 清除本地加密密钥
.\.venv\Scripts\python.exe -m socratic_coder.adapters.cli config clear
```

### 常用 CLI 命令

```powershell
# 列出题库 / 仅运行沙箱单测（零 API 消耗）
.\.venv\Scripts\python.exe -m socratic_coder.adapters.cli problems
.\.venv\Scripts\python.exe -m socratic_coder.adapters.cli test two_sum --code "def two_sum(nums, target): return [0, 1]"

# 从力扣链接直接拉取单题（--enrich 可选同步生成沙箱校验的对抗边界用例）
.\.venv\Scripts\python.exe -m socratic_coder.adapters.cli import-lc https://leetcode.cn/problems/3sum/ --enrich

# 批量导入本地 MBPP / HumanEval JSONL 题库
.\.venv\Scripts\python.exe -m socratic_coder.adapters.cli import-bank data/samples/mbpp_sample.jsonl

# 对当前实现发起反贪心对抗 Hack
.\.venv\Scripts\python.exe -m socratic_coder.adapters.cli hack lc_coin_change --file greedy.py
```

---

## MCP 插件接入

通过 `fastmcp` 暴露 `stdio` 协议服务，自动加载本地加密配置（MCP 配置文件中无需写任何明文 Key）。

### Cursor / Claude Desktop 配置示例

```json
{
  "mcpServers": {
    "socratic-coder": {
      "command": "C:\\path\\to\\socratic-coder\\.venv\\Scripts\\python.exe",
      "args": ["-m", "socratic_coder.adapters.mcp_server"],
      "env": {
        "DATA_DIR": "C:\\path\\to\\socratic-coder\\data"
      }
    }
  }
}
```

### 暴露的 6 个原子 MCP 工具
1. `list_problems()` — 列出内置与导入题库。
2. `get_problem(problem_id)` — 获取题面、模板与公开示例（不含参考解）。
3. `run_code_tests(problem_id, code)` — 在 AST 安全隔离沙箱运行单元测试。
4. `submit_for_socratic_review(session_id, problem_id, code, user_question="")` — 完整闭环：沙箱单测 → Diff → L1–L4 分级引导 → Guardrail 校验。
5. `request_next_hint_level(session_id, problem_id="")` — 显式推进提示等级（`L1 → L2 → L3`）。
6. `reveal_solution(session_id, problem_id="")` — 显式解锁 `L4_SOLUTION`。

---

## 系统架构与测试

```mermaid
flowchart LR
    subgraph Adapters["薄适配层"]
        UI["Streamlit 双栏 IDE<br/>app_streamlit.py"]
        CLI["Typer 命令行<br/>cli.py"]
        MCP["FastMCP 服务 (stdio)<br/>mcp_server.py"]
    end

    subgraph Core["无头核心引擎"]
        AC["SocraticAgent<br/>L1-L4 状态机 + 写前独立对话"]
        SB["LocalSubprocessSandbox<br/>AST 白名单 + python -I"]
        GD["Anti-Spoiler Guardrail<br/>正则 + AST + 确定性兜底"]
        ADV["Adversarial Engine<br/>反贪心反例沙箱对拍"]
        IMP["题库导入与拉取<br/>力扣链接 / MBPP / HumanEval"]
        ST["SessionStore &amp; ProblemBank<br/>原子 JSON + Unified Diff"]
        SEC["EncryptedConfigStore<br/>DPAPI / PBKDF2 + Fernet"]
    end

    UI --> AC
    CLI --> AC
    MCP --> AC
    AC --> SB
    AC --> GD
    AC --> ADV
    AC --> IMP
    AC --> ST
    AC -.-> SEC
```

### 运行离线自动化测试

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

### 开源协议

MIT License — 详见 [LICENSE](LICENSE)。
