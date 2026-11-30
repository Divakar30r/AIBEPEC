"""pytest (all folders): tests never trace to LangSmith, even when MultiAgent/.env has a key."""
import os

os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGSMITH_API_KEY"] = ""
