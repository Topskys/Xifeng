//! 嵌入式 Python 推理引擎（单进程 PyO3）。
//!
//! 契约对齐 `core/xifeng/pipeline.py` 的顶层函数：
//!   initialize(model_dir) / transcribe_audio(pcm_np, sample_rate) /
//!   status_json() / get_settings_json() / session_record(record) / shutdown()
//!
//! LLM 纠错已移除（0.4.0）：Python 侧 `correct_text` 降级为恒等 no-op，
//! Rust 侧不再调用；不再加载纠错/改写模型。
//!
//! 音频以 int16 小端 bytes 过边界，Python 侧 `np.frombuffer(..., "<i2")`
//! 得到零拷贝只读视图；不把归一化 float32 传过去（pipeline 内部会
//! `astype(np.int16)`，float32 会被截成 0）。
//!
//! 推理在调用线程（voice 的 feeder / Tauri 的 spawn_blocking）执行，
//! 绝不在音频回调里调用；这里不再嵌套 `allow_threads(with_gil(...))`
//! ——那种写法等于没释放 GIL。

use std::sync::Mutex;

use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};

pub struct PythonEngine {
    ready: Mutex<bool>,
    model_dir: Mutex<String>,
    core_dir: Mutex<String>,
}

impl PythonEngine {
    pub fn new() -> Self {
        Self {
            ready: Mutex::new(false),
            model_dir: Mutex::new(String::new()),
            core_dir: Mutex::new(String::new()),
        }
    }

    pub fn ready(&self) -> bool {
        *self.ready.lock().unwrap()
    }

    /// Tauri setup 钩子调用：把 core 包路径注入 sys.path，加载模型并 warmup。
    pub fn init(&self, core_dir: &str, model_dir: String) -> Result<(), String> {
        let mut ready = self.ready.lock().unwrap();
        if *ready {
            return Ok(());
        }

        // v2：pyo3 已关闭 auto-initialize，必须显式初始化解释器（环境变量已在
        // main.rs::prepare_embedded_python 中设置好）。
        pyo3::prepare_freethreaded_python();
        Python::with_gil(|py| -> PyResult<()> {
            let sys = py.import("sys")?;
            let ver: String = sys.getattr("version")?.extract()?;
            let exe: String = sys.getattr("executable")?.extract()?;
            eprintln!("[engine] 嵌入解释器：{ver} ({exe})");
            // 开发：`core_dir` 就是 uv 项目根；安装版：`core_dir` 是 runtime/，
            // 依赖在同级 `python/Lib/site-packages`。两条都加，重复无害。
            let site_packages = std::path::Path::new(core_dir)
                .parent()
                .unwrap_or_else(|| std::path::Path::new(core_dir))
                .join("python")
                .join("Lib")
                .join("site-packages")
                .to_string_lossy()
                .into_owned();
            sys.getattr("path")?.call_method1("insert", (0, &site_packages))?;
            sys.getattr("path")?.call_method1("insert", (0, core_dir))?;
            let pipeline = py.import("xifeng.pipeline")?;
            pipeline.call_method1("initialize", (&model_dir,))?;
            Ok(())
        })
        .map_err(|e| format!("Python 引擎初始化失败：{e}"))?;

        *self.core_dir.lock().unwrap() = core_dir.to_string();
        *self.model_dir.lock().unwrap() = model_dir;
        *ready = true;
        Ok(())
    }

    /// 热路径：int16 PCM → numpy 只读视图 → VAD + ASR，返回原始文本。
    /// 同步方法：由 feeder 线程直接调用，满足"推理在独立线程"。
    pub fn transcribe(&self, pcm: Vec<i16>, sample_rate: u32) -> Result<String, String> {
        if !self.ready() {
            return Err("Python 引擎未就绪".into());
        }
        if pcm.is_empty() {
            return Ok(String::new());
        }

        // PCM 编码是纯 Rust 工作，在拿 GIL 之前完成——推理线程真正让出 GIL
        // 的范围由 Python C 扩展（numpy / sherpa-onnx）自己释放；PyO3 调用
        // Python 函数期间必须持 GIL，绝不再写 allow_threads(with_gil(...))。
        let bytes = encode_pcm_i16(&pcm);
        Python::with_gil(|py| -> PyResult<String> {
            let view = py.import("numpy")?.call_method1("frombuffer", (PyBytes::new(py, &bytes), "<i2"))?;
            let pipeline = py.import("xifeng.pipeline")?;
            let text: String = pipeline
                .call_method1("transcribe_audio", (view, sample_rate))?
                .extract()?;
            Ok(text)
        })
        .map_err(|e| format!("transcribe_audio 失败：{e}"))
    }

    /// v2：ASR 原文 → POST_ASR Hook 链 → 最终文本。
    /// 壳不再内嵌 ime-post；后处理唯一实现在 runtime/xifeng/hooks.py。
    /// 空结果返回空串（调用方必须不注入）。
    pub fn postprocess_text(&self, raw: &str, settings_json: &str) -> Result<String, String> {
        if !self.ready() {
            return Err("Python 引擎未就绪".into());
        }
        Python::with_gil(|py| -> PyResult<String> {
            let pipeline = py.import("xifeng.pipeline")?;
            pipeline
                .call_method1("postprocess_text", (raw, settings_json))?
                .extract()
        })
        .map_err(|e| format!("postprocess_text 失败：{e}"))
    }

    /// 状态 JSON（失败时显式给出 ready=false，不假装可用）。
    pub fn status_json(&self) -> String {
        self.call_json_string("status_json")
            .unwrap_or_else(|_| "{\"ready\":false}".to_string())
    }

    /// 设置 JSON：来自 Python 侧 config.json 读取层。
    pub fn settings_json(&self) -> Result<serde_json::Value, String> {
        let s = self.call_json_string("get_settings_json")?;
        serde_json::from_str(&s).map_err(|e| format!("设置 JSON 解析失败：{e}"))
    }

    pub fn record_session(&self, record: serde_json::Value) {
        if !self.ready() {
            return;
        }
        let result: PyResult<()> = Python::with_gil(|py| {
            let pipeline = py.import("xifeng.pipeline")?;
            let arg = json_to_py(py, &record)?;
            pipeline.call_method1("session_record", (arg,))?;
            Ok(())
        });
        if let Err(e) = result {
            eprintln!("[engine] session_record 失败：{e}");
        }
    }

    fn call_json_string(&self, method: &str) -> Result<String, String> {
        Python::with_gil(|py| -> PyResult<String> {
            let pipeline = py.import("xifeng.pipeline")?;
            pipeline.call_method0(method)?.extract()
        })
        .map_err(|e| format!("{method} 失败：{e}"))
    }

    pub fn shutdown(&self) {
        let mut ready = self.ready.lock().unwrap();
        if !*ready {
            return;
        }
        let result: PyResult<()> = Python::with_gil(|py| {
            let pipeline = py.import("xifeng.pipeline")?;
            pipeline.call_method0("shutdown")?;
            Ok(())
        });
        if let Err(e) = result {
            eprintln!("[engine] shutdown 失败：{e}");
        }
        *ready = false;
        self.model_dir.lock().unwrap().clear();
        self.core_dir.lock().unwrap().clear();
    }
}

fn encode_pcm_i16(pcm: &[i16]) -> Vec<u8> {
    let mut bytes = Vec::with_capacity(pcm.len() * 2);
    for s in pcm {
        bytes.extend_from_slice(&s.to_le_bytes());
    }
    bytes
}

/// serde_json::Value → Python 对象（供 py_call / session_record 复用）。
pub fn json_to_py<'py>(py: Python<'py>, v: &serde_json::Value) -> PyResult<Bound<'py, PyAny>> {
    match v {
        serde_json::Value::Null => Ok(py.None().into_bound(py)),
        serde_json::Value::Bool(b) => Ok((*b).into_pyobject(py)?.to_owned().into_any()),
        serde_json::Value::Number(n) => {
            if let Some(i) = n.as_i64() {
                Ok(i.into_pyobject(py)?.into_any())
            } else if let Some(u) = n.as_u64() {
                Ok(u.into_pyobject(py)?.into_any())
            } else {
                Ok(n.as_f64().unwrap_or(0.0).into_pyobject(py)?.into_any())
            }
        }
        serde_json::Value::String(s) => Ok(s.as_str().into_pyobject(py)?.into_any()),
        serde_json::Value::Array(arr) => {
            let list = PyList::empty(py);
            for item in arr {
                list.append(json_to_py(py, item)?)?;
            }
            Ok(list.into_any())
        }
        serde_json::Value::Object(obj) => {
            let dict = PyDict::new(py);
            for (k, val) in obj {
                dict.set_item(k, json_to_py(py, val)?)?;
            }
            Ok(dict.into_any())
        }
    }
}

/// Python 返回值 → serde_json::Value：走 json.dumps，兼容 str/dict/None。
pub fn py_to_json(py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<serde_json::Value> {
    let dumps = py.import("json")?.getattr("dumps")?;
    let s: String = dumps.call1((obj,))?.extract()?;
    Ok(serde_json::from_str(&s).unwrap_or(serde_json::Value::Null))
}
