"""
وحدة إدارة قاعدة البيانات المحلية (SQLite) لتطبيق تتبع الدخل والمصاريف اليومية.
تعتمد حصريًا على المكتبات المدمجة في Python 3.10 بدون أي حزم خارجية.
"""

from __future__ import annotations

import csv
import datetime
import io
import re
import sqlite3
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Iterator

# المسارات الأساسية داخل مجلد المشروع
BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "expenses.db"
BACKUPS_DIR = BASE_DIR / "backups"

# الحد الأقصى للمبلغ (مليار درهم) ولمحتوى النصوص لمنع أي مدخلات شاذة
MAX_AMOUNT_CENTS = 1_000_000_000 * 100
MAX_NOTE_LENGTH = 300
MAX_NAME_LENGTH = 100
MAX_SEARCH_LENGTH = 100

# أسماء مجموعات التصنيفات بالعربية
GROUP_LABELS: dict[str, str] = {
    "income": "مداخيل",
    "essential": "أساسيات ثابتة",
    "silent_drain": "نزيف صامت",
    "investment": "استثمار وتعلم",
}

EXPENSE_GROUPS = ("essential", "silent_drain", "investment")

TX_TYPE_LABELS: dict[str, str] = {
    "income": "دخل",
    "expense": "مصروف",
    "transfer": "تحويل داخلي",
}

ACCOUNT_TYPE_LABELS: dict[str, str] = {
    "spending": "متاح للصرف",
    "savings": "ادخار معزول",
}

DEFAULT_SETTINGS: dict[str, str] = {
    "weekly_budget_cents": "70000",  # 700.00 د.م افتراضيًا (قابل للتعديل)
    "currency": "MAD",
    "currency_label": "د.م",
    "theme": "light",
}

# الحسابات الافتراضية المطلوبة
DEFAULT_ACCOUNTS: list[tuple[str, str, int, str, int]] = [
    ("الحساب البنكي (Attijariwafa Bank / Simple)", "spending", 0, "الحساب البنكي الرئيسي", 1),
    ("حساب التوفير (Compte sur carnet)", "savings", 0, "معزول عن المال المتاح للصرف", 2),
    ("محفظة Orange Money", "spending", 0, "محفظة إلكترونية يومية", 3),
    ("نقدًا (كاش)", "spending", 0, "السيولة النقدية في اليد", 4),
]

# التصنيفات الافتراضية موزعة حسب المجموعات الأربع
DEFAULT_CATEGORIES: list[tuple[str, str, int]] = [
    # مداخيل
    ("راتب العمل", "income", 1),
    ("عمل حر / محتوى", "income", 2),
    ("دخل آخر", "income", 3),
    # أساسيات ثابتة
    ("أكل البيت", "essential", 1),
    ("تنقل العمل", "essential", 2),
    ("فواتير وإنترنت (inwi / Orange)", "essential", 3),
    ("التزامات أخرى", "essential", 4),
    # نزيف صامت
    ("مقاهي", "silent_drain", 1),
    ("أكل خارج البيت", "silent_drain", 2),
    ("اشتراكات رقمية (Apple Music / ألعاب)", "silent_drain", 3),
    ("مشتريات عفوية", "silent_drain", 4),
    # استثمار وتعلم
    ("تحضير الباك الحر", "investment", 1),
    ("كتب ودورات", "investment", 2),
    ("أدوات تقنية", "investment", 3),
]

_AMOUNT_RE = re.compile(r"^\d+([.,]\d{1,2})?$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CTRL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class AppError(Exception):
    """استثناء مخصص لأخطاء التحقق أو قواعد البيانات برسالة عربية واضحة."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _now_iso() -> str:
    """إرجاع التاريخ والوقت الحاليين بصيغة نصية مرتبة."""
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def cents_to_amount(cents: int) -> float:
    """تحويل المبلغ من سنتيم (عدد صحيح) إلى رقم عشري بخانتين للعرض."""
    return round(int(cents) / 100.0, 2)


def cents_to_str(cents: int) -> str:
    """تحويل المبلغ من سنتيم إلى نص رقمي ثابت بخانتين عشريتين (مثل 125.50)."""
    sign = "-" if cents < 0 else ""
    value = abs(int(cents))
    return f"{sign}{value // 100}.{value % 100:02d}"


def parse_amount_cents(
    raw_value: Any,
    *,
    allow_zero: bool = False,
    field_name: str = "المبلغ",
) -> int:
    """التحقق من صحة المبلغ وتحويله إلى سنتيم (عدد صحيح) لتجنب أخطاء الفاصلة العائمة."""
    if raw_value is None or isinstance(raw_value, bool):
        raise AppError(f"{field_name} غير صالح. أدخل رقمًا صحيحًا أو عشريًا.")

    if isinstance(raw_value, (int, float)):
        if isinstance(raw_value, float) and (raw_value != raw_value or raw_value in (float("inf"), float("-inf"))):
            raise AppError(f"{field_name} غير صالح.")
        text = str(raw_value).strip()
    elif isinstance(raw_value, str):
        text = raw_value.strip().replace(" ", "").replace("\u00a0", "")
    else:
        raise AppError(f"{field_name} غير صالح.")

    if not text:
        raise AppError(f"يرجى إدخال {field_name}.")

    if text.startswith("-"):
        raise AppError(f"لا يُسمح بأن يكون {field_name} سالبًا.")

    if not _AMOUNT_RE.match(text):
        raise AppError(f"{field_name} غير صالح. استخدم أرقامًا فقط وبحد أقصى رقمين بعد الفاصلة.")

    normalized = text.replace(",", ".")
    try:
        dec = Decimal(normalized)
    except InvalidOperation as exc:
        raise AppError(f"{field_name} غير صالح.") from exc

    cents = int((dec * 100).to_integral_exact())
    if allow_zero:
        if cents < 0:
            raise AppError(f"لا يُسمح بأن يكون {field_name} سالبًا.")
    else:
        if cents <= 0:
            raise AppError(f"يجب أن يكون {field_name} أكبر من صفر.")

    if cents > MAX_AMOUNT_CENTS:
        raise AppError(f"{field_name} يتجاوز الحد الأقصى المسموح به.")

    return cents


def validate_date(raw_date: Any, *, field_name: str = "التاريخ") -> str:
    """التحقق من أن التاريخ بصيغة YYYY-MM-DD وموجود فعليًا في التقويم."""
    if not isinstance(raw_date, str):
        raise AppError(f"{field_name} غير صالح.")

    text = raw_date.strip()
    if not _DATE_RE.match(text):
        raise AppError(f"{field_name} يجب أن يكون بصيغة YYYY-MM-DD.")

    try:
        parsed = datetime.date.fromisoformat(text)
    except ValueError as exc:
        raise AppError(f"{field_name} غير صالح في التقويم.") from exc

    if parsed.year < 2000 or parsed.year > 2100:
        raise AppError(f"سنة {field_name} يجب أن تكون بين 2000 و 2100.")

    return parsed.isoformat()


def validate_text(
    raw_value: Any,
    *,
    field_name: str,
    max_len: int = MAX_NOTE_LENGTH,
    required: bool = False,
) -> str:
    """تنظيف النصوص وإزالة محارف التحكم والتحقق من الطول الأقصى."""
    if raw_value is None:
        text = ""
    elif isinstance(raw_value, str):
        text = _CTRL_CHARS_RE.sub("", raw_value).strip()
    else:
        raise AppError(f"{field_name} غير صالح.")

    if required and not text:
        raise AppError(f"{field_name} مطلوب ولا يمكن تركه فارغًا.")

    if len(text) > max_len:
        raise AppError(f"{field_name} طويل جدًا (الحد الأقصى {max_len} حرفًا).")

    return text


def validate_int_id(raw_value: Any, *, field_name: str = "المعرّف") -> int:
    """التحقق من أن المعرّف عدد صحيح موجب."""
    if isinstance(raw_value, bool) or raw_value is None:
        raise AppError(f"{field_name} غير صالح.")
    if isinstance(raw_value, int):
        val = raw_value
    elif isinstance(raw_value, str) and raw_value.strip().isdigit():
        val = int(raw_value.strip())
    else:
        raise AppError(f"{field_name} غير صالح.")
    if val <= 0:
        raise AppError(f"{field_name} غير صالح.")
    return val


def _escape_like(term: str) -> str:
    """تهريب المحارف الخاصة في استعلام LIKE حتى تُعامل كنص عادي."""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _csv_safe(value: Any) -> str:
    """حماية خلايا CSV من حقن الصيغ عند فتح الملف داخل Excel."""
    text = "" if value is None else str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def get_week_bounds(today: datetime.date) -> tuple[datetime.date, datetime.date]:
    """إرجاع بداية الأسبوع (الاثنين) ونهايته (الأحد) لتاريخ محدد."""
    start = today - datetime.timedelta(days=today.weekday())
    end = start + datetime.timedelta(days=6)
    return start, end


def get_month_bounds(today: datetime.date) -> tuple[datetime.date, datetime.date]:
    """إرجاع أول يوم وآخر يوم في شهر التاريخ المحدد."""
    start = today.replace(day=1)
    if start.month == 12:
        next_month = start.replace(year=start.year + 1, month=1)
    else:
        next_month = start.replace(month=start.month + 1)
    end = next_month - datetime.timedelta(days=1)
    return start, end


@contextmanager
def get_connection(db_path: Path = DB_PATH) -> Iterator[sqlite3.Connection]:
    """فتح اتصال SQLite مع تفعيل المفاتيح الأجنبية وضمان إغلاقه بأمان."""
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: Path = DB_PATH) -> None:
    """إنشاء الجداول والفهارس وإدخال البيانات الافتراضية في أول تشغيل فقط."""
    with get_connection(db_path) as conn:
        # إنشاء جدول الإعدادات
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )

        # إنشاء جدول الحسابات
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS accounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE COLLATE NOCASE,
                account_type TEXT NOT NULL DEFAULT 'spending'
                    CHECK(account_type IN ('spending', 'savings')),
                initial_balance_cents INTEGER NOT NULL DEFAULT 0
                    CHECK(initial_balance_cents >= 0),
                note TEXT NOT NULL DEFAULT '',
                sort_order INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )
            """
        )

        # إنشاء جدول التصنيفات
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS categories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                group_type TEXT NOT NULL
                    CHECK(group_type IN ('income', 'essential', 'silent_drain', 'investment')),
                sort_order INTEGER NOT NULL DEFAULT 0,
                UNIQUE(name, group_type)
            )
            """
        )

        # إنشاء جدول العمليات (دخل، مصروف، تحويل داخلي)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tx_type TEXT NOT NULL
                    CHECK(tx_type IN ('income', 'expense', 'transfer')),
                amount_cents INTEGER NOT NULL
                    CHECK(amount_cents > 0),
                tx_date TEXT NOT NULL,
                account_id INTEGER NOT NULL,
                to_account_id INTEGER NULL,
                category_id INTEGER NULL,
                note TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE RESTRICT,
                FOREIGN KEY (to_account_id) REFERENCES accounts(id) ON DELETE RESTRICT,
                FOREIGN KEY (category_id) REFERENCES categories(id) ON DELETE RESTRICT,
                CHECK(
                    (tx_type = 'transfer' AND to_account_id IS NOT NULL AND to_account_id != account_id)
                    OR
                    (tx_type IN ('income', 'expense') AND to_account_id IS NULL)
                )
            )
            """
        )

        # فهارس لتسريع البحث والتقارير
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tx_date ON transactions(tx_date)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tx_type ON transactions(tx_type)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tx_account ON transactions(account_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tx_to_account ON transactions(to_account_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tx_category ON transactions(category_id)")

        # إضافة الإعدادات الافتراضية إن لم تكن موجودة
        for key, value in DEFAULT_SETTINGS.items():
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                (key, value),
            )

        # إدخال الحسابات والتصنيفات الافتراضية مرة واحدة فقط عند إنشاء القاعدة أول مرة
        seeded_row = conn.execute(
            "SELECT value FROM settings WHERE key = ?",
            ("initialized_v1",),
        ).fetchone()

        if seeded_row is None:
            now = _now_iso()
            for name, acc_type, init_bal, note, sort_order in DEFAULT_ACCOUNTS:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO accounts
                        (name, account_type, initial_balance_cents, note, sort_order, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (name, acc_type, init_bal, note, sort_order, now),
                )

            for name, group_type, sort_order in DEFAULT_CATEGORIES:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO categories (name, group_type, sort_order)
                    VALUES (?, ?, ?)
                    """,
                    (name, group_type, sort_order),
                )

            conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?)",
                ("initialized_v1", "1"),
            )


# ---------------------------------------------------------------------------
# الإعدادات (Settings)
# ---------------------------------------------------------------------------

def get_settings(db_path: Path = DB_PATH) -> dict[str, Any]:
    """قراءة الإعدادات الحالية وإرجاعها بصيغة جاهزة للواجهة."""
    with get_connection(db_path) as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
    raw = {row["key"]: row["value"] for row in rows}

    weekly_budget_cents = int(raw.get("weekly_budget_cents", DEFAULT_SETTINGS["weekly_budget_cents"]))
    theme = raw.get("theme", "light")
    if theme not in ("light", "dark"):
        theme = "light"

    return {
        "weekly_budget_cents": weekly_budget_cents,
        "weekly_budget": cents_to_amount(weekly_budget_cents),
        "weekly_budget_str": cents_to_str(weekly_budget_cents),
        "currency": raw.get("currency", "MAD"),
        "currency_label": raw.get("currency_label", "د.م"),
        "theme": theme,
    }


def update_settings(payload: dict[str, Any], db_path: Path = DB_PATH) -> dict[str, Any]:
    """تحديث سقف المصروف الأسبوعي أو وضع العرض (ليلي/نهاري)."""
    if not isinstance(payload, dict):
        raise AppError("بيانات الإعدادات غير صالحة.")

    updates: list[tuple[str, str]] = []

    if "weekly_budget" in payload:
        cents = parse_amount_cents(payload["weekly_budget"], allow_zero=False, field_name="سقف المصروف الأسبوعي")
        updates.append(("weekly_budget_cents", str(cents)))

    if "theme" in payload:
        theme = payload["theme"]
        if theme not in ("light", "dark"):
            raise AppError("وضع المظهر غير صالح.")
        updates.append(("theme", theme))

    if not updates:
        raise AppError("لا توجد إعدادات للتحديث.")

    with get_connection(db_path) as conn:
        for key, value in updates:
            conn.execute(
                """
                INSERT INTO settings (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, value),
            )

    return get_settings(db_path)


# ---------------------------------------------------------------------------
# الحسابات (Accounts) وحساب الأرصدة
# ---------------------------------------------------------------------------

def _calculate_accounts_with_conn(conn: sqlite3.Connection) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """حساب رصيد كل حساب وإجمالي المال المتاح للصرف والادخار المعزول."""
    rows = conn.execute(
        """
        SELECT
            a.id,
            a.name,
            a.account_type,
            a.initial_balance_cents,
            a.note,
            a.sort_order,
            a.created_at,
            COALESCE((
                SELECT SUM(t.amount_cents) FROM transactions t
                WHERE t.tx_type = 'income' AND t.account_id = a.id
            ), 0) AS income_cents,
            COALESCE((
                SELECT SUM(t.amount_cents) FROM transactions t
                WHERE t.tx_type = 'expense' AND t.account_id = a.id
            ), 0) AS expense_cents,
            COALESCE((
                SELECT SUM(t.amount_cents) FROM transactions t
                WHERE t.tx_type = 'transfer' AND t.account_id = a.id
            ), 0) AS transfer_out_cents,
            COALESCE((
                SELECT SUM(t.amount_cents) FROM transactions t
                WHERE t.tx_type = 'transfer' AND t.to_account_id = a.id
            ), 0) AS transfer_in_cents,
            (
                SELECT COUNT(*) FROM transactions t
                WHERE t.account_id = a.id OR t.to_account_id = a.id
            ) AS tx_count
        FROM accounts a
        ORDER BY a.sort_order ASC, a.id ASC
        """
    ).fetchall()

    accounts: list[dict[str, Any]] = []
    available_cents = 0
    savings_cents = 0

    for row in rows:
        balance_cents = (
            int(row["initial_balance_cents"])
            + int(row["income_cents"])
            - int(row["expense_cents"])
            - int(row["transfer_out_cents"])
            + int(row["transfer_in_cents"])
        )
        if row["account_type"] == "savings":
            savings_cents += balance_cents
        else:
            available_cents += balance_cents

        accounts.append(
            {
                "id": int(row["id"]),
                "name": row["name"],
                "account_type": row["account_type"],
                "account_type_label": ACCOUNT_TYPE_LABELS[row["account_type"]],
                "initial_balance_cents": int(row["initial_balance_cents"]),
                "initial_balance": cents_to_amount(int(row["initial_balance_cents"])),
                "balance_cents": balance_cents,
                "balance": cents_to_amount(balance_cents),
                "note": row["note"],
                "sort_order": int(row["sort_order"]),
                "tx_count": int(row["tx_count"]),
                "created_at": row["created_at"],
            }
        )

    totals = {
        "available_spending_cents": available_cents,
        "available_spending": cents_to_amount(available_cents),
        "isolated_savings_cents": savings_cents,
        "isolated_savings": cents_to_amount(savings_cents),
        "total_net_cents": available_cents + savings_cents,
        "total_net": cents_to_amount(available_cents + savings_cents),
    }
    return accounts, totals


def list_accounts(db_path: Path = DB_PATH) -> dict[str, Any]:
    """إرجاع قائمة الحسابات مع الأرصدة المحسوبة تلقائيًا."""
    with get_connection(db_path) as conn:
        accounts, totals = _calculate_accounts_with_conn(conn)
    return {"accounts": accounts, "totals": totals}


def create_account(payload: dict[str, Any], db_path: Path = DB_PATH) -> dict[str, Any]:
    """إضافة حساب جديد بعد التحقق من المدخلات."""
    if not isinstance(payload, dict):
        raise AppError("بيانات الحساب غير صالحة.")

    name = validate_text(payload.get("name"), field_name="اسم الحساب", max_len=MAX_NAME_LENGTH, required=True)
    acc_type = payload.get("account_type", "spending")
    if acc_type not in ("spending", "savings"):
        raise AppError("نوع الحساب غير صالح.")

    raw_init = payload.get("initial_balance", 0)
    if raw_init == "" or raw_init is None:
        init_cents = 0
    else:
        init_cents = parse_amount_cents(raw_init, allow_zero=True, field_name="الرصيد الافتتاحي")

    note = validate_text(payload.get("note", ""), field_name="ملاحظة الحساب", max_len=MAX_NOTE_LENGTH)

    with get_connection(db_path) as conn:
        max_order = conn.execute("SELECT COALESCE(MAX(sort_order), 0) FROM accounts").fetchone()[0]
        try:
            cur = conn.execute(
                """
                INSERT INTO accounts
                    (name, account_type, initial_balance_cents, note, sort_order, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (name, acc_type, init_cents, note, int(max_order) + 1, _now_iso()),
            )
        except sqlite3.IntegrityError as exc:
            raise AppError("يوجد حساب بنفس هذا الاسم مسبقًا.", 409) from exc

        new_id = int(cur.lastrowid)
        accounts, totals = _calculate_accounts_with_conn(conn)

    created = next(acc for acc in accounts if acc["id"] == new_id)
    return {"account": created, "accounts": accounts, "totals": totals}


def update_account(account_id: int, payload: dict[str, Any], db_path: Path = DB_PATH) -> dict[str, Any]:
    """تعديل بيانات حساب موجود."""
    account_id = validate_int_id(account_id, field_name="معرّف الحساب")
    if not isinstance(payload, dict):
        raise AppError("بيانات الحساب غير صالحة.")

    name = validate_text(payload.get("name"), field_name="اسم الحساب", max_len=MAX_NAME_LENGTH, required=True)
    acc_type = payload.get("account_type", "spending")
    if acc_type not in ("spending", "savings"):
        raise AppError("نوع الحساب غير صالح.")

    raw_init = payload.get("initial_balance", 0)
    if raw_init == "" or raw_init is None:
        init_cents = 0
    else:
        init_cents = parse_amount_cents(raw_init, allow_zero=True, field_name="الرصيد الافتتاحي")

    note = validate_text(payload.get("note", ""), field_name="ملاحظة الحساب", max_len=MAX_NOTE_LENGTH)

    with get_connection(db_path) as conn:
        exists = conn.execute("SELECT id FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if exists is None:
            raise AppError("الحساب المطلوب غير موجود.", 404)
        try:
            conn.execute(
                """
                UPDATE accounts
                SET name = ?, account_type = ?, initial_balance_cents = ?, note = ?
                WHERE id = ?
                """,
                (name, acc_type, init_cents, note, account_id),
            )
        except sqlite3.IntegrityError as exc:
            raise AppError("يوجد حساب آخر بنفس هذا الاسم.", 409) from exc

        accounts, totals = _calculate_accounts_with_conn(conn)

    updated = next(acc for acc in accounts if acc["id"] == account_id)
    return {"account": updated, "accounts": accounts, "totals": totals}


def delete_account(account_id: int, db_path: Path = DB_PATH) -> dict[str, Any]:
    """حذف حساب غير مرتبط بأي عمليات للحفاظ على سلامة السجل المالي."""
    account_id = validate_int_id(account_id, field_name="معرّف الحساب")

    with get_connection(db_path) as conn:
        exists = conn.execute("SELECT id, name FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if exists is None:
            raise AppError("الحساب المطلوب غير موجود.", 404)

        count = conn.execute(
            "SELECT COUNT(*) FROM transactions WHERE account_id = ? OR to_account_id = ?",
            (account_id, account_id),
        ).fetchone()[0]
        if int(count) > 0:
            raise AppError(
                f"لا يمكن حذف الحساب لأنه مرتبط بـ {count} عملية مسجّلة. احذف العمليات أو انقلها إلى حساب آخر أولًا.",
                409,
            )

        conn.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
        accounts, totals = _calculate_accounts_with_conn(conn)

    return {"deleted_id": account_id, "accounts": accounts, "totals": totals}


# ---------------------------------------------------------------------------
# التصنيفات (Categories)
# ---------------------------------------------------------------------------

def _list_categories_with_conn(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """جلب كل التصنيفات مع عدد العمليات المرتبطة بكل تصنيف."""
    rows = conn.execute(
        """
        SELECT
            c.id,
            c.name,
            c.group_type,
            c.sort_order,
            (SELECT COUNT(*) FROM transactions t WHERE t.category_id = c.id) AS tx_count
        FROM categories c
        ORDER BY
            CASE c.group_type
                WHEN 'income' THEN 1
                WHEN 'essential' THEN 2
                WHEN 'silent_drain' THEN 3
                WHEN 'investment' THEN 4
                ELSE 5
            END,
            c.sort_order ASC,
            c.id ASC
        """
    ).fetchall()

    return [
        {
            "id": int(row["id"]),
            "name": row["name"],
            "group_type": row["group_type"],
            "group_label": GROUP_LABELS[row["group_type"]],
            "sort_order": int(row["sort_order"]),
            "tx_count": int(row["tx_count"]),
        }
        for row in rows
    ]


def list_categories(db_path: Path = DB_PATH) -> dict[str, Any]:
    """إرجاع قائمة التصنيفات مع معلومات المجموعات."""
    with get_connection(db_path) as conn:
        categories = _list_categories_with_conn(conn)
    return {"categories": categories, "groups": GROUP_LABELS}


def create_category(payload: dict[str, Any], db_path: Path = DB_PATH) -> dict[str, Any]:
    """إضافة تصنيف جديد ضمن إحدى المجموعات الأربع."""
    if not isinstance(payload, dict):
        raise AppError("بيانات التصنيف غير صالحة.")

    name = validate_text(payload.get("name"), field_name="اسم التصنيف", max_len=MAX_NAME_LENGTH, required=True)
    group_type = payload.get("group_type", "")
    if group_type not in GROUP_LABELS:
        raise AppError("مجموعة التصنيف غير صالحة.")

    with get_connection(db_path) as conn:
        max_order = conn.execute(
            "SELECT COALESCE(MAX(sort_order), 0) FROM categories WHERE group_type = ?",
            (group_type,),
        ).fetchone()[0]
        try:
            cur = conn.execute(
                "INSERT INTO categories (name, group_type, sort_order) VALUES (?, ?, ?)",
                (name, group_type, int(max_order) + 1),
            )
        except sqlite3.IntegrityError as exc:
            raise AppError("هذا التصنيف موجود مسبقًا داخل نفس المجموعة.", 409) from exc

        new_id = int(cur.lastrowid)
        categories = _list_categories_with_conn(conn)

    created = next(cat for cat in categories if cat["id"] == new_id)
    return {"category": created, "categories": categories}


def update_category(category_id: int, payload: dict[str, Any], db_path: Path = DB_PATH) -> dict[str, Any]:
    """تعديل اسم التصنيف أو مجموعته (مع منع تحويل تصنيف مستخدم بين دخل ومصروف)."""
    category_id = validate_int_id(category_id, field_name="معرّف التصنيف")
    if not isinstance(payload, dict):
        raise AppError("بيانات التصنيف غير صالحة.")

    name = validate_text(payload.get("name"), field_name="اسم التصنيف", max_len=MAX_NAME_LENGTH, required=True)
    group_type = payload.get("group_type", "")
    if group_type not in GROUP_LABELS:
        raise AppError("مجموعة التصنيف غير صالحة.")

    with get_connection(db_path) as conn:
        existing = conn.execute(
            "SELECT id, group_type FROM categories WHERE id = ?",
            (category_id,),
        ).fetchone()
        if existing is None:
            raise AppError("التصنيف المطلوب غير موجود.", 404)

        old_is_income = existing["group_type"] == "income"
        new_is_income = group_type == "income"
        if old_is_income != new_is_income:
            tx_count = conn.execute(
                "SELECT COUNT(*) FROM transactions WHERE category_id = ?",
                (category_id,),
            ).fetchone()[0]
            if int(tx_count) > 0:
                raise AppError(
                    "لا يمكن نقل تصنيف مرتبط بعمليات بين مداخيل ومصاريف. أنشئ تصنيفًا جديدًا بدلًا من ذلك.",
                    409,
                )

        try:
            conn.execute(
                "UPDATE categories SET name = ?, group_type = ? WHERE id = ?",
                (name, group_type, category_id),
            )
        except sqlite3.IntegrityError as exc:
            raise AppError("يوجد تصنيف آخر بنفس الاسم في هذه المجموعة.", 409) from exc

        categories = _list_categories_with_conn(conn)

    updated = next(cat for cat in categories if cat["id"] == category_id)
    return {"category": updated, "categories": categories}


def delete_category(category_id: int, db_path: Path = DB_PATH) -> dict[str, Any]:
    """حذف تصنيف غير مستخدم في أي عملية."""
    category_id = validate_int_id(category_id, field_name="معرّف التصنيف")

    with get_connection(db_path) as conn:
        existing = conn.execute("SELECT id FROM categories WHERE id = ?", (category_id,)).fetchone()
        if existing is None:
            raise AppError("التصنيف المطلوب غير موجود.", 404)

        tx_count = conn.execute(
            "SELECT COUNT(*) FROM transactions WHERE category_id = ?",
            (category_id,),
        ).fetchone()[0]
        if int(tx_count) > 0:
            raise AppError(
                f"لا يمكن حذف التصنيف لأنه مستخدم في {tx_count} عملية. عدّل تلك العمليات أولًا.",
                409,
            )

        conn.execute("DELETE FROM categories WHERE id = ?", (category_id,))
        categories = _list_categories_with_conn(conn)

    return {"deleted_id": category_id, "categories": categories}


# ---------------------------------------------------------------------------
# العمليات المالية (Transactions)
# ---------------------------------------------------------------------------

def _validate_transaction_payload(
    conn: sqlite3.Connection,
    payload: dict[str, Any],
) -> tuple[str, int, str, int, int | None, int | None, str]:
    """التحقق الكامل من حقول العملية ومن تناسق الحسابات والتصنيف مع النوع."""
    if not isinstance(payload, dict):
        raise AppError("بيانات العملية غير صالحة.")

    tx_type = payload.get("tx_type", "")
    if tx_type not in TX_TYPE_LABELS:
        raise AppError("نوع العملية غير صالح (دخل / مصروف / تحويل داخلي).")

    amount_cents = parse_amount_cents(payload.get("amount"), allow_zero=False, field_name="المبلغ")
    tx_date = validate_date(payload.get("tx_date") or datetime.date.today().isoformat(), field_name="التاريخ")
    account_id = validate_int_id(payload.get("account_id"), field_name="الحساب")
    note = validate_text(payload.get("note", ""), field_name="الملاحظة", max_len=MAX_NOTE_LENGTH)

    # التأكد من وجود الحساب الأساسي
    acc_row = conn.execute("SELECT id FROM accounts WHERE id = ?", (account_id,)).fetchone()
    if acc_row is None:
        raise AppError("الحساب المختار غير موجود.", 404)

    to_account_id: int | None = None
    category_id: int | None = None

    if tx_type == "transfer":
        to_account_id = validate_int_id(payload.get("to_account_id"), field_name="الحساب المحوَّل إليه")
        if to_account_id == account_id:
            raise AppError("لا يمكن التحويل من الحساب إلى نفس الحساب.")
        to_row = conn.execute("SELECT id FROM accounts WHERE id = ?", (to_account_id,)).fetchone()
        if to_row is None:
            raise AppError("الحساب المحوَّل إليه غير موجود.", 404)
        # التحويل الداخلي لا يحمل تصنيف دخل/مصروف حتى لا يدخل في التقارير
        category_id = None
    else:
        category_id = validate_int_id(payload.get("category_id"), field_name="التصنيف")
        cat_row = conn.execute(
            "SELECT id, group_type FROM categories WHERE id = ?",
            (category_id,),
        ).fetchone()
        if cat_row is None:
            raise AppError("التصنيف المختار غير موجود.", 404)

        if tx_type == "income" and cat_row["group_type"] != "income":
            raise AppError("يجب اختيار تصنيف من مجموعة (مداخيل) لعمليات الدخل.")
        if tx_type == "expense" and cat_row["group_type"] not in EXPENSE_GROUPS:
            raise AppError("يجب اختيار تصنيف من مجموعات المصاريف لعمليات المصروف.")

    return tx_type, amount_cents, tx_date, account_id, to_account_id, category_id, note


def _row_to_transaction(row: sqlite3.Row) -> dict[str, Any]:
    """تحويل سجل SQLite لعملية إلى قاموس منسق للواجهة."""
    tx_type = row["tx_type"]
    group_type = row["group_type"] if tx_type != "transfer" else "transfer"
    group_label = GROUP_LABELS[row["group_type"]] if row["group_type"] else "تحويل داخلي"
    category_name = row["category_name"] if row["category_name"] else "تحويل داخلي"

    return {
        "id": int(row["id"]),
        "tx_type": tx_type,
        "tx_type_label": TX_TYPE_LABELS[tx_type],
        "amount_cents": int(row["amount_cents"]),
        "amount": cents_to_amount(int(row["amount_cents"])),
        "amount_str": cents_to_str(int(row["amount_cents"])),
        "tx_date": row["tx_date"],
        "account_id": int(row["account_id"]),
        "account_name": row["account_name"],
        "to_account_id": int(row["to_account_id"]) if row["to_account_id"] is not None else None,
        "to_account_name": row["to_account_name"] or "",
        "category_id": int(row["category_id"]) if row["category_id"] is not None else None,
        "category_name": category_name,
        "group_type": group_type,
        "group_label": group_label,
        "note": row["note"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


_TX_SELECT_SQL = """
    SELECT
        t.id,
        t.tx_type,
        t.amount_cents,
        t.tx_date,
        t.account_id,
        a.name AS account_name,
        t.to_account_id,
        ta.name AS to_account_name,
        t.category_id,
        c.name AS category_name,
        c.group_type AS group_type,
        t.note,
        t.created_at,
        t.updated_at
    FROM transactions t
    JOIN accounts a ON a.id = t.account_id
    LEFT JOIN accounts ta ON ta.id = t.to_account_id
    LEFT JOIN categories c ON c.id = t.category_id
"""


def create_transaction(payload: dict[str, Any], db_path: Path = DB_PATH) -> dict[str, Any]:
    """إضافة عملية جديدة (دخل أو مصروف أو تحويل داخلي)."""
    with get_connection(db_path) as conn:
        tx_type, amount_cents, tx_date, account_id, to_account_id, category_id, note = (
            _validate_transaction_payload(conn, payload)
        )
        now = _now_iso()
        cur = conn.execute(
            """
            INSERT INTO transactions
                (tx_type, amount_cents, tx_date, account_id, to_account_id, category_id, note, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (tx_type, amount_cents, tx_date, account_id, to_account_id, category_id, note, now, now),
        )
        row = conn.execute(
            _TX_SELECT_SQL + " WHERE t.id = ?",
            (int(cur.lastrowid),),
        ).fetchone()

    return {"transaction": _row_to_transaction(row)}


def update_transaction(tx_id: int, payload: dict[str, Any], db_path: Path = DB_PATH) -> dict[str, Any]:
    """تعديل عملية موجودة مع إعادة التحقق من جميع الحقول."""
    tx_id = validate_int_id(tx_id, field_name="معرّف العملية")
    with get_connection(db_path) as conn:
        exists = conn.execute("SELECT id FROM transactions WHERE id = ?", (tx_id,)).fetchone()
        if exists is None:
            raise AppError("العملية المطلوبة غير موجودة.", 404)

        tx_type, amount_cents, tx_date, account_id, to_account_id, category_id, note = (
            _validate_transaction_payload(conn, payload)
        )
        conn.execute(
            """
            UPDATE transactions
            SET tx_type = ?, amount_cents = ?, tx_date = ?, account_id = ?,
                to_account_id = ?, category_id = ?, note = ?, updated_at = ?
            WHERE id = ?
            """,
            (tx_type, amount_cents, tx_date, account_id, to_account_id, category_id, note, _now_iso(), tx_id),
        )
        row = conn.execute(_TX_SELECT_SQL + " WHERE t.id = ?", (tx_id,)).fetchone()

    return {"transaction": _row_to_transaction(row)}


def delete_transaction(tx_id: int, db_path: Path = DB_PATH) -> dict[str, Any]:
    """حذف عملية من قاعدة البيانات."""
    tx_id = validate_int_id(tx_id, field_name="معرّف العملية")
    with get_connection(db_path) as conn:
        cur = conn.execute("DELETE FROM transactions WHERE id = ?", (tx_id,))
        if cur.rowcount == 0:
            raise AppError("العملية المطلوبة غير موجودة.", 404)
    return {"deleted_id": tx_id}


def list_transactions(
    *,
    period: str = "all",
    date_from: str = "",
    date_to: str = "",
    tx_type: str = "",
    account_id: str | int = "",
    group_type: str = "",
    search: str = "",
    limit: int | None = None,
    reference_date: datetime.date | None = None,
    db_path: Path = DB_PATH,
) -> dict[str, Any]:
    """جلب العمليات مع دعم البحث النصي والفلاتر المتعددة باستعلامات معلمة."""
    today = reference_date or datetime.date.today()
    clauses: list[str] = []
    params: list[Any] = []

    period = (period or "all").strip()
    if period == "today":
        clauses.append("t.tx_date = ?")
        params.append(today.isoformat())
    elif period == "week":
        start, end = get_week_bounds(today)
        clauses.append("t.tx_date BETWEEN ? AND ?")
        params.extend([start.isoformat(), end.isoformat()])
    elif period == "month":
        start, end = get_month_bounds(today)
        clauses.append("t.tx_date BETWEEN ? AND ?")
        params.extend([start.isoformat(), end.isoformat()])
    elif period == "custom":
        if date_from:
            valid_from = validate_date(date_from, field_name="تاريخ البداية")
            clauses.append("t.tx_date >= ?")
            params.append(valid_from)
        if date_to:
            valid_to = validate_date(date_to, field_name="تاريخ النهاية")
            clauses.append("t.tx_date <= ?")
            params.append(valid_to)
    elif period != "all":
        raise AppError("فلتر الفترة الزمنية غير صالح.")

    tx_type = (tx_type or "").strip()
    if tx_type:
        if tx_type not in TX_TYPE_LABELS:
            raise AppError("فلتر نوع العملية غير صالح.")
        clauses.append("t.tx_type = ?")
        params.append(tx_type)

    if account_id not in ("", None):
        acc_id_int = validate_int_id(account_id, field_name="الحساب")
        clauses.append("(t.account_id = ? OR t.to_account_id = ?)")
        params.extend([acc_id_int, acc_id_int])

    group_type = (group_type or "").strip()
    if group_type:
        if group_type == "transfer":
            clauses.append("t.tx_type = 'transfer'")
        elif group_type in GROUP_LABELS:
            clauses.append("c.group_type = ?")
            params.append(group_type)
        else:
            raise AppError("فلتر مجموعة التصنيف غير صالح.")

    search_clean = validate_text(search or "", field_name="نص البحث", max_len=MAX_SEARCH_LENGTH)
    if search_clean:
        pattern = f"%{_escape_like(search_clean)}%"
        clauses.append(
            """(
                t.note LIKE ? ESCAPE '\\'
                OR COALESCE(c.name, '') LIKE ? ESCAPE '\\'
                OR a.name LIKE ? ESCAPE '\\'
                OR COALESCE(ta.name, '') LIKE ? ESCAPE '\\'
                OR t.tx_date LIKE ? ESCAPE '\\'
                OR (t.tx_type = 'transfer' AND 'تحويل داخلي' LIKE ? ESCAPE '\\')
            )"""
        )
        params.extend([pattern, pattern, pattern, pattern, pattern, pattern])

    where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    order_sql = " ORDER BY t.tx_date DESC, t.id DESC"
    limit_sql = ""
    query_params = list(params)
    if limit is not None:
        safe_limit = max(1, min(int(limit), 500))
        limit_sql = " LIMIT ?"
        query_params.append(safe_limit)

    with get_connection(db_path) as conn:
        rows = conn.execute(_TX_SELECT_SQL + where_sql + order_sql + limit_sql, query_params).fetchall()
        summary_row = conn.execute(
            """
            SELECT
                COUNT(*) AS cnt,
                COALESCE(SUM(CASE WHEN t.tx_type = 'income' THEN t.amount_cents ELSE 0 END), 0) AS income_cents,
                COALESCE(SUM(CASE WHEN t.tx_type = 'expense' THEN t.amount_cents ELSE 0 END), 0) AS expense_cents,
                COALESCE(SUM(CASE WHEN t.tx_type = 'transfer' THEN t.amount_cents ELSE 0 END), 0) AS transfer_cents
            FROM transactions t
            JOIN accounts a ON a.id = t.account_id
            LEFT JOIN accounts ta ON ta.id = t.to_account_id
            LEFT JOIN categories c ON c.id = t.category_id
            """
            + where_sql,
            params,
        ).fetchone()

    transactions = [_row_to_transaction(r) for r in rows]
    income_c = int(summary_row["income_cents"])
    expense_c = int(summary_row["expense_cents"])
    transfer_c = int(summary_row["transfer_cents"])

    return {
        "transactions": transactions,
        "summary": {
            "count": int(summary_row["cnt"]),
            "income_cents": income_c,
            "income": cents_to_amount(income_c),
            "expense_cents": expense_c,
            "expense": cents_to_amount(expense_c),
            "transfer_cents": transfer_c,
            "transfer": cents_to_amount(transfer_c),
            "net_cents": income_c - expense_c,
            "net": cents_to_amount(income_c - expense_c),
        },
    }


# ---------------------------------------------------------------------------
# لوحة الملخص والتقارير والرسوم البيانية (Dashboard)
# ---------------------------------------------------------------------------

def get_dashboard(
    *,
    chart_period: str = "month",
    reference_date: datetime.date | None = None,
    db_path: Path = DB_PATH,
) -> dict[str, Any]:
    """حساب كل مؤشرات لوحة الملخص: اليوم، الأسبوع، الشهر، النزيف الصامت، والرسوم البيانية."""
    today = reference_date or datetime.date.today()
    today_str = today.isoformat()
    week_start, week_end = get_week_bounds(today)
    month_start, month_end = get_month_bounds(today)

    # تحديد نطاق الرسم البياني لتوزيع المصاريف
    chart_period = (chart_period or "month").strip()
    chart_where = "t.tx_type = 'expense'"
    chart_params: list[Any] = []
    if chart_period == "month":
        chart_where += " AND t.tx_date BETWEEN ? AND ?"
        chart_params.extend([month_start.isoformat(), month_end.isoformat()])
        chart_period_label = "هذا الشهر"
    elif chart_period == "week":
        chart_where += " AND t.tx_date BETWEEN ? AND ?"
        chart_params.extend([week_start.isoformat(), week_end.isoformat()])
        chart_period_label = "هذا الأسبوع"
    elif chart_period == "30d":
        start_30 = today - datetime.timedelta(days=29)
        chart_where += " AND t.tx_date BETWEEN ? AND ?"
        chart_params.extend([start_30.isoformat(), today_str])
        chart_period_label = "آخر 30 يومًا"
    elif chart_period == "all":
        chart_period_label = "كل الوقت"
    else:
        raise AppError("فترة الرسم البياني غير صالحة.")

    with get_connection(db_path) as conn:
        # الإعدادات
        settings_rows = conn.execute("SELECT key, value FROM settings").fetchall()
        raw_settings = {r["key"]: r["value"] for r in settings_rows}
        weekly_budget_cents = int(
            raw_settings.get("weekly_budget_cents", DEFAULT_SETTINGS["weekly_budget_cents"])
        )
        theme = raw_settings.get("theme", "light")
        if theme not in ("light", "dark"):
            theme = "light"

        # الحسابات والأرصدة
        accounts, account_totals = _calculate_accounts_with_conn(conn)

        # ملخص اليوم
        today_row = conn.execute(
            """
            SELECT
                COALESCE(SUM(CASE WHEN tx_type = 'income' THEN amount_cents ELSE 0 END), 0) AS inc,
                COALESCE(SUM(CASE WHEN tx_type = 'expense' THEN amount_cents ELSE 0 END), 0) AS exp,
                COUNT(*) AS cnt
            FROM transactions
            WHERE tx_date = ?
            """,
            (today_str,),
        ).fetchone()

        # ملخص الأسبوع الحالي (الاثنين إلى الأحد)
        week_row = conn.execute(
            """
            SELECT
                COALESCE(SUM(CASE WHEN tx_type = 'income' THEN amount_cents ELSE 0 END), 0) AS inc,
                COALESCE(SUM(CASE WHEN tx_type = 'expense' THEN amount_cents ELSE 0 END), 0) AS exp
            FROM transactions
            WHERE tx_date BETWEEN ? AND ?
            """,
            (week_start.isoformat(), week_end.isoformat()),
        ).fetchone()

        # ملخص الشهر الحالي + النزيف الصامت
        month_row = conn.execute(
            """
            SELECT
                COALESCE(SUM(CASE WHEN t.tx_type = 'income' THEN t.amount_cents ELSE 0 END), 0) AS inc,
                COALESCE(SUM(CASE WHEN t.tx_type = 'expense' THEN t.amount_cents ELSE 0 END), 0) AS exp,
                COALESCE(SUM(
                    CASE WHEN t.tx_type = 'expense' AND c.group_type = 'silent_drain'
                    THEN t.amount_cents ELSE 0 END
                ), 0) AS silent_exp
            FROM transactions t
            LEFT JOIN categories c ON c.id = t.category_id
            WHERE t.tx_date BETWEEN ? AND ?
            """,
            (month_start.isoformat(), month_end.isoformat()),
        ).fetchone()

        # أعلى تصنيف في النزيف الصامت هذا الشهر
        top_silent_row = conn.execute(
            """
            SELECT
                c.name AS name,
                SUM(t.amount_cents) AS total_cents
            FROM transactions t
            JOIN categories c ON c.id = t.category_id
            WHERE t.tx_type = 'expense'
              AND c.group_type = 'silent_drain'
              AND t.tx_date BETWEEN ? AND ?
            GROUP BY c.id, c.name
            ORDER BY total_cents DESC
            LIMIT 1
            """,
            (month_start.isoformat(), month_end.isoformat()),
        ).fetchone()

        # توزيع المصاريف حسب المجموعة
        group_rows = conn.execute(
            f"""
            SELECT
                c.group_type AS group_type,
                COALESCE(SUM(t.amount_cents), 0) AS total_cents,
                COUNT(*) AS tx_count
            FROM transactions t
            JOIN categories c ON c.id = t.category_id
            WHERE {chart_where}
            GROUP BY c.group_type
            """,
            chart_params,
        ).fetchall()

        # توزيع المصاريف حسب التصنيف
        category_rows = conn.execute(
            f"""
            SELECT
                c.id AS category_id,
                c.name AS name,
                c.group_type AS group_type,
                COALESCE(SUM(t.amount_cents), 0) AS total_cents,
                COUNT(*) AS tx_count
            FROM transactions t
            JOIN categories c ON c.id = t.category_id
            WHERE {chart_where}
            GROUP BY c.id, c.name, c.group_type
            ORDER BY total_cents DESC, c.name ASC
            """,
            chart_params,
        ).fetchall()

        # المصاريف اليومية لآخر 14 يومًا (مع فصل النزيف الصامت وإرفاق الدخل للتلميح)
        start_14 = today - datetime.timedelta(days=13)
        daily_rows = conn.execute(
            """
            SELECT
                t.tx_date AS tx_date,
                COALESCE(SUM(CASE WHEN t.tx_type = 'expense' THEN t.amount_cents ELSE 0 END), 0) AS exp_cents,
                COALESCE(SUM(
                    CASE WHEN t.tx_type = 'expense' AND c.group_type = 'silent_drain'
                    THEN t.amount_cents ELSE 0 END
                ), 0) AS silent_cents,
                COALESCE(SUM(CASE WHEN t.tx_type = 'income' THEN t.amount_cents ELSE 0 END), 0) AS inc_cents
            FROM transactions t
            LEFT JOIN categories c ON c.id = t.category_id
            WHERE t.tx_date BETWEEN ? AND ?
            GROUP BY t.tx_date
            """,
            (start_14.isoformat(), today_str),
        ).fetchall()

        # أحدث 6 عمليات للعرض السريع في لوحة الملخص
        recent_rows = conn.execute(
            _TX_SELECT_SQL + " ORDER BY t.tx_date DESC, t.id DESC LIMIT 6"
        ).fetchall()

    # معالجة أرقام اليوم
    today_inc = int(today_row["inc"])
    today_exp = int(today_row["exp"])

    # معالجة الأسبوع وسقف الميزانية
    week_inc = int(week_row["inc"])
    week_exp = int(week_row["exp"])
    week_remaining = weekly_budget_cents - week_exp
    week_pct = round((week_exp / weekly_budget_cents) * 100.0, 1) if weekly_budget_cents > 0 else 0.0
    if week_pct > 100.0:
        week_status = "over"
        week_status_label = "تجاوزت السقف"
    elif week_pct >= 75.0:
        week_status = "warning"
        week_status_label = "اقتربت من السقف"
    else:
        week_status = "ok"
        week_status_label = "ضمن الميزانية"

    # معالجة الشهر ونسبة الادخار
    month_inc = int(month_row["inc"])
    month_exp = int(month_row["exp"])
    month_net = month_inc - month_exp
    savings_rate_pct: float | None = (
        round((month_net / month_inc) * 100.0, 1) if month_inc > 0 else None
    )

    # معالجة النزيف الصامت هذا الشهر
    silent_cents = int(month_row["silent_exp"])
    silent_pct = round((silent_cents / month_exp) * 100.0, 1) if month_exp > 0 else 0.0
    top_silent = (
        {
            "name": top_silent_row["name"],
            "amount_cents": int(top_silent_row["total_cents"]),
            "amount": cents_to_amount(int(top_silent_row["total_cents"])),
        }
        if top_silent_row is not None
        else None
    )

    # تجميع بيانات توزيع المصاريف
    group_map = {r["group_type"]: (int(r["total_cents"]), int(r["tx_count"])) for r in group_rows}
    chart_total_cents = sum(v[0] for v in group_map.values())

    by_group = []
    for g in EXPENSE_GROUPS:
        total_c, tx_cnt = group_map.get(g, (0, 0))
        by_group.append(
            {
                "group_type": g,
                "group_label": GROUP_LABELS[g],
                "total_cents": total_c,
                "total": cents_to_amount(total_c),
                "tx_count": tx_cnt,
                "pct": round((total_c / chart_total_cents) * 100.0, 1) if chart_total_cents > 0 else 0.0,
            }
        )

    by_category = [
        {
            "category_id": int(r["category_id"]),
            "name": r["name"],
            "group_type": r["group_type"],
            "group_label": GROUP_LABELS[r["group_type"]],
            "total_cents": int(r["total_cents"]),
            "total": cents_to_amount(int(r["total_cents"])),
            "tx_count": int(r["tx_count"]),
            "pct": round((int(r["total_cents"]) / chart_total_cents) * 100.0, 1) if chart_total_cents > 0 else 0.0,
        }
        for r in category_rows
    ]

    # بناء مصفوفة الأيام الـ 14 كاملةً حتى للأيام الصفرية
    daily_map = {
        r["tx_date"]: (int(r["exp_cents"]), int(r["silent_cents"]), int(r["inc_cents"]))
        for r in daily_rows
    }
    daily_14 = []
    for offset in range(13, -1, -1):
        d = today - datetime.timedelta(days=offset)
        ds = d.isoformat()
        exp_c, sil_c, inc_c = daily_map.get(ds, (0, 0, 0))
        daily_14.append(
            {
                "date": ds,
                "label": f"{d.day:02d}/{d.month:02d}",
                "expense_cents": exp_c,
                "expense": cents_to_amount(exp_c),
                "silent_cents": sil_c,
                "silent": cents_to_amount(sil_c),
                "regular_expense": cents_to_amount(max(0, exp_c - sil_c)),
                "income_cents": inc_c,
                "income": cents_to_amount(inc_c),
                "is_today": d == today,
            }
        )

    return {
        "today_date": today_str,
        "settings": {
            "weekly_budget_cents": weekly_budget_cents,
            "weekly_budget": cents_to_amount(weekly_budget_cents),
            "weekly_budget_str": cents_to_str(weekly_budget_cents),
            "daily_pace": cents_to_amount(round(weekly_budget_cents / 7)),
            "currency": raw_settings.get("currency", "MAD"),
            "currency_label": raw_settings.get("currency_label", "د.م"),
            "theme": theme,
        },
        "today": {
            "date": today_str,
            "income_cents": today_inc,
            "income": cents_to_amount(today_inc),
            "expense_cents": today_exp,
            "expense": cents_to_amount(today_exp),
            "net_cents": today_inc - today_exp,
            "net": cents_to_amount(today_inc - today_exp),
            "tx_count": int(today_row["cnt"]),
        },
        "week": {
            "start": week_start.isoformat(),
            "end": week_end.isoformat(),
            "income_cents": week_inc,
            "income": cents_to_amount(week_inc),
            "expense_cents": week_exp,
            "expense": cents_to_amount(week_exp),
            "budget_cents": weekly_budget_cents,
            "budget": cents_to_amount(weekly_budget_cents),
            "remaining_cents": week_remaining,
            "remaining": cents_to_amount(week_remaining),
            "progress_pct": week_pct,
            "status": week_status,
            "status_label": week_status_label,
        },
        "month": {
            "start": month_start.isoformat(),
            "end": month_end.isoformat(),
            "income_cents": month_inc,
            "income": cents_to_amount(month_inc),
            "expense_cents": month_exp,
            "expense": cents_to_amount(month_exp),
            "net_cents": month_net,
            "net": cents_to_amount(month_net),
            "savings_rate_pct": savings_rate_pct,
        },
        "silent_drain": {
            "amount_cents": silent_cents,
            "amount": cents_to_amount(silent_cents),
            "pct_of_month_expenses": silent_pct,
            "top_category": top_silent,
        },
        "accounts": accounts,
        "account_totals": account_totals,
        "charts": {
            "period": chart_period,
            "period_label": chart_period_label,
            "total_expense_cents": chart_total_cents,
            "total_expense": cents_to_amount(chart_total_cents),
            "by_group": by_group,
            "by_category": by_category,
            "daily_14": daily_14,
        },
        "recent_transactions": [_row_to_transaction(r) for r in recent_rows],
    }


# ---------------------------------------------------------------------------
# تصدير CSV والنسخ الاحتياطي (CSV & Backup)
# ---------------------------------------------------------------------------

def export_transactions_csv(
    *,
    period: str = "all",
    date_from: str = "",
    date_to: str = "",
    tx_type: str = "",
    account_id: str | int = "",
    group_type: str = "",
    search: str = "",
    reference_date: datetime.date | None = None,
    db_path: Path = DB_PATH,
) -> bytes:
    """تصدير العمليات بصيغة CSV بترميز UTF-8-SIG لظهور العربية بشكل سليم في Excel."""
    result = list_transactions(
        period=period,
        date_from=date_from,
        date_to=date_to,
        tx_type=tx_type,
        account_id=account_id,
        group_type=group_type,
        search=search,
        reference_date=reference_date,
        db_path=db_path,
    )

    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerow(
        [
            "رقم العملية",
            "التاريخ",
            "النوع",
            "المبلغ (د.م)",
            "الحساب / من حساب",
            "إلى حساب",
            "المجموعة",
            "التصنيف",
            "ملاحظة",
        ]
    )

    for tx in result["transactions"]:
        writer.writerow(
            [
                tx["id"],
                tx["tx_date"],
                _csv_safe(tx["tx_type_label"]),
                tx["amount_str"],
                _csv_safe(tx["account_name"]),
                _csv_safe(tx["to_account_name"]),
                _csv_safe(tx["group_label"]),
                _csv_safe(tx["category_name"]),
                _csv_safe(tx["note"]),
            ]
        )

    return buffer.getvalue().encode("utf-8-sig")


def list_backups(backups_dir: Path = BACKUPS_DIR) -> list[dict[str, Any]]:
    """سرد ملفات النسخ الاحتياطي الموجودة في مجلد backups مرتبة من الأحدث."""
    backups_dir = Path(backups_dir)
    if not backups_dir.exists():
        return []

    items = []
    for path in backups_dir.iterdir():
        if path.is_file() and path.suffix.lower() == ".db":
            stat = path.stat()
            modified = datetime.datetime.fromtimestamp(stat.st_mtime)
            items.append(
                {
                    "filename": path.name,
                    "size_bytes": stat.st_size,
                    "size_kb": round(stat.st_size / 1024.0, 1),
                    "created_at": modified.strftime("%Y-%m-%d %H:%M:%S"),
                    "_mtime": stat.st_mtime,
                }
            )

    items.sort(key=lambda x: x["_mtime"], reverse=True)
    for item in items:
        item.pop("_mtime", None)
    return items


def create_backup(db_path: Path = DB_PATH, backups_dir: Path = BACKUPS_DIR) -> dict[str, Any]:
    """إنشاء نسخة احتياطية ذرّية وآمنة من قاعدة البيانات داخل مجلد backups/."""
    db_path = Path(db_path)
    backups_dir = Path(backups_dir)
    if not db_path.exists():
        raise AppError("لم يتم العثور على ملف قاعدة البيانات.", 404)

    backups_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    backup_path = backups_dir / f"expenses_backup_{stamp}.db"
    counter = 1
    while backup_path.exists():
        backup_path = backups_dir / f"expenses_backup_{stamp}_{counter}.db"
        counter += 1

    # استخدام واجهة sqlite3.backup لضمان اتساق النسخة حتى أثناء عمل الخادم
    src_conn = sqlite3.connect(str(db_path), timeout=15.0)
    dst_conn = sqlite3.connect(str(backup_path), timeout=15.0)
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()

    stat = backup_path.stat()
    return {
        "filename": backup_path.name,
        "path": str(backup_path),
        "size_bytes": stat.st_size,
        "size_kb": round(stat.st_size / 1024.0, 1),
        "created_at": datetime.datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
        "backups": list_backups(backups_dir),
    }
