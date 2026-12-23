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
    try:
        import paramiko
    except ImportError:
        print("\n❌ مكتبة paramiko غير مثبتة في Pydroid 3.")
        print("👉 افتح القائمة الجانبية في Pydroid 3 -> Pip -> اكتب: paramiko -> Install")
        print("   ثم أعد تشغيل هذا الملف.")
        return

    print("🔗 جاري فتح النفق عبر localhost.run (بدون حساب)...", flush=True)
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(
        "localhost.run",
        port=22,
        username="nokey",
        password="",
        look_for_keys=False,
        allow_agent=False,
        timeout=20,
    )
    transport = client.get_transport()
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
    print("✅ النفق متصل! انتظر ظهور الرابط بالأسفل (قد يستغرق 3-5 ثوانٍ):\n", flush=True)
    try:
        while transport.is_active():
            if sess.recv_ready():
                chunk = sess.recv(4096).decode("utf-8", "replace")
                sys.stdout.write(chunk)
                sys.stdout.flush()
            time.sleep(0.2)
    except KeyboardInterrupt:
        print("\n🛑 تم إيقاف النفق.")
    finally:
        client.close()


def _run_ngrok() -> None:
    try:
        from pyngrok import ngrok
    except ImportError:
        print("\n❌ مكتبة pyngrok غير مثبتة في Pydroid 3.")
        print("👉 افتح القائمة الجانبية في Pydroid 3 -> Pip -> اكتب: pyngrok -> Install")
        print("   ثم أعد تشغيل هذا الملف.")
        return

    token = os.environ.get("NGROK_AUTHTOKEN", "").strip()
    if not token:
        print("\n🔑 أدخل Ngrok Authtoken الخاص بك (من dashboard.ngrok.com):")
        token = input("Token: ").strip()
    if token:
        ngrok.set_auth_token(token)

    print("🔗 جاري فتح النفق عبر ngrok...", flush=True)
    tunnel = ngrok.connect(LOCAL_PORT, "http")
    print("\n" + "=" * 55)
    print("🌐 رابط الموقع العام (شاركه مع أي شخص):")
    print(f"👉 {tunnel.public_url}")
    print("=" * 55)
    print("💡 اترك هذه الشاشة مفتوحة؛ لإيقاف السيرفر اضغط إغلاق أو Ctrl+C.\n")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        ngrok.kill()


def main() -> None:
    print("=" * 55)
    print("   📱 مشغّل QureoSolver + النفق من داخل Pydroid 3")
    print("=" * 55)
    _start_local_server()
    print(f"✅ السيرفر يعمل محلياً على: http://localhost:{LOCAL_PORT}\n")
    print("اختر طريقة النفق لفتح رابط عام:")
    print("  1) localhost.run (مجاني بدون حساب — يحتاج مكتبة paramiko)")
    print("  2) ngrok (يحتاج مكتبة pyngrok + توكن ngrok مجاني)")
    print("  3) تشغيل محلي فقط بدون نفق")
    choice = input("\nاكتب رقم الاختيار (1/2/3): ").strip() or "1"

    if choice == "1":
        _run_localhost_run()
    elif choice == "2":
        _run_ngrok()
    else:
        print(f"\n📱 افتح المتصفح على: http://localhost:{LOCAL_PORT}")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
