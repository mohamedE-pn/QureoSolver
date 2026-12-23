# -*- coding: utf-8 -*-
"""مشغّل النفق المباشر من داخل Pydroid 3 (بدون Termux).

يشغّل الخادم (server.py) على المنفذ 8700 ثم يفتح نفقاً عاماً
ليتمكن أي شخص من الدخول على الموقع بجلسته الخاصة.
"""

import os
import select
import socket
import sys
import threading
import time

APP_DIR = os.path.dirname(os.path.abspath(__file__))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

import server  # noqa: E402

LOCAL_PORT = int(os.environ.get("PORT", server.PORT_BASE))


def _start_local_server() -> threading.Thread:
    t = threading.Thread(target=server.main, name="qureo-server", daemon=True)
    t.start()
    time.sleep(1.0)
    return t


def _pipe(chan, sock) -> None:
    try:
        while True:
            r, _, _ = select.select([sock, chan], [], [], 30)
            if sock in r:
                data = sock.recv(4096)
                if not data:
                    break
                chan.sendall(data)
            if chan in r:
                data = chan.recv(4096)
                if not data:
                    break
                sock.sendall(data)
    except Exception:
        pass
    finally:
        try:
            chan.close()
        except Exception:
            pass
        try:
            sock.close()
        except Exception:
            pass


def _run_localhost_run() -> None:
    out = sys.__stdout__ or sys.stdout
    try:
        import paramiko
    except ImportError:
        out.write("\n❌ مكتبة paramiko غير مثبتة في Pydroid 3.\n")
        out.write("👉 افتح القائمة الجانبية في Pydroid 3 -> Pip -> اكتب: paramiko -> Install\n")
        out.write("   ثم أعد تشغيل هذا الملف.\n")
        out.flush()
        return

    out.write("🔗 جاري فتح النفق عبر localhost.run (بدون حساب)...\n")
    out.flush()
    raw_sock = socket.create_connection(("localhost.run", 22), timeout=20)
    transport = paramiko.Transport(raw_sock)
    transport.start_client(timeout=20)
    try:
        transport.auth_none("nokey")
    except paramiko.BadAuthenticationType:
        transport.auth_interactive("nokey", lambda title, instructions, prompt_list: ["" for _ in prompt_list])
    transport.request_port_forward("", 80)

    def _accept_loop() -> None:
        while transport.is_active():
            chan = transport.accept(timeout=5)
            if chan is None:
                continue
            try:
                sock = socket.create_connection(("127.0.0.1", LOCAL_PORT), timeout=10)
            except Exception:
                chan.close()
                continue
            threading.Thread(target=_pipe, args=(chan, sock), daemon=True).start()

    threading.Thread(target=_accept_loop, daemon=True).start()

    # فتح جلسة shell لقراءة رابط النفق المطبوع من localhost.run
    sess = transport.open_session()
    sess.get_pty()
    sess.invoke_shell()
    out.write("✅ النفق متصل! انتظر ظهور الرابط بالأسفل (قد يستغرق 3-5 ثوانٍ):\n\n")
    out.flush()
    try:
        while transport.is_active():
            if sess.recv_ready():
                chunk = sess.recv(4096).decode("utf-8", "replace")
                out.write(chunk)
                out.flush()
            time.sleep(0.2)
    except KeyboardInterrupt:
        out.write("\n🛑 تم إيقاف النفق.\n")
        out.flush()
    finally:
        transport.close()


def _run_ngrok() -> None:
    out = sys.__stdout__ or sys.stdout
    try:
        from pyngrok import ngrok
    except ImportError:
        out.write("\n❌ مكتبة pyngrok غير مثبتة في Pydroid 3.\n")
        out.write("👉 افتح القائمة الجانبية في Pydroid 3 -> Pip -> اكتب: pyngrok -> Install\n")
        out.write("   ثم أعد تشغيل هذا الملف.\n")
        out.flush()
        return

    token = os.environ.get("NGROK_AUTHTOKEN", "").strip()
    if not token:
        out.write("\n🔑 أدخل Ngrok Authtoken الخاص بك (من dashboard.ngrok.com):\n")
        out.flush()
        token = input("Token: ").strip()
    if token:
        ngrok.set_auth_token(token)

    out.write("🔗 جاري فتح النفق عبر ngrok...\n")
    out.flush()
    tunnel = ngrok.connect(LOCAL_PORT, "http")
    out.write("\n" + "=" * 55 + "\n")
    out.write("🌐 رابط الموقع العام (شاركه مع أي شخص):\n")
    out.write(f"👉 {tunnel.public_url}\n")
    out.write("=" * 55 + "\n")
    out.write("💡 اترك هذه الشاشة مفتوحة؛ لإيقاف السيرفر اضغط إغلاق أو Ctrl+C.\n\n")
    out.flush()
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        ngrok.kill()


def main() -> None:
    print("=" * 55)
    print("   📱 مشغّل QureoSolver + النفق من داخل Pydroid 3")
    print("=" * 55)
    print("اختر طريقة النفق لفتح رابط عام:")
    print("  1) localhost.run (مجاني بدون حساب — يحتاج مكتبة paramiko)")
    print("  2) ngrok (يحتاج مكتبة pyngrok + توكن ngrok مجاني)")
    print("  3) تشغيل محلي فقط بدون نفق")
    choice = input("\nاكتب رقم الاختيار (1/2/3): ").strip() or "1"

    _start_local_server()
    out = sys.__stdout__ or sys.stdout
    out.write(f"\n✅ السيرفر يعمل محلياً على: http://localhost:{LOCAL_PORT}\n\n")
    out.flush()

    if choice == "1":
        _run_localhost_run()
    elif choice == "2":
        _run_ngrok()
    else:
        out.write(f"📱 افتح المتصفح على: http://localhost:{LOCAL_PORT}\n")
        out.flush()
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
