# 纠错功能已在 0.4.0 移除：本文件为历史归档，保留原文；文中 correction 相关代码不再代表现行能力。
import sys
sys.path.insert(0, r'D:\project\workspace\Xifeng\core')

print("=" * 60)
print("Xifeng 单进程架构改造 - Python 模块验证")
print("=" * 60)

# 测试所有核心模块
tests = [
    ("xifeng.vad", "vad module"),
    ("xifeng.asr", "asr module"),
    ("xifeng.correction", "correction module"),
    ("xifeng.bridge", "bridge module"),
    ("xifeng.postprocess", "postprocess module"),
]

for module_name, desc in tests:
    try:
        exec(f"import sys; sys.path.insert(0, r'D:\\project\\workspace\\Xifeng\\core'); from {module_name} import *")
        print(f"  OK {desc}: 导入成功")
    except Exception as e:
        print(f"  FAIL {desc}: 导入失败 - {e}")

# 测试 pipeline 函数
try:
    from xifeng.pipeline import initialize, transcribe_audio, correct_text, status_json, get_settings_json, session_record, shutdown
    print(f"  OK pipeline functions: 导入成功 ({len(['initialize', 'transcribe_audio', 'correct_text', 'status_json', 'get_settings_json', 'session_record', 'shutdown'])}个函数)")
except Exception as e:
    print(f"  FAIL pipeline functions: 导入失败 - {e}")

# 测试直接子模块导入
print("\n直接子模块导入测试:")
direct_tests = [
    ("from xifeng.vad import SileroVad, segment, load_vad, VadConfig", "SileroVad + segment + load_vad + VadConfig"),
    ("from xifeng.asr import load as asr_load, transcribe, warmup, config, backend", "asr functions"),
    ("from xifeng.correction import load as correction_load, correct, available, last_error, warmup", "correction functions"),
    ("from xifeng.bridge import wrap_pcm_i16, as_contiguous_f32", "bridge functions"),
    ("from xifeng.postprocess import process, stats, filter_hallucination, collapse_repeat, normalize, final_check", "postprocess functions"),
]

for code, desc in direct_tests:
    try:
        exec(f"import sys; sys.path.insert(0, r'D:\\project\\workspace\\Xifeng\\core'); {code}")
        print(f"  OK {desc}: 成功")
    except Exception as e:
        print(f"  FAIL {desc}: 失败 - {e}")

print("\n" + "=" * 60)
print("验证完成")
print("=" * 60)