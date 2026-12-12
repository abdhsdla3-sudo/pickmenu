# 기존 VM 모델 학습 및 Ollama 설정

이 폴더는 기존 GPU 학습본에서 가져온 소스와 설정이다. Cloudflare 운영은 [Workers AI 설정](../../cloudflare/wrangler.jsonc)을 사용한다.

| 파일 | 용도 |
| --- | --- |
| `train_lora.py`, `merge_lora.py` | Qwen3-8B의 4비트 QLoRA 학습 및 어댑터 병합 |
| `PickMenu.Modelfile` | 기본 Qwen3-8B Ollama 모델의 프롬프트·생성 설정 |
| `PickMenu-ft*.Modelfile` | 1차 및 2차 파인튜닝 모델 설정. 데모 비교에는 `PickMenu-ft2-q4.Modelfile` 사용 |
| `data-prep/` | v1·v2 학습 데이터 생성 코드, 대표 메뉴 분류 목록 및 v2 지시문·출력 스키마 |

학습과 병합을 재현하려면 NVIDIA CUDA 환경에 PyTorch, Transformers, PEFT, bitsandbytes를 설치하고 `base/`에 Hugging Face의 `Qwen/Qwen3-8B` 모델을 준비한다. `PICKMENU_FT_DATA`는 승인된 `train.jsonl`과 `valid.jsonl` 폴더를 가리킨다. 생성기가 참조하는 팀 검수 CSV와 별도 시험셋은 접근 권한이 필요하다. 이 복사본의 모델 경로는 상대 경로로 바꿨다. 가중치와 전체 학습 데이터는 별도로 관리한다.

```bat
cd pickmenu\training
set "PICKMENU_FT_DATA=%CD%\data"
set "PICKMENU_FT_OUT=out_v2"
set "PICKMENU_FT_MERGED=merged_v2"
python -X utf8 train_lora.py
python -X utf8 merge_lora.py
```

기존 Q4 설정은 `out_v2/pickmenu-ft2-Q4_K_M.gguf`가 준비된 환경에서 `ollama create pickmenu-llm:8b-ft2-q4 -f PickMenu-ft2-q4.Modelfile`로 등록한다. Windows 검수용 메뉴 샘플을 실행할 때는 모델·학습 환경이 필요 없다.
