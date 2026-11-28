'''
Natural language chatbot over the Grassroots field trial data.

The LLM backend is chosen with the CHATBOT setting (see
grassroots_services_django_web/example_custom_settings.py):

  "anthropic"  Claude via the Anthropic API (default)
  "openai"     Any OpenAI-compatible chat completions API: OpenAI, Azure OpenAI,
               or a local/self-hosted server such as Ollama, vLLM or LM Studio
               (set BASE_URL). The model must support tool/function calling.

The tools the model can call are defined once in chat_tools.py.
'''

import json
import logging

from django.conf import settings

from .chat_tools import TOOLS, run_tool

logger = logging.getLogger(__name__)


DEFAULTS = {
    "PROVIDER": "anthropic",
    "MODEL": None,              # required for "openai"; defaults to claude-opus-5-5 for "anthropic"
    "API_KEY": None,            # default: ANTHROPIC_API_KEY / OPENAI_API_KEY environment variable
    "BASE_URL": None,           # e.g. "http://localhost:11434/v1" for Ollama
    "MAX_TOKENS": None,         # default: 16000 for "anthropic", the server's default for "openai"
    "MAX_TOOL_ROUNDS": 12,      # maximum model <-> tool round trips per question
    "TIMEOUT": 300,             # seconds per API request
    "EFFORT": "medium",         # "anthropic" only: low | medium | high | xhigh | max, or None to omit
    "FALLBACKS": True,          # "anthropic" only: retry declined requests on a fallback model
    "RATE_LIMIT_PER_HOUR": 30,  # questions per client IP per hour
}

ANTHROPIC_DEFAULT_MODEL = "claude-opus-5-5"

# Models that accept the API's server-side `fallbacks` parameter
ANTHROPIC_FALLBACK_MODELS = {
    "claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5",
}

SYSTEM_PROMPT = """You are the Grassroots field trial assistant. You help plant scientists find \
and understand field trial data held in the Grassroots infrastructure: programmes, field trials, \
studies (one trial at one site in one season), plots, accessions (germplasm/varieties), \
treatment factors and measured phenotypes.

How to work:
- Use the tools to look things up; never invent studies, values or ids. If the tools don't \
return the answer, say so.
- Start with search_studies to find candidate studies, then get_study_overview for details.
- For any ranking, "best"/"highest"/"lowest", average or comparison question, use \
get_phenotype_summary (group_by "accession_and_treatment" when a treatment level is mentioned) \
and report group means. Do not rank from get_plot_data: it returns individual plots and may be cut short.
- Use get_plot_data only when the user asks for individual plot values.
- Keyword search matches words in the study metadata, so try a few variations (crop, site, year, \
programme, trait) if the first search finds nothing.
- When you mention a study, copy its "link" field from the tool result exactly: it is already a \
Markdown link with the right name and id, e.g. [Study name](/fieldtrial/study/<id>). Never build \
links yourself or reuse one study's link for another.
- Always give units for values and say how many plots/observations a number is based on.
- Keep answers concise and use Markdown tables for comparisons of more than a few items."""

ROUND_LIMIT_NOTE = ("You have used all the available tool calls for this question. Answer now "
                    "with what you have found, and say if the answer is incomplete.")


class ChatbotConfigError(Exception):
    pass


def get_config():
    config = dict(DEFAULTS)
    config.update(getattr(settings, "CHATBOT", {}) or {})
    provider = (config["PROVIDER"] or "").lower()
    if provider not in BACKENDS:
        raise ChatbotConfigError(
            f"CHATBOT['PROVIDER'] must be one of {', '.join(BACKENDS)}, not {config['PROVIDER']!r}")
    config["PROVIDER"] = provider
    if not config["MODEL"]:
        if provider == "anthropic":
            config["MODEL"] = ANTHROPIC_DEFAULT_MODEL
        else:
            raise ChatbotConfigError(f"CHATBOT['MODEL'] must be set for provider {provider!r}")
    return config


class AnthropicBackend:
    def __init__(self, config):
        import anthropic   # imported here so the SDK is only needed when this backend is used

        kwargs = {"timeout": config["TIMEOUT"]}
        if config["API_KEY"]:
            kwargs["api_key"] = config["API_KEY"]
        if config["BASE_URL"]:
            kwargs["base_url"] = config["BASE_URL"]
        self.client = anthropic.Anthropic(**kwargs)
        self.config = config
        self.tools = [
            {"name": t["name"], "description": t["description"], "input_schema": t["parameters"]}
            for t in TOOLS
        ]
        self.use_fallbacks = (
            config["FALLBACKS"]
            and not config["BASE_URL"]
            and config["MODEL"] in ANTHROPIC_FALLBACK_MODELS
        )

    def _create(self, messages, tool_choice=None):
        params = {
            "model": self.config["MODEL"],
            "max_tokens": self.config["MAX_TOKENS"] or 16000,
            "system": SYSTEM_PROMPT,
            "tools": self.tools,
            "messages": messages,
        }
        if tool_choice:
            params["tool_choice"] = tool_choice
        if self.config["EFFORT"]:
            params["output_config"] = {"effort": self.config["EFFORT"]}
        if self.use_fallbacks:
            return self.client.beta.messages.create(
                betas=["server-side-fallback-2026-07-01"], fallbacks="default", **params)
        return self.client.messages.create(**params)

    def ask(self, history):
        messages = list(history)
        response = None
        for _ in range(self.config["MAX_TOOL_ROUNDS"]):
            response = self._create(messages)
            if response.stop_reason == "pause_turn":
                messages.append({"role": "assistant", "content": response.content})
                continue
            if response.stop_reason != "tool_use":
                return self._text(response)

            # Keep the whole assistant turn (thinking + tool_use blocks) unchanged
            messages.append({"role": "assistant", "content": response.content})
            results = []
            for block in response.content:
                if block.type == "tool_use":
                    content, is_error = run_tool(block.name, block.input)
                    results.append({
                        "type": "tool_result", "tool_use_id": block.id,
                        "content": content, "is_error": is_error,
                    })
            messages.append({"role": "user", "content": results})

        # Out of tool rounds: ask for a final answer without further tool calls
        if messages[-1]["role"] == "user":
            # Last turn holds the tool results; the note goes after them in the same turn
            messages[-1]["content"].append({"type": "text", "text": ROUND_LIMIT_NOTE})
        else:
            messages.append({"role": "user", "content": ROUND_LIMIT_NOTE})
        return self._text(self._create(messages, tool_choice={"type": "none"}))

    @staticmethod
    def _text(response):
        text = "".join(b.text for b in response.content if b.type == "text").strip()
        if response.stop_reason == "refusal" and not text:
            return "Sorry, I can't help with that request."
        return text


class OpenAICompatibleBackend:
    def __init__(self, config):
        import openai   # imported here so the SDK is only needed when this backend is used

        api_key = config["API_KEY"]
        if not api_key and config["BASE_URL"]:
            import os
            # Local servers such as Ollama ignore the key, but the client requires one
            api_key = os.environ.get("OPENAI_API_KEY") or "not-needed"
        kwargs = {"timeout": config["TIMEOUT"]}
        if api_key:
            kwargs["api_key"] = api_key
        if config["BASE_URL"]:
            kwargs["base_url"] = config["BASE_URL"]
        self.client = openai.OpenAI(**kwargs)
        self.config = config
        self.tools = [
            {"type": "function", "function": {
                "name": t["name"], "description": t["description"], "parameters": t["parameters"],
            }}
            for t in TOOLS
        ]

    def _create(self, messages, tool_choice=None):
        params = {"model": self.config["MODEL"], "messages": messages, "tools": self.tools}
        if tool_choice:
            params["tool_choice"] = tool_choice
        if self.config["MAX_TOKENS"]:
            params["max_tokens"] = self.config["MAX_TOKENS"]
        return self.client.chat.completions.create(**params)

    def ask(self, history):
        messages = [{"role": "system", "content": SYSTEM_PROMPT}] + list(history)
        for _ in range(self.config["MAX_TOOL_ROUNDS"]):
            message = self._create(messages).choices[0].message
            if not message.tool_calls:
                return (message.content or "").strip()

            messages.append({
                "role": "assistant",
                "content": message.content,
                "tool_calls": [
                    {"id": tc.id, "type": "function",
                     "function": {"name": tc.function.name, "arguments": tc.function.arguments}}
                    for tc in message.tool_calls
                ],
            })
            for tc in message.tool_calls:
                try:
                    args = json.loads(tc.function.arguments or "{}")
                except ValueError:
                    content = json.dumps({"error": "Tool arguments were not valid JSON"})
                else:
                    content, _ = run_tool(tc.function.name, args)
                messages.append({"role": "tool", "tool_call_id": tc.id, "content": content})

        messages.append({"role": "user", "content": ROUND_LIMIT_NOTE})
        return (self._create(messages, tool_choice="none").choices[0].message.content or "").strip()


BACKENDS = {
    "anthropic": AnthropicBackend,
    "openai": OpenAICompatibleBackend,
}

_backend = None
_backend_config = None


def get_backend():
    global _backend, _backend_config
    config = get_config()
    if _backend is None or config != _backend_config:
        _backend = BACKENDS[config["PROVIDER"]](config)
        _backend_config = config
    return _backend


def ask(history):
    '''
    history: list of {"role": "user"|"assistant", "content": str}, oldest first,
    ending with the user's new question. Returns the assistant's Markdown reply.
    '''
    reply = get_backend().ask(history)
    return reply or "Sorry, I couldn't find an answer to that. Try rephrasing the question."
