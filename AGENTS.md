# AGENTS.md

面向在 smart-autocommit 源码树**内部**工作的编码 agent 的仓库级契约。日常使用见
[README.md](README.md);设计理念见 [ARCHITECTURE.md](ARCHITECTURE.md)。本文件记录
**不可从常识推导的坑**——踩到新坑就更新它。

## 这是什么

一个智能 git 自动提交引擎。确定性门禁决定*什么可以进入历史*;LLM 只负责写提交信息、
研究未知路径,**绝不阻塞 commit**。一份配置纳管多个仓库。纯标准库,Python ≥ 3.11,
运行时零依赖。

它**不会**:替你改 `.gitignore`、force-push、扫描 diff *内容*找密钥(只看文件名),
也不作为常驻守护进程运行(纳管模式是一个 systemd timer)。

## 构建 / 测试

```sh
uv sync                                   # 建好 venv(Python 3.11)
uv run pytest -q                          # 单测 + 场景矩阵
uv run python -m evals.run                # 可重放的记分板(JSONL);版本门禁
uv run python -m compileall -q src evals  # 快速语法扫描
```

改过的代码用 `uv run …` 验证,绝不用全局安装的 `sac`(它可能是另一个版本)。场景桩是
离线的 `command` provider——**测试绝不调用真实模型或网络**;保持这样。

## 硬不变量(别让它们回退)

- **LLM 绝不阻塞 commit。** 任何 provider 失败都必须降级为 `None`,让确定性路径继续。
  provider 自己捕获异常,绝不向引擎抛出。新增 provider 时遵守这个契约。
- **只有 `--stat`/`--name-status` 能到达模型。** `message.py` 是*唯一*为 LLM 组装变更的
  地方,它绝不能读取 diff 正文。`test_message.py` 断言新增行内容绝不出现在 prompt 里——
  保持这个测试绿色。*已记录的例外:* 选择性开启的 `agent` 研究 provider 会跑一个能读文件
  内容的工具型 agent——它被刻意排除在这个保证之外(默认的 `chat` 研究器不是)。别把保证的
  措辞扩展成"覆盖 `agent`"。
- **未知路径默认 EXCLUDED**——不被任何 known-paths 前缀覆盖(`covered_by_known`,目录边界)
  的路径先排除,再研究。绝不把 gate 3 翻成 default-include。
- **`escalating` 研究降级为 `None`,绝不冻结成 `track`。** 当 chat 说 `track` 但 agent 无法
  复核(缺失/超时/没有 `DECISION`)时,provider 返回 `None`——*不是* chat 那个未经复核的
  `track`。引擎只在决策非 `None` 时才写入研究冷却;返回 `track` 会冻结一个*未经验证*的判断,
  让这条路径不再被重新审视。`None` 让它不被记录、下次运行重试,这是安全的,因为研究永远只是
  *建议*。别在 escalation 失败时"好心地"回退到 chat 的判断。
- **Auto-apply(`research.auto_apply`)是选择性开启且有界的——别扩大它。** 默认 OFF(打开它
  就让一个 LLM 判断来左右什么进入历史)。即便打开:(1) 一条值得 track 但含敏感样貌文件的路径
  会被 HELD 待人工复核,绝不自动 track;(2) 自动应用的 `track` 只批准 gate 3——下次运行它仍要
  过 gate 1/2/4/6,绝不能绕过;(3) 它在*下次*运行生效,绝不在研究它的同一次运行(default-exclude
  缓冲);(4) `ignore` 自动 denylist 存在仓库**外部**的 state 里——绝不改纳管仓库的 `.gitignore`;
  (5) 每次应用的改动都有审计(`audit/<repo>.jsonl`)。只有确定性判断才会应用——`None` 永远不会。
- **Push 绝不 `--force`。** 保持 `classify_push` 区分 diverged(报错,保留本地)和 unreachable
  (警告,重试)。

## 约定

- **给人看的一律走 stderr;stdout 是神圣的**——只有 `--json` 写 stdout(`_io.emit_json`)。
  日志走 `_io.log`。
- **语义化退出码**(`_io.py`):0 成功 · 1 某仓库未过门禁/提交失败 · 2 用法/配置错误。
  致命的用户错误抛 `SacError(msg, code=…, hint=…)`;别用 `print()+exit`。
- **每条读取路径的 git 命令都走 `gitcmd.git`**(它内置了 `-c core.quotepath=false`)。
  绝不为读路径直接 shell 调 git。
- **给定文件系统时门禁是纯函数**——保持 `classify_entry` 无副作用,以便可单测;暂存发生在
  引擎里。
- **门禁顺序有讲究**:denylist → nested → unknown → size,逐条目执行。`test_gates.py` 钉死它。
- **state 存在纳管仓库之外**(`state.py`)——别把引擎 state 写进你纳管的仓库;那会触发它自己的
  gate 3 并污染历史。

## 坑(经验证实的)

- **`pi -p` 会卡死等 stdin EOF** → `AgentResearchProvider` 传 `stdin=DEVNULL`。别删它。
- **没有 `core.quotepath=false` 时 git 会把非 ASCII 路径转义成八进制** → 会损坏 `top_segment`。
  已在 `gitcmd.git` 统一处理。
- **qwen 的 OpenAI 兼容端点对推理模型的 `developer` role 会 400** → 我们只发 `user`。别往
  `openai_compat.py` 加 system/developer role。
- **systemd `--user` 启动时 PATH 极简**,不含 nvm bin → `bl`/`pi` 消失,引擎全程静默降级。
  unit 模板里记录了把工具目录加进 `Environment=PATH`。
- **调度器任务(systemd `--user` / launchd)不继承登录 shell 的环境** —— PATH 不继承,
  自定义的 `XDG_CONFIG_HOME`/`XDG_STATE_HOME` 更不继承。所以被调度的 `sac` 无论安装者
  shell 里设了什么,都按*默认值*(`~/.config`、`~/.local/state`)解析 config/state。
  后果:任何写进 unit/plist 的绝对路径(比如 launchd 的 `StandardOutPath` 日志)都必须用
  这个默认值,且 `install.sh` 的 `mkdir` 必须建这个默认目录 —— **不要**把安装器的 mkdir
  写成 `${XDG_STATE_HOME:-…}`-aware,否则会建一个任务永远用不到的目录,而任务真正要用的目录
  始终不存在(launchd 打不开日志 → agent 起不来)。installer-mkdir、plist-path、运行时
  `state_dir()` 三者必须指向同一个默认路径。自定义 XDG 的用户自己把 `XDG_*` key 手动加进
  unit/plist(README 和 plist 注释里有说明)。
- **dry-run 是真的会暂存再重置。** 别"优化"掉 dry-run 分支里的 `git reset`——gate 6 和提交
  信息需要一个真实的暂存集,而那个 reset 才是让工作树不被动过的关键。
- **`subprocess.run` 不接受 `input=` 和 `stdin=` 同时存在**——`CommandTextProvider` 只选其一。
  动那段代码时小心。
- **`config.normalize_legacy` 必须保持纯函数**(返回新 dict)——中央 `defaults` 和每个 repo
  条目分别归一化再合并;改动入参会跨 repo 泄漏。
- **CI 工具版本:钉死它们;Action 的大版本别名不保证存在。** `uvx <tool>` 会浮动到最新发布——
  一条新 ruff 规则曾把 CI 搞红过。ruff 现在钉死在 `[dependency-groups]` 里,通过 `uv run ruff`
  跑,而非 `uvx`。升级 GitHub Action 时别从 `releases/latest` 推断 `@vN`:`astral-sh/setup-uv`
  只提供 `v6`/`v7` 大版本别名(没有 `@v8`,只有具体的 `v8.x` tag)。钉死前用
  `gh api repos/<owner>/<repo>/git/ref/tags/vN` 验证。

## 提交 / PR

- 按逻辑单元提交;精准 `git add`(绝不 `git add -A`/`.`)。提交信息说清*做了什么*和*为什么*,
  用类 conventional 前缀(`feat:`/`fix:`/`test:`/`docs:`/`refactor:`)。
- `BRIEF.md` 是 owner 的构建 brief,含特定主机路径——它已 gitignore,绝不能提交到公开仓库。
  把 owner/主机相关细节挡在代码和文档之外。
- 用户可见的改动要 bump `[project] version` 并加一条 CHANGELOG。**bump 版本号会同时改动
  `uv.lock`**(它钉着本项目自己的 version)——别忘了把 `uv.lock` 一起 commit,否则发布的
  tag 树里 pyproject 和锁不一致。CI 的 `uv lock --check` 现在会拦这个漂移。
