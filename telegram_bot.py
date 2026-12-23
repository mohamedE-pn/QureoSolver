# -*- coding: utf-8 -*-
"""بوت تيليجرام سريع ومباشر لأداة الثقافة المالية و Qureo (بدون مكتبات خارجية).

المميزات:
- يعمل مباشرة على Pydroid 3 و Termux والسيرفرات بمكتبات Python القياسية فقط.
- اتصال HTTPS مستمر (Keep-Alive Pool) لسرعة الاستجابة ومنع التعليق.
- طلب الكود أولاً ثم كلمة السر، مع حذف رسالة كلمة السر تلقائياً حفاظاً على السرية.
- عداد مباشر يتابع الشابتر / الدرس الحالي ونسبة الإنجاز لحظة بلحظة.
"""

from __future__ import annotations

import http.client
import json
import os
import queue
import re
import ssl
import sys
import threading
import time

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
    return getattr(server, "_ORIGINAL_STDOUT", None) or sys.__stdout__ or sys.stdout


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
                "step": None,  # None | "awaiting_code" | "awaiting_password"
                "pending_code": None,
            }
            _chat_states[chat_id] = st
        return st


# ---------------------------------------------------------------------------
# عميل Telegram Bot API مع Keep-Alive Pool لمنع البطء والتعليق
# ---------------------------------------------------------------------------


class TelegramClient:
    def __init__(self, token: str, pool_size: int = 4) -> None:
        self.token = token.strip()
        self.base_path = f"/bot{self.token}"
        self._ssl_ctx = ssl.create_default_context()
        self._pool: queue.LifoQueue[http.client.HTTPSConnection] = queue.LifoQueue(maxsize=pool_size)

    def _new_conn(self, timeout: int = 15) -> http.client.HTTPSConnection:
        return http.client.HTTPSConnection(
            "api.telegram.org",
            443,
            timeout=timeout,
            context=self._ssl_ctx,
        )

    def _acquire(self, timeout: int = 15) -> http.client.HTTPSConnection:
        try:
            conn = self._pool.get_nowait()
            conn.timeout = timeout
            if conn.sock is not None:
                conn.sock.settimeout(timeout)
            return conn
        except queue.Empty:
            return self._new_conn(timeout=timeout)

    def _release(self, conn: http.client.HTTPSConnection) -> None:
        try:
            self._pool.put_nowait(conn)
        except queue.Full:
            try:
                conn.close()
            except Exception:
                pass

    def call(self, method: str, payload: dict | None = None, timeout: int = 15) -> dict:
        body = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "Connection": "keep-alive",
        }
        path = f"{self.base_path}/{method}"

        for attempt in range(2):
            conn = self._acquire(timeout=timeout)
            try:
                conn.request("POST", path, body=body, headers=headers)
                resp = conn.getresponse()
                raw = resp.read().decode("utf-8", "replace")
                self._release(conn)
                return json.loads(raw)
            except Exception as exc:
                try:
                    conn.close()
                except Exception:
                    pass
                if attempt == 0:
                    continue
                return {"ok": False, "description": str(exc)}
        return {"ok": False, "description": "connection failed"}

    def get_updates(self, offset: int | None = None, timeout: int = 20) -> list[dict]:
        """استقبال التحديثات باتصال مخصص لا يؤثر على سرعة إرسال الرسائل."""
        payload: dict = {
            "timeout": timeout,
            "allowed_updates": ["message", "callback_query"],
        }
        if offset is not None:
            payload["offset"] = offset
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        conn = self._new_conn(timeout=timeout + 10)
        try:
            conn.request(
                "POST",
                f"{self.base_path}/getUpdates",
                body=body,
                headers={"Content-Type": "application/json; charset=utf-8"},
            )
            resp = conn.getresponse()
            res = json.loads(resp.read().decode("utf-8", "replace"))
        except Exception as exc:
            _out().write(f"[TG] getUpdates error: {exc}\n")
            _out().flush()
            time.sleep(1.5)
            return []
        finally:
            try:
                conn.close()
            except Exception:
                pass

        if not res.get("ok"):
            desc = str(res.get("description") or "")
            if desc:
                _out().write(f"[TG] getUpdates error: {desc}\n")
                _out().flush()
            time.sleep(1.5)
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
        res = self.call("sendMessage", payload, timeout=12)
        return res.get("result") if res.get("ok") else None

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
        res = self.call("editMessageText", payload, timeout=12)
        if res.get("ok"):
            return True
        desc = str(res.get("description") or "").lower()
        if "message is not modified" in desc:
            return True
        retry_after = (res.get("parameters") or {}).get("retry_after")
        if retry_after:
            time.sleep(min(float(retry_after), 8.0))
        return False

    def delete_message(self, chat_id: int, message_id: int) -> bool:
        res = self.call(
            "deleteMessage",
            {"chat_id": chat_id, "message_id": message_id},
            timeout=8,
        )
        return bool(res.get("ok"))

    def answer_callback(self, callback_id: str, text: str = "") -> None:
        payload: dict = {"callback_query_id": callback_id}
        if text:
            payload["text"] = text[:180]
        self.call("answerCallbackQuery", payload, timeout=6)


# ---------------------------------------------------------------------------
# بناء القوائم وتنسيق العداد المباشر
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
    row1 = [{"text": "🔄 تحديث الآن", "callback_data": "act:status"}]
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


def _progress_bar(done: int, total: int, width: int = 12) -> str:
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
        return "📭 لا توجد عمليات حالياً.\nاختر مساراً من القائمة للبدء.", False

    running_count = sum(1 for a in accounts if a["running"])
    done_count = sum(1 for a in accounts if a["finished"] and a["success"])
    fail_count = sum(1 for a in accounts if a["finished"] and not a["success"])

    lines = [
        f"📡 العداد المباشر ({len(accounts)} حساب | 🔄 جاري: {running_count} | ✅ مكتمل: {done_count} | ❌ توقف: {fail_count})",
        "",
    ]

    for acc in accounts[:12]:
        with server._state_lock:
            code = acc["code"]
            detail = acc["detail"]
            phase = acc["phase"]
            running = acc["running"]
            finished = acc["finished"]
            success = acc["success"]
            msg = acc["message"]
            prog = acc.get("progress") or {}
            done = int(prog.get("done") or 0)
            total = int(prog.get("total") or 0)
            title = str(prog.get("title") or "").strip()
            acc_lines = list(acc.get("lines") or [])

        icon = "🔄" if running else ("✅" if success else "❌")
        lines.append(f"{icon} الكود: {code} — {detail}")
        lines.append(f"   📍 الحالة: {phase}")

        if title:
            lines.append(f"   📖 الشابتر / الدرس الحالي: {title[:70]}")

        if total > 0:
            pct = int((done / total) * 100)
            bar = _progress_bar(done, total)
            lines.append(f"   📊 التقدم: [{bar}] {done} / {total} ({pct}%)")
        elif running:
            lines.append("   📊 التقدم: جاري تحميل قائمة الشابترات...")

        if finished and msg:
            lines.append(f"   🏁 النتيجة: {msg[:120]}")
        elif acc_lines:
            last_log = str(acc_lines[-1].get("msg") or "")
            if last_log:
                lines.append(f"   📝 آخر سجل: {last_log[:90]}")
        lines.append("")

    if len(accounts) > 12:
        lines.append(f"... و {len(accounts) - 12} حسابات أخرى.")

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
            logs = [str(entry.get("msg") or "") for entry in (acc.get("lines") or [])[-8:]]
        header = f"📌 {code} ({detail}):"
        body = "\n".join(f"  • {line}" for line in logs if line) or "  (لا توجد سجلات بعد)"
        chunks.append(f"{header}\n{body}")

    text = "\n\n".join(chunks)
    return text[:3900] + ("\n..." if len(text) > 3900 else "")


# ---------------------------------------------------------------------------
# تحليل المدخلات وتشغيل المهام + العداد المباشر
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
            time.sleep(1.5)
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


def _launch_accounts(
    client: TelegramClient,
    chat_id: int,
    session: dict,
    state: dict,
    accounts: list[tuple[str, str]],
) -> None:
    pending = state.get("pending_job")
    if not pending:
        client.send_message(
            chat_id,
            "⚠️ اختر المادة أو المسار أولاً من القائمة:",
            reply_markup=_main_menu_keyboard(chat_id),
        )
        return

    plan = _build_plan(pending, bool(state["turbo"]))
    ok, result_msg = server._start(session, plan, accounts)
    if not ok:
        client.send_message(chat_id, f"⚠️ {result_msg}")
        return

    state["step"] = None
    state["pending_code"] = None

    status_text, has_running = _format_status(session)
    sent = client.send_message(
        chat_id,
        f"🚀 {result_msg}\n\n{status_text}",
        reply_markup=_status_keyboard(has_running),
    )
    if sent and has_running:
        _start_live_watcher(client, chat_id, sent["message_id"], session)


# ---------------------------------------------------------------------------
# معالجة الرسائل والأزرار
# ---------------------------------------------------------------------------


def _send_menu(client: TelegramClient, chat_id: int) -> None:
    client.send_message(
        chat_id,
        "🤖 أهلاً بك في بوت Qureo & الثقافة المالية!\n"
        "اختر المادة أو المسار المطلوب، ثم أرسل الكود وبعده كلمة السر (سيتم حذف كلمة السر تلقائياً للسرية).",
        reply_markup=_main_menu_keyboard(chat_id),
    )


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
        label = "وضع التوربو: مفعّل ⚡" if state["turbo"] else "وضع التوربو: عادي 🐢"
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
        _, mode, arg = data.split(":", 2)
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
        state["step"] = "awaiting_code"
        state["pending_code"] = None
        client.answer_callback(cb_id, f"تم اختيار: {_job_label(job_spec)}")

        turbo_txt = "مفعّل ⚡" if state["turbo"] else "عادي 🐢"
        client.send_message(
            chat_id,
            f"✅ المسار المختار: {_job_label(job_spec)} (التوربو: {turbo_txt})\n\n"
            "1️⃣ أرسل الآن **كود الطالب** فقط:",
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
        state["step"] = None
        state["pending_code"] = None
        _send_menu(client, chat_id)
        return

    client.answer_callback(cb_id)


def _handle_message(client: TelegramClient, msg: dict) -> None:
    chat_id = (msg.get("chat") or {}).get("id")
    message_id = msg.get("message_id")
    text = str(msg.get("text") or "").strip()
    if not chat_id or not text:
        return

    session = _get_chat_session(chat_id)
    state = _get_chat_state(chat_id)
    cmd = text.split()[0].lower()

    if cmd in ("/start", "/menu"):
        state["pending_job"] = None
        state["step"] = None
        state["pending_code"] = None
        _send_menu(client, chat_id)
        return

    if cmd == "/help":
        client.send_message(
            chat_id,
            "📖 طريقة الاستخدام:\n"
            "1) أرسل /start واختر المادة أو المسار.\n"
            "2) أرسل كود الطالب أولاً.\n"
            "3) أرسل كلمة السر (سيحذفها البوت تلقائياً حفاظاً على السرية).\n"
            "4) سيظهر لك عداد مباشر يوضح الشابتر الحالي ونسبة التقدم.\n\n"
            "الأوامر:\n"
            "/start — القائمة الرئيسية\n"
            "/status — العداد المباشر\n"
            "/stop — إيقاف جميع العمليات\n"
            "/logs — عرض آخر السجلات",
        )
        return

    if cmd == "/status":
        status_text, has_running = _format_status(session)
        sent = tg_sent = client.send_message(
            chat_id,
            status_text,
            reply_markup=_status_keyboard(has_running),
        )
        if tg_sent and has_running:
            _start_live_watcher(client, chat_id, sent["message_id"], session)
        return

    if cmd == "/stop":
        count = _stop_session(session)
        client.send_message(chat_id, f"⏹️ تم إرسال أمر الإيقاف لـ {count} عملية.")
        return

    if cmd == "/logs":
        client.send_message(chat_id, _format_logs(session))
        return

    # 1) إذا كان البوت ينتظر كلمة السر: احذف رسالة كلمة السر فوراً وابدأ الحل
    if state.get("step") == "awaiting_password" and state.get("pending_code"):
        code = state["pending_code"]
        password = text
        if message_id:
            deleted = client.delete_message(chat_id, message_id)
        else:
            deleted = False
        notice = "🔒 تم استلام كلمة السر وحذف رسالتك حفاظاً على السرية." if deleted else "🔒 تم استلام كلمة السر."
        client.send_message(chat_id, notice)
        _launch_accounts(client, chat_id, session, state, [(code, password)])
        return

    # 2) إذا كان البوت ينتظر الكود
    if state.get("step") == "awaiting_code":
        # لو أرسل المستخدم كود + باسورد في رسالة واحدة، نقبله ونحذف الرسالة للسرية
        multi = _parse_accounts_text(text)
        if multi:
            if message_id:
                client.delete_message(chat_id, message_id)
            if len(multi) > server.MAX_ACCOUNTS:
                client.send_message(chat_id, f"⚠️ الحد الأقصى للحسابات هو {server.MAX_ACCOUNTS}.")
                return
            client.send_message(chat_id, "🔒 تم استلام البيانات وحذف رسالتك حفاظاً على السرية.")
            _launch_accounts(client, chat_id, session, state, multi)
            return

        code = text.strip()
        if not code or " " in code:
            client.send_message(chat_id, "⚠️ أرسل كود الطالب بشكل صحيح (بدون مسافات):")
            return

        state["pending_code"] = code
        state["step"] = "awaiting_password"
        client.send_message(
            chat_id,
            f"👤 الكود: {code}\n"
            "2️⃣ أرسل الآن **كلمة السر** (سيتم حذف رسالتك تلقائياً فور استلامها 🔒):",
        )
        return

    # 3) رسالة خارج التدفق
    multi = _parse_accounts_text(text)
    if multi and state.get("pending_job"):
        if message_id:
            client.delete_message(chat_id, message_id)
        _launch_accounts(client, chat_id, session, state, multi)
        return

    client.send_message(
        chat_id,
        "👇 اختر المادة أو المسار أولاً من القائمة:",
        reply_markup=_main_menu_keyboard(chat_id),
    )


# ---------------------------------------------------------------------------
# التحميل المسبق وتشغيل البوت
# ---------------------------------------------------------------------------


def _preload_solvers() -> None:
    """تحميل المحركات وبنوك الإجابات في الخلفية فور التشغيل لتجنب أي بطء في أول طلب."""
    try:
        server._load_spx()
        server._load_qureo()
    except Exception:
        pass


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
    threading.Thread(target=_preload_solvers, name="preload-solvers", daemon=True).start()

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
            updates = client.get_updates(offset=offset, timeout=20)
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
