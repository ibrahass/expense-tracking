"""
الخادم المحلي لتطبيق تتبع الدخل والمصاريف اليومية.
يعمل محليًا حصريًا على العنوان 127.0.0.1 ويعتمد على المكتبات المدمجة في Python فقط.
"""

from __future__ import annotations

import datetime
import html
import json
import os
import subprocess
import sys
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import db

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = (BASE_DIR / "static").resolve()

HOST = "127.0.0.1"
DEFAULT_PORT = 8765
MAX_REQUEST_BYTES = 1_048_576  # 1 ميجابايت كحد أقصى لحجم طلب JSON

# أنواع الملفات الثابتة المسموح بتقديمها صراحةً
ALLOWED_STATIC_TYPES: dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".svg": "image/svg+xml; charset=utf-8",
}

CSP_HEADER = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "font-src 'self'; "
    "connect-src 'self'; "
    "base-uri 'none'; "
    "frame-ancestors 'none'; "
    "form-action 'self'"
)


def _extract_id(path: str, prefix: str) -> int | None:
    """استخراج المعرّف الرقمي من مسار API مثل /api/transactions/5."""
    if not path.startswith(prefix):
        return None
    tail = path[len(prefix):].strip("/")
    if not tail or "/" in tail or not tail.isdigit():
        return None
    return int(tail)


class ExpenseRequestHandler(BaseHTTPRequestHandler):
    """معالج طلبات HTTP للواجهة وواجهات البرمجة المحلية (API)."""

    server_version = "DailyExpensesLocal/1.0"

    def log_message(self, format: str, *args: Any) -> None:
        """تقليل الضجيج في نافذة الأوامر مع إبقاء الأخطاء واضحة."""
        return

    def _allowed_hosts(self) -> set[str]:
        port = self.server.server_port
        return {
            f"127.0.0.1:{port}",
            f"localhost:{port}",
            "127.0.0.1",
            "localhost",
        }

    def _is_host_allowed(self) -> bool:
        """التحقق من ترويسة Host لمنع هجمات إعادة ربط النطاق (DNS Rebinding)."""
        host = (self.headers.get("Host") or "").strip().lower()
        return host in self._allowed_hosts()

    def _is_origin_allowed(self) -> bool:
        """التحقق من ترويسة Origin في طلبات التعديل والحذف."""
        origin = (self.headers.get("Origin") or "").strip().lower()
        if not origin:
            return True
        port = self.server.server_port
        return origin in {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}

    def _send_security_headers(self, cache_control: str = "no-store") -> None:
        """إضافة ترويسات الأمان الأساسية لكل استجابة."""
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", CSP_HEADER)
        self.send_header("Cache-Control", cache_control)

    def _send_json(self, data: Any, status: int = 200) -> None:
        """إرسال استجابة JSON بترميز UTF-8."""
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self._send_security_headers("no-store")
        self.end_headers()
        self.wfile.write(payload)

    def _send_error_html(self, status: int, message: str) -> None:
        """إرسال صفحة خطأ HTML بسيطة مع تعقيم النص باستخدام html.escape."""
        safe_msg = html.escape(message)
        body = (
            f"<!DOCTYPE html><html lang='ar' dir='rtl'><head><meta charset='utf-8'>"
            f"<title>خطأ {status}</title></head>"
            f"<body><h1>خطأ {status}</h1><p>{safe_msg}</p></body></html>"
        ).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._send_security_headers("no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict[str, Any]:
        """قراءة جسم طلب JSON والتحقق من النوع والحجم الأقصى."""
        content_type = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if content_type != "application/json":
            raise db.AppError("يجب إرسال البيانات بصيغة application/json.", 415)

        length_header = self.headers.get("Content-Length")
        if length_header is None:
            raise db.AppError("حجم الطلب مفقود.", 411)
        try:
            length = int(length_header)
        except ValueError as exc:
            raise db.AppError("حجم الطلب غير صالح.", 400) from exc

        if length < 0 or length > MAX_REQUEST_BYTES:
            raise db.AppError("حجم الطلب يتجاوز الحد المسموح به.", 413)

        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise db.AppError("تعذرت قراءة بيانات JSON المرسلة.", 400) from exc

        if not isinstance(parsed, dict):
            raise db.AppError("يجب أن تكون البيانات كائن JSON.", 400)
        return parsed

    def _serve_static(self, path: str) -> None:
        """تقديم ملفات الواجهة الثابتة من مجلد static فقط مع منع اختراق المسارات."""
        rel = "index.html" if path == "/" else path.lstrip("/")
        target = (STATIC_DIR / rel).resolve()

        # التأكد من أن المسار النهائي لا يخرج أبدًا عن مجلد static
        if not target.is_relative_to(STATIC_DIR) or not target.is_file():
            self._send_error_html(HTTPStatus.NOT_FOUND, "الصفحة غير موجودة.")
            return

        content_type = ALLOWED_STATIC_TYPES.get(target.suffix.lower())
        if content_type is None:
            self._send_error_html(HTTPStatus.FORBIDDEN, "نوع الملف غير مسموح به.")
            return

        data = target.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self._send_security_headers("no-cache")
        self.end_headers()
        self.wfile.write(data)

    def _first_param(self, qs: dict[str, list[str]], key: str, default: str = "") -> str:
        values = qs.get(key)
        return values[0] if values else default

    def _handle_api_get(self, path: str, qs: dict[str, list[str]]) -> None:
        """معالجة جميع طلبات GET الخاصة بالبيانات والتصدير."""
        if path == "/api/dashboard":
            chart_period = self._first_param(qs, "chart_period", "month")
            self._send_json(db.get_dashboard(chart_period=chart_period))
            return

        if path == "/api/transactions":
            data = db.list_transactions(
                period=self._first_param(qs, "period", "all"),
                date_from=self._first_param(qs, "date_from", ""),
                date_to=self._first_param(qs, "date_to", ""),
                tx_type=self._first_param(qs, "tx_type", ""),
                account_id=self._first_param(qs, "account_id", ""),
                group_type=self._first_param(qs, "group_type", ""),
                search=self._first_param(qs, "search", ""),
            )
            self._send_json(data)
            return

        if path == "/api/accounts":
            self._send_json(db.list_accounts())
            return

        if path == "/api/categories":
            self._send_json(db.list_categories())
            return

        if path == "/api/settings":
            self._send_json(db.get_settings())
            return

        if path == "/api/backups":
            self._send_json({"backups": db.list_backups()})
            return

        if path == "/api/export/csv":
            csv_bytes = db.export_transactions_csv(
                period=self._first_param(qs, "period", "all"),
                date_from=self._first_param(qs, "date_from", ""),
                date_to=self._first_param(qs, "date_to", ""),
                tx_type=self._first_param(qs, "tx_type", ""),
                account_id=self._first_param(qs, "account_id", ""),
                group_type=self._first_param(qs, "group_type", ""),
                search=self._first_param(qs, "search", ""),
            )
            filename = f"expenses_{datetime.date.today().isoformat()}.csv"
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.send_header("Content-Length", str(len(csv_bytes)))
            self._send_security_headers("no-store")
            self.end_headers()
            self.wfile.write(csv_bytes)
            return

        raise db.AppError("نقطة النهاية غير موجودة.", 404)

    def _run_safely(self, handler_fn: Any) -> None:
        """تشغيل معالج الطلبات مع تحويل أخطاء التطبيق إلى JSON عربي واضح."""
        try:
            handler_fn()
        except db.AppError as exc:
            self._send_json({"error": exc.message}, status=exc.status_code)
        except Exception:
            self._send_json({"error": "حدث خطأ داخلي غير متوقع في الخادم."}, status=500)

    def do_GET(self) -> None:
        if not self._is_host_allowed():
            self._send_error_html(HTTPStatus.FORBIDDEN, "تم رفض الطلب.")
            return

        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query, keep_blank_values=False)

        if path.startswith("/api/"):
            self._run_safely(lambda: self._handle_api_get(path, qs))
        else:
            self._serve_static(path)

    def do_POST(self) -> None:
        if not self._is_host_allowed() or not self._is_origin_allowed():
            self._send_json({"error": "تم رفض الطلب لأسباب أمنية."}, status=403)
            return

        path = urlparse(self.path).path

        def action() -> None:
            if path == "/api/transactions":
                body = self._read_json_body()
                self._send_json(db.create_transaction(body), status=201)
                return

            if path == "/api/accounts":
                body = self._read_json_body()
                self._send_json(db.create_account(body), status=201)
                return

            if path == "/api/categories":
                body = self._read_json_body()
                self._send_json(db.create_category(body), status=201)
                return

            if path == "/api/backup":
                self._send_json(db.create_backup(), status=201)
                return

            raise db.AppError("نقطة النهاية غير موجودة.", 404)

        self._run_safely(action)

    def do_PUT(self) -> None:
        if not self._is_host_allowed() or not self._is_origin_allowed():
            self._send_json({"error": "تم رفض الطلب لأسباب أمنية."}, status=403)
            return

        path = urlparse(self.path).path

        def action() -> None:
            if path == "/api/settings":
                body = self._read_json_body()
                self._send_json(db.update_settings(body))
                return

            tx_id = _extract_id(path, "/api/transactions/")
            if tx_id is not None:
                body = self._read_json_body()
                self._send_json(db.update_transaction(tx_id, body))
                return

            acc_id = _extract_id(path, "/api/accounts/")
            if acc_id is not None:
                body = self._read_json_body()
                self._send_json(db.update_account(acc_id, body))
                return

            cat_id = _extract_id(path, "/api/categories/")
            if cat_id is not None:
                body = self._read_json_body()
                self._send_json(db.update_category(cat_id, body))
                return

            raise db.AppError("نقطة النهاية غير موجودة.", 404)

        self._run_safely(action)

    def do_DELETE(self) -> None:
        if not self._is_host_allowed() or not self._is_origin_allowed():
            self._send_json({"error": "تم رفض الطلب لأسباب أمنية."}, status=403)
            return

        path = urlparse(self.path).path

        def action() -> None:
            tx_id = _extract_id(path, "/api/transactions/")
            if tx_id is not None:
                self._send_json(db.delete_transaction(tx_id))
                return

            acc_id = _extract_id(path, "/api/accounts/")
            if acc_id is not None:
                self._send_json(db.delete_account(acc_id))
                return

            cat_id = _extract_id(path, "/api/categories/")
            if cat_id is not None:
                self._send_json(db.delete_category(cat_id))
                return

            raise db.AppError("نقطة النهاية غير موجودة.", 404)

        self._run_safely(action)


def create_server(preferred_port: int = DEFAULT_PORT) -> ThreadingHTTPServer:
    """إنشاء خادم HTTP مربوط حصريًا على 127.0.0.1 مع تجربة منافذ قريبة عند الانشغال."""
    last_error: OSError | None = None
    for port in range(preferred_port, preferred_port + 11):
        try:
            return ThreadingHTTPServer((HOST, port), ExpenseRequestHandler)
        except OSError as exc:
            last_error = exc
    raise RuntimeError(f"تعذّر فتح منفذ محلي بين {preferred_port} و {preferred_port + 10}: {last_error}")


def _configure_console_utf8() -> None:
    """ضبط ترميز الإخراج إلى UTF-8 لمنع تعطل الطباعة العربية في نافذة أوامر Windows."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _find_app_browser() -> str | None:
    """البحث عن متصفح Microsoft Edge أو Google Chrome لفتح البرنامج كنافذة رسومية مستقلة."""
    candidates: list[Path] = []
    for env_key in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA"):
        base = os.environ.get(env_key)
        if not base:
            continue
        base_path = Path(base)
        candidates.append(base_path / "Microsoft" / "Edge" / "Application" / "msedge.exe")
        candidates.append(base_path / "Google" / "Chrome" / "Application" / "chrome.exe")

    for exe in candidates:
        if exe.is_file():
            return str(exe)
    return None


def _open_gui_window(url: str) -> None:
    """فتح الواجهة كنافذة رسومية مستقلة (App Mode)، مع العودة للمتصفح الافتراضي كبديل."""
    browser_exe = _find_app_browser()
    if browser_exe:
        try:
            subprocess.Popen(
                [browser_exe, f"--app={url}", "--window-size=1280,820"],
                close_fds=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return
        except OSError:
            pass
    webbrowser.open(url)


def main() -> None:
    """تهيئة قاعدة البيانات وتشغيل الخادم المحلي وفتح الواجهة الرسومية تلقائيًا."""
    _configure_console_utf8()
    db.init_db()

    if "--check" in sys.argv:
        print(f"CHECK OK | DB={db.DB_PATH}")
        return

    server = create_server(DEFAULT_PORT)
    url = f"http://{HOST}:{server.server_port}"

    print("=" * 56)
    print("  برنامج تتبع الدخل والمصاريف اليومية (محلي 100%)")
    print(f"  الرابط المحلي : {url}")
    print(f"  قاعدة البيانات: {db.DB_PATH}")
    print("  تفتح الواجهة الرسومية الآن في نافذة مستقلة...")
    print("  لإيقاف البرنامج: اضغط Ctrl + C أو أغلق هذه النافذة.")
    print("=" * 56)

    if "--no-browser" not in sys.argv:
        timer = threading.Timer(0.5, lambda: _open_gui_window(url))
        timer.daemon = True
        timer.start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nتم إيقاف الخادم المحلي بأمان. إلى اللقاء!")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
