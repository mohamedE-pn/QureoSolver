# -*- coding: utf-8 -*-
"""مشغّل النفق المباشر من داخل Pydroid 3 / Termux.

يشغّل الخادم (server.py) على المنفذ 8700 ثم يفتح نفقاً عاماً
عبر Cloudflare Tunnel (دومين ثابت) أو ngrok (دومين ثابت) أو Pinggy (مجاني).
"""

import os
import re
import select
import shutil
import socket
import subprocess
import sys
import threading
import time

APP_DIR = os.path.dirname(os.path.abspath(__file__))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

import server  # noqa: E402

LOCAL_PORT = int(os.environ.get("PORT", server.PORT_BASE))
_URL_RE = re.compile(r"https?://[^\s\x1b\]\)<>\"']+")


def _out():
    return getattr(server, "_ORIGINAL_STDOUT", None) or sys.__stdout__ or sys.stdout


def _get_local_ip() -> str:
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
        sock.close()
        return ip
    except Exception:
        return "127.0.0.1"


def _start_local_server() -> threading.Thread:
    t = threading.Thread(target=server.main, name="qureo-server", daemon=True)
    t.start()
    time.sleep(1.0)
    return t


def _pipe(chan, sock) -> None:
    try:
        sock.settimeout(None)
        while True:
            r, _, _ = select.select([sock, chan], [], [], 30)
            if sock in r:
                data = sock.recv(16384)
                if not data:
                    break
                chan.sendall(data)
            if chan in r:
                data = chan.recv(16384)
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


def _authenticate(transport, username: str) -> None:
    import paramiko

    try:
        transport.auth_none(username)
        return
    except paramiko.SSHException:
        pass

    try:
        transport.auth_password(username, "")
        return
    except paramiko.SSHException:
        pass

    transport.auth_interactive(
        username,
        lambda title, instructions, prompt_list: ["" for _ in prompt_list],
    )


def _ssh_tunnel(
    host: str,
    port: int,
    username: str,
    remote_port: int,
    out,
) -> bool:
    import paramiko

    out.write(f"🔗 جاري الاتصال بـ {host}:{port}...\n")
    out.flush()
    transport = None
    try:
        raw_sock = socket.create_connection((host, port), timeout=12)
        raw_sock.settimeout(15)
        transport = paramiko.Transport(raw_sock)
        transport.banner_timeout = 15
        transport.auth_timeout = 15
        transport.start_client(timeout=15)
        raw_sock.settimeout(None)
        transport.set_keepalive(20)
    except Exception as exc:
        out.write(f"⚠️ تعذّر الاتصال بـ {host}:{port} ({exc})\n")
        out.flush()
        if transport is not None:
            try:
                transport.close()
            except Exception:
                pass
        return False

    try:
        _authenticate(transport, username)
        out.write("📡 جاري طلب رابط النفق...\n")
        out.flush()
        transport.request_port_forward("", remote_port)
    except Exception as exc:
        out.write(f"⚠️ تعذّر فتح النفق على {host}:{port} ({exc})\n")
        out.flush()
        transport.close()
        return False

    def _accept_loop() -> None:
        while transport.is_active():
            try:
                chan = transport.accept(timeout=2)
            except Exception:
                break
            if chan is None:
                continue
            try:
                sock = socket.create_connection(("127.0.0.1", LOCAL_PORT), timeout=10)
            except Exception:
                try:
                    chan.close()
                except Exception:
                    pass
                continue
            threading.Thread(target=_pipe, args=(chan, sock), daemon=True).start()

    threading.Thread(target=_accept_loop, daemon=True).start()

    shell_ready = threading.Event()
    shell_err: list[Exception] = []
    sess_holder: list[object] = []

    def _open_shell() -> None:
        try:
            sess = transport.open_session(timeout=10)
            sess.settimeout(10)
            sess.invoke_shell()
            sess_holder.append(sess)
        except Exception as exc:
            shell_err.append(exc)
        finally:
            shell_ready.set()

    threading.Thread(target=_open_shell, daemon=True).start()
    if not shell_ready.wait(timeout=12) or shell_err or not sess_holder:
        err_msg = shell_err[0] if shell_err else "انتهت مهلة الاستجابة"
        out.write(f"⚠️ لم يستجب {host} لفتح الجلسة ({err_msg})\n")
        out.flush()
        transport.close()
        return False

    sess = sess_holder[0]
    out.write("✅ النفق متصل! جاري استخراج الرابط...\n")
    out.flush()

    seen_urls: list[str] = []
    buffer = ""
    start_wait = time.time()
    banner_printed = False

    try:
        while transport.is_active():
            if sess.recv_ready():
                chunk = sess.recv(4096).decode("utf-8", "replace")
                buffer += chunk
                for match in _URL_RE.findall(buffer):
                    clean_url = match.rstrip(".,;:")
                    if "dashboard.pinggy.io" in clean_url:
                        continue
                    if clean_url not in seen_urls:
                        seen_urls.append(clean_url)
                        if not banner_printed:
                            out.write("\n" + "=" * 55 + "\n")
                            out.write("🌐 رابط الموقع العام (انسخه وشاركه):\n")
                            banner_printed = True
                        out.write(f"👉 {clean_url}\n")
                        out.flush()
                if banner_printed and len(buffer) > 8192:
                    buffer = buffer[-2048:]
            elif not seen_urls and (time.time() - start_wait > 12):
                out.write(f"⚠️ لم يظهر رابط النفق من {host} خلال المهلة.\n")
                out.flush()
                transport.close()
                return False
            time.sleep(0.2)
    except KeyboardInterrupt:
        out.write("\n🛑 تم إيقاف النفق.\n")
        out.flush()
    finally:
        transport.close()
    return True


def _run_free_tunnel() -> None:
    out = _out()
    try:
        import paramiko  # noqa: F401
    except ImportError:
        out.write("\n❌ مكتبة paramiko غير مثبتة في Pydroid 3.\n")
        out.write("👉 افتح القائمة الجانبية في Pydroid 3 -> Pip -> اكتب: paramiko -> Install\n")
        out.write("   ثم أعد تشغيل هذا الملف.\n")
        out.flush()
        return

    if _ssh_tunnel("a.pinggy.io", 443, "qr", 0, out):
        return

    out.write("🔄 جاري المحاولة الاحتياطية عبر localhost.run...\n")
    out.flush()
    if _ssh_tunnel("localhost.run", 22, "nokey", 80, out):
        return

    out.write("\n❌ تعذّر فتح النفق المجاني على شبكتك الحالية.\n")
    out.flush()


def _find_cloudflared() -> str | None:
    candidates = [
        shutil.which("cloudflared"),
        os.path.join(APP_DIR, "cloudflared"),
        "/data/data/com.termux/files/usr/bin/cloudflared",
        "/usr/local/bin/cloudflared",
        "/usr/bin/cloudflared",
    ]
    for path in candidates:
        if path and os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


def _run_cloudflare() -> None:
    out = _out()
    cf_bin = _find_cloudflared()
    if not cf_bin:
        out.write("\n❌ أداة cloudflared غير موجودة على هذا النظام.\n")
        out.write("💡 على أندرويد: Pydroid 3 لا يحتوي على أداة cloudflared (تعمل عبر Termux):\n")
        out.write("   1) ثبّت تطبيق Termux واكتب: pkg install cloudflared python -y\n")
        out.write("   2) ثم شغّل: python tunnel_pydroid.py واختر Cloudflare.\n")
        out.write("   أو ارفع المشروع على Railway / Render لتحصل على دومين ثابت 24 ساعة.\n")
        out.flush()
        return

    token = os.environ.get("CLOUDFLARE_TUNNEL_TOKEN", "").strip()
    if not token:
        out.write("\n🔑 أدخل Cloudflare Tunnel Token (للدومين الثابت من one.dash.cloudflare.com)\n")
        out.write("   أو اضغط Enter مباشرة لفتح رابط مؤقت (trycloudflare.com):\n")
        out.flush()
        token = input("Token (اختياري): ").strip()

    if token:
        cmd = [cf_bin, "tunnel", "--no-autoupdate", "run", "--token", token]
        out.write("🔗 جاري تشغيل Cloudflare Tunnel بالدومين الثابت...\n")
    else:
        cmd = [cf_bin, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{LOCAL_PORT}"]
        out.write("🔗 جاري تشغيل Cloudflare Quick Tunnel...\n")
    out.flush()

    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
    except Exception as exc:
        out.write(f"❌ تعذّر تشغيل cloudflared: {exc}\n")
        out.flush()
        return

    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            out.write(line)
            out.flush()
    except KeyboardInterrupt:
        proc.terminate()
        out.write("\n🛑 تم إيقاف Cloudflare Tunnel.\n")
        out.flush()


def _run_ngrok() -> None:
    out = _out()
    try:
        from pyngrok import ngrok
    except ImportError:
        out.write("\n❌ مكتبة pyngrok غير مثبتة.\n")
        out.write("👉 افتح Pip واكتب: pyngrok -> Install\n")
        out.flush()
        return

    try:
        token = os.environ.get("NGROK_AUTHTOKEN", "").strip()
        if not token:
            out.write("\n🔑 أدخل Ngrok Authtoken الخاص بك (من dashboard.ngrok.com):\n")
            out.flush()
            token = input("Token: ").strip()
        if token:
            ngrok.set_auth_token(token)

        domain = os.environ.get("NGROK_DOMAIN", "").strip()
        if not domain:
            out.write("🌐 أدخل الدومين الثابت المجاني من ngrok (أو اضغط Enter لرابط عشوائي):\n")
            out.flush()
            domain = input("Domain (اختياري): ").strip()

        out.write("🔗 جاري فتح النفق عبر ngrok...\n")
        out.flush()
        kwargs = {"domain": domain} if domain else {}
        tunnel = ngrok.connect(LOCAL_PORT, "http", **kwargs)
        out.write("\n" + "=" * 55 + "\n")
        out.write("🌐 رابط الموقع العام (شاركه مع أي شخص):\n")
        out.write(f"👉 {tunnel.public_url}\n")
        out.write("=" * 55 + "\n")
        out.write("💡 اترك هذه الشاشة مفتوحة؛ لإيقاف السيرفر اضغط إغلاق أو Ctrl+C.\n\n")
        out.flush()
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        ngrok.kill()
    except Exception as exc:
        out.write(f"\n❌ تعذّر تشغيل ngrok: {exc}\n")
        out.flush()


def main() -> None:
    print("=" * 55)
    print("   📱 مشغّل QureoSolver + النفق من داخل Pydroid 3")
    print("=" * 55)
    print("اختر طريقة النفق لفتح رابط عام:")
    print("  1) Pinggy (مجاني بدون حساب — يعمل في Pydroid 3)")
    print("  2) Cloudflare Tunnel (دومين ثابت عبر Token أو رابط trycloudflare)")
    print("  3) ngrok (يدعم الدومين الثابت المجاني)")
    print("  4) تشغيل محلي فقط بدون نفق")
    choice = input("\nاكتب رقم الاختيار (1/2/3/4) [الافتراضي 1]: ").strip() or "1"

    _start_local_server()
    out = _out()
    local_ip = _get_local_ip()
    out.write(f"\n✅ السيرفر يعمل محلياً على: http://localhost:{LOCAL_PORT}\n")
    if local_ip != "127.0.0.1":
        out.write(f"📶 وعلى نفس شبكة Wi-Fi/Hotspot: http://{local_ip}:{LOCAL_PORT}\n")
    out.write("\n")
    out.flush()

    if choice == "1":
        _run_free_tunnel()
    elif choice == "2":
        _run_cloudflare()
    elif choice == "3":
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
