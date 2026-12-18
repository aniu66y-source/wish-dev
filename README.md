# wish-dev · 许愿式开发

一个安装到 AI 编程助手里的「技能包」：你用一句自然语言提出软件开发愿望，AI 就按一套固定的工程流程，从调查需求一直推进到交付可验收的成果，而不是随手写几段代码就结束。

- 当前版本：**2.4.8**。下载以 [GitHub Releases 实际附件](https://github.com/aniu66y-source/wish-dev/releases) 为准。
- `v2.4.7` 标签已推送（指向提交 `4d50eca`），但未创建 GitHub Release、无发布附件：其 `main` 与标签 CI 的 Windows 打包安全测试因临时目录短/长路径断言不一致（`RUNNER~1`/`runneradmin`）失败（[main CI](https://github.com/aniu66y-source/wish-dev/actions/runs/50217311869)、[标签 CI](https://github.com/aniu66y-source/wish-dev/actions/runs/50217338862)）。
- 2.4.6 历史发布附件见 [2.4.6 发布页](https://github.com/aniu66y-source/wish-dev/releases/tag/v2.4.6)；旧标签 `v2.4.6` 当前解引用为提交 `c583541`，不再指向原记录中的发布提交 `a86f8505`。
- 仅支持 Windows。逐版变更见 [CHANGELOG.md](CHANGELOG.md)，版本历史见 [Releases](https://github.com/aniu66y-source/wish-dev/releases)。

---

## 一、它是做什么的

普通用法里，你对 AI 说「帮我做个小工具」，它可能直接开始写代码，做完是否有用、是否完整往往说不清。装上 wish-dev 后，AI 会按 12 个阶段推进你的愿望：

| 阶段 | 做什么 |
|---|---|
| 1–2 | 弄清你要什么，调查现状和可行性 |
| 3–7 | 定产品方案、选技术、做设计、搭好可运行的骨架 |
| 8–9 | 分包并行开发，并由独立的 AI 评审代码质量 |
| 10–12 | 部署、在真实环境验收，最后交工并留下维护说明 |

几个核心特点：

- **执行交给子智能体**：主对话只做规划和验收，调查、写码、测试、评审都派给宿主派生的独立执行体，避免主对话越权乱改。
- **先计划、后动手**：开工前 AI 必须先把要做的事写成明确的任务计划并通过自带脚本的自查，才允许开始改代码，避免没想清楚就乱动手。
- **失败不糊弄**：每个任务有有限的修复尝试次数，反复失败会被明确标为「阻塞」并说明原因，而不是无限重试或堆补丁掩盖问题。
- **要求上线就必须真上线**：约定了部署就不允许用本地演示交工，验收要有真实证据。

## 二、适合谁用

**适合**：使用能在 Windows 上运行、且支持「子智能体」（AI 可以派出独立的下属执行体）和工具调用的 AI 编程助手，想完整交付软件项目的用户。

**不适合**：
- 你使用的 AI 助手不能派生子智能体——此时它只会降级为帮你整理需求和计划，不会做完整开发。
- 你需要在 Linux 或 macOS 上使用——本项目仅做 Windows 验证，不承诺其他系统。

**环境要求**：
- Windows 系统。
- 技能的检查脚本需要 Node.js 18 及以上（AI 宿主一般已具备；没有时 AI 会尝试引导补装）。
- 项目是 Git 仓库时，评审材料采集还需要 Git 2.45 及以上（支持 `--no-lazy-fetch`）与 Windows 自带的 `powershell.exe`；非 Git 项目不要求 Git。
- 普通用户只下载 ZIP 安装，不需要 Python；只有维护本仓库的人才需要 Python 3.10+。
- 运行中的临时文件会放在 `WISH_DEV_RUNTIME_ROOT` 环境变量指向的目录，或你指定的目录，不会写进你的项目。

## 三、下载与安装

### 1. 下载

2.4.8 安装包为 `wish-dev-2.4.8.zip`，下载以 [GitHub Releases 实际附件](https://github.com/aniu66y-source/wish-dev/releases)（[v2.4.8 发布页](https://github.com/aniu66y-source/wish-dev/releases/tag/v2.4.8)）为准。

> 注意：不要误选页面底部 GitHub 自动生成的「Source code」压缩包，那是源码，不是安装包。

附件直链（实际可用性以 GitHub Releases 附件为准）：

- [wish-dev-2.4.8.zip](https://github.com/aniu66y-source/wish-dev/releases/download/v2.4.8/wish-dev-2.4.8.zip)
- [wish-dev-2.4.8.zip.sha256](https://github.com/aniu66y-source/wish-dev/releases/download/v2.4.8/wish-dev-2.4.8.zip.sha256)（校验值）
- [wish-dev-2.4.8.manifest.json](https://github.com/aniu66y-source/wish-dev/releases/download/v2.4.8/wish-dev-2.4.8.manifest.json)（文件清单）

### 2. 校验下载是否完整（可选但建议）

在 PowerShell 中、于 ZIP 所在目录执行：

```powershell
Get-FileHash wish-dev-2.4.8.zip -Algorithm SHA256
```

输出的哈希应等于随附 `.sha256` 文件的内容（以下为 2.4.8 隔离打包实测值）：

```text
e581876728e786c9e88265e03d4c3d1c50005af7fb007057f171d1043c696a55
```

### 3. 安装到宿主

按你的 AI 助手（宿主）自带的技能导入规则，导入下载的 ZIP；或将 ZIP 解压后，把其中完整的 `wish-dev/` 目录复制到宿主的技能目录。两点提醒：

- 不要只复制 `SKILL.md` 一个文件——技能依赖同目录的引用文档和脚本。
- 如果宿主里已有同名旧版本技能，先备份再替换，安装后确认 `SKILL.md`、`references/`、`scripts/` 都能被宿主读到。

安装细节与宿主能力自检见 [安装与兼容说明](references/portability.md)。

## 四、开始使用

只安装不会自动启动任何开发，需要你主动发起。把下面这段话复制给宿主对话框，替换省略号即可：

```text
使用 wish-dev（许愿式开发）：我想做一个……，目标用户是……，
核心流程是……，项目位置是……，希望交付到……
先自主调查，按约束推进到交工，只有关键业务或缺失授权需要我决定时再问。
```

发起后 AI 会先确认目标与项目位置、探测自身能力，然后逐步推进；常规技术选择它会自行决定，只有关键业务决策或缺少授权（如账号、费用、对外发布）时才来问你。

**怎么判断它真的在按流程工作**：

- 开工前，你指定的项目位置会出现任务计划与进度记录文件（`wishes/<编号>/` 目录）——没有这些文件它不应开始写业务代码。
- 每个阶段它应汇报「做了什么、证据在哪」，而不是只说「做完了」。
- 交工时应有可运行入口和验收说明；如果你约定了上线，它不能用本地演示代替。

**常见问题**：

| 现象 | 说明 |
|---|---|
| AI 说装好了但发起愿望没反应 | 检查技能目录是否完整（含 `references/`、`scripts/`），并确认宿主已加载该技能 |
| AI 直接开始写码、没有先调查 | 明确提醒它「按 wish-dev 流程先调查再实现」；仍不行说明宿主能力不足，见下一条 |
| AI 提示缺子智能体能力 | 该宿主只能降级为整理需求与计划，不承诺完整开发；换支持的宿主或接受降级 |
| 脚本报 Node 版本错误 | 安装或升级 Node.js 18+ 后重试 |
| 任务中途宿主被关闭 | 不支持自动唤醒；重新发起时说明「续做已有任务」，AI 会先核对已有进度再继续 |
| 哈希校验对不上 | 重新下载 ZIP；确认没有下载成 Source code 压缩包 |

## 五、限制与隐私

如实说明，不夸口：

- **平台**：仅 Windows；不承诺 Linux/macOS 运行或验收。
- **验证范围**：2.4.8 在 Windows 本机通过三条门禁并完成隔离目录打包实测：`package_skill.py --check` 通过（12 个打包文件、57 条内部链接、2 个 `.mjs` 语法检查、7 个质量维度 PASS、无契约缺口/版本漂移）；Node 253 项中 250 通过、3 跳过、0 失败；Python 146 项 `OK`、6 跳过；隔离打包 12 个成员、101752 字节、SHA-256 `e581876728e786c9e88265e03d4c3d1c50005af7fb007057f171d1043c696a55`。跳过项按本机环境条件未计为通过：Node 侧 3 项文件符号链接创建 EPERM，Python 侧 6 项无创建符号链接权限（WinError 1314）。CI 与发布记录以 [GitHub Actions](https://github.com/aniu66y-source/wish-dev/actions) 与 [GitHub Releases](https://github.com/aniu66y-source/wish-dev/releases) 实际记录为准；本机结果不代表 GitHub Actions 通过、发布验收、跨宿主真实开发或部署验收。2.4.7 曾在本地通过三条门禁和打包，但其 `main`/`v2.4.7` CI 的 Windows 打包安全测试因短/长路径断言不一致失败，未创建 GitHub Release。行为评估未执行：本宿主不能独立采样、子智能体不能再派工，无法形成隔离的 RED/GREEN 采样，不能宣称行为评估通过。2.4.6 历史记录及旧标签当前指向 `c583541` 的勘误见 [CHANGELOG.md](CHANGELOG.md)。
- **中断恢复**：不支持宿主关闭后自动唤醒，需要你重新发起。
- **隐私边界**：技能本身不含账号、密钥或本机路径等个人信息；评审用的文件采集脚本只读本地文件、不提交不推送；运行缓存放你指定的目录、不进项目与全局缓存；打包流程会拒绝把日志、缓存、临时文件打进安装包（按文件名判断，不能识别所有敏感内容）。
- **授权**：本仓库未附开源许可证，使用与分发授权以仓库所有者约定为准。

## 六、进阶：维护与发布（面向仓库维护者）

普通用户可跳过本节。完整约定见 [AGENTS.md](AGENTS.md)，技能规则见 [SKILL.md](SKILL.md)。

- **提交前必须通过三条本地检查**（文档改动也要跑）：

  ```bash
  python -B tools/package_skill.py --check
  node --test tools/test_plan.mjs
  python -B -m unittest discover -s tools -p "test_*.py"
  ```

- **打包**：`python -B tools/package_skill.py` 一次产出 zip、manifest、sha256 三件套到 `packages/`（派生物，不提交 git）。

<details>
<summary>发版关键细节（原仓库约定摘录，完整版见 AGENTS.md 与 CHANGELOG）</summary>

- 未提交的发布内容不得打包：逐项暂存本轮文件并提交，记录发布提交的完整 SHA。
- 打包须在发布提交的隔离副本（仓库外运行根中的独立副本，副本 HEAD 等于发布 SHA、工作区无改动）中进行；核对 ZIP 成员与该提交对应文件逐字节一致，ZIP 摘要与 manifest / `.sha256` 一致，文本为 LF。
- 与本轮无关的用户文件保留原位并单列，不能为得到空工作区而删除或提交它们。
- 发版 = 新版本 + 新附注标签，不移动或强推既有标签；附注标签本地用 `git rev-parse "v<版本>^{}"`、远端用 `refs/tags/v<版本>^{}` 解引用到提交后再比较，目标一致且 Release 附件齐全即复用，目标不同即停止报告冲突。
- 发布附件 manifest 只记文件名，不含本机绝对路径；`packages/` 与 `dist/` 均为派生物，不入 git。

</details>

- **修改流程**：改 `SKILL.md` 或 `references/` 对应文件 → 更新版本号并同步 [CHANGELOG.md](CHANGELOG.md) → 跑三条检查 → 审查差异（确认无密钥/日志/缓存）→ 经授权后提交推送；大版本发布前按 [行为评估说明](tools/eval/README.md) 跑 RED/GREEN 评估。
- **发版**：新版本配新标签，不移动既有标签；从发布提交的隔离副本打包，附件上传到 [GitHub Releases](https://github.com/aniu66y-source/wish-dev/releases) 并回读核对。
- **仓库结构**：`SKILL.md` 主入口、`references/` 生命周期与模板、`scripts/` 运行时脚本（Node 18+）、`tools/` 维护工具（不随技能打包）、`tools/eval/` 行为评估场景。打包只含白名单后缀内的文本与图片文件，缓存目录跳过，日志/压缩包/未知类型直接报错拒绝。
