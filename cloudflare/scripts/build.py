"""Worker 번들 준비: 기존 pickmenu 모듈과 화면(web/)을 cloudflare/ 아래로 복사한다.

원본은 계속 pickmenu/ 하나다(복사본은 .gitignore). 복사하는 파일만 Worker에 올라간다:
원본 리뷰·DB·키·평가 자료·테스트는 올라가지 않는다.

  python -X utf8 scripts/build.py                 # 복사
  python -X utf8 scripts/build.py --check-vendor  # 배포 전: python_modules(Pyodide 패키지)도 확인
"""

import argparse
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]          # cloudflare/
REPO = ROOT.parent
SOURCE = REPO / "pickmenu"
SRC = ROOT / "src"
PUBLIC = ROOT / "public"
MODULES = ("recommend.py", "llm.py", "menu_reco.py", "menu_stores.py", "admin.py", "auth.py",
           "account_crypto.py", "raw.py", "naver_maps.py", "server.py", "story_groups.json", "review_period.txt")
# 화면: index/admin과 정적 파일 전부(원본 그대로). 서버 전용 파일은 없다.
WEB_EXCLUDE = {".DS_Store"}


def copy_modules() -> list[str]:
    copied = []
    for name in MODULES:
        shutil.copy2(SOURCE / name, SRC / name)
        copied.append(name)
    shutil.copy2(REPO / "VERSION", SRC / "VERSION")
    return copied


def copy_web() -> int:
    if PUBLIC.exists():
        shutil.rmtree(PUBLIC)
    shutil.copytree(SOURCE / "web", PUBLIC, ignore=shutil.ignore_patterns(*WEB_EXCLUDE))
    # 정적 자산 경로 규칙: /index.html → /, /admin.html → /admin
    shutil.copy2(ROOT / "static" / "_headers", PUBLIC / "_headers")
    return sum(1 for path in PUBLIC.rglob("*") if path.is_file())


def check_vendor() -> None:
    vendor = ROOT / "python_modules" / "cryptography"
    if not vendor.exists():
        sys.exit("python_modules/cryptography가 없어요. Linux(VM·WSL·CI)에서 scripts/vendor.sh를 먼저 실행하세요.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-vendor", action="store_true")
    args = parser.parse_args()
    modules = copy_modules()
    files = copy_web()
    if args.check_vendor:
        check_vendor()
    print(f"모듈 {len(modules)}개, 화면 파일 {files}개 준비 완료 ({ROOT})")


if __name__ == "__main__":
    main()
