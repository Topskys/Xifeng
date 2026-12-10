# 纠错功能已在 0.4.0 移除：本文件为历史归档，保留原文；文中 correction 相关代码不再代表现行能力。
import sys
sys.path.insert(0, r'D:\project\workspace\Xifeng\core')

# Test each module individually
print("Testing xifeng.vad...")
from xifeng.vad import segment as vad_segment, SileroVad, load_vad, VadConfig
print("  vad module: OK")

print("Testing xifeng.asr...")
from xifeng.asr import load as asr_load, transcribe, warmup, config, backend
print("  asr module: OK")

print("Testing xifeng.correction...")
from xifeng.correction import load as correction_load, correct, available, last_error, warmup
print("  correction module: OK")

print("Testing xifeng.bridge...")
from xifeng.bridge import wrap_pcm_i16, as_contiguous_f32
print("  bridge module: OK")

print("Testing xifeng.postprocess...")
from xifeng.postprocess import process, stats, filter_hallucination, collapse_repeat, normalize, final_check
print("  postprocess module: OK")

print("\nAll direct submodule imports successful!")