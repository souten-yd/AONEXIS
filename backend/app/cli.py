"""管理 CLI。使用例:

  python -m app.cli create-admin <username>            # パスワードは対話入力
  python -m app.cli reset-password <username>
  python -m app.cli reset-totp <username>              # 二要素認証を解除（ロックアウト復旧用）
  python -m app.cli reset-totp --all                   # 全ユーザーの TOTP を解除
  python -m app.cli link-code <username> [--with shell] [--without desk power ...]
                                                       # 画面の無い機械（貸す専用の形）で、ほかの AONEXIS に入れる 6 桁を出す
  python -m app.cli register-local-desktop             # この PC への RDP 接続を登録（deck.sh 用）
                                                       # 値は環境変数 RDP_NAME/RDP_HOST/RDP_PORT/
                                                       # RDP_USERNAME/RDP_PASSWORD で渡す
"""
from __future__ import annotations

import getpass
import sys

from sqlalchemy import select

from app.bootstrap import create_admin, init_db, seed_roles
from app.database import SessionLocal, engine
from app.models import User
from app.security.passwords import hash_password


def _read_password() -> str:
    pw = getpass.getpass("パスワード: ")
    if len(pw) < 8:
        print("パスワードは 8 文字以上にしてください", file=sys.stderr)
        sys.exit(1)
    confirm = getpass.getpass("パスワード（確認）: ")
    if pw != confirm:
        print("パスワードが一致しません", file=sys.stderr)
        sys.exit(1)
    return pw


def _register_local_desktop(db) -> None:
    """この PC への RDP 接続を登録/更新する。値は環境変数で受け取る（argv に秘密を載せない）。"""
    import json
    import os

    from sqlalchemy import select

    from app.models import RemoteConnection
    from app.remote_desktop import service

    name = os.environ.get("RDP_NAME", "ServerPC")
    host = os.environ.get("RDP_HOST", "127.0.0.1")
    port = int(os.environ.get("RDP_PORT", "3389"))
    username = os.environ.get("RDP_USERNAME", "")
    password = os.environ.get("RDP_PASSWORD", "")
    security = os.environ.get("RDP_SECURITY", "any")
    params = {"security": security} if security else {}

    # この PC 接続は is_self=True の既存レコードを優先的に更新（重複作成しない）
    conn = db.execute(select(RemoteConnection).where(RemoteConnection.is_self.is_(True))).scalar_one_or_none()
    if conn is None:
        conn = db.execute(select(RemoteConnection).where(RemoteConnection.name == name)).scalar_one_or_none()
    if conn is None:
        conn = RemoteConnection(name=name, protocol="rdp", host=host, port=port, username=username, params_json=json.dumps(params), is_self=True)
        db.add(conn)
    else:
        conn.name, conn.host, conn.port, conn.username, conn.params_json, conn.is_self = name, host, port, username, json.dumps(params), True
    service.set_secret_params(conn, {"password": password})
    db.commit()
    print(f"リモート接続「{name}」を登録しました（{host}:{port}）")


def _link_code(username: str, options: list[str]) -> None:
    """動いている AONEXIS に、画面と同じ口（ログイン → 番号を出す）で頼む。番号は動いている側のメモリにだけある。"""
    import httpx

    from app.addons.lending import PERMITS
    from app.config import get_config
    from app.http_tls import shared_ssl_context

    # 端末（shell）だけは、書いたときだけ許す。ほかは、書いたときだけ外す
    chosen: dict[str, set[str]] = {"--with": set(), "--without": set()}
    names = None
    for word in options:
        if word in chosen:
            names = chosen[word]
        elif names is None or word not in PERMITS:
            sys.exit(f"--with と --without の後に書けるのは {'・'.join(PERMITS)} です")
        else:
            names.add(word)
    if names is not None and not all(chosen[word] for word in options if word in chosen):
        sys.exit("--with と --without の後に、許可の名前を書いてください")
    things = {name: name in chosen["--with"] or name != "shell" and name not in chosen["--without"] for name in PERMITS}
    if chosen["--with"] & chosen["--without"] or things["shell"] and not things["desk"]:
        sys.exit("同じ名前を両方には書けません。shell（端末）は、desk（ファイル・プロジェクト・会話）と一緒に許します")
    server = get_config().server
    host = "127.0.0.1" if server.host in ("0.0.0.0", "::") else server.host
    base = f"http://{f'[{host}]' if ':' in host else host}:{server.port}/api/v1"
    with httpx.Client(verify=shared_ssl_context(), base_url=base, headers={"X-Requested-With": "ControlDeck"}, timeout=30, trust_env=False) as http:
        def ask(method: str, path: str, **body) -> httpx.Response:
            try:
                return http.request(method, path, **body)
            except httpx.HTTPError:
                sys.exit("AONEXIS が動いていません（./deck.sh status で確かめてください）")

        who = {"username": username, "password": getpass.getpass("パスワード: ")}
        answer = ask("POST", "/auth/login", json=who)
        if answer.status_code == 401 and answer.json().get("detail") == "two_factor_required":
            answer = ask("POST", "/auth/login", json={**who, "totp_code": input("認証アプリの 6 桁: ").strip()})
        if answer.is_success:
            addons = [one["id"] for one in ask("GET", "/addon-lending").json()["addons"]]
            answer = ask("POST", "/link/window", json={"addons": addons, **things})
        if not answer.is_success:
            said = answer.json()
            sys.exit(str(said.get("detail") or said.get("error", {}).get("message") or answer.status_code))
        window = answer.json()
        ask("POST", "/auth/logout")
    print(f"番号: {window['code']}（{window['expires_in'] // 60} 分・1 回だけ）")
    print(f"使わせる物: {'・'.join([name for name, on in things.items() if on] + addons)}")
    if not things["shell"]:
        print("端末と CLI（Claude Code・Codex・OpenCode）は、相手の画面から使えません。使わせるなら --with shell を付けるか、つないだ後に「設定 › まかせ方 › くわしく › 別の機械」で許してください")


def main() -> None:
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    command = sys.argv[1]
    # username を取らないコマンド
    if command not in ("register-local-desktop",):
        if len(sys.argv) < 3:
            print(__doc__)
            sys.exit(1)
        username = sys.argv[2]
    if command == "link-code":
        return _link_code(username, sys.argv[3:])
    # 管理CLIから稼働中serviceと並行してschemaを変更しない。空DBだけは初期化し、
    # 既存DBはheadであることを検証する。更新が必要なら先に./deck.shで再起動する。
    from sqlalchemy import inspect

    if not inspect(engine).get_table_names():
        init_db()
    else:
        try:
            from app.database.migrations import verify_schema

            verify_schema()
        except RuntimeError as exc:
            print(f"DB更新が必要です。先に ./deck.sh を実行してください: {exc}", file=sys.stderr)
            sys.exit(1)
    db = SessionLocal()
    try:
        seed_roles(db)
        if command == "register-local-desktop":
            _register_local_desktop(db)
        elif command == "create-admin":
            # --password-stdin: 検証用インスタンス（./deck.sh e2e）が対話なしで作るため。
            if "--password-stdin" in sys.argv[3:]:
                password = sys.stdin.readline().rstrip("\n")
                if len(password) < 8:
                    print("パスワードは 8 文字以上にしてください", file=sys.stderr)
                    sys.exit(1)
            else:
                password = _read_password()
            user = create_admin(db, username, password)
            print(f"管理者 {user.username} を作成しました")
            from app.config import isolated

            if isolated():   # 検証用インスタンス: 見本の会話をこの管理者の持ち物として入れる（本番では何もしない）
                from app import devdata

                if not devdata.guard.is_production_data():
                    devdata.seed_conversations(user.id)
        elif command == "reset-password":
            user = db.execute(select(User).where(User.username == username)).scalar_one_or_none()
            if user is None:
                print(f"ユーザー {username} が見つかりません", file=sys.stderr)
                sys.exit(1)
            user.password_hash = hash_password(_read_password())
            db.commit()
            print(f"{username} のパスワードを更新しました")
        elif command == "reset-totp":
            if username == "--all":
                users = db.execute(select(User)).scalars().all()
            else:
                user = db.execute(select(User).where(User.username == username)).scalar_one_or_none()
                if user is None:
                    print(f"ユーザー {username} が見つかりません", file=sys.stderr)
                    sys.exit(1)
                users = [user]
            count = 0
            for u in users:
                if u.totp_enabled or u.totp_secret_encrypted:
                    u.totp_enabled = False
                    u.totp_secret_encrypted = None
                    u.recovery_codes_encrypted = None
                    count += 1
            db.commit()
            print(f"{count} 人のユーザーの二要素認証を解除しました")
        else:
            print(f"不明なコマンド: {command}", file=sys.stderr)
            sys.exit(1)
    except ValueError as e:
        print(str(e), file=sys.stderr)
        sys.exit(1)
    finally:
        db.close()


if __name__ == "__main__":
    main()
