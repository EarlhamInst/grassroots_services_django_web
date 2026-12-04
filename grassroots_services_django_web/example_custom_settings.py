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
# PROVIDER is one of:
#   "anthropic"  Claude via the Anthropic API (API key in ANTHROPIC_API_KEY)
#   "ollama"     a local model served by Ollama, via its native API
#   "openai"     any OpenAI-compatible API: OpenAI, Azure OpenAI, vLLM, LM Studio...
#                (API key in OPENAI_API_KEY, BASE_URL for anything other than OpenAI)
# The model must support tool calling. Keep API keys in environment variables, not here.
CHATBOT = {
    "PROVIDER": "anthropic",
    "MODEL": "claude-opus-5-5",     # required for "ollama" and "openai"
    "API_KEY": None,                # default: ANTHROPIC_API_KEY / OPENAI_API_KEY
    "BASE_URL": None,               # default for "ollama": http://localhost:11434
    "MAX_TOKENS": None,             # default: 16000 for anthropic, the server's default otherwise
    "MAX_TOOL_ROUNDS": 12,
    "TIMEOUT": 300,                 # seconds to wait for the model to start/continue responding
    "EFFORT": "medium",             # anthropic only; None to omit for models without effort support
    "FALLBACKS": True,              # anthropic only; retry declined requests on a fallback model
    "THINK": None,                  # ollama only; False turns reasoning off (much faster), None = model default
    "NUM_CTX": 16384,               # ollama only; context window in tokens
    "KEEP_ALIVE": "30m",            # ollama only; how long the model stays loaded after a request
    "RATE_LIMIT_PER_HOUR": 30,      # questions per client IP; 0 to disable
    "GRASSROOTS_URL": None,         # backend the chatbot reads from; default SERVER_URL. Always
                                    # read-only: the private and queen backends are refused
}

# Example: a local model served by Ollama (ollama pull qwen3:8b)
# CHATBOT = {
#     "PROVIDER": "ollama",
#     "MODEL": "qwen3:8b",
#     "THINK": False,
# }

# API keys for the field app's photo and plot limit uploads to /photo_receiver/. Uploads are
# refused while this is empty. Generate a key with:
#   python -c "import secrets; print(secrets.token_urlsafe(32))"
# Keep the real keys out of git. Several keys can be listed, e.g. to rotate them.
PHOTO_RECEIVER_API_KEYS = []

# The path that this site is served under, e.g. "/" or "/dev/" behind a proxy.
# It must start and end with "/". It sets the javascript variable root_dir.
ROOT_DIR = "/"
