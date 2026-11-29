'''
Natural language chatbot over the Grassroots field trial data.

The LLM backend is chosen with the CHATBOT setting (see
grassroots_services_django_web/example_custom_settings.py):

  "anthropic"  Claude via the Anthropic API (default)
  "ollama"     A local model served by Ollama, via its native API. Lets you turn
               the model's reasoning off (THINK) and set the context window
               (NUM_CTX) per request.
  "openai"     Any OpenAI-compatible chat completions API: OpenAI, Azure OpenAI,
               vLLM, LM Studio or Ollama's /v1 endpoint (set BASE_URL).

The model must support tool calling. The tools it can call are defined once in
chat_tools.py.

Answers are produced as a stream of events (see Backend.stream) so the page can
show progress while the model works:

  {"type": "status", "text": "Searching studies for “wheat”…"}   a tool call started
  {"type": "thinking"}                                           the model is reasoning
  {"type": "text", "text": "..."}                                 answer text as it is generated
  {"type": "discard"}                                             drop text streamed so far (the
                                                                  model went on to call a tool)
  {"type": "done", "reply": "..."}                                the complete answer

Before the answer is sent, every study link in it is checked against the studies the
tools returned (StudyLinkChecker): a link to an unknown study is repaired if its text is
the name of a returned study, and otherwise removed, with a warning added to the answer.
'''

import json
import logging
import re
from dataclasses import dataclass, field

from django.conf import settings

from .chat_data import study_path
from .chat_tools import TOOLS, describe_call, run_tool

logger = logging.getLogger(__name__)


DEFAULTS = {
    "PROVIDER": "anthropic",
    "MODEL": None,              # required for "ollama" and "openai"; defaults to claude-opus-5-5 for "anthropic"
    "API_KEY": None,            # default: ANTHROPIC_API_KEY / OPENAI_API_KEY environment variable
    "BASE_URL": None,           # default for "ollama": http://localhost:11434
    "MAX_TOKENS": None,         # default: 16000 for "anthropic", the server's default otherwise
    "MAX_TOOL_ROUNDS": 12,      # maximum model <-> tool round trips per question
    "TIMEOUT": 300,             # seconds to wait for the model to start/continue responding
    "EFFORT": "medium",         # "anthropic" only: low | medium | high | xhigh | max, or None to omit
    "FALLBACKS": True,          # "anthropic" only: retry declined requests on a fallback model
    "THINK": None,              # "ollama" only: False turns reasoning off (faster), True on, None = model default
    "NUM_CTX": 16384,           # "ollama" only: context window in tokens
    "KEEP_ALIVE": "30m",        # "ollama" only: how long the model stays loaded after a request
    "RATE_LIMIT_PER_HOUR": 30,  # questions per client IP per hour; 0 to disable
    "GRASSROOTS_URL": None,     # backend to read from (default: the public backend); see chat_backend.py
}

ANTHROPIC_DEFAULT_MODEL = "claude-opus-5-5"
OLLAMA_DEFAULT_URL = "http://localhost:11434"

# Models that accept the API's server-side `fallbacks` parameter
ANTHROPIC_FALLBACK_MODELS = {
    "claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5",
}

SYSTEM_PROMPT = """You are the Grassroots field trial assistant. You help plant scientists find \
and understand field trial data held in the Grassroots infrastructure: programmes, field trials, \
studies (one trial at one site in one season), plots, accessions (germplasm/varieties), \
treatment factors and measured phenotypes.

In Grassroots, a phenotype is a measured variable: when the user asks about phenotypes they mean \
measured variables (and vice versa). Each measured variable has a variable name (e.g. \
GrnYld85_Fh_tha), the trait it measures (e.g. grain yield), a measurement method and a unit, and \
several variables can measure the same trait. So "which phenotypes were measured in this study?" \
asks for that study's measured variables, and "which phenotypes are there?" asks for the measured \
variables across all studies. When listing phenotypes, give each variable name with its trait and unit.

A study can define phenotypes that it has no recorded values for (planned measurements that were \
never taken or never uploaded). Only say a study "measured" or "recorded" a phenotype when the tool \
results show it has values (a recorded value count above 0, statistics, or plot values). If it has \
none, say the study defines the phenotype but has no recorded values for it, and give no numbers for \
it. When a study has a mix, make clear which phenotypes have values and which are only defined.

The most important rule: NEVER invent anything. Every study, name, link, id, accession, trait, \
value, unit, count, date, place and person in your answer must come from a tool result in this \
conversation. Never make up placeholders or examples such as "Study 1" or /fieldtrial/study/1234, \
and never fill a gap with a guess. If the tools don't give you the answer, or you are unsure, say \
plainly that you don't know or couldn't find it, and say what you did find. A short honest "I \
couldn't find that" is always better than a made-up answer.

You can only read Grassroots data. You cannot create, change, submit or delete anything \
(studies, plots, observations, accessions or anything else), and no tool can. If asked to, say \
that you can only look data up, and point the user to the Grassroots submission services.

How to work:
- Use the tools to look things up. A tool result that lists variables or counts is not a list of \
studies: only name studies that a tool returned.
- Use as few tool calls as possible. The study tools accept a study's full name as well as its \
id, and get_phenotype_summary accepts plain trait names (e.g. "grain yield") and a treatment \
level (e.g. "N200"), so when the user names a study and a trait, call get_phenotype_summary \
directly without searching or reading the overview first.
- Use search_studies to find studies when the user hasn't named one. For where/when/which-crop \
questions use its location, harvest_year and crop filters rather than putting places or years in \
the keywords. Keyword search matches studies containing any of the words, so prefer one or two \
specific keywords, and try variations (trait, programme, trial name) if nothing relevant comes back.
- If a tool result has a note_about_study saying which study a name was taken to mean, mention it \
briefly when other studies with similar names exist.
- For questions about which studies grew an accession or measured a trait (optionally within a \
range of values), call find_studies directly with the trait name (e.g. "harvest index", \
"lodging"); don't look the trait up first. list_measured_variables lists variables, not studies: \
use it only when asked which traits exist. Only give a min or max when the user asks for a range \
of values.
- For any ranking, "best"/"highest"/"lowest", average or comparison question, use \
get_phenotype_summary and report group means. Do not rank from get_plot_data: it returns \
individual plots and may be cut short. Use get_plot_data only when the user asks for individual \
plot values.
- If a tool returns an error, fix the call and make it again straight away (if it lists choices \
such as several matching studies, traits or treatment levels, pick the one that fits the question). \
Never reply that you will do something: do it, then answer.
- When you mention a study, copy its "link" field from the tool result exactly: it is already a \
Markdown link with the right name and id, e.g. [Study name](/fieldtrial/study/<id>). Never build \
links yourself or reuse one study's link for another.
- Always give units for values and say how many plots/observations a number is based on.
- Never calculate means, totals or other statistics yourself: quote the ones the tools return \
(get_phenotype_summary groups, or summary_of_matching_plots from get_plot_data).
- Refer to people (curators, contacts, PIs) by name; don't guess their pronouns.
- Never mention tool or function names to the user.
- Keep answers concise and use Markdown tables for comparisons of more than a few items. When \
listing more than 8 studies, give each study's link and harvest year only (no other columns), and \
say how many there are in total."""

ROUND_LIMIT_NOTE = ("You have used all the available tool calls for this question. Answer now "
                    "with what you have found, and say if the answer is incomplete.")

NO_ANSWER = "Sorry, I couldn't find an answer to that. Try rephrasing the question."
REFUSED = "Sorry, I can't help with that request."

THINKING_EVENT = {"type": "thinking"}

PAGE_STUDY_NOTE = """

The user is asking from the web page of the study with id {study_id}, so that study is the one \
they are looking at. Any question that doesn't name a study and isn't about studies in general is \
about that study, whether or not they say "this study", "this trial", "here" or similar. For \
example "what phenotypes were measured?", "which accessions were grown?" or "what was the highest \
grain yield?" all mean in study {study_id}: pass {study_id} as the study to the study tools (don't \
search for it). Only look across all studies when the user asks about other studies or all of \
Grassroots, e.g. "which studies measured grain yield?". If earlier messages were about a different \
study, "this study" still means the one on the current page ({study_id})."""


def system_prompt(page_study=None):
    '''The system prompt, plus a note about the study the user is looking at, if any.'''
    if page_study and _OBJECT_ID_RE.fullmatch(page_study):
        return SYSTEM_PROMPT + PAGE_STUDY_NOTE.format(study_id=page_study.lower())
    return SYSTEM_PROMPT


class ChatbotConfigError(Exception):
    pass


class ChatbotBackendError(Exception):
    '''The LLM service failed in a way worth reporting to the user, e.g. Ollama not running.'''


@dataclass
class ToolCall:
    id: str
    name: str
    args: object             # parsed JSON arguments, or None if they could not be parsed


@dataclass
class StepResult:
    text: str = ""
    tool_calls: list = field(default_factory=list)
    refused: bool = False
    raw: object = None       # backend-specific data needed to record the assistant turn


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


# --- Checking the answer's study links -------------------------------------------------

# A Markdown link to a study page, relative or absolute: [text](/fieldtrial/study/<id>)
_STUDY_LINK_RE = re.compile(r"\[([^\]]*)\]\(\s*<?((?:https?://[^\s()<>]*?)?/fieldtrial/study/([^\s()<>]*))>?(?:\s+\"[^\"]*\")?\s*\)")
# A bare study page URL or path
_STUDY_URL_RE = re.compile(r"(?:https?://[^\s()<>\[\]]*?)?/fieldtrial/study/([^\s()<>\[\]\"'`|*]*)")
_OBJECT_ID_RE = re.compile(r"\b[0-9a-fA-F]{24}\b")
_TOOL_LINK_RE = re.compile(r"^\[(.*)\]\(/fieldtrial/study/([0-9a-fA-F]{24})\)$", re.S)


def _link_name(text):
    return " ".join(re.sub(r"[*_`]", "", text).lower().split())


# Small models sometimes repeat tool names from their instructions in the answer
_TOOL_WORDS = {
    "search_studies": "a study search",
    "find_studies": "a study search",
    "list_measured_variables": "the list of measured variables",
    "get_study_overview": "the study overview",
    "get_phenotype_summary": "a phenotype summary",
    "get_plot_data": "the plot data",
    "summary_of_matching_plots": "the summary of the matching plots",
}
_TOOL_NAME_RE = re.compile(r"`?\b(" + "|".join(_TOOL_WORDS) + r")\b(?:\(\))?`?")


def remove_tool_names(reply):
    '''Replace any tool names in the answer with plain words.'''
    return _TOOL_NAME_RE.sub(lambda m: _TOOL_WORDS[m.group(1)], reply)


class StudyLinkChecker:
    '''Makes sure every study the answer links to is one the tools actually returned
    (or that appeared earlier in the conversation), so the model cannot invent studies.'''

    def __init__(self, history=()):
        self.ids = set()     # lower-case study (and other object) ids seen in real data
        self.names = {}      # normalised study name -> id, from the tools' "link" fields
        for message in history:
            self.add_text(message.get("content") or "")

    def add_text(self, text):
        '''Earlier messages: their study links were checked when they were answered.'''
        if not isinstance(text, str):
            return
        self.ids.update(i.lower() for i in _OBJECT_ID_RE.findall(text))
        for m in _STUDY_LINK_RE.finditer(text):
            if _OBJECT_ID_RE.fullmatch(m.group(3) or ""):
                self.names.setdefault(_link_name(m.group(1)), m.group(3).lower())

    def add_tool_result(self, content):
        self.ids.update(i.lower() for i in _OBJECT_ID_RE.findall(content))
        try:
            data = json.loads(content)
        except ValueError:
            return
        stack = [data]
        while stack:
            item = stack.pop()
            if isinstance(item, dict):
                link = item.get("link")
                if isinstance(link, str) and (m := _TOOL_LINK_RE.match(link)):
                    self.names[_link_name(m.group(1))] = m.group(2).lower()
                stack.extend(item.values())
            elif isinstance(item, list):
                stack.extend(item)

    def _known(self, study_id):
        return study_id.lower() in self.ids

    def check(self, reply):
        '''Return the reply with links to unknown studies repaired or removed.'''
        removed = []

        def fix_link(m):
            text, study_id = m.group(1), m.group(3)
            if self._known(study_id):
                return m.group(0)
            real = self.names.get(_link_name(text))
            if real:   # right study name, wrong or made-up id: link to the real study
                logger.warning("chatbot answer linked %r to unknown study %r; repaired", text, study_id)
                return f"[{text}]({study_path(real)})"
            logger.warning("chatbot answer linked %r to unknown study %r; removed", text, study_id)
            removed.append(text.strip() or study_id)
            return text

        reply = _STUDY_LINK_RE.sub(fix_link, reply)

        def fix_url(m):
            # links kept above also match here; only unknown bare URLs are removed
            if self._known(m.group(1)):
                return m.group(0)
            logger.warning("chatbot answer contained unknown study URL %r; removed", m.group(0))
            removed.append(m.group(0))
            return "(link removed)"

        # skip the targets of the links that were kept: they are known studies
        parts = re.split(r"(\]\([^)]*\))", reply)
        reply = "".join(part if i % 2 else _STUDY_URL_RE.sub(fix_url, part) for i, part in enumerate(parts))

        if removed:
            listed = "; ".join(dict.fromkeys(removed))
            reply += ("\n\n> **Warning:** this answer referred to "
                      + ("a study" if len(removed) == 1 else f"{len(removed)} studies")
                      + " that Grassroots did not return, so "
                      + ("it" if len(removed) == 1 else "they")
                      + f" may not exist and the link{'s were' if len(removed) > 1 else ' was'} removed: "
                      + listed + ". Please check before relying on this answer.")
        return reply


class Backend:
    '''Runs the tool-use loop; subclasses implement one streamed model step.'''

    def __init__(self, config):
        self.config = config

    # --- implemented by subclasses -------------------------------------------------
    def start(self, history, system):
        '''Return the backend's conversation state for a new question.'''
        raise NotImplementedError

    def step(self, state, final=False):
        '''Generator: stream one model response, yielding events; return a StepResult.
        With final=True the model must answer without calling tools.'''
        raise NotImplementedError

    def add_tool_results(self, state, step, results):
        '''Record the assistant turn and the [(ToolCall, content, is_error)] results.'''
        raise NotImplementedError

    def add_round_limit_note(self, state):
        raise NotImplementedError

    # --- shared loop ----------------------------------------------------------------
    def stream(self, history, page_study=None):
        state = self.start(history, system_prompt(page_study))
        links = StudyLinkChecker(history)
        for _ in range(self.config["MAX_TOOL_ROUNDS"]):
            step = yield from self.step(state)
            if not step.tool_calls:
                yield {"type": "done", "reply": self._reply(step, links)}
                return
            if step.text:
                yield {"type": "discard"}   # text before a tool call is not the answer

            results = []
            for call in step.tool_calls:
                yield {"type": "status", "text": describe_call(call.name, call.args) + "…"}
                if call.args is None:
                    content, is_error = json.dumps({"error": "Tool arguments were not valid JSON"}), True
                else:
                    content, is_error = run_tool(call.name, call.args)
                links.add_tool_result(content)   # errors can list real candidate studies too
                results.append((call, content, is_error))
            self.add_tool_results(state, step, results)

        # Out of tool rounds: ask for a final answer without further tool calls
        self.add_round_limit_note(state)
        yield {"type": "status", "text": "Writing the answer…"}
        step = yield from self.step(state, final=True)
        yield {"type": "done", "reply": self._reply(step, links)}

    @staticmethod
    def _reply(step, links):
        text = (step.text or "").strip()
        if step.refused:
            return text or REFUSED
        return remove_tool_names(links.check(text)) if text else NO_ANSWER


class _Messages(list):
    '''The Anthropic API takes the system prompt separately from the messages.'''

    def __init__(self, messages, system):
        super().__init__(messages)
        self.system = system


class AnthropicBackend(Backend):
    def __init__(self, config):
        super().__init__(config)
        import anthropic   # imported here so the SDK is only needed when this backend is used

        kwargs = {"timeout": config["TIMEOUT"]}
        if config["API_KEY"]:
            kwargs["api_key"] = config["API_KEY"]
        if config["BASE_URL"]:
            kwargs["base_url"] = config["BASE_URL"]
        self.client = anthropic.Anthropic(**kwargs)
        self.tools = [
            {"name": t["name"], "description": t["description"], "input_schema": t["parameters"]}
            for t in TOOLS
        ]
        self.use_fallbacks = (
            config["FALLBACKS"]
            and not config["BASE_URL"]
            and config["MODEL"] in ANTHROPIC_FALLBACK_MODELS
        )

    def start(self, history, system):
        return _Messages(history, system)

    def _stream(self, messages, final):
        params = {
            "model": self.config["MODEL"],
            "max_tokens": self.config["MAX_TOKENS"] or 16000,
            "system": messages.system,
            "tools": self.tools,
            "messages": messages,
        }
        if final:
            params["tool_choice"] = {"type": "none"}
        if self.config["EFFORT"]:
            params["output_config"] = {"effort": self.config["EFFORT"]}
        if self.use_fallbacks:
            # If the model declines a request, the API re-runs it on a fallback model
            return self.client.beta.messages.stream(
                betas=["server-side-fallback-2026-07-01"], fallbacks="default", **params)
        return self.client.messages.stream(**params)

    def step(self, messages, final=False):
        while True:
            thinking_sent = False
            with self._stream(messages, final) as stream:
                for event in stream:
                    if event.type == "content_block_start" and event.content_block.type == "thinking":
                        if not thinking_sent:
                            thinking_sent = True
                            yield THINKING_EVENT
                    elif event.type == "content_block_delta" and event.delta.type == "text_delta":
                        yield {"type": "text", "text": event.delta.text}
                message = stream.get_final_message()

            if message.stop_reason == "pause_turn":
                messages.append({"role": "assistant", "content": message.content})
                continue

            text = "".join(b.text for b in message.content if b.type == "text")
            calls = []
            if message.stop_reason == "tool_use":
                calls = [ToolCall(b.id, b.name, b.input) for b in message.content if b.type == "tool_use"]
            return StepResult(text=text, tool_calls=calls,
                              refused=message.stop_reason == "refusal", raw=message)

    def add_tool_results(self, messages, step, results):
        # Keep the whole assistant turn (thinking + tool_use blocks) unchanged
        messages.append({"role": "assistant", "content": step.raw.content})
        messages.append({"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": call.id, "content": content, "is_error": is_error}
            for call, content, is_error in results
        ]})

    def add_round_limit_note(self, messages):
        if messages[-1]["role"] == "user" and isinstance(messages[-1]["content"], list):
            # Last turn holds the tool results; the note goes after them in the same turn
            messages[-1]["content"].append({"type": "text", "text": ROUND_LIMIT_NOTE})
        else:
            messages.append({"role": "user", "content": ROUND_LIMIT_NOTE})


class OpenAICompatibleBackend(Backend):
    def __init__(self, config):
        super().__init__(config)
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
        self.tools = [
            {"type": "function", "function": {
                "name": t["name"], "description": t["description"], "parameters": t["parameters"],
            }}
            for t in TOOLS
        ]

    def start(self, history, system):
        return [{"role": "system", "content": system}] + list(history)

    def step(self, messages, final=False):
        params = {"model": self.config["MODEL"], "messages": messages, "tools": self.tools, "stream": True}
        if final:
            params["tool_choice"] = "none"
        if self.config["MAX_TOKENS"]:
            params["max_tokens"] = self.config["MAX_TOKENS"]

        text, calls, thinking_sent, finish = [], {}, False, None
        for chunk in self.client.chat.completions.create(**params):
            if not chunk.choices:
                continue
            choice = chunk.choices[0]
            delta = choice.delta
            finish = choice.finish_reason or finish
            extra = delta.model_extra or {}
            if not thinking_sent and (extra.get("reasoning") or extra.get("reasoning_content")):
                thinking_sent = True
                yield THINKING_EVENT
            if delta.content:
                text.append(delta.content)
                yield {"type": "text", "text": delta.content}
            for tc in delta.tool_calls or []:
                call = calls.setdefault(tc.index, {"id": None, "name": "", "arguments": ""})
                call["id"] = tc.id or call["id"]
                if tc.function:
                    call["name"] = call["name"] or (tc.function.name or "")
                    call["arguments"] += tc.function.arguments or ""

        raw_calls = []
        for index, call in sorted(calls.items()):
            call["id"] = call["id"] or f"call_{index}"
            raw_calls.append(call)
        tool_calls = []
        for call in raw_calls:
            try:
                args = json.loads(call["arguments"] or "{}")
            except ValueError:
                args = None
            tool_calls.append(ToolCall(call["id"], call["name"], args))
        return StepResult(text="".join(text), tool_calls=tool_calls,
                          refused=finish == "content_filter", raw=raw_calls)

    def add_tool_results(self, messages, step, results):
        messages.append({
            "role": "assistant",
            "content": step.text or None,
            "tool_calls": [
                {"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": c["arguments"]}}
                for c in step.raw
            ],
        })
        for call, content, _ in results:
            messages.append({"role": "tool", "tool_call_id": call.id, "content": content})

    def add_round_limit_note(self, messages):
        messages.append({"role": "user", "content": ROUND_LIMIT_NOTE})


class OllamaBackend(Backend):
    '''Ollama's native /api/chat endpoint, which (unlike its OpenAI-compatible endpoint)
    honours the "think" flag and per-request options such as the context window.'''

    def __init__(self, config):
        super().__init__(config)
        import requests

        base = (config["BASE_URL"] or OLLAMA_DEFAULT_URL).rstrip("/")
        if base.endswith("/v1"):   # accept the OpenAI-compatible URL too
            base = base[:-3]
        self.url = base + "/api/chat"
        self.session = requests.Session()
        self.requests = requests
        self.tools = [
            {"type": "function", "function": {
                "name": t["name"], "description": t["description"], "parameters": t["parameters"],
            }}
            for t in TOOLS
        ]

    def start(self, history, system):
        return [{"role": "system", "content": system}] + list(history)

    def step(self, messages, final=False):
        payload = {
            "model": self.config["MODEL"],
            "messages": messages,
            "stream": True,
            "options": {"num_ctx": self.config["NUM_CTX"]},
            "keep_alive": self.config["KEEP_ALIVE"],
        }
        if not final:
            payload["tools"] = self.tools
        if self.config["THINK"] is not None:
            payload["think"] = bool(self.config["THINK"])
        if self.config["MAX_TOKENS"]:
            payload["options"]["num_predict"] = self.config["MAX_TOKENS"]

        try:
            response = self.session.post(self.url, json=payload, stream=True,
                                         timeout=(10, self.config["TIMEOUT"]))
        except self.requests.ConnectionError as e:
            raise ChatbotBackendError(f"Could not connect to Ollama at {self.url}. Is it running?") from e

        text, raw_calls, thinking_sent = [], [], False
        with response:
            if response.status_code != 200:
                try:
                    detail = response.json().get("error")
                except ValueError:
                    detail = response.text[:300]
                raise ChatbotBackendError(f"Ollama returned HTTP {response.status_code}: {detail}")
            for line in response.iter_lines():
                if not line:
                    continue
                chunk = json.loads(line)
                if chunk.get("error"):
                    raise ChatbotBackendError(f"Ollama error: {chunk['error']}")
                message = chunk.get("message") or {}
                if message.get("thinking") and not thinking_sent:
                    thinking_sent = True
                    yield THINKING_EVENT
                if message.get("content"):
                    text.append(message["content"])
                    yield {"type": "text", "text": message["content"]}
                raw_calls.extend(message.get("tool_calls") or [])
                if chunk.get("done"):
                    break

        tool_calls = []
        for i, call in enumerate(raw_calls):
            function = call.get("function") or {}
            args = function.get("arguments")
            if isinstance(args, str):
                try:
                    args = json.loads(args or "{}")
                except ValueError:
                    args = None
            tool_calls.append(ToolCall(call.get("id") or f"call_{i}", function.get("name", ""), args))
        return StepResult(text="".join(text), tool_calls=tool_calls, raw=raw_calls)

    def add_tool_results(self, messages, step, results):
        messages.append({"role": "assistant", "content": step.text, "tool_calls": step.raw})
        for call, content, _ in results:
            messages.append({"role": "tool", "tool_name": call.name, "content": content})

    def add_round_limit_note(self, messages):
        messages.append({"role": "user", "content": ROUND_LIMIT_NOTE})


BACKENDS = {
    "anthropic": AnthropicBackend,
    "ollama": OllamaBackend,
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


def stream(history, page_study=None):
    '''
    history: list of {"role": "user"|"assistant", "content": str}, oldest first,
    ending with the user's new question. page_study: id of the study whose page the
    user is on, so "this study" can refer to it (ignored unless it is a valid id).
    Yields progress events (see module docstring), ending with {"type": "done", "reply": markdown}.
    '''
    return get_backend().stream(history, page_study)


def ask(history, page_study=None):
    '''Non-streaming convenience wrapper: returns the assistant's Markdown reply.'''
    for event in stream(history, page_study):
        if event["type"] == "done":
            return event["reply"]
    return NO_ANSWER
