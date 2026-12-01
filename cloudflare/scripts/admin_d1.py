"""D1 관리자 권한 부여·회수·목록(기존 VM의 `pickmenu admin grant`와 같은 역할).

아이디는 D1에 HMAC 값으로만 저장되므로 회원 키(PICKMENU_ACCOUNT_KEYS와 같은 JSON)가 필요하다.
키는 저장소 밖 파일에서 읽고 화면·로그에 출력하지 않는다.

  set PICKMENU_ACCOUNT_KEYS_FILE=%USERPROFILE%\\pickmenu-secrets\\account-keys.json
  python -X utf8 scripts/admin_d1.py grant 아이디 --env staging
  python -X utf8 scripts/admin_d1.py revoke 아이디 --env production
  python -X utf8 scripts/admin_d1.py list --local
"""

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent / "pickmenu"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from verify_d1 import query

OWNER = re.compile(r"u1:[0-9a-f]{64}")


def owner_of(username: str) -> str:
    keys_file = os.environ.get("PICKMENU_ACCOUNT_KEYS_FILE", "")
    if not os.environ.get("PICKMENU_ACCOUNT_KEYS"):
        if not keys_file:
            sys.exit("PICKMENU_ACCOUNT_KEYS_FILE(회원 키 JSON 파일 경로)를 설정해 주세요.")
        os.environ["PICKMENU_ACCOUNT_KEYS"] = json.dumps(json.loads(Path(keys_file).read_text(encoding="utf-8")))
    import account_crypto

    owner = account_crypto.lookup(username.strip().lower(), Path("unused"))
    if not OWNER.fullmatch(owner):  # SQL에 넣기 전에 형식을 확인한다(wrangler --command는 bind를 지원하지 않는다).
        sys.exit("아이디 키 계산 결과가 올바르지 않아요.")
    return owner


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("grant", "revoke", "list"))
    parser.add_argument("username", nargs="?")
    parser.add_argument("--env")
    parser.add_argument("--local", action="store_true")
    args = parser.parse_args()
    if args.action == "list":
        for user_id, label, granted in query("SELECT user_id, label, granted_at FROM admins ORDER BY user_id",
                                             args.env, args.local):
            print(user_id, label, time.strftime("%Y-%m-%d %H:%M", time.localtime(granted)))
        return
    if not args.username:
        sys.exit("아이디를 입력해 주세요.")
    import account_crypto

    owner = owner_of(args.username)
    rows = query(f"SELECT id FROM users WHERE username='{owner}'", args.env, args.local)
    if not rows:
        sys.exit("그 아이디의 회원이 없어요.")
    user_id = int(rows[0][0])
    label = account_crypto.mask(args.username.strip().lower()).replace("'", "")
    now = int(time.time())
    if args.action == "grant":
        sql = (f"INSERT OR REPLACE INTO admins VALUES ({user_id},'{label}',{now}); "
               f"INSERT INTO audit (at,actor,action,target,after) VALUES ({now},'운영 관리자','관리자 권한 부여','{label}','')")
    else:
        sql = (f"DELETE FROM admins WHERE user_id={user_id}; "
               f"INSERT INTO audit (at,actor,action,target) VALUES ({now},'운영 관리자','관리자 권한 회수','{label}')")
    query(sql, args.env, args.local)
    print(f"{label}: {'관리자 권한을 부여했어요' if args.action == 'grant' else '관리자 권한을 회수했어요'}")


if __name__ == "__main__":
    main()
