"""Create local secrets without overwriting API keys or existing settings."""
from pathlib import Path
import secrets
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from dotenv import dotenv_values, set_key
root=Path(__file__).resolve().parents[1];env=root/'.env'
if not env.exists():env.write_text((root/'.env.example').read_text())
values=dotenv_values(env)
if not values.get('SESSION_SECRET'):
    set_key(env,'SESSION_SECRET',secrets.token_urlsafe(32))
env.chmod(0o600)
print('Ready. Session secret configured. Check MinsLab /admin for daily passwords.')
