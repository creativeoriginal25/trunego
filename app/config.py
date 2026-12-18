"""Settings loaded from .env (or real environment variables)."""
import os

from dotenv import load_dotenv

load_dotenv()

LLM_PROVIDER = os.getenv("LLM_PROVIDER", "mock").strip().lower()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_BACKUP_API_KEYS = [k.strip() for k in os.getenv("GEMINI_BACKUP_API_KEYS", "").split(",") if k.strip()]
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.6-flash").strip()
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b").strip()
# Backup Gemini models, tried in order when the main one is out of quota or down.
GEMINI_FALLBACK_MODELS = [m.strip() for m in os.getenv("GEMINI_FALLBACK_MODELS", "gemini-3.5-flash-lite").split(",") if m.strip()]
# Use the other provider (Gemini <-> Groq) when every model of the chosen one fails.
LLM_CROSS_FALLBACK = os.getenv("LLM_CROSS_FALLBACK", "true").strip().lower() in ("1", "true", "yes")
MAX_REGENERATIONS = int(os.getenv("MAX_REGENERATIONS", "3"))
# Negotiation-as-a-service API: comma-separated keys clients must send as X-API-Key.
# Empty = the /api/v1 endpoints are open (fine on a private network / for the demo).
SERVICE_API_KEYS = [k.strip() for k in os.getenv("SERVICE_API_KEYS", "").split(",") if k.strip()]
# Shortest time between two turns in a live room, so both players can follow the arena
# and Pause / Stop act on the turn they are looking at. 0 = as fast as the LLM answers.
TURN_PACE_SECONDS = float(os.getenv("TURN_PACE_SECONDS", "3.4"))
# Public address of the site, used in link previews. Empty = the address the visitor used.
SITE_ORIGIN = os.getenv("SITE_ORIGIN", "").strip().rstrip("/")
# Contact email on the privacy and terms pages. Empty = no contact line.
# SQLite file for optional accounts and saved negotiation history.
DB_PATH = os.getenv("DB_PATH", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "trunego.db"))
SITE_CONTACT_EMAIL = os.getenv("SITE_CONTACT_EMAIL", "truenego.official@gmail.com").strip()

# Razorpay Test Mode (sandbox payments for TruWork marketplace)
RAZORPAY_KEY_ID = os.getenv("RAZORPAY_KEY_ID", "").strip()
RAZORPAY_KEY_SECRET = os.getenv("RAZORPAY_KEY_SECRET", "").strip()
RAZORPAY_WEBHOOK_SECRET = os.getenv("RAZORPAY_WEBHOOK_SECRET", "").strip()
