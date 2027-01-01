/* کسمگز web chat UI.
 *
 * Security: every server/user string is escaped before rendering; the tiny
 * markdown renderer escapes HTML first and only then emits its own tags, and
 * links are restricted to http(s).
 */
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const state = {
    csrf: null,
    me: null,
    sending: false,
    conversationId: null,
  };

  // ---------------------------------------------------------------- helpers

  const escapeHtml = (text) =>
    String(text)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");

  const safeHref = (url) => {
    try {
      const parsed = new URL(url, window.location.origin);
      return ["http:", "https:"].includes(parsed.protocol) ? parsed.href : null;
    } catch {
      return null;
    }
  };

  const inline = (text) =>
    text
      .replace(/`([^`\n]+)`/g, (_m, code) => `<code>${code}</code>`)
      .replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>")
      .replace(/(^|\s)\*([^*\n]+)\*(?=\s|$)/g, "$1<em>$2</em>")
      .replace(/\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/g, (_m, label, url) => {
        const href = safeHref(url);
        return href
          ? `<a href="${href}" target="_blank" rel="noopener noreferrer">${label}</a>`
          : label;
      });

  /* Escape first, then format: user text can never inject markup. */
  const renderMarkdown = (raw) => {
    const escaped = escapeHtml(raw);
    return escaped
      .split(/```/)
      .map((part, index) => {
        if (index % 2 === 1) {
          return `<pre><code>${part.replace(/^\n/, "")}</code></pre>`;
        }
        return part
          .split(/\n{2,}/)
          .map((block) => {
            if (!block.trim()) return "";
            if (/^&gt;\s?/.test(block)) {
              return `<blockquote>${inline(block.replace(/^&gt;\s?/gm, ""))}</blockquote>`;
            }
            return `<p>${inline(block).replace(/\n/g, "<br>")}</p>`;
          })
          .join("");
      })
      .join("");
  };

  const formatTime = (iso) => {
    try {
      return new Date(iso).toLocaleTimeString("fa-IR", { hour: "2-digit", minute: "2-digit" });
    } catch {
      return "";
    }
  };

  const showError = (el, message) => {
    el.textContent = message || "";
    el.hidden = !message;
  };

  async function api(path, options = {}) {
    const headers = { ...(options.headers || {}) };
    if (state.csrf && options.method && options.method !== "GET") {
      headers["X-CSRF-Token"] = state.csrf;
    }
    if (options.body) headers["Content-Type"] = "application/json";
    const resp = await fetch(path, { credentials: "same-origin", ...options, headers });
    if (resp.status === 401) {
      showLogin();
      throw new Error("unauthorized");
    }
    let body = null;
    try {
      body = await resp.json();
    } catch {
      /* non-JSON error page */
    }
    if (!resp.ok) {
      const err = new Error((body && body.user_message) || "خطا در ارتباط با سرور");
      err.body = body;
      err.status = resp.status;
      throw err;
    }
    return body;
  }

  // ------------------------------------------------------------------ views

  function showLogin() {
    $("login-view").hidden = false;
    $("chat-view").hidden = true;
    renderTelegramWidget();
  }

  function showChat() {
    $("login-view").hidden = true;
    $("chat-view").hidden = false;
  }

  let widgetRendered = false;
  function renderTelegramWidget() {
    const host = $("telegram-widget");
    const username = (window.COSMAGZ && window.COSMAGZ.botUsername) || "";
    if (widgetRendered || host.children.length) return;
    if (!username) {
      const note = document.createElement("p");
      note.className = "muted";
      note.textContent = "ورود تلگرام در دسترس نیست (نام کاربری ربات تنظیم نشده است).";
      host.appendChild(note);
      return;
    }
    const script = document.createElement("script");
    script.async = true;
    script.src = "https://telegram.org/js/telegram-widget.js";
    script.setAttribute("data-telegram-login", username);
    script.setAttribute("data-size", "medium");
    // Telegram's widget expects an absolute URL here, not a path.
    script.setAttribute("data-auth-url", `${window.location.origin}/auth/telegram`);
    script.setAttribute("data-request-access", "write");
    host.appendChild(script);
    widgetRendered = true;

    // Telegram's script renders nothing when the page domain is not registered
    // for the bot (BotFather /setdomain). Offer the direct link instead.
    const fallback = $("login-fallback");
    $("login-fallback-link").href = `https://t.me/${username}`;
    window.setTimeout(() => {
      const iframe = host.querySelector("iframe");
      if (!iframe) fallback.hidden = false;
    }, 3000);
  }

  const TIER_FA = { FREE: "رایگان", PRO: "پرو", PLUS: "پلاس", ULTRA: "اولترا" };

  function renderUser() {
    const { user } = state.me;
    $("user-chip").textContent = user.first_name || user.username || "کاربر";
    $("tier-badge").textContent = TIER_FA[user.tier] || user.tier;
  }

  function renderQuota(quota) {
    const banner = $("quota-banner");
    if (!quota) {
      banner.hidden = true;
      return;
    }
    const burst = quota.burst || {};
    const monthly = quota.monthly || {};
    const windowHours = burst.window_hours || 5;
    banner.textContent =
      `مصرف این ${windowHours} ساعت: ${burst.requests || 0} درخواست • ماهانه: ${monthly.requests || 0}`;
    banner.hidden = false;
  }

  const isNearBottom = (el) => el.scrollHeight - el.scrollTop - el.clientHeight < 80;

  function appendMessage(role, text, sentAt) {
    const list = $("messages");
    const stick = isNearBottom(list);
    const div = document.createElement("div");
    div.className = `msg ${role === "bot" ? "bot" : "user"}`;
    div.innerHTML = renderMarkdown(text);
    if (sentAt) {
      const when = document.createElement("span");
      when.className = "when";
      when.textContent = formatTime(sentAt);
      div.appendChild(when);
    }
    list.appendChild(div);
    $("empty-state").hidden = true;
    // Only follow new content when the reader is already at the bottom.
    if (stick) list.scrollTop = list.scrollHeight;
    return div;
  }

  function appendTyping() {
    const list = $("messages");
    const stick = isNearBottom(list);
    const div = document.createElement("div");
    div.className = "msg bot typing";
    div.innerHTML = 'کسمگز در حال نوشتن<span class="dots"></span>';
    list.appendChild(div);
    if (stick) list.scrollTop = list.scrollHeight;
    return div;
  }

  async function loadConversations() {
    const rows = await api("/api/conversations");
    const nav = $("conversation-list");
    nav.innerHTML = "";
    rows.forEach((row) => {
      const item = document.createElement("button");
      item.type = "button";
      item.className = "conversation-item";
      item.setAttribute(
        "aria-current",
        row.id === state.conversationId ? "true" : "false"
      );
      const title = document.createElement("span");
      title.className = "title";
      title.textContent = row.title;
      item.appendChild(title);
      if (row.last_message_at) {
        const time = document.createElement("span");
        time.className = "time";
        time.textContent = formatTime(row.last_message_at);
        item.appendChild(time);
      }
      item.addEventListener("click", () => {
        state.conversationId = row.id;
        closeSidebar();
        loadConversations();
        loadMessages();
      });
      nav.appendChild(item);
    });
    if (!state.conversationId && rows.length) state.conversationId = rows[0].id;
  }

  async function loadMessages() {
    const rows = await api("/api/messages?limit=50");
    const list = $("messages");
    list.innerHTML = "";
    list.appendChild($("empty-state"));
    $("empty-state").hidden = rows.length > 0;
    rows.forEach((row) => appendMessage(row.role, row.text, row.sent_at));
    list.scrollTop = list.scrollHeight;
  }

  // ------------------------------------------------------------- sidebar

  function openSidebar() {
    $("sidebar").classList.add("open");
    $("sidebar-scrim").hidden = false;
    $("toggle-sidebar").setAttribute("aria-expanded", "true");
  }

  function closeSidebar() {
    $("sidebar").classList.remove("open");
    $("sidebar-scrim").hidden = true;
    $("toggle-sidebar").setAttribute("aria-expanded", "false");
  }

  // --------------------------------------------------------------- actions

  async function init() {
    try {
      state.me = await api("/api/me");
      state.csrf = state.me.csrf;
      showChat();
      renderUser();
      renderQuota(state.me.quota);
      await loadConversations();
      await loadMessages();
      $("input").focus();
    } catch (err) {
      if (err.message !== "unauthorized") {
        showLogin();
        showError($("login-error"), "اتصال به سرور برقرار نشد. دوباره تلاش کنید.");
      }
    }
  }

  async function sendMessage(event) {
    event.preventDefault();
    if (state.sending) return;
    const input = $("input");
    const text = input.value.trim();
    if (!text) return;

    state.sending = true;
    $("send").disabled = true;
    showError($("chat-error"), "");
    input.value = "";
    input.style.height = "auto";
    appendMessage("user", text, new Date().toISOString());
    const typing = appendTyping();
    const list = $("messages");
    list.scrollTop = list.scrollHeight;

    try {
      const body = await api("/api/messages", {
        method: "POST",
        body: JSON.stringify({ text }),
      });
      typing.remove();
      if (body.reply) appendMessage("bot", body.reply, new Date().toISOString());
      renderQuota(body.quota);
      loadConversations();
    } catch (err) {
      typing.remove();
      showError($("chat-error"), err.message);
    } finally {
      state.sending = false;
      $("send").disabled = false;
      input.focus();
    }
  }

  async function logout() {
    try {
      await api("/api/logout", { method: "POST" });
    } catch {
      /* session may already be gone */
    }
    location.reload();
  }

  function autoGrow() {
    const input = $("input");
    input.style.height = "auto";
    input.style.height = Math.min(input.scrollHeight, 180) + "px";
  }

  function startNewChat() {
    // v1 has one private conversation; clear the view and focus the composer.
    $("messages").innerHTML = "";
    $("empty-state").hidden = false;
    $("messages").appendChild($("empty-state"));
    closeSidebar();
    $("input").focus();
  }

  // ------------------------------------------------------------------ wire

  $("composer").addEventListener("submit", sendMessage);
  $("input").addEventListener("input", autoGrow);
  $("input").addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      $("composer").requestSubmit();
    }
  });
  $("logout").addEventListener("click", logout);
  $("toggle-sidebar").addEventListener("click", () => {
    const open = $("sidebar").classList.contains("open");
    open ? closeSidebar() : openSidebar();
  });
  $("sidebar-scrim").addEventListener("click", closeSidebar);
  $("new-chat").addEventListener("click", startNewChat);
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") closeSidebar();
  });

  init();
})();
