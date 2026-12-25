from __future__ import annotations

import csv
import datetime
import io
import json
import re
import sqlite3
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Iterator

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "expenses.db"
BACKUPS_DIR = BASE_DIR / "backups"
CURRENCIES_FILE = BASE_DIR / "static" / "currencies.json"

MAX_AMOUNT_WHOLE = 1_000_000_000
MAX_NOTE_LENGTH = 300
MAX_NAME_LENGTH = 100
MAX_SEARCH_LENGTH = 100


def _load_currencies() -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    data = json.loads(CURRENCIES_FILE.read_text(encoding="utf-8"))
    by_code: dict[str, dict[str, Any]] = {}
    for item in data:
        code = str(item["code"]).upper()
        by_code[code] = {
            "code": code,
            "name_ar": str(item["name_ar"]),
            "name_en": str(item["name_en"]),
            "symbol": str(item["symbol"]),
            "decimals": int(item.get("decimals", 2)),
        }
    return list(by_code.values()), by_code


CURRENCIES, CURRENCY_MAP = _load_currencies()

GROUP_LABELS: dict[str, str] = {
    "income": "مداخيل",
    "expense": "مصاريف",
    "essential": "أساسيات ثابتة",
    "silent_drain": "نزيف صامت",
    "investment": "استثمار وتعلم",
}

EXPENSE_GROUPS = ("expense", "essential", "silent_drain", "investment")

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
    "weekly_budget_cents": "70000",
    "default_currency": "MAD",
    "theme": "light",
}

_AMOUNT_RE = re.compile(r"^\d+([.,]\d+)?$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CTRL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_WS_RE = re.compile(r"\s+")


class AppError(Exception):
    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _now_iso() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def get_currency_info(code: str) -> dict[str, Any]:
    key = (code or "").strip().upper()
    if key in CURRENCY_MAP:
        return CURRENCY_MAP[key]
    return CURRENCY_MAP["MAD"]


def currency_decimals(code: str) -> int:
    return int(get_currency_info(code)["decimals"])


def validate_currency(raw_value: Any, *, field_name: str = "العملة") -> str:
    if not isinstance(raw_value, str):
        raise AppError(f"{field_name} غير صالحة.")
    text = _WS_RE.sub(" ", _CTRL_CHARS_RE.sub("", raw_value)).strip()
    if not text:
        raise AppError(f"يرجى اختيار {field_name}.")

    upper = text.upper()
    if upper in CURRENCY_MAP:
        return upper

    # Accept datalist-style inputs such as "USD - دولار أمريكي"
    first_token = upper.split(" ")[0].split("-")[0].strip()
    if len(first_token) == 3 and first_token in CURRENCY_MAP:
        return first_token

    lower = text.lower()
    for code, info in CURRENCY_MAP.items():
        if info["name_ar"].lower() == lower or info["name_en"].lower() == lower:
            return code

    raise AppError(f"كود {field_name} ({text}) غير موجود ضمن عملات ISO 4217.")


def units_to_amount(units: int, currency_code: str) -> float:
    dec = currency_decimals(currency_code)
    if dec == 0:
        return float(int(units))
    return round(int(units) / (10 ** dec), dec)


def units_to_str(units: int, currency_code: str) -> str:
    dec = currency_decimals(currency_code)
    sign = "-" if units < 0 else ""
    value = abs(int(units))
    if dec == 0:
        return f"{sign}{value}"
    factor = 10 ** dec
    return f"{sign}{value // factor}.{value % factor:0{dec}d}"


def parse_amount_units(
    raw_value: Any,
    currency_code: str = "MAD",
    *,
    allow_zero: bool = False,
    field_name: str = "المبلغ",
) -> int:
    # Store money as integer minor units to avoid floating-point rounding drift.
    dec_places = currency_decimals(currency_code)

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
        raise AppError(f"{field_name} غير صالح. استخدم أرقامًا فقط.")

    normalized = text.replace(",", ".")
    if "." in normalized:
        frac_len = len(normalized.split(".")[1])
        if frac_len > dec_places:
            if dec_places == 0:
                raise AppError(f"العملة {currency_code} لا تقبل خانات عشرية.")
            raise AppError(f"العملة {currency_code} تقبل بحد أقصى {dec_places} أرقام بعد الفاصلة.")

    try:
        dec = Decimal(normalized)
    except InvalidOperation as exc:
        raise AppError(f"{field_name} غير صالح.") from exc

    if dec > MAX_AMOUNT_WHOLE:
        raise AppError(f"{field_name} يتجاوز الحد الأقصى المسموح به.")

    factor = 10 ** dec_places
    units = int((dec * factor).to_integral_exact())
    if allow_zero:
        if units < 0:
            raise AppError(f"لا يُسمح بأن يكون {field_name} سالبًا.")
    else:
        if units <= 0:
            raise AppError(f"يجب أن يكون {field_name} أكبر من صفر.")

    return units


def normalize_name(raw_value: Any, *, field_name: str, required: bool = True) -> str:
    if raw_value is None:
        text = ""
    elif isinstance(raw_value, str):
        text = _WS_RE.sub(" ", _CTRL_CHARS_RE.sub("", raw_value)).strip()
    else:
        raise AppError(f"{field_name} غير صالح.")

    if required and not text:
        raise AppError(f"{field_name} مطلوب ولا يمكن تركه فارغًا.")

    if len(text) > MAX_NAME_LENGTH:
        raise AppError(f"{field_name} طويل جدًا (الحد الأقصى {MAX_NAME_LENGTH} حرفًا).")

    return text


def validate_date(raw_date: Any, *, field_name: str = "التاريخ") -> str:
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
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _csv_safe(value: Any) -> str:
    text = "" if value is None else str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def get_week_bounds(today: datetime.date) -> tuple[datetime.date, datetime.date]:
    start = today - datetime.timedelta(days=today.weekday())
    end = start + datetime.timedelta(days=6)
    return start, end


def get_month_bounds(today: datetime.date) -> tuple[datetime.date, datetime.date]:
    start = today.replace(day=1)
    if start.month == 12:
        next_month = start.replace(year=start.year + 1, month=1)
    else:
        next_month = start.replace(month=start.month + 1)
    end = next_month - datetime.timedelta(days=1)
    return start, end


@contextmanager
def get_connection(db_path: Path = DB_PATH) -> Iterator[sqlite3.Connection]:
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


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    return {row["name"] for row in rows}


def _migrate_categories_table_if_needed(conn: sqlite3.Connection) -> None:
    """SQLite cannot alter a CHECK constraint in place; rebuild categories to allow 'expense'."""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'categories'"
    ).fetchone()
    if row is None or not row["sql"]:
        return
    if "'expense'" in row["sql"]:
        return

    conn.execute("PRAGMA foreign_keys = OFF;")
    try:
        conn.execute(
            """
            CREATE TABLE categories_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL COLLATE NOCASE,
                group_type TEXT NOT NULL
                    CHECK(group_type IN ('income', 'expense', 'essential', 'silent_drain', 'investment')),
                sort_order INTEGER NOT NULL DEFAULT 0,
                UNIQUE(name, group_type)
            )
            """
        )
        conn.execute(
            """
            INSERT INTO categories_new (id, name, group_type, sort_order)
            SELECT id, name, group_type, sort_order FROM categories
            """
        )
        conn.execute("DROP TABLE categories")
        conn.execute("ALTER TABLE categories_new RENAME TO categories")
    finally:
        conn.execute("PRAGMA foreign_keys = ON;")


def init_db(db_path: Path = DB_PATH) -> None:
    with get_connection(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS accounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE COLLATE NOCASE,
                account_type TEXT NOT NULL DEFAULT 'spending'
                    CHECK(account_type IN ('spending', 'savings')),
                initial_balance_cents INTEGER NOT NULL DEFAULT 0
                    CHECK(initial_balance_cents >= 0),
                currency TEXT NOT NULL DEFAULT 'MAD',
                note TEXT NOT NULL DEFAULT '',
                sort_order INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )
            """
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS categories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL COLLATE NOCASE,
                group_type TEXT NOT NULL
                    CHECK(group_type IN ('income', 'expense', 'essential', 'silent_drain', 'investment')),
                sort_order INTEGER NOT NULL DEFAULT 0,
                UNIQUE(name, group_type)
            )
            """
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tx_type TEXT NOT NULL
                    CHECK(tx_type IN ('income', 'expense', 'transfer')),
                amount_cents INTEGER NOT NULL
                    CHECK(amount_cents > 0),
                currency TEXT NOT NULL DEFAULT 'MAD',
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

        if "currency" not in _table_columns(conn, "accounts"):
            conn.execute("ALTER TABLE accounts ADD COLUMN currency TEXT NOT NULL DEFAULT 'MAD'")
        if "currency" not in _table_columns(conn, "transactions"):
            conn.execute("ALTER TABLE transactions ADD COLUMN currency TEXT NOT NULL DEFAULT 'MAD'")
        _migrate_categories_table_if_needed(conn)

        conn.execute("CREATE INDEX IF NOT EXISTS idx_tx_date ON transactions(tx_date)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tx_type ON transactions(tx_type)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tx_currency ON transactions(currency)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tx_account ON transactions(account_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tx_to_account ON transactions(to_account_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tx_category ON transactions(category_id)")

        for key, value in DEFAULT_SETTINGS.items():
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                (key, value),
            )


def reset_defaults_and_clear_data(db_path: Path = DB_PATH) -> None:
    with get_connection(db_path) as conn:
        conn.execute("DELETE FROM transactions")
        conn.execute("DELETE FROM accounts")
        conn.execute("DELETE FROM categories")
        conn.execute("DELETE FROM sqlite_sequence WHERE name IN ('transactions', 'accounts', 'categories')")


def get_settings(db_path: Path = DB_PATH) -> dict[str, Any]:
    with get_connection(db_path) as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
    raw = {row["key"]: row["value"] for row in rows}

    default_currency = raw.get("default_currency") or raw.get("currency") or "MAD"
    if default_currency not in CURRENCY_MAP:
        default_currency = "MAD"

    weekly_budget_cents = int(raw.get("weekly_budget_cents", DEFAULT_SETTINGS["weekly_budget_cents"]))
    theme = raw.get("theme", "light")
    if theme not in ("light", "dark"):
        theme = "light"

    return {
        "weekly_budget_cents": weekly_budget_cents,
        "weekly_budget": units_to_amount(weekly_budget_cents, default_currency),
        "weekly_budget_str": units_to_str(weekly_budget_cents, default_currency),
        "default_currency": default_currency,
        "theme": theme,
    }


def update_settings(payload: dict[str, Any], db_path: Path = DB_PATH) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise AppError("بيانات الإعدادات غير صالحة.")

    current = get_settings(db_path)
    target_currency = current["default_currency"]
    updates: list[tuple[str, str]] = []

    if "default_currency" in payload:
        target_currency = validate_currency(payload["default_currency"], field_name="العملة الافتراضية")
        updates.append(("default_currency", target_currency))

    if "weekly_budget" in payload:
        units = parse_amount_units(payload["weekly_budget"], target_currency, allow_zero=False, field_name="سقف المصروف الأسبوعي")
        updates.append(("weekly_budget_cents", str(units)))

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


def _find_or_create_account(conn: sqlite3.Connection, raw_name: Any, currency: str) -> int:
    name = normalize_name(raw_name, field_name="اسم الحساب", required=True)
    row = conn.execute("SELECT id FROM accounts WHERE name = ? COLLATE NOCASE", (name,)).fetchone()
    if row is not None:
        return int(row["id"])

    max_order = conn.execute("SELECT COALESCE(MAX(sort_order), 0) FROM accounts").fetchone()[0]
    cur = conn.execute(
        """
        INSERT INTO accounts
            (name, account_type, initial_balance_cents, currency, note, sort_order, created_at)
        VALUES (?, 'spending', 0, ?, '', ?, ?)
        """,
        (name, currency, int(max_order) + 1, _now_iso()),
    )
    return int(cur.lastrowid)


def _find_or_create_category(conn: sqlite3.Connection, raw_name: Any, tx_type: str) -> int:
    name = normalize_name(raw_name, field_name="التصنيف", required=True)
    target_group = "income" if tx_type == "income" else "expense"

    if tx_type == "income":
        row = conn.execute(
            "SELECT id FROM categories WHERE name = ? COLLATE NOCASE AND group_type = 'income'",
            (name,),
        ).fetchone()
    else:
        row = conn.execute(
            """
            SELECT id FROM categories
            WHERE name = ? COLLATE NOCASE
              AND group_type IN ('expense', 'essential', 'silent_drain', 'investment')
            """,
            (name,),
        ).fetchone()

    if row is not None:
        return int(row["id"])

    max_order = conn.execute(
        "SELECT COALESCE(MAX(sort_order), 0) FROM categories WHERE group_type = ?",
        (target_group,),
    ).fetchone()[0]
    cur = conn.execute(
        "INSERT INTO categories (name, group_type, sort_order) VALUES (?, ?, ?)",
        (name, target_group, int(max_order) + 1),
    )
    return int(cur.lastrowid)


def _calculate_accounts_with_conn(conn: sqlite3.Connection) -> tuple[list[dict[str, Any]], list[str]]:
    # Group balances strictly by (account_id, currency); never sum different currencies together.
    acc_rows = conn.execute(
        """
        SELECT
            a.id, a.name, a.account_type, a.initial_balance_cents,
            a.currency, a.note, a.sort_order, a.created_at,
            (SELECT COUNT(*) FROM transactions t WHERE t.account_id = a.id OR t.to_account_id = a.id) AS tx_count
        FROM accounts a
        ORDER BY a.sort_order ASC, a.id ASC
        """
    ).fetchall()

    bal_map: dict[tuple[int, str], int] = {}
    used_currencies: set[str] = set()

    for acc in acc_rows:
        aid = int(acc["id"])
        cur_code = (acc["currency"] or "MAD").upper()
        init_bal = int(acc["initial_balance_cents"])
        if init_bal != 0:
            bal_map[(aid, cur_code)] = bal_map.get((aid, cur_code), 0) + init_bal
            used_currencies.add(cur_code)

    tx_rows = conn.execute(
        "SELECT tx_type, amount_cents, currency, account_id, to_account_id FROM transactions"
    ).fetchall()

    for tx in tx_rows:
        cur_code = (tx["currency"] or "MAD").upper()
        used_currencies.add(cur_code)
        amt = int(tx["amount_cents"])
        aid = int(tx["account_id"])
        if tx["tx_type"] == "income":
            bal_map[(aid, cur_code)] = bal_map.get((aid, cur_code), 0) + amt
        elif tx["tx_type"] == "expense":
            bal_map[(aid, cur_code)] = bal_map.get((aid, cur_code), 0) - amt
        elif tx["tx_type"] == "transfer":
            bal_map[(aid, cur_code)] = bal_map.get((aid, cur_code), 0) - amt
            if tx["to_account_id"] is not None:
                toid = int(tx["to_account_id"])
                bal_map[(toid, cur_code)] = bal_map.get((toid, cur_code), 0) + amt

    accounts: list[dict[str, Any]] = []
    for acc in acc_rows:
        aid = int(acc["id"])
        acc_currency = (acc["currency"] or "MAD").upper()
        init_bal = int(acc["initial_balance_cents"])

        balances: list[dict[str, Any]] = []
        for (row_aid, cur_code), units in sorted(bal_map.items(), key=lambda x: x[0][1]):
            if row_aid == aid:
                balances.append(
                    {
                        "currency": cur_code,
                        "balance_cents": units,
                        "balance": units_to_amount(units, cur_code),
                        "balance_str": units_to_str(units, cur_code),
                    }
                )

        accounts.append(
            {
                "id": aid,
                "name": acc["name"],
                "account_type": acc["account_type"],
                "account_type_label": ACCOUNT_TYPE_LABELS[acc["account_type"]],
                "initial_balance_cents": init_bal,
                "initial_balance": units_to_amount(init_bal, acc_currency),
                "initial_balance_str": units_to_str(init_bal, acc_currency),
                "currency": acc_currency,
                "balances": balances,
                "note": acc["note"],
                "sort_order": int(acc["sort_order"]),
                "tx_count": int(acc["tx_count"]),
                "created_at": acc["created_at"],
            }
        )

    return accounts, sorted(used_currencies)


def list_accounts(db_path: Path = DB_PATH) -> dict[str, Any]:
    with get_connection(db_path) as conn:
        accounts, used_currencies = _calculate_accounts_with_conn(conn)
    return {"accounts": accounts, "used_currencies": used_currencies}


def create_account(payload: dict[str, Any], db_path: Path = DB_PATH) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise AppError("بيانات الحساب غير صالحة.")

    name = normalize_name(payload.get("name"), field_name="اسم الحساب", required=True)
    acc_type = payload.get("account_type", "spending")
    if acc_type not in ("spending", "savings"):
        raise AppError("نوع الحساب غير صالح.")

    default_cur = get_settings(db_path)["default_currency"]
    currency = validate_currency(payload.get("currency") or default_cur, field_name="عملة الحساب")

    raw_init = payload.get("initial_balance", 0)
    init_units = 0 if raw_init in ("", None) else parse_amount_units(raw_init, currency, allow_zero=True, field_name="الرصيد الافتتاحي")
    note = validate_text(payload.get("note", ""), field_name="ملاحظة الحساب", max_len=MAX_NOTE_LENGTH)

    with get_connection(db_path) as conn:
        max_order = conn.execute("SELECT COALESCE(MAX(sort_order), 0) FROM accounts").fetchone()[0]
        try:
            cur = conn.execute(
                """
                INSERT INTO accounts
                    (name, account_type, initial_balance_cents, currency, note, sort_order, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (name, acc_type, init_units, currency, note, int(max_order) + 1, _now_iso()),
            )
        except sqlite3.IntegrityError as exc:
            raise AppError("يوجد حساب بنفس هذا الاسم مسبقًا.", 409) from exc

        new_id = int(cur.lastrowid)
        accounts, used_currencies = _calculate_accounts_with_conn(conn)

    created = next(acc for acc in accounts if acc["id"] == new_id)
    return {"account": created, "accounts": accounts, "used_currencies": used_currencies}


def update_account(account_id: int, payload: dict[str, Any], db_path: Path = DB_PATH) -> dict[str, Any]:
    account_id = validate_int_id(account_id, field_name="معرّف الحساب")
    if not isinstance(payload, dict):
        raise AppError("بيانات الحساب غير صالحة.")

    name = normalize_name(payload.get("name"), field_name="اسم الحساب", required=True)
    acc_type = payload.get("account_type", "spending")
    if acc_type not in ("spending", "savings"):
        raise AppError("نوع الحساب غير صالح.")

    with get_connection(db_path) as conn:
        existing = conn.execute("SELECT id, currency FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if existing is None:
            raise AppError("الحساب المطلوب غير موجود.", 404)

        currency = validate_currency(payload.get("currency") or existing["currency"] or "MAD", field_name="عملة الحساب")
        raw_init = payload.get("initial_balance", 0)
        init_units = 0 if raw_init in ("", None) else parse_amount_units(raw_init, currency, allow_zero=True, field_name="الرصيد الافتتاحي")
        note = validate_text(payload.get("note", ""), field_name="ملاحظة الحساب", max_len=MAX_NOTE_LENGTH)

        try:
            conn.execute(
                """
                UPDATE accounts
                SET name = ?, account_type = ?, initial_balance_cents = ?, currency = ?, note = ?
                WHERE id = ?
                """,
                (name, acc_type, init_units, currency, note, account_id),
            )
        except sqlite3.IntegrityError as exc:
            raise AppError("يوجد حساب آخر بنفس هذا الاسم.", 409) from exc

        accounts, used_currencies = _calculate_accounts_with_conn(conn)

    updated = next(acc for acc in accounts if acc["id"] == account_id)
    return {"account": updated, "accounts": accounts, "used_currencies": used_currencies}


def delete_account(account_id: int, db_path: Path = DB_PATH) -> dict[str, Any]:
    account_id = validate_int_id(account_id, field_name="معرّف الحساب")

    with get_connection(db_path) as conn:
        exists = conn.execute("SELECT id FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if exists is None:
            raise AppError("الحساب المطلوب غير موجود.", 404)

        count = conn.execute(
            "SELECT COUNT(*) FROM transactions WHERE account_id = ? OR to_account_id = ?",
            (account_id, account_id),
        ).fetchone()[0]
        if int(count) > 0:
            raise AppError(
                f"لا يمكن حذف الحساب لأنه مرتبط بـ {count} عملية مسجّلة. احذف العمليات أولًا.",
                409,
            )

        conn.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
        accounts, used_currencies = _calculate_accounts_with_conn(conn)

    return {"deleted_id": account_id, "accounts": accounts, "used_currencies": used_currencies}


def _list_categories_with_conn(conn: sqlite3.Connection) -> list[dict[str, Any]]:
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
            CASE WHEN c.group_type = 'income' THEN 1 ELSE 2 END,
            c.sort_order ASC,
            c.id ASC
        """
    ).fetchall()

    return [
        {
            "id": int(row["id"]),
            "name": row["name"],
            "group_type": "income" if row["group_type"] == "income" else "expense",
            "group_label": "مداخيل" if row["group_type"] == "income" else "مصاريف",
            "sort_order": int(row["sort_order"]),
            "tx_count": int(row["tx_count"]),
        }
        for row in rows
    ]


def list_categories(db_path: Path = DB_PATH) -> dict[str, Any]:
    with get_connection(db_path) as conn:
        categories = _list_categories_with_conn(conn)
    return {"categories": categories, "groups": {"income": "مداخيل", "expense": "مصاريف"}}


def create_category(payload: dict[str, Any], db_path: Path = DB_PATH) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise AppError("بيانات التصنيف غير صالحة.")

    name = normalize_name(payload.get("name"), field_name="اسم التصنيف", required=True)
    group_type = payload.get("group_type", "expense")
    if group_type not in ("income", "expense"):
        raise AppError("نوع التصنيف غير صالح (مداخيل أو مصاريف).")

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
            raise AppError("هذا التصنيف موجود مسبقًا داخل نفس النوع.", 409) from exc

        new_id = int(cur.lastrowid)
        categories = _list_categories_with_conn(conn)

    created = next(cat for cat in categories if cat["id"] == new_id)
    return {"category": created, "categories": categories}


def update_category(category_id: int, payload: dict[str, Any], db_path: Path = DB_PATH) -> dict[str, Any]:
    category_id = validate_int_id(category_id, field_name="معرّف التصنيف")
    if not isinstance(payload, dict):
        raise AppError("بيانات التصنيف غير صالحة.")

    name = normalize_name(payload.get("name"), field_name="اسم التصنيف", required=True)
    group_type = payload.get("group_type", "expense")
    if group_type not in ("income", "expense"):
        raise AppError("نوع التصنيف غير صالح (مداخيل أو مصاريف).")

    with get_connection(db_path) as conn:
        existing = conn.execute("SELECT id, group_type FROM categories WHERE id = ?", (category_id,)).fetchone()
        if existing is None:
            raise AppError("التصنيف المطلوب غير موجود.", 404)

        old_is_income = existing["group_type"] == "income"
        new_is_income = group_type == "income"
        if old_is_income != new_is_income:
            tx_count = conn.execute("SELECT COUNT(*) FROM transactions WHERE category_id = ?", (category_id,)).fetchone()[0]
            if int(tx_count) > 0:
                raise AppError("لا يمكن نقل تصنيف مرتبط بعمليات بين مداخيل ومصاريف.", 409)

        try:
            conn.execute(
                "UPDATE categories SET name = ?, group_type = ? WHERE id = ?",
                (name, group_type, category_id),
            )
        except sqlite3.IntegrityError as exc:
            raise AppError("يوجد تصنيف آخر بنفس الاسم في هذا النوع.", 409) from exc

        categories = _list_categories_with_conn(conn)

    updated = next(cat for cat in categories if cat["id"] == category_id)
    return {"category": updated, "categories": categories}


def delete_category(category_id: int, db_path: Path = DB_PATH) -> dict[str, Any]:
    category_id = validate_int_id(category_id, field_name="معرّف التصنيف")

    with get_connection(db_path) as conn:
        existing = conn.execute("SELECT id FROM categories WHERE id = ?", (category_id,)).fetchone()
        if existing is None:
            raise AppError("التصنيف المطلوب غير موجود.", 404)

        tx_count = conn.execute("SELECT COUNT(*) FROM transactions WHERE category_id = ?", (category_id,)).fetchone()[0]
        if int(tx_count) > 0:
            raise AppError(f"لا يمكن حذف التصنيف لأنه مستخدم في {tx_count} عملية.", 409)

        conn.execute("DELETE FROM categories WHERE id = ?", (category_id,))
        categories = _list_categories_with_conn(conn)

    return {"deleted_id": category_id, "categories": categories}


def _validate_and_resolve_tx(
    conn: sqlite3.Connection,
    payload: dict[str, Any],
    default_currency: str,
) -> tuple[str, int, str, str, int, int | None, int | None, str]:
    if not isinstance(payload, dict):
        raise AppError("بيانات العملية غير صالحة.")

    tx_type = payload.get("tx_type", "")
    if tx_type not in TX_TYPE_LABELS:
        raise AppError("نوع العملية غير صالح (دخل / مصروف / تحويل داخلي).")

    currency = validate_currency(payload.get("currency") or default_currency, field_name="العملة")
    amount_units = parse_amount_units(payload.get("amount"), currency, allow_zero=False, field_name="المبلغ")
    tx_date = validate_date(payload.get("tx_date") or datetime.date.today().isoformat(), field_name="التاريخ")
    note = validate_text(payload.get("note", ""), field_name="الملاحظة", max_len=MAX_NOTE_LENGTH)

    if "account_name" in payload and payload.get("account_name") is not None:
        from_name = normalize_name(payload.get("account_name"), field_name="اسم الحساب", required=True)
        account_id = _find_or_create_account(conn, from_name, currency)
    else:
        account_id = validate_int_id(payload.get("account_id"), field_name="الحساب")
        acc_row = conn.execute("SELECT id, name FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if acc_row is None:
            raise AppError("الحساب المختار غير موجود.", 404)
        from_name = acc_row["name"]

    to_account_id: int | None = None
    category_id: int | None = None

    if tx_type == "transfer":
        if "to_account_name" in payload and payload.get("to_account_name") is not None:
            to_name = normalize_name(payload.get("to_account_name"), field_name="الحساب المحوّل إليه", required=True)
            if to_name.lower() == from_name.lower():
                raise AppError("لا يمكن التحويل من الحساب إلى نفس الحساب.")
            to_account_id = _find_or_create_account(conn, to_name, currency)
        else:
            to_account_id = validate_int_id(payload.get("to_account_id"), field_name="الحساب المحوّل إليه")
            if to_account_id == account_id:
                raise AppError("لا يمكن التحويل من الحساب إلى نفس الحساب.")
            to_row = conn.execute("SELECT id FROM accounts WHERE id = ?", (to_account_id,)).fetchone()
            if to_row is None:
                raise AppError("الحساب المحوّل إليه غير موجود.", 404)
        category_id = None
    else:
        if "category_name" in payload and payload.get("category_name") is not None:
            category_id = _find_or_create_category(conn, payload.get("category_name"), tx_type)
        else:
            category_id = validate_int_id(payload.get("category_id"), field_name="التصنيف")
            cat_row = conn.execute("SELECT id, group_type FROM categories WHERE id = ?", (category_id,)).fetchone()
            if cat_row is None:
                raise AppError("التصنيف المختار غير موجود.", 404)
            if tx_type == "income" and cat_row["group_type"] != "income":
                raise AppError("يجب اختيار تصنيف من مجموعة (مداخيل) لعمليات الدخل.")
            if tx_type == "expense" and cat_row["group_type"] not in EXPENSE_GROUPS:
                raise AppError("يجب اختيار تصنيف من مجموعة (مصاريف) لعمليات المصروف.")

    return tx_type, amount_units, currency, tx_date, account_id, to_account_id, category_id, note


def _row_to_transaction(row: sqlite3.Row) -> dict[str, Any]:
    tx_type = row["tx_type"]
    cur_code = (row["currency"] or "MAD").upper()
    raw_group = row["group_type"]
    if tx_type == "transfer":
        group_type = "transfer"
        group_label = "تحويل داخلي"
    elif raw_group == "income":
        group_type = "income"
        group_label = "مداخيل"
    else:
        group_type = "expense"
        group_label = "مصاريف"

    category_name = row["category_name"] if row["category_name"] else "تحويل داخلي"
    units = int(row["amount_cents"])

    return {
        "id": int(row["id"]),
        "tx_type": tx_type,
        "tx_type_label": TX_TYPE_LABELS[tx_type],
        "amount_cents": units,
        "amount": units_to_amount(units, cur_code),
        "amount_str": units_to_str(units, cur_code),
        "currency": cur_code,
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
        t.id, t.tx_type, t.amount_cents, t.currency, t.tx_date,
        t.account_id, a.name AS account_name,
        t.to_account_id, ta.name AS to_account_name,
        t.category_id, c.name AS category_name, c.group_type AS group_type,
        t.note, t.created_at, t.updated_at
    FROM transactions t
    JOIN accounts a ON a.id = t.account_id
    LEFT JOIN accounts ta ON ta.id = t.to_account_id
    LEFT JOIN categories c ON c.id = t.category_id
"""


def create_transaction(payload: dict[str, Any], db_path: Path = DB_PATH) -> dict[str, Any]:
    default_cur = get_settings(db_path)["default_currency"]
    with get_connection(db_path) as conn:
        tx_type, amount_units, currency, tx_date, account_id, to_account_id, category_id, note = (
            _validate_and_resolve_tx(conn, payload, default_cur)
        )
        now = _now_iso()
        cur = conn.execute(
            """
            INSERT INTO transactions
                (tx_type, amount_cents, currency, tx_date, account_id, to_account_id, category_id, note, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (tx_type, amount_units, currency, tx_date, account_id, to_account_id, category_id, note, now, now),
        )
        row = conn.execute(_TX_SELECT_SQL + " WHERE t.id = ?", (int(cur.lastrowid),)).fetchone()

    return {"transaction": _row_to_transaction(row)}


def update_transaction(tx_id: int, payload: dict[str, Any], db_path: Path = DB_PATH) -> dict[str, Any]:
    tx_id = validate_int_id(tx_id, field_name="معرّف العملية")
    default_cur = get_settings(db_path)["default_currency"]
    with get_connection(db_path) as conn:
        exists = conn.execute("SELECT id FROM transactions WHERE id = ?", (tx_id,)).fetchone()
        if exists is None:
            raise AppError("العملية المطلوبة غير موجودة.", 404)

        tx_type, amount_units, currency, tx_date, account_id, to_account_id, category_id, note = (
            _validate_and_resolve_tx(conn, payload, default_cur)
        )
        conn.execute(
            """
            UPDATE transactions
            SET tx_type = ?, amount_cents = ?, currency = ?, tx_date = ?, account_id = ?,
                to_account_id = ?, category_id = ?, note = ?, updated_at = ?
            WHERE id = ?
            """,
            (tx_type, amount_units, currency, tx_date, account_id, to_account_id, category_id, note, _now_iso(), tx_id),
        )
        row = conn.execute(_TX_SELECT_SQL + " WHERE t.id = ?", (tx_id,)).fetchone()

    return {"transaction": _row_to_transaction(row)}


def delete_transaction(tx_id: int, db_path: Path = DB_PATH) -> dict[str, Any]:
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
    currency: str = "",
    search: str = "",
    limit: int | None = None,
    reference_date: datetime.date | None = None,
    db_path: Path = DB_PATH,
) -> dict[str, Any]:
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
            clauses.append("t.tx_date >= ?")
            params.append(validate_date(date_from, field_name="تاريخ البداية"))
        if date_to:
            clauses.append("t.tx_date <= ?")
            params.append(validate_date(date_to, field_name="تاريخ النهاية"))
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
        elif group_type == "income":
            clauses.append("c.group_type = 'income'")
        elif group_type == "expense":
            clauses.append("c.group_type IN ('expense', 'essential', 'silent_drain', 'investment')")
        else:
            raise AppError("فلتر التصنيف غير صالح.")

    currency = (currency or "").strip().upper()
    if currency:
        clauses.append("t.currency = ?")
        params.append(validate_currency(currency))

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
                OR t.currency LIKE ? ESCAPE '\\'
                OR (t.tx_type = 'transfer' AND 'تحويل داخلي' LIKE ? ESCAPE '\\')
            )"""
        )
        params.extend([pattern, pattern, pattern, pattern, pattern, pattern, pattern])

    where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    order_sql = " ORDER BY t.tx_date DESC, t.id DESC"
    limit_sql = ""
    query_params = list(params)
    if limit is not None:
        limit_sql = " LIMIT ?"
        query_params.append(max(1, min(int(limit), 500)))

    with get_connection(db_path) as conn:
        rows = conn.execute(_TX_SELECT_SQL + where_sql + order_sql + limit_sql, query_params).fetchall()
        cur_rows = conn.execute(
            """
            SELECT
                t.currency AS currency,
                COALESCE(SUM(CASE WHEN t.tx_type = 'income' THEN t.amount_cents ELSE 0 END), 0) AS income_cents,
                COALESCE(SUM(CASE WHEN t.tx_type = 'expense' THEN t.amount_cents ELSE 0 END), 0) AS expense_cents,
                COALESCE(SUM(CASE WHEN t.tx_type = 'transfer' THEN t.amount_cents ELSE 0 END), 0) AS transfer_cents
            FROM transactions t
            JOIN accounts a ON a.id = t.account_id
            LEFT JOIN accounts ta ON ta.id = t.to_account_id
            LEFT JOIN categories c ON c.id = t.category_id
            """
            + where_sql
            + " GROUP BY t.currency ORDER BY t.currency ASC",
            params,
        ).fetchall()

    transactions = [_row_to_transaction(r) for r in rows]
    by_currency = [
        {
            "currency": r["currency"],
            "income": units_to_amount(int(r["income_cents"]), r["currency"]),
            "expense": units_to_amount(int(r["expense_cents"]), r["currency"]),
            "transfer": units_to_amount(int(r["transfer_cents"]), r["currency"]),
        }
        for r in cur_rows
    ]

    return {
        "transactions": transactions,
        "summary": {
            "count": len(transactions),
            "by_currency": by_currency,
        },
    }


def get_dashboard(
    *,
    chart_period: str = "month",
    currency: str = "",
    reference_date: datetime.date | None = None,
    db_path: Path = DB_PATH,
) -> dict[str, Any]:
    today = reference_date or datetime.date.today()
    today_str = today.isoformat()
    week_start, week_end = get_week_bounds(today)
    month_start, month_end = get_month_bounds(today)

    chart_period = (chart_period or "month").strip()
    chart_extra_where = ""
    chart_extra_params: list[Any] = []
    if chart_period == "month":
        chart_extra_where = " AND t.tx_date BETWEEN ? AND ?"
        chart_extra_params = [month_start.isoformat(), month_end.isoformat()]
        chart_period_label = "هذا الشهر"
    elif chart_period == "week":
        chart_extra_where = " AND t.tx_date BETWEEN ? AND ?"
        chart_extra_params = [week_start.isoformat(), week_end.isoformat()]
        chart_period_label = "هذا الأسبوع"
    elif chart_period == "30d":
        start_30 = today - datetime.timedelta(days=29)
        chart_extra_where = " AND t.tx_date BETWEEN ? AND ?"
        chart_extra_params = [start_30.isoformat(), today_str]
        chart_period_label = "آخر 30 يومًا"
    elif chart_period == "all":
        chart_period_label = "كل الوقت"
    else:
        raise AppError("فترة الرسم البياني غير صالحة.")

    with get_connection(db_path) as conn:
        settings_rows = conn.execute("SELECT key, value FROM settings").fetchall()
        raw_settings = {r["key"]: r["value"] for r in settings_rows}
        default_currency = raw_settings.get("default_currency") or "MAD"
        if default_currency not in CURRENCY_MAP:
            default_currency = "MAD"
        weekly_budget_cents = int(raw_settings.get("weekly_budget_cents", DEFAULT_SETTINGS["weekly_budget_cents"]))
        theme = raw_settings.get("theme", "light")
        if theme not in ("light", "dark"):
            theme = "light"

        accounts, used_currencies = _calculate_accounts_with_conn(conn)

        if currency and currency.strip():
            active_currency = validate_currency(currency)
        elif used_currencies:
            active_currency = used_currencies[0]
        else:
            active_currency = default_currency

        available_units = 0
        savings_units = 0
        for acc in accounts:
            for bal in acc["balances"]:
                if bal["currency"] == active_currency:
                    if acc["account_type"] == "savings":
                        savings_units += int(bal["balance_cents"])
                    else:
                        available_units += int(bal["balance_cents"])

        month_row = conn.execute(
            """
            SELECT
                COALESCE(SUM(CASE WHEN t.tx_type = 'income' THEN t.amount_cents ELSE 0 END), 0) AS inc,
                COALESCE(SUM(CASE WHEN t.tx_type = 'expense' THEN t.amount_cents ELSE 0 END), 0) AS exp
            FROM transactions t
            WHERE t.currency = ? AND t.tx_date BETWEEN ? AND ?
            """,
            (active_currency, month_start.isoformat(), month_end.isoformat()),
        ).fetchone()

        cat_rows = conn.execute(
            f"""
            SELECT
                c.name AS name,
                COALESCE(SUM(t.amount_cents), 0) AS total_cents,
                COUNT(*) AS tx_count
            FROM transactions t
            JOIN categories c ON c.id = t.category_id
            WHERE t.tx_type = 'expense' AND t.currency = ? {chart_extra_where}
            GROUP BY c.id, c.name
            ORDER BY total_cents DESC, c.name ASC
            """,
            [active_currency, *chart_extra_params],
        ).fetchall()

        start_14 = today - datetime.timedelta(days=13)
        daily_rows = conn.execute(
            """
            SELECT
                t.tx_date AS tx_date,
                COALESCE(SUM(CASE WHEN t.tx_type = 'expense' THEN t.amount_cents ELSE 0 END), 0) AS exp_cents,
                COALESCE(SUM(CASE WHEN t.tx_type = 'income' THEN t.amount_cents ELSE 0 END), 0) AS inc_cents
            FROM transactions t
            WHERE t.currency = ? AND t.tx_date BETWEEN ? AND ?
            GROUP BY t.tx_date
            """,
            (active_currency, start_14.isoformat(), today_str),
        ).fetchall()

        recent_rows = conn.execute(_TX_SELECT_SQL + " ORDER BY t.tx_date DESC, t.id DESC LIMIT 6").fetchall()

    month_inc = int(month_row["inc"])
    month_exp = int(month_row["exp"])
    month_net = month_inc - month_exp
    savings_rate_pct: float | None = (
        round((month_net / month_inc) * 100.0, 1) if month_inc > 0 else None
    )

    chart_total_units = sum(int(r["total_cents"]) for r in cat_rows)
    by_category = [
        {
            "name": r["name"],
            "total_cents": int(r["total_cents"]),
            "total": units_to_amount(int(r["total_cents"]), active_currency),
            "tx_count": int(r["tx_count"]),
            "pct": round((int(r["total_cents"]) / chart_total_units) * 100.0, 1) if chart_total_units > 0 else 0.0,
        }
        for r in cat_rows
    ]

    daily_map = {r["tx_date"]: (int(r["exp_cents"]), int(r["inc_cents"])) for r in daily_rows}
    daily_14 = []
    for offset in range(13, -1, -1):
        d = today - datetime.timedelta(days=offset)
        ds = d.isoformat()
        exp_u, inc_u = daily_map.get(ds, (0, 0))
        daily_14.append(
            {
                "date": ds,
                "label": f"{d.day:02d}/{d.month:02d}",
                "expense_cents": exp_u,
                "expense": units_to_amount(exp_u, active_currency),
                "income_cents": inc_u,
                "income": units_to_amount(inc_u, active_currency),
                "is_today": d == today,
            }
        )

    return {
        "today_date": today_str,
        "active_currency": active_currency,
        "used_currencies": used_currencies,
        "settings": {
            "weekly_budget_cents": weekly_budget_cents,
            "weekly_budget": units_to_amount(weekly_budget_cents, default_currency),
            "weekly_budget_str": units_to_str(weekly_budget_cents, default_currency),
            "default_currency": default_currency,
            "theme": theme,
        },
        "month": {
            "start": month_start.isoformat(),
            "end": month_end.isoformat(),
            "income_cents": month_inc,
            "income": units_to_amount(month_inc, active_currency),
            "expense_cents": month_exp,
            "expense": units_to_amount(month_exp, active_currency),
            "net_cents": month_net,
            "net": units_to_amount(month_net, active_currency),
            "savings_rate_pct": savings_rate_pct,
        },
        "accounts": accounts,
        "account_totals": {
            "currency": active_currency,
            "available_spending_cents": available_units,
            "available_spending": units_to_amount(available_units, active_currency),
            "isolated_savings_cents": savings_units,
            "isolated_savings": units_to_amount(savings_units, active_currency),
            "total_net_cents": available_units + savings_units,
            "total_net": units_to_amount(available_units + savings_units, active_currency),
        },
        "charts": {
            "period": chart_period,
            "period_label": chart_period_label,
            "currency": active_currency,
            "total_expense_cents": chart_total_units,
            "total_expense": units_to_amount(chart_total_units, active_currency),
            "by_category": by_category,
            "daily_14": daily_14,
        },
        "recent_transactions": [_row_to_transaction(r) for r in recent_rows],
    }


def export_transactions_csv(
    *,
    period: str = "all",
    date_from: str = "",
    date_to: str = "",
    tx_type: str = "",
    account_id: str | int = "",
    group_type: str = "",
    currency: str = "",
    search: str = "",
    reference_date: datetime.date | None = None,
    db_path: Path = DB_PATH,
) -> bytes:
    result = list_transactions(
        period=period,
        date_from=date_from,
        date_to=date_to,
        tx_type=tx_type,
        account_id=account_id,
        group_type=group_type,
        currency=currency,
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
            "المبلغ",
            "العملة (ISO 4217)",
            "الحساب / من حساب",
            "إلى حساب",
            "النوع الفرعي",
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
                tx["currency"],
                _csv_safe(tx["account_name"]),
                _csv_safe(tx["to_account_name"]),
                _csv_safe(tx["group_label"]),
                _csv_safe(tx["category_name"]),
                _csv_safe(tx["note"]),
            ]
        )

    return buffer.getvalue().encode("utf-8-sig")


def list_backups(backups_dir: Path = BACKUPS_DIR) -> list[dict[str, Any]]:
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
