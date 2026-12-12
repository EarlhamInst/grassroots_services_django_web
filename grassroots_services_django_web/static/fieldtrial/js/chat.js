/*
 * Grassroots field trial chatbot client.
 *
 * Usage: GrassrootsChat.init(rootElement)
 * The root element needs data-endpoint and data-csrf attributes and must contain:
 *   .gr-chat-log      message list
 *   .gr-chat-form     form with a textarea.gr-chat-input and a button.gr-chat-send
 * Optional:
 *   data-study                 id of the study the page shows; otherwise taken from
 *                              /fieldtrial/study/<id> and /fieldtrial/plots/<id>... URLs,
 *                              so the assistant knows what "this study" means
 *   data-page-view             kind of study page, e.g. "plots"; otherwise "plots" on a
 *                              /fieldtrial/plots/<id> page with a #searchPlotsInput box.
 *                              On a plots page the assistant can highlight plots by typing
 *                              into that search box for the user ("page_action" events).
 *   .gr-chat-examples button   example questions (asked when clicked)
 *   .gr-chat-clear             starts a new conversation
 *   a.gr-chat-fullpage         opens the full chat page in a new tab, taking the conversation,
 *                              question history, unsent text and current study with it
 *   .gr-chat-context           (full page) says which study "this study" refers to
 *
 * The conversation is kept in sessionStorage so it survives page navigation
 * and is shared between the popup and the full chat page.
 *
 * Up/Down in the question box step through previously asked questions (when the
 * cursor is on the first/last line), so an earlier question can be edited and re-asked.
 */
(function (window, document) {
    "use strict";

    var STORAGE_KEY = "grassroots-fieldtrial-chat";
    var ASKED_KEY = "grassroots-fieldtrial-chat-asked";
    var MAX_ASKED = 50;
    var STUDY_KEY = "grassroots-fieldtrial-chat-study";        // full page: study handed over by the popup
    var HANDOFF_PREFIX = "grassroots-fieldtrial-chat-handoff:";
    var HANDOFF_MAX_AGE = 5 * 60 * 1000;

    function sessionGet(key) {
        try { return window.sessionStorage.getItem(key); } catch (e) { return null; }
    }

    function sessionSet(key, value) {
        try { window.sessionStorage.setItem(key, value); } catch (e) { /* storage unavailable */ }
    }

    /*
     * A new tab does not get this tab's sessionStorage, so "open in a full page" leaves the
     * popup's state in localStorage under a one-time key named in the new page's URL.
     * The full page takes it (and deletes it) before reading its own sessionStorage.
     */
    function saveHandoff(state) {
        try {
            var key = Date.now().toString(36) + Math.random().toString(36).slice(2, 10);
            state.created = Date.now();
            window.localStorage.setItem(HANDOFF_PREFIX + key, JSON.stringify(state));
            return key;
        } catch (e) {
            return null;
        }
    }

    function takeHandoff() {
        var state = null;
        try {
            var url = new URL(window.location.href);
            var key = url.searchParams.get("handoff");
            // tidy up any handoffs that were never collected
            for (var i = window.localStorage.length - 1; i >= 0; i--) {
                var name = window.localStorage.key(i);
                if (name && name.indexOf(HANDOFF_PREFIX) === 0 && name !== HANDOFF_PREFIX + key) {
                    var old = JSON.parse(window.localStorage.getItem(name) || "{}");
                    if (!(Date.now() - old.created < HANDOFF_MAX_AGE)) window.localStorage.removeItem(name);
                }
            }
            if (!key) return null;
            state = JSON.parse(window.localStorage.getItem(HANDOFF_PREFIX + key) || "null");
            window.localStorage.removeItem(HANDOFF_PREFIX + key);
            url.searchParams.delete("handoff");
            window.history.replaceState(null, "", url.pathname + url.search + url.hash);
        } catch (e) {
            return null;
        }
        if (!state || !(Date.now() - state.created < HANDOFF_MAX_AGE)) return null;
        if (Array.isArray(state.messages)) sessionSet(STORAGE_KEY, JSON.stringify(state.messages));
        if (Array.isArray(state.asked)) sessionSet(ASKED_KEY, JSON.stringify(state.asked.slice(-MAX_ASKED)));
        if (typeof state.study === "string" && /^[0-9a-fA-F]{24}$/.test(state.study)) sessionSet(STUDY_KEY, state.study);
        return state;
    }

    /* Questions asked so far, oldest first; kept when a new conversation is started */
    function loadAsked() {
        try {
            var saved = JSON.parse(window.sessionStorage.getItem(ASKED_KEY) || "[]");
            return Array.isArray(saved) ? saved.filter(function (q) { return typeof q === "string"; }) : [];
        } catch (e) {
            return [];
        }
    }

    function rememberAsked(question) {
        var asked = loadAsked().filter(function (q) { return q !== question; });
        asked.push(question);
        try {
            window.sessionStorage.setItem(ASKED_KEY, JSON.stringify(asked.slice(-MAX_ASKED)));
        } catch (e) { /* storage unavailable */ }
    }

    function loadHistory() {
        try {
            var saved = JSON.parse(window.sessionStorage.getItem(STORAGE_KEY) || "[]");
            return Array.isArray(saved) ? saved : [];
        } catch (e) {
            return [];
        }
    }

    function saveHistory(messages) {
        try {
            window.sessionStorage.setItem(STORAGE_KEY, JSON.stringify(messages));
        } catch (e) { /* storage unavailable: history just won't persist */ }
    }

    /* The study the current page is about, if any */
    function pageStudy(root) {
        if (root.dataset.study) return root.dataset.study;
        var m = window.location.pathname.match(/\/fieldtrial\/(?:study|plots)\/([0-9a-fA-F]{24})(?:[\/?#]|$)/);
        if (m) return m[1];
        // the full chat page keeps the study it was opened from
        return root.hasAttribute("data-gr-chat") ? sessionGet(STUDY_KEY) : null;
    }

    /* The kind of study page, which lets the assistant act on it */
    function pageView(root) {
        if (root.dataset.pageView) return root.dataset.pageView;
        if (/\/fieldtrial\/plots\/[0-9a-fA-F]{24}\/?$/.test(window.location.pathname)
                && document.getElementById("searchPlotsInput")) {
            return "plots";
        }
        return null;
    }

    /* Carry out something the assistant asked the page to do */
    function pageAction(event) {
        if (event.action === "search_plots") {
            // the same as typing into the plots page's search box, whose keyup handler highlights the plots
            var box = document.getElementById("searchPlotsInput");
            if (!box) return;
            box.value = event.text || "";
            box.dispatchEvent(new KeyboardEvent("keyup", { bubbles: true }));
            var layout = document.getElementById("plot") || document.getElementById("plots");
            if (layout && event.text) layout.scrollIntoView({ behavior: "smooth", block: "center" });
        }
    }

    function init(root) {
        if (!root || root.dataset.grChatReady) return;
        root.dataset.grChatReady = "1";
        var handoff = root.hasAttribute("data-gr-chat") ? takeHandoff() : null;

        var log = root.querySelector(".gr-chat-log");
        var form = root.querySelector(".gr-chat-form");
        var input = root.querySelector(".gr-chat-input");
        var send = root.querySelector(".gr-chat-send");
        var examples = root.querySelector(".gr-chat-examples");
        var endpoint = root.dataset.endpoint;
        var csrf = root.dataset.csrf;
        var study = pageStudy(root);
        var view = study ? pageView(root) : null;
        var context = root.querySelector(".gr-chat-context");
        if (context && study) {
            context.innerHTML = 'Questions about &ldquo;this study&rdquo; refer to <a href="/fieldtrial/study/'
                + study + '">the study you were viewing</a>.';
            context.hidden = false;
        }
        var messages = loadHistory();
        var busy = false;
        var recall = null;   // while stepping through earlier questions: {list, index, draft}

        function updateExamples() {
            if (examples) examples.style.display = messages.length ? "none" : "";
        }

        /* While an answer streams, hide the [[TABLE_n]] placeholders the server fills in with
           ready-made tables in the final reply (chatbot.TableStore), including one that has only
           partly arrived at the end of the text. */
        var TABLE_PLACEHOLDER = /\[\[\s*TABLE_\d+\s*\]\]/g;
        var PARTIAL_TABLE_PLACEHOLDER = /\[\[(?:\s*T(?:A(?:B(?:L(?:E(?:_\d*)?)?)?)?)?)?\s*\]?$/;

        function hideTablePlaceholders(text) {
            return text.replace(TABLE_PLACEHOLDER, "").replace(PARTIAL_TABLE_PLACEHOLDER, "");
        }

        function setMarkdown(el, text) {
            if (window.marked && window.DOMPurify) {
                el.innerHTML = window.DOMPurify.sanitize(window.marked.parse(text));
                el.querySelectorAll("a").forEach(function (a) {
                    a.target = "_blank";
                    a.rel = "noopener";
                });
            } else {
                el.textContent = text;
            }
        }

        function nearBottom() {
            return log.scrollHeight - log.scrollTop - log.clientHeight < 60;
        }

        function render(role, text) {
            var div = document.createElement("div");
            div.className = "gr-chat-msg " + role;
            if (role === "assistant") {
                setMarkdown(div, text);
            } else {
                div.textContent = text;
            }
            log.appendChild(div);
            log.scrollTop = log.scrollHeight;
            return div;
        }

        /* An assistant reply that is still being worked on: progress steps, a current
           activity line ("Thinking…") and the answer as it streams in. */
        function createPending() {
            var div = document.createElement("div");
            div.className = "gr-chat-msg assistant working";
            div.innerHTML =
                '<div class="gr-chat-steps"></div>' +
                '<div class="gr-chat-activity"><span class="gr-chat-spinner" aria-hidden="true"></span>' +
                '<span class="gr-chat-activity-text"></span></div>' +
                '<div class="gr-chat-answer"></div>';
            var steps = div.querySelector(".gr-chat-steps");
            var activity = div.querySelector(".gr-chat-activity");
            var activityText = div.querySelector(".gr-chat-activity-text");
            var answer = div.querySelector(".gr-chat-answer");
            var draft = "";
            var renderQueued = false;

            log.appendChild(div);
            log.scrollTop = log.scrollHeight;

            function setActivity(text) {
                activityText.textContent = text;
                activity.style.display = text ? "" : "none";
            }

            function renderDraft() {
                renderQueued = false;
                var stick = nearBottom();
                setMarkdown(answer, hideTablePlaceholders(draft));
                if (stick) log.scrollTop = log.scrollHeight;
            }

            setActivity("Thinking…");

            return {
                status: function (text) {
                    var step = document.createElement("div");
                    step.className = "gr-chat-step";
                    step.textContent = text;
                    steps.appendChild(step);
                    setActivity("");   // the newest step line (with its spinner) shows what is happening
                    steps.classList.add("active");
                    if (nearBottom()) log.scrollTop = log.scrollHeight;
                },
                thinking: function () {
                    if (!draft) {
                        steps.classList.remove("active");
                        setActivity("Thinking…");
                    }
                },
                text: function (chunk) {
                    if (!draft) {
                        steps.classList.remove("active");
                        setActivity("");
                    }
                    draft += chunk;
                    if (!renderQueued) {
                        renderQueued = true;
                        window.requestAnimationFrame(renderDraft);
                    }
                },
                discard: function () {
                    draft = "";
                    answer.innerHTML = "";
                    setActivity("Thinking…");
                },
                done: function (reply) {
                    draft = reply;
                    steps.classList.remove("active");
                    setActivity("");
                    setMarkdown(answer, reply);
                    div.classList.remove("working");
                    if (nearBottom()) log.scrollTop = log.scrollHeight;
                },
                remove: function () { div.remove(); }
            };
        }

        /* Read a newline-delimited JSON stream, calling onEvent for each event */
        function readEvents(res, onEvent) {
            var reader = res.body.getReader();
            var decoder = new TextDecoder();
            var buffer = "";

            function handleLines(final) {
                var lines = buffer.split("\n");
                buffer = final ? "" : lines.pop();
                lines.forEach(function (line) {
                    if (line.trim()) onEvent(JSON.parse(line));
                });
            }

            function pump() {
                return reader.read().then(function (result) {
                    if (result.done) {
                        buffer += decoder.decode();
                        handleLines(true);
                        return;
                    }
                    buffer += decoder.decode(result.value, { stream: true });
                    handleLines(false);
                    return pump();
                });
            }
            return pump();
        }

        function renderAll() {
            log.innerHTML = "";
            messages.forEach(function (m) { render(m.role, m.content); });
            updateExamples();
        }

        function requestBody() {
            var body = { messages: messages };
            if (study) body.page_study = study;
            if (view) body.page_view = view;
            return body;
        }

        function ask(question) {
            question = (question || "").trim();
            if (!question || busy) return;

            busy = true;
            send.disabled = true;
            recall = null;
            rememberAsked(question);
            messages.push({ role: "user", content: question });
            render("user", question);
            updateExamples();
            input.value = "";
            var pending = createPending();
            var answered = false;

            function fail(message) {
                pending.remove();
                messages.pop();   // drop the unanswered question so the history stays valid
                render("error", message);
            }

            fetch(endpoint, {
                method: "POST",
                headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
                body: JSON.stringify(requestBody())
            }).then(function (res) {
                var type = res.headers.get("Content-Type") || "";
                if (!res.ok || type.indexOf("ndjson") === -1 || !res.body) {
                    return res.json().catch(function () { return {}; }).then(function (data) {
                        fail(data.error || ("Request failed (" + res.status + ")"));
                    });
                }
                return readEvents(res, function (event) {
                    if (answered) return;
                    if (event.type === "status") {
                        pending.status(event.text);
                    } else if (event.type === "thinking") {
                        pending.thinking();
                    } else if (event.type === "text") {
                        pending.text(event.text);
                    } else if (event.type === "page_action") {
                        pageAction(event);
                    } else if (event.type === "discard") {
                        pending.discard();
                    } else if (event.type === "done") {
                        answered = true;
                        pending.done(event.reply);
                        messages.push({ role: "assistant", content: event.reply });
                        saveHistory(messages);
                    } else if (event.type === "error") {
                        answered = true;
                        fail(event.error);
                    }
                }).then(function () {
                    if (!answered) fail("The answer was cut off. Please try again.");
                });
            }).catch(function (e) {
                if (!answered) {
                    answered = true;
                    fail("Could not reach the server: " + e);
                }
            }).then(function () {
                busy = false;
                send.disabled = false;
                updateExamples();
                input.focus();
            });
        }

        form.addEventListener("submit", function (e) {
            e.preventDefault();
            ask(input.value);
        });
        function setInput(text) {
            input.value = text;
            input.setSelectionRange(text.length, text.length);
        }

        /* Step back (-1) or forward (+1) through earlier questions; returns false if there is nowhere to go */
        function stepRecall(direction) {
            if (!recall) {
                if (direction > 0) return false;
                var list = loadAsked();
                if (!list.length) return false;
                recall = { list: list, index: list.length, draft: input.value };
            }
            var index = recall.index + direction;
            if (index < 0 || index > recall.list.length) return false;
            recall.index = index;
            if (index === recall.list.length) {   // back past the newest question: restore what was being typed
                setInput(recall.draft);
                recall = null;
            } else {
                setInput(recall.list[index]);
            }
            return true;
        }

        input.addEventListener("keydown", function (e) {
            if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                ask(input.value);
                return;
            }
            if ((e.key !== "ArrowUp" && e.key !== "ArrowDown") || e.shiftKey || e.altKey || e.ctrlKey || e.metaKey) return;
            var before = input.value.slice(0, input.selectionStart);
            var after = input.value.slice(input.selectionEnd);
            // only when the cursor is on the first (Up) or last (Down) line, so multi-line editing still works
            if (e.key === "ArrowUp" ? before.indexOf("\n") !== -1 : after.indexOf("\n") !== -1) return;
            if (stepRecall(e.key === "ArrowUp" ? -1 : 1)) e.preventDefault();
        });
        input.addEventListener("input", function () {
            recall = null;   // an edited question becomes the new draft
        });
        if (examples) {
            examples.querySelectorAll("button").forEach(function (b) {
                b.addEventListener("click", function () { ask(b.textContent); });
            });
        }
        root.querySelectorAll(".gr-chat-clear").forEach(function (b) {
            b.addEventListener("click", function () {
                if (busy) return;
                messages = [];
                saveHistory(messages);
                renderAll();
                input.focus();
            });
        });

        root.querySelectorAll("a.gr-chat-fullpage").forEach(function (a) {
            a.addEventListener("click", function (e) {
                var key = saveHandoff({
                    messages: messages,     // finished turns only; an answer still being written is left behind
                    asked: loadAsked(),
                    draft: input.value,
                    study: study
                });
                if (!key) return;          // no localStorage: just open the page
                e.preventDefault();
                var url = new URL(a.href, window.location.href);
                url.searchParams.set("handoff", key);
                window.open(url.toString(), "_blank", "noopener");
            });
        });

        if (handoff && typeof handoff.draft === "string") input.value = handoff.draft;
        renderAll();
        return { ask: ask, focus: function () { input.focus(); } };
    }

    /* Popup: a launcher button that opens/closes a panel containing a chat root */
    function initPopup(container) {
        var launcher = container.querySelector(".gr-chat-launcher");
        var panel = container.querySelector(".gr-chat-panel");
        var chat = init(panel);

        function setOpen(open) {
            panel.hidden = !open;
            launcher.setAttribute("aria-expanded", open ? "true" : "false");
            container.classList.toggle("open", open);
            if (open) {
                var log = panel.querySelector(".gr-chat-log");
                log.scrollTop = log.scrollHeight;
                chat.focus();
            }
        }

        launcher.addEventListener("click", function () { setOpen(panel.hidden); });
        container.querySelectorAll(".gr-chat-close").forEach(function (b) {
            b.addEventListener("click", function () { setOpen(false); launcher.focus(); });
        });
        panel.addEventListener("keydown", function (e) {
            if (e.key === "Escape") { setOpen(false); launcher.focus(); }
        });
    }

    window.GrassrootsChat = { init: init, initPopup: initPopup };

    document.addEventListener("DOMContentLoaded", function () {
        document.querySelectorAll("[data-gr-chat]").forEach(function (el) { init(el); });
        document.querySelectorAll("[data-gr-chat-popup]").forEach(function (el) { initPopup(el); });
    });
})(window, document);
