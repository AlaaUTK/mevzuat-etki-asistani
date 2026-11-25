"""
Komut satırından kullanıcı yönetimi (app/manage_users.py).

Kullanım (proje klasöründe, sanal ortam etkinken):
    python -m app.manage_users olustur --email ad@metu.edu.tr --ad "Ad Soyad" [--yonetici]
    python -m app.manage_users listele
    python -m app.manage_users sifre --email ad@metu.edu.tr

Şifre, ekranda görünmeden sorulur (getpass).
"""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.auth import AuthError, AuthStore  # noqa: E402


def _ask_password() -> str:
    pw1 = getpass.getpass("Şifre: ")
    pw2 = getpass.getpass("Şifre (tekrar): ")
    if pw1 != pw2:
        raise AuthError("Şifreler eşleşmiyor.")
    return pw1


def main() -> int:
    parser = argparse.ArgumentParser(description="Mevzuat Copilot kullanıcı yönetimi")
    sub = parser.add_subparsers(dest="komut", required=True)

    p_create = sub.add_parser("olustur", help="Yeni kullanıcı oluştur")
    p_create.add_argument("--email", required=True)
    p_create.add_argument("--ad", required=True, help="Ad soyad")
    p_create.add_argument("--yonetici", action="store_true", help="Yönetici rolüyle oluştur")

    sub.add_parser("listele", help="Kullanıcıları listele")

    p_pw = sub.add_parser("sifre", help="Kullanıcının şifresini değiştir")
    p_pw.add_argument("--email", required=True)

    args = parser.parse_args()
    store = AuthStore()
    try:
        if args.komut == "olustur":
            user = store.create_user(
                args.email, args.ad, _ask_password(), role="yonetici" if args.yonetici else "kullanici"
            )
            print(f"Kullanıcı oluşturuldu: {user['email']} ({user['role']})")
        elif args.komut == "listele":
            for u in store.list_users():
                print(f"{u['id']:>3}  {u['email']:<35} {u['role']:<10} son giriş: {u['last_login_at'] or '-'}")
        elif args.komut == "sifre":
            store.set_password(args.email, _ask_password())
            print("Şifre güncellendi; kullanıcının açık oturumları kapatıldı.")
    except AuthError as exc:
        print(f"Hata: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
