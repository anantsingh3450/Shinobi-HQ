"""Exit 0 if the stored Zerodha session is genuinely live, 1 otherwise.

A real kite.profile() round trip. A token string sitting on disk proves nothing:
Kite expires them daily, and Hokage spent nine days in July scanning against a
dead one. Never prints the token or any credential -- only a verdict.

Used by Start-Hokage.ps1 to decide whether the commander still needs to log in.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))


def main() -> int:
    try:
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env")
        from integrations.brokers.secrets import SecretManager
        from kiteconnect import KiteConnect

        secrets = SecretManager()
        api_key = secrets.get_secret("api_key", broker="zerodha")
        access_token = secrets.get_secret("access_token", broker="zerodha")
        if not api_key or not access_token:
            print("NO_CREDENTIALS")
            return 1

        kite = KiteConnect(api_key=api_key)
        kite.set_access_token(access_token)
        profile = kite.profile()
        print(f"LIVE {profile.get('user_name', '')}".strip())
        return 0
    except Exception as exc:
        # ASK THE CLASSIFIER, DO NOT GREP THE MESSAGE.
        #
        # This used to match "token", "auth", "session", "api_key", "forbidden"
        # and "403" against the lowercased text, with UNREACHABLE as the
        # fallback - and both halves of that were wrong in the same way the
        # two bugs of 2026-11-13 and 2026-11-14 were wrong.
        #
        #   * A substring match breaks the day Zerodha rewords an error, and
        #     silently: nothing fails, the verdict just flips.
        #   * The FALLBACK POINTED THE QUIET WAY. An auth failure this list did
        #     not recognise came out as UNREACHABLE, so the one caller that
        #     exists to ask "does he still need to log in?" was told the line
        #     was down. Silence on a dead token is a blind session; a needless
        #     login is thirty seconds. `is_transport_failure` is asymmetric for
        #     exactly this reason and documents why, so the question is asked
        #     there rather than re-decided here.
        from integrations.brokers.kite_connection import is_transport_failure

        print("UNREACHABLE" if is_transport_failure(exc) else "EXPIRED")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
