"""픽메뉴 이야기 추천 '대화 → 조건 JSON' QLoRA 학습.

데이터: 픽메뉴_통합자료_20261115/11_파인튜닝_학습데이터_20261121/{train,valid}.jsonl
베이스: Qwen/Qwen3-8B (Hugging Face 원본, base/ 폴더)
출력: out/adapter (LoRA safetensors), out/log.json

프롬프트는 서버가 Ollama(pickmenu-llm:8b, think:false)로 부를 때 실제로 만들어지는 글자와 똑같이 만든다.
Ollama의 Qwen3 템플릿은 think:false이면 마지막 사용자 말 끝에 ' /no_think'를 붙이고,
assistant 앞에 빈 <think> 블록을 넣는다. 손실은 assistant 답(JSON + <|im_end|>)에만 건다.
"""
import json
import math
import os
import sys
import time
from pathlib import Path

import torch
from peft import LoraConfig, get_peft_model, prepare_model_for_kbit_training
from transformers import (
    AutoModelForCausalLM,
    AutoTokenizer,
    BitsAndBytesConfig,
    get_cosine_schedule_with_warmup,
)

HERE = Path(__file__).parent
BASE = HERE / "base"

# v2 학습(2026-11-22): PICKMENU_FT_DATA=...\12_파인튜닝_학습데이터_v2_20261122, PICKMENU_FT_OUT=out_v2
DATA = Path(os.environ.get("PICKMENU_FT_DATA", str(HERE / "data")))
OUT = HERE / os.environ.get("PICKMENU_FT_OUT", "out")
OUT.mkdir(exist_ok=True)
EPOCHS, LR, BATCH, ACCUM = 2, 2e-4, 1, 16


def prompt(system: str, user: str) -> str:
    return (f"<|im_start|>system\n\n{system}<|im_end|>\n"
            f"<|im_start|>user\n{user} /no_think<|im_end|>\n"
            "<|im_start|>assistant\n<think>\n\n</think>\n\n")


def load(name, tok):
    rows = []
    for line in open(DATA / f"{name}.jsonl", encoding="utf-8"):
        system, user, answer = (m["content"] for m in json.loads(line)["messages"])
        p = tok(prompt(system, user), add_special_tokens=False)["input_ids"]
        a = tok(answer + "<|im_end|>", add_special_tokens=False)["input_ids"]
        rows.append((p + a, [-100] * len(p) + a))
    return rows


def batches(rows, size, pad, shuffle):
    order = torch.randperm(len(rows)).tolist() if shuffle else list(range(len(rows)))
    for i in range(0, len(order), size):
        part = [rows[j] for j in order[i:i + size]]
        n = max(len(x) for x, _ in part)
        ids = torch.full((len(part), n), pad)
        labels = torch.full((len(part), n), -100)
        mask = torch.zeros((len(part), n), dtype=torch.long)
        for k, (x, y) in enumerate(part):
            ids[k, :len(x)], labels[k, :len(y)], mask[k, :len(x)] = torch.tensor(x), torch.tensor(y), 1
        yield ids.cuda(), labels.cuda(), mask.cuda()


def answer_loss(model, ids, labels, mask):
    """손실은 끝에 붙은 정답(JSON + <|im_end|>)에만 걸린다. 그래서 정답 길이만큼의 어휘 점수(logits)만 만든다.
    지시문 전체(약 700토큰 × 어휘 15만 개)의 점수를 만들던 것보다 GPU 메모리와 시간이 크게 준다.
    한 번에 한 문장(묶음 1, 패딩 없음)일 때만 쓴다."""
    n = int((labels[0] != -100).sum())
    logits = model(input_ids=ids, attention_mask=mask, logits_to_keep=n + 1).logits[:, :-1, :]
    return torch.nn.functional.cross_entropy(logits.float().reshape(-1, logits.size(-1)), ids[:, -n:].reshape(-1))


def evaluate(model, rows, pad):
    model.eval()
    total, count = 0.0, 0
    with torch.no_grad():
        # 한 번에 1개씩: v2 지시문이 길어 4개씩 하면 12GB GPU를 넘어 공유 메모리로 넘친다(아주 느려짐).
        for ids, labels, mask in batches(rows, 1, pad, False):
            loss = answer_loss(model, ids, labels, mask)
            total += loss.item() * len(ids)
            count += len(ids)
    model.train()
    return total / count


def main():
    torch.manual_seed(20261121)
    tok = AutoTokenizer.from_pretrained(BASE)
    pad = tok.pad_token_id if tok.pad_token_id is not None else tok.convert_tokens_to_ids("<|endoftext|>")
    train, valid = load("train", tok), load("valid", tok)
    print(f"train {len(train)} valid {len(valid)} max tokens {max(len(x) for x, _ in train + valid)}", flush=True)
    model = AutoModelForCausalLM.from_pretrained(
        BASE, device_map={"": 0}, dtype=torch.bfloat16,
        quantization_config=BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type="nf4",
                                               bnb_4bit_use_double_quant=True, bnb_4bit_compute_dtype=torch.bfloat16))
    model = prepare_model_for_kbit_training(model, use_gradient_checkpointing=True)
    model = get_peft_model(model, LoraConfig(
        r=16, lora_alpha=32, lora_dropout=0.05, task_type="CAUSAL_LM",
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"]))
    model.print_trainable_parameters()
    params = [p for p in model.parameters() if p.requires_grad]
    opt = torch.optim.AdamW(params, lr=LR, weight_decay=0.0)
    steps = EPOCHS * math.ceil(len(train) / (BATCH * ACCUM))
    sched = get_cosine_schedule_with_warmup(opt, max(1, steps // 20), steps)
    log = {"settings": {"epochs": EPOCHS, "lr": LR, "batch": BATCH, "accum": ACCUM, "r": 16, "alpha": 32},
           "valid_before": evaluate(model, valid, pad), "steps": []}
    print(f"valid loss before {log['valid_before']:.4f}", flush=True)
    step, start = 0, time.time()
    model.train()
    for epoch in range(EPOCHS):
        running = 0.0
        for i, (ids, labels, mask) in enumerate(batches(train, BATCH, pad, True)):
            loss = answer_loss(model, ids, labels, mask) / ACCUM
            loss.backward()
            running += loss.item()
            if (i + 1) % ACCUM == 0 or (i + 1) * BATCH >= len(train):
                torch.nn.utils.clip_grad_norm_(params, 1.0)
                opt.step(), sched.step(), opt.zero_grad(set_to_none=True)
                step += 1
                log["steps"].append({"step": step, "loss": round(running, 4)})
                if step % 10 == 0:
                    print(f"epoch {epoch + 1} step {step}/{steps} loss {running:.4f} "
                          f"{(time.time() - start) / 60:.1f}min mem {torch.cuda.max_memory_allocated() / 2**30:.1f}GB",
                          flush=True)
                running = 0.0
        log[f"valid_epoch{epoch + 1}"] = evaluate(model, valid, pad)
        print(f"epoch {epoch + 1} valid loss {log[f'valid_epoch{epoch + 1}']:.4f}", flush=True)
    model.save_pretrained(OUT / "adapter")
    log["minutes"] = round((time.time() - start) / 60, 1)
    json.dump(log, open(OUT / "log.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("saved", OUT / "adapter", flush=True)


if __name__ == "__main__":
    sys.exit(main())
