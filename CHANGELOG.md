## Unreleased（v2 设计已裁决，代码待实施）

> 仅记录设计裁决，不代表已实现；落地清单见 `docs/00-process/single-process-redesign.md` §12。

* **arch:** 删除顶层 `crates/` 与 parity；文本/VAD 只有 `runtime/xifeng/` 单实现；不再构建 `xifeng_rs.pyd`
* **arch:** `core/` → `runtime/`；安装目录改 `python/ native/ runtime/ resources/` 四层；根目录 `python311.dll` 硬链接
* **pipeline:** ASR 前后新增 PRE/POST Hook 中间件；`postprocess` 为不可禁用终 Hook；术语/替换为确定性规则，不放开 LLM 自由改写
* **hotkey:** 其他/组合键改为「结束收音并提交处理」，`Esc` 仍为唯一取消（覆盖旧"作废"语义）
* **vad:** VAD 可配置开关，关闭时仍保留静音硬门；流式 200ms 切段 + 段去重

## [0.4.0](https://github.com/Topskys/Xifeng/compare/v0.3.0...v0.4.0) (2026-12-10)

> 打包与安装已在本机验收（0.4.0 静默重装、单进程启动、`py_call` 通）；P95 基准环境不可信，不宣称性能提升。

### Features

* **correction:** 移除 LLM 纠错/改写功能，句级识别直接经 `ime-post` 后处理注入；配置页/关于页不再提供纠错开关，旧 `model_correct` / `correction_prompt` / `correction_history_limit` 仅作兼容保留、不再生效
* **arch:** 双进程 → 单进程 PyO3 嵌入：Rust 宿主内嵌 CPython 3.11，`PythonEngine` 在 setup 阶段初始化并直接调用 `xifeng.pipeline`
* **arch:** 运行时无 stdio NDJSON IPC、无 `Xifeng-Core.exe` sidecar；音频经 cpal → SPSC 环形缓冲 → `numpy.frombuffer` 只读视图零拷贝直传，`transcribe_audio` 接受 ndarray（不再 `.tobytes()`）
* **hotkey:** 组合键改为即时中断的实时状态机；150ms 观察窗由用户主动删除（设计变更，非违规）
* **contract:** `xifeng.pipeline` 顶层函数成为主契约；`ipc.py` / `asr_runtime.py` / CLI `--ipc` 与 pytest 保留为兼容路径（422 passed）
* **stream:** 流式参数保持不变（喂送 `FEED_INTERVAL_MS=100ms` / 评估 `STREAM_EVAL_EVERY_FRAMES=200ms`），CER 代价见 G47
* **pack:** 目标交付为单一可执行文件，安装目录名统一用 `Xifeng`（「溪风」仅界面显示）

### Bug Fixes

* **docs:** 全量同步单进程架构口径，旧双进程/NDJSON 描述标注为历史或兼容层

## [0.3.0](https://github.com/Topskys/Xifeng/compare/v0.2.0...v0.3.0) (2026-11-25)

### Features

* **asr:** ITN 可配置并默认开启 ([2c03f62](https://github.com/Topskys/Xifeng/commit/2c03f620778844f70b30175a4f3c960a7c4a771f))
* **config:** 模型列表与当前选择持久化到 config.json ([e400755](https://github.com/Topskys/Xifeng/commit/e400755ce2ccf396f8977b3d97ab6d718a67ab4b))
* **correction:** 纠错历史+提示词+store_text+设置热更 ([8c7d80d](https://github.com/Topskys/Xifeng/commit/8c7d80db96a332a69965999ab24c38e67ed4fb0c))
* **correction:** pipeline 接入纠错历史提供者 ([9586a82](https://github.com/Topskys/Xifeng/commit/9586a826e8e02ed3d8544bf7894b73dab04e1dad))
* **mic:** 常驻麦克风改为可配置选项（默认关）+ 设置热更补齐 ([a2c5aee](https://github.com/Topskys/Xifeng/commit/a2c5aeee93216b18155bf22783a5237ea9fe84d2))
* **model:** 模型下载 IPC+前端UI+测试 ([f664b5c](https://github.com/Topskys/Xifeng/commit/f664b5cfa877a4d9770553cd207f713bcae40964))
* **stream:** 壳侧流式分段注入与事件推送 ([5b32ce1](https://github.com/Topskys/Xifeng/commit/5b32ce1f8eafd20435fa5cb02951e6f199759de2))
* **stream:** 前端流式页与事件监听 ([e170df8](https://github.com/Topskys/Xifeng/commit/e170df8f177093a07532371141829c8c5ff3051c))
* **ui:** 流式开关配置+品牌溪风+voice.rs pub+gitignore ([0c405af](https://github.com/Topskys/Xifeng/commit/0c405af13999818717db8dd1fa1dde0f0e8f289c))

### Bug Fixes

* **asr:** 容器字节当 PCM 喂会静默出垃圾，现在显式拒绝 ([af00a09](https://github.com/Topskys/Xifeng/commit/af00a09c4c991462b40d95050140043e43d577ef))
* correction guard echo-fold 3-char stutter ([91f4983](https://github.com/Topskys/Xifeng/commit/91f498356b935f4631cab12120943565780338d4))
* **install:** 安装目录名改回 Xifeng ([cb31369](https://github.com/Topskys/Xifeng/commit/cb3136967f0fc344a424f7bd727293a304784948))
* **lint:** 修复 12 个 oxlint error（rules-of-hooks 等） ([05dd7b6](https://github.com/Topskys/Xifeng/commit/05dd7b69da959cf75764bf7ec7d2c196b6715033))
* **ui:** 模型按钮按就绪状态禁用 ([b69471f](https://github.com/Topskys/Xifeng/commit/b69471f14f4bb85b2a4edb28be3233ce57e18f33))

## [0.2.0](https://github.com/Topskys/Xifeng/compare/v0.1.0...v0.2.0) (2026-11-18)

### Features

* **pack:** 默认装到 D:\Program Files (x86)\xifeng ([5196327](https://github.com/Topskys/Xifeng/commit/5196327ead382d6a5f1d570b71e4d5c0339ec140))
* **v0.2.0:** 配置外置 JSON + 识别语言切换 + 窗口 1280x820 ([466864d](https://github.com/Topskys/Xifeng/commit/466864dc7193e7304dc32b2f04a2b353c6e1e4e2))

## [0.1.0](https://github.com/Topskys/Xifeng/compare/d592464af368ca0baddfb9a054ef0c35cbb771cc...v0.1.0) (2026-11-17)

### Features

* **api:** 前端加传输层，Tauri 走 IPC 其余走 fetch ([b07a036](https://github.com/Topskys/Xifeng/commit/b07a0367cdab5753c8350342e8d8c34c742dad57))
* **bench:** 加测量环境自检，按档位选预算并标注可信度 ([1910c3e](https://github.com/Topskys/Xifeng/commit/1910c3e2334bf922756b26845b37d23a9f40af74))
* **ipc:** 加 stdio NDJSON 服务供 Tauri 壳拉起 ([54f0fc5](https://github.com/Topskys/Xifeng/commit/54f0fc5af086b5a889d300e687bfd19caac2fdfa))
* **ipc:** D16 P1a——Python 运行时方法 asr_begin/feed/end/cancel ([afc3e2b](https://github.com/Topskys/Xifeng/commit/afc3e2bcf6b32e86b435d182b59db39d796c13d4))
* **p2:** 纠错与统计记账接入壳链路（correct + session_record） ([a1a1848](https://github.com/Topskys/Xifeng/commit/a1a1848a0d45baf17009fa004425f3571cb819ee))
* **p2:** G7 提权反馈链 + 老自启迁移 + voice_test e2e 门控 ([db8b838](https://github.com/Topskys/Xifeng/commit/db8b83809aadcac6dd79f14d47ea264cee01274b))
* **p2:** settings 热更 + 喂送 40ms 节流 + asr_feed 往返成本单测 ([583be9f](https://github.com/Topskys/Xifeng/commit/583be9f96c21500d1d15eb4b807b24e5f6fcd8db))
* **packaging:** 安装器默认不带模型 + NSIS 装不上真根因（G38） ([2632a1f](https://github.com/Topskys/Xifeng/commit/2632a1fd750a09d03a941a69022d7ef9ad1ebe71))
* **paths:** 模型统一根 %LOCALAPPDATA%\VoiceIME\models（D15） ([6eec029](https://github.com/Topskys/Xifeng/commit/6eec02943e7fe342d72c6058953e85ecc49ca7a7))
* **post:** 后处理接入 Rust PyO3 扩展（D13） ([d592464](https://github.com/Topskys/Xifeng/commit/d592464af368ca0baddfb9a054ef0c35cbb771cc))
* **shell:** D16-P1 触发链迁入 Tauri 壳（P1b 热键/采集 + P1c 注入 + P1d 托盘/浮窗/自启） ([97ead82](https://github.com/Topskys/Xifeng/commit/97ead823dce5fb81b585e685eb57caa804ac7191))
* **tauri:** 补 capabilities 启用 IPC，加截图与 CDP 验证工具 ([d40c0f5](https://github.com/Topskys/Xifeng/commit/d40c0f5ef6ddaa40bc1bc43fd0a0da5b683fe3d6))
* **tauri:** 搭 Tauri 壳骨架 + 冻结 IPC 契约（D14） ([1df31fb](https://github.com/Topskys/Xifeng/commit/1df31fba7eca0540ff8303e33a2c1e922822d352))
* **tauri:** Python 核心打包成 sidecar 内嵌安装包 ([0de576b](https://github.com/Topskys/Xifeng/commit/0de576b10332d2e45675dbbfc3da1858d9bbdae9))
* **tauri:** Tauri 壳跑通，窗口+Python 子进程实测可用 ([3b73258](https://github.com/Topskys/Xifeng/commit/3b73258eb57e77f64225edab5245727a4dd36d39))
* **ui:** 品牌块并入顶条左段（zcode 同款布局） ([dd66db8](https://github.com/Topskys/Xifeng/commit/dd66db8c3f7f6e9cc1a58f21f0580e06f1461b80))
* **ui:** 无边框窗口 + 自定义标题栏，出 NSIS 安装包 ([a74ab5b](https://github.com/Topskys/Xifeng/commit/a74ab5b7c112cba8c7ec2548ed8b76b18391dba3))
* **ui:** zcode式全宽顶栏 + 统一圆角应用图标 + ready 超时放宽 ([05c91da](https://github.com/Topskys/Xifeng/commit/05c91dab6f84e85a1cdc971aa17723fc1d9a14d2))
* **update:** 版本号按语义比较并提示无 Release ([6ad57b9](https://github.com/Topskys/Xifeng/commit/6ad57b9e0cd105c50bcbb18b0e8b56059791d802))
* **vad:** VAD 算法搬进 Rust，release 下切分快 6.8 倍 ([05b938d](https://github.com/Topskys/Xifeng/commit/05b938d0a9258d6a82570388f665568156ab4953))
* **voice:** 触发改为单击（按住即录），浮窗随按下零等待弹出（D17） ([ecee588](https://github.com/Topskys/Xifeng/commit/ecee588b9375dedc647b079da5d6aa2b35709839))
* **voice:** 浮窗与开流并行，冷态也不再等 WASAPI 建流（G42/D20） ([9533edc](https://github.com/Topskys/Xifeng/commit/9533edc399bc696a0dc218222d7b573201164ede))
* **voice:** 热键左右互斥 + 组合键不触发（150ms 观察窗，G40） ([4c73088](https://github.com/Topskys/Xifeng/commit/4c73088971340c8a4c66a008913b2a7b5f0c3eaa))

### Bug Fixes

* **capabilities:** 浮窗加入 ACL 授权，修复电平事件被静默拒绝 ([5b83dda](https://github.com/Topskys/Xifeng/commit/5b83ddad9cd31448081c9546cf5b126f96747f0f))
* **pack:** 安装目录避让用户数据目录 ([c261f3b](https://github.com/Topskys/Xifeng/commit/c261f3bb18fa2326421a8b7c6c91e4ac202c4292))
* **packaging:** build_core 移植 G33 CRT 覆写，修复冻结态 LLM 加载崩溃 ([0f158ad](https://github.com/Topskys/Xifeng/commit/0f158ad716baf8d323e3b99d808d7dc9b0ed5ca9))
* **tauri:** 安装/便携态找不到 sidecar——python_exe/core_dir 补 onedir 候选 ([e590957](https://github.com/Topskys/Xifeng/commit/e59095758ee6598b68cd08e6921fe78559754e71))
* **tauri:** 壳拉起语音服务进程——安装版恢复热键/托盘/浮窗（D16 过渡止血） ([7946cf3](https://github.com/Topskys/Xifeng/commit/7946cf308269997e006cdaf756ad0a1c807ece76))
* **ui:** 「VAD 免按键」改名为「录音段切分」，消除误导 ([4f26ae2](https://github.com/Topskys/Xifeng/commit/4f26ae2f030d46ab6be2a05ea7d9c3a62ad3fdce))
* **ui:** 侧栏品牌块贴顶 + favicon 落盘路径修正 ([307a6c3](https://github.com/Topskys/Xifeng/commit/307a6c311253cdd5334546d837b19cef59333060))
* **vad:** 首段/末段额外留白 300ms，修复 Silero 起音延迟吃掉首字（G39） ([a95a028](https://github.com/Topskys/Xifeng/commit/a95a02806e5df74a0b54c11eb1c4c8cc49eb343f))
* **voice:** 浮窗电平改 10ms 子窗取峰值，还原旧版动幅 ([aae6dc3](https://github.com/Topskys/Xifeng/commit/aae6dc3c4d829ea1557cd186f63e007bf34fb069))
* **voice:** tap1 预开流 + 流活了才弹浮窗，修复句首被割 ([6e372af](https://github.com/Topskys/Xifeng/commit/6e372af63ff109aa2bfd3b5f35cfa1e1402a3cfb))
