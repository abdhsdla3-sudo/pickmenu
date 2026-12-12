"""LoRA를 Qwen3-8B 원본(bf16)에 합쳐 merged/에 저장한다. Ollama 0.40은 LoRA 어댑터를 따로 붙일 수 없어서
합친 모델을 `ollama create -q q4_K_M`으로 4비트로 만들어 올린다. CPU 메모리로 한다(약 16GB)."""

import os
from pathlib import Path

import torch
from peft import PeftModel
from transformers import AutoModelForCausalLM, AutoTokenizer

HERE = Path(__file__).parent
# v2(2026-11-22): PICKMENU_FT_OUT=out_v2 PICKMENU_FT_MERGED=merged_v2
ADAPTER = HERE / os.environ.get("PICKMENU_FT_OUT", "out") / "adapter"
MERGED = HERE / os.environ.get("PICKMENU_FT_MERGED", "merged")
model = AutoModelForCausalLM.from_pretrained(HERE / "base", dtype=torch.bfloat16, device_map={"": "cpu"},
                                             low_cpu_mem_usage=True)
model = PeftModel.from_pretrained(model, ADAPTER).merge_and_unload()
model.save_pretrained(MERGED, safe_serialization=True, max_shard_size="5GB")
AutoTokenizer.from_pretrained(HERE / "base").save_pretrained(MERGED)
print("merged", MERGED)
