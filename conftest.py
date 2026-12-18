"""Root pytest configuration: isolate DB and disable turn pacing & live LLM calls by default."""
import os

os.environ["TURN_PACE_SECONDS"] = "0"
os.environ["DB_PATH"] = ":memory:"
os.environ["LLM_PROVIDER"] = "mock"
