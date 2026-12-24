"""KST-scoped credentials for local inspection roles."""
import base64
import hmac
import time
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
ROLES = ('reviewer', 'admin')


def access_window(timestamp):
    start = datetime.fromtimestamp(timestamp, KST).replace(hour=0, minute=0, second=0, microsecond=0)
    return start.date().isoformat(), int((start + timedelta(days=1)).timestamp())


def daily_password(secret, role, day):
    if not secret or role not in ROLES:
        raise ValueError('췤미 로그인 설정을 확인하십시오.')
    # Separate from the proxy's timestamp:method:path signatures. No plaintext
    # credentials to persist or synchronize between workers at midnight.
    message = f'poc11/daily-password/v1/{day}/{role}'.encode('ascii')
    digest = hmac.digest(secret.encode(), message, 'sha256')
    return base64.urlsafe_b64encode(digest[:12]).decode('ascii')


def today_password(settings, role):
    day, _ = access_window(time.time())
    return daily_password(settings.get('SESSION_SECRET'), role, day)


if __name__ == '__main__':
    import argparse
    import sys
    from .config import Settings

    parser = argparse.ArgumentParser(description='독립 실행용 췤미 일일 비밀번호 확인')
    parser.add_argument('role', choices=ROLES)
    args = parser.parse_args()
    if not sys.stdout.isatty():
        parser.error('비밀번호는 대화형 터미널에서만 확인할 수 있습니다.')
    print(today_password(Settings(), args.role))
