```python
from datetime import datetime
import asyncio
import csv
import io
import os
import random
import re
import threading
import time
import requests
from flask import Flask
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

try:
    import openpyxl
except ImportError:
    openpyxl = None

try:
    import docx
except ImportError:
    docx = None

# ==========================================
# 1. RENDER KEEP-ALIVE SERVER (Flask)
# ==========================================
web_app = Flask(__name__)


@web_app.route("/")
def health_check():
    return "FAF Quiz Bot is running successfully!", 200


def run_web_server():
    port = int(os.environ.get("PORT", 8080))
    web_app.run(host="0.0.0.0", port=port)


# ==========================================
# 2. CONFIG & FIREBASE REALTIME DATABASE HELPERS
# ==========================================
FIREBASE_DB_URL = os.environ.get(
    "FIREBASE_DB_URL", "https://faf-quiz-default-rtdb.firebaseio.com"
).rstrip("/")

ADMIN_CHAT_ID = os.environ.get("ADMIN_CHAT_ID", "").strip()
SUPER_ADMIN_ID = os.environ.get("SUPER_ADMIN_ID", "").strip()
ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "Wizzela").lstrip("@").strip()

# Open list of Channel/Group IDs or @usernames where the bot is Admin.
# Add IDs directly here (e.g. "-1001234567890", "@your_channel") or manage them in Admin -> Broadcast -> Manage Channels/Groups.
BROADCAST_CHANNELS: list[str] = []


def get_all_broadcast_channels() -> list[dict]:
    """Combines open BROADCAST_CHANNELS list in code with channels saved in Firebase."""
    channels: list[dict] = []
    seen: set[str] = set()
    env_raw = os.environ.get("BROADCAST_CHANNELS", "").strip()
    env_list = [x.strip() for x in env_raw.split(",") if x.strip()] if env_raw else []

    for ch_id in list(BROADCAST_CHANNELS) + env_list:
        key = str(ch_id).strip()
        if key and key not in seen:
            seen.add(key)
            channels.append({"id": key, "title": key, "source": "code"})

    fb_channels = db_get("/broadcast_channels") or {}
    if isinstance(fb_channels, dict):
        for k, v in fb_channels.items():
            if isinstance(v, dict):
                cid = str(v.get("chat_id", k)).strip()
                title = str(v.get("title") or cid)
                if cid and cid not in seen:
                    seen.add(cid)
                    channels.append({"id": cid, "title": title, "fb_key": k, "source": "firebase"})
    return channels


def db_get(path: str):
    """Safely fetches JSON data from Firebase RTDB."""
    clean_path = path if path.startswith("/") else f"/{path}"
    if not clean_path.endswith(".json"):
        clean_path = f"{clean_path}.json"
    url = f"{FIREBASE_DB_URL}{clean_path}"
    try:
        res = requests.get(url, timeout=8)
        if res.status_code == 200:
            return res.json()
    except Exception as e:
        print(f"[Firebase GET Error] {clean_path}: {e}")
    return None


def db_post(path: str, payload: dict):
    """Appends a record under path using Firebase RTDB POST."""
    clean_path = path if path.startswith("/") else f"/{path}"
    if not clean_path.endswith(".json"):
        clean_path = f"{clean_path}.json"
    url = f"{FIREBASE_DB_URL}{clean_path}"
    try:
        res = requests.post(url, json=payload, timeout=8)
        return res.status_code in (200, 201)
    except Exception as e:
        print(f"[Firebase POST Error] {clean_path}: {e}")
        return False


def db_put(path: str, payload):
    """Writes data to a specific Firebase RTDB path."""
    clean_path = path if path.startswith("/") else f"/{path}"
    if not clean_path.endswith(".json"):
        clean_path = f"{clean_path}.json"
    url = f"{FIREBASE_DB_URL}{clean_path}"
    try:
        res = requests.put(url, json=payload, timeout=8)
        return res.status_code in (200, 201)
    except Exception as e:
        print(f"[Firebase PUT Error] {clean_path}: {e}")
        return False


def db_patch(path: str, payload: dict):
    """Updates specific fields under path using Firebase RTDB PATCH."""
    clean_path = path if path.startswith("/") else f"/{path}"
    if not clean_path.endswith(".json"):
        clean_path = f"{clean_path}.json"
    url = f"{FIREBASE_DB_URL}{clean_path}"
    try:
        res = requests.patch(url, json=payload, timeout=8)
        return res.status_code in (200, 201)
    except Exception as e:
        print(f"[Firebase PATCH Error] {clean_path}: {e}")
        return False


def db_delete(path: str):
    """Deletes a node from Firebase RTDB."""
    clean_path = path if path.startswith("/") else f"/{path}"
    if not clean_path.endswith(".json"):
        clean_path = f"{clean_path}.json"
    url = f"{FIREBASE_DB_URL}{clean_path}"
    try:
        res = requests.delete(url, timeout=8)
        return res.status_code in (200, 204)
    except Exception as e:
        print(f"[Firebase DELETE Error] {clean_path}: {e}")
        return False


def track_active_bot_user(user):
    """Keeps lightweight user record for Status count, Broadcast delivery, and active time tracking."""
    if not user or not getattr(user, "id", None):
        return
    uid_str = str(user.id)
    now_ts = time.time()
    existing = db_get(f"/bot_users/{uid_str}")
    payload = {
        "user_id": user.id,
        "first_name": user.first_name or "",
        "username": user.username or "",
        "last_active": datetime.utcnow().isoformat(),
    }
    if not isinstance(existing, dict) or not existing.get("joined_at"):
        payload["joined_at"] = datetime.utcnow().isoformat()
    db_patch(f"/bot_users/{uid_str}", payload)

    # Active time tracking (counts gap <= 10 mins as active session time)
    stats = db_get(f"/user_stats/{uid_str}") or {}
    if not isinstance(stats, dict):
        stats = {}
    last_ping = float(stats.get("last_ping_ts", 0) or 0)
    total_sec = int(stats.get("total_seconds", 0) or 0)
    if last_ping > 0 and 0 < (now_ts - last_ping) <= 600:
        total_sec += int(now_ts - last_ping)
    db_patch(f"/user_stats/{uid_str}", {
        "user_id": user.id,
        "name": f"{user.first_name or ''} {user.last_name or ''}".strip() or "User",
        "username": user.username or "",
        "total_seconds": total_sec,
        "last_ping_ts": now_ts,
        "last_seen": datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC"),
    })


def log_user_activity(user, action_text: str):
    """Appends a concise user activity event and keeps the latest 60 logs."""
    if not user or not getattr(user, "id", None):
        return
    name = f"{user.first_name or ''} {user.last_name or ''}".strip() or "User"
    uname = f"@{user.username}" if getattr(user, "username", None) else ""
    entry = {
        "user_id": user.id,
        "name": name,
        "username": uname,
        "action": action_text,
        "time": datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC"),
        "ts": time.time(),
    }
    logs = db_get("/activity_logs_recent")
    if not isinstance(logs, list):
        logs = []
    logs.insert(0, entry)
    db_put("/activity_logs_recent", logs[:60])


def increment_user_quiz_stats(user, questions_count: int = 0, completed_inc: int = 0):
    if not user or not getattr(user, "id", None):
        return
    uid_str = str(user.id)
    stats = db_get(f"/user_stats/{uid_str}") or {}
    if not isinstance(stats, dict):
        stats = {}
    q_total = int(stats.get("questions_answered", 0) or 0) + questions_count
    c_total = int(stats.get("quizzes_completed", 0) or 0) + completed_inc
    db_patch(f"/user_stats/{uid_str}", {
        "questions_answered": q_total,
        "quizzes_completed": c_total,
    })


def get_quiz_subject_db_path(grade: str, stream: str | None, subject_code: str) -> str:
    """Returns canonical Firebase path for a subject's quiz bank."""
    if grade in ("11", "12") and subject_code in ("math", "eng"):
        return f"/quiz_bank/grade_{grade}/common/{subject_code}"
    if grade in ("11", "12") and stream in ("nat", "soc"):
        return f"/quiz_bank/grade_{grade}/{stream}/{subject_code}"
    return f"/quiz_bank/grade_{grade}/{subject_code}"


def get_quiz_progress_db_path(user_id: int, grade: str, stream: str | None, subject_code: str, unit_key: str) -> str:
    """Returns Firebase path tracking seen question keys per user and unit."""
    if grade in ("11", "12") and subject_code in ("math", "eng"):
        scope = "common"
    elif grade in ("11", "12") and stream in ("nat", "soc"):
        scope = stream
    else:
        scope = "general"
    return f"/user_quiz_progress/{user_id}/grade_{grade}/{scope}/{subject_code}/{unit_key}"


def fetch_subject_units(grade: str, stream: str | None, subject_code: str, released_only: bool = False) -> list[tuple[str, dict]]:
    """Fetches ordered (unit_key, unit_dict) pairs for a given subject from Firebase RTDB."""
    subj_path = get_quiz_subject_db_path(grade, stream, subject_code)
    data = db_get(f"{subj_path}/units")
    if not isinstance(data, dict):
        return []

    def sort_key(k: str):
        num_part = "".join(ch for ch in k if ch.isdigit())
        return (int(num_part) if num_part else 999999, k)

    units_list: list[tuple[str, dict]] = []
    for k in sorted(data.keys(), key=sort_key):
        val = data[k]
        if not isinstance(val, dict):
            continue
        if released_only and not bool(val.get("released", False)):
            continue
        units_list.append((k, val))
    return units_list


def fetch_unit_questions_with_keys(grade: str, stream: str | None, subject_code: str, unit_key: str) -> list[tuple[str, dict]]:
    """Fetches ordered (q_key, question_dict) pairs for a unit from Firebase RTDB."""
    subj_path = get_quiz_subject_db_path(grade, stream, subject_code)
    data = db_get(f"{subj_path}/units/{unit_key}/questions")
    if isinstance(data, dict):
        def sort_key(k: str):
            num_part = "".join(ch for ch in k if ch.isdigit())
            return (int(num_part) if num_part else 999999, k)

        return [(k, data[k]) for k in sorted(data.keys(), key=sort_key) if isinstance(data[k], dict)]
    elif isinstance(data, list):
        return [(f"q{i+1}", item) for i, item in enumerate(data) if isinstance(item, dict)]
    return []


def fetch_unit_questions(grade: str, stream: str | None, subject_code: str, unit_key: str) -> list[dict]:
    """Fetches ordered questions for a given grade, stream/common, subject, and unit from Firebase RTDB."""
    return [q_obj for _, q_obj in fetch_unit_questions_with_keys(grade, stream, subject_code, unit_key)]


def save_user_quiz_attempt(user_id: int, attempt_record: dict):
    """Saves a completed quiz attempt under the user's history in Firebase RTDB."""
    db_post(f"/user_results/{user_id}/attempts", attempt_record)


def fetch_user_quiz_attempts(user_id: int) -> list[tuple[str, dict]]:
    """Fetches user's saved quiz attempts sorted newest first."""
    raw = db_get(f"/user_results/{user_id}/attempts")
    if not isinstance(raw, dict):
        return []
    items = [(k, v) for k, v in raw.items() if isinstance(v, dict)]
    items.sort(key=lambda pair: pair[1].get("timestamp", ""), reverse=True)
    return items


# ==========================================
# 3. UI TEXTS & SUBJECT CATALOGS (ENGLISH ONLY)
# ==========================================
TEXTS = {
    "welcome": "Welcome, {}! Welcome to FAF Quiz.",
    "btn_quiz": "📚 Quiz",
    "btn_result": "📊 Result",
    "btn_support": "💬 Support",
    "btn_about": "ℹ️ About Us",
    "btn_main_menu": "🏠 Main Menu",
    "btn_back": "⬅️ Back",
    "btn_try_again": "🔄 Try Again",
    "select_grade": "Please select your grade:",
    "select_stream": "Please select your stream:",
    "select_subject": "Please select a subject:",
    "select_unit": "Please select a unit:",
    "coming_soon": "⏳ Not released yet / Coming soon for this selection.",
    "available_q": "📌 Total available questions: {}\n\nPlease select the number of questions:",
    "custom_prompt": "✍️ Enter the number of questions you want (1 to {}):",
    "exceed_max_capped": "⚠️ Only {} questions are available. Starting with the maximum available ({}) questions.",
    "invalid_number": "⚠️ Please enter a valid positive number (1 to {}):",
    "quiz_finished": "🎉 Quiz Completed!\n\n📊 Score: {} out of {} ({}%)\n\n{}",
    "review_title": "📝 Questions Review:\n",
    "correct_label": "✅ Correct!",
    "wrong_label": "❌ Incorrect!",
    "your_choice": "Your choice",
    "correct_answer": "Correct answer",
    "good_job": "👏 Great job! Keep it up!",
    "keep_trying": "💪 Good effort! Practice more to improve your score.",
    "quit_confirm": "⚠️ You have an active quiz! Would you like to minimize or cancel it?",
    "btn_minimize": "🟡 Minimize",
    "btn_cancel": "❌ Cancel Quiz",
    "resume_quiz": "🔄 You have an unfinished quiz! Would you like to resume?",
    "btn_resume": "▶️ Resume",
    # Result section texts
    "result_menu_prompt": "📊 Result Section\n\nChoose what you want to view:",
    "btn_quiz_history": "🕒 Quiz History",
    "btn_grade_result": "🏫 Grade Result",
    "no_quiz_history": "📭 You have no saved quiz history yet.",
    "grade_result_prompt": "🏫 Grade Result\n\nSelect a ranking view or a grade:",
    "btn_top_in_all": "🏆 Top in All",
    "top_all_not_ready": "⏳ Top in All is not released yet because all grades, sections, and subjects have not been finalized/closed yet.",
    "top_grade_not_ready": "⏳ Top in {} is not released yet because all sections and results for this grade/stream are not completed yet.",
    "top_section_not_ready": "⏳ Top in Section {} is not released yet because results for this section are not completed yet.",
    "section_not_released": "⏳ Results for Section {} have not been released yet.",
    "btn_top_in_grade": "🏆 Top in Grade {}",
    "btn_top_in_class": "🏆 Top in Class ({})",
    "btn_each_subject": "📘 Each Subject",
    "btn_all_subjects": "📚 All",
    "enter_4digit_code": "🔑 Please enter your 4-digit student code to view your result:",
    "invalid_4digit_code": "⚠️ Invalid code format. Please enter a 4-digit code (e.g., 1234):",
    "code_not_found": "⚠️ No student record found for code {} in this selection.",
    # About Us & Feedback texts
    "about_text": (
        "ℹ️ About FAF Quiz\n\n"
        "FAF Quiz is an educational Telegram bot built to help Grade 9–12 students practice "
        "subject questions, track their learning progress, and check school/class results in one organized place.\n\n"
        "What You Can Do:\n"
        "• 📚 Quiz: Practice by grade, stream (Natural & Social Science), subject, and unit, with answer reviews and clear explanations.\n"
        "• 📊 Result: View your personal quiz history and check grade/section results (including Top rankings when finalized and personal results via your 4-digit code).\n"
        "• 💬 Support: Reach out for help, report issues, or ask questions.\n\n"
        "Built for focused study and steady improvement."
    ),
    "btn_feedback": "✍️ Feedback",
    "feedback_prompt": "✍️ Please write your feedback or review about FAF Quiz below:",
    "feedback_sent": "✅ Thank you! Your feedback has been sent.",
    "admin_chat_missing": "⚠️ Feedback/Support channel is not configured yet. Please contact the admin directly.",
    # Support texts
    "support_text": (
        "💬 Support & Help Center\n\n"
        "Quick Help:\n"
        "• How to practice: Tap 📚 Quiz → Grade → Stream (11–12) → Subject → Unit.\n"
        "• How to check class results: Tap 📊 Result → Grade Result → Grade & Section → enter your 4-digit student code.\n"
        "• Need your 4-digit code? Ask your teacher or contact support below.\n\n"
        "If you have a question or issue, tap Ask Support below and we will reply directly to you here:"
    ),
    "btn_ask_support": "📩 Ask Support",
    "btn_direct_contact": "👤 Direct Contact",
    "support_prompt": "📩 Please describe your question or issue below. Our support team will reply directly to you:",
    "support_sent": "✅ Your support message has been sent! You will receive a reply here soon.",
    # Admin Dashboard texts
    "admin_unauthorized": "⛔ Access Denied. You are not authorized to open the Admin Dashboard.",
    "admin_menu_title": "🛠 Admin Dashboard\n\nSelect a management module below:",
    "btn_adm_result": "📊 Manage Result",
    "btn_adm_section": "🏫 Manage Section",
    "btn_adm_quiz": "📚 Manage Quiz",
    "btn_adm_admin": "👥 Manage Admin",
    "btn_adm_code": "🔢 Manage Code",
    "btn_adm_status": "📈 Status",
    "btn_adm_broadcast": "📢 Broadcast",
    "adm_sec_title": "🏫 Manage Section\n\nChoose an action:",
    "btn_add_section": "➕ Add Section",
    "btn_add_students": "➕ Add Students",
    "btn_edit_section": "✏️ Edit Section",
    "btn_edit_student": "✏️ Edit Student",
    "btn_view_roster": "📋 View Roster & Codes",
    "btn_delete_all_roster": "🗑 Delete All Roster",
    "adm_res_title": "📊 Manage Result\n\nChoose an action:",
    "btn_add_result": "➕ Add Result",
    "btn_edit_result": "✏️ Edit Result",
    "btn_release_close": "🔓 Release / 🔒 Close",
    "btn_delete_all_results": "🗑 Delete All Results",
}

GRADE_9_10_SUBJECTS = [
    ("English", "eng"),
    ("Maths", "math"),
    ("Economics", "eco"),
    ("Geography", "geo"),
    ("Physics", "phy"),
    ("Biology", "bio"),
    ("Chemistry", "chem"),
    ("Citizenship", "cit"),
    ("History", "his"),
    ("IT", "it"),
    ("HPE", "hpe"),
    ("Amharic", "amh"),
    ("Silt'igna", "slt"),
]

NATURAL_SUBJECTS = [
    ("Maths", "math"),
    ("English", "eng"),
    ("Physics", "phy"),
    ("Biology", "bio"),
    ("Chemistry", "chem"),
    ("IT", "it"),
    ("Agriculture", "agri"),
    ("Construction", "const"),
]

SOCIAL_SUBJECTS = [
    ("Maths", "math"),
    ("English", "eng"),
    ("Economics", "eco"),
    ("Geography", "geo"),
    ("History", "his"),
    ("Journalism", "jour"),
    ("Citizenship", "cit"),
]

SUBJECT_NAME_MAP = {code: name for name, code in (GRADE_9_10_SUBJECTS + NATURAL_SUBJECTS + SOCIAL_SUBJECTS)}

SUBJECT_EMOJI_MAP = {
    "math": "📐",
    "eng": "📖",
    "phy": "⚛️",
    "bio": "🧬",
    "chem": "🧪",
    "it": "💻",
    "geo": "🌍",
    "his": "📜",
    "eco": "💹",
    "cit": "⚖️",
    "agri": "🌱",
    "const": "🏗",
    "jour": "📰",
    "hpe": "🏃",
    "amh": "🇪🇹",
    "slt": "🗣",
}


def subject_label_with_emoji(sub_code: str) -> str:
    name = SUBJECT_NAME_MAP.get(sub_code, sub_code.upper())
    emoji = SUBJECT_EMOJI_MAP.get(sub_code, "📘")
    return f"{emoji} {name}"


HEADER_TO_SUBJ_CODE = {
    "SILT": "slt",
    "SILT'IGNA": "slt",
    "AMHA": "amh",
    "AMHARIC": "amh",
    "ENG": "eng",
    "ENGLISH": "eng",
    "MATHES": "math",
    "MATHS": "math",
    "MATH": "math",
    "MATHEMATICS": "math",
    "PHY": "phy",
    "PHYSICS": "phy",
    "CHEM": "chem",
    "CHEMISTRY": "chem",
    "BIO": "bio",
    "BIOLOGY": "bio",
    "GEO": "geo",
    "GEOGRAPHY": "geo",
    "HIST": "his",
    "HISTORY": "his",
    "CITIZEN": "cit",
    "CITIZENSHIP": "cit",
    "ECO": "eco",
    "ECONOMICS": "eco",
    "I.T": "it",
    "IT": "it",
    "HPE": "hpe",
    "AGRI": "agri",
    "AGRICULTURE": "agri",
    "CONST": "const",
    "CONSTRUCTION": "const",
    "JOUR": "jour",
    "JOURNALISM": "jour",
}


# ==========================================
# 4. HELPER FUNCTIONS (PLAIN SAFE TEXT + CLEAN CHAT)
# ==========================================
async def delete_user_message(update: Update):
    if update.message:
        try:
            await update.message.delete()
        except Exception:
            pass


async def cleanup_prompt_message(context: ContextTypes.DEFAULT_TYPE, chat_id: int):
    msg_id = context.user_data.pop("prompt_msg_id", None)
    if msg_id:
        try:
            await context.bot.delete_message(chat_id=chat_id, message_id=msg_id)
        except Exception:
            pass


def clear_input_states(context: ContextTypes.DEFAULT_TYPE):
    keys_to_clear = [
        "waiting_for_custom_count",
        "waiting_for_student_code",
        "waiting_for_feedback",
        "waiting_for_support",
        "adm_state",
    ]
    for k in keys_to_clear:
        context.user_data.pop(k, None)


async def edit_or_send(update: Update, text: str, reply_markup=None):
    """Edits current message on callback or sends a clean reply without Markdown parser crashes."""
    query = update.callback_query
    if query:
        await query.answer()
        try:
            await query.edit_message_text(text=text, reply_markup=reply_markup)
            return
        except Exception:
            pass

    if update.message:
        await delete_user_message(update)
        await update.message.reply_text(text=text, reply_markup=reply_markup)


async def send_long_text(update: Update, full_text: str, reply_markup=None):
    """Splits long text safely to stay within Telegram's 4096-character limit."""
    chunks = [full_text[i : i + 3900] for i in range(0, len(full_text), 3900)] or [full_text]
    if len(chunks) == 1:
        await edit_or_send(update, chunks[0], reply_markup)
    else:
        for part in chunks[:-1]:
            if update.callback_query and update.callback_query.message:
                await update.callback_query.message.reply_text(part)
            elif update.message:
                await update.message.reply_text(part)
        await edit_or_send(update, chunks[-1], reply_markup)


# ==========================================
# 4B. ROLE & PERMISSION HELPERS (RBAC)
# ==========================================
def is_super_admin_user(user) -> bool:
    """Super Admin (Eliyas): cannot be removed or demoted by anyone."""
    if not user:
        return False
    uid_str = str(user.id)
    if SUPER_ADMIN_ID and uid_str == SUPER_ADMIN_ID:
        return True
    if not SUPER_ADMIN_ID and ADMIN_CHAT_ID and uid_str == ADMIN_CHAT_ID:
        return True
    return False


def get_admin_record(user) -> dict | None:
    """Returns normalized admin role dict for user, or None if not an admin."""
    if not user:
        return None
    if is_super_admin_user(user):
        return {"user_id": str(user.id), "name": user.full_name or "Super Admin", "role": "super_admin"}

    uid_str = str(user.id)
    uname_lower = (user.username or "").lower()
    admins_map = db_get("/admins")

    if isinstance(admins_map, dict):
        if uid_str in admins_map and isinstance(admins_map[uid_str], dict):
            rec = dict(admins_map[uid_str])
            rec.setdefault("role", "director")
            return rec
        for _, v in admins_map.items():
            if isinstance(v, dict):
                v_uid = str(v.get("user_id", "")).strip()
                v_uname = str(v.get("username", "")).lstrip("@").lower()
                if (v_uid and v_uid == uid_str) or (uname_lower and v_uname and v_uname == uname_lower):
                    rec = dict(v)
                    rec.setdefault("role", "director")
                    return rec

    if ADMIN_CHAT_ID and uid_str == ADMIN_CHAT_ID:
        return {"user_id": uid_str, "name": user.full_name or "Director", "role": "director"}
    if ADMIN_USERNAME and uname_lower == ADMIN_USERNAME.lower():
        return {"user_id": uid_str, "name": user.full_name or "Super Admin", "role": "super_admin"}
    return None


def is_authorized_admin(user) -> bool:
    return get_admin_record(user) is not None


def get_user_role(user) -> str:
    rec = get_admin_record(user)
    return str(rec.get("role", "none")) if isinstance(rec, dict) else "none"


def can_manage_admins(user) -> bool:
    return get_user_role(user) in ("super_admin", "director")


def can_user_access_module(user, module: str) -> bool:
    """Strict module-level visibility and access gate."""
    role = get_user_role(user)
    if role in ("super_admin", "director"):
        return True
    if role == "teacher":
        return module in ("result", "quiz")
    if role == "homeroom":
        return module in ("result", "section", "code")
    if role == "broadcaster":
        return module == "broadcast"
    return False


def can_remove_admin_target(actor_user, target_uid: str) -> tuple[bool, str]:
    if SUPER_ADMIN_ID and str(target_uid).strip() == SUPER_ADMIN_ID:
        return False, "⛔ Super Admin cannot be removed by anyone."
    target_rec = db_get(f"/admins/{target_uid}")
    if isinstance(target_rec, dict) and target_rec.get("role") == "super_admin":
        return False, "⛔ Super Admin cannot be removed by anyone."
    if not can_manage_admins(actor_user):
        return False, "⛔ Access Denied."
    return True, "OK"


def can_user_edit_subject(user, grade: str, stream: str | None, sec_code: str, sub_code: str) -> bool:
    """
    - Super Admin & Director: full access.
    - Subject Teacher: restricted to assigned grade, stream (unless common math/eng), subject, and allowed sections.
    - Homeroom / Broadcaster: CANNOT modify Each Subject scores.
    """
    role = get_user_role(user)
    if role in ("super_admin", "director"):
        return True
    if role in ("homeroom", "broadcaster"):
        return False
    if role == "teacher":
        rec = get_admin_record(user) or {}
        if str(rec.get("grade", "")) != str(grade):
            return False
        if grade in ("11", "12") and stream and stream != "general" and sub_code not in ("math", "eng"):
            rec_stream = rec.get("stream")
            if rec_stream and rec_stream != "general" and str(rec_stream) != str(stream):
                return False
        if str(rec.get("subject", "")).lower() != str(sub_code).lower():
            return False
        allowed_secs = rec.get("sections")
        if isinstance(allowed_secs, list) and allowed_secs:
            upper_allowed = {str(s).strip().upper() for s in allowed_secs}
            if str(sec_code).strip().upper() not in upper_allowed:
                return False
        return True
    return False


def can_user_manage_quiz(user, grade: str, stream: str | None, sub_code: str) -> bool:
    role = get_user_role(user)
    if role in ("super_admin", "director"):
        return True
    if role == "teacher":
        rec = get_admin_record(user) or {}
        if str(rec.get("grade", "")) != str(grade):
            return False
        if str(rec.get("subject", "")).lower() != str(sub_code).lower():
            return False
        if grade in ("11", "12") and sub_code not in ("math", "eng") and stream in ("nat", "soc"):
            rec_stream = rec.get("stream")
            if rec_stream and rec_stream != "general" and str(rec_stream) != str(stream):
                return False
        return True
    return False


def can_user_manage_section(user, grade: str, stream: str | None, sec_code: str) -> bool:
    role = get_user_role(user)
    if role in ("super_admin", "director"):
        return True
    if role == "homeroom":
        rec = get_admin_record(user) or {}
        if str(rec.get("grade", "")) != str(grade):
            return False
        if grade in ("11", "12") and stream and stream != "general":
            rec_stream = rec.get("stream")
            if rec_stream and rec_stream != "general" and str(rec_stream) != str(stream):
                return False
        if str(rec.get("section", "")).strip().upper() != str(sec_code).strip().upper():
            return False
        return True
    return False


def normalize_student_name(raw: str) -> str:
    cleaned = re.sub(r"\s+", " ", (raw or "").strip()).upper()
    return cleaned


def canonical_name_key(raw: str) -> str:
    norm = normalize_student_name(raw)
    return re.sub(r"[^A-Z0-9\s]", " ", norm)


def normalize_sex(raw: str | None) -> str:
    if not raw:
        return ""
    val = str(raw).strip().upper()
    if val in ("M", "MALE"):
        return "M"
    if val in ("F", "FEMALE"):
        return "F"
    return ""


def get_stream_key(grade: str, stream: str | None) -> str:
    return stream if (grade in ("11", "12") and stream in ("nat", "soc")) else "general"


def get_section_db_path(grade: str, stream: str | None, section_code: str | None = None) -> str:
    stream_key = get_stream_key(grade, stream)
    base = f"/school_sections/grade_{grade}/{stream_key}"
    if section_code:
        return f"{base}/{section_code.upper()}"
    return base


def get_result_section_db_path(grade: str, stream: str | None, sec_code: str) -> str:
    """Canonical path separating 9/10 and 11/12 Natural vs Social so sections never collide."""
    stream_key = get_stream_key(grade, stream)
    return f"/school_results/sections/grade_{grade}/{stream_key}/{sec_code.upper()}"


def get_result_section_data(grade: str, stream: str | None, sec_code: str) -> dict | None:
    """Fetches result section data with fallback to legacy path if present."""
    new_path = get_result_section_db_path(grade, stream, sec_code)
    data = db_get(new_path)
    if isinstance(data, dict):
        return data
    legacy = db_get(f"/school_results/sections/grade_{grade}/{sec_code.upper()}")
    if isinstance(legacy, dict) and "students" in legacy:
        return legacy
    return None


def collect_all_used_codes() -> set[str]:
    used: set[str] = set()
    root = db_get("/school_sections")
    if not isinstance(root, dict):
        return used
    for g_val in root.values():
        if not isinstance(g_val, dict):
            continue
        for st_val in g_val.values():
            if not isinstance(st_val, dict):
                continue
            for sec_val in st_val.values():
                if not isinstance(sec_val, dict):
                    continue
                students = sec_val.get("students")
                if isinstance(students, dict):
                    used.update(str(k) for k in students.keys())
    return used


def generate_unique_4digit_code(used_codes: set[str]) -> str:
    for _ in range(5000):
        candidate = str(random.randint(1000, 9999))
        if candidate not in used_codes:
            used_codes.add(candidate)
            return candidate
    raise RuntimeError("Exhausted available 4-digit student codes.")


def _detect_name_columns(header_row: list) -> tuple[int | None, int | None, int | None]:
    """Detects (first_or_full_name_col, father_name_col, grandfather_name_col)."""
    name_col = None
    f_col = None
    gf_col = None
    for c_idx, cell in enumerate(header_row):
        if cell is None:
            continue
        h_norm = normalize_student_name(str(cell))
        if "NAME OF STUDENT" in h_norm or h_norm in ("STUDENT NAME", "FULL NAME"):
            name_col = c_idx
        elif h_norm in ("NAME", "FIRST NAME", "F. NAME"):
            if name_col is None:
                name_col = c_idx
        elif h_norm in ("F.NAME", "FATHER NAME", "FATHER'S NAME", "MIDDLE NAME", "F NAME"):
            f_col = c_idx
        elif h_norm in ("G.F.NAME", "GF.NAME", "GF NAME", "G.F NAME", "GRANDFATHER NAME", "GRAND FATHER NAME", "LAST NAME"):
            gf_col = c_idx
    return name_col, f_col, gf_col


def _extract_combined_name_from_row(row: list, name_col: int | None, f_col: int | None, gf_col: int | None) -> str:
    """Combines NAME + F.NAME + G.F.NAME if split across columns, or reads single name column."""
    parts: list[str] = []
    for col in (name_col, f_col, gf_col):
        if col is not None and col < len(row) and row[col] is not None:
            s = str(row[col]).strip()
            if s and not s.isdigit():
                parts.append(s)
    return normalize_student_name(" ".join(parts))


def parse_students_from_text(raw_text: str) -> list[dict]:
    results: list[dict] = []
    skip_words = {"R.NO", "NAME", "NAME OF STUDENT", "SEX", "GENDER", "AGE", "SEMESTER", "TOTAL", "AVERAGE", "RANK"}
    for line in raw_text.splitlines():
        line = line.strip()
        if not line:
            continue
        line = re.sub(r"^\d+[\.\)\-\:\s]+", "", line).strip()
        if not line:
            continue

        sex_val = ""
        name_part = line
        if "," in line or "|" in line or "\t" in line:
            parts = [p.strip() for p in re.split(r"[,|\t]", line) if p.strip()]
            if len(parts) >= 2 and normalize_sex(parts[-1]):
                sex_val = normalize_sex(parts[-1])
                name_part = " ".join(parts[:-1])
            else:
                name_part = parts[0]
        else:
            tokens = line.split()
            if len(tokens) >= 2 and normalize_sex(tokens[-1]):
                sex_val = normalize_sex(tokens[-1])
                name_part = " ".join(tokens[:-1])

        norm_name = normalize_student_name(name_part)
        if not norm_name or norm_name in skip_words or norm_name.startswith("NAME OF HOME ROOM"):
            continue
        results.append({"name": norm_name, "sex": sex_val})
    return results


def _read_rows_from_spreadsheet(file_bytes: bytes, filename: str) -> list[list]:
    lower_name = (filename or "").lower()
    if lower_name.endswith(".csv") or lower_name.endswith(".txt"):
        decoded = file_bytes.decode("utf-8-sig", errors="replace")
        return list(csv.reader(io.StringIO(decoded)))
    elif lower_name.endswith(".xlsx") or lower_name.endswith(".xlsm"):
        if openpyxl is None:
            raise RuntimeError("openpyxl is not installed on the server. Add openpyxl to requirements.txt.")
        wb = openpyxl.load_workbook(io.BytesIO(file_bytes), data_only=True)
        chosen_sheet = wb.sheetnames[0]
        for candidate in ("1st rank", "Sheet2", "Students", "Roster"):
            if candidate in wb.sheetnames:
                chosen_sheet = candidate
                break
        ws = wb[chosen_sheet]
        return [[ws.cell(r, c).value for c in range(1, ws.max_column + 1)] for r in range(1, ws.max_row + 1)]
    else:
        raise ValueError("Unsupported file format. Please upload an .xlsx or .csv file.")


def parse_students_from_spreadsheet(file_bytes: bytes, filename: str) -> list[dict]:
    """Extracts unique student full names (combining NAME + F.NAME + G.F.NAME when split) and optional sex."""
    rows_2d = _read_rows_from_spreadsheet(file_bytes, filename)

    name_col = None
    f_col = None
    gf_col = None
    sex_col = None
    sem_col = None
    start_row = 0

    for idx, row in enumerate(rows_2d[:15]):
        nc, fc, gfc = _detect_name_columns(row)
        if nc is not None:
            name_col, f_col, gf_col = nc, fc, gfc
            start_row = idx + 1
            for c_idx, cell in enumerate(row):
                cell_str = normalize_student_name(str(cell)) if cell is not None else ""
                if cell_str in ("SEX", "GENDER"):
                    sex_col = c_idx
                elif cell_str == "SEMESTER":
                    sem_col = c_idx
            break

    if name_col is None:
        name_col = 1 if (rows_2d and len(rows_2d[0]) > 1) else 0
        start_row = 0

    extracted: list[dict] = []
    seen_names: set[str] = set()
    invalid_markers = {
        "NAME OF STUDENT", "STUDENT NAME", "FULL NAME", "NAME", "F.NAME", "G.F.NAME",
        "COLUMN1", "COLUMN2", "R.NO", "R. NO", "NO", "TOTAL", "AVERAGE", "RANK", "1ST", "2ND", "AVE",
    }

    for row in rows_2d[start_row:]:
        norm_name = _extract_combined_name_from_row(row, name_col, f_col, gf_col)
        if (
            not norm_name
            or norm_name in invalid_markers
            or norm_name.startswith("NAME OF HOME ROOM")
            or norm_name.startswith("2018 E.C")
            or norm_name.startswith("2019 E.C")
            or len(norm_name) < 3
        ):
            continue

        if sem_col is not None and sem_col < len(row):
            sem_val = normalize_student_name(str(row[sem_col] or ""))
            if sem_val in ("2ND", "AVE"):
                continue

        sex_val = ""
        if sex_col is not None and sex_col < len(row) and row[sex_col] is not None:
            sex_val = normalize_sex(str(row[sex_col]))

        if norm_name not in seen_names:
            seen_names.add(norm_name)
            extracted.append({"name": norm_name, "sex": sex_val})

    return extracted


def parse_roster_scores_from_spreadsheet(file_bytes: bytes, filename: str) -> dict[str, dict]:
    """Parses multi-subject roster scores from .xlsx or .csv supporting split NAME/F.NAME/G.F.NAME."""
    rows_2d = _read_rows_from_spreadsheet(file_bytes, filename)
    name_col = None
    f_col = None
    gf_col = None
    sem_col = None
    avg_col = None
    tot_col = None
    subj_cols: dict[int, str] = {}
    start_row = 0

    for idx, row in enumerate(rows_2d[:15]):
        nc, fc, gfc = _detect_name_columns(row)
        temp_subjs: dict[int, str] = {}
        temp_sem = None
        temp_avg = None
        temp_tot = None
        for c_idx, cell in enumerate(row):
            if cell is None:
                continue
            h_norm = normalize_student_name(str(cell))
            if h_norm == "SEMESTER":
                temp_sem = c_idx
            elif h_norm in ("AVERAGE", "AVG"):
                temp_avg = c_idx
            elif h_norm in ("TOTAL", "SUM"):
                temp_tot = c_idx
            elif h_norm in HEADER_TO_SUBJ_CODE:
                temp_subjs[c_idx] = HEADER_TO_SUBJ_CODE[h_norm]

        if nc is not None and temp_subjs:
            name_col, f_col, gf_col = nc, fc, gfc
            sem_col = temp_sem
            avg_col = temp_avg
            tot_col = temp_tot
            subj_cols = temp_subjs
            start_row = idx + 1
            break

    if name_col is None or not subj_cols:
        raise ValueError("Could not detect Student Name and Subject columns in the roster file.")

    parsed_map: dict[str, dict] = {}
    for row in rows_2d[start_row:]:
        norm_name = _extract_combined_name_from_row(row, name_col, f_col, gf_col)
        if (
            not norm_name
            or norm_name in ("NAME OF STUDENT", "STUDENT NAME", "TOTAL", "AVERAGE", "RANK", "1ST", "2ND", "AVE")
            or norm_name.startswith("NAME OF HOME ROOM")
            or len(norm_name) < 3
        ):
            continue

        if sem_col is not None and sem_col < len(row):
            sem_val = normalize_student_name(str(row[sem_col] or ""))
            if sem_val in ("2ND", "AVE"):
                continue

        subj_scores: dict[str, float] = {}
        for c_idx, s_code in subj_cols.items():
            if c_idx < len(row) and row[c_idx] is not None:
                try:
                    subj_scores[s_code] = float(row[c_idx])
                except (ValueError, TypeError):
                    pass

        avg_val = None
        if avg_col is not None and avg_col < len(row) and row[avg_col] is not None:
            try:
                avg_val = float(row[avg_col])
            except (ValueError, TypeError):
                avg_val = None

        tot_val = None
        if tot_col is not None and tot_col < len(row) and row[tot_col] is not None:
            try:
                tot_val = float(row[tot_col])
            except (ValueError, TypeError):
                tot_val = None

        if subj_scores or avg_val is not None:
            parsed_map[norm_name] = {
                "subjects": subj_scores,
                "average": avg_val,
                "total": tot_val,
            }

    return parsed_map


def parse_single_subject_file(file_bytes: bytes, filename: str) -> dict:
    """Parses a single-subject score sheet supporting split NAME/F.NAME/G.F.NAME."""
    rows_2d = _read_rows_from_spreadsheet(file_bytes, filename)
    name_col = None
    f_col = None
    gf_col = None
    header_row_idx = None

    for idx, row in enumerate(rows_2d[:15]):
        nc, fc, gfc = _detect_name_columns(row)
        if nc is not None:
            name_col, f_col, gf_col = nc, fc, gfc
            header_row_idx = idx
            break

    if name_col is None:
        name_col = 1 if (rows_2d and len(rows_2d[0]) > 1) else 0
        header_row_idx = 0

    header_row = rows_2d[header_row_idx] if header_row_idx < len(rows_2d) else []
    data_start = header_row_idx + 1
    skip_name_cols = {c for c in (name_col, f_col, gf_col) if c is not None}

    candidate_cols: list[int] = []
    for c_idx in range(len(header_row)):
        if c_idx in skip_name_cols:
            continue
        h_raw = str(header_row[c_idx]).strip() if header_row[c_idx] is not None else ""
        h_norm = normalize_student_name(h_raw)
        if h_norm in ("R.NO", "R. NO", "NO", "SEX", "GENDER", "AGE", "VILAGE", "VILLAGE", "TOTAL", "SUM", "AVERAGE", "AVG", "RANK"):
            continue
        has_num = False
        for r in rows_2d[data_start : data_start + 15]:
            if c_idx < len(r) and r[c_idx] is not None:
                try:
                    float(r[c_idx])
                    has_num = True
                    break
                except (ValueError, TypeError):
                    pass
        if has_num or h_raw:
            candidate_cols.append(c_idx)

    student_rows: list[dict] = []
    for row in rows_2d[data_start:]:
        norm_name = _extract_combined_name_from_row(row, name_col, f_col, gf_col)
        if (
            not norm_name
            or norm_name in ("NAME OF STUDENT", "STUDENT NAME", "TOTAL", "AVERAGE", "RANK", "1ST", "2ND", "AVE")
            or norm_name.startswith("NAME OF HOME ROOM")
            or len(norm_name) < 3
        ):
            continue

        marks_map: dict[int, float] = {}
        for c_idx in candidate_cols:
            if c_idx < len(row) and row[c_idx] is not None:
                try:
                    marks_map[c_idx] = float(row[c_idx])
                except (ValueError, TypeError):
                    pass

        if marks_map:
            student_rows.append({"name": norm_name, "marks": marks_map})

    active_cols = [c_idx for c_idx in candidate_cols if any(c_idx in sr["marks"] for sr in student_rows)]
    if not active_cols or not student_rows:
        raise ValueError("No student names with numeric scores found in the uploaded file.")

    columns_meta: list[dict] = []
    for pos, c_idx in enumerate(active_cols, start=1):
        h_raw = str(header_row[c_idx]).strip() if c_idx < len(header_row) and header_row[c_idx] is not None else ""
        has_named_title = bool(re.search(r"[A-Za-z]", h_raw)) and normalize_student_name(h_raw) not in (
            "COLUMN1", "COLUMN2", "SCORE", "MARK", "MARKS", "RESULT", "VALUE"
        )
        samples = [sr["marks"][c_idx] for sr in student_rows[:5] if c_idx in sr["marks"]]
        columns_meta.append({
            "order": pos,
            "col_idx": c_idx,
            "header_label": h_raw or f"Mark #{pos}",
            "has_named_title": has_named_title,
            "sample_values": samples,
        })

    return {"columns": columns_meta, "student_rows": student_rows}


# ==========================================
# 4C. QUIZ PARSING HELPERS (.DOCX / .TXT / BULK TEXT)
# ==========================================
def extract_lines_from_quiz_document(file_bytes: bytes, filename: str) -> str:
    lower_name = (filename or "").lower()
    if lower_name.endswith(".docx"):
        if docx is None:
            raise RuntimeError("python-docx is not installed on the server. Add python-docx to requirements.txt.")
        document = docx.Document(io.BytesIO(file_bytes))
        lines: list[str] = []
        for para in document.paragraphs:
            txt = para.text.strip()
            if txt:
                lines.append(txt)
        for tbl in document.tables:
            for row in tbl.rows:
                row_txt = " ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
                if row_txt:
                    lines.append(row_txt)
        return "\n".join(lines)
    elif lower_name.endswith(".txt"):
        return file_bytes.decode("utf-8-sig", errors="replace")
    else:
        raise ValueError("Unsupported file format. Please upload a Word (.docx) or text (.txt) file.")


def parse_quiz_questions_from_text(raw_text: str) -> tuple[list[dict], list[str]]:
    raw_lines = [ln.strip() for ln in raw_text.splitlines()]

    q_start_re = re.compile(r"^(?:Q\s*)?(\d+)\s*[\.\)\:]\s*(.+)$", re.IGNORECASE)
    opt_re = re.compile(r"^([A-Ea-e])\s*[\.\)\:]\s*(.+)$")
    tf_line_re = re.compile(r"^(True|False)\s*(\*|✅)?$", re.IGNORECASE)
    ans_re = re.compile(r"^(?:Answer|Ans|Correct(?:\s+Answer)?)\s*[\:\=\-]\s*(.+)$", re.IGNORECASE)
    exp_re = re.compile(r"^(?:Explanation|Exp|Reason)\s*[\:\=\-]\s*(.+)$", re.IGNORECASE)

    blocks: list[list[str]] = []
    current_block: list[str] = []
    seen_meta_in_block = False

    for ln in raw_lines:
        if not ln:
            if current_block:
                blocks.append(current_block)
                current_block = []
                seen_meta_in_block = False
            continue

        if q_start_re.match(ln) and current_block and (
            seen_meta_in_block or any(opt_re.match(x) or tf_line_re.match(x) for x in current_block)
        ):
            blocks.append(current_block)
            current_block = [ln]
            seen_meta_in_block = False
            continue

        if seen_meta_in_block and not exp_re.match(ln) and not ans_re.match(ln):
            blocks.append(current_block)
            current_block = [ln]
            seen_meta_in_block = False
            continue

        if ans_re.match(ln) or exp_re.match(ln):
            seen_meta_in_block = True

        current_block.append(ln)

    if current_block:
        blocks.append(current_block)

    valid_questions: list[dict] = []
    errors: list[str] = []

    for b_idx, blk in enumerate(blocks, start=1):
        q_lines: list[str] = []
        options_raw: list[tuple[str, str, bool]] = []
        ans_raw: str | None = None
        exp_lines: list[str] = []
        in_exp = False

        for ln in blk:
            m_ans = ans_re.match(ln)
            if m_ans:
                ans_raw = m_ans.group(1).strip()
                in_exp = False
                continue

            m_exp = exp_re.match(ln)
            if m_exp:
                exp_lines.append(m_exp.group(1).strip())
                in_exp = True
                continue

            if in_exp:
                exp_lines.append(ln)
                continue

            m_opt = opt_re.match(ln)
            if m_opt:
                letter = m_opt.group(1).upper()
                body = m_opt.group(2).strip()
                if (not options_raw and letter != "A") or re.fullmatch(r"[_\.\-\s…]+", body):
                    if not options_raw:
                        q_lines.append(ln)
                    else:
                        prev_l, prev_b, prev_s = options_raw[-1]
                        options_raw[-1] = (prev_l, f"{prev_b} {ln}", prev_s)
                    continue
                starred = False
                if body.endswith("*") or body.endswith("✅"):
                    starred = True
                    body = body[:-1].strip()
                elif body.startswith("*") or body.startswith("✅"):
                    starred = True
                    body = body[1:].strip()
                options_raw.append((letter, body, starred))
                continue

            m_tf = tf_line_re.match(ln)
            if m_tf and q_lines:
                tf_word = m_tf.group(1).capitalize()
                starred = bool(m_tf.group(2))
                letter = "A" if len(options_raw) == 0 else "B"
                options_raw.append((letter, tf_word, starred))
                continue

            if not options_raw:
                q_lines.append(ln)
            else:
                prev_l, prev_b, prev_s = options_raw[-1]
                options_raw[-1] = (prev_l, f"{prev_b} {ln}", prev_s)

        a_indices = [i for i, (ltr, _, _) in enumerate(options_raw) if ltr == "A"]
        if len(a_indices) > 1:
            last_a = a_indices[-1]
            for ltr, body, _ in options_raw[:last_a]:
                q_lines.append(f"{ltr}: {body}")
            options_raw = options_raw[last_a:]

        q_text = " ".join(q_lines).strip()
        m_qnum = q_start_re.match(q_text)
        if m_qnum:
            q_text = m_qnum.group(2).strip()

        if not q_text:
            errors.append(f"Question #{b_idx}: Missing question text.")
            continue

        if not options_raw and ans_raw and ans_raw.strip().lower() in ("true", "false", "t", "f"):
            options_raw = [("A", "True", False), ("B", "False", False)]

        if len(options_raw) < 2:
            errors.append(f"Question #{b_idx} ('{q_text[:30]}...'): Needs at least 2 options.")
            continue

        formatted_options: list[str] = []
        correct_idx: int | None = None
        letters_list: list[str] = []

        for idx_o, (ltr, body, starred) in enumerate(options_raw):
            formatted_options.append(f"{chr(65 + idx_o)}) {body}")
            letters_list.append(ltr.upper())
            if starred and correct_idx is None:
                correct_idx = idx_o

        if correct_idx is None and ans_raw:
            ans_clean = ans_raw.strip().upper()
            ans_letter = ans_clean[0] if ans_clean else ""
            if ans_clean in ("TRUE", "T"):
                for idx_o, (_, body, _) in enumerate(options_raw):
                    if body.strip().lower() == "true":
                        correct_idx = idx_o
                        break
            elif ans_clean in ("FALSE", "F"):
                for idx_o, (_, body, _) in enumerate(options_raw):
                    if body.strip().lower() == "false":
                        correct_idx = idx_o
                        break

            if correct_idx is None and ans_letter in letters_list:
                correct_idx = letters_list.index(ans_letter)
            elif correct_idx is None:
                for idx_o, (_, body, _) in enumerate(options_raw):
                    if body.strip().upper() == ans_clean:
                        correct_idx = idx_o
                        break

        if correct_idx is None:
            errors.append(f"Question #{b_idx} ('{q_text[:30]}...'): Missing or invalid Answer (use 'Answer: B' or '*').")
            continue

        valid_questions.append({
            "question": q_text,
            "options": formatted_options,
            "correct": correct_idx,
            "explanation": " ".join(exp_lines).strip(),
        })

    return valid_questions, errors


def save_questions_to_unit(grade: str, stream: str | None, sub_code: str, unit_key: str, new_questions: list[dict]) -> int:
    subj_path = get_quiz_subject_db_path(grade, stream, sub_code)
    existing = db_get(f"{subj_path}/units/{unit_key}/questions")
    max_num = 0
    if isinstance(existing, dict):
        for k in existing.keys():
            digits = "".join(ch for ch in str(k) if ch.isdigit())
            if digits:
                max_num = max(max_num, int(digits))
        max_num = max(max_num, len(existing))
    elif isinstance(existing, list):
        max_num = len(existing)

    patch_map: dict[str, dict] = {}
    for idx, q_obj in enumerate(new_questions, start=1):
        patch_map[f"q{max_num + idx}"] = q_obj

    if patch_map:
        db_patch(f"{subj_path}/units/{unit_key}/questions", patch_map)
    return len(patch_map)


def match_student_in_section(query_name: str, registered_students: dict[str, dict]) -> tuple[str | None, dict | None]:
    q_norm = normalize_student_name(query_name)
    q_canon = " ".join(canonical_name_key(query_name).split())
    q_tokens = set(q_canon.split())

    for code_k, stu_v in registered_students.items():
        if not isinstance(stu_v, dict):
            continue
        s_norm = normalize_student_name(stu_v.get("name", ""))
        if s_norm == q_norm:
            return str(code_k), stu_v

    for code_k, stu_v in registered_students.items():
        if not isinstance(stu_v, dict):
            continue
        s_canon = " ".join(canonical_name_key(stu_v.get("name", "")).split())
        if s_canon and s_canon == q_canon:
            return str(code_k), stu_v

    if len(q_tokens) >= 2:
        for code_k, stu_v in registered_students.items():
            if not isinstance(stu_v, dict):
                continue
            s_tokens = set(" ".join(canonical_name_key(stu_v.get("name", "")).split()).split())
            if s_tokens and (q_tokens.issubset(s_tokens) or s_tokens.issubset(q_tokens)) and len(q_tokens & s_tokens) >= 2:
                return str(code_k), stu_v

    return None, None


def _extract_subject_total(entry) -> float | None:
    if isinstance(entry, dict):
        assessments = entry.get("assessments")
        if isinstance(assessments, dict) and assessments:
            vals = [float(a["score"]) for a in assessments.values() if isinstance(a, dict) and isinstance(a.get("score"), (int, float))]
            if vals:
                return round(sum(vals), 2)
        val = entry.get("score")
        return round(float(val), 2) if isinstance(val, (int, float)) else None
    if isinstance(entry, (int, float)):
        return round(float(entry), 2)
    return None


def recompute_student_average_from_subjects(stu_rec: dict):
    subjs = stu_rec.get("subjects") if isinstance(stu_rec.get("subjects"), dict) else {}
    scores: list[float] = []
    for _, s_val in subjs.items():
        tot = _extract_subject_total(s_val)
        if tot is not None:
            scores.append(tot)

    if scores:
        stu_rec["average"] = round(sum(scores) / len(scores), 2)
    else:
        stu_rec["average"] = None


def build_auto_roster_from_subjects(grade: str, stream: str | None, sec_code: str) -> dict[str, dict]:
    res_sec = ensure_result_section_initialized(grade, stream, sec_code)
    res_students = res_sec.get("students") if isinstance(res_sec.get("students"), dict) else {}
    auto_roster: dict[str, dict] = {}

    for code_k, stu_obj in res_students.items():
        if not isinstance(stu_obj, dict):
            continue
        subjs = stu_obj.get("subjects") if isinstance(stu_obj.get("subjects"), dict) else {}
        per_subj_totals: dict[str, float] = {}
        for s_code, s_entry in subjs.items():
            tot = _extract_subject_total(s_entry)
            if tot is not None:
                per_subj_totals[s_code] = tot

        subj_sum = round(sum(per_subj_totals.values()), 2) if per_subj_totals else None
        avg_val = round(subj_sum / len(per_subj_totals), 2) if per_subj_totals else None
        auto_roster[str(code_k)] = {
            "name": normalize_student_name(stu_obj.get("name", "")),
            "code": str(code_k),
            "subjects": per_subj_totals,
            "total": subj_sum,
            "average": avg_val,
        }

    db_put(f"{get_result_section_db_path(grade, stream, sec_code)}/auto_roster", auto_roster)
    return auto_roster


def compute_student_rank_in_section(students_map: dict, target_code: str) -> tuple[int | None, int]:
    """Computes standard competition rank (ties share rank) for a student in a closed section."""
    avgs: list[tuple[str, float]] = []
    for code_k, stu_v in students_map.items():
        if not isinstance(stu_v, dict):
            continue
        avg_v = stu_v.get("average")
        if avg_v is None:
            continue
        try:
            avgs.append((str(code_k), float(avg_v)))
        except (ValueError, TypeError):
            continue

    if not avgs:
        return None, 0

    avgs.sort(key=lambda x: x[1], reverse=True)
    total_ranked = len(avgs)
    current_rank = 1
    prev_score = None
    for idx, (c_k, sc) in enumerate(avgs):
        if prev_score is not None and sc < prev_score:
            current_rank = idx + 1
        prev_score = sc
        if c_k == str(target_code):
            return current_rank, total_ranked

    return None, total_ranked


def recompute_and_sync_top_lists():
    """
    Recomputes Top 1-10 lists cleanly separated by (Grade, Stream, Section):
    - Grade 9 & 10: stream='general'
    - Grade 11 & 12: stream='nat' and stream='soc' kept completely separate!
    - Top in All: combines all grades & streams.
    """
    meta = db_get("/school_results/meta") or {}
    all_closed = bool(meta.get("all_closed", False))
    grades_closed = meta.get("grades_closed") if isinstance(meta.get("grades_closed"), dict) else {}

    all_students_pool: list[dict] = []

    grade_stream_scopes = [
        ("9", "general", "9"),
        ("10", "general", "10"),
        ("11", "nat", "11 Nat "),
        ("11", "soc", "11 Soc "),
        ("12", "nat", "12 Nat "),
        ("12", "soc", "12 Soc "),
    ]

    for g, st_key, sec_prefix in grade_stream_scopes:
        sec_map = db_get(f"/school_results/sections/grade_{g}/{st_key}") or {}
        if not isinstance(sec_map, dict):
            continue

        grade_pool: list[dict] = []
        for sec_code, sec_obj in sec_map.items():
            if not isinstance(sec_obj, dict):
                continue
            sec_closed = bool(sec_obj.get("closed", False))
            stu_map = sec_obj.get("students") if isinstance(sec_obj.get("students"), dict) else {}

            sec_entries: list[dict] = []
            for _, stu_obj in stu_map.items():
                if not isinstance(stu_obj, dict):
                    continue
                avg_val = stu_obj.get("average")
                if avg_val is None:
                    continue
                try:
                    avg_num = float(avg_val)
                except (ValueError, TypeError):
                    continue

                subjs = stu_obj.get("subjects") if isinstance(stu_obj.get("subjects"), dict) else {}
                math_tot = _extract_subject_total(subjs.get("math"))
                eng_tot = _extract_subject_total(subjs.get("eng"))
                math_val = math_tot if math_tot is not None else "N/A"
                eng_val = eng_tot if eng_tot is not None else "N/A"

                row_item = {
                    "name": stu_obj.get("name", "Student"),
                    "section": f"{sec_prefix}{sec_code}",
                    "average": round(avg_num, 2),
                    "math": math_val,
                    "eng": eng_val,
                }
                sec_entries.append(row_item)
                grade_pool.append(row_item)
                all_students_pool.append(row_item)

            if sec_closed:
                top_sec = sorted(sec_entries, key=lambda x: x["average"], reverse=True)[:10]
                db_put(f"/school_results/top_lists/by_section/grade_{g}_{st_key}_{sec_code}", top_sec)

        gs_key = f"{g}_{st_key}"
        if bool(grades_closed.get(gs_key, False)):
            top_grade = sorted(grade_pool, key=lambda x: x["average"], reverse=True)[:10]
            db_put(f"/school_results/top_lists/by_grade/grade_{g}_{st_key}", top_grade)

    if all_closed:
        top_all = sorted(all_students_pool, key=lambda x: x["average"], reverse=True)[:10]
        db_put("/school_results/top_lists/all", top_all)


def build_question_count_keyboard(total_available: int) -> list[list[InlineKeyboardButton]]:
    keyboard: list[list[InlineKeyboardButton]] = []
    presets: list[int] = []

    if total_available >= 30:
        presets = [10, 15, 30]
    elif total_available >= 15:
        presets = [5, 10, 15]
    elif total_available >= 10:
        presets = [5, 10]
    elif total_available > 0:
        presets = [total_available]

    if presets:
        row = [InlineKeyboardButton(str(n), callback_data=f"qcount_{n}") for n in presets]
        keyboard.append(row)
        keyboard.append([InlineKeyboardButton("✍️ Custom", callback_data="qcount_custom")])

    keyboard.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data="back_to_units")])
    return keyboard


def format_top_ranking_text(title: str, entries) -> str:
    """Spacious, clean Top 1–10 ranking format with medals and clear spacing."""
    if not isinstance(entries, list) or not entries:
        return f"{title}\n\nNo ranking data available yet."

    sorted_entries = sorted(
        [e for e in entries if isinstance(e, dict)],
        key=lambda x: float(x.get("average", 0)),
        reverse=True,
    )[:10]

    medals = {1: "🥇", 2: "🥈", 3: "🥉"}
    lines = [title, "━━━━━━━━━━━━━━━━━━"]
    for rank, item in enumerate(sorted_entries, start=1):
        name = item.get("name", "Student")
        sec = item.get("section", "")
        sec_tag = f"  •  🏫 {sec}" if sec else ""
        avg = item.get("average", "N/A")
        math_score = item.get("math", "N/A")
        eng_score = item.get("eng", "N/A")
        prefix = medals.get(rank, f"{rank}.")
        lines.append(
            f"\n{prefix} {name}{sec_tag}\n"
            f"   📊 Avg: {avg}   |   📐 Maths: {math_score}   |   📖 Eng: {eng_score}"
        )
    return "\n".join(lines)


def build_review_text_from_record(record: dict) -> str:
    q_count = record.get("total", 0)
    correct_count = record.get("score", 0)
    percent = record.get("percentage", 0)
    subject_label = record.get("subject_label", "Subject")
    unit_label = record.get("unit_label", "Unit")
    date_str = record.get("date", "")
    feedback = TEXTS["good_job"] if percent >= 75 else TEXTS["keep_trying"]

    header = (
        f"📘 {subject_label} — {unit_label}\n"
        f"🗓 {date_str}\n\n"
        + TEXTS["quiz_finished"].format(correct_count, q_count, percent, feedback)
        + "\n"
        + TEXTS["review_title"]
    )

    items = record.get("review_items", [])
    if not isinstance(items, list) or not items:
        return header + "\nDetailed question review not saved for this entry."

    lines = [header]
    for item in items:
        if not isinstance(item, dict):
            continue
        q_txt = item.get("question", "")
        user_opt_txt = item.get("your_choice", "No answer")
        correct_opt_txt = item.get("correct_answer", "N/A")
        exp_txt = item.get("explanation", "")
        is_correct = bool(item.get("is_correct", False))

        if is_correct:
            lines.append(
                f"\n{TEXTS['correct_label']} {q_txt}\n"
                f"{TEXTS['your_choice']}: {user_opt_txt}"
                + (f"\n💡 {exp_txt}" if exp_txt else "")
            )
        else:
            lines.append(
                f"\n{TEXTS['wrong_label']} {q_txt}\n"
                f"{TEXTS['your_choice']}: {user_opt_txt}\n"
                f"{TEXTS['correct_answer']}: {correct_opt_txt}"
                + (f"\n💡 {exp_txt}" if exp_txt else "")
            )
    return "\n".join(lines)


# ==========================================
# 5. COMMANDS & MAIN MENU
# ==========================================
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    track_active_bot_user(update.effective_user)
    await delete_user_message(update)
    arg = (context.args[0].strip().lower() if context.args else "")
    if arg == "quiz":
        await open_grade_selection(update, context)
        return
    if arg == "result":
        await open_result_menu(update, context)
        return
    if arg == "mock":
        await open_mock_stream_menu(update, context)
        return
    if arg == "support":
        await open_support_menu(update, context)
        return
    if arg == "feedback":
        await prompt_feedback_input(update, context)
        return
    await show_main_menu(update, context)


async def cmd_quiz(update: Update, context: ContextTypes.DEFAULT_TYPE):
    track_active_bot_user(update.effective_user)
    await delete_user_message(update)
    await open_grade_selection(update, context)


async def cmd_support(update: Update, context: ContextTypes.DEFAULT_TYPE):
    track_active_bot_user(update.effective_user)
    await delete_user_message(update)
    await open_support_menu(update, context)


async def cmd_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    track_active_bot_user(update.effective_user)
    await delete_user_message(update)
    user = update.effective_user
    if not is_authorized_admin(user):
        if update.message:
            await update.message.reply_text(TEXTS["admin_unauthorized"])
        return
    await show_admin_dashboard(update, context)


async def show_main_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    clear_input_states(context)
    if update.effective_chat:
        await cleanup_prompt_message(context, update.effective_chat.id)

    user_name = update.effective_user.first_name if update.effective_user else "Student"
    keyboard = [
        [InlineKeyboardButton(TEXTS["btn_quiz"], callback_data="menu_quiz")],
        [InlineKeyboardButton("⏱️ Entrance Mock Exam", callback_data="menu_mock")],
        [InlineKeyboardButton(TEXTS["btn_result"], callback_data="menu_result")],
        [InlineKeyboardButton(TEXTS["btn_support"], callback_data="menu_support")],
        [InlineKeyboardButton(TEXTS["btn_about"], callback_data="menu_about")],
    ]
    if is_authorized_admin(update.effective_user):
        keyboard.append([InlineKeyboardButton("🛠 Admin Dashboard", callback_data="adm_home")])
    mock_sess = context.user_data.get("mock_session")
    if isinstance(mock_sess, dict) and mock_sess.get("active") and time.time() < float(mock_sess.get("end_ts", 0)):
        keyboard.insert(0, [InlineKeyboardButton("⏱️ Resume Active Mock Exam", callback_data="mock_resume")])
    if context.user_data.get("quiz_in_progress"):
        keyboard.insert(0, [InlineKeyboardButton(TEXTS["btn_resume"], callback_data="resume_quiz")])
        msg = f"{TEXTS['resume_quiz']}\n\n{TEXTS['welcome'].format(user_name)}"
    else:
        msg = TEXTS["welcome"].format(user_name)

    await edit_or_send(update, msg, InlineKeyboardMarkup(keyboard))


# ==========================================
# 6. QUIZ FLOW (DYNAMIC UNITS + NON-REPEATING RANDOM POOL)
# ==========================================
async def open_grade_selection(update: Update, context: ContextTypes.DEFAULT_TYPE):
    clear_input_states(context)
    if update.effective_chat:
        await cleanup_prompt_message(context, update.effective_chat.id)

    keyboard = [
        [
            InlineKeyboardButton("Grade 9", callback_data="grade_9"),
            InlineKeyboardButton("Grade 10", callback_data="grade_10"),
        ],
        [
            InlineKeyboardButton("Grade 11", callback_data="grade_11"),
            InlineKeyboardButton("Grade 12", callback_data="grade_12"),
        ],
        [InlineKeyboardButton(TEXTS["btn_back"], callback_data="main_menu")],
    ]
    await edit_or_send(update, TEXTS["select_grade"], InlineKeyboardMarkup(keyboard))


async def open_stream_selection(update: Update, context: ContextTypes.DEFAULT_TYPE, grade: str):
    context.user_data["selected_grade"] = grade
    keyboard = [
        [InlineKeyboardButton("🔬 Natural Science", callback_data="stream_nat")],
        [InlineKeyboardButton("📖 Social Science", callback_data="stream_soc")],
        [InlineKeyboardButton(TEXTS["btn_back"], callback_data="menu_quiz")],
    ]
    await edit_or_send(update, TEXTS["select_stream"], InlineKeyboardMarkup(keyboard))


async def open_subject_selection(update: Update, context: ContextTypes.DEFAULT_TYPE):
    grade = context.user_data.get("selected_grade")
    stream = context.user_data.get("selected_stream")

    if grade in ("9", "10"):
        subjects = GRADE_9_10_SUBJECTS
        back_cb = "menu_quiz"
    else:
        subjects = NATURAL_SUBJECTS if stream == "nat" else SOCIAL_SUBJECTS
        back_cb = f"grade_{grade}"

    keyboard = [[InlineKeyboardButton(subject_label_with_emoji(code), callback_data=f"sub_{code}")] for _, code in subjects]
    keyboard.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data=back_cb)])
    await edit_or_send(update, TEXTS["select_subject"], InlineKeyboardMarkup(keyboard))


async def open_unit_selection(update: Update, context: ContextTypes.DEFAULT_TYPE):
    grade = context.user_data.get("selected_grade")
    stream = context.user_data.get("selected_stream")
    sub_code = context.user_data.get("selected_sub")

    back_cb = f"stream_{stream}" if grade in ("11", "12") else "menu_quiz"
    units = fetch_subject_units(grade, stream, sub_code, released_only=True)

    keyboard: list[list[InlineKeyboardButton]] = []
    for u_key, u_obj in units:
        q_map = u_obj.get("questions") if isinstance(u_obj.get("questions"), dict) else {}
        if not q_map:
            continue
        u_title = u_obj.get("title") or u_key.replace("_", " ").title()
        keyboard.append([InlineKeyboardButton(f"📖 {u_title} ({len(q_map)} Qs)", callback_data=f"unit_{u_key}")])

    if not keyboard:
        keyboard.append([InlineKeyboardButton("⏳ No units released yet", callback_data="unit_empty")])

    keyboard.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data=back_cb)])
    await edit_or_send(update, TEXTS["select_unit"], InlineKeyboardMarkup(keyboard))


async def open_question_count_selection(update: Update, context: ContextTypes.DEFAULT_TYPE, unit_key: str):
    grade = context.user_data.get("selected_grade")
    stream = context.user_data.get("selected_stream")
    sub_code = context.user_data.get("selected_sub")

    subj_path = get_quiz_subject_db_path(grade, stream, sub_code)
    unit_obj = db_get(f"{subj_path}/units/{unit_key}") or {}
    if not isinstance(unit_obj, dict) or not bool(unit_obj.get("released", False)):
        keyboard = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="back_to_units")]]
        await edit_or_send(update, TEXTS["coming_soon"], InlineKeyboardMarkup(keyboard))
        return

    q_pairs = fetch_unit_questions_with_keys(grade, stream, sub_code, unit_key)
    if not q_pairs:
        keyboard = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="back_to_units")]]
        await edit_or_send(update, TEXTS["coming_soon"], InlineKeyboardMarkup(keyboard))
        return

    user = update.effective_user
    remaining_count = len(q_pairs)
    if user:
        prog_path = get_quiz_progress_db_path(user.id, grade, stream, sub_code, unit_key)
        prog_data = db_get(prog_path) or {}
        seen_keys = set(prog_data.get("seen_keys") or []) if isinstance(prog_data, dict) else set()
        unseen = [(qk, qv) for qk, qv in q_pairs if qk not in seen_keys]
        if unseen:
            remaining_count = len(unseen)

    context.user_data["selected_unit"] = unit_key
    context.user_data["selected_unit_title"] = unit_obj.get("title") or unit_key
    context.user_data["available_q_pairs"] = q_pairs
    context.user_data["available_total"] = remaining_count

    if remaining_count < len(q_pairs):
        msg = (
            f"📌 Total in unit: {len(q_pairs)} | Remaining unseen: {remaining_count}\n\n"
            "Please select the number of questions:"
        )
    else:
        msg = TEXTS["available_q"].format(remaining_count)

    keyboard = build_question_count_keyboard(remaining_count)
    await edit_or_send(update, msg, InlineKeyboardMarkup(keyboard))


async def start_quiz_session(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    requested_count: int,
    prefix_notice: str | None = None,
):
    grade = context.user_data.get("selected_grade")
    stream = context.user_data.get("selected_stream")
    sub_code = context.user_data.get("selected_sub")
    unit_key = context.user_data.get("selected_unit")

    all_pairs = context.user_data.get("available_q_pairs") or fetch_unit_questions_with_keys(grade, stream, sub_code, unit_key)
    user = update.effective_user

    seen_keys: list[str] = []
    prog_path = None
    if user and grade and sub_code and unit_key:
        prog_path = get_quiz_progress_db_path(user.id, grade, stream, sub_code, unit_key)
        prog_data = db_get(prog_path) or {}
        if isinstance(prog_data, dict) and isinstance(prog_data.get("seen_keys"), list):
            seen_keys = list(prog_data["seen_keys"])

    seen_set = set(seen_keys)
    unseen_pairs = [(qk, qv) for qk, qv in all_pairs if qk not in seen_set]
    if not unseen_pairs:
        seen_keys = []
        unseen_pairs = list(all_pairs)

    actual_count = min(requested_count, len(unseen_pairs))
    chosen_pairs = random.sample(unseen_pairs, actual_count) if actual_count > 0 else []

    if prog_path and chosen_pairs:
        updated_seen = seen_keys + [qk for qk, _ in chosen_pairs]
        if len(updated_seen) >= len(all_pairs):
            updated_seen = []
        db_put(prog_path, {"seen_keys": updated_seen, "updated_at": datetime.utcnow().isoformat()})

    context.user_data["active_questions"] = [qv for _, qv in chosen_pairs]
    context.user_data["quiz_index"] = 0
    context.user_data["answers"] = {}
    context.user_data["q_count"] = actual_count
    context.user_data["quiz_in_progress"] = True
    context.user_data.pop("waiting_for_custom_count", None)

    if update.effective_chat:
        await cleanup_prompt_message(context, update.effective_chat.id)

    await render_question(update, context, prefix_notice=prefix_notice)


async def render_question(update: Update, context: ContextTypes.DEFAULT_TYPE, prefix_notice: str | None = None):
    questions = context.user_data.get("active_questions", [])
    idx = context.user_data.get("quiz_index", 0)
    answers = context.user_data.get("answers", {})
    q_count = min(context.user_data.get("q_count", len(questions)), len(questions))

    if idx >= q_count:
        context.user_data.pop("quiz_in_progress", None)
        await render_summary(update, context)
        return

    q_data = questions[idx]
    q_text = q_data.get("question", "")
    options = q_data.get("options", [])

    body = ""
    if prefix_notice:
        body += f"{prefix_notice}\n\n"
    body += f"📍 Question {idx + 1} of {q_count}\n\n{q_text}\n\n"
    for opt in options:
        body += f"{opt}\n"

    keyboard: list[list[InlineKeyboardButton]] = []
    opt_row: list[InlineKeyboardButton] = []
    for opt_idx, opt in enumerate(options):
        letter = opt.split(")")[0].strip() if ")" in opt else str(opt_idx + 1)
        chosen_mark = "✅ " if answers.get(idx) == opt_idx else ""
        opt_row.append(InlineKeyboardButton(f"{chosen_mark}{letter}", callback_data=f"ans_{idx}_{opt_idx}"))
    keyboard.append(opt_row)

    nav_row: list[InlineKeyboardButton] = []
    if idx > 0:
        nav_row.append(InlineKeyboardButton("⬅️ Prev", callback_data=f"nav_{idx - 1}"))
    nav_row.append(InlineKeyboardButton(TEXTS["btn_main_menu"], callback_data="main_menu"))
    keyboard.append(nav_row)

    await edit_or_send(update, body, InlineKeyboardMarkup(keyboard))


async def render_summary(update: Update, context: ContextTypes.DEFAULT_TYPE):
    questions = context.user_data.get("active_questions", [])
    answers = context.user_data.get("answers", {})
    q_count = min(context.user_data.get("q_count", len(questions)), len(questions))

    correct_count = 0
    review_lines = [TEXTS["review_title"]]
    review_items = []

    for idx in range(q_count):
        q_data = questions[idx]
        q_txt = q_data.get("question", "")
        options = q_data.get("options", [])
        correct_idx = q_data.get("correct", 0)
        exp_txt = q_data.get("explanation", "")
        user_idx = answers.get(idx)

        correct_opt_txt = options[correct_idx] if 0 <= correct_idx < len(options) else "N/A"
        user_opt_txt = options[user_idx] if isinstance(user_idx, int) and 0 <= user_idx < len(options) else "No answer"
        is_correct = user_idx == correct_idx

        review_items.append({
            "question": q_txt,
            "your_choice": user_opt_txt,
            "correct_answer": correct_opt_txt,
            "explanation": exp_txt,
            "is_correct": is_correct,
        })

        if is_correct:
            correct_count += 1
            review_lines.append(
                f"\n{TEXTS['correct_label']} {q_txt}\n"
                f"{TEXTS['your_choice']}: {user_opt_txt}"
                + (f"\n💡 {exp_txt}" if exp_txt else "")
            )
        else:
            review_lines.append(
                f"\n{TEXTS['wrong_label']} {q_txt}\n"
                f"{TEXTS['your_choice']}: {user_opt_txt}\n"
                f"{TEXTS['correct_answer']}: {correct_opt_txt}"
                + (f"\n💡 {exp_txt}" if exp_txt else "")
            )

    percent = int((correct_count / q_count) * 100) if q_count > 0 else 0
    feedback = TEXTS["good_job"] if percent >= 75 else TEXTS["keep_trying"]
    header = TEXTS["quiz_finished"].format(correct_count, q_count, percent, feedback)

    user = update.effective_user
    if user and q_count > 0:
        sub_code = context.user_data.get("selected_sub", "math")
        unit_key = context.user_data.get("selected_unit", "unit_1")
        unit_title = context.user_data.get("selected_unit_title") or unit_key
        now_dt = datetime.utcnow()
        attempt_record = {
            "timestamp": now_dt.isoformat(),
            "date": now_dt.strftime("%Y-%m-%d %H:%M UTC"),
            "grade": context.user_data.get("selected_grade", ""),
            "stream": context.user_data.get("selected_stream", ""),
            "subject": sub_code,
            "subject_label": SUBJECT_NAME_MAP.get(sub_code, sub_code.upper()),
            "unit": unit_key,
            "unit_label": unit_title,
            "score": correct_count,
            "total": q_count,
            "percentage": percent,
            "review_items": review_items,
        }
        save_user_quiz_attempt(user.id, attempt_record)
        increment_user_quiz_stats(user, questions_count=q_count, completed_inc=1)
        log_user_activity(user, f"Finished {SUBJECT_NAME_MAP.get(sub_code, sub_code.upper())} ({unit_title}) Quiz: {correct_count}/{q_count}")

    full_text = f"{header}\n" + "\n".join(review_lines)
    keyboard = [
        [InlineKeyboardButton(TEXTS["btn_try_again"], callback_data="back_to_qcount")],
        [InlineKeyboardButton(TEXTS["btn_main_menu"], callback_data="main_menu")],
    ]
    await send_long_text(update, full_text, InlineKeyboardMarkup(keyboard))



# ==========================================
# 6B. TIMED ENTRANCE MOCK EXAMS (NO PAUSE + INTERVAL REMINDERS)
# ==========================================
MOCK_SUBJECTS = {
    "common": ["eng", "math", "apt"],
    "nat": ["phy", "chem", "bio"],
    "soc": ["geo", "hist", "econ"],
}
MOCK_SUBJECT_LABELS = {
    "eng": "🇬🇧 English",
    "math": "📐 Mathematics",
    "apt": "🧠 Scholastic Aptitude (SAT)",
    "phy": "⚛️ Physics",
    "chem": "🧪 Chemistry",
    "bio": "🧬 Biology",
    "geo": "🌍 Geography",
    "hist": "📜 History",
    "econ": "📈 Economics",
}


def format_duration_hms(seconds: int) -> str:
    seconds = max(0, int(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}h {m}m"
    if m > 0:
        return f"{m}m {s}s"
    return f"{s}s"


async def open_mock_stream_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    clear_input_states(context)
    kb = [
        [InlineKeyboardButton("📚 Common (English, Maths, Aptitude)", callback_data="mock_st_common")],
        [InlineKeyboardButton("🔬 Natural Science (Phy, Chem, Bio)", callback_data="mock_st_nat")],
        [InlineKeyboardButton("📖 Social Science (Geo, Hist, Econ)", callback_data="mock_st_soc")],
        [InlineKeyboardButton(TEXTS["btn_back"], callback_data="main_menu")],
    ]
    await edit_or_send(
        update,
        "⏱️ Entrance Mock Exam\n\nPractice past national entrance exams under real timed conditions (no pause once started).\n\nSelect Category / Stream:",
        InlineKeyboardMarkup(kb),
    )


async def open_mock_subject_menu(update: Update, context: ContextTypes.DEFAULT_TYPE, stream: str):
    subs = MOCK_SUBJECTS.get(stream, [])
    kb = [[InlineKeyboardButton(MOCK_SUBJECT_LABELS.get(sc, sc.upper()), callback_data=f"mock_sub_{stream}_{sc}")] for sc in subs]
    kb.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data="menu_mock")])
    await edit_or_send(update, "⏱️ Select Subject for Mock Exam:", InlineKeyboardMarkup(kb))


async def open_mock_exam_list(update: Update, context: ContextTypes.DEFAULT_TYPE, stream: str, sub_code: str):
    exams = db_get(f"/mock_exams/{stream}/{sub_code}") or {}
    kb: list[list[InlineKeyboardButton]] = []
    if isinstance(exams, dict):
        for ex_id, ex_obj in exams.items():
            if not isinstance(ex_obj, dict) or not ex_obj.get("released", True):
                continue
            qs = ex_obj.get("questions") or []
            q_len = len(qs) if isinstance(qs, list) else len(qs.keys()) if isinstance(qs, dict) else 0
            dur = int(ex_obj.get("duration_min", 60) or 60)
            title = str(ex_obj.get("title", ex_id))
            kb.append([InlineKeyboardButton(f"📝 {title} ({q_len} Qs | {dur} min)", callback_data=f"mock_pick_{stream}_{sub_code}_{ex_id}")])
    if not kb:
        kb.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"mock_st_{stream}")])
        await edit_or_send(
            update,
            f"⏱️ {MOCK_SUBJECT_LABELS.get(sub_code, sub_code.upper())}\n\nNo mock exams have been uploaded for this subject yet.",
            InlineKeyboardMarkup(kb),
        )
        return
    kb.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"mock_st_{stream}")])
    await edit_or_send(
        update,
        f"⏱️ {MOCK_SUBJECT_LABELS.get(sub_code, sub_code.upper())}\n\nSelect a Mock Exam:",
        InlineKeyboardMarkup(kb),
    )


async def _mock_timer_watcher(bot, chat_id: int, user, context_user_data: dict, session_id: str, end_ts: float, duration_min: int):
    interval_min = 15 if duration_min > 60 else 10
    notified_marks: set[int] = set()
    while True:
        sess = context_user_data.get("mock_session")
        if not isinstance(sess, dict) or not sess.get("active") or sess.get("session_id") != session_id:
            return
        rem_sec = end_ts - time.time()
        if rem_sec <= 0:
            try:
                await _finalize_mock_exam_from_bg(bot, chat_id, user, context_user_data, timed_out=True)
            except Exception as e:
                print(f"[Mock Timer Auto-Submit Error] {e}")
            return

        rem_min = int((rem_sec + 59) // 60)
        if rem_min == 5 and 5 not in notified_marks and duration_min > 5:
            notified_marks.add(5)
            try:
                await bot.send_message(chat_id=chat_id, text="⚠️ Mock Exam Reminder: 5 minutes remaining! Prepare to submit.")
            except Exception:
                pass
        elif rem_min < duration_min and rem_min > 5 and (rem_min % interval_min == 0) and rem_min not in notified_marks:
            notified_marks.add(rem_min)
            try:
                await bot.send_message(chat_id=chat_id, text=f"⏳ Mock Exam Timer: {rem_min} minutes remaining.")
            except Exception:
                pass

        await asyncio.sleep(20)


async def render_mock_question(update: Update, context: ContextTypes.DEFAULT_TYPE):
    sess = context.user_data.get("mock_session")
    if not isinstance(sess, dict) or not sess.get("active"):
        await show_main_menu(update, context)
        return
    if time.time() >= float(sess.get("end_ts", 0)):
        await _finalize_mock_exam(update, context, timed_out=True)
        return

    questions = sess.get("questions", [])
    idx = int(sess.get("idx", 0))
    if idx < 0 or idx >= len(questions):
        await _finalize_mock_exam(update, context, timed_out=False)
        return

    q_data = questions[idx]
    q_text = q_data.get("question", "")
    options = q_data.get("options", [])
    answers = sess.get("answers", {})
    rem_min = max(1, int((float(sess["end_ts"]) - time.time() + 59) // 60))

    body = f"⏱️ {sess.get('title', 'Mock Exam')}  |  ⏳ ~{rem_min} min left\n📍 Question {idx + 1} of {len(questions)}\n\n{q_text}\n\n"
    for opt in options:
        body += f"{opt}\n"

    keyboard: list[list[InlineKeyboardButton]] = []
    opt_row: list[InlineKeyboardButton] = []
    for opt_idx, opt in enumerate(options):
        letter = opt.split(")")[0].strip() if ")" in opt else str(opt_idx + 1)
        chosen_mark = "✅ " if answers.get(idx) == opt_idx else ""
        opt_row.append(InlineKeyboardButton(f"{chosen_mark}{letter}", callback_data=f"mock_ans_{idx}_{opt_idx}"))
    keyboard.append(opt_row)

    nav_row: list[InlineKeyboardButton] = []
    if idx > 0:
        nav_row.append(InlineKeyboardButton("⬅️ Prev", callback_data=f"mock_nav_{idx - 1}"))
    if idx + 1 < len(questions):
        nav_row.append(InlineKeyboardButton("Skip ➡️", callback_data=f"mock_nav_{idx + 1}"))
    nav_row.append(InlineKeyboardButton("✅ Submit Exam", callback_data="mock_submit_confirm"))
    keyboard.append(nav_row)

    await edit_or_send(update, body, InlineKeyboardMarkup(keyboard))


def _compute_mock_summary_text(sess: dict, user, timed_out: bool) -> tuple[str, list[dict]]:
    questions = sess.get("questions", [])
    answers = sess.get("answers", {})
    total = len(questions)
    correct_count = 0
    wrong_items: list[dict] = []

    for idx, q_data in enumerate(questions):
        options = q_data.get("options", [])
        c_idx = q_data.get("correct", 0)
        u_idx = answers.get(idx)
        c_txt = options[c_idx] if 0 <= c_idx < len(options) else "N/A"
        u_txt = options[u_idx] if isinstance(u_idx, int) and 0 <= u_idx < len(options) else "No answer"
        if u_idx == c_idx:
            correct_count += 1
        else:
            wrong_items.append({
                "num": idx + 1,
                "question": q_data.get("question", ""),
                "your_choice": u_txt,
                "correct_answer": c_txt,
                "explanation": q_data.get("explanation", ""),
            })

    pct = int((correct_count / total) * 100) if total > 0 else 0
    elapsed = int(min(float(sess.get("duration_min", 60)) * 60, max(1, time.time() - float(sess.get("start_ts", time.time())))))
    status_hdr = "⌛ Time's Up! Exam Auto-Submitted" if timed_out else "🏁 Mock Exam Submitted!"
    summary = (
        f"{status_hdr}\n\n"
        f"📘 Exam: {sess.get('title', 'Mock Exam')}\n"
        f"📊 Score: {correct_count} / {total} ({pct}%)\n"
        f"⏱️ Time Taken: {format_duration_hms(elapsed)}\n"
        f"❌ Missed / Unanswered: {len(wrong_items)}"
    )
    if user and total > 0:
        increment_user_quiz_stats(user, questions_count=len(answers), completed_inc=1)
        log_user_activity(user, f"Finished Mock Exam '{sess.get('title', '')}': {correct_count}/{total} ({pct}%)")
    return summary, wrong_items


async def _finalize_mock_exam_from_bg(bot, chat_id: int, user, context_user_data: dict, timed_out: bool = True):
    sess = context_user_data.get("mock_session")
    if not isinstance(sess, dict) or not sess.get("active"):
        return
    sess["active"] = False
    summary, wrong_items = _compute_mock_summary_text(sess, user, timed_out)
    context_user_data["last_mock_wrong"] = wrong_items
    kb = []
    if wrong_items:
        kb.append([InlineKeyboardButton(f"📖 Review Missed Questions ({len(wrong_items)})", callback_data="mock_review_0")])
    kb.append([InlineKeyboardButton(TEXTS["btn_main_menu"], callback_data="main_menu")])
    await bot.send_message(chat_id=chat_id, text=summary, reply_markup=InlineKeyboardMarkup(kb))


async def _finalize_mock_exam(update: Update, context: ContextTypes.DEFAULT_TYPE, timed_out: bool = False):
    sess = context.user_data.get("mock_session")
    if not isinstance(sess, dict) or not sess.get("active"):
        await show_main_menu(update, context)
        return
    sess["active"] = False
    summary, wrong_items = _compute_mock_summary_text(sess, update.effective_user, timed_out)
    context.user_data["last_mock_wrong"] = wrong_items
    kb = []
    if wrong_items:
        kb.append([InlineKeyboardButton(f"📖 Review Missed Questions ({len(wrong_items)})", callback_data="mock_review_0")])
    kb.append([InlineKeyboardButton(TEXTS["btn_main_menu"], callback_data="main_menu")])
    await edit_or_send(update, summary, InlineKeyboardMarkup(kb))


async def open_adm_mock_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not can_user_access_module(update.effective_user, "quiz"):
        await edit_or_send(update, "⛔ Access Denied.", InlineKeyboardMarkup([[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_home")]]))
        return
    clear_input_states(context)
    kb = [
        [InlineKeyboardButton("📚 Common (Eng, Math, Apt)", callback_data="adm_mk_st_common")],
        [InlineKeyboardButton("🔬 Natural Science (Phy, Chem, Bio)", callback_data="adm_mk_st_nat")],
        [InlineKeyboardButton("📖 Social Science (Geo, Hist, Econ)", callback_data="adm_mk_st_soc")],
        [InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_home")],
    ]
    await edit_or_send(update, "⏱️ Manage Entrance Mock Exams\n\nSelect Category / Stream:", InlineKeyboardMarkup(kb))


# ==========================================
# 7. RESULT FLOW (QUIZ HISTORY + CLEAR, STREAM-SEPARATED GRADE RESULT, RANK & EMOJIS)
# ==========================================
async def open_result_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    clear_input_states(context)
    if update.effective_chat:
        await cleanup_prompt_message(context, update.effective_chat.id)

    keyboard = [
        [InlineKeyboardButton(TEXTS["btn_quiz_history"], callback_data="res_history")],
        [InlineKeyboardButton(TEXTS["btn_grade_result"], callback_data="res_grade_menu")],
        [InlineKeyboardButton(TEXTS["btn_back"], callback_data="main_menu")],
    ]
    await edit_or_send(update, TEXTS["result_menu_prompt"], InlineKeyboardMarkup(keyboard))


async def open_quiz_history(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user:
        return

    attempts = fetch_user_quiz_attempts(user.id)
    context.user_data["cached_attempts"] = attempts

    if not attempts:
        keyboard = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="menu_result")]]
        await edit_or_send(update, TEXTS["no_quiz_history"], InlineKeyboardMarkup(keyboard))
        return

    total_quizzes = len(attempts)
    avg_pct = round(sum(int(rec.get("percentage", 0)) for _, rec in attempts) / total_quizzes, 1)
    best_pct = max(int(rec.get("percentage", 0)) for _, rec in attempts)

    lines = [
        "🕒 Quiz History",
        f"Total Quizzes: {total_quizzes}  |  Average: {avg_pct}%  |  Best: {best_pct}%",
        "\nTap an attempt below to view full review:",
    ]

    keyboard: list[list[InlineKeyboardButton]] = []
    for idx, (_, rec) in enumerate(attempts[:10]):
        subj = rec.get("subject_label", "Subject")
        score = rec.get("score", 0)
        total = rec.get("total", 0)
        pct = rec.get("percentage", 0)
        date_str = rec.get("date", "")
        btn_label = f"{subj}: {score}/{total} ({pct}%) • {date_str}"
        keyboard.append([InlineKeyboardButton(btn_label[:64], callback_data=f"hist_view_{idx}")])

    keyboard.append([InlineKeyboardButton("🗑 Clear History", callback_data="res_hist_clr")])
    keyboard.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data="menu_result")])
    await edit_or_send(update, "\n".join(lines), InlineKeyboardMarkup(keyboard))


async def open_history_detail(update: Update, context: ContextTypes.DEFAULT_TYPE, idx: int):
    attempts = context.user_data.get("cached_attempts")
    if not attempts and update.effective_user:
        attempts = fetch_user_quiz_attempts(update.effective_user.id)

    if not attempts or idx < 0 or idx >= len(attempts):
        await open_quiz_history(update, context)
        return

    _, rec = attempts[idx]
    review_text = build_review_text_from_record(rec)
    keyboard = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="res_history")]]
    await send_long_text(update, review_text, InlineKeyboardMarkup(keyboard))


async def open_grade_result_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    clear_input_states(context)
    if update.effective_chat:
        await cleanup_prompt_message(context, update.effective_chat.id)

    keyboard = [
        [InlineKeyboardButton(TEXTS["btn_top_in_all"], callback_data="res_top_all")],
        [
            InlineKeyboardButton("Grade 9", callback_data="res_grade_9"),
            InlineKeyboardButton("Grade 10", callback_data="res_grade_10"),
        ],
        [
            InlineKeyboardButton("Grade 11", callback_data="res_grade_11"),
            InlineKeyboardButton("Grade 12", callback_data="res_grade_12"),
        ],
        [InlineKeyboardButton(TEXTS["btn_back"], callback_data="menu_result")],
    ]
    await edit_or_send(update, TEXTS["grade_result_prompt"], InlineKeyboardMarkup(keyboard))


async def open_top_in_all(update: Update, context: ContextTypes.DEFAULT_TYPE):
    meta = db_get("/school_results/meta") or {}
    all_closed = bool(meta.get("all_closed", False))

    keyboard = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="res_grade_menu")]]
    if not all_closed:
        await edit_or_send(update, TEXTS["top_all_not_ready"], InlineKeyboardMarkup(keyboard))
        return

    top_all_list = db_get("/school_results/top_lists/all")
    text = format_top_ranking_text("🏆 Top 1–10 in All (School-Wide)", top_all_list)
    await edit_or_send(update, text, InlineKeyboardMarkup(keyboard))


async def open_res_stream_selection(update: Update, context: ContextTypes.DEFAULT_TYPE, grade: str):
    context.user_data["res_selected_grade"] = grade
    clear_input_states(context)
    if update.effective_chat:
        await cleanup_prompt_message(context, update.effective_chat.id)

    keyboard = [
        [InlineKeyboardButton("🔬 Natural Science", callback_data=f"res_st_{grade}_nat")],
        [InlineKeyboardButton("📖 Social Science", callback_data=f"res_st_{grade}_soc")],
        [InlineKeyboardButton(TEXTS["btn_back"], callback_data="res_grade_menu")],
    ]
    await edit_or_send(update, f"🏫 Grade {grade}\n\n{TEXTS['select_stream']}", InlineKeyboardMarkup(keyboard))


async def open_grade_sections_menu(update: Update, context: ContextTypes.DEFAULT_TYPE, grade: str, stream: str | None = None):
    st_key = get_stream_key(grade, stream)
    context.user_data["res_selected_grade"] = grade
    context.user_data["res_selected_stream"] = st_key

    clear_input_states(context)
    if update.effective_chat:
        await cleanup_prompt_message(context, update.effective_chat.id)

    sections_data = db_get(f"/school_results/sections/grade_{grade}/{st_key}") or {}
    reg_sections_data = db_get(f"/school_sections/grade_{grade}/{st_key}") or {}

    section_keys_set: set[str] = set()
    if isinstance(reg_sections_data, dict):
        for k in reg_sections_data.keys():
            section_keys_set.add(str(k).upper())
    if isinstance(sections_data, dict):
        for k in sections_data.keys():
            section_keys_set.add(str(k).upper())

    section_keys = sorted(section_keys_set)
    back_cb = f"res_grade_{grade}" if grade in ("11", "12") else "res_grade_menu"
    st_title = f" ({stream_display_label(grade, st_key)})" if grade in ("11", "12") else ""
    top_btn_label = f"🏆 Top in Grade {grade}{st_title}"

    keyboard: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton(top_btn_label, callback_data=f"res_top_grade_{grade}_{st_key}")]
    ]

    if section_keys:
        row: list[InlineKeyboardButton] = []
        for sec_code in section_keys:
            row.append(InlineKeyboardButton(f"Section {sec_code}", callback_data=f"res_sec_{grade}_{st_key}_{sec_code}"))
            if len(row) == 2:
                keyboard.append(row)
                row = []
        if row:
            keyboard.append(row)

    keyboard.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data=back_cb)])
    await edit_or_send(update, f"🏫 Grade {grade}{st_title} — Select a section or view Top in Grade:", InlineKeyboardMarkup(keyboard))


async def open_top_in_grade(update: Update, context: ContextTypes.DEFAULT_TYPE, grade: str, stream: str):
    st_key = get_stream_key(grade, stream)
    gs_key = f"{grade}_{st_key}"
    meta = db_get("/school_results/meta") or {}
    grades_closed = meta.get("grades_closed") or {}
    is_closed = bool(grades_closed.get(gs_key, False))

    st_title = f"Grade {grade} ({stream_display_label(grade, st_key)})" if grade in ("11", "12") else f"Grade {grade}"
    back_cb = f"res_st_{grade}_{st_key}" if grade in ("11", "12") else f"res_grade_{grade}"
    keyboard = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=back_cb)]]
    if not is_closed:
        await edit_or_send(update, TEXTS["top_grade_not_ready"].format(st_title), InlineKeyboardMarkup(keyboard))
        return

    top_grade_list = db_get(f"/school_results/top_lists/by_grade/grade_{grade}_{st_key}")
    text = format_top_ranking_text(f"🏆 Top 1–10 in {st_title}", top_grade_list)
    await edit_or_send(update, text, InlineKeyboardMarkup(keyboard))


async def open_section_options(update: Update, context: ContextTypes.DEFAULT_TYPE, grade: str, stream: str, sec_code: str):
    st_key = get_stream_key(grade, stream)
    context.user_data["res_selected_grade"] = grade
    context.user_data["res_selected_stream"] = st_key
    context.user_data["res_selected_section"] = sec_code
    clear_input_states(context)

    back_cb = f"res_st_{grade}_{st_key}" if grade in ("11", "12") else f"res_grade_{grade}"
    sec_data = get_result_section_data(grade, st_key, sec_code)
    if not isinstance(sec_data, dict) or not sec_data.get("released", False):
        keyboard = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=back_cb)]]
        await edit_or_send(update, TEXTS["section_not_released"].format(sec_code), InlineKeyboardMarkup(keyboard))
        return

    st_title = f" ({stream_display_label(grade, st_key)})" if grade in ("11", "12") else ""
    keyboard = [
        [InlineKeyboardButton(TEXTS["btn_top_in_class"].format(sec_code), callback_data=f"res_top_sec_{grade}_{st_key}_{sec_code}")],
        [
            InlineKeyboardButton(TEXTS["btn_each_subject"], callback_data=f"res_mode_each_{grade}_{st_key}_{sec_code}"),
            InlineKeyboardButton(TEXTS["btn_all_subjects"], callback_data=f"res_mode_all_{grade}_{st_key}_{sec_code}"),
        ],
        [InlineKeyboardButton(TEXTS["btn_back"], callback_data=back_cb)],
    ]
    await edit_or_send(update, f"📌 Grade {grade}{st_title} — Section {sec_code}", InlineKeyboardMarkup(keyboard))


async def open_top_in_section(update: Update, context: ContextTypes.DEFAULT_TYPE, grade: str, stream: str, sec_code: str):
    st_key = get_stream_key(grade, stream)
    sec_data = get_result_section_data(grade, st_key, sec_code) or {}
    is_closed = bool(sec_data.get("closed", False))

    keyboard = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"res_sec_{grade}_{st_key}_{sec_code}")]]
    if not is_closed:
        await edit_or_send(update, TEXTS["top_section_not_ready"].format(sec_code), InlineKeyboardMarkup(keyboard))
        return

    top_sec_list = db_get(f"/school_results/top_lists/by_section/grade_{grade}_{st_key}_{sec_code}")
    st_title = f" ({stream_display_label(grade, st_key)})" if grade in ("11", "12") else ""
    text = format_top_ranking_text(f"🏆 Top 1–10 in Grade {grade}{st_title} Section {sec_code}", top_sec_list)
    await edit_or_send(update, text, InlineKeyboardMarkup(keyboard))


async def open_subject_picker_for_code(update: Update, context: ContextTypes.DEFAULT_TYPE, grade: str, stream: str, sec_code: str):
    st_key = get_stream_key(grade, stream)
    sec_data = get_result_section_data(grade, st_key, sec_code) or {}
    subjects_map = sec_data.get("subjects") or {}
    subj_rel_map = sec_data.get("subject_released") if isinstance(sec_data.get("subject_released"), dict) else {}

    avail_codes = [
        k for k, v in subjects_map.items()
        if v and subj_rel_map.get(k, True) is not False
    ] if isinstance(subjects_map, dict) else []

    if not avail_codes:
        avail_codes = [
            code for _, code in get_subjects_for_grade_stream(grade, st_key)
            if subj_rel_map.get(code, True) is not False
        ]

    keyboard: list[list[InlineKeyboardButton]] = []
    for code in avail_codes:
        keyboard.append([InlineKeyboardButton(subject_label_with_emoji(code), callback_data=f"res_pick_sub_{grade}_{st_key}_{sec_code}_{code}")])

    keyboard.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"res_sec_{grade}_{st_key}_{sec_code}")])
    await edit_or_send(update, f"📘 Section {sec_code} — Select a subject:", InlineKeyboardMarkup(keyboard))


async def prompt_4digit_code_input(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    grade: str,
    stream: str,
    sec_code: str,
    mode: str,
    subject_code: str | None = None,
):
    clear_input_states(context)
    st_key = get_stream_key(grade, stream)
    context.user_data["waiting_for_student_code"] = {
        "grade": grade,
        "stream": st_key,
        "section": sec_code,
        "mode": mode,
        "subject": subject_code,
    }
    back_cb = f"res_mode_each_{grade}_{st_key}_{sec_code}" if mode == "each" else f"res_sec_{grade}_{st_key}_{sec_code}"
    keyboard = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=back_cb)]]
    await edit_or_send(update, TEXTS["enter_4digit_code"], InlineKeyboardMarkup(keyboard))


async def lookup_and_show_student_result(update: Update, context: ContextTypes.DEFAULT_TYPE, code_str: str):
    ctx_info = context.user_data.get("waiting_for_student_code") or {}
    grade = ctx_info.get("grade")
    stream = ctx_info.get("stream", "general")
    sec_code = ctx_info.get("section")
    mode = ctx_info.get("mode", "all")
    subject_code = ctx_info.get("subject")

    # Rate-limit check (5 failed attempts -> 120s cooldown)
    lock_until = float(context.user_data.get("code_lock_until", 0))
    now_ts = time.time()
    back_cb = f"res_sec_{grade}_{stream}_{sec_code}"
    keyboard = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=back_cb)]]

    if lock_until > now_ts:
        rem = int(lock_until - now_ts) + 1
        await edit_or_send(update, f"⏳ Too many incorrect attempts. Please wait {rem} seconds before trying again.", InlineKeyboardMarkup(keyboard))
        return

    sec_data = get_result_section_data(grade, stream, sec_code) or {}
    students_map = sec_data.get("students") or {}
    student = students_map.get(code_str) if isinstance(students_map, dict) else None

    if not isinstance(student, dict):
        fails = int(context.user_data.get("code_fail_count", 0)) + 1
        if fails >= 5:
            context.user_data["code_fail_count"] = 0
            context.user_data["code_lock_until"] = now_ts + 120
            await edit_or_send(update, "⏳ Too many incorrect code attempts. Please wait 2 minutes and try again.", InlineKeyboardMarkup(keyboard))
        else:
            context.user_data["code_fail_count"] = fails
            await edit_or_send(update, f"{TEXTS['code_not_found'].format(code_str)}\n(Attempt {fails}/5)", InlineKeyboardMarkup(keyboard))
        return

    context.user_data.pop("code_fail_count", None)
    context.user_data.pop("code_lock_until", None)
    context.user_data.pop("waiting_for_student_code", None)
    student_name = student.get("name", "Student")
    st_title = f" ({stream_display_label(grade, stream)})" if grade in ("11", "12") else ""

    if mode == "each" and subject_code:
        subj_label = subject_label_with_emoji(subject_code)
        subj_records = (student.get("subjects") or {}).get(subject_code)
        lines = [
            f"👤 {student_name}  (🔑 {code_str})",
            f"🏫 Grade {grade}{st_title}  •  Section {sec_code}",
            f"{subj_label}",
            "━━━━━━━━━━━━━━━━━━",
            "",
        ]
        if isinstance(subj_records, dict):
            assessments = subj_records.get("assessments")
            if isinstance(assessments, dict) and assessments:
                for idx, (a_key, a_obj) in enumerate(assessments.items(), start=1):
                    if isinstance(a_obj, dict):
                        lines.append(f"{idx}. {a_obj.get('exam', a_key)}:  {a_obj.get('score', 'N/A')}")
                tot_sc = _extract_subject_total(subj_records)
                if tot_sc is not None:
                    lines.append(f"\n🧮 Total:  {tot_sc}")
            else:
                exam_title = subj_records.get("exam", "Assessment")
                score_val = subj_records.get("score", "N/A")
                lines.append(f"• {exam_title}:  {score_val}")
        elif isinstance(subj_records, list) and subj_records:
            for idx, entry in enumerate(subj_records, start=1):
                if isinstance(entry, dict):
                    lines.append(f"{idx}. {entry.get('exam', f'Assessment {idx}')}:  {entry.get('score', 'N/A')}")
                else:
                    lines.append(f"{idx}. Score:  {entry}")
        elif subj_records is not None:
            lines.append(f"Score:  {subj_records}")
        else:
            lines.append("No exam entries recorded for this subject yet.")

        await edit_or_send(update, "\n".join(lines), InlineKeyboardMarkup(keyboard))
    else:
        all_subj_scores = student.get("subjects") if isinstance(student.get("subjects"), dict) else {}
        subj_totals: list[tuple[str, float]] = []
        for s_code, s_val in all_subj_scores.items():
            tot_val = _extract_subject_total(s_val)
            if tot_val is not None:
                subj_totals.append((subject_label_with_emoji(s_code), tot_val))

        grand_total = round(sum(v for _, v in subj_totals), 2) if subj_totals else None
        avg_val = round(grand_total / len(subj_totals), 2) if subj_totals else student.get("average", "N/A")

        is_closed = bool(sec_data.get("closed", False))
        rank_line = ""
        if is_closed:
            rank_num, total_ranked = compute_student_rank_in_section(students_map, code_str)
            if rank_num is not None:
                rank_line = f"\n🏅 Rank:  {rank_num} / {total_ranked}"

        lines = [
            f"👤 {student_name}  (🔑 {code_str})",
            f"🏫 Grade {grade}{st_title}  •  Section {sec_code}",
            "━━━━━━━━━━━━━━━━━━",
        ]
        if grand_total is not None:
            lines.append(f"\n🧮 Total Score:  {grand_total}")
        lines.append(f"📊 Overall Average:  {avg_val}{rank_line}")

        if subj_totals:
            lines.append("\n📚 Subject Results:")
            for s_label, tot_val in subj_totals:
                lines.append(f"\n{s_label}:  {tot_val}")

        await edit_or_send(update, "\n".join(lines), InlineKeyboardMarkup(keyboard))


# ==========================================
# 8. ABOUT US (FEEDBACK) & SUPPORT (WITH ADMIN REPLY)
# ==========================================
async def open_about_us(update: Update, context: ContextTypes.DEFAULT_TYPE):
    clear_input_states(context)
    if update.effective_chat:
        await cleanup_prompt_message(context, update.effective_chat.id)

    keyboard = [
        [InlineKeyboardButton(TEXTS["btn_feedback"], callback_data="about_feedback")],
        [InlineKeyboardButton(TEXTS["btn_back"], callback_data="main_menu")],
    ]
    await edit_or_send(update, TEXTS["about_text"], InlineKeyboardMarkup(keyboard))


async def prompt_feedback_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    clear_input_states(context)
    context.user_data["waiting_for_feedback"] = True
    keyboard = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="menu_about")]]
    await edit_or_send(update, TEXTS["feedback_prompt"], InlineKeyboardMarkup(keyboard))


async def open_support_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    clear_input_states(context)
    if update.effective_chat:
        await cleanup_prompt_message(context, update.effective_chat.id)

    keyboard = [
        [InlineKeyboardButton(TEXTS["btn_ask_support"], callback_data="support_ask")],
        [InlineKeyboardButton(TEXTS["btn_direct_contact"], url=f"https://t.me/{ADMIN_USERNAME}")],
        [InlineKeyboardButton(TEXTS["btn_back"], callback_data="main_menu")],
    ]
    await edit_or_send(update, TEXTS["support_text"], InlineKeyboardMarkup(keyboard))


async def prompt_support_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    clear_input_states(context)
    context.user_data["waiting_for_support"] = True
    keyboard = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="menu_support")]]
    await edit_or_send(update, TEXTS["support_prompt"], InlineKeyboardMarkup(keyboard))


async def forward_feedback_to_admin_chat(update: Update, context: ContextTypes.DEFAULT_TYPE, msg_text: str):
    user = update.effective_user
    username_str = f"@{user.username}" if (user and user.username) else (user.first_name if user else "Unknown")

    if ADMIN_CHAT_ID:
        outbound = (
            f"📝 New Feedback\n"
            f"User: {username_str}\n\n"
            f"{msg_text}"
        )
        try:
            await context.bot.send_message(chat_id=int(ADMIN_CHAT_ID), text=outbound)
            reply_msg = TEXTS["feedback_sent"]
        except Exception as e:
            print(f"[Feedback Send Error] {e}")
            reply_msg = TEXTS["admin_chat_missing"]
    else:
        reply_msg = TEXTS["admin_chat_missing"]

    keyboard = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="menu_about")]]
    await edit_or_send(update, reply_msg, InlineKeyboardMarkup(keyboard))


async def forward_support_to_admin_chat(update: Update, context: ContextTypes.DEFAULT_TYPE, msg_text: str):
    user = update.effective_user
    if not user:
        return

    full_name = user.full_name or user.first_name or "Student"
    username_str = f"@{user.username}" if user.username else "No username"

    if ADMIN_CHAT_ID:
        outbound = (
            f"🆘 Support Request\n"
            f"Name: {full_name}\n"
            f"Username: {username_str}\n\n"
            f"Message:\n{msg_text}\n\n"
            f"↩️ Reply directly to this message to answer the student."
        )
        try:
            sent_to_group = await context.bot.send_message(chat_id=int(ADMIN_CHAT_ID), text=outbound)
            db_put(
                f"/support_tickets/{sent_to_group.message_id}",
                {
                    "user_id": user.id,
                    "name": full_name,
                    "username": username_str,
                    "timestamp": datetime.utcnow().isoformat(),
                },
            )
            reply_msg = TEXTS["support_sent"]
        except Exception as e:
            print(f"[Support Send Error] {e}")
            reply_msg = TEXTS["admin_chat_missing"]
    else:
        reply_msg = TEXTS["admin_chat_missing"]

    keyboard = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="menu_support")]]
    await edit_or_send(update, reply_msg, InlineKeyboardMarkup(keyboard))


async def handle_admin_group_reply(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.message
    if not message or not message.reply_to_message or not ADMIN_CHAT_ID:
        return

    if str(message.chat_id) != str(ADMIN_CHAT_ID):
        return

    replied_msg_id = message.reply_to_message.message_id
    ticket = db_get(f"/support_tickets/{replied_msg_id}")
    if not isinstance(ticket, dict) or not ticket.get("user_id"):
        return

    target_user_id = int(ticket["user_id"])
    reply_body = message.text or message.caption or ""
    if not reply_body.strip():
        return

    student_notice = f"💬 Support Reply:\n\n{reply_body}"
    try:
        await context.bot.send_message(chat_id=target_user_id, text=student_notice)
        await message.reply_text("✅ Reply delivered to the student.")
    except Exception as e:
        print(f"[Support Reply Delivery Error] {e}")
        await message.reply_text("⚠️ Could not deliver reply to the student (they may have blocked the bot).")


# ==========================================
# 9. ADMIN DASHBOARD, RBAC MENUS, MANAGE QUIZ, BROADCAST & STATUS
# ==========================================
async def show_admin_dashboard(update: Update, context: ContextTypes.DEFAULT_TYPE):
    clear_input_states(context)
    if update.effective_chat:
        await cleanup_prompt_message(context, update.effective_chat.id)

    user = update.effective_user
    role = get_user_role(user)
    keyboard: list[list[InlineKeyboardButton]] = []

    row1: list[InlineKeyboardButton] = []
    if can_user_access_module(user, "result"):
        row1.append(InlineKeyboardButton(TEXTS["btn_adm_result"], callback_data="adm_result"))
    if can_user_access_module(user, "section"):
        row1.append(InlineKeyboardButton(TEXTS["btn_adm_section"], callback_data="adm_section"))
    if row1:
        keyboard.append(row1)

    row2: list[InlineKeyboardButton] = []
    if can_user_access_module(user, "code"):
        row2.append(InlineKeyboardButton(TEXTS["btn_adm_code"], callback_data="adm_code"))
    if can_user_access_module(user, "quiz"):
        row2.append(InlineKeyboardButton(TEXTS["btn_adm_quiz"], callback_data="adm_quiz"))
    if row2:
        keyboard.append(row2)

    if can_user_access_module(user, "quiz"):
        keyboard.append([InlineKeyboardButton("⏱️ Manage Mock Exams", callback_data="adm_mock")])

    if can_user_access_module(user, "admin"):
        keyboard.append([InlineKeyboardButton(TEXTS["btn_adm_admin"], callback_data="adm_admin")])

    row3: list[InlineKeyboardButton] = []
    if can_user_access_module(user, "status"):
        row3.append(InlineKeyboardButton(TEXTS["btn_adm_status"], callback_data="adm_status"))
    if can_user_access_module(user, "broadcast"):
        row3.append(InlineKeyboardButton(TEXTS["btn_adm_broadcast"], callback_data="adm_broadcast"))
    if row3:
        keyboard.append(row3)

    if can_user_access_module(user, "status"):
        keyboard.append([
            InlineKeyboardButton("📜 Activity Log", callback_data="adm_actlog"),
            InlineKeyboardButton("🏆 Top Active Users", callback_data="adm_topusers"),
        ])

    keyboard.append([InlineKeyboardButton(TEXTS["btn_main_menu"], callback_data="main_menu")])

    await edit_or_send(
        update,
        f"{TEXTS['admin_menu_title']}\nRole: {role.replace('_', ' ').title()}",
        InlineKeyboardMarkup(keyboard),
    )


async def open_manage_section_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not can_user_access_module(user, "section"):
        await edit_or_send(update, "⛔ Access Denied.", InlineKeyboardMarkup([[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_home")]]))
        return

    clear_input_states(context)
    if update.effective_chat:
        await cleanup_prompt_message(context, update.effective_chat.id)

    role = get_user_role(user)
    if role == "homeroom":
        rec = get_admin_record(user) or {}
        g = str(rec.get("grade", ""))
        st = get_stream_key(g, rec.get("stream"))
        sec = str(rec.get("section", "")).upper()
        keyboard = [
            [
                InlineKeyboardButton(TEXTS["btn_add_students"], callback_data=f"adm_stuadd_sec_{g}_{st}_{sec}"),
                InlineKeyboardButton(TEXTS["btn_edit_student"], callback_data=f"adm_stuedit_sec_{g}_{st}_{sec}"),
            ],
            [
                InlineKeyboardButton(TEXTS["btn_view_roster"], callback_data=f"adm_view_sec_{g}_{st}_{sec}"),
                InlineKeyboardButton(TEXTS["btn_delete_all_roster"], callback_data=f"adm_rdel_sec_{g}_{st}_{sec}"),
            ],
            [InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_home")],
        ]
        await edit_or_send(
            update,
            f"🏫 Manage Section — Grade {g} Section {sec}\n\nChoose an action:",
            InlineKeyboardMarkup(keyboard),
        )
        return

    keyboard = [
        [
            InlineKeyboardButton(TEXTS["btn_add_section"], callback_data="adm_sec_add"),
            InlineKeyboardButton(TEXTS["btn_add_students"], callback_data="adm_stu_add"),
        ],
        [
            InlineKeyboardButton(TEXTS["btn_edit_section"], callback_data="adm_sec_edit"),
            InlineKeyboardButton(TEXTS["btn_edit_student"], callback_data="adm_stu_edit"),
        ],
        [
            InlineKeyboardButton(TEXTS["btn_view_roster"], callback_data="adm_stu_view"),
            InlineKeyboardButton(TEXTS["btn_delete_all_roster"], callback_data="adm_roster_del_menu"),
        ],
        [InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_home")],
    ]
    await edit_or_send(update, TEXTS["adm_sec_title"], InlineKeyboardMarkup(keyboard))


async def open_manage_result_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not can_user_access_module(user, "result"):
        await edit_or_send(update, "⛔ Access Denied.", InlineKeyboardMarkup([[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_home")]]))
        return

    clear_input_states(context)
    if update.effective_chat:
        await cleanup_prompt_message(context, update.effective_chat.id)

    role = get_user_role(user)
    rec = get_admin_record(user) or {}

    if role == "homeroom":
        g = str(rec.get("grade", ""))
        st = get_stream_key(g, rec.get("stream"))
        sec = str(rec.get("section", "")).upper()
        keyboard = [
            [
                InlineKeyboardButton("📄 Upload Roster", callback_data=f"adm_resfile_{g}_{st}_{sec}"),
                InlineKeyboardButton("✏️ Edit Roster", callback_data=f"adm_resedit_sec_{g}_{st}_{sec}"),
            ],
            [
                InlineKeyboardButton("🔓 Release / 🔒 Close", callback_data=f"adm_resst_sec_{g}_{st}_{sec}"),
                InlineKeyboardButton("🗑 Delete Roster", callback_data=f"adm_resdel_rost_{g}_{st}_{sec}"),
            ],
            [InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_home")],
        ]
        await edit_or_send(
            update,
            f"📊 Manage Result (Homeroom) — Grade {g} Section {sec}\n\nChoose an action:",
            InlineKeyboardMarkup(keyboard),
        )
        return

    if role == "teacher":
        g = str(rec.get("grade", ""))
        st = get_stream_key(g, rec.get("stream"))
        sub = str(rec.get("subject", "")).lower()
        secs = [str(s).strip().upper() for s in (rec.get("sections") or []) if str(s).strip()]
        keyboard: list[list[InlineKeyboardButton]] = []
        for s_code in secs:
            keyboard.append([
                InlineKeyboardButton(f"➕ Sec {s_code}", callback_data=f"adm_ressub_{g}_{st}_{s_code}_{sub}"),
                InlineKeyboardButton(f"✏️ Edit Sec {s_code}", callback_data=f"adm_resed_titles_{g}_{st}_{s_code}_{sub}"),
                InlineKeyboardButton(f"🔓/🔒 {s_code}", callback_data=f"adm_restch_rel_{g}_{st}_{s_code}_{sub}"),
            ])
        keyboard.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_home")])
        await edit_or_send(
            update,
            f"📊 Manage Result — Grade {g} • {subject_label_with_emoji(sub)}\n\nSelect an action for your assigned section(s):",
            InlineKeyboardMarkup(keyboard),
        )
        return

    keyboard = [
        [
            InlineKeyboardButton(TEXTS["btn_add_result"], callback_data="adm_res_add"),
            InlineKeyboardButton(TEXTS["btn_edit_result"], callback_data="adm_res_edit"),
        ],
        [
            InlineKeyboardButton(TEXTS["btn_release_close"], callback_data="adm_res_status"),
            InlineKeyboardButton(TEXTS["btn_delete_all_results"], callback_data="adm_res_delall_menu"),
        ],
        [InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_home")],
    ]
    await edit_or_send(update, TEXTS["adm_res_title"], InlineKeyboardMarkup(keyboard))


async def open_manage_code_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not can_user_access_module(user, "code"):
        await edit_or_send(update, "⛔ Access Denied.", InlineKeyboardMarkup([[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_home")]]))
        return

    clear_input_states(context)
    if update.effective_chat:
        await cleanup_prompt_message(context, update.effective_chat.id)

    role = get_user_role(user)
    if role == "homeroom":
        rec = get_admin_record(user) or {}
        g = str(rec.get("grade", ""))
        st = get_stream_key(g, rec.get("stream"))
        sec = str(rec.get("section", "")).upper()
        keyboard = [
            [InlineKeyboardButton("🔍 Find Code (In My Section)", callback_data="adm_cd_find")],
            [InlineKeyboardButton(f"📋 View Section {sec} Codes", callback_data=f"adm_cdv_sec_{g}_{st}_{sec}")],
            [InlineKeyboardButton("🔄 Regenerate Student Code", callback_data="adm_cd_regen")],
            [InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_home")],
        ]
        await edit_or_send(update, f"🔢 Manage Code — Grade {g} Section {sec}\n\nChoose an action:", InlineKeyboardMarkup(keyboard))
        return

    keyboard = [
        [InlineKeyboardButton("🔍 Find Code (Name / Code)", callback_data="adm_cd_find")],
        [InlineKeyboardButton("📋 View Section Codes", callback_data="adm_cd_viewsec")],
        [InlineKeyboardButton("🔄 Regenerate Student Code", callback_data="adm_cd_regen")],
        [InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_home")],
    ]
    await edit_or_send(update, "🔢 Manage Code\n\nChoose an action:", InlineKeyboardMarkup(keyboard))


async def open_manage_admin_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    clear_input_states(context)
    if update.effective_chat:
        await cleanup_prompt_message(context, update.effective_chat.id)

    keyboard = [
        [InlineKeyboardButton("➕ Add Admin", callback_data="adm_ad_add")],
        [InlineKeyboardButton("📋 View Admins", callback_data="adm_ad_list")],
        [InlineKeyboardButton("➖ Remove Admin", callback_data="adm_ad_remove")],
        [InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_home")],
    ]
    await edit_or_send(
        update,
        "👥 Manage Admin\n\nRoles: Super Admin • Director • Subject Teacher • Homeroom • Broadcaster",
        InlineKeyboardMarkup(keyboard),
    )


async def open_broadcast_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not can_user_access_module(update.effective_user, "broadcast"):
        await edit_or_send(update, "⛔ Access Denied.", InlineKeyboardMarkup([[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_home")]]))
        return
    clear_input_states(context)
    ch_count = len(get_all_broadcast_channels())
    kb = [
        [InlineKeyboardButton("📢 Send New Broadcast", callback_data="adm_bc_new")],
        [InlineKeyboardButton("📋 Sent Broadcasts (Edit / Delete)", callback_data="adm_bc_list")],
        [InlineKeyboardButton(f"📡 Manage Channels / Groups ({ch_count})", callback_data="adm_bc_channels")],
        [InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_home")],
    ]
    await edit_or_send(
        update,
        "📢 Broadcast Center\n\nYou can send Text, Photo, File/Document, or Video to bot users and linked Channels/Groups (with Start Quiz / See Result buttons), and edit or delete sent broadcasts.",
        InlineKeyboardMarkup(kb),
    )


async def show_adm_quiz_subject_units(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    grade: str,
    stream: str,
    sub_code: str,
):
    clear_input_states(context)
    units = fetch_subject_units(grade, stream, sub_code, released_only=False)
    s_name = subject_label_with_emoji(sub_code)
    st_label = f" ({stream_display_label(grade, stream)})" if grade in ("11", "12") and sub_code not in ("math", "eng") else ""
    back_cb = "adm_home" if get_user_role(update.effective_user) == "teacher" else (f"adm_qz_st_{grade}_{stream}" if grade in ("11", "12") else f"adm_qz_g_{grade}")

    keyboard: list[list[InlineKeyboardButton]] = []
    for u_key, u_obj in units:
        u_title = u_obj.get("title") or u_key
        q_cnt = len(u_obj.get("questions") or {}) if isinstance(u_obj.get("questions"), dict) else 0
        icon = "🔓" if bool(u_obj.get("released", False)) else "🔒"
        keyboard.append([
            InlineKeyboardButton(
                f"{icon} {u_title} ({q_cnt} Qs)"[:64],
                callback_data=f"adm_qz_unit_{grade}_{stream}_{sub_code}_{u_key}",
            )
        ])

    keyboard.append([InlineKeyboardButton("➕ Add Unit", callback_data=f"adm_qz_addunit_{grade}_{stream}_{sub_code}")])
    if units:
        keyboard.append([InlineKeyboardButton("🗑 Delete All Units & Questions", callback_data=f"adm_qz_delall_{grade}_{stream}_{sub_code}")])
    keyboard.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data=back_cb)])

    await edit_or_send(
        update,
        f"📚 Manage Quiz — Grade {grade}{st_label} • {s_name}\n\nSelect a unit or add a new unit:",
        InlineKeyboardMarkup(keyboard),
    )


async def show_adm_quiz_unit_menu(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    grade: str,
    stream: str,
    sub_code: str,
    unit_key: str,
):
    clear_input_states(context)
    subj_path = get_quiz_subject_db_path(grade, stream, sub_code)
    unit_obj = db_get(f"{subj_path}/units/{unit_key}")
    if not isinstance(unit_obj, dict):
        await show_adm_quiz_subject_units(update, context, grade, stream, sub_code)
        return

    u_title = unit_obj.get("title") or unit_key
    is_rel = bool(unit_obj.get("released", False))
    q_cnt = len(unit_obj.get("questions") or {}) if isinstance(unit_obj.get("questions"), dict) else 0
    s_name = subject_label_with_emoji(sub_code)

    keyboard = [
        [InlineKeyboardButton("➕ Add Questions", callback_data=f"adm_qz_addq_{grade}_{stream}_{sub_code}_{unit_key}")],
        [InlineKeyboardButton(f"📋 View / Edit Questions ({q_cnt})", callback_data=f"adm_qz_qlist_{grade}_{stream}_{sub_code}_{unit_key}_0")],
        [InlineKeyboardButton("🔒 Hide Unit" if is_rel else "🔓 Release Unit", callback_data=f"adm_qz_rel_{grade}_{stream}_{sub_code}_{unit_key}")],
        [InlineKeyboardButton("✏️ Edit Unit Title", callback_data=f"adm_qz_edunit_{grade}_{stream}_{sub_code}_{unit_key}")],
        [InlineKeyboardButton("🗑 Clear Unit Questions", callback_data=f"adm_qz_clrq_{grade}_{stream}_{sub_code}_{unit_key}")],
        [InlineKeyboardButton("🗑 Delete Unit", callback_data=f"adm_qz_delunit_{grade}_{stream}_{sub_code}_{unit_key}")],
        [InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_qz_sub_{grade}_{stream}_{sub_code}")],
    ]
    await edit_or_send(
        update,
        f"{s_name} — {u_title}\n"
        f"Status: {'🔓 Released' if is_rel else '🔒 Hidden'}\n"
        f"Questions: {q_cnt}",
        InlineKeyboardMarkup(keyboard),
    )


async def show_adm_quiz_question_list(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    grade: str,
    stream: str,
    sub_code: str,
    unit_key: str,
    page: int = 0,
):
    q_pairs = fetch_unit_questions_with_keys(grade, stream, sub_code, unit_key)
    if not q_pairs:
        kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_qz_unit_{grade}_{stream}_{sub_code}_{unit_key}")]]
        await edit_or_send(update, "📭 No questions in this unit yet.", InlineKeyboardMarkup(kb))
        return

    per_page = 10
    total_pages = max(1, (len(q_pairs) + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    start = page * per_page
    slice_pairs = q_pairs[start : start + per_page]

    kb: list[list[InlineKeyboardButton]] = []
    for idx_in_unit, (q_key, q_obj) in enumerate(slice_pairs, start=start + 1):
        q_txt = str(q_obj.get("question", "")).replace("\n", " ").strip()
        label = f"{idx_in_unit}. {q_txt}"
        kb.append([InlineKeyboardButton(label[:60], callback_data=f"adm_qz_qpick_{grade}_{stream}_{sub_code}_{unit_key}_{q_key}")])

    nav_row: list[InlineKeyboardButton] = []
    if page > 0:
        nav_row.append(InlineKeyboardButton("⬅️ Prev", callback_data=f"adm_qz_qlist_{grade}_{stream}_{sub_code}_{unit_key}_{page - 1}"))
    if page + 1 < total_pages:
        nav_row.append(InlineKeyboardButton("Next ➡️", callback_data=f"adm_qz_qlist_{grade}_{stream}_{sub_code}_{unit_key}_{page + 1}"))
    if nav_row:
        kb.append(nav_row)

    kb.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_qz_unit_{grade}_{stream}_{sub_code}_{unit_key}")])
    await edit_or_send(
        update,
        f"📋 Questions (Total: {len(q_pairs)} | Page {page + 1}/{total_pages})\nTap a question to view, edit, or delete:",
        InlineKeyboardMarkup(kb),
    )


async def show_adm_quiz_question_detail(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    grade: str,
    stream: str,
    sub_code: str,
    unit_key: str,
    q_key: str,
):
    subj_path = get_quiz_subject_db_path(grade, stream, sub_code)
    q_obj = db_get(f"{subj_path}/units/{unit_key}/questions/{q_key}")
    if not isinstance(q_obj, dict):
        await show_adm_quiz_question_list(update, context, grade, stream, sub_code, unit_key, 0)
        return

    q_txt = q_obj.get("question", "")
    options = q_obj.get("options") or []
    corr_idx = q_obj.get("correct", 0)
    exp_txt = q_obj.get("explanation", "") or "None"
    corr_str = options[corr_idx] if isinstance(corr_idx, int) and 0 <= corr_idx < len(options) else "N/A"

    lines = [f"❓ {q_txt}\n"]
    for opt in options:
        lines.append(opt)
    lines.append(f"\n✅ Correct: {corr_str}")
    lines.append(f"💡 Explanation: {exp_txt}")

    kb = [
        [
            InlineKeyboardButton("✏️ Edit Question", callback_data=f"adm_qz_qed_{grade}_{stream}_{sub_code}_{unit_key}_{q_key}_text"),
            InlineKeyboardButton("✏️ Edit Options", callback_data=f"adm_qz_qed_{grade}_{stream}_{sub_code}_{unit_key}_{q_key}_opts"),
        ],
        [
            InlineKeyboardButton("✏️ Edit Answer", callback_data=f"adm_qz_qed_{grade}_{stream}_{sub_code}_{unit_key}_{q_key}_ans"),
            InlineKeyboardButton("✏️ Edit Explanation", callback_data=f"adm_qz_qed_{grade}_{stream}_{sub_code}_{unit_key}_{q_key}_exp"),
        ],
        [InlineKeyboardButton("🗑 Delete Question", callback_data=f"adm_qz_qdel_{grade}_{stream}_{sub_code}_{unit_key}_{q_key}")],
        [InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_qz_qlist_{grade}_{stream}_{sub_code}_{unit_key}_0")],
    ]
    await send_long_text(update, "\n".join(lines), InlineKeyboardMarkup(kb))


def _iter_all_registered_students(filter_grade: str | None = None, filter_stream: str | None = None, filter_sec: str | None = None) -> list[dict]:
    items: list[dict] = []
    root = db_get("/school_sections")
    if not isinstance(root, dict):
        return items

    for g_key, g_val in root.items():
        if not isinstance(g_val, dict):
            continue
        grade = str(g_key).replace("grade_", "")
        if filter_grade and grade != str(filter_grade):
            continue
        for st_key, st_val in g_val.items():
            if not isinstance(st_val, dict):
                continue
            stream = str(st_key)
            if filter_stream and stream != filter_stream:
                continue
            for sec_key, sec_val in st_val.items():
                if not isinstance(sec_val, dict):
                    continue
                sec_code = str(sec_key).upper()
                if filter_sec and sec_code != filter_sec.upper():
                    continue
                students = sec_val.get("students")
                if not isinstance(students, dict):
                    continue
                for code_k, stu_v in students.items():
                    if isinstance(stu_v, dict):
                        items.append({
                            "grade": grade,
                            "stream": stream,
                            "section": sec_code,
                            "code": str(code_k),
                            "name": normalize_student_name(stu_v.get("name", "")),
                            "sex": normalize_sex(stu_v.get("sex")),
                        })
    return items


def _regenerate_student_code_record(grade: str, stream: str, sec_code: str, old_code: str) -> tuple[bool, str]:
    sec_path = get_section_db_path(grade, stream, sec_code)
    stu_obj = db_get(f"{sec_path}/students/{old_code}")
    if not isinstance(stu_obj, dict):
        return False, ""

    used = collect_all_used_codes()
    new_code = generate_unique_4digit_code(used)

    updated_stu = dict(stu_obj)
    updated_stu["code"] = new_code
    updated_stu["regenerated_at"] = datetime.utcnow().isoformat()

    db_put(f"{sec_path}/students/{new_code}", updated_stu)
    db_delete(f"{sec_path}/students/{old_code}")

    res_stu_path = f"{get_result_section_db_path(grade, stream, sec_code)}/students"
    res_stu_obj = db_get(f"{res_stu_path}/{old_code}")
    if isinstance(res_stu_obj, dict):
        moved_res = dict(res_stu_obj)
        moved_res["code"] = new_code
        db_put(f"{res_stu_path}/{new_code}", moved_res)
        db_delete(f"{res_stu_path}/{old_code}")

    return True, new_code


def build_adm_grade_keyboard(prefix: str, back_cb: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("Grade 9", callback_data=f"{prefix}_9"),
            InlineKeyboardButton("Grade 10", callback_data=f"{prefix}_10"),
        ],
        [
            InlineKeyboardButton("Grade 11", callback_data=f"{prefix}_11"),
            InlineKeyboardButton("Grade 12", callback_data=f"{prefix}_12"),
        ],
        [InlineKeyboardButton(TEXTS["btn_back"], callback_data=back_cb)],
    ])


def build_adm_stream_keyboard(prefix: str, grade: str, back_cb: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔬 Natural Science", callback_data=f"{prefix}_{grade}_nat")],
        [InlineKeyboardButton("📖 Social Science", callback_data=f"{prefix}_{grade}_soc")],
        [InlineKeyboardButton(TEXTS["btn_back"], callback_data=back_cb)],
    ])


def stream_display_label(grade: str, stream: str | None) -> str:
    if grade in ("11", "12"):
        return "Natural Science" if stream == "nat" else "Social Science"
    return "General"


def get_subjects_for_grade_stream(grade: str, stream: str | None) -> list[tuple[str, str]]:
    if grade in ("9", "10"):
        return GRADE_9_10_SUBJECTS
    return NATURAL_SUBJECTS if stream == "nat" else SOCIAL_SUBJECTS


async def show_adm_section_picker(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    action_prefix: str,
    grade: str,
    stream: str | None,
    back_cb: str,
    prompt_title: str,
):
    path = get_section_db_path(grade, stream)
    sections_data = db_get(path) or {}
    sec_keys = sorted(sections_data.keys()) if isinstance(sections_data, dict) else []

    if not sec_keys:
        keyboard = [
            [InlineKeyboardButton(TEXTS["btn_add_section"], callback_data="adm_sec_add")],
            [InlineKeyboardButton(TEXTS["btn_back"], callback_data=back_cb)],
        ]
        await edit_or_send(
            update,
            f"⚠️ No sections registered yet for Grade {grade} ({stream_display_label(grade, stream)}).\n\nPlease add a section first.",
            InlineKeyboardMarkup(keyboard),
        )
        return

    st_tag = get_stream_key(grade, stream)
    keyboard: list[list[InlineKeyboardButton]] = []
    row: list[InlineKeyboardButton] = []
    for sec_code in sec_keys:
        sec_obj = sections_data.get(sec_code) if isinstance(sections_data.get(sec_code), dict) else {}
        stu_count = len(sec_obj.get("students") or {}) if isinstance(sec_obj.get("students"), dict) else 0
        btn_txt = f"Section {sec_code.upper()} ({stu_count})"
        row.append(InlineKeyboardButton(btn_txt, callback_data=f"{action_prefix}_{grade}_{st_tag}_{sec_code.upper()}"))
        if len(row) == 2:
            keyboard.append(row)
            row = []
    if row:
        keyboard.append(row)

    keyboard.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data=back_cb)])
    await edit_or_send(update, prompt_title, InlineKeyboardMarkup(keyboard))


async def register_students_into_section(
    grade: str,
    stream: str | None,
    section_code: str,
    parsed_students: list[dict],
) -> tuple[list[dict], list[dict]]:
    sec_path = get_section_db_path(grade, stream, section_code)
    sec_obj = db_get(sec_path) or {}
    existing_students = sec_obj.get("students") if isinstance(sec_obj.get("students"), dict) else {}

    existing_by_name: dict[str, str] = {}
    for code_key, stu_val in existing_students.items():
        if isinstance(stu_val, dict):
            existing_by_name[normalize_student_name(stu_val.get("name", ""))] = str(code_key)

    used_codes = collect_all_used_codes()
    newly_added: list[dict] = []
    skipped_existing: list[dict] = []
    updates_map: dict[str, dict] = {}

    for item in parsed_students:
        norm_name = normalize_student_name(item.get("name", ""))
        sex_val = normalize_sex(item.get("sex"))
        if not norm_name:
            continue

        if norm_name in existing_by_name:
            skipped_existing.append({"name": norm_name, "code": existing_by_name[norm_name]})
            continue

        new_code = generate_unique_4digit_code(used_codes)
        existing_by_name[norm_name] = new_code
        record = {
            "name": norm_name,
            "sex": sex_val,
            "code": new_code,
            "created_at": datetime.utcnow().isoformat(),
        }
        updates_map[new_code] = record
        newly_added.append(record)

    if updates_map:
        db_patch(f"{sec_path}/students", updates_map)

    return newly_added, skipped_existing


def format_roster_lines(grade: str, stream: str | None, section_code: str, students_list: list[dict], title_prefix: str) -> str:
    st_label = f" ({stream_display_label(grade, stream)})" if grade in ("11", "12") else ""
    header = f"{title_prefix}\n🏫 Grade {grade}{st_label} — Section {section_code.upper()}\nTotal: {len(students_list)}\n"
    if not students_list:
        return header + "\nNo students registered yet."

    sorted_list = sorted(students_list, key=lambda x: normalize_student_name(x.get("name", "")))
    lines = [header]
    for idx, stu in enumerate(sorted_list, start=1):
        name = normalize_student_name(stu.get("name", ""))
        sex = normalize_sex(stu.get("sex"))
        code = stu.get("code", "----")
        sex_tag = f" [{sex}]" if sex else ""
        lines.append(f"{idx}. {name}{sex_tag} — 🔑 {code}")
    return "\n".join(lines)


def ensure_result_section_initialized(grade: str, stream: str | None, sec_code: str) -> dict:
    st_key = get_stream_key(grade, stream)
    res_path = get_result_section_db_path(grade, st_key, sec_code)
    res_sec = db_get(res_path)
    if not isinstance(res_sec, dict):
        res_sec = {
            "grade": grade,
            "stream": st_key,
            "section": sec_code.upper(),
            "released": False,
            "closed": False,
            "students": {},
            "subjects": {},
        }
        db_put(res_path, res_sec)

    sec_roster = db_get(get_section_db_path(grade, st_key, sec_code)) or {}
    roster_students = sec_roster.get("students") if isinstance(sec_roster.get("students"), dict) else {}
    res_students = res_sec.get("students") if isinstance(res_sec.get("students"), dict) else {}

    student_updates: dict[str, dict] = {}
    for code_k, stu_v in roster_students.items():
        if not isinstance(stu_v, dict):
            continue
        code_str = str(code_k)
        existing_res_stu = res_students.get(code_str) if isinstance(res_students.get(code_str), dict) else {}
        merged_stu = dict(existing_res_stu)
        merged_stu["name"] = normalize_student_name(stu_v.get("name", ""))
        merged_stu["code"] = code_str
        student_updates[code_str] = merged_stu

    if student_updates:
        db_patch(f"{res_path}/students", student_updates)
        res_students.update(student_updates)

    res_sec["students"] = res_students
    return res_sec


def apply_roster_file_to_section(
    grade: str,
    stream: str | None,
    sec_code: str,
    parsed_roster: dict[str, dict],
) -> str:
    st_key = get_stream_key(grade, stream)
    sec_roster = db_get(get_section_db_path(grade, st_key, sec_code)) or {}
    registered_students = sec_roster.get("students") if isinstance(sec_roster.get("students"), dict) else {}
    if not registered_students:
        return f"⚠️ No students are registered in Grade {grade} Section {sec_code} yet. Register students in Manage Section first."

    auto_roster = build_auto_roster_from_subjects(grade, st_key, sec_code)
    res_sec = ensure_result_section_initialized(grade, st_key, sec_code)
    res_students = res_sec.get("students") if isinstance(res_sec.get("students"), dict) else {}
    res_subjects = res_sec.get("subjects") if isinstance(res_sec.get("subjects"), dict) else {}

    matched_codes: set[str] = set()
    unregistered_in_file: list[str] = []
    discrepancy_notes: list[str] = []
    matched_count = 0

    for file_name_raw, data_obj in parsed_roster.items():
        matched_code, _ = match_student_in_section(file_name_raw, registered_students)
        if not matched_code:
            unregistered_in_file.append(file_name_raw)
            continue

        matched_count += 1
        matched_codes.add(matched_code)
        stu_record = dict(res_students.get(matched_code) if isinstance(res_students.get(matched_code), dict) else {})
        stu_name_clean = normalize_student_name(registered_students[matched_code].get("name", file_name_raw))
        stu_record["name"] = stu_name_clean
        stu_record["code"] = matched_code

        auto_entry = auto_roster.get(matched_code) if isinstance(auto_roster.get(matched_code), dict) else {}
        auto_subjs = auto_entry.get("subjects") if isinstance(auto_entry.get("subjects"), dict) else {}

        existing_subjs = dict(stu_record.get("subjects") if isinstance(stu_record.get("subjects"), dict) else {})
        for s_code, s_score in (data_obj.get("subjects") or {}).items():
            if s_code in auto_subjs and abs(float(auto_subjs[s_code]) - float(s_score)) > 0.05:
                s_lbl = SUBJECT_NAME_MAP.get(s_code, s_code.upper())
                discrepancy_notes.append(
                    f"{stu_name_clean} [{matched_code}] — {s_lbl}: Roster={s_score} vs Auto={auto_subjs[s_code]}"
                )
            prev_sub = existing_subjs.get(s_code)
            if isinstance(prev_sub, dict) and isinstance(prev_sub.get("assessments"), dict):
                prev_sub["score"] = s_score
                existing_subjs[s_code] = prev_sub
            else:
                existing_subjs[s_code] = {"score": s_score, "exam": "Roster"}
            res_subjects[s_code] = True

        stu_record["subjects"] = existing_subjs
        if data_obj.get("average") is not None:
            stu_record["average"] = round(float(data_obj["average"]), 2)
        else:
            recompute_student_average_from_subjects(stu_record)

        res_students[matched_code] = stu_record

    missing_from_file: list[str] = []
    for code_k, stu_v in registered_students.items():
        if str(code_k) not in matched_codes and isinstance(stu_v, dict):
            missing_from_file.append(f"{stu_v.get('name')} ({code_k})")

    res_path = get_result_section_db_path(grade, st_key, sec_code)
    has_issue = bool(unregistered_in_file or missing_from_file or discrepancy_notes)
    db_patch(res_path, {
        "students": res_students,
        "subjects": res_subjects,
        "roster_sync_status": "verify_needed" if has_issue else "matched",
    })

    lines = [
        f"✅ Roster Processed — Grade {grade} Section {sec_code}",
        f"• Matched & Updated: {matched_count} student(s)",
    ]
    if discrepancy_notes:
        lines.append(f"\n⚠️ Discrepancies Found vs Auto Roster ({len(discrepancy_notes)}):")
        for d_item in discrepancy_notes[:15]:
            lines.append(f"  - {d_item}")
    if unregistered_in_file:
        lines.append(f"\n⚠️ Not Registered in Section {sec_code} ({len(unregistered_in_file)}):")
        for nm in unregistered_in_file[:20]:
            lines.append(f"  - {nm}")
    if missing_from_file:
        lines.append(f"\n⏳ Registered in Section {sec_code} but Missing Score in File ({len(missing_from_file)}):")
        for item in missing_from_file[:20]:
            lines.append(f"  - {item}")
    if has_issue:
        lines.append("\n🔍 Please verify the highlighted items above.")

    return "\n".join(lines)


def _slugify_exam_key(title: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "_", (title or "").strip().lower()).strip("_")
    return slug or "exam"


def apply_parsed_subject_file_with_titles(
    grade: str,
    stream: str | None,
    sec_code: str,
    sub_code: str,
    parsed_payload: dict,
    ordered_titles: list[str],
) -> str:
    st_key = get_stream_key(grade, stream)
    sec_roster = db_get(get_section_db_path(grade, st_key, sec_code)) or {}
    registered_students = sec_roster.get("students") if isinstance(sec_roster.get("students"), dict) else {}
    if not registered_students:
        return f"⚠️ No students are registered in Grade {grade} Section {sec_code} yet."

    res_sec = ensure_result_section_initialized(grade, st_key, sec_code)
    res_students = res_sec.get("students") if isinstance(res_sec.get("students"), dict) else {}

    columns_meta = parsed_payload.get("columns") or []
    student_rows = parsed_payload.get("student_rows") or []

    col_to_title: dict[int, str] = {}
    for idx, c_meta in enumerate(columns_meta):
        c_idx = c_meta["col_idx"]
        if idx < len(ordered_titles) and ordered_titles[idx].strip():
            col_to_title[c_idx] = ordered_titles[idx].strip()
        else:
            col_to_title[c_idx] = c_meta["header_label"]

    res_path = get_result_section_db_path(grade, st_key, sec_code)
    existing_sub_meta = db_get(f"{res_path}/subject_exams/{sub_code}")
    exam_catalog: dict[str, dict] = dict(existing_sub_meta) if isinstance(existing_sub_meta, dict) else {}
    for _, t_label in col_to_title.items():
        t_key = _slugify_exam_key(t_label)
        exam_catalog[t_key] = {"title": t_label}
    db_patch(f"{res_path}/subject_exams/{sub_code}", exam_catalog)
    db_patch(f"{res_path}/subjects", {sub_code: True})

    matched_codes: set[str] = set()
    unregistered_names: list[str] = []
    matched_count = 0

    for s_row in student_rows:
        raw_nm = s_row["name"]
        marks_map = s_row["marks"]
        matched_code, _ = match_student_in_section(raw_nm, registered_students)
        if not matched_code:
            unregistered_names.append(raw_nm)
            continue

        matched_count += 1
        matched_codes.add(matched_code)
        stu_rec = dict(res_students.get(matched_code) if isinstance(res_students.get(matched_code), dict) else {})
        stu_rec["name"] = normalize_student_name(registered_students[matched_code].get("name", raw_nm))
        stu_rec["code"] = matched_code

        subjs = dict(stu_rec.get("subjects") if isinstance(stu_rec.get("subjects"), dict) else {})
        cur_sub = dict(subjs.get(sub_code)) if isinstance(subjs.get(sub_code), dict) else {}
        assessments = dict(cur_sub.get("assessments")) if isinstance(cur_sub.get("assessments"), dict) else {}

        for c_idx, sc_val in marks_map.items():
            t_label = col_to_title.get(c_idx, f"Exam {c_idx}")
            t_key = _slugify_exam_key(t_label)
            assessments[t_key] = {"exam": t_label, "score": sc_val}

        cur_sub["assessments"] = assessments
        ordered_vals = [float(a["score"]) for a in assessments.values() if isinstance(a, dict) and isinstance(a.get("score"), (int, float))]
        if ordered_vals:
            cur_sub["score"] = round(sum(ordered_vals), 2)
            cur_sub["exam"] = ", ".join(t_label for t_label in col_to_title.values())

        subjs[sub_code] = cur_sub
        stu_rec["subjects"] = subjs
        recompute_student_average_from_subjects(stu_rec)
        res_students[matched_code] = stu_rec

    missing_students: list[str] = []
    for code_k, stu_v in registered_students.items():
        if str(code_k) not in matched_codes and isinstance(stu_v, dict):
            missing_students.append(f"{stu_v.get('name')} ({code_k})")

    db_patch(f"{res_path}/students", res_students)
    build_auto_roster_from_subjects(grade, st_key, sec_code)

    s_label = subject_label_with_emoji(sub_code)
    titles_summary = ", ".join(t_label for t_label in col_to_title.values())
    lines = [
        f"✅ {s_label} Scores Saved — Grade {grade} Section {sec_code}",
        f"• Titles: {titles_summary}",
        f"• Matched & Updated: {matched_count} student(s)",
    ]
    if unregistered_names:
        lines.append(f"\n⚠️ Not Registered in Section {sec_code} ({len(unregistered_names)}):")
        for nm in unregistered_names[:20]:
            lines.append(f"  - {nm}")
    if missing_students:
        lines.append(f"\n⏳ Registered in Section {sec_code} but Missing in File ({len(missing_students)}):")
        for item in missing_students[:20]:
            lines.append(f"  - {item}")

    return "\n".join(lines)


def _format_columns_prompt(parsed_payload: dict, sub_code: str) -> str:
    s_label = subject_label_with_emoji(sub_code)
    cols = parsed_payload.get("columns") or []
    lines = [
        f"📊 Detected {len(cols)} mark column(s) in {s_label} file:\n",
    ]
    for c in cols:
        samples_str = ", ".join(str(x) for x in c.get("sample_values", []))
        lines.append(f"{c['order']}. Column [{c['header_label']}] — e.g. {samples_str}")
    lines.append(
        "\n✍️ Required: Enter the exam titles IN ORDER (separated by commas or new lines).\n"
        "Example: Test 1, Mid Exam, Final"
    )
    return "\n".join(lines)


# ==========================================
# 10. CALLBACK ROUTER
# ==========================================
async def handle_callbacks(update: Update, context: ContextTypes.DEFAULT_TYPE):
    track_active_bot_user(update.effective_user)
    query = update.callback_query
    if not query:
        return
    data = query.data

    # --- Main Menu & Quiz Controls ---
    if data == "main_menu":
        if context.user_data.get("quiz_in_progress"):
            keyboard = [
                [InlineKeyboardButton(TEXTS["btn_minimize"], callback_data="quiz_min")],
                [InlineKeyboardButton(TEXTS["btn_cancel"], callback_data="quiz_cancel")],
            ]
            await edit_or_send(update, TEXTS["quit_confirm"], InlineKeyboardMarkup(keyboard))
            return
        await show_main_menu(update, context)

    elif data == "quiz_min":
        await show_main_menu(update, context)

    elif data == "quiz_cancel":
        context.user_data.pop("quiz_in_progress", None)
        context.user_data.pop("answers", None)
        context.user_data.pop("quiz_index", None)
        await show_main_menu(update, context)

    elif data == "resume_quiz":
        await render_question(update, context)

    # --- Quiz Flow ---
    elif data == "menu_quiz":
        await open_grade_selection(update, context)

    elif data.startswith("grade_"):
        grade = data.split("_")[1]
        context.user_data["selected_grade"] = grade
        if grade in ("11", "12"):
            await open_stream_selection(update, context, grade)
        else:
            context.user_data.pop("selected_stream", None)
            await open_subject_selection(update, context)

    elif data.startswith("stream_"):
        stream = data.split("_")[1]
        context.user_data["selected_stream"] = stream
        await open_subject_selection(update, context)

    elif data.startswith("sub_"):
        sub_code = data.split("_", 1)[1]
        context.user_data["selected_sub"] = sub_code
        await open_unit_selection(update, context)

    elif data == "back_to_units":
        clear_input_states(context)
        if update.effective_chat:
            await cleanup_prompt_message(context, update.effective_chat.id)
        await open_unit_selection(update, context)

    elif data == "back_to_qcount":
        unit_key = context.user_data.get("selected_unit")
        if not unit_key:
            await open_unit_selection(update, context)
            return
        await open_question_count_selection(update, context, unit_key)

    elif data == "unit_empty":
        keyboard = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="back_to_units")]]
        await edit_or_send(update, TEXTS["coming_soon"], InlineKeyboardMarkup(keyboard))

    elif data.startswith("unit_"):
        unit_key = data.split("_", 1)[1]
        await open_question_count_selection(update, context, unit_key)

    elif data == "qcount_custom":
        clear_input_states(context)
        context.user_data["waiting_for_custom_count"] = True
        total_available = context.user_data.get("available_total", 0)
        keyboard = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="back_to_qcount")]]
        await edit_or_send(update, TEXTS["custom_prompt"].format(total_available), InlineKeyboardMarkup(keyboard))

    elif data.startswith("qcount_"):
        count_val = int(data.split("_")[1])
        await start_quiz_session(update, context, count_val)

    elif data.startswith("ans_"):
        parts = data.split("_")
        q_idx = int(parts[1])
        ans_idx = int(parts[2])
        answers = context.user_data.get("answers", {})
        answers[q_idx] = ans_idx
        context.user_data["answers"] = answers
        context.user_data["quiz_index"] = q_idx + 1
        await render_question(update, context)

    elif data.startswith("nav_"):
        target_idx = int(data.split("_")[1])
        context.user_data["quiz_index"] = target_idx
        await render_question(update, context)

    # --- Entrance Mock Exam Flow ---
    elif data == "menu_mock":
        await open_mock_stream_menu(update, context)

    elif data == "mock_resume":
        await render_mock_question(update, context)

    elif data.startswith("mock_st_"):
        stream = data.split("_", 2)[2]
        await open_mock_subject_menu(update, context, stream)

    elif data.startswith("mock_sub_"):
        parts = data.split("_")
        stream, sub_code = parts[2], parts[3]
        await open_mock_exam_list(update, context, stream, sub_code)

    elif data.startswith("mock_pick_"):
        parts = data.split("_", 4)
        stream, sub_code, ex_id = parts[2], parts[3], parts[4]
        ex_obj = db_get(f"/mock_exams/{stream}/{sub_code}/{ex_id}") or {}
        qs = ex_obj.get("questions") or []
        q_len = len(qs) if isinstance(qs, list) else len(qs.keys()) if isinstance(qs, dict) else 0
        dur = int(ex_obj.get("duration_min", 60) or 60)
        title = str(ex_obj.get("title", ex_id))
        kb = [
            [InlineKeyboardButton("🚀 Start Mock Exam Now", callback_data=f"mock_go_{stream}_{sub_code}_{ex_id}")],
            [InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"mock_sub_{stream}_{sub_code}")],
        ]
        await edit_or_send(
            update,
            f"⏱️ {title}\n"
            f"Subject: {MOCK_SUBJECT_LABELS.get(sub_code, sub_code.upper())}\n"
            f"Questions: {q_len}\n"
            f"Time Limit: {dur} minutes\n\n"
            f"⚠️ Note: Once you start, the timer runs continuously (No Pause). You can submit early or it will auto-submit when time expires.",
            InlineKeyboardMarkup(kb),
        )

    elif data.startswith("mock_go_"):
        parts = data.split("_", 4)
        stream, sub_code, ex_id = parts[2], parts[3], parts[4]
        ex_obj = db_get(f"/mock_exams/{stream}/{sub_code}/{ex_id}") or {}
        raw_qs = ex_obj.get("questions") or []
        if isinstance(raw_qs, dict):
            qs = [v for _, v in sorted(raw_qs.items()) if isinstance(v, dict)]
        else:
            qs = [v for v in raw_qs if isinstance(v, dict)]
        if not qs:
            await query.answer("⚠️ This exam has no questions.", show_alert=True)
            return
        dur = int(ex_obj.get("duration_min", 60) or 60)
        title = str(ex_obj.get("title", ex_id))
        now_ts = time.time()
        end_ts = now_ts + (dur * 60)
        sess_id = f"mk_{int(now_ts)}"
        context.user_data["mock_session"] = {
            "active": True,
            "session_id": sess_id,
            "stream": stream,
            "subject": sub_code,
            "exam_id": ex_id,
            "title": title,
            "questions": qs,
            "answers": {},
            "idx": 0,
            "duration_min": dur,
            "start_ts": now_ts,
            "end_ts": end_ts,
        }
        log_user_activity(update.effective_user, f"Started Mock Exam '{title}' ({len(qs)} Qs, {dur} min)")
        if update.effective_chat:
            asyncio.create_task(
                _mock_timer_watcher(context.bot, update.effective_chat.id, update.effective_user, context.user_data, sess_id, end_ts, dur)
            )
        await render_mock_question(update, context)

    elif data.startswith("mock_ans_"):
        parts = data.split("_")
        q_idx, opt_idx = int(parts[2]), int(parts[3])
        sess = context.user_data.get("mock_session")
        if not isinstance(sess, dict) or not sess.get("active"):
            await show_main_menu(update, context)
            return
        if time.time() >= float(sess.get("end_ts", 0)):
            await _finalize_mock_exam(update, context, timed_out=True)
            return
        sess["answers"][q_idx] = opt_idx
        if q_idx + 1 < len(sess.get("questions", [])):
            sess["idx"] = q_idx + 1
            await render_mock_question(update, context)
        else:
            await _finalize_mock_exam(update, context, timed_out=False)

    elif data.startswith("mock_nav_"):
        target_idx = int(data.split("_")[2])
        sess = context.user_data.get("mock_session")
        if isinstance(sess, dict) and sess.get("active"):
            sess["idx"] = target_idx
            await render_mock_question(update, context)

    elif data == "mock_submit_confirm":
        sess = context.user_data.get("mock_session") or {}
        answered = len(sess.get("answers", {}))
        total = len(sess.get("questions", []))
        kb = [
            [InlineKeyboardButton("✅ Yes, Submit Exam Now", callback_data="mock_submit_yes")],
            [InlineKeyboardButton("⬅️ Return to Exam", callback_data="mock_resume")],
        ]
        await edit_or_send(
            update,
            f"⚠️ Confirm Submission\n\nYou have answered {answered} of {total} questions. Submit your mock exam now?",
            InlineKeyboardMarkup(kb),
        )

    elif data == "mock_submit_yes":
        await _finalize_mock_exam(update, context, timed_out=False)

    elif data.startswith("mock_review_"):
        page = int(data.split("_")[2])
        wrong_items = context.user_data.get("last_mock_wrong") or []
        if not wrong_items:
            await show_main_menu(update, context)
            return
        per_page = 5
        chunk = wrong_items[page * per_page : (page + 1) * per_page]
        lines = [f"📖 Missed Questions ({page * per_page + 1}-{page * per_page + len(chunk)} of {len(wrong_items)})\n"]
        for it in chunk:
            lines.append(
                f"Q{it['num']}. {it['question']}\n"
                f"❌ Yours: {it['your_choice']}\n"
                f"✅ Correct: {it['correct_answer']}"
                + (f"\n💡 {it['explanation']}" if it.get("explanation") else "")
                + "\n"
            )
        kb = []
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton("⬅️ Prev", callback_data=f"mock_review_{page - 1}"))
        if (page + 1) * per_page < len(wrong_items):
            nav.append(InlineKeyboardButton("Next ➡️", callback_data=f"mock_review_{page + 1}"))
        if nav:
            kb.append(nav)
        kb.append([InlineKeyboardButton(TEXTS["btn_main_menu"], callback_data="main_menu")])
        await send_long_text(update, "\n".join(lines), InlineKeyboardMarkup(kb))

    # --- Result Flow (with Stream Separation & Clear Quiz History) ---
    elif data == "menu_result":
        await open_result_menu(update, context)

    elif data == "res_history":
        await open_quiz_history(update, context)

    elif data == "res_hist_clr":
        kb = [
            [InlineKeyboardButton("⚠️ Yes, Clear My Quiz History", callback_data="res_hist_clryes")],
            [InlineKeyboardButton(TEXTS["btn_back"], callback_data="res_history")],
        ]
        await edit_or_send(update, "⚠️ Are you sure you want to delete all your saved quiz history?", InlineKeyboardMarkup(kb))

    elif data == "res_hist_clryes":
        if update.effective_user:
            db_delete(f"/user_results/{update.effective_user.id}/attempts")
            context.user_data.pop("cached_attempts", None)
        kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="menu_result")]]
        await edit_or_send(update, "✅ Your quiz history has been cleared.", InlineKeyboardMarkup(kb))

    elif data.startswith("hist_view_"):
        idx = int(data.split("_")[2])
        await open_history_detail(update, context, idx)

    elif data == "res_grade_menu":
        await open_grade_result_menu(update, context)

    elif data == "res_top_all":
        await open_top_in_all(update, context)

    elif data.startswith("res_grade_"):
        grade = data.split("_")[2]
        if grade in ("11", "12"):
            await open_res_stream_selection(update, context, grade)
        else:
            await open_grade_sections_menu(update, context, grade, stream="general")

    elif data.startswith("res_st_"):
        parts = data.split("_")
        grade, stream = parts[2], parts[3]
        await open_grade_sections_menu(update, context, grade, stream=stream)

    elif data.startswith("res_top_grade_"):
        parts = data.split("_")
        grade = parts[3]
        stream = parts[4] if len(parts) > 4 else "general"
        await open_top_in_grade(update, context, grade, stream)

    elif data.startswith("res_sec_"):
        parts = data.split("_")
        grade, stream, sec_code = parts[2], parts[3], parts[4]
        await open_section_options(update, context, grade, stream, sec_code)

    elif data.startswith("res_top_sec_"):
        parts = data.split("_")
        grade, stream, sec_code = parts[3], parts[4], parts[5]
        await open_top_in_section(update, context, grade, stream, sec_code)

    elif data.startswith("res_mode_each_"):
        parts = data.split("_")
        grade, stream, sec_code = parts[3], parts[4], parts[5]
        await open_subject_picker_for_code(update, context, grade, stream, sec_code)

    elif data.startswith("res_mode_all_"):
        parts = data.split("_")
        grade, stream, sec_code = parts[3], parts[4], parts[5]
        await prompt_4digit_code_input(update, context, grade, stream, sec_code, mode="all")

    elif data.startswith("res_pick_sub_"):
        parts = data.split("_")
        grade, stream, sec_code, sub_code = parts[3], parts[4], parts[5], parts[6]
        await prompt_4digit_code_input(update, context, grade, stream, sec_code, mode="each", subject_code=sub_code)

    # --- About Us & Feedback ---
    elif data == "menu_about":
        await open_about_us(update, context)

    elif data == "about_feedback":
        await prompt_feedback_input(update, context)

    # --- Support ---
    elif data == "menu_support":
        await open_support_menu(update, context)

    elif data == "support_ask":
        await prompt_support_input(update, context)

    # ==========================================
    # ADMIN DASHBOARD & STRICT RBAC ROUTES
    # ==========================================
    elif data.startswith("adm_"):
        if not is_authorized_admin(update.effective_user):
            await query.answer(TEXTS["admin_unauthorized"], show_alert=True)
            return

        if data == "adm_home":
            await show_admin_dashboard(update, context)

        # --- MANAGE QUIZ ---
        elif data == "adm_quiz":
            if not can_user_access_module(update.effective_user, "quiz"):
                await query.answer("⛔ Access Denied.", show_alert=True)
                return
            clear_input_states(context)
            role = get_user_role(update.effective_user)
            if role == "teacher":
                rec = get_admin_record(update.effective_user) or {}
                g = str(rec.get("grade", ""))
                st = get_stream_key(g, rec.get("stream"))
                sub = str(rec.get("subject", "")).lower()
                await show_adm_quiz_subject_units(update, context, g, st, sub)
                return
            await edit_or_send(
                update,
                "📚 Manage Quiz\n\nSelect Grade:",
                build_adm_grade_keyboard("adm_qz_g", "adm_home"),
            )

        elif data.startswith("adm_qz_g_"):
            if not can_user_access_module(update.effective_user, "quiz"):
                await query.answer("⛔ Access Denied.", show_alert=True)
                return
            grade = data.split("_")[3]
            if grade in ("11", "12"):
                await edit_or_send(
                    update,
                    f"📚 Manage Quiz (Grade {grade})\n\nSelect Stream:",
                    build_adm_stream_keyboard("adm_qz_st", grade, "adm_quiz"),
                )
            else:
                subjects = get_subjects_for_grade_stream(grade, "general")
                kb = [
                    [InlineKeyboardButton(subject_label_with_emoji(s_code), callback_data=f"adm_qz_sub_{grade}_general_{s_code}")]
                    for _, s_code in subjects
                    if can_user_manage_quiz(update.effective_user, grade, "general", s_code)
                ]
                if not kb:
                    await query.answer("⛔ No quiz subjects assigned to you for this grade.", show_alert=True)
                    return
                kb.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_quiz")])
                await edit_or_send(update, f"📚 Manage Quiz — Grade {grade}\n\nSelect Subject:", InlineKeyboardMarkup(kb))

        elif data.startswith("adm_qz_st_"):
            if not can_user_access_module(update.effective_user, "quiz"):
                await query.answer("⛔ Access Denied.", show_alert=True)
                return
            parts = data.split("_")
            grade, stream = parts[3], parts[4]
            subjects = get_subjects_for_grade_stream(grade, stream)
            kb = [
                [InlineKeyboardButton(subject_label_with_emoji(s_code), callback_data=f"adm_qz_sub_{grade}_{stream}_{s_code}")]
                for _, s_code in subjects
                if can_user_manage_quiz(update.effective_user, grade, stream, s_code)
            ]
            if not kb:
                await query.answer("⛔ No quiz subjects assigned to you for this stream.", show_alert=True)
                return
            kb.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_qz_g_{grade}")])
            await edit_or_send(
                update,
                f"📚 Manage Quiz — Grade {grade} ({stream_display_label(grade, stream)})\n\nSelect Subject:",
                InlineKeyboardMarkup(kb),
            )

        elif data.startswith("adm_qz_sub_"):
            parts = data.split("_")
            grade, stream, sub_code = parts[3], parts[4], parts[5]
            if not can_user_manage_quiz(update.effective_user, grade, stream, sub_code):
                await query.answer("⛔ You are not authorized for this subject.", show_alert=True)
                return
            await show_adm_quiz_subject_units(update, context, grade, stream, sub_code)

        elif data.startswith("adm_qz_addunit_"):
            parts = data.split("_")
            grade, stream, sub_code = parts[3], parts[4], parts[5]
            if not can_user_manage_quiz(update.effective_user, grade, stream, sub_code):
                await query.answer("⛔ Access Denied.", show_alert=True)
                return
            clear_input_states(context)
            context.user_data["adm_state"] = {
                "action": "qz_add_unit_title",
                "grade": grade,
                "stream": stream,
                "subject": sub_code,
            }
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_qz_sub_{grade}_{stream}_{sub_code}")]]
            await edit_or_send(
                update,
                f"➕ Add Unit — {subject_label_with_emoji(sub_code)}\n\n"
                "✍️ Enter the new Unit title (e.g., Unit 1: Electrostatics):",
                InlineKeyboardMarkup(kb),
            )

        elif data.startswith("adm_qz_delall_"):
            parts = data.split("_")
            grade, stream, sub_code = parts[3], parts[4], parts[5]
            if not can_user_manage_quiz(update.effective_user, grade, stream, sub_code):
                await query.answer("⛔ Access Denied.", show_alert=True)
                return
            kb = [
                [InlineKeyboardButton("⚠️ Yes, Delete ALL Units & Questions", callback_data=f"adm_qz_delallyes_{grade}_{stream}_{sub_code}")],
                [InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_qz_sub_{grade}_{stream}_{sub_code}")],
            ]
            await edit_or_send(
                update,
                f"⚠️ Confirm Delete All\n\nThis will permanently delete ALL units and questions for Grade {grade} {subject_label_with_emoji(sub_code)}.",
                InlineKeyboardMarkup(kb),
            )

        elif data.startswith("adm_qz_delallyes_"):
            parts = data.split("_")
            grade, stream, sub_code = parts[3], parts[4], parts[5]
            if not can_user_manage_quiz(update.effective_user, grade, stream, sub_code):
                await query.answer("⛔ Access Denied.", show_alert=True)
                return
            subj_path = get_quiz_subject_db_path(grade, stream, sub_code)
            db_delete(f"{subj_path}/units")
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_qz_sub_{grade}_{stream}_{sub_code}")]]
            await edit_or_send(update, "✅ All units and questions for this subject have been deleted.", InlineKeyboardMarkup(kb))

        elif data.startswith("adm_qz_unit_"):
            parts = data.split("_")
            grade, stream, sub_code, unit_key = parts[3], parts[4], parts[5], "_".join(parts[6:])
            if not can_user_manage_quiz(update.effective_user, grade, stream, sub_code):
                await query.answer("⛔ Access Denied.", show_alert=True)
                return
            await show_adm_quiz_unit_menu(update, context, grade, stream, sub_code, unit_key)

        elif data.startswith("adm_qz_rel_"):
            parts = data.split("_")
            grade, stream, sub_code, unit_key = parts[3], parts[4], parts[5], "_".join(parts[6:])
            if not can_user_manage_quiz(update.effective_user, grade, stream, sub_code):
                await query.answer("⛔ Access Denied.", show_alert=True)
                return
            subj_path = get_quiz_subject_db_path(grade, stream, sub_code)
            unit_obj = db_get(f"{subj_path}/units/{unit_key}") or {}
            new_rel = not bool(unit_obj.get("released", False))
            db_patch(f"{subj_path}/units/{unit_key}", {"released": new_rel})
            await show_adm_quiz_unit_menu(update, context, grade, stream, sub_code, unit_key)

        elif data.startswith("adm_qz_edunit_"):
            parts = data.split("_")
            grade, stream, sub_code, unit_key = parts[3], parts[4], parts[5], "_".join(parts[6:])
            clear_input_states(context)
            context.user_data["adm_state"] = {
                "action": "qz_edit_unit_title",
                "grade": grade,
                "stream": stream,
                "subject": sub_code,
                "unit_key": unit_key,
            }
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_qz_unit_{grade}_{stream}_{sub_code}_{unit_key}")]]
            await edit_or_send(update, "✏️ Enter the new title for this Unit:", InlineKeyboardMarkup(kb))

        elif data.startswith("adm_qz_clrq_"):
            parts = data.split("_")
            grade, stream, sub_code, unit_key = parts[3], parts[4], parts[5], "_".join(parts[6:])
            kb = [
                [InlineKeyboardButton("⚠️ Yes, Clear Unit Questions", callback_data=f"adm_qz_clrqyes_{grade}_{stream}_{sub_code}_{unit_key}")],
                [InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_qz_unit_{grade}_{stream}_{sub_code}_{unit_key}")],
            ]
            await edit_or_send(update, "⚠️ Are you sure you want to delete all questions in this unit?", InlineKeyboardMarkup(kb))

        elif data.startswith("adm_qz_clrqyes_"):
            parts = data.split("_")
            grade, stream, sub_code, unit_key = parts[3], parts[4], parts[5], "_".join(parts[6:])
            subj_path = get_quiz_subject_db_path(grade, stream, sub_code)
            db_delete(f"{subj_path}/units/{unit_key}/questions")
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_qz_unit_{grade}_{stream}_{sub_code}_{unit_key}")]]
            await edit_or_send(update, "✅ All questions in this unit have been cleared.", InlineKeyboardMarkup(kb))

        elif data.startswith("adm_qz_delunit_"):
            parts = data.split("_")
            grade, stream, sub_code, unit_key = parts[3], parts[4], parts[5], "_".join(parts[6:])
            kb = [
                [InlineKeyboardButton("⚠️ Yes, Delete Unit", callback_data=f"adm_qz_delunityes_{grade}_{stream}_{sub_code}_{unit_key}")],
                [InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_qz_unit_{grade}_{stream}_{sub_code}_{unit_key}")],
            ]
            await edit_or_send(update, "⚠️ Are you sure you want to delete this entire unit and all its questions?", InlineKeyboardMarkup(kb))

        elif data.startswith("adm_qz_delunityes_"):
            parts = data.split("_")
            grade, stream, sub_code, unit_key = parts[3], parts[4], parts[5], "_".join(parts[6:])
            subj_path = get_quiz_subject_db_path(grade, stream, sub_code)
            db_delete(f"{subj_path}/units/{unit_key}")
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_qz_sub_{grade}_{stream}_{sub_code}")]]
            await edit_or_send(update, "✅ Unit deleted.", InlineKeyboardMarkup(kb))

        elif data.startswith("adm_qz_addq_"):
            parts = data.split("_")
            grade, stream, sub_code, unit_key = parts[3], parts[4], parts[5], "_".join(parts[6:])
            kb = [
                [InlineKeyboardButton("📄 By Word / Text File (.docx / .txt)", callback_data=f"adm_qz_infile_{grade}_{stream}_{sub_code}_{unit_key}")],
                [InlineKeyboardButton("📋 Bulk Text (Copy-Paste)", callback_data=f"adm_qz_inbulk_{grade}_{stream}_{sub_code}_{unit_key}")],
                [InlineKeyboardButton("✍️ Single Question", callback_data=f"adm_qz_insingle_{grade}_{stream}_{sub_code}_{unit_key}")],
                [InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_qz_unit_{grade}_{stream}_{sub_code}_{unit_key}")],
            ]
            await edit_or_send(update, "➕ Add Questions\n\nChoose input method:", InlineKeyboardMarkup(kb))

        elif data.startswith("adm_qz_infile_"):
            parts = data.split("_")
            grade, stream, sub_code, unit_key = parts[3], parts[4], parts[5], "_".join(parts[6:])
            clear_input_states(context)
            context.user_data["adm_state"] = {
                "action": "qz_add_questions_file",
                "grade": grade,
                "stream": stream,
                "subject": sub_code,
                "unit_key": unit_key,
            }
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_qz_addq_{grade}_{stream}_{sub_code}_{unit_key}")]]
            await edit_or_send(
                update,
                "📄 Upload Word (.docx) or Text (.txt) File\n\n"
                "Format each Multiple Choice or True/False question like:\n"
                "1. Question text?\n"
                "A) Option 1\n"
                "B) Option 2 *\n"
                "C) Option 3\n"
                "D) Option 4\n"
                "Answer: B (optional if * is used)\n"
                "Explanation: Optional explanation\n\n"
                "Send the file now:",
                InlineKeyboardMarkup(kb),
            )

        elif data.startswith("adm_qz_inbulk_"):
            parts = data.split("_")
            grade, stream, sub_code, unit_key = parts[3], parts[4], parts[5], "_".join(parts[6:])
            clear_input_states(context)
            context.user_data["adm_state"] = {
                "action": "qz_add_questions_bulk",
                "grade": grade,
                "stream": stream,
                "subject": sub_code,
                "unit_key": unit_key,
            }
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_qz_addq_{grade}_{stream}_{sub_code}_{unit_key}")]]
            await edit_or_send(
                update,
                "📋 Paste Questions (Bulk Text)\n\n"
                "Paste Multiple Choice or True/False questions:\n"
                "1. Question text?\n"
                "A) Option 1\n"
                "B) Option 2\n"
                "Answer: B\n"
                "Explanation: Optional",
                InlineKeyboardMarkup(kb),
            )

        elif data.startswith("adm_qz_insingle_"):
            parts = data.split("_")
            grade, stream, sub_code, unit_key = parts[3], parts[4], parts[5], "_".join(parts[6:])
            clear_input_states(context)
            context.user_data["adm_state"] = {
                "action": "qz_single_q_text",
                "grade": grade,
                "stream": stream,
                "subject": sub_code,
                "unit_key": unit_key,
            }
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_qz_addq_{grade}_{stream}_{sub_code}_{unit_key}")]]
            await edit_or_send(update, "✍️ Step 1/4: Enter the question text:", InlineKeyboardMarkup(kb))

        elif data.startswith("adm_qz_singleans_"):
            corr_idx = int(data.split("_")[3])
            state = context.user_data.get("adm_state") or {}
            if state.get("action") != "qz_single_q_ans":
                await show_admin_dashboard(update, context)
                return
            state["correct"] = corr_idx
            state["action"] = "qz_single_q_exp"
            context.user_data["adm_state"] = state
            grade, stream, sub_code, unit_key = state["grade"], state["stream"], state["subject"], state["unit_key"]
            kb = [
                [InlineKeyboardButton("⏭ Skip Explanation", callback_data="adm_qz_singleexp_skip")],
                [InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_qz_addq_{grade}_{stream}_{sub_code}_{unit_key}")],
            ]
            await edit_or_send(update, "✍️ Step 4/4: Enter explanation (or tap Skip):", InlineKeyboardMarkup(kb))

        elif data == "adm_qz_singleexp_skip":
            state = context.user_data.get("adm_state") or {}
            if state.get("action") != "qz_single_q_exp":
                await show_admin_dashboard(update, context)
                return
            grade, stream, sub_code, unit_key = state["grade"], state["stream"], state["subject"], state["unit_key"]
            save_questions_to_unit(grade, stream, sub_code, unit_key, [{
                "question": state["question"],
                "options": state["options"],
                "correct": state["correct"],
                "explanation": "",
            }])
            clear_input_states(context)
            kb = [
                [InlineKeyboardButton("➕ Add Another Question", callback_data=f"adm_qz_insingle_{grade}_{stream}_{sub_code}_{unit_key}")],
                [InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_qz_unit_{grade}_{stream}_{sub_code}_{unit_key}")],
            ]
            await edit_or_send(update, "✅ Question saved!", InlineKeyboardMarkup(kb))

        elif data.startswith("adm_qz_qlist_"):
            parts = data.split("_")
            grade, stream, sub_code = parts[3], parts[4], parts[5]
            page = int(parts[-1])
            unit_key = "_".join(parts[6:-1])
            await show_adm_quiz_question_list(update, context, grade, stream, sub_code, unit_key, page)

        elif data.startswith("adm_qz_qpick_"):
            parts = data.split("_")
            grade, stream, sub_code = parts[3], parts[4], parts[5]
            q_key = parts[-1]
            unit_key = "_".join(parts[6:-1])
            await show_adm_quiz_question_detail(update, context, grade, stream, sub_code, unit_key, q_key)

        elif data.startswith("adm_qz_qed_"):
            parts = data.split("_")
            grade, stream, sub_code = parts[3], parts[4], parts[5]
            field_type = parts[-1]
            q_key = parts[-2]
            unit_key = "_".join(parts[6:-2])
            clear_input_states(context)
            context.user_data["adm_state"] = {
                "action": f"qz_edit_q_{field_type}",
                "grade": grade,
                "stream": stream,
                "subject": sub_code,
                "unit_key": unit_key,
                "q_key": q_key,
            }
            prompts = {
                "text": "✍️ Enter the updated question text:",
                "opts": "✍️ Enter updated options (one per line, e.g. A) ... \\n B) ...):",
                "ans": "✍️ Enter the correct answer letter (A, B, C, D) or True/False:",
                "exp": "✍️ Enter the updated explanation (or type 'clear' to remove):",
            }
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_qz_qpick_{grade}_{stream}_{sub_code}_{unit_key}_{q_key}")]]
            await edit_or_send(update, prompts.get(field_type, "✍️ Enter new value:"), InlineKeyboardMarkup(kb))

        elif data.startswith("adm_qz_qdel_"):
            parts = data.split("_")
            grade, stream, sub_code = parts[3], parts[4], parts[5]
            q_key = parts[-1]
            unit_key = "_".join(parts[6:-1])
            subj_path = get_quiz_subject_db_path(grade, stream, sub_code)
            db_delete(f"{subj_path}/units/{unit_key}/questions/{q_key}")
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_qz_qlist_{grade}_{stream}_{sub_code}_{unit_key}_0")]]
            await edit_or_send(update, "✅ Question deleted.", InlineKeyboardMarkup(kb))

        # --- DETAILED STATUS ---
        elif data == "adm_status":
            if not can_user_access_module(update.effective_user, "status"):
                await query.answer("⛔ Access Denied.", show_alert=True)
                return
            sections_root = db_get("/school_sections") or {}
            sec_count = 0
            stu_count = 0
            if isinstance(sections_root, dict):
                for g_v in sections_root.values():
                    if isinstance(g_v, dict):
                        for st_v in g_v.values():
                            if isinstance(st_v, dict):
                                for s_v in st_v.values():
                                    if isinstance(s_v, dict):
                                        sec_count += 1
                                        stus = s_v.get("students")
                                        if isinstance(stus, dict):
                                            stu_count += len(stus)

            quiz_root = db_get("/quiz_bank") or {}
            unit_count = 0
            q_total_count = 0
            def _count_quiz_units(node):
                nonlocal unit_count, q_total_count
                if not isinstance(node, dict):
                    return
                if "units" in node and isinstance(node["units"], dict):
                    for u_obj in node["units"].values():
                        if isinstance(u_obj, dict):
                            unit_count += 1
                            qs = u_obj.get("questions")
                            if isinstance(qs, dict):
                                q_total_count += len(qs)
                else:
                    for v in node.values():
                        _count_quiz_units(v)
            _count_quiz_units(quiz_root)

            bot_users = db_get("/bot_users") or {}
            user_list = [v for v in bot_users.values() if isinstance(v, dict)] if isinstance(bot_users, dict) else []
            user_list.sort(key=lambda u: u.get("joined_at", ""), reverse=True)

            admins_map = db_get("/admins") or {}
            adm_count = (len(admins_map) if isinstance(admins_map, dict) else 0) + (1 if SUPER_ADMIN_ID else 0)

            lines = [
                "📈 System Status (Detailed)",
                "━━━━━━━━━━━━━━━━━━",
                f"👥 Active Bot Users: {len(user_list)}",
                f"🏫 Registered Sections: {sec_count}",
                f"🎓 Registered Students: {stu_count}",
                f"📚 Quiz Units: {unit_count}  ({q_total_count} Questions)",
                f"🛠 Configured Admins: {adm_count}",
            ]
            if user_list:
                lines.append("\n🕒 Recent Users (Joined / Last Active):")
                for u in user_list[:10]:
                    fn = u.get("first_name") or "User"
                    un = f" (@{u['username']})" if u.get("username") else ""
                    j_dt = str(u.get("joined_at", ""))[:10] or "N/A"
                    l_dt = str(u.get("last_active", ""))[:10] or "N/A"
                    lines.append(f"• {fn}{un} — Joined: {j_dt} | Active: {l_dt}")

            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_home")]]
            await send_long_text(update, "\n".join(lines), InlineKeyboardMarkup(kb))

        # --- ACTIVITY LOG & TOP ACTIVE USERS ---
        elif data == "adm_actlog":
            if not can_user_access_module(update.effective_user, "status"):
                await query.answer("⛔ Access Denied.", show_alert=True)
                return
            logs = db_get("/activity_logs_recent") or []
            lines = ["📜 Recent User Activity Log (Latest 25)\n"]
            if not isinstance(logs, list) or not logs:
                lines.append("No activity recorded yet.")
            else:
                for idx, lg in enumerate(logs[:25], 1):
                    if isinstance(lg, dict):
                        uname = f" ({lg.get('username')})" if lg.get("username") else ""
                        lines.append(f"{idx}. {lg.get('name', 'User')}{uname}\n   • {lg.get('action', '')} — {lg.get('time', '')}")
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_home")]]
            await send_long_text(update, "\n".join(lines), InlineKeyboardMarkup(kb))

        elif data == "adm_topusers":
            if not can_user_access_module(update.effective_user, "status"):
                await query.answer("⛔ Access Denied.", show_alert=True)
                return
            stats_root = db_get("/user_stats") or {}
            ranked = []
            if isinstance(stats_root, dict):
                for uid_k, st_obj in stats_root.items():
                    if isinstance(st_obj, dict):
                        ranked.append((
                            int(st_obj.get("total_seconds", 0) or 0),
                            int(st_obj.get("questions_answered", 0) or 0),
                            int(st_obj.get("quizzes_completed", 0) or 0),
                            str(st_obj.get("name") or uid_k),
                            str(st_obj.get("username") or ""),
                        ))
            ranked.sort(key=lambda x: (x[0], x[1]), reverse=True)
            lines = ["🏆 Top Active Users (By Time Spent & Questions)\n"]
            if not ranked:
                lines.append("No usage statistics recorded yet.")
            else:
                for pos, (secs, qs_cnt, done_cnt, nm, unm) in enumerate(ranked[:20], 1):
                    medal = "🥇" if pos == 1 else "🥈" if pos == 2 else "🥉" if pos == 3 else f"{pos}."
                    u_tag = f" (@{unm})" if unm else ""
                    lines.append(f"{medal} {nm}{u_tag} — ⏱️ {format_duration_hms(secs)} | 📝 {qs_cnt} Qs ({done_cnt} completed)")
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_home")]]
            await send_long_text(update, "\n".join(lines), InlineKeyboardMarkup(kb))

        # --- MANAGE MOCK EXAMS ---
        elif data == "adm_mock":
            await open_adm_mock_menu(update, context)

        elif data.startswith("adm_mk_st_"):
            stream = data.split("_", 3)[3]
            subs = MOCK_SUBJECTS.get(stream, [])
            kb = [[InlineKeyboardButton(MOCK_SUBJECT_LABELS.get(sc, sc.upper()), callback_data=f"adm_mk_sub_{stream}_{sc}")] for sc in subs]
            kb.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_mock")])
            await edit_or_send(update, "⏱️ Manage Mock Exams — Select Subject:", InlineKeyboardMarkup(kb))

        elif data.startswith("adm_mk_sub_"):
            parts = data.split("_")
            stream, sub_code = parts[3], parts[4]
            exams = db_get(f"/mock_exams/{stream}/{sub_code}") or {}
            kb: list[list[InlineKeyboardButton]] = [
                [InlineKeyboardButton("➕ Add New Mock Exam (.docx / .txt)", callback_data=f"adm_mk_add_{stream}_{sub_code}")],
            ]
            if isinstance(exams, dict):
                for ex_id, ex_obj in exams.items():
                    if not isinstance(ex_obj, dict):
                        continue
                    rel_icon = "🟢" if ex_obj.get("released", True) else "🔴"
                    title = str(ex_obj.get("title", ex_id))
                    dur = int(ex_obj.get("duration_min", 60) or 60)
                    kb.append([InlineKeyboardButton(f"{rel_icon} {title} ({dur} min)", callback_data=f"adm_mk_pick_{stream}_{sub_code}_{ex_id}")])
            kb.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_mk_st_{stream}")])
            await edit_or_send(update, f"⏱️ {MOCK_SUBJECT_LABELS.get(sub_code, sub_code.upper())} Mock Exams:", InlineKeyboardMarkup(kb))

        elif data.startswith("adm_mk_add_"):
            parts = data.split("_")
            stream, sub_code = parts[3], parts[4]
            clear_input_states(context)
            context.user_data["adm_state"] = {"action": "mock_add_title", "stream": stream, "subject": sub_code}
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_mk_sub_{stream}_{sub_code}")]]
            await edit_or_send(update, "⏱️ Add Mock Exam (Step 1/3)\n\n✍️ Enter Exam Title (e.g., 2016 E.C Entrance Exam):", InlineKeyboardMarkup(kb))

        elif data.startswith("adm_mk_pick_"):
            parts = data.split("_", 5)
            stream, sub_code, ex_id = parts[3], parts[4], parts[5]
            ex_obj = db_get(f"/mock_exams/{stream}/{sub_code}/{ex_id}") or {}
            if not isinstance(ex_obj, dict) or not ex_obj:
                await open_adm_mock_menu(update, context)
                return
            qs = ex_obj.get("questions") or []
            q_len = len(qs) if isinstance(qs, list) else len(qs.keys()) if isinstance(qs, dict) else 0
            rel_txt = "Released 🟢" if ex_obj.get("released", True) else "Hidden 🔴"
            kb = [
                [InlineKeyboardButton("🔄 Toggle Release / Hide", callback_data=f"adm_mk_tog_{stream}_{sub_code}_{ex_id}")],
                [InlineKeyboardButton("🗑 Delete Mock Exam", callback_data=f"adm_mk_del_{stream}_{sub_code}_{ex_id}")],
                [InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_mk_sub_{stream}_{sub_code}")],
            ]
            await edit_or_send(
                update,
                f"⏱️ Mock Exam Details\n\nTitle: {ex_obj.get('title', ex_id)}\nQuestions: {q_len}\nDuration: {ex_obj.get('duration_min', 60)} min\nStatus: {rel_txt}",
                InlineKeyboardMarkup(kb),
            )

        elif data.startswith("adm_mk_tog_"):
            parts = data.split("_", 5)
            stream, sub_code, ex_id = parts[3], parts[4], parts[5]
            ex_obj = db_get(f"/mock_exams/{stream}/{sub_code}/{ex_id}") or {}
            new_rel = not bool(ex_obj.get("released", True))
            db_patch(f"/mock_exams/{stream}/{sub_code}/{ex_id}", {"released": new_rel})
            await query.answer("Updated!", show_alert=False)
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_mk_sub_{stream}_{sub_code}")]]
            await edit_or_send(update, f"✅ Mock exam status updated to: {'Released 🟢' if new_rel else 'Hidden 🔴'}", InlineKeyboardMarkup(kb))

        elif data.startswith("adm_mk_del_"):
            parts = data.split("_", 5)
            stream, sub_code, ex_id = parts[3], parts[4], parts[5]
            db_delete(f"/mock_exams/{stream}/{sub_code}/{ex_id}")
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_mk_sub_{stream}_{sub_code}")]]
            await edit_or_send(update, "✅ Mock exam deleted.", InlineKeyboardMarkup(kb))

        # --- BROADCAST (RICH MEDIA + EDIT / DELETE) ---
        elif data == "adm_broadcast":
            await open_broadcast_menu(update, context)

        elif data == "adm_bc_new":
            if not can_user_access_module(update.effective_user, "broadcast"):
                await query.answer("⛔ Access Denied.", show_alert=True)
                return
            clear_input_states(context)
            context.user_data["adm_state"] = {"action": "broadcast_message"}
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_broadcast")]]
            await edit_or_send(
                update,
                "📢 New Broadcast\n\n✍️ Send the Text, Photo, Document/File, or Video (with optional caption) you want to broadcast to all users:",
                InlineKeyboardMarkup(kb),
            )

        elif data == "adm_bc_list":
            if not can_user_access_module(update.effective_user, "broadcast"):
                await query.answer("⛔ Access Denied.", show_alert=True)
                return
            bcs = db_get("/broadcasts") or {}
            if not isinstance(bcs, dict) or not bcs:
                kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_broadcast")]]
                await edit_or_send(update, "📭 No sent broadcasts recorded yet.", InlineKeyboardMarkup(kb))
                return
            items = [(k, v) for k, v in bcs.items() if isinstance(v, dict)]
            items.sort(key=lambda pair: pair[1].get("created_at", ""), reverse=True)
            kb: list[list[InlineKeyboardButton]] = []
            for bc_id, bc_obj in items[:15]:
                btype = str(bc_obj.get("type", "text")).upper()
                preview = str(bc_obj.get("caption") or bc_obj.get("text") or "Media")[:30]
                dt_s = str(bc_obj.get("created_at", ""))[:10]
                kb.append([InlineKeyboardButton(f"[{btype}] {preview} ({dt_s})"[:64], callback_data=f"adm_bcpick_{bc_id}")])
            kb.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_broadcast")])
            await edit_or_send(update, "📋 Sent Broadcasts\n\nSelect a broadcast to Edit or Delete:", InlineKeyboardMarkup(kb))

        elif data.startswith("adm_bcpick_"):
            bc_id = data.split("_", 2)[2]
            bc_obj = db_get(f"/broadcasts/{bc_id}")
            if not isinstance(bc_obj, dict):
                await open_broadcast_menu(update, context)
                return
            btype = str(bc_obj.get("type", "text")).upper()
            body = bc_obj.get("text") or bc_obj.get("caption") or "(No text/caption)"
            cnt = len(bc_obj.get("sent_messages") or {}) if isinstance(bc_obj.get("sent_messages"), dict) else 0
            kb = [
                [InlineKeyboardButton("✏️ Edit Text / Caption", callback_data=f"adm_bcedit_{bc_id}")],
                [InlineKeyboardButton("🗑 Delete From All Chats", callback_data=f"adm_bcdel_{bc_id}")],
                [InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_bc_list")],
            ]
            await edit_or_send(
                update,
                f"📢 Broadcast Details\n\nType: {btype}\nDelivered to: {cnt} user(s)\nDate: {str(bc_obj.get('created_at', ''))[:16]}\n\nContent:\n{body}",
                InlineKeyboardMarkup(kb),
            )

        elif data.startswith("adm_bcedit_"):
            bc_id = data.split("_", 2)[2]
            clear_input_states(context)
            context.user_data["adm_state"] = {"action": "broadcast_edit_text", "bc_id": bc_id}
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_bcpick_{bc_id}")]]
            await edit_or_send(update, "✏️ Enter the new text / caption for this broadcast:", InlineKeyboardMarkup(kb))

        elif data.startswith("adm_bc_cta_"):
            cta_mode = data.split("_", 3)[3]
            draft = context.user_data.get("bc_draft")
            if not isinstance(draft, dict):
                await open_broadcast_menu(update, context)
                return
            draft["cta_mode"] = cta_mode
            await show_broadcast_draft_options(update, context)

        elif data.startswith("adm_bc_tgt_"):
            tgt_mode = data.split("_", 3)[3]
            draft = context.user_data.get("bc_draft")
            if not isinstance(draft, dict):
                await open_broadcast_menu(update, context)
                return
            draft["target_mode"] = tgt_mode
            await show_broadcast_draft_options(update, context)

        elif data == "adm_bc_send_now":
            if not can_user_access_module(update.effective_user, "broadcast"):
                await query.answer("⛔ Access Denied.", show_alert=True)
                return
            draft = context.user_data.pop("bc_draft", None)
            if not isinstance(draft, dict):
                await open_broadcast_menu(update, context)
                return
            clear_input_states(context)
            await _execute_rich_broadcast(
                update,
                context,
                draft.get("type", "text"),
                draft.get("text", ""),
                draft.get("file_id", ""),
                cta_mode=draft.get("cta_mode", "none"),
                target_mode=draft.get("target_mode", "all"),
            )

        elif data == "adm_bc_channels":
            await open_broadcast_channels_menu(update, context)

        elif data == "adm_bc_ch_add":
            if not can_user_access_module(update.effective_user, "broadcast"):
                await query.answer("⛔ Access Denied.", show_alert=True)
                return
            clear_input_states(context)
            context.user_data["adm_state"] = {"action": "add_broadcast_channel"}
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_bc_channels")]]
            await edit_or_send(
                update,
                "📡 Add Channel / Group\n\n1) Make sure this bot is added as an Admin (with Post Messages permission) in the channel/group.\n"
                "2) Send the Channel/Group ID (e.g. -1001234567890), @username, or forward any message from that channel:",
                InlineKeyboardMarkup(kb),
            )

        elif data.startswith("adm_bc_ch_del_"):
            fb_key = data.split("_", 4)[4]
            db_delete(f"/broadcast_channels/{fb_key}")
            await open_broadcast_channels_menu(update, context)

        elif data.startswith("adm_bcdel_"):
            bc_id = data.split("_", 2)[2]
            bc_obj = db_get(f"/broadcasts/{bc_id}") or {}
            sent_map = bc_obj.get("sent_messages") if isinstance(bc_obj.get("sent_messages"), dict) else {}
            deleted_ok = 0
            for uid_k, msg_id_v in sent_map.items():
                try:
                    await context.bot.delete_message(chat_id=int(uid_k), message_id=int(msg_id_v))
                    deleted_ok += 1
                except Exception:
                    pass
            db_delete(f"/broadcasts/{bc_id}")
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_bc_list")]]
            await edit_or_send(update, f"✅ Broadcast deleted from {deleted_ok} chat(s).", InlineKeyboardMarkup(kb))

        # --- MANAGE CODE ---
        elif data == "adm_code":
            await open_manage_code_menu(update, context)

        elif data == "adm_cd_find":
            if not can_user_access_module(update.effective_user, "code"):
                await query.answer("⛔ Access Denied.", show_alert=True)
                return
            clear_input_states(context)
            context.user_data["adm_state"] = {"action": "find_student_code"}
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_code")]]
            await edit_or_send(update, "🔍 Find Code\n\n✍️ Enter student name or 4-digit code:", InlineKeyboardMarkup(kb))

        elif data == "adm_cd_viewsec":
            if get_user_role(update.effective_user) == "homeroom":
                await open_manage_code_menu(update, context)
                return
            clear_input_states(context)
            await edit_or_send(
                update,
                "📋 View Section Codes\n\nSelect Grade:",
                build_adm_grade_keyboard("adm_cdv_g", "adm_code"),
            )

        elif data.startswith("adm_cdv_g_"):
            grade = data.split("_")[3]
            if grade in ("11", "12"):
                await edit_or_send(
                    update,
                    f"📋 View Section Codes (Grade {grade})\n\nSelect Stream:",
                    build_adm_stream_keyboard("adm_cdv_st", grade, "adm_cd_viewsec"),
                )
            else:
                await show_adm_section_picker(
                    update,
                    context,
                    action_prefix="adm_cdv_sec",
                    grade=grade,
                    stream="general",
                    back_cb="adm_cd_viewsec",
                    prompt_title=f"📋 View Section Codes — Grade {grade}\n\nSelect Section:",
                )

        elif data.startswith("adm_cdv_st_"):
            parts = data.split("_")
            grade, stream = parts[3], parts[4]
            await show_adm_section_picker(
                update,
                context,
                action_prefix="adm_cdv_sec",
                grade=grade,
                stream=stream,
                back_cb=f"adm_cdv_g_{grade}",
                prompt_title=f"📋 View Section Codes — Grade {grade} ({stream_display_label(grade, stream)})\n\nSelect Section:",
            )

        elif data.startswith("adm_cdv_sec_"):
            parts = data.split("_")
            grade, stream, sec_code = parts[3], parts[4], parts[5]
            if not can_user_manage_section(update.effective_user, grade, stream, sec_code):
                await query.answer("⛔ Access Denied for this section.", show_alert=True)
                return
            sec_obj = db_get(get_section_db_path(grade, stream, sec_code)) or {}
            students_map = sec_obj.get("students") if isinstance(sec_obj.get("students"), dict) else {}
            stu_list = [v for v in students_map.values() if isinstance(v, dict)]
            text = format_roster_lines(grade, stream, sec_code, stu_list, "📋 Section 4-Digit Codes")
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_code")]]
            await send_long_text(update, text, InlineKeyboardMarkup(kb))

        elif data == "adm_cd_regen":
            if not can_user_access_module(update.effective_user, "code"):
                await query.answer("⛔ Access Denied.", show_alert=True)
                return
            clear_input_states(context)
            context.user_data["adm_state"] = {"action": "regen_code_lookup"}
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_code")]]
            await edit_or_send(update, "🔄 Regenerate Student Code\n\n✍️ Enter student name or current 4-digit code:", InlineKeyboardMarkup(kb))

        elif data.startswith("adm_cd_regdo_"):
            parts = data.split("_")
            grade, stream, sec_code, old_code = parts[3], parts[4], parts[5], parts[6]
            if not can_user_manage_section(update.effective_user, grade, stream, sec_code):
                await query.answer("⛔ Access Denied for this section.", show_alert=True)
                return
            ok, new_code = _regenerate_student_code_record(grade, stream, sec_code, old_code)
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_code")]]
            if ok:
                await edit_or_send(
                    update,
                    f"✅ 4-Digit Code Regenerated!\n\nSection: Grade {grade} {sec_code}\nOld Code: {old_code}\nNew Code: {new_code}",
                    InlineKeyboardMarkup(kb),
                )
            else:
                await edit_or_send(update, "⚠️ Student record not found.", InlineKeyboardMarkup(kb))

        # --- MANAGE ADMIN (WITH MANDATORY NAME & BROADCASTER ROLE) ---
        elif data == "adm_admin":
            if not can_manage_admins(update.effective_user):
                await query.answer("⛔ Only Super Admin or Director can manage admins.", show_alert=True)
                return
            await open_manage_admin_menu(update, context)

        elif data == "adm_ad_add":
            if not can_manage_admins(update.effective_user):
                await query.answer("⛔ Access Denied.", show_alert=True)
                return
            clear_input_states(context)
            context.user_data["adm_state"] = {"action": "add_admin_id"}
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_admin")]]
            await edit_or_send(update, "➕ Add Admin (Step 1/2)\n\n✍️ Enter the user's Telegram User ID (numeric):", InlineKeyboardMarkup(kb))

        elif data == "adm_ad_role_dir":
            pending = context.user_data.get("adm_state") or {}
            uid = str(pending.get("target_uid", "")).strip()
            t_name = str(pending.get("target_name", "Admin")).strip()
            if not uid:
                await open_manage_admin_menu(update, context)
                return
            db_put(f"/admins/{uid}", {
                "user_id": uid,
                "name": t_name,
                "role": "director",
                "assigned_at": datetime.utcnow().isoformat(),
            })
            clear_input_states(context)
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_admin")]]
            await edit_or_send(update, f"✅ {t_name} ({uid}) assigned as Director.", InlineKeyboardMarkup(kb))

        elif data == "adm_ad_role_bc":
            pending = context.user_data.get("adm_state") or {}
            uid = str(pending.get("target_uid", "")).strip()
            t_name = str(pending.get("target_name", "Broadcaster")).strip()
            if not uid:
                await open_manage_admin_menu(update, context)
                return
            db_put(f"/admins/{uid}", {
                "user_id": uid,
                "name": t_name,
                "role": "broadcaster",
                "assigned_at": datetime.utcnow().isoformat(),
            })
            clear_input_states(context)
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_admin")]]
            await edit_or_send(update, f"✅ {t_name} ({uid}) assigned as Broadcaster.", InlineKeyboardMarkup(kb))

        elif data == "adm_ad_role_tch":
            pending = context.user_data.get("adm_state") or {}
            uid = str(pending.get("target_uid", "")).strip()
            t_name = str(pending.get("target_name", "Teacher")).strip()
            if not uid:
                await open_manage_admin_menu(update, context)
                return
            await edit_or_send(
                update,
                f"📘 Subject Teacher: {t_name} ({uid})\n\nSelect Grade:",
                build_adm_grade_keyboard("adm_adt_g", "adm_ad_add"),
            )

        elif data.startswith("adm_adt_g_"):
            grade = data.split("_")[3]
            pending = context.user_data.get("adm_state") or {}
            pending["teacher_grade"] = grade
            context.user_data["adm_state"] = pending
            if grade in ("11", "12"):
                await edit_or_send(
                    update,
                    f"📘 Subject Teacher — Grade {grade}\n\nSelect Stream:",
                    build_adm_stream_keyboard("adm_adt_st", grade, "adm_ad_role_tch"),
                )
            else:
                pending["teacher_stream"] = "general"
                context.user_data["adm_state"] = pending
                subjects = get_subjects_for_grade_stream(grade, "general")
                kb = [
                    [InlineKeyboardButton(subject_label_with_emoji(s_code), callback_data=f"adm_adt_sub_{grade}_general_{s_code}")]
                    for _, s_code in subjects
                ]
                kb.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_ad_role_tch")])
                await edit_or_send(update, f"📘 Subject Teacher — Grade {grade}\n\nSelect Subject:", InlineKeyboardMarkup(kb))

        elif data.startswith("adm_adt_st_"):
            parts = data.split("_")
            grade, stream = parts[3], parts[4]
            pending = context.user_data.get("adm_state") or {}
            pending["teacher_grade"] = grade
            pending["teacher_stream"] = stream
            context.user_data["adm_state"] = pending
            subjects = get_subjects_for_grade_stream(grade, stream)
            kb = [
                [InlineKeyboardButton(subject_label_with_emoji(s_code), callback_data=f"adm_adt_sub_{grade}_{stream}_{s_code}")]
                for _, s_code in subjects
            ]
            kb.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_adt_g_{grade}")])
            await edit_or_send(
                update,
                f"📘 Subject Teacher — Grade {grade} ({stream_display_label(grade, stream)})\n\nSelect Subject:",
                InlineKeyboardMarkup(kb),
            )

        elif data.startswith("adm_adt_sub_"):
            parts = data.split("_")
            grade, stream, sub_code = parts[3], parts[4], parts[5]
            pending = context.user_data.get("adm_state") or {}
            uid = str(pending.get("target_uid", "")).strip()
            t_name = str(pending.get("target_name", "Teacher")).strip()
            context.user_data["adm_state"] = {
                "action": "add_teacher_sections",
                "target_uid": uid,
                "target_name": t_name,
                "teacher_grade": grade,
                "teacher_stream": stream,
                "teacher_subject": sub_code,
            }
            s_lbl = subject_label_with_emoji(sub_code)
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_ad_role_tch")]]
            await edit_or_send(
                update,
                f"📘 Subject Teacher: {t_name} ({uid})\nGrade {grade} ({stream_display_label(grade, stream)}) • {s_lbl}\n\n"
                "✍️ Enter allowed section(s) separated by commas (e.g., A, B or A, B, C):",
                InlineKeyboardMarkup(kb),
            )

        elif data == "adm_ad_role_hr":
            pending = context.user_data.get("adm_state") or {}
            uid = str(pending.get("target_uid", "")).strip()
            t_name = str(pending.get("target_name", "Homeroom")).strip()
            if not uid:
                await open_manage_admin_menu(update, context)
                return
            await edit_or_send(
                update,
                f"📌 Homeroom: {t_name} ({uid})\n\nSelect Grade:",
                build_adm_grade_keyboard("adm_adh_g", "adm_ad_add"),
            )

        elif data.startswith("adm_adh_g_"):
            grade = data.split("_")[3]
            if grade in ("11", "12"):
                await edit_or_send(
                    update,
                    f"📌 Homeroom — Grade {grade}\n\nSelect Stream:",
                    build_adm_stream_keyboard("adm_adh_st", grade, "adm_ad_role_hr"),
                )
            else:
                await show_adm_section_picker(
                    update,
                    context,
                    action_prefix="adm_adh_sec",
                    grade=grade,
                    stream="general",
                    back_cb="adm_ad_role_hr",
                    prompt_title=f"📌 Homeroom — Grade {grade}\n\nSelect Section:",
                )

        elif data.startswith("adm_adh_st_"):
            parts = data.split("_")
            grade, stream = parts[3], parts[4]
            await show_adm_section_picker(
                update,
                context,
                action_prefix="adm_adh_sec",
                grade=grade,
                stream=stream,
                back_cb=f"adm_adh_g_{grade}",
                prompt_title=f"📌 Homeroom — Grade {grade} ({stream_display_label(grade, stream)})\n\nSelect Section:",
            )

        elif data.startswith("adm_adh_sec_"):
            parts = data.split("_")
            grade, stream, sec_code = parts[3], parts[4], parts[5]
            pending = context.user_data.get("adm_state") or {}
            uid = str(pending.get("target_uid", "")).strip()
            t_name = str(pending.get("target_name", "Homeroom")).strip()
            if not uid:
                await open_manage_admin_menu(update, context)
                return
            db_put(f"/admins/{uid}", {
                "user_id": uid,
                "name": t_name,
                "role": "homeroom",
                "grade": grade,
                "stream": stream,
                "section": sec_code.upper(),
                "assigned_at": datetime.utcnow().isoformat(),
            })
            clear_input_states(context)
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_admin")]]
            await edit_or_send(
                update,
                f"✅ {t_name} ({uid}) assigned as Homeroom for Grade {grade} Section {sec_code.upper()}.",
                InlineKeyboardMarkup(kb),
            )

        elif data == "adm_ad_list":
            lines = ["👥 Configured Admins\n"]
            if SUPER_ADMIN_ID:
                lines.append(f"• Super Admin ({SUPER_ADMIN_ID}) — Protected")
            admins_map = db_get("/admins") or {}
            if isinstance(admins_map, dict):
                for uid_k, rec in admins_map.items():
                    if SUPER_ADMIN_ID and str(uid_k) == SUPER_ADMIN_ID:
                        continue
                    if not isinstance(rec, dict):
                        continue
                    r_name = str(rec.get("role", "director"))
                    a_name = rec.get("name") or "Admin"
                    if r_name == "super_admin":
                        lines.append(f"• {a_name} ({uid_k}) — Super Admin (Protected)")
                    elif r_name == "teacher":
                        secs_str = ", ".join(rec.get("sections") or [])
                        s_lbl = subject_label_with_emoji(rec.get("subject", ""))
                        lines.append(f"• {a_name} ({uid_k}) — Subject Teacher (G{rec.get('grade')} • {s_lbl} • Sec: {secs_str})")
                    elif r_name == "homeroom":
                        lines.append(f"• {a_name} ({uid_k}) — Homeroom (G{rec.get('grade')} • Sec: {rec.get('section')})")
                    elif r_name == "broadcaster":
                        lines.append(f"• {a_name} ({uid_k}) — Broadcaster")
                    else:
                        lines.append(f"• {a_name} ({uid_k}) — Director")
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_admin")]]
            await send_long_text(update, "\n".join(lines), InlineKeyboardMarkup(kb))

        elif data == "adm_ad_remove":
            if not can_manage_admins(update.effective_user):
                await query.answer("⛔ Access Denied.", show_alert=True)
                return
            admins_map = db_get("/admins") or {}
            kb: list[list[InlineKeyboardButton]] = []
            if isinstance(admins_map, dict):
                for uid_k, rec in admins_map.items():
                    if SUPER_ADMIN_ID and str(uid_k) == SUPER_ADMIN_ID:
                        continue
                    if isinstance(rec, dict) and rec.get("role") == "super_admin":
                        continue
                    a_name = rec.get("name", "Admin") if isinstance(rec, dict) else "Admin"
                    r_lbl = rec.get("role", "admin") if isinstance(rec, dict) else "admin"
                    kb.append([InlineKeyboardButton(f"❌ {a_name} ({uid_k}) • {r_lbl}"[:64], callback_data=f"adm_ad_rmdo_{uid_k}")])
            kb.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_admin")])
            if len(kb) == 1:
                await edit_or_send(update, "ℹ️ No removable admins found.", InlineKeyboardMarkup(kb))
            else:
                await edit_or_send(update, "➖ Select an admin to remove:", InlineKeyboardMarkup(kb))

        elif data.startswith("adm_ad_rmdo_"):
            target_uid = data.split("_", 3)[3]
            allowed, reason = can_remove_admin_target(update.effective_user, target_uid)
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_admin")]]
            if not allowed:
                await edit_or_send(update, reason, InlineKeyboardMarkup(kb))
                return
            db_delete(f"/admins/{target_uid}")
            await edit_or_send(update, f"✅ Admin {target_uid} removed.", InlineKeyboardMarkup(kb))

        # --- MANAGE SECTION ---
        elif data == "adm_section":
            await open_manage_section_menu(update, context)

        elif data == "adm_sec_add":
            if get_user_role(update.effective_user) not in ("super_admin", "director"):
                await query.answer("⛔ Only Director or Super Admin can add sections.", show_alert=True)
                return
            clear_input_states(context)
            await edit_or_send(
                update,
                "➕ Add Section\n\nSelect Grade:",
                build_adm_grade_keyboard("adm_secadd_g", "adm_section"),
            )

        elif data.startswith("adm_secadd_g_"):
            grade = data.split("_")[3]
            if grade in ("11", "12"):
                await edit_or_send(
                    update,
                    f"➕ Add Section (Grade {grade})\n\nSelect Stream:",
                    build_adm_stream_keyboard("adm_secadd_st", grade, "adm_sec_add"),
                )
            else:
                clear_input_states(context)
                context.user_data["adm_state"] = {
                    "action": "add_section_label",
                    "grade": grade,
                    "stream": "general",
                }
                kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_sec_add")]]
                await edit_or_send(
                    update,
                    f"➕ Add Section — Grade {grade}\n\n✍️ Enter section letter/label (e.g., A, B, C — lowercase will automatically be saved in CAPITAL):",
                    InlineKeyboardMarkup(kb),
                )

        elif data.startswith("adm_secadd_st_"):
            parts = data.split("_")
            grade, stream = parts[3], parts[4]
            clear_input_states(context)
            context.user_data["adm_state"] = {
                "action": "add_section_label",
                "grade": grade,
                "stream": stream,
            }
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_secadd_g_{grade}")]]
            await edit_or_send(
                update,
                f"➕ Add Section — Grade {grade} ({stream_display_label(grade, stream)})\n\n✍️ Enter section letter/label (e.g., A, B, C — will be displayed in CAPITAL):",
                InlineKeyboardMarkup(kb),
            )

        elif data == "adm_stu_add":
            if get_user_role(update.effective_user) not in ("super_admin", "director"):
                await open_manage_section_menu(update, context)
                return
            clear_input_states(context)
            await edit_or_send(
                update,
                "➕ Add Students\n\nSelect Grade:",
                build_adm_grade_keyboard("adm_stuadd_g", "adm_section"),
            )

        elif data.startswith("adm_stuadd_g_"):
            grade = data.split("_")[3]
            if grade in ("11", "12"):
                await edit_or_send(
                    update,
                    f"➕ Add Students (Grade {grade})\n\nSelect Stream:",
                    build_adm_stream_keyboard("adm_stuadd_st", grade, "adm_stu_add"),
                )
            else:
                await show_adm_section_picker(
                    update,
                    context,
                    action_prefix="adm_stuadd_sec",
                    grade=grade,
                    stream="general",
                    back_cb="adm_stu_add",
                    prompt_title=f"➕ Add Students — Grade {grade}\n\nSelect Section:",
                )

        elif data.startswith("adm_stuadd_st_"):
            parts = data.split("_")
            grade, stream = parts[3], parts[4]
            await show_adm_section_picker(
                update,
                context,
                action_prefix="adm_stuadd_sec",
                grade=grade,
                stream=stream,
                back_cb=f"adm_stuadd_g_{grade}",
                prompt_title=f"➕ Add Students — Grade {grade} ({stream_display_label(grade, stream)})\n\nSelect Section:",
            )

        elif data.startswith("adm_stuadd_sec_"):
            parts = data.split("_")
            grade, stream, sec_code = parts[3], parts[4], parts[5]
            if not can_user_manage_section(update.effective_user, grade, stream, sec_code):
                await query.answer("⛔ You do not have permission for this section.", show_alert=True)
                return
            clear_input_states(context)
            st_label = f" ({stream_display_label(grade, stream)})" if grade in ("11", "12") else ""
            back_cb = "adm_section" if get_user_role(update.effective_user) == "homeroom" else (f"adm_stuadd_st_{grade}_{stream}" if grade in ("11", "12") else f"adm_stuadd_g_{grade}")
            kb = [
                [InlineKeyboardButton("📄 By File (Excel / CSV)", callback_data=f"adm_stuin_file_{grade}_{stream}_{sec_code}")],
                [InlineKeyboardButton("📋 Bulk Text (Paste Names)", callback_data=f"adm_stuin_bulk_{grade}_{stream}_{sec_code}")],
                [InlineKeyboardButton("👤 Single Student", callback_data=f"adm_stuin_single_{grade}_{stream}_{sec_code}")],
                [InlineKeyboardButton(TEXTS["btn_back"], callback_data=back_cb)],
            ]
            await edit_or_send(
                update,
                f"➕ Add Students — Grade {grade}{st_label} • Section {sec_code}\n\nChoose how you want to register students:",
                InlineKeyboardMarkup(kb),
            )

        elif data.startswith("adm_stuin_file_"):
            parts = data.split("_")
            grade, stream, sec_code = parts[3], parts[4], parts[5]
            clear_input_states(context)
            context.user_data["adm_state"] = {
                "action": "add_students_file",
                "grade": grade,
                "stream": stream,
                "section": sec_code,
            }
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_stuadd_sec_{grade}_{stream}_{sec_code}")]]
            await edit_or_send(
                update,
                f"📄 Upload Excel (.xlsx) or CSV (.csv) File — Grade {grade} Section {sec_code}\n\n"
                "Send the file now. The bot will extract student full names (combining NAME, F.NAME, G.F.NAME if separate) and auto-generate a unique 4-digit code for each student.",
                InlineKeyboardMarkup(kb),
            )

        elif data.startswith("adm_stuin_bulk_"):
            parts = data.split("_")
            grade, stream, sec_code = parts[3], parts[4], parts[5]
            clear_input_states(context)
            context.user_data["adm_state"] = {
                "action": "add_students_bulk",
                "grade": grade,
                "stream": stream,
                "section": sec_code,
            }
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_stuadd_sec_{grade}_{stream}_{sec_code}")]]
            await edit_or_send(
                update,
                f"📋 Bulk Paste Students — Grade {grade} Section {sec_code}\n\n"
                "Paste student names (one per line). Optional Sex (M/F) can be included:\n"
                "Example:\n"
                "ELIYAS NURI AHMED, M\n"
                "EKRAM MUBAREK, F\n"
                "ABUBEKIR MOHAMMED",
                InlineKeyboardMarkup(kb),
            )

        elif data.startswith("adm_stuin_single_"):
            parts = data.split("_")
            grade, stream, sec_code = parts[3], parts[4], parts[5]
            clear_input_states(context)
            context.user_data["adm_state"] = {
                "action": "add_single_student_name",
                "grade": grade,
                "stream": stream,
                "section": sec_code,
            }
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_stuadd_sec_{grade}_{stream}_{sec_code}")]]
            await edit_or_send(
                update,
                f"👤 Single Student Registration — Grade {grade} Section {sec_code}\n\n✍️ Enter the student's full name:",
                InlineKeyboardMarkup(kb),
            )

        elif data.startswith("adm_singlesex_"):
            sex_choice = data.split("_")[2]
            state = context.user_data.get("adm_state") or {}
            if state.get("action") != "add_single_student_sex":
                await open_manage_section_menu(update, context)
                return

            grade = state["grade"]
            stream = state["stream"]
            sec_code = state["section"]
            stu_name = state["student_name"]
            sex_val = "" if sex_choice == "SKIP" else sex_choice

            added, skipped = await register_students_into_section(
                grade, stream, sec_code, [{"name": stu_name, "sex": sex_val}]
            )
            clear_input_states(context)

            kb = [
                [InlineKeyboardButton("➕ Add Another Student", callback_data=f"adm_stuin_single_{grade}_{stream}_{sec_code}")],
                [InlineKeyboardButton("📋 View Full Section Roster", callback_data=f"adm_view_sec_{grade}_{stream}_{sec_code}")],
                [InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_section")],
            ]
            if added:
                rec = added[0]
                sex_txt = f" [{rec['sex']}]" if rec.get("sex") else ""
                msg = (
                    f"✅ Student Registered!\n\n"
                    f"🏫 Grade {grade} — Section {sec_code}\n"
                    f"👤 Name: {rec['name']}{sex_txt}\n"
                    f"🔑 4-Digit Code: {rec['code']}"
                )
            else:
                ex = skipped[0]
                msg = (
                    f"⚠️ Student Already Registered in Section {sec_code}:\n\n"
                    f"👤 Name: {ex['name']}\n"
                    f"🔑 Existing Code: {ex['code']}"
                )
            await edit_or_send(update, msg, InlineKeyboardMarkup(kb))

        elif data == "adm_stu_view":
            if get_user_role(update.effective_user) not in ("super_admin", "director"):
                await open_manage_section_menu(update, context)
                return
            clear_input_states(context)
            await edit_or_send(
                update,
                "📋 View Roster & 4-Digit Codes\n\nSelect Grade:",
                build_adm_grade_keyboard("adm_view_g", "adm_section"),
            )

        elif data.startswith("adm_view_g_"):
            grade = data.split("_")[3]
            if grade in ("11", "12"):
                await edit_or_send(
                    update,
                    f"📋 View Roster (Grade {grade})\n\nSelect Stream:",
                    build_adm_stream_keyboard("adm_view_st", grade, "adm_stu_view"),
                )
            else:
                await show_adm_section_picker(
                    update,
                    context,
                    action_prefix="adm_view_sec",
                    grade=grade,
                    stream="general",
                    back_cb="adm_stu_view",
                    prompt_title=f"📋 View Roster — Grade {grade}\n\nSelect Section:",
                )

        elif data.startswith("adm_view_st_"):
            parts = data.split("_")
            grade, stream = parts[3], parts[4]
            await show_adm_section_picker(
                update,
                context,
                action_prefix="adm_view_sec",
                grade=grade,
                stream=stream,
                back_cb=f"adm_view_g_{grade}",
                prompt_title=f"📋 View Roster — Grade {grade} ({stream_display_label(grade, stream)})\n\nSelect Section:",
            )

        elif data.startswith("adm_view_sec_"):
            parts = data.split("_")
            grade, stream, sec_code = parts[3], parts[4], parts[5]
            if not can_user_manage_section(update.effective_user, grade, stream, sec_code):
                await query.answer("⛔ Access Denied.", show_alert=True)
                return
            sec_obj = db_get(get_section_db_path(grade, stream, sec_code)) or {}
            students_map = sec_obj.get("students") if isinstance(sec_obj.get("students"), dict) else {}
            stu_list = [v for v in students_map.values() if isinstance(v, dict)]
            text = format_roster_lines(grade, stream, sec_code, stu_list, "📋 Registered Students & 4-Digit Codes")
            kb = [
                [InlineKeyboardButton("➕ Add Students Here", callback_data=f"adm_stuadd_sec_{grade}_{stream}_{sec_code}")],
                [InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_section")],
            ]
            await send_long_text(update, text, InlineKeyboardMarkup(kb))

        elif data == "adm_sec_edit":
            if get_user_role(update.effective_user) not in ("super_admin", "director"):
                await query.answer("⛔ Only Director or Super Admin can edit/delete sections.", show_alert=True)
                return
            clear_input_states(context)
            await edit_or_send(
                update,
                "✏️ Edit Section\n\nSelect Grade:",
                build_adm_grade_keyboard("adm_secedit_g", "adm_section"),
            )

        elif data.startswith("adm_secedit_g_"):
            grade = data.split("_")[3]
            if grade in ("11", "12"):
                await edit_or_send(
                    update,
                    f"✏️ Edit Section (Grade {grade})\n\nSelect Stream:",
                    build_adm_stream_keyboard("adm_secedit_st", grade, "adm_sec_edit"),
                )
            else:
                await show_adm_section_picker(
                    update,
                    context,
                    action_prefix="adm_secedit_sec",
                    grade=grade,
                    stream="general",
                    back_cb="adm_sec_edit",
                    prompt_title=f"✏️ Edit Section — Grade {grade}\n\nSelect Section:",
                )

        elif data.startswith("adm_secedit_st_"):
            parts = data.split("_")
            grade, stream = parts[3], parts[4]
            await show_adm_section_picker(
                update,
                context,
                action_prefix="adm_secedit_sec",
                grade=grade,
                stream=stream,
                back_cb=f"adm_secedit_g_{grade}",
                prompt_title=f"✏️ Edit Section — Grade {grade} ({stream_display_label(grade, stream)})\n\nSelect Section:",
            )

        elif data.startswith("adm_secedit_sec_"):
            parts = data.split("_")
            grade, stream, sec_code = parts[3], parts[4], parts[5]
            if get_user_role(update.effective_user) not in ("super_admin", "director"):
                await query.answer("⛔ Access Denied.", show_alert=True)
                return
            sec_obj = db_get(get_section_db_path(grade, stream, sec_code)) or {}
            stu_count = len(sec_obj.get("students") or {}) if isinstance(sec_obj.get("students"), dict) else 0
            kb = [
                [InlineKeyboardButton("🔤 Rename Section", callback_data=f"adm_secrename_{grade}_{stream}_{sec_code}")],
                [InlineKeyboardButton("🗑 Delete Section", callback_data=f"adm_secdel_ask_{grade}_{stream}_{sec_code}")],
                [InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_sec_edit")],
            ]
            await edit_or_send(
                update,
                f"✏️ Section {sec_code} (Grade {grade} • {stream_display_label(grade, stream)})\nRegistered Students: {stu_count}",
                InlineKeyboardMarkup(kb),
            )

        elif data.startswith("adm_secrename_"):
            parts = data.split("_")
            grade, stream, sec_code = parts[2], parts[3], parts[4]
            clear_input_states(context)
            context.user_data["adm_state"] = {
                "action": "rename_section",
                "grade": grade,
                "stream": stream,
                "old_section": sec_code,
            }
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_secedit_sec_{grade}_{stream}_{sec_code}")]]
            await edit_or_send(
                update,
                f"🔤 Rename Section {sec_code}\n\n✍️ Enter the new section label (will be saved in CAPITAL):",
                InlineKeyboardMarkup(kb),
            )

        elif data.startswith("adm_secdel_ask_"):
            parts = data.split("_")
            grade, stream, sec_code = parts[3], parts[4], parts[5]
            kb = [
                [InlineKeyboardButton("⚠️ Yes, Delete Section", callback_data=f"adm_secdel_yes_{grade}_{stream}_{sec_code}")],
                [InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_secedit_sec_{grade}_{stream}_{sec_code}")],
            ]
            await edit_or_send(
                update,
                f"⚠️ Are you sure you want to delete Section {sec_code} (Grade {grade}) and all its student records?",
                InlineKeyboardMarkup(kb),
            )

        elif data.startswith("adm_secdel_yes_"):
            parts = data.split("_")
            grade, stream, sec_code = parts[3], parts[4], parts[5]
            db_delete(get_section_db_path(grade, stream, sec_code))
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_section")]]
            await edit_or_send(update, f"✅ Section {sec_code} has been deleted.", InlineKeyboardMarkup(kb))

        elif data == "adm_stu_edit":
            if get_user_role(update.effective_user) not in ("super_admin", "director"):
                await open_manage_section_menu(update, context)
                return
            clear_input_states(context)
            await edit_or_send(
                update,
                "✏️ Edit Student\n\nSelect Grade:",
                build_adm_grade_keyboard("adm_stuedit_g", "adm_section"),
            )

        elif data.startswith("adm_stuedit_g_"):
            grade = data.split("_")[3]
            if grade in ("11", "12"):
                await edit_or_send(
                    update,
                    f"✏️ Edit Student (Grade {grade})\n\nSelect Stream:",
                    build_adm_stream_keyboard("adm_stuedit_st", grade, "adm_stu_edit"),
                )
            else:
                await show_adm_section_picker(
                    update,
                    context,
                    action_prefix="adm_stuedit_sec",
                    grade=grade,
                    stream="general",
                    back_cb="adm_stu_edit",
                    prompt_title=f"✏️ Edit Student — Grade {grade}\n\nSelect Section:",
                )

        elif data.startswith("adm_stuedit_st_"):
            parts = data.split("_")
            grade, stream = parts[3], parts[4]
            await show_adm_section_picker(
                update,
                context,
                action_prefix="adm_stuedit_sec",
                grade=grade,
                stream=stream,
                back_cb=f"adm_stuedit_g_{grade}",
                prompt_title=f"✏️ Edit Student — Grade {grade} ({stream_display_label(grade, stream)})\n\nSelect Section:",
            )

        elif data.startswith("adm_stuedit_sec_"):
            parts = data.split("_")
            grade, stream, sec_code = parts[3], parts[4], parts[5]
            if not can_user_manage_section(update.effective_user, grade, stream, sec_code):
                await query.answer("⛔ You do not have permission for this section.", show_alert=True)
                return
            clear_input_states(context)
            context.user_data["adm_state"] = {
                "action": "search_student_to_edit",
                "grade": grade,
                "stream": stream,
                "section": sec_code,
            }
            back_cb = "adm_section" if get_user_role(update.effective_user) == "homeroom" else "adm_stu_edit"
            kb = [
                [InlineKeyboardButton("📋 All Students (List All)", callback_data=f"adm_stuedit_all_{grade}_{stream}_{sec_code}")],
                [InlineKeyboardButton(TEXTS["btn_back"], callback_data=back_cb)],
            ]
            await edit_or_send(
                update,
                f"✏️ Edit Student — Grade {grade} Section {sec_code}\n\n"
                "🔍 Enter student name or 4-digit code, or tap 📋 All Students to list everyone:",
                InlineKeyboardMarkup(kb),
            )

        elif data.startswith("adm_stuedit_all_"):
            parts = data.split("_")
            grade, stream, sec_code = parts[3], parts[4], parts[5]
            sec_obj = db_get(get_section_db_path(grade, stream, sec_code)) or {}
            students_map = sec_obj.get("students") if isinstance(sec_obj.get("students"), dict) else {}
            sorted_items = sorted(
                [(str(k), v) for k, v in students_map.items() if isinstance(v, dict)],
                key=lambda pair: normalize_student_name(pair[1].get("name", "")),
            )
            kb: list[list[InlineKeyboardButton]] = []
            for code_k, stu_v in sorted_items:
                lbl = f"{stu_v.get('name')} (🔑 {code_k})"
                kb.append([InlineKeyboardButton(lbl[:64], callback_data=f"adm_stupick_{grade}_{stream}_{sec_code}_{code_k}")])
            kb.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_stuedit_sec_{grade}_{stream}_{sec_code}")])
            await edit_or_send(update, f"📋 All Students — Grade {grade} Section {sec_code} ({len(sorted_items)}):", InlineKeyboardMarkup(kb))

        elif data.startswith("adm_stupick_"):
            parts = data.split("_")
            grade, stream, sec_code, stu_code = parts[2], parts[3], parts[4], parts[5]
            stu = db_get(f"{get_section_db_path(grade, stream, sec_code)}/students/{stu_code}")
            if not isinstance(stu, dict):
                kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_section")]]
                await edit_or_send(update, "⚠️ Student record not found.", InlineKeyboardMarkup(kb))
                return

            sex_txt = stu.get("sex") or "Not set"
            kb = [
                [InlineKeyboardButton("🔤 Edit Name", callback_data=f"adm_stuname_{grade}_{stream}_{sec_code}_{stu_code}")],
                [
                    InlineKeyboardButton("♂️ Set M", callback_data=f"adm_stusex_{grade}_{stream}_{sec_code}_{stu_code}_M"),
                    InlineKeyboardButton("♀️ Set F", callback_data=f"adm_stusex_{grade}_{stream}_{sec_code}_{stu_code}_F"),
                ],
                [InlineKeyboardButton("🗑 Remove Student", callback_data=f"adm_studel_{grade}_{stream}_{sec_code}_{stu_code}")],
                [InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_stuedit_sec_{grade}_{stream}_{sec_code}")],
            ]
            await edit_or_send(
                update,
                f"👤 Student Details\n\n"
                f"Name: {stu.get('name')}\n"
                f"Sex: {sex_txt}\n"
                f"🔑 4-Digit Code: {stu_code}\n"
                f"🏫 Grade {grade} — Section {sec_code}",
                InlineKeyboardMarkup(kb),
            )

        elif data.startswith("adm_stuname_"):
            parts = data.split("_")
            grade, stream, sec_code, stu_code = parts[2], parts[3], parts[4], parts[5]
            clear_input_states(context)
            context.user_data["adm_state"] = {
                "action": "edit_student_name",
                "grade": grade,
                "stream": stream,
                "section": sec_code,
                "code": stu_code,
            }
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_stupick_{grade}_{stream}_{sec_code}_{stu_code}")]]
            await edit_or_send(update, "✍️ Enter the updated full name for this student:", InlineKeyboardMarkup(kb))

        elif data.startswith("adm_stusex_"):
            parts = data.split("_")
            grade, stream, sec_code, stu_code, new_sex = parts[2], parts[3], parts[4], parts[5], parts[6]
            db_patch(f"{get_section_db_path(grade, stream, sec_code)}/students/{stu_code}", {"sex": new_sex})
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_stupick_{grade}_{stream}_{sec_code}_{stu_code}")]]
            await edit_or_send(update, f"✅ Sex updated to {new_sex}.", InlineKeyboardMarkup(kb))

        elif data.startswith("adm_studel_"):
            parts = data.split("_")
            grade, stream, sec_code, stu_code = parts[2], parts[3], parts[4], parts[5]
            db_delete(f"{get_section_db_path(grade, stream, sec_code)}/students/{stu_code}")
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_section")]]
            await edit_or_send(update, f"✅ Student (Code: {stu_code}) removed from Section {sec_code}.", InlineKeyboardMarkup(kb))

        # --- Delete All Roster ---
        elif data == "adm_roster_del_menu":
            if get_user_role(update.effective_user) not in ("super_admin", "director"):
                await open_manage_section_menu(update, context)
                return
            clear_input_states(context)
            await edit_or_send(
                update,
                "🗑 Delete All Roster\n\nSelect Grade to clear an entire section student roster:",
                build_adm_grade_keyboard("adm_rdel_g", "adm_section"),
            )

        elif data.startswith("adm_rdel_g_"):
            grade = data.split("_")[3]
            if grade in ("11", "12"):
                await edit_or_send(
                    update,
                    f"🗑 Delete All Roster (Grade {grade})\n\nSelect Stream:",
                    build_adm_stream_keyboard("adm_rdel_st", grade, "adm_roster_del_menu"),
                )
            else:
                await show_adm_section_picker(
                    update,
                    context,
                    action_prefix="adm_rdel_sec",
                    grade=grade,
                    stream="general",
                    back_cb="adm_roster_del_menu",
                    prompt_title=f"🗑 Delete All Roster — Grade {grade}\n\nSelect Section:",
                )

        elif data.startswith("adm_rdel_st_"):
            parts = data.split("_")
            grade, stream = parts[3], parts[4]
            await show_adm_section_picker(
                update,
                context,
                action_prefix="adm_rdel_sec",
                grade=grade,
                stream=stream,
                back_cb=f"adm_rdel_g_{grade}",
                prompt_title=f"🗑 Delete All Roster — Grade {grade} ({stream_display_label(grade, stream)})\n\nSelect Section:",
            )

        elif data.startswith("adm_rdel_sec_"):
            parts = data.split("_")
            grade, stream, sec_code = parts[3], parts[4], parts[5]
            if not can_user_manage_section(update.effective_user, grade, stream, sec_code):
                await query.answer("⛔ You do not have permission for this section.", show_alert=True)
                return
            kb = [
                [InlineKeyboardButton("⚠️ Yes, Delete All Students in Section", callback_data=f"adm_rdel_yes_{grade}_{stream}_{sec_code}")],
                [InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_section")],
            ]
            await edit_or_send(
                update,
                f"⚠️ Confirm Delete All Roster\n\nThis will delete ALL registered students and their 4-digit codes in Grade {grade} Section {sec_code}.",
                InlineKeyboardMarkup(kb),
            )

        elif data.startswith("adm_rdel_yes_"):
            parts = data.split("_")
            grade, stream, sec_code = parts[3], parts[4], parts[5]
            db_delete(f"{get_section_db_path(grade, stream, sec_code)}/students")
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_section")]]
            await edit_or_send(
                update,
                f"✅ All registered students in Grade {grade} Section {sec_code} have been deleted.",
                InlineKeyboardMarkup(kb),
            )

        # ==========================================
        # MANAGE RESULT CALLBACKS (WITH RBAC)
        # ==========================================
        elif data == "adm_result":
            await open_manage_result_menu(update, context)

        # --- Teacher Subject Release / Delete All Subject ---
        elif data.startswith("adm_restch_rel_"):
            parts = data.split("_")
            grade, stream, sec_code, sub_code = parts[3], parts[4], parts[5], parts[6]
            if not can_user_edit_subject(update.effective_user, grade, stream, sec_code, sub_code):
                await query.answer("⛔ Access Denied.", show_alert=True)
                return
            res_sec = ensure_result_section_initialized(grade, stream, sec_code)
            subj_rel = res_sec.get("subject_released") if isinstance(res_sec.get("subject_released"), dict) else {}
            is_rel = bool(subj_rel.get(sub_code, True))
            kb = [
                [InlineKeyboardButton("🔒 Hide This Subject" if is_rel else "🔓 Release This Subject", callback_data=f"adm_restch_tog_{grade}_{stream}_{sec_code}_{sub_code}")],
                [InlineKeyboardButton(f"🗑 Delete All {SUBJECT_NAME_MAP.get(sub_code, sub_code.upper())} Scores", callback_data=f"adm_restch_del_{grade}_{stream}_{sec_code}_{sub_code}")],
                [InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_result")],
            ]
            await edit_or_send(
                update,
                f"{subject_label_with_emoji(sub_code)} — Grade {grade} Sec {sec_code}\nVisible to Students: {'YES' if is_rel else 'HIDDEN'}",
                InlineKeyboardMarkup(kb),
            )

        elif data.startswith("adm_restch_tog_"):
            parts = data.split("_")
            grade, stream, sec_code, sub_code = parts[3], parts[4], parts[5], parts[6]
            if not can_user_edit_subject(update.effective_user, grade, stream, sec_code, sub_code):
                await query.answer("⛔ Access Denied.", show_alert=True)
                return
            res_sec = ensure_result_section_initialized(grade, stream, sec_code)
            subj_rel = res_sec.get("subject_released") if isinstance(res_sec.get("subject_released"), dict) else {}
            new_rel = not bool(subj_rel.get(sub_code, True))
            res_path = get_result_section_db_path(grade, stream, sec_code)
            db_patch(f"{res_path}/subject_released", {sub_code: new_rel})
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_restch_rel_{grade}_{stream}_{sec_code}_{sub_code}")]]
            await edit_or_send(update, f"✅ Subject visibility set to: {'Released' if new_rel else 'Hidden'}.", InlineKeyboardMarkup(kb))

        elif data.startswith("adm_restch_del_"):
            parts = data.split("_")
            grade, stream, sec_code, sub_code = parts[3], parts[4], parts[5], parts[6]
            if not can_user_edit_subject(update.effective_user, grade, stream, sec_code, sub_code):
                await query.answer("⛔ Access Denied.", show_alert=True)
                return
            kb = [
                [InlineKeyboardButton("⚠️ Yes, Delete ALL My Subject Scores", callback_data=f"adm_restch_delyes_{grade}_{stream}_{sec_code}_{sub_code}")],
                [InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_restch_rel_{grade}_{stream}_{sec_code}_{sub_code}")],
            ]
            await edit_or_send(
                update,
                f"⚠️ Are you sure you want to delete ALL {subject_label_with_emoji(sub_code)} scores in Grade {grade} Section {sec_code}?",
                InlineKeyboardMarkup(kb),
            )

        elif data.startswith("adm_restch_delyes_"):
            parts = data.split("_")
            grade, stream, sec_code, sub_code = parts[3], parts[4], parts[5], parts[6]
            if not can_user_edit_subject(update.effective_user, grade, stream, sec_code, sub_code):
                await query.answer("⛔ Access Denied.", show_alert=True)
                return
            res_path = get_result_section_db_path(grade, stream, sec_code)
            db_delete(f"{res_path}/subject_exams/{sub_code}")
            db_delete(f"{res_path}/subjects/{sub_code}")
            res_students = db_get(f"{res_path}/students") or {}
            if isinstance(res_students, dict):
                for code_k, stu_v in res_students.items():
                    if not isinstance(stu_v, dict):
                        continue
                    stu_copy = dict(stu_v)
                    subjs = dict(stu_copy.get("subjects") if isinstance(stu_copy.get("subjects"), dict) else {})
                    subjs.pop(sub_code, None)
                    stu_copy["subjects"] = subjs
                    recompute_student_average_from_subjects(stu_copy)
                    db_put(f"{res_path}/students/{code_k}", stu_copy)
            build_auto_roster_from_subjects(grade, stream, sec_code)
            recompute_and_sync_top_lists()
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_result")]]
            await edit_or_send(update, f"✅ All {subject_label_with_emoji(sub_code)} scores in Section {sec_code} deleted.", InlineKeyboardMarkup(kb))

        # --- Homeroom Delete Roster (Without Deleting Each Subject) ---
        elif data.startswith("adm_resdel_rost_"):
            parts = data.split("_")
            grade, stream, sec_code = parts[3], parts[4], parts[5]
            if not can_user_manage_section(update.effective_user, grade, stream, sec_code):
                await query.answer("⛔ Access Denied.", show_alert=True)
                return
            kb = [
                [InlineKeyboardButton("⚠️ Yes, Clear Roster Sync", callback_data=f"adm_resdel_rostyes_{grade}_{stream}_{sec_code}")],
                [InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_result")],
            ]
            await edit_or_send(
                update,
                f"⚠️ Clear Roster for Grade {grade} Section {sec_code}?\n(Subject teacher assessment scores will be preserved.)",
                InlineKeyboardMarkup(kb),
            )

        elif data.startswith("adm_resdel_rostyes_"):
            parts = data.split("_")
            grade, stream, sec_code = parts[3], parts[4], parts[5]
            if not can_user_manage_section(update.effective_user, grade, stream, sec_code):
                await query.answer("⛔ Access Denied.", show_alert=True)
                return
            res_path = get_result_section_db_path(grade, stream, sec_code)
            res_students = db_get(f"{res_path}/students") or {}
            if isinstance(res_students, dict):
                for code_k, stu_v in res_students.items():
                    if not isinstance(stu_v, dict):
                        continue
                    stu_copy = dict(stu_v)
                    subjs = dict(stu_copy.get("subjects") if isinstance(stu_copy.get("subjects"), dict) else {})
                    kept_subjs = {}
                    for sk, sv in subjs.items():
                        if isinstance(sv, dict) and isinstance(sv.get("assessments"), dict) and sv["assessments"]:
                            kept_subjs[sk] = sv
                    stu_copy["subjects"] = kept_subjs
                    recompute_student_average_from_subjects(stu_copy)
                    db_put(f"{res_path}/students/{code_k}", stu_copy)
            db_patch(res_path, {"roster_sync_status": "cleared"})
            recompute_and_sync_top_lists()
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_result")]]
            await edit_or_send(update, f"✅ Roster cleared for Grade {grade} Section {sec_code}.", InlineKeyboardMarkup(kb))

        # --- Add Result ---
        elif data == "adm_res_add":
            if get_user_role(update.effective_user) not in ("super_admin", "director"):
                await open_manage_result_menu(update, context)
                return
            clear_input_states(context)
            await edit_or_send(
                update,
                "➕ Add Result\n\nSelect Grade:",
                build_adm_grade_keyboard("adm_resadd_g", "adm_result"),
            )

        elif data.startswith("adm_resadd_g_"):
            grade = data.split("_")[3]
            if grade in ("11", "12"):
                await edit_or_send(
                    update,
                    f"➕ Add Result (Grade {grade})\n\nSelect Stream:",
                    build_adm_stream_keyboard("adm_resadd_st", grade, "adm_res_add"),
                )
            else:
                await show_adm_section_picker(
                    update,
                    context,
                    action_prefix="adm_resadd_sec",
                    grade=grade,
                    stream="general",
                    back_cb="adm_res_add",
                    prompt_title=f"➕ Add Result — Grade {grade}\n\nSelect Section:",
                )

        elif data.startswith("adm_resadd_st_"):
            parts = data.split("_")
            grade, stream = parts[3], parts[4]
            await show_adm_section_picker(
                update,
                context,
                action_prefix="adm_resadd_sec",
                grade=grade,
                stream=stream,
                back_cb=f"adm_resadd_g_{grade}",
                prompt_title=f"➕ Add Result — Grade {grade} ({stream_display_label(grade, stream)})\n\nSelect Section:",
            )

        elif data.startswith("adm_resadd_sec_"):
            parts = data.split("_")
            grade, stream, sec_code = parts[3], parts[4], parts[5]
            clear_input_states(context)
            st_label = f" ({stream_display_label(grade, stream)})" if grade in ("11", "12") else ""
            back_cb = f"adm_resadd_st_{grade}_{stream}" if grade in ("11", "12") else f"adm_resadd_g_{grade}"
            kb: list[list[InlineKeyboardButton]] = []
            if can_user_manage_section(update.effective_user, grade, stream, sec_code):
                kb.append([InlineKeyboardButton("📄 Upload Roster File (.xlsx / .csv)", callback_data=f"adm_resfile_{grade}_{stream}_{sec_code}")])
            if get_user_role(update.effective_user) != "homeroom":
                kb.append([InlineKeyboardButton("📘 Each Subject (By File)", callback_data=f"adm_reseach_{grade}_{stream}_{sec_code}")])
            kb.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data=back_cb)])
            await edit_or_send(
                update,
                f"➕ Add Result — Grade {grade}{st_label} • Section {sec_code}\n\nChoose how to enter results:",
                InlineKeyboardMarkup(kb),
            )

        elif data.startswith("adm_resfile_"):
            parts = data.split("_")
            grade, stream, sec_code = parts[2], parts[3], parts[4]
            if not can_user_manage_section(update.effective_user, grade, stream, sec_code):
                await query.answer("⛔ You do not have permission to upload roster for this section.", show_alert=True)
                return
            clear_input_states(context)
            context.user_data["adm_state"] = {
                "action": "upload_result_file",
                "grade": grade,
                "stream": stream,
                "section": sec_code,
            }
            back_cb = "adm_result" if get_user_role(update.effective_user) == "homeroom" else f"adm_resadd_sec_{grade}_{stream}_{sec_code}"
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=back_cb)]]
            await edit_or_send(
                update,
                f"📄 Upload Roster File — Grade {grade} Section {sec_code}\n\n"
                "Send the .xlsx or .csv roster file now. The bot will match student full names against registered students, "
                "cross-check against Each Subject totals, and report any differences or missing students.",
                InlineKeyboardMarkup(kb),
            )

        elif data.startswith("adm_reseach_"):
            parts = data.split("_")
            grade, stream, sec_code = parts[2], parts[3], parts[4]
            if get_user_role(update.effective_user) == "homeroom":
                await query.answer("⛔ Homeroom cannot edit Each Subject scores.", show_alert=True)
                return
            subjects = get_subjects_for_grade_stream(grade, stream)
            kb = [
                [InlineKeyboardButton(subject_label_with_emoji(s_code), callback_data=f"adm_ressub_{grade}_{stream}_{sec_code}_{s_code}")]
                for _, s_code in subjects
                if can_user_edit_subject(update.effective_user, grade, stream, sec_code, s_code)
            ]
            if not kb:
                await query.answer("⛔ No subjects assigned to you for this grade/section.", show_alert=True)
                return
            kb.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_resadd_sec_{grade}_{stream}_{sec_code}")])
            await edit_or_send(
                update,
                f"📘 Each Subject (By File) — Grade {grade} Section {sec_code}\n\nSelect Subject:",
                InlineKeyboardMarkup(kb),
            )

        elif data.startswith("adm_ressub_"):
            parts = data.split("_")
            grade, stream, sec_code, sub_code = parts[2], parts[3], parts[4], parts[5]
            if not can_user_edit_subject(update.effective_user, grade, stream, sec_code, sub_code):
                await query.answer("⛔ You are not authorized for this subject/section.", show_alert=True)
                return
            clear_input_states(context)
            context.user_data["adm_state"] = {
                "action": "each_subject_file_upload",
                "grade": grade,
                "stream": stream,
                "section": sec_code,
                "subject": sub_code,
            }
            s_name = subject_label_with_emoji(sub_code)
            back_cb = "adm_result" if get_user_role(update.effective_user) == "teacher" else f"adm_reseach_{grade}_{stream}_{sec_code}"
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=back_cb)]]
            await edit_or_send(
                update,
                f"📄 {s_name} Score File — Grade {grade} Section {sec_code}\n\n"
                "Send the .xlsx or .csv file for this subject. The bot will read the top mark columns "
                "and ask you to enter their exam titles IN ORDER.",
                InlineKeyboardMarkup(kb),
            )

        # --- Edit Result ---
        elif data == "adm_res_edit":
            if get_user_role(update.effective_user) not in ("super_admin", "director"):
                await open_manage_result_menu(update, context)
                return
            clear_input_states(context)
            await edit_or_send(
                update,
                "✏️ Edit Result\n\nSelect Grade:",
                build_adm_grade_keyboard("adm_resedit_g", "adm_result"),
            )

        elif data.startswith("adm_resedit_g_"):
            grade = data.split("_")[3]
            if grade in ("11", "12"):
                await edit_or_send(
                    update,
                    f"✏️ Edit Result (Grade {grade})\n\nSelect Stream:",
                    build_adm_stream_keyboard("adm_resedit_st", grade, "adm_res_edit"),
                )
            else:
                await show_adm_section_picker(
                    update,
                    context,
                    action_prefix="adm_resedit_sec",
                    grade=grade,
                    stream="general",
                    back_cb="adm_res_edit",
                    prompt_title=f"✏️ Edit Result — Grade {grade}\n\nSelect Section:",
                )

        elif data.startswith("adm_resedit_st_"):
            parts = data.split("_")
            grade, stream = parts[3], parts[4]
            await show_adm_section_picker(
                update,
                context,
                action_prefix="adm_resedit_sec",
                grade=grade,
                stream=stream,
                back_cb=f"adm_resedit_g_{grade}",
                prompt_title=f"✏️ Edit Result — Grade {grade} ({stream_display_label(grade, stream)})\n\nSelect Section:",
            )

        elif data.startswith("adm_resedit_sec_"):
            parts = data.split("_")
            grade, stream, sec_code = parts[3], parts[4], parts[5]
            clear_input_states(context)
            context.user_data["adm_state"] = {
                "action": "edit_result_search",
                "grade": grade,
                "stream": stream,
                "section": sec_code,
            }
            role = get_user_role(update.effective_user)
            back_cb = "adm_result" if role == "homeroom" else "adm_res_edit"
            kb: list[list[InlineKeyboardButton]] = []
            if role != "homeroom":
                kb.append([InlineKeyboardButton("📘 By Subject & Exam Title", callback_data=f"adm_resed_subpick_{grade}_{stream}_{sec_code}")])
            kb.append([InlineKeyboardButton("📋 All Students (List All)", callback_data=f"adm_resed_allstu_{grade}_{stream}_{sec_code}")])
            kb.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data=back_cb)])
            await edit_or_send(
                update,
                f"✏️ Edit Result — Grade {grade} Section {sec_code}\n\n"
                "🔍 Type a student name or 4-digit code to search, or choose an option below:",
                InlineKeyboardMarkup(kb),
            )

        elif data.startswith("adm_resed_subpick_"):
            parts = data.split("_")
            grade, stream, sec_code = parts[3], parts[4], parts[5]
            if get_user_role(update.effective_user) == "homeroom":
                await query.answer("⛔ Homeroom cannot edit Each Subject scores.", show_alert=True)
                return
            subjects = get_subjects_for_grade_stream(grade, stream)
            kb = [
                [InlineKeyboardButton(subject_label_with_emoji(s_code), callback_data=f"adm_resed_titles_{grade}_{stream}_{sec_code}_{s_code}")]
                for _, s_code in subjects
                if can_user_edit_subject(update.effective_user, grade, stream, sec_code, s_code)
            ]
            kb.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_resedit_sec_{grade}_{stream}_{sec_code}")])
            await edit_or_send(update, f"📘 Select Subject to Edit — Section {sec_code}:", InlineKeyboardMarkup(kb))

        elif data.startswith("adm_resed_titles_"):
            parts = data.split("_")
            grade, stream, sec_code, sub_code = parts[3], parts[4], parts[5], parts[6]
            if not can_user_edit_subject(update.effective_user, grade, stream, sec_code, sub_code):
                await query.answer("⛔ You are not authorized for this subject/section.", show_alert=True)
                return
            res_path = get_result_section_db_path(grade, stream, sec_code)
            exam_cat = db_get(f"{res_path}/subject_exams/{sub_code}") or {}

            res_sec = ensure_result_section_initialized(grade, stream, sec_code)
            res_students = res_sec.get("students") if isinstance(res_sec.get("students"), dict) else {}
            title_items: dict[str, str] = {}
            if isinstance(exam_cat, dict):
                for tk, tv in exam_cat.items():
                    if isinstance(tv, dict) and tv.get("title"):
                        title_items[str(tk)] = str(tv["title"])

            for _, stu_obj in res_students.items():
                if not isinstance(stu_obj, dict):
                    continue
                s_entry = (stu_obj.get("subjects") or {}).get(sub_code)
                if isinstance(s_entry, dict):
                    assessments = s_entry.get("assessments")
                    if isinstance(assessments, dict):
                        for ak, aobj in assessments.items():
                            if isinstance(aobj, dict):
                                t_lbl = str(aobj.get("exam") or ak)
                                title_items.setdefault(_slugify_exam_key(t_lbl), t_lbl)
                    elif s_entry.get("exam"):
                        t_lbl = str(s_entry["exam"])
                        title_items.setdefault(_slugify_exam_key(t_lbl), t_lbl)

            s_name = subject_label_with_emoji(sub_code)
            kb: list[list[InlineKeyboardButton]] = []
            for t_key, t_label in title_items.items():
                kb.append([InlineKeyboardButton(f"📝 {t_label}", callback_data=f"adm_resed_tact_{grade}_{stream}_{sec_code}_{sub_code}_{t_key}")])

            kb.append([InlineKeyboardButton("📋 All Students in Subject", callback_data=f"adm_resed_suball_{grade}_{stream}_{sec_code}_{sub_code}")])
            back_cb = "adm_result" if get_user_role(update.effective_user) == "teacher" else f"adm_resed_subpick_{grade}_{stream}_{sec_code}"
            kb.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data=back_cb)])
            await edit_or_send(update, f"📝 {s_name} — Select Exam Title:", InlineKeyboardMarkup(kb))

        elif data.startswith("adm_resed_tact_"):
            parts = data.split("_")
            grade, stream, sec_code, sub_code, t_key = parts[3], parts[4], parts[5], parts[6], parts[7]
            res_path = get_result_section_db_path(grade, stream, sec_code)
            exam_cat = db_get(f"{res_path}/subject_exams/{sub_code}") or {}
            t_label = (exam_cat.get(t_key) or {}).get("title") if isinstance(exam_cat, dict) else t_key
            t_label = t_label or t_key

            kb = [
                [InlineKeyboardButton("📋 All Students (List All)", callback_data=f"adm_resed_tlist_{grade}_{stream}_{sec_code}_{sub_code}_{t_key}")],
                [InlineKeyboardButton("✏️ Edit Exam Title", callback_data=f"adm_resed_trename_{grade}_{stream}_{sec_code}_{sub_code}_{t_key}")],
                [InlineKeyboardButton("🗑 Delete Title & Scores", callback_data=f"adm_resed_tdelask_{grade}_{stream}_{sec_code}_{sub_code}_{t_key}")],
                [InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_resed_titles_{grade}_{stream}_{sec_code}_{sub_code}")],
            ]
            await edit_or_send(
                update,
                f"📝 {subject_label_with_emoji(sub_code)} — Title: {t_label}\n\nChoose action:",
                InlineKeyboardMarkup(kb),
            )

        elif data.startswith("adm_resed_tdelask_"):
            parts = data.split("_")
            grade, stream, sec_code, sub_code, t_key = parts[3], parts[4], parts[5], parts[6], parts[7]
            res_path = get_result_section_db_path(grade, stream, sec_code)
            exam_cat = db_get(f"{res_path}/subject_exams/{sub_code}") or {}
            t_label = (exam_cat.get(t_key) or {}).get("title") if isinstance(exam_cat, dict) else t_key
            t_label = t_label or t_key

            kb = [
                [InlineKeyboardButton("⚠️ Yes, Delete Title & All Its Scores", callback_data=f"adm_resed_tdelyes_{grade}_{stream}_{sec_code}_{sub_code}_{t_key}")],
                [InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_resed_tact_{grade}_{stream}_{sec_code}_{sub_code}_{t_key}")],
            ]
            await edit_or_send(
                update,
                f"⚠️ Confirm Delete Title & Scores\n\nThis will delete exam title '{t_label}' and ALL student scores recorded under it for {subject_label_with_emoji(sub_code)} (Section {sec_code}).",
                InlineKeyboardMarkup(kb),
            )

        elif data.startswith("adm_resed_tdelyes_"):
            parts = data.split("_")
            grade, stream, sec_code, sub_code, t_key = parts[3], parts[4], parts[5], parts[6], parts[7]
            res_path = get_result_section_db_path(grade, stream, sec_code)

            db_delete(f"{res_path}/subject_exams/{sub_code}/{t_key}")

            res_students = db_get(f"{res_path}/students") or {}
            if isinstance(res_students, dict):
                for code_k, stu_v in res_students.items():
                    if not isinstance(stu_v, dict):
                        continue
                    stu_copy = dict(stu_v)
                    subjs = dict(stu_copy.get("subjects") if isinstance(stu_copy.get("subjects"), dict) else {})
                    s_entry = subjs.get(sub_code)
                    if isinstance(s_entry, dict):
                        s_copy = dict(s_entry)
                        assessments = dict(s_copy.get("assessments") if isinstance(s_copy.get("assessments"), dict) else {})
                        assessments.pop(t_key, None)
                        s_copy["assessments"] = assessments
                        remaining_vals = [float(a["score"]) for a in assessments.values() if isinstance(a, dict) and isinstance(a.get("score"), (int, float))]
                        if remaining_vals:
                            s_copy["score"] = round(sum(remaining_vals), 2)
                            s_copy["exam"] = ", ".join(str(a.get("exam", "")) for a in assessments.values() if isinstance(a, dict))
                            subjs[sub_code] = s_copy
                        elif _slugify_exam_key(str(s_copy.get("exam", ""))) == t_key:
                            subjs.pop(sub_code, None)
                        else:
                            s_copy.pop("score", None)
                            subjs[sub_code] = s_copy
                    stu_copy["subjects"] = subjs
                    recompute_student_average_from_subjects(stu_copy)
                    db_put(f"{res_path}/students/{code_k}", stu_copy)

            build_auto_roster_from_subjects(grade, stream, sec_code)
            recompute_and_sync_top_lists()
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_resed_titles_{grade}_{stream}_{sec_code}_{sub_code}")]]
            await edit_or_send(update, "✅ Exam title and all its recorded scores have been deleted.", InlineKeyboardMarkup(kb))

        elif data.startswith("adm_resed_tlist_"):
            parts = data.split("_")
            grade, stream, sec_code, sub_code, t_key = parts[3], parts[4], parts[5], parts[6], parts[7]
            res_sec = ensure_result_section_initialized(grade, stream, sec_code)
            res_students = res_sec.get("students") if isinstance(res_sec.get("students"), dict) else {}
            res_path = get_result_section_db_path(grade, stream, sec_code)
            exam_cat = db_get(f"{res_path}/subject_exams/{sub_code}") or {}
            t_label = (exam_cat.get(t_key) or {}).get("title") if isinstance(exam_cat, dict) else t_key

            sorted_stus = sorted(
                [(str(k), v) for k, v in res_students.items() if isinstance(v, dict)],
                key=lambda pair: normalize_student_name(pair[1].get("name", "")),
            )

            kb: list[list[InlineKeyboardButton]] = []
            for code_k, stu_v in sorted_stus:
                s_entry = (stu_v.get("subjects") or {}).get(sub_code)
                sc_display = "—"
                if isinstance(s_entry, dict):
                    assessments = s_entry.get("assessments")
                    if isinstance(assessments, dict) and t_key in assessments and isinstance(assessments[t_key], dict):
                        sc_display = str(assessments[t_key].get("score", "—"))
                    elif _slugify_exam_key(str(s_entry.get("exam", ""))) == t_key and s_entry.get("score") is not None:
                        sc_display = str(s_entry["score"])
                lbl = f"{stu_v.get('name')}: {sc_display}"
                kb.append([InlineKeyboardButton(lbl[:64], callback_data=f"adm_resed_tset_{grade}_{stream}_{sec_code}_{sub_code}_{t_key}_{code_k}")])

            kb.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_resed_tact_{grade}_{stream}_{sec_code}_{sub_code}_{t_key}")])
            await edit_or_send(
                update,
                f"📋 All Students — {t_label} ({len(sorted_stus)})\nTap a student to edit score:",
                InlineKeyboardMarkup(kb),
            )

        elif data.startswith("adm_resed_tset_"):
            parts = data.split("_")
            grade, stream, sec_code, sub_code, t_key, stu_code = parts[3], parts[4], parts[5], parts[6], parts[7], parts[8]
            res_sec = ensure_result_section_initialized(grade, stream, sec_code)
            stu_obj = (res_sec.get("students") or {}).get(stu_code) or {}
            stu_name = stu_obj.get("name", "Student")
            res_path = get_result_section_db_path(grade, stream, sec_code)
            exam_cat = db_get(f"{res_path}/subject_exams/{sub_code}") or {}
            t_label = (exam_cat.get(t_key) or {}).get("title") if isinstance(exam_cat, dict) else t_key

            clear_input_states(context)
            context.user_data["adm_state"] = {
                "action": "edit_title_student_score",
                "grade": grade,
                "stream": stream,
                "section": sec_code,
                "subject": sub_code,
                "title_key": t_key,
                "title_label": t_label,
                "student_code": stu_code,
                "student_name": stu_name,
            }
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_resed_tlist_{grade}_{stream}_{sec_code}_{sub_code}_{t_key}")]]
            await edit_or_send(
                update,
                f"✍️ {stu_name} ({stu_code})\nTitle: {t_label}\n\nEnter new score (or 'delete' to remove):",
                InlineKeyboardMarkup(kb),
            )

        elif data.startswith("adm_resed_trename_"):
            parts = data.split("_")
            grade, stream, sec_code, sub_code, t_key = parts[3], parts[4], parts[5], parts[6], parts[7]
            clear_input_states(context)
            context.user_data["adm_state"] = {
                "action": "rename_exam_title",
                "grade": grade,
                "stream": stream,
                "section": sec_code,
                "subject": sub_code,
                "title_key": t_key,
            }
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_resed_tact_{grade}_{stream}_{sec_code}_{sub_code}_{t_key}")]]
            await edit_or_send(update, "✍️ Enter the new exam title:", InlineKeyboardMarkup(kb))

        elif data.startswith("adm_resed_suball_"):
            parts = data.split("_")
            grade, stream, sec_code, sub_code = parts[3], parts[4], parts[5], parts[6]
            res_sec = ensure_result_section_initialized(grade, stream, sec_code)
            res_students = res_sec.get("students") if isinstance(res_sec.get("students"), dict) else {}
            sorted_stus = sorted(
                [(str(k), v) for k, v in res_students.items() if isinstance(v, dict)],
                key=lambda pair: normalize_student_name(pair[1].get("name", "")),
            )
            kb: list[list[InlineKeyboardButton]] = []
            for code_k, stu_v in sorted_stus:
                s_entry = (stu_v.get("subjects") or {}).get(sub_code)
                tot_sc = _extract_subject_total(s_entry)
                sc_str = str(tot_sc) if tot_sc is not None else "—"
                lbl = f"{stu_v.get('name')}: {sc_str}"
                kb.append([InlineKeyboardButton(lbl[:64], callback_data=f"adm_resedsub_{grade}_{stream}_{sec_code}_{code_k}_{sub_code}")])
            kb.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_resed_titles_{grade}_{stream}_{sec_code}_{sub_code}")])
            await edit_or_send(
                update,
                f"📋 All Students in {subject_label_with_emoji(sub_code)} ({len(sorted_stus)}):",
                InlineKeyboardMarkup(kb),
            )

        elif data.startswith("adm_resed_allstu_"):
            parts = data.split("_")
            grade, stream, sec_code = parts[3], parts[4], parts[5]
            res_sec = ensure_result_section_initialized(grade, stream, sec_code)
            res_students = res_sec.get("students") if isinstance(res_sec.get("students"), dict) else {}
            sorted_stus = sorted(
                [(str(k), v) for k, v in res_students.items() if isinstance(v, dict)],
                key=lambda pair: normalize_student_name(pair[1].get("name", "")),
            )
            kb: list[list[InlineKeyboardButton]] = []
            for code_k, stu_v in sorted_stus:
                avg_str = str(stu_v.get("average")) if stu_v.get("average") is not None else "—"
                lbl = f"{stu_v.get('name')} (Avg: {avg_str})"
                kb.append([InlineKeyboardButton(lbl[:64], callback_data=f"adm_resedstu_{grade}_{stream}_{sec_code}_{code_k}")])
            kb.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_resedit_sec_{grade}_{stream}_{sec_code}")])
            await edit_or_send(update, f"📋 All Students — Grade {grade} Section {sec_code} ({len(sorted_stus)}):", InlineKeyboardMarkup(kb))

        elif data.startswith("adm_resedstu_"):
            parts = data.split("_")
            grade, stream, sec_code, stu_code = parts[2], parts[3], parts[4], parts[5]
            res_sec = ensure_result_section_initialized(grade, stream, sec_code)
            stu_obj = (res_sec.get("students") or {}).get(stu_code) or {}
            stu_name = stu_obj.get("name", "Student")
            subjs = stu_obj.get("subjects") if isinstance(stu_obj.get("subjects"), dict) else {}

            lines = [f"👤 {stu_name} ({stu_code}) — Grade {grade} Sec {sec_code}", f"Average: {stu_obj.get('average', 'N/A')}", ""]
            kb: list[list[InlineKeyboardButton]] = []
            for s_code, s_val in subjs.items():
                s_label = subject_label_with_emoji(s_code)
                tot_sc = _extract_subject_total(s_val)
                lines.append(f"• {s_label}: {tot_sc if tot_sc is not None else 'N/A'}")
                if can_user_edit_subject(update.effective_user, grade, stream, sec_code, s_code) or (
                    get_user_role(update.effective_user) == "homeroom" and isinstance(s_val, dict) and not s_val.get("assessments")
                ):
                    kb.append([InlineKeyboardButton(f"✏️ Edit {SUBJECT_NAME_MAP.get(s_code, s_code.upper())}", callback_data=f"adm_resedsub_{grade}_{stream}_{sec_code}_{stu_code}_{s_code}")])

            if get_user_role(update.effective_user) in ("super_admin", "director"):
                kb.append([InlineKeyboardButton("🗑 Clear Student Results", callback_data=f"adm_resclrstu_{grade}_{stream}_{sec_code}_{stu_code}")])
            kb.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_resedit_sec_{grade}_{stream}_{sec_code}")])
            await edit_or_send(update, "\n".join(lines), InlineKeyboardMarkup(kb))

        elif data.startswith("adm_resedsub_"):
            parts = data.split("_")
            grade, stream, sec_code, stu_code, sub_code = parts[2], parts[3], parts[4], parts[5], parts[6]
            role = get_user_role(update.effective_user)
            if role == "homeroom":
                res_sec = ensure_result_section_initialized(grade, stream, sec_code)
                s_val = ((res_sec.get("students") or {}).get(stu_code) or {}).get("subjects", {}).get(sub_code)
                if isinstance(s_val, dict) and s_val.get("assessments"):
                    await query.answer("⛔ Homeroom cannot edit Each Subject teacher scores.", show_alert=True)
                    return
            elif not can_user_edit_subject(update.effective_user, grade, stream, sec_code, sub_code):
                await query.answer("⛔ You are not authorized for this subject/section.", show_alert=True)
                return

            clear_input_states(context)
            context.user_data["adm_state"] = {
                "action": "edit_student_subject_score",
                "grade": grade,
                "stream": stream,
                "section": sec_code,
                "student_code": stu_code,
                "subject": sub_code,
            }
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_resedstu_{grade}_{stream}_{sec_code}_{stu_code}")]]
            await edit_or_send(
                update,
                f"✍️ Enter new score for {subject_label_with_emoji(sub_code)} (or type 'delete' to remove this subject score):",
                InlineKeyboardMarkup(kb),
            )

        elif data.startswith("adm_resclrstu_"):
            parts = data.split("_")
            grade, stream, sec_code, stu_code = parts[2], parts[3], parts[4], parts[5]
            if get_user_role(update.effective_user) not in ("super_admin", "director"):
                await query.answer("⛔ Access Denied.", show_alert=True)
                return
            db_patch(
                f"{get_result_section_db_path(grade, stream, sec_code)}/students/{stu_code}",
                {"subjects": {}, "average": None},
            )
            build_auto_roster_from_subjects(grade, stream, sec_code)
            recompute_and_sync_top_lists()
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_resedstu_{grade}_{stream}_{sec_code}_{stu_code}")]]
            await edit_or_send(update, "✅ Student's subject results cleared.", InlineKeyboardMarkup(kb))

        # --- Release / Close Status ---
        elif data == "adm_res_status":
            if get_user_role(update.effective_user) not in ("super_admin", "director"):
                await open_manage_result_menu(update, context)
                return
            clear_input_states(context)
            meta = db_get("/school_results/meta") or {}
            all_closed = bool(meta.get("all_closed", False))
            kb = [
                [InlineKeyboardButton("🔒 Manage Section Release / Close", callback_data="adm_resst_secmenu")],
                [InlineKeyboardButton("🏆 Manage Grade / Stream Close", callback_data="adm_resst_grademenu")],
                [
                    InlineKeyboardButton(
                        f"{'🔓 Reopen All' if all_closed else '🔒 Close All (Enable Top in All)'}",
                        callback_data="adm_resst_toggleall",
                    )
                ],
                [InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_result")],
            ]
            await edit_or_send(
                update,
                f"🔓 Release / 🔒 Close Controls\n\nSchool-wide All Closed: {'YES' if all_closed else 'NO'}",
                InlineKeyboardMarkup(kb),
            )

        elif data == "adm_resst_toggleall":
            if get_user_role(update.effective_user) not in ("super_admin", "director"):
                await query.answer("⛔ Access Denied.", show_alert=True)
                return
            meta = db_get("/school_results/meta") or {}
            new_val = not bool(meta.get("all_closed", False))
            db_patch("/school_results/meta", {"all_closed": new_val})
            recompute_and_sync_top_lists()
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_res_status")]]
            await edit_or_send(
                update,
                f"✅ School-wide All Closed set to: {'YES (Top in All active)' if new_val else 'NO'}",
                InlineKeyboardMarkup(kb),
            )

        elif data == "adm_resst_grademenu":
            meta = db_get("/school_results/meta") or {}
            g_closed = meta.get("grades_closed") if isinstance(meta.get("grades_closed"), dict) else {}
            scopes = [
                ("9_general", "Grade 9"),
                ("10_general", "Grade 10"),
                ("11_nat", "Grade 11 (Natural)"),
                ("11_soc", "Grade 11 (Social)"),
                ("12_nat", "Grade 12 (Natural)"),
                ("12_soc", "Grade 12 (Social)"),
            ]
            kb = []
            for gs_key, lbl in scopes:
                is_c = bool(g_closed.get(gs_key, False))
                kb.append([InlineKeyboardButton(f"{lbl}: {'🔒 Closed' if is_c else '🔓 Open'}", callback_data=f"adm_resst_toggleg_{gs_key}")])
            kb.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_res_status")])
            await edit_or_send(update, "🏆 Grade / Stream Close Controls (enables Top in Grade when closed):", InlineKeyboardMarkup(kb))

        elif data.startswith("adm_resst_toggleg_"):
            gs_key = data.split("_", 3)[3]
            meta = db_get("/school_results/meta") or {}
            g_closed = meta.get("grades_closed") if isinstance(meta.get("grades_closed"), dict) else {}
            new_c = not bool(g_closed.get(gs_key, False))
            db_patch("/school_results/meta/grades_closed", {gs_key: new_c})
            recompute_and_sync_top_lists()
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_resst_grademenu")]]
            await edit_or_send(update, f"✅ {gs_key.replace('_', ' ').title()} closed status set to: {'Closed' if new_c else 'Open'}.", InlineKeyboardMarkup(kb))

        elif data == "adm_resst_secmenu":
            await edit_or_send(
                update,
                "🔒 Section Release / Close\n\nSelect Grade:",
                build_adm_grade_keyboard("adm_resst_g", "adm_res_status"),
            )

        elif data.startswith("adm_resst_g_"):
            grade = data.split("_")[3]
            if grade in ("11", "12"):
                await edit_or_send(
                    update,
                    f"🔒 Section Status (Grade {grade})\n\nSelect Stream:",
                    build_adm_stream_keyboard("adm_resst_st", grade, "adm_resst_secmenu"),
                )
            else:
                await show_adm_section_picker(
                    update,
                    context,
                    action_prefix="adm_resst_sec",
                    grade=grade,
                    stream="general",
                    back_cb="adm_resst_secmenu",
                    prompt_title=f"🔒 Section Status — Grade {grade}\n\nSelect Section:",
                )

        elif data.startswith("adm_resst_st_"):
            parts = data.split("_")
            grade, stream = parts[3], parts[4]
            await show_adm_section_picker(
                update,
                context,
                action_prefix="adm_resst_sec",
                grade=grade,
                stream=stream,
                back_cb=f"adm_resst_g_{grade}",
                prompt_title=f"🔒 Section Status — Grade {grade} ({stream_display_label(grade, stream)})\n\nSelect Section:",
            )

        elif data.startswith("adm_resst_sec_"):
            parts = data.split("_")
            grade, stream, sec_code = parts[3], parts[4], parts[5]
            if not can_user_manage_section(update.effective_user, grade, stream, sec_code):
                await query.answer("⛔ Access Denied.", show_alert=True)
                return
            res_sec = ensure_result_section_initialized(grade, stream, sec_code)
            rel_flag = bool(res_sec.get("released", False))
            clo_flag = bool(res_sec.get("closed", False))
            back_cb = "adm_result" if get_user_role(update.effective_user) == "homeroom" else "adm_res_status"
            kb = [
                [InlineKeyboardButton(f"{'🔒 Unrelease' if rel_flag else '🔓 Release Results'}", callback_data=f"adm_resst_rel_{grade}_{stream}_{sec_code}")],
                [InlineKeyboardButton(f"{'🔓 Reopen Section' if clo_flag else '🔒 Close Section (Top in Class & Rank)'}", callback_data=f"adm_resst_clo_{grade}_{stream}_{sec_code}")],
                [InlineKeyboardButton(TEXTS["btn_back"], callback_data=back_cb)],
            ]
            await edit_or_send(
                update,
                f"📌 Grade {grade} ({stream_display_label(grade, stream)}) — Section {sec_code}\n"
                f"Released: {'YES' if rel_flag else 'NO'}\n"
                f"Closed: {'YES' if clo_flag else 'NO'}",
                InlineKeyboardMarkup(kb),
            )

        elif data.startswith("adm_resst_rel_"):
            parts = data.split("_")
            grade, stream, sec_code = parts[3], parts[4], parts[5]
            if not can_user_manage_section(update.effective_user, grade, stream, sec_code):
                await query.answer("⛔ Access Denied.", show_alert=True)
                return
            res_sec = ensure_result_section_initialized(grade, stream, sec_code)
            new_rel = not bool(res_sec.get("released", False))
            db_patch(get_result_section_db_path(grade, stream, sec_code), {"released": new_rel})
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_resst_sec_{grade}_{stream}_{sec_code}")]]
            await edit_or_send(update, f"✅ Section {sec_code} released status: {'Released' if new_rel else 'Hidden'}.", InlineKeyboardMarkup(kb))

        elif data.startswith("adm_resst_clo_"):
            parts = data.split("_")
            grade, stream, sec_code = parts[3], parts[4], parts[5]
            if not can_user_manage_section(update.effective_user, grade, stream, sec_code):
                await query.answer("⛔ Access Denied.", show_alert=True)
                return
            res_sec = ensure_result_section_initialized(grade, stream, sec_code)
            new_clo = not bool(res_sec.get("closed", False))
            db_patch(get_result_section_db_path(grade, stream, sec_code), {"closed": new_clo})
            recompute_and_sync_top_lists()
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_resst_sec_{grade}_{stream}_{sec_code}")]]
            await edit_or_send(update, f"✅ Section {sec_code} closed status: {'Closed' if new_clo else 'Open'}.", InlineKeyboardMarkup(kb))

        # --- Delete All Results for a Section (Director / Super Admin only) ---
        elif data == "adm_res_delall_menu":
            if get_user_role(update.effective_user) not in ("super_admin", "director"):
                await query.answer("⛔ Only Director or Super Admin can delete all section results.", show_alert=True)
                return
            clear_input_states(context)
            await edit_or_send(
                update,
                "🗑 Delete All Results\n\nSelect Grade to delete a section's results:",
                build_adm_grade_keyboard("adm_resdel_g", "adm_result"),
            )

        elif data.startswith("adm_resdel_g_"):
            grade = data.split("_")[3]
            if grade in ("11", "12"):
                await edit_or_send(
                    update,
                    f"🗑 Delete All Results (Grade {grade})\n\nSelect Stream:",
                    build_adm_stream_keyboard("adm_resdel_st", grade, "adm_res_delall_menu"),
                )
            else:
                await show_adm_section_picker(
                    update,
                    context,
                    action_prefix="adm_resdel_sec",
                    grade=grade,
                    stream="general",
                    back_cb="adm_res_delall_menu",
                    prompt_title=f"🗑 Delete All Results — Grade {grade}\n\nSelect Section:",
                )

        elif data.startswith("adm_resdel_st_"):
            parts = data.split("_")
            grade, stream = parts[3], parts[4]
            await show_adm_section_picker(
                update,
                context,
                action_prefix="adm_resdel_sec",
                grade=grade,
                stream=stream,
                back_cb=f"adm_resdel_g_{grade}",
                prompt_title=f"🗑 Delete All Results — Grade {grade} ({stream_display_label(grade, stream)})\n\nSelect Section:",
            )

        elif data.startswith("adm_resdel_sec_"):
            parts = data.split("_")
            grade, stream, sec_code = parts[3], parts[4], parts[5]
            kb = [
                [InlineKeyboardButton("⚠️ Yes, Delete All Section Results", callback_data=f"adm_resdel_yes_{grade}_{stream}_{sec_code}")],
                [InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_result")],
            ]
            await edit_or_send(
                update,
                f"⚠️ Confirm Delete All Results\n\nThis will delete all recorded results in Grade {grade} ({stream_display_label(grade, stream)}) Section {sec_code}.",
                InlineKeyboardMarkup(kb),
            )

        elif data.startswith("adm_resdel_yes_"):
            parts = data.split("_")
            grade, stream, sec_code = parts[3], parts[4], parts[5]
            db_delete(get_result_section_db_path(grade, stream, sec_code))
            recompute_and_sync_top_lists()
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_result")]]
            await edit_or_send(update, f"✅ All results for Grade {grade} Section {sec_code} have been deleted.", InlineKeyboardMarkup(kb))


# ==========================================
# 11. MEDIA / DOCUMENT & TEXT INPUT HANDLERS
# ==========================================
def _build_broadcast_reply_markup(cta_mode: str, is_channel: bool = False, bot_username: str = "") -> InlineKeyboardMarkup | None:
    if cta_mode not in ("quiz", "mock", "result", "support", "both", "qm"):
        return None
    buttons: list[list[InlineKeyboardButton]] = []
    if is_channel and bot_username:
        if cta_mode in ("quiz", "both", "qm"):
            buttons.append([InlineKeyboardButton("📝 Start Quiz", url=f"https://t.me/{bot_username}?start=quiz")])
        if cta_mode in ("mock", "qm"):
            buttons.append([InlineKeyboardButton("⏱️ Mock Exam", url=f"https://t.me/{bot_username}?start=mock")])
        if cta_mode in ("result", "both"):
            buttons.append([InlineKeyboardButton("📊 See Your Result", url=f"https://t.me/{bot_username}?start=result")])
        if cta_mode == "support":
            buttons.append([InlineKeyboardButton("💬 Give Feedback", url=f"https://t.me/{bot_username}?start=feedback")])
    else:
        if cta_mode in ("quiz", "both", "qm"):
            buttons.append([InlineKeyboardButton("📝 Start Quiz", callback_data="menu_quiz")])
        if cta_mode in ("mock", "qm"):
            buttons.append([InlineKeyboardButton("⏱️ Mock Exam", callback_data="menu_mock")])
        if cta_mode in ("result", "both"):
            buttons.append([InlineKeyboardButton("📊 See Your Result", callback_data="menu_result")])
        if cta_mode == "support":
            buttons.append([InlineKeyboardButton("💬 Give Feedback", callback_data="about_feedback")])
    return InlineKeyboardMarkup(buttons) if buttons else None


async def show_broadcast_draft_options(update: Update, context: ContextTypes.DEFAULT_TYPE):
    draft = context.user_data.get("bc_draft") or {}
    cta_mode = draft.get("cta_mode", "none")
    target_mode = draft.get("target_mode", "all")
    ch_count = len(get_all_broadcast_channels())

    cta_labels = {
        "none": "No Button",
        "quiz": "📝 Start Quiz",
        "mock": "⏱️ Mock Exam",
        "result": "📊 See Your Result",
        "support": "💬 Give Feedback",
        "both": "📝 Start Quiz + 📊 See Your Result",
        "qm": "📝 Start Quiz + ⏱️ Mock Exam",
    }
    tgt_labels = {
        "all": f"👥 Users + 📡 Channels/Groups ({ch_count})",
        "users": "👥 Bot Users Only",
        "channels": f"📡 Channels/Groups Only ({ch_count})",
    }

    def mark(val: str, current: str, label: str) -> str:
        return f"✅ {label}" if val == current else label

    kb = [
        [
            InlineKeyboardButton(mark("quiz", cta_mode, "📝 Start Quiz"), callback_data="adm_bc_cta_quiz"),
            InlineKeyboardButton(mark("mock", cta_mode, "⏱️ Mock Exam"), callback_data="adm_bc_cta_mock"),
        ],
        [
            InlineKeyboardButton(mark("result", cta_mode, "📊 See Result"), callback_data="adm_bc_cta_result"),
            InlineKeyboardButton(mark("support", cta_mode, "💬 Feedback"), callback_data="adm_bc_cta_support"),
        ],
        [
            InlineKeyboardButton(mark("qm", cta_mode, "📝 + ⏱️ Quiz & Mock"), callback_data="adm_bc_cta_qm"),
            InlineKeyboardButton(mark("both", cta_mode, "📝 + 📊 Quiz & Result"), callback_data="adm_bc_cta_both"),
        ],
        [
            InlineKeyboardButton(mark("none", cta_mode, "❌ No Button"), callback_data="adm_bc_cta_none"),
        ],
        [InlineKeyboardButton(mark("all", target_mode, f"👥 Users + 📡 Channels ({ch_count})"), callback_data="adm_bc_tgt_all")],
        [
            InlineKeyboardButton(mark("users", target_mode, "👥 Users Only"), callback_data="adm_bc_tgt_users"),
            InlineKeyboardButton(mark("channels", target_mode, "📡 Channels Only"), callback_data="adm_bc_tgt_channels"),
        ],
        [InlineKeyboardButton("🚀 Send Broadcast Now", callback_data="adm_bc_send_now")],
        [InlineKeyboardButton("❌ Cancel", callback_data="adm_broadcast")],
    ]
    preview = (draft.get("text") or "(Media without caption)")[:180]
    msg = (
        f"📢 Ready to Broadcast\n\n"
        f"Type: {str(draft.get('type', 'text')).upper()}\n"
        f"Button: {cta_labels.get(cta_mode, 'No Button')}\n"
        f"Target: {tgt_labels.get(target_mode, 'All')}\n\n"
        f"Preview:\n{preview}"
    )
    await edit_or_send(update, msg, InlineKeyboardMarkup(kb))


async def open_broadcast_channels_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not can_user_access_module(update.effective_user, "broadcast"):
        await edit_or_send(update, "⛔ Access Denied.", InlineKeyboardMarkup([[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_broadcast")]]))
        return
    clear_input_states(context)
    channels = get_all_broadcast_channels()
    kb: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton("➕ Add Channel / Group", callback_data="adm_bc_ch_add")],
    ]
    lines = ["📡 Connected Channels & Groups\n"]
    if not channels:
        lines.append("No channels or groups added yet. Make the bot Admin in a channel/group, then add its ID or @username.")
    else:
        for idx, ch in enumerate(channels, 1):
            src_tag = "Code" if ch["source"] == "code" else "Saved"
            lines.append(f"{idx}. {ch['title']} ({ch['id']}) [{src_tag}]")
            if ch["source"] == "firebase" and ch.get("fb_key"):
                kb.append([InlineKeyboardButton(f"🗑 Remove {ch['title'][:25]}", callback_data=f"adm_bc_ch_del_{ch['fb_key']}")])
    kb.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_broadcast")])
    await edit_or_send(update, "\n".join(lines), InlineKeyboardMarkup(kb))


async def _execute_rich_broadcast(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    msg_type: str,
    text_or_caption: str = "",
    file_id: str = "",
    cta_mode: str = "none",
    target_mode: str = "all",
):
    bot_users = db_get("/bot_users") or {}
    channels = get_all_broadcast_channels()
    bot_username = ""
    try:
        me = await context.bot.get_me()
        bot_username = me.username or ""
    except Exception:
        pass

    user_markup = _build_broadcast_reply_markup(cta_mode, is_channel=False, bot_username=bot_username)
    chan_markup = _build_broadcast_reply_markup(cta_mode, is_channel=True, bot_username=bot_username)

    sent_ok = 0
    sent_fail = 0
    chan_ok = 0
    chan_fail = 0
    sent_messages: dict[str, int] = {}

    if target_mode in ("all", "users") and isinstance(bot_users, dict):
        for uid_k in bot_users.keys():
            try:
                uid_int = int(uid_k)
                if msg_type == "text":
                    sent_msg = await context.bot.send_message(chat_id=uid_int, text=f"📢 Announcement:\n\n{text_or_caption}", reply_markup=user_markup)
                elif msg_type == "photo":
                    sent_msg = await context.bot.send_photo(chat_id=uid_int, photo=file_id, caption=text_or_caption or None, reply_markup=user_markup)
                elif msg_type == "document":
                    sent_msg = await context.bot.send_document(chat_id=uid_int, document=file_id, caption=text_or_caption or None, reply_markup=user_markup)
                elif msg_type == "video":
                    sent_msg = await context.bot.send_video(chat_id=uid_int, video=file_id, caption=text_or_caption or None, reply_markup=user_markup)
                else:
                    continue
                sent_messages[str(uid_k)] = sent_msg.message_id
                sent_ok += 1
            except Exception:
                sent_fail += 1

    if target_mode in ("all", "channels"):
        for ch in channels:
            ch_id = ch["id"]
            target_chat = int(ch_id) if str(ch_id).lstrip("-").isdigit() else ch_id
            try:
                if msg_type == "text":
                    sent_msg = await context.bot.send_message(chat_id=target_chat, text=f"📢 Announcement:\n\n{text_or_caption}", reply_markup=chan_markup)
                elif msg_type == "photo":
                    sent_msg = await context.bot.send_photo(chat_id=target_chat, photo=file_id, caption=text_or_caption or None, reply_markup=chan_markup)
                elif msg_type == "document":
                    sent_msg = await context.bot.send_document(chat_id=target_chat, document=file_id, caption=text_or_caption or None, reply_markup=chan_markup)
                elif msg_type == "video":
                    sent_msg = await context.bot.send_video(chat_id=target_chat, video=file_id, caption=text_or_caption or None, reply_markup=chan_markup)
                else:
                    continue
                sent_messages[str(sent_msg.chat.id)] = sent_msg.message_id
                chan_ok += 1
            except Exception:
                chan_fail += 1

    bc_id = f"bc_{int(time.time())}"
    db_put(f"/broadcasts/{bc_id}", {
        "type": msg_type,
        "text": text_or_caption if msg_type == "text" else "",
        "caption": text_or_caption if msg_type != "text" else "",
        "file_id": file_id,
        "cta_mode": cta_mode,
        "target_mode": target_mode,
        "created_at": datetime.utcnow().isoformat(),
        "sent_messages": sent_messages,
    })

    kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_broadcast")]]
    summary = (
        f"✅ Broadcast Sent!\n"
        f"• Users Delivered: {sent_ok} (Failed: {sent_fail})\n"
        f"• Channels/Groups Delivered: {chan_ok} (Failed: {chan_fail})"
    )
    await edit_or_send(update, summary, InlineKeyboardMarkup(kb))


async def handle_media_broadcast_messages(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handles Photo or Video uploads when admin/broadcaster is sending a Broadcast."""
    track_active_bot_user(update.effective_user)
    if not update.message:
        return
    state = context.user_data.get("adm_state") or {}
    if state.get("action") != "broadcast_message":
        return
    if not can_user_access_module(update.effective_user, "broadcast"):
        return

    caption = (update.message.caption or "").strip()
    clear_input_states(context)
    if update.message.photo:
        file_id = update.message.photo[-1].file_id
        context.user_data["bc_draft"] = {"type": "photo", "text": caption, "file_id": file_id, "cta_mode": "none", "target_mode": "all"}
        await show_broadcast_draft_options(update, context)
    elif update.message.video:
        file_id = update.message.video.file_id
        context.user_data["bc_draft"] = {"type": "video", "text": caption, "file_id": file_id, "cta_mode": "none", "target_mode": "all"}
        await show_broadcast_draft_options(update, context)


async def handle_document_messages(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handles uploaded Excel/CSV/Word/Text files for Admin Section, Result, Quiz, or Broadcast."""
    track_active_bot_user(update.effective_user)
    if not update.message or not update.message.document:
        return

    state = context.user_data.get("adm_state") or {}
    action = state.get("action")

    if action == "broadcast_message" and can_user_access_module(update.effective_user, "broadcast"):
        caption = (update.message.caption or "").strip()
        file_id = update.message.document.file_id
        clear_input_states(context)
        context.user_data["bc_draft"] = {"type": "document", "text": caption, "file_id": file_id, "cta_mode": "none", "target_mode": "all"}
        await show_broadcast_draft_options(update, context)
        return

    if action not in ("add_students_file", "upload_result_file", "each_subject_file_upload", "qz_add_questions_file", "mock_add_file"):
        return

    if not is_authorized_admin(update.effective_user):
        return

    doc = update.message.document
    filename = doc.file_name or "upload.xlsx"
    grade = state.get("grade", "12")
    stream = state.get("stream", "common")

    await delete_user_message(update)

    try:
        tg_file = await doc.get_file()
        bio = io.BytesIO()
        await tg_file.download_to_memory(out=bio)
        raw_bytes = bio.getvalue()
    except Exception as e:
        await update.message.reply_text(f"⚠️ Could not download file: {e}")
        return

    if action == "mock_add_file":
        sub_code = state["subject"]
        title = state["title"]
        duration_min = int(state["duration_min"])
        try:
            doc_text = extract_lines_from_quiz_document(raw_bytes, filename)
        except Exception as e:
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_mk_sub_{stream}_{sub_code}")]]
            await update.message.reply_text(f"⚠️ Could not read document: {e}", reply_markup=InlineKeyboardMarkup(kb))
            return

        valid_qs, errs = parse_quiz_questions_from_text(doc_text)
        if errs:
            err_preview = "\n".join(f"• {er}" for er in errs[:15])
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_mk_sub_{stream}_{sub_code}")]]
            await send_long_text(
                update,
                f"⚠️ Found {len(errs)} formatting issue(s):\n\n{err_preview}\n\n(Valid questions: {len(valid_qs)}). Please fix and re-upload.",
                InlineKeyboardMarkup(kb),
            )
            return
        if not valid_qs:
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_mk_sub_{stream}_{sub_code}")]]
            await update.message.reply_text("⚠️ No valid questions found in that document.", reply_markup=InlineKeyboardMarkup(kb))
            return

        ex_id = f"exam_{int(time.time())}"
        db_put(f"/mock_exams/{stream}/{sub_code}/{ex_id}", {
            "title": title,
            "duration_min": duration_min,
            "released": True,
            "questions": valid_qs,
            "created_at": datetime.utcnow().isoformat(),
        })
        clear_input_states(context)
        kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_mk_sub_{stream}_{sub_code}")]]
        await update.message.reply_text(
            f"✅ Mock Exam '{title}' Saved & Released!\n• Questions: {len(valid_qs)}\n• Time Limit: {duration_min} minutes",
            reply_markup=InlineKeyboardMarkup(kb),
        )
        return

    if action == "qz_add_questions_file":
        sub_code = state["subject"]
        unit_key = state["unit_key"]
        try:
            doc_text = extract_lines_from_quiz_document(raw_bytes, filename)
        except Exception as e:
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_qz_addq_{grade}_{stream}_{sub_code}_{unit_key}")]]
            await update.message.reply_text(f"⚠️ Could not read document: {e}", reply_markup=InlineKeyboardMarkup(kb))
            return

        valid_qs, errs = parse_quiz_questions_from_text(doc_text)
        if errs:
            err_preview = "\n".join(f"• {er}" for er in errs[:15])
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_qz_addq_{grade}_{stream}_{sub_code}_{unit_key}")]]
            await send_long_text(
                update,
                f"⚠️ Found {len(errs)} formatting issue(s) in the document:\n\n{err_preview}\n\n"
                f"(Valid questions detected: {len(valid_qs)}). Please fix the issues and re-upload.",
                InlineKeyboardMarkup(kb),
            )
            return

        if not valid_qs:
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_qz_addq_{grade}_{stream}_{sub_code}_{unit_key}")]]
            await update.message.reply_text("⚠️ No valid questions found in that document.", reply_markup=InlineKeyboardMarkup(kb))
            return

        saved_cnt = save_questions_to_unit(grade, stream, sub_code, unit_key, valid_qs)
        clear_input_states(context)
        kb = [
            [InlineKeyboardButton("📖 Open Unit", callback_data=f"adm_qz_unit_{grade}_{stream}_{sub_code}_{unit_key}")],
            [InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_qz_sub_{grade}_{stream}_{sub_code}")],
        ]
        await update.message.reply_text(
            f"✅ Successfully added {saved_cnt} question(s) from '{filename}'!",
            reply_markup=InlineKeyboardMarkup(kb),
        )
        return

    sec_code = state["section"]

    if action == "add_students_file":
        try:
            parsed = parse_students_from_spreadsheet(raw_bytes, filename)
        except Exception as e:
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_stuadd_sec_{grade}_{stream}_{sec_code}")]]
            await update.message.reply_text(f"⚠️ Could not read file: {e}", reply_markup=InlineKeyboardMarkup(kb))
            return

        if not parsed:
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_stuadd_sec_{grade}_{stream}_{sec_code}")]]
            await update.message.reply_text(
                "⚠️ No valid student names were found in that file.",
                reply_markup=InlineKeyboardMarkup(kb),
            )
            return

        added, skipped = await register_students_into_section(grade, stream, sec_code, parsed)
        clear_input_states(context)

        summary_title = f"✅ File Processed ({len(added)} newly registered, {len(skipped)} already existed)"
        text = format_roster_lines(grade, stream, sec_code, added, summary_title)
        if skipped and not added:
            text = f"ℹ️ All {len(skipped)} students in the file are already registered in Section {sec_code}."

        kb = [
            [InlineKeyboardButton("📋 View Full Section Roster", callback_data=f"adm_view_sec_{grade}_{stream}_{sec_code}")],
            [InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_section")],
        ]
        await send_long_text(update, text, InlineKeyboardMarkup(kb))

    elif action == "upload_result_file":
        try:
            parsed_roster = parse_roster_scores_from_spreadsheet(raw_bytes, filename)
        except Exception as e:
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_resadd_sec_{grade}_{stream}_{sec_code}")]]
            await update.message.reply_text(f"⚠️ Could not parse roster file: {e}", reply_markup=InlineKeyboardMarkup(kb))
            return

        report_text = apply_roster_file_to_section(grade, stream, sec_code, parsed_roster)
        recompute_and_sync_top_lists()
        clear_input_states(context)
        kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_result")]]
        await send_long_text(update, report_text, InlineKeyboardMarkup(kb))

    elif action == "each_subject_file_upload":
        sub_code = state["subject"]
        try:
            parsed_payload = parse_single_subject_file(raw_bytes, filename)
        except Exception as e:
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_ressub_{grade}_{stream}_{sec_code}_{sub_code}")]]
            await update.message.reply_text(f"⚠️ Could not parse subject file: {e}", reply_markup=InlineKeyboardMarkup(kb))
            return

        cols = parsed_payload.get("columns") or []
        all_named = all(c.get("has_named_title") for c in cols)
        if all_named and cols:
            auto_titles = [c["header_label"] for c in cols]
            report_text = apply_parsed_subject_file_with_titles(
                grade, stream, sec_code, sub_code, parsed_payload, auto_titles
            )
            recompute_and_sync_top_lists()
            clear_input_states(context)
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_result")]]
            await send_long_text(update, report_text, InlineKeyboardMarkup(kb))
        else:
            context.user_data["adm_state"] = {
                "action": "each_subject_ordered_titles",
                "grade": grade,
                "stream": stream,
                "section": sec_code,
                "subject": sub_code,
                "parsed_payload": parsed_payload,
            }
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_ressub_{grade}_{stream}_{sec_code}_{sub_code}")]]
            await update.message.reply_text(
                _format_columns_prompt(parsed_payload, sub_code),
                reply_markup=InlineKeyboardMarkup(kb),
            )


async def handle_text_messages(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.text:
        return

    track_active_bot_user(update.effective_user)

    if ADMIN_CHAT_ID and str(update.message.chat_id) == str(ADMIN_CHAT_ID):
        if update.message.reply_to_message:
            await handle_admin_group_reply(update, context)
        return

    chat_id = update.effective_chat.id if update.effective_chat else None
    raw_text = update.message.text.strip()
    await delete_user_message(update)

    # 1) Custom question count input in Quiz
    if context.user_data.get("waiting_for_custom_count"):
        total_available = context.user_data.get("available_total", 0)
        if not raw_text.isdigit() or int(raw_text) <= 0:
            if chat_id:
                await cleanup_prompt_message(context, chat_id)
            keyboard = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="back_to_qcount")]]
            sent = await update.message.reply_text(
                TEXTS["invalid_number"].format(total_available),
                reply_markup=InlineKeyboardMarkup(keyboard),
            )
            context.user_data["prompt_msg_id"] = sent.message_id
            return

        requested = int(raw_text)
        if requested > total_available:
            notice = TEXTS["exceed_max_capped"].format(total_available, total_available)
            await start_quiz_session(update, context, total_available, prefix_notice=notice)
        else:
            await start_quiz_session(update, context, requested)
        return

    # 2) 4-digit student code input in Result
    if context.user_data.get("waiting_for_student_code"):
        ctx_info = context.user_data.get("waiting_for_student_code") or {}
        grade = ctx_info.get("grade")
        sec_code = ctx_info.get("section")
        mode = ctx_info.get("mode", "all")

        if not (raw_text.isdigit() and len(raw_text) == 4):
            if chat_id:
                await cleanup_prompt_message(context, chat_id)
            back_cb = f"res_mode_each_{grade}_{ctx_info.get('stream', 'general')}_{sec_code}" if mode == "each" else f"res_sec_{grade}_{ctx_info.get('stream', 'general')}_{sec_code}"
            keyboard = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=back_cb)]]
            sent = await update.message.reply_text(
                TEXTS["invalid_4digit_code"],
                reply_markup=InlineKeyboardMarkup(keyboard),
            )
            context.user_data["prompt_msg_id"] = sent.message_id
            return

        await lookup_and_show_student_result(update, context, raw_text)
        return

    # 3) Feedback input from About Us
    if context.user_data.get("waiting_for_feedback"):
        context.user_data.pop("waiting_for_feedback", None)
        if chat_id:
            await cleanup_prompt_message(context, chat_id)
        await forward_feedback_to_admin_chat(update, context, raw_text)
        return

    # 4) Support question/issue input from Support
    if context.user_data.get("waiting_for_support"):
        context.user_data.pop("waiting_for_support", None)
        if chat_id:
            await cleanup_prompt_message(context, chat_id)
        await forward_support_to_admin_chat(update, context, raw_text)
        return

    # 5) Admin text states
    adm_state = context.user_data.get("adm_state")
    if isinstance(adm_state, dict) and is_authorized_admin(update.effective_user):
        action = adm_state.get("action")

        # --- Manage Quiz text states ---
        if action == "qz_add_unit_title":
            grade, stream, sub_code = adm_state["grade"], adm_state["stream"], adm_state["subject"]
            subj_path = get_quiz_subject_db_path(grade, stream, sub_code)
            existing_units = db_get(f"{subj_path}/units") or {}
            next_num = 1
            if isinstance(existing_units, dict):
                for uk in existing_units.keys():
                    d = "".join(ch for ch in str(uk) if ch.isdigit())
                    if d:
                        next_num = max(next_num, int(d) + 1)
                next_num = max(next_num, len(existing_units) + 1)
            unit_key = f"unit_{next_num}"
            db_put(f"{subj_path}/units/{unit_key}", {
                "title": raw_text,
                "released": False,
                "created_at": datetime.utcnow().isoformat(),
            })
            clear_input_states(context)
            kb = [
                [InlineKeyboardButton("➕ Add Questions Now", callback_data=f"adm_qz_addq_{grade}_{stream}_{sub_code}_{unit_key}")],
                [InlineKeyboardButton("📖 Open Unit", callback_data=f"adm_qz_unit_{grade}_{stream}_{sub_code}_{unit_key}")],
                [InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_qz_sub_{grade}_{stream}_{sub_code}")],
            ]
            await update.message.reply_text(
                f"✅ Unit created: '{raw_text}' (Currently Hidden until you Release it).",
                reply_markup=InlineKeyboardMarkup(kb),
            )
            return

        if action == "qz_edit_unit_title":
            grade, stream, sub_code, unit_key = adm_state["grade"], adm_state["stream"], adm_state["subject"], adm_state["unit_key"]
            subj_path = get_quiz_subject_db_path(grade, stream, sub_code)
            db_patch(f"{subj_path}/units/{unit_key}", {"title": raw_text})
            clear_input_states(context)
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_qz_unit_{grade}_{stream}_{sub_code}_{unit_key}")]]
            await update.message.reply_text(f"✅ Unit title updated to '{raw_text}'.", reply_markup=InlineKeyboardMarkup(kb))
            return

        if action == "qz_add_questions_bulk":
            grade, stream, sub_code, unit_key = adm_state["grade"], adm_state["stream"], adm_state["subject"], adm_state["unit_key"]
            valid_qs, errs = parse_quiz_questions_from_text(raw_text)
            if errs:
                err_preview = "\n".join(f"• {er}" for er in errs[:15])
                kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_qz_addq_{grade}_{stream}_{sub_code}_{unit_key}")]]
                await send_long_text(
                    update,
                    f"⚠️ Found {len(errs)} formatting issue(s):\n\n{err_preview}\n\nPlease fix and paste again.",
                    InlineKeyboardMarkup(kb),
                )
                return
            if not valid_qs:
                kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_qz_addq_{grade}_{stream}_{sub_code}_{unit_key}")]]
                await update.message.reply_text("⚠️ No valid questions detected. Please try again:", reply_markup=InlineKeyboardMarkup(kb))
                return
            saved_cnt = save_questions_to_unit(grade, stream, sub_code, unit_key, valid_qs)
            clear_input_states(context)
            kb = [
                [InlineKeyboardButton("📖 Open Unit", callback_data=f"adm_qz_unit_{grade}_{stream}_{sub_code}_{unit_key}")],
                [InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_qz_sub_{grade}_{stream}_{sub_code}")],
            ]
            await update.message.reply_text(f"✅ Successfully added {saved_cnt} question(s)!", reply_markup=InlineKeyboardMarkup(kb))
            return

        if action == "qz_single_q_text":
            adm_state["question"] = raw_text
            adm_state["action"] = "qz_single_q_opts"
            context.user_data["adm_state"] = adm_state
            grade, stream, sub_code, unit_key = adm_state["grade"], adm_state["stream"], adm_state["subject"], adm_state["unit_key"]
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_qz_addq_{grade}_{stream}_{sub_code}_{unit_key}")]]
            await update.message.reply_text(
                "✍️ Step 2/4: Enter the options (one per line).\n"
                "Example:\nA) ...\nB) ...\nC) ...\nD) ...\n\nOr for True/False:\nA) True\nB) False",
                reply_markup=InlineKeyboardMarkup(kb),
            )
            return

        if action == "qz_single_q_opts":
            lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
            if len(lines) < 2:
                await update.message.reply_text("⚠️ Please enter at least 2 options (one per line):")
                return
            formatted_opts: list[str] = []
            for idx_o, ln in enumerate(lines):
                if re.match(r"^[A-Ea-e]\s*[\.\)\:]", ln):
                    formatted_opts.append(ln)
                else:
                    formatted_opts.append(f"{chr(65 + idx_o)}) {ln}")
            adm_state["options"] = formatted_opts
            adm_state["action"] = "qz_single_q_ans"
            context.user_data["adm_state"] = adm_state
            kb_row = [
                InlineKeyboardButton(opt.split(")")[0].strip(), callback_data=f"adm_qz_singleans_{i}")
                for i, opt in enumerate(formatted_opts)
            ]
            grade, stream, sub_code, unit_key = adm_state["grade"], adm_state["stream"], adm_state["subject"], adm_state["unit_key"]
            kb = [kb_row, [InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_qz_addq_{grade}_{stream}_{sub_code}_{unit_key}")]]
            await update.message.reply_text("✍️ Step 3/4: Select the correct answer:", reply_markup=InlineKeyboardMarkup(kb))
            return

        if action == "qz_single_q_exp":
            grade, stream, sub_code, unit_key = adm_state["grade"], adm_state["stream"], adm_state["subject"], adm_state["unit_key"]
            save_questions_to_unit(grade, stream, sub_code, unit_key, [{
                "question": adm_state["question"],
                "options": adm_state["options"],
                "correct": adm_state["correct"],
                "explanation": raw_text,
            }])
            clear_input_states(context)
            kb = [
                [InlineKeyboardButton("➕ Add Another Question", callback_data=f"adm_qz_insingle_{grade}_{stream}_{sub_code}_{unit_key}")],
                [InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_qz_unit_{grade}_{stream}_{sub_code}_{unit_key}")],
            ]
            await update.message.reply_text("✅ Question saved!", reply_markup=InlineKeyboardMarkup(kb))
            return

        if action.startswith("qz_edit_q_"):
            field_type = action.replace("qz_edit_q_", "")
            grade, stream, sub_code, unit_key, q_key = adm_state["grade"], adm_state["stream"], adm_state["subject"], adm_state["unit_key"], adm_state["q_key"]
            subj_path = get_quiz_subject_db_path(grade, stream, sub_code)
            q_path = f"{subj_path}/units/{unit_key}/questions/{q_key}"
            q_obj = db_get(q_path) or {}

            if field_type == "text":
                db_patch(q_path, {"question": raw_text})
            elif field_type == "opts":
                lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
                if len(lines) < 2:
                    await update.message.reply_text("⚠️ Please enter at least 2 options (one per line):")
                    return
                formatted_opts = []
                for idx_o, ln in enumerate(lines):
                    if re.match(r"^[A-Ea-e]\s*[\.\)\:]", ln):
                        formatted_opts.append(ln)
                    else:
                        formatted_opts.append(f"{chr(65 + idx_o)}) {ln}")
                db_patch(q_path, {"options": formatted_opts})
            elif field_type == "ans":
                options = q_obj.get("options") or []
                ans_clean = raw_text.strip().upper()
                new_idx = None
                if ans_clean in ("TRUE", "T"):
                    for i, o in enumerate(options):
                        if "true" in o.lower():
                            new_idx = i
                            break
                elif ans_clean in ("FALSE", "F"):
                    for i, o in enumerate(options):
                        if "false" in o.lower():
                            new_idx = i
                            break
                if new_idx is None and ans_clean and ans_clean[0] in "ABCDE":
                    idx_cand = ord(ans_clean[0]) - 65
                    if 0 <= idx_cand < len(options):
                        new_idx = idx_cand
                if new_idx is None:
                    await update.message.reply_text("⚠️ Invalid answer. Enter option letter (A, B, C, D) or True/False:")
                    return
                db_patch(q_path, {"correct": new_idx})
            elif field_type == "exp":
                db_patch(q_path, {"explanation": "" if raw_text.lower() == "clear" else raw_text})

            clear_input_states(context)
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_qz_qpick_{grade}_{stream}_{sub_code}_{unit_key}_{q_key}")]]
            await update.message.reply_text("✅ Question updated!", reply_markup=InlineKeyboardMarkup(kb))
            return

        # --- Mock Exam creation text steps ---
        if action == "mock_add_title":
            stream, sub_code = adm_state["stream"], adm_state["subject"]
            title_clean = raw_text.strip()
            if not title_clean:
                await update.message.reply_text("⚠️ Please enter a valid exam title:")
                return
            context.user_data["adm_state"] = {"action": "mock_add_duration", "stream": stream, "subject": sub_code, "title": title_clean}
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_mk_sub_{stream}_{sub_code}")]]
            await update.message.reply_text(
                f"⏱️ Add Mock Exam (Step 2/3)\nTitle: {title_clean}\n\n✍️ Enter the time limit in MINUTES (e.g., 120 or 90):",
                reply_markup=InlineKeyboardMarkup(kb),
            )
            return

        if action == "mock_add_duration":
            stream, sub_code, title_clean = adm_state["stream"], adm_state["subject"], adm_state["title"]
            if not raw_text.strip().isdigit() or int(raw_text.strip()) <= 0:
                await update.message.reply_text("⚠️ Please enter a positive number of minutes (e.g., 90):")
                return
            dur = int(raw_text.strip())
            context.user_data["adm_state"] = {"action": "mock_add_file", "stream": stream, "subject": sub_code, "title": title_clean, "duration_min": dur}
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_mk_sub_{stream}_{sub_code}")]]
            await update.message.reply_text(
                f"⏱️ Add Mock Exam (Step 3/3)\nTitle: {title_clean}\nDuration: {dur} minutes\n\n📄 Now upload the solved .docx or .txt file:",
                reply_markup=InlineKeyboardMarkup(kb),
            )
            return

        # --- Broadcast text, channel add & edit ---
        if action == "add_broadcast_channel":
            if not can_user_access_module(update.effective_user, "broadcast"):
                await update.message.reply_text("⛔ Access Denied.")
                return
            target_input = raw_text.strip()
            fwd_origin = getattr(update.message, "forward_origin", None)
            if fwd_origin and getattr(fwd_origin, "chat", None):
                target_input = str(fwd_origin.chat.id)
            elif getattr(update.message, "forward_from_chat", None):
                target_input = str(update.message.forward_from_chat.id)

            try:
                chat_obj = await context.bot.get_chat(target_input)
                ch_id_str = str(chat_obj.id)
                ch_title = chat_obj.title or chat_obj.username or ch_id_str
                db_put(f"/broadcast_channels/{ch_id_str}", {
                    "chat_id": ch_id_str,
                    "title": ch_title,
                    "type": str(chat_obj.type),
                    "added_at": datetime.utcnow().isoformat(),
                })
                clear_input_states(context)
                kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_bc_channels")]]
                await update.message.reply_text(
                    f"✅ Channel/Group Added!\n• Title: {ch_title}\n• ID: {ch_id_str}",
                    reply_markup=InlineKeyboardMarkup(kb),
                )
            except Exception as e:
                kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_bc_channels")]]
                await update.message.reply_text(
                    f"⚠️ Could not access '{target_input}'. Make sure the bot is added as Admin in that channel/group.\n({e})",
                    reply_markup=InlineKeyboardMarkup(kb),
                )
            return

        if action == "broadcast_message":
            if not can_user_access_module(update.effective_user, "broadcast"):
                await update.message.reply_text("⛔ Access Denied.")
                return
            clear_input_states(context)
            context.user_data["bc_draft"] = {"type": "text", "text": raw_text, "file_id": "", "cta_mode": "none", "target_mode": "all"}
            await show_broadcast_draft_options(update, context)
            return

        if action == "broadcast_edit_text":
            if not can_user_access_module(update.effective_user, "broadcast"):
                await update.message.reply_text("⛔ Access Denied.")
                return
            bc_id = adm_state["bc_id"]
            bc_obj = db_get(f"/broadcasts/{bc_id}") or {}
            btype = bc_obj.get("type", "text")
            cta_mode = bc_obj.get("cta_mode", "none")
            bot_username = ""
            try:
                bot_username = (await context.bot.get_me()).username or ""
            except Exception:
                pass
            user_markup = _build_broadcast_reply_markup(cta_mode, is_channel=False, bot_username=bot_username)
            chan_markup = _build_broadcast_reply_markup(cta_mode, is_channel=True, bot_username=bot_username)
            sent_map = bc_obj.get("sent_messages") if isinstance(bc_obj.get("sent_messages"), dict) else {}
            edited_ok = 0
            for uid_k, msg_id_v in sent_map.items():
                try:
                    cid_int = int(uid_k)
                    markup = chan_markup if cid_int < 0 else user_markup
                    if btype == "text":
                        await context.bot.edit_message_text(chat_id=cid_int, message_id=int(msg_id_v), text=f"📢 Announcement:\n\n{raw_text}", reply_markup=markup)
                    else:
                        await context.bot.edit_message_caption(chat_id=cid_int, message_id=int(msg_id_v), caption=raw_text, reply_markup=markup)
                    edited_ok += 1
                except Exception:
                    pass
            if btype == "text":
                db_patch(f"/broadcasts/{bc_id}", {"text": raw_text})
            else:
                db_patch(f"/broadcasts/{bc_id}", {"caption": raw_text})
            clear_input_states(context)
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_bcpick_{bc_id}")]]
            await update.message.reply_text(f"✅ Broadcast updated in {edited_ok} chat(s).", reply_markup=InlineKeyboardMarkup(kb))
            return

        # --- Manage Code ---
        if action == "find_student_code":
            q_norm = normalize_student_name(raw_text)
            if get_user_role(update.effective_user) == "homeroom":
                rec = get_admin_record(update.effective_user) or {}
                all_stus = _iter_all_registered_students(
                    filter_grade=str(rec.get("grade", "")),
                    filter_stream=get_stream_key(str(rec.get("grade", "")), rec.get("stream")),
                    filter_sec=str(rec.get("section", "")),
                )
            else:
                all_stus = _iter_all_registered_students()
            matches = [item for item in all_stus if q_norm == item["code"] or q_norm in item["name"]]
            clear_input_states(context)
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_code")]]
            if not matches:
                await update.message.reply_text(f"⚠️ No student found matching '{raw_text}'.", reply_markup=InlineKeyboardMarkup(kb))
                return
            lines = [f"🔍 Code Search Results ('{raw_text}'):\n"]
            for m in matches[:20]:
                st_disp = f" ({stream_display_label(m['grade'], m['stream'])})" if m["grade"] in ("11", "12") else ""
                lines.append(f"• {m['name']} — 🔑 {m['code']} | Grade {m['grade']}{st_disp} Sec {m['section']}")
            await send_long_text(update, "\n".join(lines), InlineKeyboardMarkup(kb))
            return

        if action == "regen_code_lookup":
            q_norm = normalize_student_name(raw_text)
            if get_user_role(update.effective_user) == "homeroom":
                rec = get_admin_record(update.effective_user) or {}
                all_stus = _iter_all_registered_students(
                    filter_grade=str(rec.get("grade", "")),
                    filter_stream=get_stream_key(str(rec.get("grade", "")), rec.get("stream")),
                    filter_sec=str(rec.get("section", "")),
                )
            else:
                all_stus = _iter_all_registered_students()
            matches = [item for item in all_stus if q_norm == item["code"] or q_norm in item["name"]]
            kb: list[list[InlineKeyboardButton]] = []
            if not matches:
                kb.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_cd_regen")])
                await update.message.reply_text(f"⚠️ No student found matching '{raw_text}'. Try again:", reply_markup=InlineKeyboardMarkup(kb))
                return
            for m in matches[:10]:
                lbl = f"🔄 {m['name']} (G{m['grade']} {m['section']} • 🔑 {m['code']})"
                kb.append([InlineKeyboardButton(lbl[:64], callback_data=f"adm_cd_regdo_{m['grade']}_{m['stream']}_{m['section']}_{m['code']}")])
            kb.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_code")])
            await update.message.reply_text("🔄 Select student to regenerate 4-digit code:", reply_markup=InlineKeyboardMarkup(kb))
            return

        # --- Manage Admin (ID -> Mandatory Name -> Role) ---
        if action == "add_admin_id":
            if not can_manage_admins(update.effective_user):
                await update.message.reply_text("⛔ Access Denied.")
                return
            uid_clean = raw_text.strip()
            if not uid_clean.isdigit():
                kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_admin")]]
                await update.message.reply_text("⚠️ Please enter a valid numeric Telegram User ID:", reply_markup=InlineKeyboardMarkup(kb))
                return
            context.user_data["adm_state"] = {"action": "add_admin_name", "target_uid": uid_clean}
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_admin")]]
            await update.message.reply_text(
                f"➕ Add Admin (Step 2/2)\nUser ID: {uid_clean}\n\n✍️ Enter the Admin / Teacher's Name (required):",
                reply_markup=InlineKeyboardMarkup(kb),
            )
            return

        if action == "add_admin_name":
            if not can_manage_admins(update.effective_user):
                await update.message.reply_text("⛔ Access Denied.")
                return
            admin_name = raw_text.strip()
            if len(admin_name) < 2:
                await update.message.reply_text("⚠️ Please enter a valid name (at least 2 characters):")
                return
            uid_clean = adm_state["target_uid"]
            context.user_data["adm_state"] = {
                "action": "choose_admin_role",
                "target_uid": uid_clean,
                "target_name": admin_name,
            }
            kb = [
                [InlineKeyboardButton("🏫 Director", callback_data="adm_ad_role_dir")],
                [InlineKeyboardButton("📘 Subject Teacher", callback_data="adm_ad_role_tch")],
                [InlineKeyboardButton("📌 Homeroom (ስምጠሪ)", callback_data="adm_ad_role_hr")],
                [InlineKeyboardButton("📢 Broadcaster", callback_data="adm_ad_role_bc")],
                [InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_admin")],
            ]
            await update.message.reply_text(
                f"👤 Name: {admin_name}\n🆔 ID: {uid_clean}\n\nSelect Role:",
                reply_markup=InlineKeyboardMarkup(kb),
            )
            return

        if action == "add_teacher_sections":
            if not can_manage_admins(update.effective_user):
                await update.message.reply_text("⛔ Access Denied.")
                return
            secs_list = [re.sub(r"[^A-Z0-9\-]", "", s.upper()) for s in re.split(r"[,\s]+", raw_text) if s.strip()]
            secs_list = [s for s in secs_list if s]
            if not secs_list:
                kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_ad_role_tch")]]
                await update.message.reply_text("⚠️ Enter at least one valid section (e.g., A, B):", reply_markup=InlineKeyboardMarkup(kb))
                return

            uid = adm_state["target_uid"]
            t_name = adm_state.get("target_name", "Teacher")
            t_grade = adm_state["teacher_grade"]
            t_stream = adm_state["teacher_stream"]
            t_sub = adm_state["teacher_subject"]

            db_put(f"/admins/{uid}", {
                "user_id": uid,
                "name": t_name,
                "role": "teacher",
                "grade": t_grade,
                "stream": t_stream,
                "subject": t_sub,
                "sections": secs_list,
                "assigned_at": datetime.utcnow().isoformat(),
            })
            clear_input_states(context)
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_admin")]]
            await update.message.reply_text(
                f"✅ Subject Teacher Assigned!\n\nName: {t_name}\nID: {uid}\n"
                f"Grade {t_grade} ({stream_display_label(t_grade, t_stream)})\n"
                f"Subject: {subject_label_with_emoji(t_sub)}\nSections: {', '.join(secs_list)}",
                reply_markup=InlineKeyboardMarkup(kb),
            )
            return

        if action == "add_section_label":
            grade = adm_state["grade"]
            stream = adm_state["stream"]
            sec_label = re.sub(r"[^A-Z0-9\-]", "", raw_text.upper())
            if not sec_label:
                kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_sec_add")]]
                await update.message.reply_text("⚠️ Please enter a valid section letter/label (e.g., A, B, C):", reply_markup=InlineKeyboardMarkup(kb))
                return

            sec_path = get_section_db_path(grade, stream, sec_label)
            existing = db_get(sec_path)
            clear_input_states(context)
            st_tag = get_stream_key(grade, stream)
            kb = [
                [InlineKeyboardButton(f"➕ Add Students to {sec_label}", callback_data=f"adm_stuadd_sec_{grade}_{st_tag}_{sec_label}")],
                [InlineKeyboardButton("➕ Add Another Section", callback_data=f"adm_secadd_g_{grade}")],
                [InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_section")],
            ]
            if isinstance(existing, dict):
                await update.message.reply_text(
                    f"ℹ️ Section {sec_label} (Grade {grade} • {stream_display_label(grade, stream)}) already exists!",
                    reply_markup=InlineKeyboardMarkup(kb),
                )
            else:
                db_put(
                    sec_path,
                    {
                        "label": sec_label,
                        "grade": grade,
                        "stream": st_tag,
                        "created_at": datetime.utcnow().isoformat(),
                    },
                )
                await update.message.reply_text(
                    f"✅ Section {sec_label} created for Grade {grade} ({stream_display_label(grade, stream)})!",
                    reply_markup=InlineKeyboardMarkup(kb),
                )
            return

        if action == "rename_section":
            grade = adm_state["grade"]
            stream = adm_state["stream"]
            old_sec = adm_state["old_section"]
            new_sec = re.sub(r"[^A-Z0-9\-]", "", raw_text.upper())
            if not new_sec:
                kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_secedit_sec_{grade}_{stream}_{old_sec}")]]
                await update.message.reply_text("⚠️ Invalid section label. Enter letters/numbers (e.g., A, B):", reply_markup=InlineKeyboardMarkup(kb))
                return

            old_path = get_section_db_path(grade, stream, old_sec)
            new_path = get_section_db_path(grade, stream, new_sec)
            old_data = db_get(old_path) or {}
            old_data["label"] = new_sec
            db_put(new_path, old_data)
            if new_sec != old_sec:
                db_delete(old_path)
            clear_input_states(context)
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_section")]]
            await update.message.reply_text(
                f"✅ Section renamed from {old_sec} to {new_sec}!",
                reply_markup=InlineKeyboardMarkup(kb),
            )
            return

        if action == "add_students_bulk":
            grade, stream, sec_code = adm_state["grade"], adm_state["stream"], adm_state["section"]
            parsed = parse_students_from_text(raw_text)
            if not parsed:
                kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_stuadd_sec_{grade}_{stream}_{sec_code}")]]
                await update.message.reply_text("⚠️ Could not find valid student names. Please try again:", reply_markup=InlineKeyboardMarkup(kb))
                return

            added, skipped = await register_students_into_section(grade, stream, sec_code, parsed)
            clear_input_states(context)
            title = f"✅ Registered {len(added)} New Student(s) ({len(skipped)} already existed)"
            text = format_roster_lines(grade, stream, sec_code, added, title)
            if skipped and not added:
                text = f"ℹ️ All {len(skipped)} student(s) are already registered in Section {sec_code}."

            kb = [
                [InlineKeyboardButton("📋 View Full Section Roster", callback_data=f"adm_view_sec_{grade}_{stream}_{sec_code}")],
                [InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_section")],
            ]
            await send_long_text(update, text, InlineKeyboardMarkup(kb))
            return

        if action == "add_single_student_name":
            norm_name = normalize_student_name(raw_text)
            grade, stream, sec_code = adm_state["grade"], adm_state["stream"], adm_state["section"]
            if len(norm_name) < 2:
                kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_stuadd_sec_{grade}_{stream}_{sec_code}")]]
                await update.message.reply_text("⚠️ Please enter a valid full name:", reply_markup=InlineKeyboardMarkup(kb))
                return

            context.user_data["adm_state"] = {
                "action": "add_single_student_sex",
                "grade": grade,
                "stream": stream,
                "section": sec_code,
                "student_name": norm_name,
            }
            kb = [
                [
                    InlineKeyboardButton("♂️ Male (M)", callback_data="adm_singlesex_M"),
                    InlineKeyboardButton("♀️ Female (F)", callback_data="adm_singlesex_F"),
                ],
                [InlineKeyboardButton("⏭ Skip (Optional)", callback_data="adm_singlesex_SKIP")],
                [InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_stuadd_sec_{grade}_{stream}_{sec_code}")],
            ]
            await update.message.reply_text(
                f"👤 Student: {norm_name}\n\nSelect Sex (optional):",
                reply_markup=InlineKeyboardMarkup(kb),
            )
            return

        if action == "search_student_to_edit":
            grade, stream, sec_code = adm_state["grade"], adm_state["stream"], adm_state["section"]
            query_norm = normalize_student_name(raw_text)
            sec_obj = db_get(get_section_db_path(grade, stream, sec_code)) or {}
            students_map = sec_obj.get("students") if isinstance(sec_obj.get("students"), dict) else {}

            matches: list[tuple[str, dict]] = []
            for code_k, stu_v in students_map.items():
                if not isinstance(stu_v, dict):
                    continue
                s_name = normalize_student_name(stu_v.get("name", ""))
                if query_norm == str(code_k) or query_norm in s_name:
                    matches.append((str(code_k), stu_v))

            kb: list[list[InlineKeyboardButton]] = []
            if not matches:
                kb.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_stuedit_sec_{grade}_{stream}_{sec_code}")])
                await update.message.reply_text(
                    f"⚠️ No student matching '{raw_text}' found in Section {sec_code}. Try another name or 4-digit code:",
                    reply_markup=InlineKeyboardMarkup(kb),
                )
                return

            for code_k, stu_v in matches[:10]:
                label = f"{stu_v.get('name')} (🔑 {code_k})"
                kb.append([InlineKeyboardButton(label[:64], callback_data=f"adm_stupick_{grade}_{stream}_{sec_code}_{code_k}")])
            kb.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_stuedit_sec_{grade}_{stream}_{sec_code}")])
            await update.message.reply_text("🔍 Select a student to edit:", reply_markup=InlineKeyboardMarkup(kb))
            return

        if action == "edit_student_name":
            grade, stream, sec_code, stu_code = adm_state["grade"], adm_state["stream"], adm_state["section"], adm_state["code"]
            norm_name = normalize_student_name(raw_text)
            if len(norm_name) < 2:
                kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_stupick_{grade}_{stream}_{sec_code}_{stu_code}")]]
                await update.message.reply_text("⚠️ Please enter a valid full name:", reply_markup=InlineKeyboardMarkup(kb))
                return

            db_patch(f"{get_section_db_path(grade, stream, sec_code)}/students/{stu_code}", {"name": norm_name})
            clear_input_states(context)
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_stupick_{grade}_{stream}_{sec_code}_{stu_code}")]]
            await update.message.reply_text(
                f"✅ Student name updated to: {norm_name}",
                reply_markup=InlineKeyboardMarkup(kb),
            )
            return

        if action == "each_subject_ordered_titles":
            grade, stream, sec_code, sub_code = adm_state["grade"], adm_state["stream"], adm_state["section"], adm_state["subject"]
            parsed_payload = adm_state["parsed_payload"]
            cols = parsed_payload.get("columns") or []

            raw_titles = [t.strip() for t in re.split(r"[,\n]+", raw_text) if t.strip()]
            if len(raw_titles) < len(cols):
                kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_ressub_{grade}_{stream}_{sec_code}_{sub_code}")]]
                await update.message.reply_text(
                    f"⚠️ Found {len(cols)} mark column(s), but received {len(raw_titles)} title(s). "
                    f"Please enter {len(cols)} exam title(s) IN ORDER:",
                    reply_markup=InlineKeyboardMarkup(kb),
                )
                return

            report_text = apply_parsed_subject_file_with_titles(
                grade, stream, sec_code, sub_code, parsed_payload, raw_titles[: len(cols)]
            )
            recompute_and_sync_top_lists()
            clear_input_states(context)
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="adm_result")]]
            await send_long_text(update, report_text, InlineKeyboardMarkup(kb))
            return

        if action == "edit_result_search":
            grade, stream, sec_code = adm_state["grade"], adm_state["stream"], adm_state["section"]
            query_norm = normalize_student_name(raw_text)

            res_sec = ensure_result_section_initialized(grade, stream, sec_code)
            res_students = res_sec.get("students") if isinstance(res_sec.get("students"), dict) else {}

            matches: list[tuple[str, dict]] = []
            for code_k, stu_v in res_students.items():
                if not isinstance(stu_v, dict):
                    continue
                s_name = normalize_student_name(stu_v.get("name", ""))
                if query_norm == str(code_k) or query_norm in s_name:
                    matches.append((str(code_k), stu_v))

            kb: list[list[InlineKeyboardButton]] = []
            if not matches:
                kb.append([InlineKeyboardButton("📋 All Students (List All)", callback_data=f"adm_resed_allstu_{grade}_{stream}_{sec_code}")])
                kb.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_resedit_sec_{grade}_{stream}_{sec_code}")])
                await update.message.reply_text(f"⚠️ No student matching '{raw_text}' found. Try again or tap All Students:", reply_markup=InlineKeyboardMarkup(kb))
                return

            for code_k, stu_v in matches[:10]:
                lbl = f"{stu_v.get('name')} (🔑 {code_k})"
                kb.append([InlineKeyboardButton(lbl[:64], callback_data=f"adm_resedstu_{grade}_{stream}_{sec_code}_{code_k}")])
            kb.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_resedit_sec_{grade}_{stream}_{sec_code}")])
            await update.message.reply_text("🔍 Select a student to edit results:", reply_markup=InlineKeyboardMarkup(kb))
            return

        if action == "edit_title_student_score":
            grade = adm_state["grade"]
            stream = adm_state["stream"]
            sec_code = adm_state["section"]
            sub_code = adm_state["subject"]
            t_key = adm_state["title_key"]
            t_label = adm_state["title_label"]
            stu_code = adm_state["student_code"]

            stu_path = f"{get_result_section_db_path(grade, stream, sec_code)}/students/{stu_code}"
            stu_obj = db_get(stu_path) or {}
            subjs = dict(stu_obj.get("subjects") if isinstance(stu_obj.get("subjects"), dict) else {})
            cur_sub = dict(subjs.get(sub_code)) if isinstance(subjs.get(sub_code), dict) else {}
            assessments = dict(cur_sub.get("assessments")) if isinstance(cur_sub.get("assessments"), dict) else {}

            if raw_text.lower() == "delete":
                assessments.pop(t_key, None)
                cur_sub["assessments"] = assessments
                vals = [float(a["score"]) for a in assessments.values() if isinstance(a, dict) and isinstance(a.get("score"), (int, float))]
                if vals:
                    cur_sub["score"] = round(sum(vals), 2)
                    subjs[sub_code] = cur_sub
                else:
                    subjs.pop(sub_code, None)
                stu_obj["subjects"] = subjs
                recompute_student_average_from_subjects(stu_obj)
                db_patch(stu_path, {"subjects": subjs, "average": stu_obj.get("average")})
                build_auto_roster_from_subjects(grade, stream, sec_code)
                recompute_and_sync_top_lists()
                clear_input_states(context)
                kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_resed_tlist_{grade}_{stream}_{sec_code}_{sub_code}_{t_key}")]]
                await update.message.reply_text(f"✅ Removed '{t_label}' score.", reply_markup=InlineKeyboardMarkup(kb))
                return

            try:
                new_sc = float(raw_text)
            except ValueError:
                await update.message.reply_text("⚠️ Enter a valid numeric score (or type 'delete' to remove):")
                return

            assessments[t_key] = {"exam": t_label, "score": new_sc}
            cur_sub["assessments"] = assessments
            vals = [float(a["score"]) for a in assessments.values() if isinstance(a, dict) and isinstance(a.get("score"), (int, float))]
            cur_sub["score"] = round(sum(vals), 2) if vals else new_sc
            subjs[sub_code] = cur_sub
            stu_obj["subjects"] = subjs
            recompute_student_average_from_subjects(stu_obj)

            db_patch(stu_path, {"subjects": subjs, "average": stu_obj.get("average")})
            build_auto_roster_from_subjects(grade, stream, sec_code)
            recompute_and_sync_top_lists()
            clear_input_states(context)
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_resed_tlist_{grade}_{stream}_{sec_code}_{sub_code}_{t_key}")]]
            await update.message.reply_text(f"✅ Updated '{t_label}' score to {new_sc}.", reply_markup=InlineKeyboardMarkup(kb))
            return

        if action == "rename_exam_title":
            grade = adm_state["grade"]
            stream = adm_state["stream"]
            sec_code = adm_state["section"]
            sub_code = adm_state["subject"]
            t_key = adm_state["title_key"]
            new_title = raw_text

            res_path = get_result_section_db_path(grade, stream, sec_code)
            db_patch(f"{res_path}/subject_exams/{sub_code}", {t_key: {"title": new_title}})

            res_students = db_get(f"{res_path}/students") or {}
            if isinstance(res_students, dict):
                for code_k, stu_v in res_students.items():
                    if not isinstance(stu_v, dict):
                        continue
                    s_entry = (stu_v.get("subjects") or {}).get(sub_code)
                    if isinstance(s_entry, dict):
                        assessments = s_entry.get("assessments")
                        if isinstance(assessments, dict) and t_key in assessments and isinstance(assessments[t_key], dict):
                            db_patch(f"{res_path}/students/{code_k}/subjects/{sub_code}/assessments/{t_key}", {"exam": new_title})

            clear_input_states(context)
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_resed_tact_{grade}_{stream}_{sec_code}_{sub_code}_{t_key}")]]
            await update.message.reply_text(f"✅ Exam title updated to '{new_title}'.", reply_markup=InlineKeyboardMarkup(kb))
            return

        if action == "edit_student_subject_score":
            grade = adm_state["grade"]
            stream = adm_state["stream"]
            sec_code = adm_state["section"]
            stu_code = adm_state["student_code"]
            sub_code = adm_state["subject"]

            stu_path = f"{get_result_section_db_path(grade, stream, sec_code)}/students/{stu_code}"
            stu_obj = db_get(stu_path) or {}
            subjs = dict(stu_obj.get("subjects") if isinstance(stu_obj.get("subjects"), dict) else {})

            if raw_text.lower() == "delete":
                subjs.pop(sub_code, None)
                stu_obj["subjects"] = subjs
                recompute_student_average_from_subjects(stu_obj)
                db_patch(stu_path, {"subjects": subjs, "average": stu_obj.get("average")})
                build_auto_roster_from_subjects(grade, stream, sec_code)
                recompute_and_sync_top_lists()
                clear_input_states(context)
                kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_resedstu_{grade}_{stream}_{sec_code}_{stu_code}")]]
                await update.message.reply_text("✅ Subject score removed.", reply_markup=InlineKeyboardMarkup(kb))
                return

            try:
                new_score = float(raw_text)
            except ValueError:
                await update.message.reply_text("⚠️ Please enter a valid numeric score (or type 'delete'):")
                return

            prev_sub = subjs.get(sub_code)
            if isinstance(prev_sub, dict):
                prev_sub["score"] = new_score
                subjs[sub_code] = prev_sub
            else:
                subjs[sub_code] = {"score": new_score, "exam": "Manual Edit"}

            stu_obj["subjects"] = subjs
            recompute_student_average_from_subjects(stu_obj)
            db_patch(stu_path, {"subjects": subjs, "average": stu_obj.get("average")})
            build_auto_roster_from_subjects(grade, stream, sec_code)
            recompute_and_sync_top_lists()
            clear_input_states(context)
            kb = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"adm_resedstu_{grade}_{stream}_{sec_code}_{stu_code}")]]
            await update.message.reply_text(
                f"✅ Score updated to {new_score}. New student average: {stu_obj.get('average')}",
                reply_markup=InlineKeyboardMarkup(kb),
            )
            return


# ==========================================
# 12. BOT APPLICATION ENTRYPOINT
# ==========================================
def main():
    bot_token = os.environ.get("BOT_TOKEN", "").strip()
    if not bot_token:
        raise RuntimeError("BOT_TOKEN environment variable is missing.")

    threading.Thread(target=run_web_server, daemon=True).start()

    app = ApplicationBuilder().token(bot_token).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("quiz", cmd_quiz))
    app.add_handler(CommandHandler("support", cmd_support))
    app.add_handler(CommandHandler("admin", cmd_admin))
    app.add_handler(CallbackQueryHandler(handle_callbacks))
    app.add_handler(MessageHandler(filters.Document.ALL, handle_document_messages))
    app.add_handler(MessageHandler(filters.PHOTO | filters.VIDEO, handle_media_broadcast_messages))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text_messages))

    print("FAF Quiz Bot is polling...")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()