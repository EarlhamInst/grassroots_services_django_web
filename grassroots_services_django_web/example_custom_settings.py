import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

# The filesystem path to where the static files
# that Django uses will be installed
STATIC_ROOT = "/home/billy/Applications/apache/htdocs/static/"

# The web address to access the static files
STATIC_URL = 'http://localhost:2000/static/'

# The web address for the grassroots server to connect to
SERVER_URL = "http://localhost:2000/grassroots/public_backend"

# new location for source static files
STATICFILES_DIRS = [
    os.path.join(BASE_DIR, 'grassroots_services_django_web/static') # general location to search for static files 
]
# Field trial chatbot (/fieldtrial/chat/). Every key is optional; these are the defaults.
# PROVIDER is "anthropic" (Claude) or "openai" (any OpenAI-compatible API: OpenAI, Azure OpenAI,
# or a local server such as Ollama, vLLM or LM Studio - the model must support tool calling).
# Put API keys in the ANTHROPIC_API_KEY / OPENAI_API_KEY environment variables rather than here.
CHATBOT = {
    "PROVIDER": "anthropic",
    "MODEL": "claude-opus-5-5",     # required when PROVIDER is "openai"
    "API_KEY": None,                # default: ANTHROPIC_API_KEY / OPENAI_API_KEY
    "BASE_URL": None,               # e.g. "http://localhost:11434/v1" for Ollama
    "MAX_TOKENS": None,             # default: 16000 for anthropic, the server's default for openai
    "MAX_TOOL_ROUNDS": 12,
    "TIMEOUT": 300,
    "EFFORT": "medium",             # anthropic only; None to omit for models without effort support
    "FALLBACKS": True,              # anthropic only; retry declined requests on a fallback model
    "RATE_LIMIT_PER_HOUR": 30,      # questions per client IP; 0 to disable
}

# Example: a local model served by Ollama
# CHATBOT = {
#     "PROVIDER": "openai",
#     "BASE_URL": "http://localhost:11434/v1",
#     "MODEL": "qwen3:32b",
# }
