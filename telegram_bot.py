# -*- coding: utf-8 -*-
"""بوت تيليجرام لأداة الثقافة المالية و Qureo (يعمل بدون مكتبات خارجية).

يعتمد على مكتبات Python القياسية فقط (urllib + json + threading)
ويستخدم محركات الحل الموجودة في server.py مباشرة.
يعمل على Pydroid 3 و Termux وأي نظام يدعم Python 3.
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request

APP_DIR = os.path.dirname(os.path.abspath(__file__))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

import server  # noqa: E402

# تهيئة توجيه المخرجات بنفس آلية server.py حتى تُسجَّل رسائل كل حساب في جلسته
server._ORIGINAL_STDOUT = sys.stdout
sys.stdout = server._StdoutSink()

TOKEN_FILE = os.path.join(APP_DIR, ".telegram_bot_token")

_sessions_lock = threading.RLock()
_chat_sessions: dict[int, dict] = {}
_chat_states: dict[int, dict] = {}
_live_watchers: dict[int, threading.Event] = {}


def _out():
    return sys.__stdout__ or sys.stdout


def _get_chat_session(chat_id: int) -> dict:
    with _sessions_lock:
        sess = _chat_sessions.get(chat_id)
        if sess is None:
            sess = {
                "id": f"tg-{chat_id}",
                "accounts": [],
                "stop_all": threading.Event(),
                "last_seen": time.time(),
            }
            _chat_sessions[chat_id] = sess
        else:
            sess["last_seen"] = time.time()
        return sess


def _get_chat_state(chat_id: int) -> dict:
    with _sessions_lock:
        st = _chat_states.get(chat_id)
        if st is None:
            st = {
                "turbo": True,
                "pending_job": None,
            }
            _chat_states[chat_id] = st
        return st


# ---------------------------------------------------------------------------
# عميل Telegram Bot API (مكتبات قياسية فقط)
# ---------------------------------------------------------------------------


class TelegramClient:
    def __init__(self, token: str) -> None:
        self.token = token.strip()
        self.base_url = f"https://api.telegram.org/bot{self.token}"

    def call(self, method: str, payload: dict | None = None, timeout: int = 35) -> dict:
        url = f"{self.base_url}/{method}"
        data = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", "replace")
                return json.loads(raw)
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")
            try:
                parsed = json.loads(body)
            except Exception:
                parsed = {"ok": False, "description": body or str(exc)}
            return parsed
        except Exception as exc:
            return {"ok": False, "description": str(exc)}

    def get_updates(self, offset: int | None = None, timeout: int = 25) -> list[dict]:
        payload: dict = {"timeout": timeout, "allowed_updates": ["message", "callback_query"]}
        if offset is not None:
            payload["offset"] = offset
        res = self.call("getUpdates", payload, timeout=timeout + 10)
        if not res.get("ok"):
            desc = str(res.get("description") or "")
            if desc:
                _out().write(f"[TG] getUpdates error: {desc}\n")
                _out().flush()
            time.sleep(2.0)
            return []
        return res.get("result") or []

    def send_message(
        self,
        chat_id: int,
        text: str,
        reply_markup: dict | None = None,
    ) -> dict | None:
        payload: dict = {
            "chat_id": chat_id,
            "text": text[:4096],
            "disable_web_page_preview": True,
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        res = self.call("sendMessage", payload, timeout=15)
        if res.get("ok"):
            return res.get("result")
        return None

    def edit_message(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        reply_markup: dict | None = None,
    ) -> bool:
        payload: dict = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text[:4096],
            "disable_web_page_preview": True,
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        res = self.call("editMessageText", payload, timeout=15)
        if res.get("ok"):
            return True
        desc = str(res.get("description") or "")
        if "message is not modified" in desc.lower():
            return True
        params = res.get("parameters") or {}
        retry_after = params.get("retry_after")
        if retry_after:
            time.sleep(min(float(retry_after), 10.0))
        return False

    def answer_callback(self, callback_id: str, text: str = "") -> None:
        payload: dict = {"callback_query_id": callback_id}
        if text:
            payload["text"] = text[:180]
        self.call("answerCallbackQuery", payload, timeout=10)


# ---------------------------------------------------------------------------
# بناء القوائم وتنسيق الحالة
# ---------------------------------------------------------------------------


def _main_menu_keyboard(chat_id: int) -> dict:
    st = _get_chat_state(chat_id)
    turbo_label = "⚡ وضع التوربو: مفعّل" if st["turbo"] else "🐢 وضع التوربو: عادي"
    return {
        "inline_keyboard": [
            [
                {"text": "💰 الثقافة المالية (عربي)", "callback_data": "job:spx:7"},
                {"text": "💰 Financial Literacy (لغات)", "callback_data": "job:spx:3"},
            ],
            [
                {"text": "🐍 Qureo Python", "callback_data": "job:qureo:py"},
                {"text": "🟨 Qureo JavaScript", "callback_data": "job:qureo:js"},
            ],
            [
                {"text": "🔥 Qureo (Python + JS)", "callback_data": "job:qureo:both"},
            ],
            [
                {"text": "⚡ Qureo JS الخيار 2 (عربي)", "callback_data": "job:qureo2:ar"},
                {"text": "⚡ Qureo JS الخيار 2 (لغات)", "callback_data": "job:qureo2:en"},
            ],
            [
                {"text": turbo_label, "callback_data": "toggle:turbo"},
            ],
            [
                {"text": "📊 حالة العمليات", "callback_data": "act:status"},
                {"text": "⏹️ إيقاف الكل", "callback_data": "act:stop"},
            ],
        ]
    }


def _status_keyboard(has_running: bool) -> dict:
    row1 = [{"text": "🔄 تحديث", "callback_data": "act:status"}]
    if has_running:
        row1.append({"text": "⏹️ إيقاف الكل", "callback_data": "act:stop"})
    else:
        row1.append({"text": "🗑️ مسح المنتهية", "callback_data": "act:clear"})
    return {
        "inline_keyboard": [
            row1,
            [
                {"text": "📋 عرض السجل", "callback_data": "act:logs"},
                {"text": "🏠 القائمة الرئيسية", "callback_data": "act:menu"},
            ],
        ]
    }


def _progress_bar(done: int, total: int, width: int = 10) -> str:
    if total <= 0:
        return "░" * width
    ratio = max(0.0, min(1.0, done / total))
    filled = int(round(ratio * width))
    return ("█" * filled) + ("░" * (width - filled))


def _format_status(session: dict) -> tuple[str, bool]:
    server._prune_dead_accounts(session)
    with server._state_lock:
        accounts = list(session["accounts"])

    if not accounts:
        return "📭 لا توجد عمليات حالياً.\nاضغط على أحد الخيارات من القائمة للبدء.", False

    running_count = sum(1 for a in accounts if a["running"])
    done_count = sum(1 for a in accounts if a["finished"] and a["success"])
    fail_count = sum(1 for a in accounts if a["finished"] and not a["success"])

    lines = [
        f"📊 حالة العمليات ({len(accounts)} إجمالي | 🔄 جاري: {running_count} | ✅ نجح: {done_count} | ❌ توقف/فشل: {fail_count})",
        "",
    ]

    for acc in accounts[:15]:
        with server._state_lock:
            code = acc["code"]
            detail = acc["detail"]
            phase = acc["phase"]
            running = acc["running"]
            finished = acc["finished"]
            success = acc["success"]
            msg = acc["message"]
            done = int(acc["done"] or 0)
            total = int(acc["total"] or 0)
            title = acc["title"]
            logs = list(acc["logs"])

        if running:
            icon = "🔄"
        elif success:
            icon = "✅"
        else:
            icon = "❌"

        lines.append(f"{icon} الكود: {code} — {detail}")
        lines.append(f"   الحالة: {phase}")
        if total > 0:
            pct = int((done / total) * 100)
            bar = _progress_bar(done, total)
            lines.append(f"   التقدم: [{bar}] {done}/{total} ({pct}%)")
        if title:
            lines.append(f"   الدرس: {title[:60]}")
        if finished and msg:
            lines.append(f"   النتيجة: {msg[:120]}")
        elif logs:
            last_log = logs[-1]["text"]
            lines.append(f"   آخر سجل: {last_log[:90]}")
        lines.append("")

    if len(accounts) > 15:
        lines.append(f"... و {len(accounts) - 15} حسابات أخرى.")

    return "\n".join(lines).strip(), running_count > 0


def _format_logs(session: dict) -> str:
    with server._state_lock:
        accounts = list(session["accounts"])

    if not accounts:
        return "📭 لا توجد سجلات لعرضها."

    chunks = []
    for acc in accounts[:8]:
        with server._state_lock:
            code = acc["code"]
            detail = acc["detail"]
            logs = [entry["text"] for entry in acc["logs"][-8:]]
        header = f"📌 {code} ({detail}):"
        body = "\n".join(f"  • {line}" for line in logs) if logs else "  (لا توجد سجلات بعد)"
        chunks.append(f"{header}\n{body}")

    text = "\n\n".join(chunks)
    if len(text) > 3900:
        text = text[:3900] + "\n..."
    return text


# ---------------------------------------------------------------------------
# تحليل الحسابات وتشغيل المهام + التحديث المباشر
# ---------------------------------------------------------------------------


_LINE_SPLIT_RE = re.compile(r"[\s,:;|]+")


def _parse_accounts_text(text: str) -> list[tuple[str, str]]:
    items = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("/"):
            continue
        parts = _LINE_SPLIT_RE.split(line, maxsplit=1)
        if len(parts) == 2:
            code, password = parts[0].strip(), parts[1].strip()
            if code and password:
                items.append({"code": code, "password": password})
    return server._normalize_accounts(items)


def _build_plan(job_spec: dict, turbo: bool) -> list[dict]:
    mode = job_spec["mode"]
    if mode == "spx":
        return [{"mode": "spx", "subject": job_spec["subject"], "turbo": turbo}]
    if mode == "qureo2":
        return [
            {
                "mode": "qureo2",
                "courses": ["JavaScript"],
                "lang": job_spec["lang"],
                "turbo": turbo,
            }
        ]
    return [{"mode": "qureo", "courses": job_spec["courses"], "turbo": turbo}]


def _job_label(job_spec: dict) -> str:
    mode = job_spec["mode"]
    if mode == "spx":
        return "الثقافة المالية (عربي)" if job_spec["subject"] == "7" else "Financial Literacy (لغات)"
    if mode == "qureo2":
        lang = "عربي" if job_spec["lang"] == "ar" else "لغات"
        return f"Qureo JS الخيار 2 ({lang})"
    return "Qureo: " + " + ".join(job_spec["courses"])


def _start_live_watcher(client: TelegramClient, chat_id: int, message_id: int, session: dict) -> None:
    with _sessions_lock:
        old_stop = _live_watchers.get(chat_id)
        if old_stop is not None:
            old_stop.set()
        stop_event = threading.Event()
        _live_watchers[chat_id] = stop_event

    def _watch() -> None:
        last_text = ""
        while not stop_event.is_set():
            time.sleep(2.5)
            if stop_event.is_set():
                break
            text, has_running = _format_status(session)
            if text != last_text or not has_running:
                client.edit_message(
                    chat_id,
                    message_id,
                    text,
                    reply_markup=_status_keyboard(has_running),
                )
                last_text = text
            if not has_running:
                break

    threading.Thread(target=_watch, name=f"tg-watch-{chat_id}", daemon=True).start()


def _stop_session(session: dict) -> int:
    session["stop_all"].set()
    stopped = 0
    with server._state_lock:
        for acc in session["accounts"]:
            if acc["running"]:
                acc["_stop_event"].set()
                if acc["phase"] == "في قائمة الانتظار...":
                    acc["running"] = False
                    acc["finished"] = True
                    acc["success"] = False
                    acc["message"] = "أُوقف قبل البدء."
                    acc["phase"] = "متوقّف"
                stopped += 1
    return stopped


def _clear_finished(session: dict) -> int:
    with server._state_lock:
        before = len(session["accounts"])
        session["accounts"] = [acc for acc in session["accounts"] if acc["running"]]
        return before - len(session["accounts"])


# ---------------------------------------------------------------------------
# معالجة الرسائل والأزرار
# ---------------------------------------------------------------------------


def _send_menu(client: TelegramClient, chat_id: int, prefix: str = "") -> None:
    header = (
        "🤖 أهلاً بك في بوت Qureo & الثقافة المالية!\n"
        "اختر المادة أو المسار المطلوب بالأسفل، ثم أرسل الكود وكلمة المرور."
    )
    text = f"{prefix}\n\n{header}" if prefix else header
    client.send_message(chat_id, text, reply_markup=_main_menu_keyboard(chat_id))


def _handle_callback(client: TelegramClient, cb: dict) -> None:
    cb_id = cb["id"]
    msg = cb.get("message") or {}
    chat_id = (msg.get("chat") or {}).get("id")
    message_id = msg.get("message_id")
    data = str(cb.get("data") or "")
    if not chat_id:
        client.answer_callback(cb_id)
        return

    session = _get_chat_session(chat_id)
    state = _get_chat_state(chat_id)

    if data == "toggle:turbo":
        state["turbo"] = not state["turbo"]
        label = "تم تفعيل وضع التوربو ⚡" if state["turbo"] else "تم التحويل للوضع العادي 🐢"
        client.answer_callback(cb_id, label)
        if message_id:
            client.edit_message(
                chat_id,
                message_id,
                "🤖 اختر المادة أو المسار المطلوب:",
                reply_markup=_main_menu_keyboard(chat_id),
            )
        return

    if data.startswith("job:"):
        parts = data.split(":")
        mode = parts[1]
        arg = parts[2]
        if mode == "spx":
            job_spec = {"mode": "spx", "subject": arg}
        elif mode == "qureo2":
            job_spec = {"mode": "qureo2", "lang": arg}
        else:
            courses = (
                ["Python"]
                if arg == "py"
                else ["JavaScript"]
                if arg == "js"
                else ["Python", "JavaScript"]
            )
            job_spec = {"mode": "qureo", "courses": courses}

        state["pending_job"] = job_spec
        client.answer_callback(cb_id, f"تم اختيار: {_job_label(job_spec)}")
        turbo_txt = "مفعّل ⚡" if state["turbo"] else "عادي 🐢"
        client.send_message(
            chat_id,
            f"✅ المسار المختار: {_job_label(job_spec)} (التوربو: {turbo_txt})\n\n"
            "📩 أرسل الآن الكود وكلمة المرور بهذا الشكل:\n"
            "`الكود:كلمة_المرور`\n"
            "أو افصل بينهما بمسافة.\n\n"
            f"💡 يمكنك إرسال عدة حسابات (كل حساب في سطر) حتى {server.MAX_ACCOUNTS} حساباً في المرة الواحدة.",
        )
        return

    if data == "act:status":
        client.answer_callback(cb_id)
        text, has_running = _format_status(session)
        if message_id:
            client.edit_message(chat_id, message_id, text, reply_markup=_status_keyboard(has_running))
        else:
            sent = client.send_message(chat_id, text, reply_markup=_status_keyboard(has_running))
            if sent and has_running:
                _start_live_watcher(client, chat_id, sent["message_id"], session)
        return

    if data == "act:stop":
        count = _stop_session(session)
        client.answer_callback(cb_id, f"تم إيقاف {count} عملية")
        text, has_running = _format_status(session)
        if message_id:
            client.edit_message(chat_id, message_id, text, reply_markup=_status_keyboard(has_running))
        return

    if data == "act:clear":
        removed = _clear_finished(session)
        client.answer_callback(cb_id, f"تم مسح {removed} عملية منتهية")
        text, has_running = _format_status(session)
        if message_id:
            client.edit_message(chat_id, message_id, text, reply_markup=_status_keyboard(has_running))
        return

    if data == "act:logs":
        client.answer_callback(cb_id)
        client.send_message(chat_id, _format_logs(session))
        return

    if data == "act:menu":
        client.answer_callback(cb_id)
        _send_menu(client, chat_id)
        return

    client.answer_callback(cb_id)


def _handle_message(client: TelegramClient, msg: dict) -> None:
    chat = msg.get("chat") or {}
    chat_id = chat.get("id")
    text = str(msg.get("text") or "").strip()
    if not chat_id or not text:
        return

    session = _get_chat_session(chat_id)
    state = _get_chat_state(chat_id)
    cmd = text.split()[0].lower()

    if cmd in ("/start", "/menu"):
        state["pending_job"] = None
        _send_menu(client, chat_id)
        return

    if cmd == "/help":
        client.send_message(
            chat_id,
            "📖 طريقة الاستخدام:\n"
            "1) أرسل /start واختر المادة أو المسار.\n"
            "2) أرسل الكود وكلمة المرور (مثلاً: 123456:pass123).\n"
            "3) سيتابع البوت التقدم تلقائياً في رسالة حية.\n\n"
            "الأوامر:\n"
            "/start — القائمة الرئيسية\n"
            "/status — حالة العمليات الجارية\n"
            "/stop — إيقاف جميع العمليات\n"
            "/logs — عرض آخر السجلات",
        )
        return

    if cmd == "/status":
        status_text, has_running = _format_status(session)
        sent = client.send_message(chat_id, status_text, reply_markup=_status_keyboard(has_running))
        if sent and has_running:
            _start_live_watcher(client, chat_id, sent["message_id"], session)
        return

    if cmd == "/stop":
        count = _stop_session(session)
        client.send_message(chat_id, f"⏹️ تم إرسال أمر الإيقاف لـ {count} عملية.")
        return

    if cmd == "/logs":
        client.send_message(chat_id, _format_logs(session))
        return

    # محاولة قراءة الحسابات المرسلة
    accounts = _parse_accounts_text(text)
    if not accounts:
        client.send_message(
            chat_id,
            "⚠️ لم أفهم الرسالة.\n"
            "اختر مساراً من /start أو أرسل الحساب بصيغة:\n"
            "الكود:كلمة_المرور",
        )
        return

    if len(accounts) > server.MAX_ACCOUNTS:
        client.send_message(
            chat_id,
            f"⚠️ الحد الأقصى للحسابات في الطلب الواحد هو {server.MAX_ACCOUNTS}.",
        )
        return

    pending = state.get("pending_job")
    if not pending:
        client.send_message(
            chat_id,
            "⚠️ اختر المادة أو المسار أولاً من القائمة ثم أعد إرسال الحساب:",
            reply_markup=_main_menu_keyboard(chat_id),
        )
        return

    plan = _build_plan(pending, bool(state["turbo"]))
    ok, result_msg = server._start(session, plan, accounts)
    if not ok:
        client.send_message(chat_id, f"⚠️ {result_msg}")
        return

    status_text, has_running = _format_status(session)
    sent = client.send_message(
        chat_id,
        f"🚀 {result_msg}\n\n{status_text}",
        reply_markup=_status_keyboard(has_running),
    )
    if sent and has_running:
        _start_live_watcher(client, chat_id, sent["message_id"], session)


# ---------------------------------------------------------------------------
# نقطة التشغيل الرئيسية
# ---------------------------------------------------------------------------


def _resolve_token() -> str:
    env_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if env_token:
        return env_token
    if os.path.isfile(TOKEN_FILE):
        try:
            with open(TOKEN_FILE, "r", encoding="utf-8") as fh:
                saved = fh.read().strip()
                if saved:
                    return saved
        except OSError:
            pass

    out = _out()
    out.write("=" * 55 + "\n")
    out.write("   🤖 إعداد بوت تيليجرام QureoSolver\n")
    out.write("=" * 55 + "\n")
    out.write("🔑 أدخل توكن البوت من @BotFather:\n")
    out.flush()
    token = input("BOT_TOKEN: ").strip()
    if token:
        try:
            with open(TOKEN_FILE, "w", encoding="utf-8") as fh:
                fh.write(token)
        except OSError:
            pass
    return token


def _start_health_server_if_port() -> None:
    """يشغّل منفذ فحص صحة بسيط فقط إذا وفّرت منصة الاستضافة متغير PORT."""
    raw_port = os.environ.get("PORT", "").strip()
    if not raw_port:
        return
    try:
        port = int(raw_port)
    except ValueError:
        return

    from http.server import BaseHTTPRequestHandler, HTTPServer

    class _HealthHandler(BaseHTTPRequestHandler):
        def log_message(self, _format, *_args):
            return

        def do_GET(self):
            body = b'{"ok": true, "service": "qureo-telegram-bot"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def _serve() -> None:
        try:
            HTTPServer(("0.0.0.0", port), _HealthHandler).serve_forever()
        except Exception:
            pass

    threading.Thread(target=_serve, name="tg-health", daemon=True).start()


def main() -> None:
    out = _out()
    _start_health_server_if_port()
    token = _resolve_token()
    if not token:
        out.write("❌ لم يتم إدخال توكن البوت.\n")
        out.flush()
        raise SystemExit(1)

    client = TelegramClient(token)
    me = client.call("getMe", timeout=15)
    if not me.get("ok"):
        out.write(f"❌ توكن البوت غير صالح أو تعذّر الاتصال بتيليجرام: {me.get('description')}\n")
        out.flush()
        raise SystemExit(1)

    bot_user = (me.get("result") or {}).get("username", "unknown")
    out.write("=" * 55 + "\n")
    out.write(f"✅ البوت يعمل الآن: @{bot_user}\n")
    out.write("📱 افتح البوت في تيليجرام وأرسل /start\n")
    out.write("💡 لإيقاف البوت: اضغط Ctrl+C\n")
    out.write("=" * 55 + "\n")
    out.flush()

    offset: int | None = None
    try:
        while True:
            updates = client.get_updates(offset=offset, timeout=25)
            for upd in updates:
                offset = upd["update_id"] + 1
                try:
                    if "callback_query" in upd:
                        threading.Thread(
                            target=_handle_callback,
                            args=(client, upd["callback_query"]),
                            daemon=True,
                        ).start()
                    elif "message" in upd:
                        threading.Thread(
                            target=_handle_message,
                            args=(client, upd["message"]),
                            daemon=True,
                        ).start()
                except Exception as exc:
                    out.write(f"[TG] update error: {exc}\n")
                    out.flush()
    except KeyboardInterrupt:
        out.write("\n🛑 تم إيقاف البوت.\n")
        out.flush()


if __name__ == "__main__":
    main()