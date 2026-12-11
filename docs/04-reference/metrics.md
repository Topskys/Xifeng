# Trace 与统计口径

本文件定义一次输入的可观测数据。**字段名即契约**：Python 核、Rust 侧序列化、GUI 统计页三者必须一致。

## 一次输入 = 一条 Trace

```json
{"id":12,"ts":"2026-10-28T22:31:04.512+08:00","mode":"ptt","outcome":"Injected",
 "ms_asr":312,"ms_post":0,"ms_correct":0,"ms_inject":9,"e2e_ms":338,
 "chars":22,"speech_ms":3120,"truncated":false,"dropped_segments":0,
 "injection_strategy":"unicode","error":""}
```

## 字段

| 字段 | 类型 | 含义 | 约束 |
|---|---|---|---|
| `id` | int | 进程内自增序号 | 重启后从 1 开始，不作主键 |
| `ts` | string | 记录结束时刻（本地时区，毫秒精度） | ISO 8601 |
| `mode` | string | `ptt` / `vad` | M0 恒为 `ptt` |
| `outcome` | enum | `Injected` / `Cancelled` / `Dropped` / `Failed` | 见下 |
| `ms_asr` | int | ASR 调用耗时 | 含 Python 边界开销 |
| `ms_vad` | int | Silero VAD 前向耗时（仅 `use_vad=True`；PTT 能量裁剪记在 `ms_trim`） | M1 起 |
| `ms_post` | int | 文本清理（v2：POST_ASR Hook 链；旧 `ime-post`）耗时 | — |
| `ms_correct` | int | `@deprecated` 旧模型纠错耗时 | 0.4.0 纠错移除后恒为 0，仅兼容旧 Trace |
| `ms_inject` | int | 注入耗时 | 含块间 5ms 间隔 |
| `e2e_ms` | int | 热键松开 → 注入完成 | **SLO 依据** |
| `chars` | int | 注入字符数 | **禁止**记录文本本身 |
| `fixes` | int | `@deprecated` 旧纠错采纳的修改处数 | 0.4.0 纠错移除后恒为 0，仅兼容旧 Trace |
| `speech_ms` | int | 输入音频时长 | 用于算 RTF |
| `truncated` | bool | 是否因 60s 上限被截断 | M0 未启用 |
| `dropped_segments` | int | 被 VAD 丢弃的段数 | M0 恒 0 |
| `injection_strategy` | string | `unicode` / `clipboard` / `none` | 记录**实际**用过的策略：`auto` 兜底成功时写 `clipboard`；`none` = dry-run，未真的发键 |
| `error` | string | 失败原因（≤120 字符） | 空串表示无错误 |

> `ms_correct` / `fixes` 是已废弃的兼容字段：0.4.0 起 LLM 纠错移除，二者恒为 0，
> 不再参与统计。SQLite `history` 表从未为该字段单列。

## outcome 语义

| outcome | 何时产生 | 用户感知 |
|---|---|---|
| `Injected` | 文本非空且注入成功 | 出字 |
| `Dropped` | 空结果 / 幻觉 / 全语气词 | 静默（建议轻提示音，M1） |
| `Cancelled` | 录音中按 Esc | 静默 |
| `Failed` | ASR 异常、注入失败、超时 | 提示音 + 可查错误 |

规则：
1. 任何 `Failed` MUST 带非空 `error`
2. `Dropped` MUST NOT 被当作失败统计（会污染失败率）
3. `e2e_ms` 只在 `Injected` 上参与 SLO 统计

## 采样与存储

| 阶段 | 做法 |
|---|---|
| M0（Python 核） | JSONL 逐行追加，默认关闭，`--trace path` 打开 |
| M1（当前） | **SQLite**（`history/settings`）+ 可选 JSONL；默认开，`--no-db` 关 |
| M3 | GUI 读同一个库，保留期可配 |

**隐私**：Trace MUST NOT 含识别文本全文；历史表是用户可见数据（`--no-store-text` 可只存长度），
音频从不落库。详见 `03-core-concepts/storage.md`。

## 识别质量（CER）

延迟达标不代表能用。质量用**字错率**衡量，不靠"听着还行"：

```
CER = 编辑距离(参考文本, 识别文本) / len(参考文本)
```

比对前先归一化：**去标点、去空白、转小写**，只比"字"。归一化的理由 —— 标点是 ASR 的附带产物，用它算错没有意义。

| 指标 | 含义 | 谁算 |
|---|---|---|
| `CER` | 单句字错率 | `core/quality_check.py` |
| 平均 CER | 5 句固定文本的算术平均 | 同上 |
| 完全正确句数 | CER = 0 的句子数 | 同上 |

判据（本项目自定）：

| CER | 判定 | 处理 |
|---|---|---|
| ≤ 5% | 合格 | — |
| 5%–15% | 可接受 | 记录错例，跟踪具体识别问题 |
| > 15% | 有问题 | 先查采集链路（电平/设备/噪声），再查 ASR/配置 |

约束：

1. **必须用真人录音**：TTS 合成音频对 SenseVoice 太友好，CER 接近 0，不能代表真实分布
2. **必须固定句子**：换句子就不可比，句子表在 `quality_check.py` 的 `SENTENCES`
3. **语言 MUST 固定 `zh`**：`auto` 在本机把普通话判成粤语（G22），CER 会从 3% 飙到 25%
4. **ITN 默认开启**（D25，2026-11-21 用户决策）：它把"一百五十"写成"150"并自动补标点；
   中英混排可能明显退化，配置页和 `--no-itn` 可关闭。
   CER 按字符计，"三→3"这种**表面形式**差异也算错，比较识别能力时必须统一开关并逐句区分。
   ⚠ 曾以为"数字改写交给 postprocess 规则"，但 `postprocess.py` / `crates/ime-post`
   里**并没有**中文数字→阿拉伯数字的规则（`normalize` 只做空格/标点/空白规整），
   见 `docs/05-gotchas.md` G45
5. 录音留在 `core/fixtures/quality/`，可事后用 `--wav-dir` 复算同一批次

### 实测（2026-10-29，5 句真人录音，4.6–8.0s）

> 历史批次，默认配置已被 D25 改为 ITN 开启；表内数字不能当作当前准确率。

| 配置 | 平均 CER | 完全正确 | 说明 |
|---|---|---|---|
| auto + ITN（初版） | 24.5% | 0/5 | 句1 被判成粤语（57%），ITN 改写数字 |
| zh + ITN | 15.5% | — | 语言修好，ITN 仍伤混排英文 |
| auto + 无 ITN | 17.4% | — | 语言问题还在 |
| **zh + 无 ITN（历史默认）** | **3.3%** | **3/5** | 合格 |

### 复测（2026-11-21，同一 `fixtures/quality` 批次）

| 配置 | 平均 CER | 完全正确 | 说明 |
|---|---|---|---|
| zh + 无 ITN | 7.4% | 3/5 | 句3 25.0%、句5 11.8% |
| **zh + ITN（当前默认）** | **22.0%** | **0/5** | 句1/2/4 含数字表面形式差异；句3 英文退化到 60.0% |

> ⚠ 这两个批次的 CER 参考文本使用中文数字；ITN 输出阿拉伯数字会按替换计错，
> 所以 22.0% **不是纯识别错误率**。真正需要单独跟踪的是句3 的英文退化；
> 默认开启是 D25 的用户选择，不能把这项指标写成"开启后准确率提升"。

### 纠错效果（已移除）

LLM 纠错/改写功能已于 0.4.0 移除，`--correct` 相关流程与守卫裁决不再适用。质量评估只量句级 ASR + `ime-post` 后处理的结果。

## 统计口径

- 分位数用**最近秩法**：`p95 = 排序后第 ceil(0.95*n) 个`，空集返回 0
- SLO 只看 `outcome=Injected` 的 `e2e_ms`，P95 ≤ 1500ms
- RTF = `ms_asr / speech_ms`；LLM 纠错已移除，不再有"ASR 慢时关纠错"的降级路径（见 `latency-budget.md`）

## 对应实现

| 位置 | 文件 |
|---|---|
| Python 核 Trace | `core/xifeng/trace.py` |
| Python 核质量评估 | `core/quality_check.py` |
| 历史 / 统计 | `core/xifeng/store.py`（`history` 表） |
| 规则层（已下线） | 原 `core/xifeng/glossary.py`；LLM 纠错亦于 0.4.0 移除 |
| Rust | `crates/ime-core/src/trace.rs`（推迟，见 D6） |
