"""Create a fresh local owner bootstrap code without printing it or touching existing keys."""
from pathlib import Path
import secrets
from dotenv import dotenv_values, set_key

path = Path(__file__).resolve().parents[1] / ".env"
if path.is_symlink():
    raise SystemExit("Please configure the local owner code in your own environment.")
values = dotenv_values(path)
if values.get("DATABASE_URL"):
    raise SystemExit("Use the hosted owner setup for an external database.")
if not values.get("VOYAGER_OWNER_CODE"):
    set_key(str(path), "VOYAGER_OWNER_CODE", secrets.token_urlsafe(32),quote_mode="never")
print("Local owner code is in .env under VOYAGER_OWNER_CODE. Keep it private.")
