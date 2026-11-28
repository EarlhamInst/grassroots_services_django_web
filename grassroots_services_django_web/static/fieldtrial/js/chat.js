/*
 * Grassroots field trial chatbot client.
 *
 * Usage: GrassrootsChat.init(rootElement)
 * The root element needs data-endpoint and data-csrf attributes and must contain:
 *   .gr-chat-log      message list
 *   .gr-chat-form     form with a textarea.gr-chat-input and a button.gr-chat-send
 * Optional:
 *   .gr-chat-examples button   example questions (asked when clicked)
 *   .gr-chat-clear             starts a new conversation
 *
 * The conversation is kept in sessionStorage so it survives page navigation
 * and is shared between the popup and the full chat page.
 */
(function (window, document) {
    "use strict";

    var STORAGE_KEY = "grassroots-fieldtrial-chat";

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

    function init(root) {
        if (!root || root.dataset.grChatReady) return;
        root.dataset.grChatReady = "1";

        var log = root.querySelector(".gr-chat-log");
        var form = root.querySelector(".gr-chat-form");
        var input = root.querySelector(".gr-chat-input");
        var send = root.querySelector(".gr-chat-send");
        var examples = root.querySelector(".gr-chat-examples");
        var endpoint = root.dataset.endpoint;
        var csrf = root.dataset.csrf;
        var messages = loadHistory();
        var busy = false;

        function updateExamples() {
            if (examples) examples.style.display = messages.length ? "none" : "";
        }

        function render(role, text) {
            var div = document.createElement("div");
            div.className = "gr-chat-msg " + role;
            if (role === "assistant" && window.marked && window.DOMPurify) {
                div.innerHTML = window.DOMPurify.sanitize(window.marked.parse(text));
                div.querySelectorAll("a").forEach(function (a) {
                    a.target = "_blank";
                    a.rel = "noopener";
                });
            } else {
                div.textContent = text;
            }
            log.appendChild(div);
            log.scrollTop = log.scrollHeight;
            return div;
        }

        function renderAll() {
            log.innerHTML = "";
            messages.forEach(function (m) { render(m.role, m.content); });
            updateExamples();
        }

        function ask(question) {
            question = (question || "").trim();
            if (!question || busy) return;

            busy = true;
            send.disabled = true;
            messages.push({ role: "user", content: question });
            render("user", question);
            updateExamples();
            input.value = "";
            var pending = render("assistant pending", "Searching the field trial data…");

            fetch(endpoint, {
                method: "POST",
                headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
                body: JSON.stringify({ messages: messages })
            }).then(function (res) {
                return res.json().catch(function () { return {}; }).then(function (data) {
                    pending.remove();
                    if (res.ok && data.reply) {
                        messages.push({ role: "assistant", content: data.reply });
                        saveHistory(messages);
                        render("assistant", data.reply);
                    } else {
                        messages.pop();   // drop the unanswered question so the history stays valid
                        render("error", data.error || ("Request failed (" + res.status + ")"));
                    }
                });
            }).catch(function (e) {
                pending.remove();
                messages.pop();
                render("error", "Could not reach the server: " + e);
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
        input.addEventListener("keydown", function (e) {
            if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                ask(input.value);
            }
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
