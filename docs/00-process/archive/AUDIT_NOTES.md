> **纠错功能已在 0.4.0 移除**：本文件为历史归档，保留原文；文中纠错/模型/接口描述均不再代表现行能力。

# 归档报告审计标注（2026-12-09）

> 本文只标注 8 份历史归档报告的不实断言。0.4.0 已采用单进程 PyO3 架构，
> 现行状态以 `../single-process-migration.md` 为准；归档报告中「双进程现状」一律是历史口径。

本目录 8 份进度 `.md` 与 3 份设计 `.docx` 均为**原文原样保留的历史记录**，不作事实依据。
以下逐条列出**已核实不实**（或有证据表明无依据）的断言，行号按归档前原文。
权威状态见上层 `../single-process-migration.md`；设计/规格见 `../single-process-design.md`。

## 1. 「cargo check 通过 / 仅 MSVC 警告」——已核实不实

| 出处 | 原文断言 | 核实证据 | 结论 |
|---|---|---|---|
| `SESSION_NOTES.md:39-41` | 「Rust 端：`cargo check` 已完成，3 个 package 编译成功；`libsqlite3-sys` 有 MSVC 构建警告（非核心功能）」 | `apps/desktop/src-tauri/{check_err.txt,check_output.txt,build_output.txt}` 三份日志均为 `error: failed to run custom build command for libsqlite3-sys v0.28.0`，build-script `exit code: 1`；`target/debug/build/libsqlite3-sys-*/` 两个目录均无 `output` 文件 | **已核实不实**：是构建失败，不是警告 |
| `FINAL_REPORT.md:113-118` | 「cargo check -p xifeng 结果：3 个 package 成功编译；libsqlite3-sys 有 MSVC 构建警告（非核心功能，可运行）」 | 同上 | **已核实不实** |
| `STATUS_CHECKLIST.md:22-25` | 「cargo check -p xifeng 结果：3 个 package 编译通过；libsqlite3-sys 有 MSVC 构建警告（非核心功能，可运行）」 | 同上 | **已核实不实** |
| 另有 `metadata.json`（21:39）、`xifeng_check.txt`（22:02） | 报告称依赖已就绪 / check 通过 | 两份日志均为 `ime-py` 依赖 `numpy ^0.30` 且带不存在的 `feature = "pyo3"`，解析失败 | **已核实不实**（更早一次连依赖解析都没过） |
| `FINAL_STATUS.md` / `STATUS_SUMMARY.md` | 「cargo check 成功 / Python 与核心 Rust 逻辑 verified functional」 | 同上；且 `STATUS_SUMMARY.md` 自己承认 `pnpm tauri:dev` 失败 | **自相矛盾，已核实不实** |

## 2. 「90% 完成 / 核心模块通过基本验证」——已核实不实

- `commands.rs:4` 为 `use ime_post::postprocess;`，而 `crates/ime-post` 只导出
  `process` / `filter_hallucination` / `collapse_repeat` / `remove_fillers` / `normalize` / `final_check`。
- `commands.rs:25` 调用 `inject::send_text(&final_text)`，而 `inject.rs` 的 API 是 `inject_ex(...)`。
- `main.rs:27,28,48` 使用 `State<'_, ...>`，文件内无 `use tauri::State` 导入。
- 结论：代码层**未编译通过、主链路未接通**。正确口径不是「90% 完成」，而是
  「草案已写出，构建与符号均未打通」（审计时点 2026-12-09；代码随后由其他 agent 并行修改，需重新 `cargo check -p xifeng` 复核）。

## 3. 「所有接口字节级等价 / 向后兼容」——已核实不实

- 审计时点 `core/xifeng/pipeline.py` 从 476 行删到 133 行，`core/xifeng/ipc.py` 仍在（未删除）；
  新接口 `transcribe_audio` / `correct_text` / `status_json` 没有 parity 或等价测试输出。
- 行数剧变 + IPC 仍在，与「所有接口保持字节级等价」的声明矛盾。
- 本轮复核时工作区 `pipeline.py` 已被并行 agent 改为 355 行、`ipc.py` 350 行——
  文件仍在变动，更说明「已等价」没有证据。
- 出处：多份报告的接口兼容性段落（如 `FINAL_REPORT.md` §3.3、`SESSION_NOTES.md` §接口兼容性声明）。

## 4. 其他无证据断言（标「未验证」，非「已核实不实」）

- Python 模块 import 全部成功：`verify_modules.py` / `test_imports.py` 脚本存在，但工作区无原始
  stdout 存档，且脚本用 `sys.path.insert` + 系统 Python（非 `uv run`）；报告数字本身互相矛盾
  （「5 大模块 17 函数」vs「7 个函数」）。
- 热键即时响应、组合键即时中断、ASR 出字、注入、模型定位、安装包、自启迁移：无任何 e2e /
  构建产物留档。
- 端到端 P95 < 500ms：无 `bench.py` 输出；「预计提升 15–20%」是预期不是实测；
  唯一有效基线仍是 582ms（2026-10-29），硬指标 ≤1500ms。

## 5. 已明确的决策变更（不是不实，是文档待同步）

- **150ms 组合键观察窗由用户本人主动删除**，属设计变更，不是违规；不要建议恢复。
  `AGENTS.md` / `llms.txt` / `05-gotchas.md` 的 G40 文本尚未同步，由主会话安排更新
  （本 agent 对这些文件无写权限）。
