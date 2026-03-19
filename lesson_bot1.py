import html
import re
import sqlite3
from datetime import date, datetime, timedelta

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

DB_PATH = "lesson_bot.db"
TIME_SLOTS = [f"{hour:02d}:00" for hour in range(12, 19)]
BOT_TOKEN = "8696591822:AAEA3KVBz3DtwFl4XXdcPANN2MWEuS4fLTY"
ADMIN_ID = 648065471
TIME_PATTERN = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9_]{5,32}$")
WEEKDAY_RU = {
    0: "Пн",
    1: "Вт",
    2: "Ср",
    3: "Чт",
    4: "Пт",
    5: "Сб",
    6: "Вс",
}


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with get_connection() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY,
                username TEXT NOT NULL DEFAULT '',
                full_name TEXT NOT NULL DEFAULT ''
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS lessons (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                student_id INTEGER NOT NULL,
                student_name TEXT NOT NULL DEFAULT '',
                student_username TEXT NOT NULL DEFAULT '',
                student_has_username INTEGER NOT NULL DEFAULT 0,
                lesson_date TEXT NOT NULL,
                lesson_time TEXT NOT NULL,
                UNIQUE (lesson_date, lesson_time)
            )
            """
        )
        columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(lessons)").fetchall()
        }
        if "student_username" not in columns:
            conn.execute(
                "ALTER TABLE lessons ADD COLUMN student_username TEXT NOT NULL DEFAULT ''"
            )
        if "student_name" not in columns:
            conn.execute(
                "ALTER TABLE lessons ADD COLUMN student_name TEXT NOT NULL DEFAULT ''"
            )
        if "student_has_username" not in columns:
            conn.execute(
                "ALTER TABLE lessons ADD COLUMN student_has_username INTEGER NOT NULL DEFAULT 0"
            )
        conn.execute(
            """
            UPDATE lessons
            SET student_username = student_name
            WHERE student_username = '' AND student_name != ''
            """
        )
        conn.execute(
            """
            UPDATE lessons
            SET student_has_username = 1
            WHERE student_username LIKE '@%'
            """
        )
        conn.execute(
            """
            UPDATE lessons
            SET student_username = SUBSTR(student_username, 2)
            WHERE student_username LIKE '@%'
            """
        )


def booking_window_dates() -> list[date]:
    today = date.today()
    return [today + timedelta(days=i) for i in range(7)]


def is_in_booking_window(day_value: date) -> bool:
    booking_window = booking_window_dates()
    return booking_window[0] <= day_value <= booking_window[-1]


def format_day_label(day_value: date) -> str:
    return f"{WEEKDAY_RU[day_value.weekday()]} {day_value.strftime('%d.%m')}"


def normalize_lesson_time(raw_value: str) -> str | None:
    match = TIME_PATTERN.fullmatch(raw_value.strip())
    if not match:
        return None
    hour = int(match.group(1))
    minute = int(match.group(2))
    total_minutes = hour * 60 + minute
    if total_minutes < 12 * 60 or total_minutes > 18 * 60:
        return None
    return f"{hour:02d}:{minute:02d}"


def normalize_username(raw_value: str) -> str | None:
    candidate = raw_value.strip()
    if candidate.startswith("@"):
        candidate = candidate[1:]
    if not USERNAME_PATTERN.fullmatch(candidate):
        return None
    return candidate


def student_link(student_username: str, student_id: int, has_username: int) -> str:
    if has_username:
        normalized = normalize_username(student_username)
        if normalized:
            escaped = html.escape(normalized)
            return f'<a href="https://t.me/{escaped}">{escaped}</a>'
    escaped_username = html.escape(student_username)
    if student_id <= 0:
        return escaped_username
    return f'<a href="tg://user?id={student_id}">{escaped_username}</a>'


def main_menu(is_admin: bool) -> ReplyKeyboardMarkup:
    if is_admin:
        keyboard = [["📚 Мои уроки"], ["➕ Добавить урок"]]
    else:
        keyboard = [["📝 Записаться на занятие"], ["📚 Мои уроки"]]
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True)


def day_keyboard(prefix: str) -> InlineKeyboardMarkup:
    buttons = [
        InlineKeyboardButton(
            text=format_day_label(day_value),
            callback_data=f"{prefix}:{day_value.strftime('%Y%m%d')}",
        )
        for day_value in booking_window_dates()
    ]
    rows = [buttons[i : i + 2] for i in range(0, len(buttons), 2)]
    return InlineKeyboardMarkup(rows)


def free_time_keyboard(day_value: date) -> InlineKeyboardMarkup:
    day_iso = day_value.isoformat()
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT lesson_time FROM lessons WHERE lesson_date = ?",
            (day_iso,),
        ).fetchall()
    busy_times = {row["lesson_time"] for row in rows}
    free_times = [slot for slot in TIME_SLOTS if slot not in busy_times]
    if not free_times:
        return InlineKeyboardMarkup(
            [
                [InlineKeyboardButton(text="⛔ Нет свободных слотов", callback_data="noop")],
                [
                    InlineKeyboardButton(
                        text="⌨️ Ввести своё время",
                        callback_data=f"book_custom:{day_value.strftime('%Y%m%d')}",
                    )
                ],
            ]
        )
    buttons = [
        InlineKeyboardButton(
            text=slot,
            callback_data=f"book_slot:{day_value.strftime('%Y%m%d')}:{slot.replace(':', '')}",
        )
        for slot in free_times
    ]
    rows = [buttons[i : i + 2] for i in range(0, len(buttons), 2)]
    rows.append(
        [
            InlineKeyboardButton(
                text="⌨️ Ввести своё время",
                callback_data=f"book_custom:{day_value.strftime('%Y%m%d')}",
            )
        ]
    )
    return InlineKeyboardMarkup(rows)


def admin_add_time_keyboard(day_value: date) -> InlineKeyboardMarkup:
    day_iso = day_value.isoformat()
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT lesson_time FROM lessons WHERE lesson_date = ?",
            (day_iso,),
        ).fetchall()
    busy_times = {row["lesson_time"] for row in rows}
    free_times = [slot for slot in TIME_SLOTS if slot not in busy_times]
    if not free_times:
        return InlineKeyboardMarkup(
            [
                [InlineKeyboardButton(text="⛔ Нет свободных слотов", callback_data="noop")],
                [
                    InlineKeyboardButton(
                        text="⌨️ Ввести своё время",
                        callback_data=f"adm_add_custom:{day_value.strftime('%Y%m%d')}",
                    )
                ],
            ]
        )
    buttons = [
        InlineKeyboardButton(
            text=slot,
            callback_data=f"adm_add_slot:{day_value.strftime('%Y%m%d')}:{slot.replace(':', '')}",
        )
        for slot in free_times
    ]
    rows = [buttons[i : i + 2] for i in range(0, len(buttons), 2)]
    rows.append(
        [
            InlineKeyboardButton(
                text="⌨️ Ввести своё время",
                callback_data=f"adm_add_custom:{day_value.strftime('%Y%m%d')}",
            )
        ]
    )
    return InlineKeyboardMarkup(rows)


def move_time_keyboard(lesson_id: int, day_value: date, prefix: str) -> InlineKeyboardMarkup:
    day_iso = day_value.isoformat()
    with get_connection() as conn:
        busy_rows = conn.execute(
            "SELECT lesson_time FROM lessons WHERE lesson_date = ? AND id != ?",
            (day_iso, lesson_id),
        ).fetchall()
    busy_times = {row["lesson_time"] for row in busy_rows}
    free_times = [slot for slot in TIME_SLOTS if slot not in busy_times]
    if not free_times:
        return InlineKeyboardMarkup(
            [
                [InlineKeyboardButton(text="⛔ Нет свободных слотов", callback_data="noop")],
                [
                    InlineKeyboardButton(
                        text="⌨️ Ввести своё время",
                        callback_data=f"{prefix}_custom:{lesson_id}:{day_value.strftime('%Y%m%d')}",
                    )
                ],
            ]
        )
    buttons = [
        InlineKeyboardButton(
            text=slot,
            callback_data=f"{prefix}_slot:{lesson_id}:{day_value.strftime('%Y%m%d')}:{slot.replace(':', '')}",
        )
        for slot in free_times
    ]
    rows = [buttons[i : i + 2] for i in range(0, len(buttons), 2)]
    rows.append(
        [
            InlineKeyboardButton(
                text="⌨️ Ввести своё время",
                callback_data=f"{prefix}_custom:{lesson_id}:{day_value.strftime('%Y%m%d')}",
            )
        ]
    )
    return InlineKeyboardMarkup(rows)


def admin_lessons_keyboard() -> InlineKeyboardMarkup | None:
    today = date.today()
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT id, lesson_date, lesson_time
            FROM lessons
            WHERE lesson_date >= ?
            ORDER BY lesson_date, lesson_time
            """,
            (today.isoformat(),),
        ).fetchall()
    if not rows:
        return None
    buttons: list[list[InlineKeyboardButton]] = []
    for index, row in enumerate(rows, start=1):
        day_value = datetime.strptime(row["lesson_date"], "%Y-%m-%d").date()
        label = f"⚙️ {index}. {format_day_label(day_value)} {row['lesson_time']}"
        buttons.append([InlineKeyboardButton(text=label, callback_data=f"adm_pick:{row['id']}")])
    return InlineKeyboardMarkup(buttons)


def student_lookup_username(user) -> str:
    return (user.username or "").strip().lower()


def student_lessons_keyboard(user) -> InlineKeyboardMarkup | None:
    today = date.today()
    student_id = user.id
    username_lookup = student_lookup_username(user)
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT id, lesson_date, lesson_time
            FROM lessons
            WHERE lesson_date >= ?
              AND (
                student_id = ?
                OR (
                    student_id = 0
                    AND student_has_username = 1
                    AND LOWER(student_username) = ?
                )
              )
            ORDER BY lesson_date, lesson_time
            """,
            (today.isoformat(), student_id, username_lookup),
        ).fetchall()
    if not rows:
        return None
    buttons: list[list[InlineKeyboardButton]] = []
    for row in rows:
        day_value = datetime.strptime(row["lesson_date"], "%Y-%m-%d").date()
        label = f"🔄 {format_day_label(day_value)} {row['lesson_time']}"
        buttons.append([InlineKeyboardButton(text=label, callback_data=f"st_pick:{row['id']}")])
    return InlineKeyboardMarkup(buttons)


def admin_actions_keyboard(lesson_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton(text="🔄 Перенести", callback_data=f"adm_move:{lesson_id}")],
            [InlineKeyboardButton(text="🗑️ Удалить", callback_data=f"adm_del:{lesson_id}")],
        ]
    )


def admin_lessons_text() -> str | None:
    today = date.today()
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT student_id, student_username, student_has_username, lesson_date, lesson_time
            FROM lessons
            WHERE lesson_date >= ?
            ORDER BY lesson_date, lesson_time
            """,
            (today.isoformat(),),
        ).fetchall()
    if not rows:
        return None
    lines = ["📚 <b>Предстоящие уроки:</b>"]
    for index, row in enumerate(rows, start=1):
        day_value = datetime.strptime(row["lesson_date"], "%Y-%m-%d").date()
        student = student_link(
            row["student_username"], row["student_id"], row["student_has_username"]
        )
        lines.append(f"{index}) {format_day_label(day_value)} {row['lesson_time']} — {student}")
    return "\n".join(lines)


def admin_next_lesson_text() -> str | None:
    today = date.today()
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT student_id, student_username, student_has_username, lesson_date, lesson_time
            FROM lessons
            WHERE lesson_date >= ?
            ORDER BY lesson_date, lesson_time
            LIMIT 1
            """,
            (today.isoformat(),),
        ).fetchone()
    if row is None:
        return None
    day_value = datetime.strptime(row["lesson_date"], "%Y-%m-%d").date()
    student = student_link(
        row["student_username"], row["student_id"], row["student_has_username"]
    )
    return (
        "⏭️ <b>Ваш ближайший урок будет:</b>\n"
        f"{format_day_label(day_value)} в {row['lesson_time']} — {student}"
    )


def student_lessons_text(user) -> str | None:
    today = date.today()
    student_id = user.id
    username_lookup = student_lookup_username(user)
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT lesson_date, lesson_time
            FROM lessons
            WHERE lesson_date >= ?
              AND (
                student_id = ?
                OR (
                    student_id = 0
                    AND student_has_username = 1
                    AND LOWER(student_username) = ?
                )
              )
            ORDER BY lesson_date, lesson_time
            """,
            (today.isoformat(), student_id, username_lookup),
        ).fetchall()
    if not rows:
        return None
    lines = ["📚 <b>Ваши предстоящие уроки:</b>"]
    for row in rows:
        day_value = datetime.strptime(row["lesson_date"], "%Y-%m-%d").date()
        lines.append(f"• {format_day_label(day_value)} в {row['lesson_time']}")
    return "\n".join(lines)


def student_data(user) -> tuple[str, str, int]:
    student_name = user.full_name.strip() if user.full_name else str(user.id)
    if user.username:
        return student_name, user.username, 1
    return student_name, student_name, 0


def upsert_user(user) -> None:
    username = (user.username or "").strip()
    full_name = user.full_name.strip() if user.full_name else str(user.id)
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO users (id, username, full_name)
            VALUES (?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                username = excluded.username,
                full_name = excluded.full_name
            """,
            (user.id, username, full_name),
        )


def resolve_user_id_by_username(username: str) -> int | None:
    normalized = normalize_username(username)
    if not normalized:
        return None
    with get_connection() as conn:
        row = conn.execute(
            "SELECT id FROM users WHERE LOWER(username) = ?",
            (normalized.lower(),),
        ).fetchone()
    if row is None:
        return None
    return int(row["id"])


def owned_lesson_row(conn: sqlite3.Connection, lesson_id: int, user):
    return conn.execute(
        """
        SELECT lesson_date, lesson_time
        FROM lessons
        WHERE id = ?
          AND (
            student_id = ?
            OR (
                student_id = 0
                AND student_has_username = 1
                AND LOWER(student_username) = ?
            )
          )
        """,
        (lesson_id, user.id, student_lookup_username(user)),
    ).fetchone()


def admin_manual_student_data(raw_value: str) -> tuple[str, str, int]:
    value = raw_value.strip()
    normalized = normalize_username(value)
    if normalized:
        return value, normalized, 1
    return value, value, 0


async def notify_admin_about_booking(
    context: ContextTypes.DEFAULT_TYPE,
    student_id: int,
    student_username: str,
    student_has_username: int,
    day_value: date,
    lesson_time: str,
) -> None:
    student = student_link(student_username, student_id, student_has_username)
    try:
        await context.bot.send_message(
            chat_id=ADMIN_ID,
            text=(
                "🔔 <b>Новая запись на урок</b>\n"
                f"📅 {format_day_label(day_value)} в {lesson_time}\n"
                f"👤 Ученик: {student}"
            ),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
    except Exception:
        return


async def notify_admin_about_student_move(
    context: ContextTypes.DEFAULT_TYPE,
    user,
    old_day: date,
    old_time: str,
    new_day: date,
    new_time: str,
) -> None:
    student_name, student_username, student_has_username = student_data(user)
    student = student_link(student_username, user.id, student_has_username)
    try:
        await context.bot.send_message(
            chat_id=ADMIN_ID,
            text=(
                "🔄 <b>Ученик перенёс урок</b>\n"
                f"👤 Ученик: {student}\n"
                f"Было: {format_day_label(old_day)} в {old_time}\n"
                f"Стало: {format_day_label(new_day)} в {new_time}"
            ),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
    except Exception:
        return


async def create_booking(
    context: ContextTypes.DEFAULT_TYPE,
    user,
    day_value: date,
    lesson_time: str,
) -> tuple[bool, str]:
    student_name, student_username, student_has_username = student_data(user)
    try:
        with get_connection() as conn:
            conn.execute(
                """
                INSERT INTO lessons (
                    student_id,
                    student_name,
                    student_username,
                    student_has_username,
                    lesson_date,
                    lesson_time
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    user.id,
                    student_name,
                    student_username,
                    student_has_username,
                    day_value.isoformat(),
                    lesson_time,
                ),
            )
    except sqlite3.IntegrityError:
        return False, "⛔ Это время уже занято. Выберите другой слот."
    await notify_admin_about_booking(
        context=context,
        student_id=user.id,
        student_username=student_username,
        student_has_username=student_has_username,
        day_value=day_value,
        lesson_time=lesson_time,
    )
    return True, f"✅ Вы записаны: {format_day_label(day_value)} в {lesson_time}."


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if user is not None:
        upsert_user(user)
    is_admin = user is not None and user.id == ADMIN_ID
    if update.message is None:
        return
    await update.message.reply_text(
        "👋 Привет! Выберите действие.",
        reply_markup=main_menu(is_admin=is_admin),
    )


async def handle_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message is None or update.effective_user is None:
        return
    text = update.message.text.strip()
    user = update.effective_user
    upsert_user(user)
    is_admin = user.id == ADMIN_ID

    custom_book_day_raw = context.user_data.pop("custom_book_day", None)
    if custom_book_day_raw:
        day_value = datetime.strptime(custom_book_day_raw, "%Y%m%d").date()
        lesson_time = normalize_lesson_time(text)
        if not lesson_time:
            await update.message.reply_text("⛔ Введите время в формате ЧЧ:ММ, от 12:00 до 18:00.")
            context.user_data["custom_book_day"] = custom_book_day_raw
            return
        if not is_in_booking_window(day_value):
            await update.message.reply_text("⛔ Можно записываться только на ближайшие 7 дней.")
            return
        ok, message = await create_booking(context=context, user=user, day_value=day_value, lesson_time=lesson_time)
        await update.message.reply_text(message, reply_markup=main_menu(is_admin=is_admin))
        if not ok:
            context.user_data["custom_book_day"] = custom_book_day_raw
        return

    admin_add_custom_day = context.user_data.pop("admin_add_custom_day", None)
    if admin_add_custom_day and is_admin:
        day_value = datetime.strptime(admin_add_custom_day, "%Y%m%d").date()
        lesson_time = normalize_lesson_time(text)
        if not lesson_time:
            await update.message.reply_text("⛔ Введите время в формате ЧЧ:ММ, от 12:00 до 18:00.")
            context.user_data["admin_add_custom_day"] = admin_add_custom_day
            return
        context.user_data["admin_add_payload"] = f"{admin_add_custom_day}|{lesson_time}"
        await update.message.reply_text(
            "👤 Введите имя ученика или username (@username тоже подходит) для нового урока."
        )
        return

    admin_add_payload = context.user_data.pop("admin_add_payload", None)
    if admin_add_payload and is_admin:
        student_raw = text.strip()
        if not student_raw:
            await update.message.reply_text(
                "⛔ Введите имя ученика или username (@username тоже подходит)."
            )
            context.user_data["admin_add_payload"] = admin_add_payload
            return
        day_raw, lesson_time = admin_add_payload.split("|", maxsplit=1)
        day_value = datetime.strptime(day_raw, "%Y%m%d").date()
        if not is_in_booking_window(day_value):
            await update.message.reply_text("⛔ Добавлять уроки можно только на ближайшие 7 дней.")
            return
        student_name, student_username, student_has_username = admin_manual_student_data(
            student_raw
        )
        resolved_id = resolve_user_id_by_username(student_username) if student_has_username else None
        student_id_value = resolved_id if resolved_id is not None else 0
        try:
            with get_connection() as conn:
                conn.execute(
                    """
                    INSERT INTO lessons (
                        student_id,
                        student_name,
                        student_username,
                        student_has_username,
                        lesson_date,
                        lesson_time
                    )
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        student_id_value,
                        student_name,
                        student_username,
                        student_has_username,
                        day_value.isoformat(),
                        lesson_time,
                    ),
                )
        except sqlite3.IntegrityError:
            await update.message.reply_text("⛔ Это время уже занято. Введите другого ученика позже.")
            return
        await update.message.reply_text(
            f"✅ Урок добавлен: {format_day_label(day_value)} в {lesson_time} — {student_name}.",
            reply_markup=main_menu(is_admin=is_admin),
        )
        return

    custom_move_payload = context.user_data.pop("custom_move", None)
    if custom_move_payload and is_admin:
        lesson_id_raw, day_raw = custom_move_payload.split(":")
        lesson_id = int(lesson_id_raw)
        day_value = datetime.strptime(day_raw, "%Y%m%d").date()
        lesson_time = normalize_lesson_time(text)
        if not lesson_time:
            await update.message.reply_text("⛔ Введите время в формате ЧЧ:ММ, от 12:00 до 18:00.")
            context.user_data["custom_move"] = custom_move_payload
            return
        with get_connection() as conn:
            collision = conn.execute(
                """
                SELECT id FROM lessons
                WHERE lesson_date = ? AND lesson_time = ? AND id != ?
                """,
                (day_value.isoformat(), lesson_time, lesson_id),
            ).fetchone()
            if collision:
                await update.message.reply_text(
                    "⛔ Этот слот уже занят. Введите другое время (12:00–18:00)."
                )
                context.user_data["custom_move"] = custom_move_payload
                return
            result = conn.execute(
                "UPDATE lessons SET lesson_date = ?, lesson_time = ? WHERE id = ?",
                (day_value.isoformat(), lesson_time, lesson_id),
            )
        if result.rowcount == 0:
            await update.message.reply_text("⛔ Урок не найден.")
            return
        await update.message.reply_text(
            f"✅ Урок перенесён на {format_day_label(day_value)} в {lesson_time}.",
            reply_markup=main_menu(is_admin=is_admin),
        )
        return

    custom_student_move_payload = context.user_data.pop("student_custom_move", None)
    if custom_student_move_payload and not is_admin:
        lesson_id_raw, day_raw = custom_student_move_payload.split(":")
        lesson_id = int(lesson_id_raw)
        day_value = datetime.strptime(day_raw, "%Y%m%d").date()
        lesson_time = normalize_lesson_time(text)
        if not lesson_time:
            await update.message.reply_text("⛔ Введите время в формате ЧЧ:ММ, от 12:00 до 18:00.")
            context.user_data["student_custom_move"] = custom_student_move_payload
            return
        with get_connection() as conn:
            owner_row = owned_lesson_row(conn, lesson_id, user)
            if owner_row is None:
                await update.message.reply_text("⛔ Урок не найден.")
                return
            old_day_value = datetime.strptime(owner_row["lesson_date"], "%Y-%m-%d").date()
            old_time = owner_row["lesson_time"]
            collision = conn.execute(
                """
                SELECT id FROM lessons
                WHERE lesson_date = ? AND lesson_time = ? AND id != ?
                """,
                (day_value.isoformat(), lesson_time, lesson_id),
            ).fetchone()
            if collision:
                await update.message.reply_text(
                    "⛔ Этот слот уже занят. Введите другое время (12:00–18:00)."
                )
                context.user_data["student_custom_move"] = custom_student_move_payload
                return
            conn.execute(
                """
                UPDATE lessons
                SET lesson_date = ?,
                    lesson_time = ?,
                    student_id = ?,
                    student_name = ?,
                    student_username = ?,
                    student_has_username = ?
                WHERE id = ?
                """,
                (
                    day_value.isoformat(),
                    lesson_time,
                    user.id,
                    student_data(user)[0],
                    student_data(user)[1],
                    student_data(user)[2],
                    lesson_id,
                ),
            )
        await notify_admin_about_student_move(
            context=context,
            user=user,
            old_day=old_day_value,
            old_time=old_time,
            new_day=day_value,
            new_time=lesson_time,
        )
        await update.message.reply_text(
            f"✅ Ваш урок перенесён на {format_day_label(day_value)} в {lesson_time}.",
            reply_markup=main_menu(is_admin=is_admin),
        )
        return

    if text in {"📝 Записаться на занятие", "Записаться на занятие"}:
        await update.message.reply_text(
            "📝 Запись на урок\n\nШаг 1/2: выберите день на ближайшие 7 дней 📅",
            reply_markup=day_keyboard(prefix="book_day"),
        )
        return

    if text in {"➕ Добавить урок", "Добавить урок"} and is_admin:
        await update.message.reply_text(
            "➕ Добавление урока\n\nШаг 1/2: выберите день 📅",
            reply_markup=day_keyboard(prefix="adm_add_day"),
        )
        return

    if text in {"📚 Мои уроки", "Мои уроки"} and is_admin:
        next_text = admin_next_lesson_text()
        lessons_text = admin_lessons_text()
        keyboard = admin_lessons_keyboard()
        if keyboard is None or lessons_text is None:
            await update.message.reply_text("📭 Предстоящих уроков пока нет.")
            return
        content = lessons_text if next_text is None else f"{next_text}\n\n{lessons_text}"
        await update.message.reply_text(
            f"{content}\n\n⚙️ Выберите урок для управления:",
            parse_mode="HTML",
            disable_web_page_preview=True,
            reply_markup=keyboard,
        )
        return

    if text in {"📚 Мои уроки", "Мои уроки"} and not is_admin:
        lessons_text = student_lessons_text(user)
        keyboard = student_lessons_keyboard(user)
        if lessons_text is None or keyboard is None:
            await update.message.reply_text(
                "📭 У вас пока нет записей.\nНажмите «📝 Записаться на занятие»."
            )
            return
        await update.message.reply_text(
            f"{lessons_text}\n\n🔄 Выберите урок для переноса:",
            parse_mode="HTML",
            disable_web_page_preview=True,
            reply_markup=keyboard,
        )
        return

    await update.message.reply_text(
        "🤖 Команда не распознана. Используйте кнопки меню.",
        reply_markup=main_menu(is_admin=is_admin),
    )


async def handle_callbacks(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None or update.effective_user is None:
        return

    await query.answer()
    data = query.data or ""
    user = update.effective_user
    upsert_user(user)
    is_admin = user.id == ADMIN_ID

    if data == "noop":
        return

    if data.startswith("book_day:"):
        _, day_raw = data.split(":")
        day_value = datetime.strptime(day_raw, "%Y%m%d").date()
        if not is_in_booking_window(day_value):
            await query.edit_message_text("⛔ Можно записываться только на ближайшие 7 дней.")
            return
        await query.edit_message_text(
            f"📝 Запись на урок\n\nШаг 2/2\n📅 День: {format_day_label(day_value)}\n🕒 Выберите время или введите своё:",
            reply_markup=free_time_keyboard(day_value),
        )
        return

    if data.startswith("book_custom:"):
        _, day_raw = data.split(":")
        day_value = datetime.strptime(day_raw, "%Y%m%d").date()
        if not is_in_booking_window(day_value):
            await query.edit_message_text("⛔ Можно записываться только на ближайшие 7 дней.")
            return
        context.user_data["custom_book_day"] = day_raw
        await query.edit_message_text(
            f"⌨️ Введите время для {format_day_label(day_value)} в формате ЧЧ:ММ (12:00–18:00)."
        )
        return

    if data.startswith("book_slot:"):
        _, day_raw, time_raw = data.split(":")
        day_value = datetime.strptime(day_raw, "%Y%m%d").date()
        if not is_in_booking_window(day_value):
            await query.edit_message_text("⛔ Можно записываться только на ближайшие 7 дней.")
            return
        lesson_time = normalize_lesson_time(f"{time_raw[:2]}:{time_raw[2:]}")
        if not lesson_time:
            await query.edit_message_text("⛔ Некорректный слот времени.")
            return
        ok, message = await create_booking(
            context=context,
            user=user,
            day_value=day_value,
            lesson_time=lesson_time,
        )
        await query.edit_message_text(message)
        if not ok:
            return
        return

    if data.startswith("adm_add_day:"):
        if not is_admin:
            await query.edit_message_text("⛔ Доступно только администратору.")
            return
        _, day_raw = data.split(":")
        day_value = datetime.strptime(day_raw, "%Y%m%d").date()
        if not is_in_booking_window(day_value):
            await query.edit_message_text("⛔ Добавлять уроки можно только на ближайшие 7 дней.")
            return
        await query.edit_message_text(
            f"➕ Добавление урока\n\nШаг 2/2\n📅 День: {format_day_label(day_value)}\n🕒 Выберите время или введите своё:",
            reply_markup=admin_add_time_keyboard(day_value),
        )
        return

    if data.startswith("adm_add_custom:"):
        if not is_admin:
            await query.edit_message_text("⛔ Доступно только администратору.")
            return
        _, day_raw = data.split(":")
        day_value = datetime.strptime(day_raw, "%Y%m%d").date()
        if not is_in_booking_window(day_value):
            await query.edit_message_text("⛔ Добавлять уроки можно только на ближайшие 7 дней.")
            return
        context.user_data["admin_add_custom_day"] = day_raw
        await query.edit_message_text(
            f"⌨️ Введите время для {format_day_label(day_value)} в формате ЧЧ:ММ (12:00–18:00)."
        )
        return

    if data.startswith("adm_add_slot:"):
        if not is_admin:
            await query.edit_message_text("⛔ Доступно только администратору.")
            return
        _, day_raw, time_raw = data.split(":")
        day_value = datetime.strptime(day_raw, "%Y%m%d").date()
        lesson_time = normalize_lesson_time(f"{time_raw[:2]}:{time_raw[2:]}")
        if not lesson_time:
            await query.edit_message_text("⛔ Некорректный слот времени.")
            return
        if not is_in_booking_window(day_value):
            await query.edit_message_text("⛔ Добавлять уроки можно только на ближайшие 7 дней.")
            return
        context.user_data["admin_add_payload"] = f"{day_raw}|{lesson_time}"
        await query.edit_message_text(
            "👤 Введите имя ученика или username (@username тоже подходит) для нового урока."
        )
        return

    if data.startswith("adm_pick:"):
        if not is_admin:
            await query.edit_message_text("⛔ Доступно только администратору.")
            return
        lesson_id = int(data.split(":")[1])
        await query.edit_message_text(
            "⚙️ Выберите действие с уроком:",
            reply_markup=admin_actions_keyboard(lesson_id),
        )
        return

    if data.startswith("adm_move:"):
        if not is_admin:
            await query.edit_message_text("⛔ Доступно только администратору.")
            return
        lesson_id = int(data.split(":")[1])
        await query.edit_message_text(
            "📅 Выберите новый день для урока:",
            reply_markup=day_keyboard(prefix=f"mv_day:{lesson_id}"),
        )
        return

    if data.startswith("adm_del:"):
        if not is_admin:
            await query.edit_message_text("⛔ Доступно только администратору.")
            return
        lesson_id = int(data.split(":")[1])
        with get_connection() as conn:
            deleted = conn.execute("DELETE FROM lessons WHERE id = ?", (lesson_id,))
        if deleted.rowcount == 0:
            await query.edit_message_text("⛔ Урок не найден.")
            return
        await query.edit_message_text("🗑️ Урок удалён.")
        return

    if data.startswith("st_pick:"):
        lesson_id = int(data.split(":")[1])
        with get_connection() as conn:
            row = owned_lesson_row(conn, lesson_id, user)
        if row is None:
            await query.edit_message_text("⛔ Доступно только для ваших уроков.")
            return
        await query.edit_message_text(
            "📅 Выберите новый день для вашего урока:",
            reply_markup=day_keyboard(prefix=f"st_mv_day:{lesson_id}"),
        )
        return

    if data.startswith("mv_day:"):
        if not is_admin:
            await query.edit_message_text("⛔ Доступно только администратору.")
            return
        _, lesson_id_raw, day_raw = data.split(":")
        lesson_id = int(lesson_id_raw)
        day_value = datetime.strptime(day_raw, "%Y%m%d").date()
        if not is_in_booking_window(day_value):
            await query.edit_message_text("⛔ Перенос возможен только на ближайшие 7 дней.")
            return
        await query.edit_message_text(
            f"📅 Новый день: {format_day_label(day_value)}\n🕒 Выберите время или введите своё:",
            reply_markup=move_time_keyboard(lesson_id, day_value, "mv"),
        )
        return

    if data.startswith("st_mv_day:"):
        _, lesson_id_raw, day_raw = data.split(":")
        lesson_id = int(lesson_id_raw)
        day_value = datetime.strptime(day_raw, "%Y%m%d").date()
        if not is_in_booking_window(day_value):
            await query.edit_message_text("⛔ Перенос возможен только на ближайшие 7 дней.")
            return
        with get_connection() as conn:
            row = owned_lesson_row(conn, lesson_id, user)
        if row is None:
            await query.edit_message_text("⛔ Доступно только для ваших уроков.")
            return
        await query.edit_message_text(
            f"📅 Новый день: {format_day_label(day_value)}\n🕒 Выберите время или введите своё:",
            reply_markup=move_time_keyboard(lesson_id, day_value, "st_mv"),
        )
        return

    if data.startswith("mv_custom:"):
        if not is_admin:
            await query.edit_message_text("⛔ Доступно только администратору.")
            return
        _, lesson_id_raw, day_raw = data.split(":")
        day_value = datetime.strptime(day_raw, "%Y%m%d").date()
        if not is_in_booking_window(day_value):
            await query.edit_message_text("⛔ Перенос возможен только на ближайшие 7 дней.")
            return
        context.user_data["custom_move"] = f"{lesson_id_raw}:{day_raw}"
        await query.edit_message_text(
            f"⌨️ Введите новое время для {format_day_label(day_value)} в формате ЧЧ:ММ (12:00–18:00)."
        )
        return

    if data.startswith("st_mv_custom:"):
        _, lesson_id_raw, day_raw = data.split(":")
        lesson_id = int(lesson_id_raw)
        day_value = datetime.strptime(day_raw, "%Y%m%d").date()
        if not is_in_booking_window(day_value):
            await query.edit_message_text("⛔ Перенос возможен только на ближайшие 7 дней.")
            return
        with get_connection() as conn:
            row = owned_lesson_row(conn, lesson_id, user)
        if row is None:
            await query.edit_message_text("⛔ Доступно только для ваших уроков.")
            return
        context.user_data["student_custom_move"] = f"{lesson_id}:{day_raw}"
        await query.edit_message_text(
            f"⌨️ Введите новое время для {format_day_label(day_value)} в формате ЧЧ:ММ (12:00–18:00)."
        )
        return

    if data.startswith("mv_slot:"):
        if not is_admin:
            await query.edit_message_text("⛔ Доступно только администратору.")
            return
        _, lesson_id_raw, day_raw, time_raw = data.split(":")
        lesson_id = int(lesson_id_raw)
        day_value = datetime.strptime(day_raw, "%Y%m%d").date()
        if not is_in_booking_window(day_value):
            await query.edit_message_text("⛔ Перенос возможен только на ближайшие 7 дней.")
            return
        lesson_time = normalize_lesson_time(f"{time_raw[:2]}:{time_raw[2:]}")
        if not lesson_time:
            await query.edit_message_text("⛔ Некорректный слот времени.")
            return
        with get_connection() as conn:
            collision = conn.execute(
                """
                SELECT id FROM lessons
                WHERE lesson_date = ? AND lesson_time = ? AND id != ?
                """,
                (day_value.isoformat(), lesson_time, lesson_id),
            ).fetchone()
            if collision:
                await query.edit_message_text("⛔ Этот слот уже занят. Выберите другое время.")
                return
            result = conn.execute(
                "UPDATE lessons SET lesson_date = ?, lesson_time = ? WHERE id = ?",
                (day_value.isoformat(), lesson_time, lesson_id),
            )
        if result.rowcount == 0:
            await query.edit_message_text("⛔ Урок не найден.")
            return
        await query.edit_message_text(
            f"✅ Урок перенесён на {format_day_label(day_value)} в {lesson_time}."
        )
        return

    if data.startswith("st_mv_slot:"):
        _, lesson_id_raw, day_raw, time_raw = data.split(":")
        lesson_id = int(lesson_id_raw)
        day_value = datetime.strptime(day_raw, "%Y%m%d").date()
        if not is_in_booking_window(day_value):
            await query.edit_message_text("⛔ Перенос возможен только на ближайшие 7 дней.")
            return
        lesson_time = normalize_lesson_time(f"{time_raw[:2]}:{time_raw[2:]}")
        if not lesson_time:
            await query.edit_message_text("⛔ Некорректный слот времени.")
            return
        with get_connection() as conn:
            owner_row = owned_lesson_row(conn, lesson_id, user)
            if owner_row is None:
                await query.edit_message_text("⛔ Доступно только для ваших уроков.")
                return
            old_day_value = datetime.strptime(owner_row["lesson_date"], "%Y-%m-%d").date()
            old_time = owner_row["lesson_time"]
            collision = conn.execute(
                """
                SELECT id FROM lessons
                WHERE lesson_date = ? AND lesson_time = ? AND id != ?
                """,
                (day_value.isoformat(), lesson_time, lesson_id),
            ).fetchone()
            if collision:
                await query.edit_message_text("⛔ Этот слот уже занят. Выберите другое время.")
                return
            conn.execute(
                """
                UPDATE lessons
                SET lesson_date = ?,
                    lesson_time = ?,
                    student_id = ?,
                    student_name = ?,
                    student_username = ?,
                    student_has_username = ?
                WHERE id = ?
                """,
                (
                    day_value.isoformat(),
                    lesson_time,
                    user.id,
                    student_data(user)[0],
                    student_data(user)[1],
                    student_data(user)[2],
                    lesson_id,
                ),
            )
        await notify_admin_about_student_move(
            context=context,
            user=user,
            old_day=old_day_value,
            old_time=old_time,
            new_day=day_value,
            new_time=lesson_time,
        )
        await query.edit_message_text(
            f"✅ Ваш урок перенесён на {format_day_label(day_value)} в {lesson_time}."
        )
        return


def main() -> None:
    token = BOT_TOKEN.strip()
    if not token:
        raise RuntimeError("Укажите корректный BOT_TOKEN в коде.")
    if ADMIN_ID <= 0:
        raise RuntimeError("Укажите корректный ADMIN_ID в коде.")

    init_db()
    app = Application.builder().token(token).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_menu))
    app.add_handler(CallbackQueryHandler(handle_callbacks))
    app.run_polling()


if __name__ == "__main__":
    main()
