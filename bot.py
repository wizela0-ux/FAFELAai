from datetime import datetime
import os
import threading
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
ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "Wizzela").lstrip("@").strip()

INITIAL_UNIT_1_DATA = {
    "title": "Unit 1: Sequences & Series",
    "questions": {
        "q1": {
            "question": "1. What is the main difference between a Sequence and a Series?",
            "options": [
                "A) Sequence is a sum, Series is an ordered list",
                "B) Sequence is an ordered list, Series is the sum of terms",
                "C) Both are identical",
                "D) None of the above",
            ],
            "correct": 1,
            "explanation": "A sequence is an ordered list of numbers, whereas a series is the sum of the terms of a sequence.",
        },
        "q2": {
            "question": "2. What symbol represents the common difference in an Arithmetic Sequence?",
            "options": ["A) r", "B) d", "C) S_n", "D) a_n"],
            "correct": 1,
            "explanation": "In an Arithmetic Sequence, the common difference is represented by 'd'.",
        },
        "q3": {
            "question": "3. What is the 10th term (a_10) of the sequence 2, 4, 6, 8, ...?",
            "options": ["A) 18", "B) 20", "C) 22", "D) 24"],
            "correct": 1,
            "explanation": "a_n = a_1 + (n - 1)d -> a_10 = 2 + (9)(2) = 20.",
        },
        "q4": {
            "question": "4. What defines a Geometric Sequence?",
            "options": [
                "A) Having a common difference",
                "B) Having a common ratio 'r'",
                "C) Having a common sum",
                "D) None",
            ],
            "correct": 1,
            "explanation": "A Geometric Sequence is formed by multiplying the previous term by a common ratio 'r'.",
        },
        "q5": {
            "question": "5. What is the sum of 1 + 2 + 3 + ... + 10?",
            "options": ["A) 45", "B) 50", "C) 55", "D) 60"],
            "correct": 2,
            "explanation": "S_n = n(n + 1)/2 -> S_10 = 10(11)/2 = 55.",
        },
    },
}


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


def seed_initial_questions_if_empty():
    """Seeds Grade 11 common math unit_1 into Firebase RTDB if not already present."""
    path = "/quiz_bank/grade_11/common/math/units/unit_1"
    existing = db_get(path)
    if not existing:
        db_put(path, INITIAL_UNIT_1_DATA)


def fetch_unit_questions(grade: str, stream: str | None, subject_code: str, unit_key: str) -> list[dict]:
    """Fetches ordered questions for a given grade, stream/common, subject, and unit from Firebase RTDB."""
    if grade in ("11", "12") and subject_code in ("math", "eng"):
        path = f"/quiz_bank/grade_{grade}/common/{subject_code}/units/{unit_key}/questions"
    elif grade in ("11", "12") and stream:
        path = f"/quiz_bank/grade_{grade}/{stream}/{subject_code}/units/{unit_key}/questions"
    else:
        path = f"/quiz_bank/grade_{grade}/{subject_code}/units/{unit_key}/questions"

    data = db_get(path)
    if isinstance(data, dict):
        def sort_key(k: str):
            num_part = "".join(ch for ch in k if ch.isdigit())
            return (int(num_part) if num_part else 999999, k)

        return [data[k] for k in sorted(data.keys(), key=sort_key) if isinstance(data[k], dict)]
    elif isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]

    if grade == "11" and subject_code == "math" and unit_key == "unit_1":
        q_map = INITIAL_UNIT_1_DATA["questions"]
        return [q_map[k] for k in sorted(q_map.keys(), key=lambda x: int(x[1:]))]
    return []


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
    "top_grade_not_ready": "⏳ Top in Grade {} is not released yet because all sections and results for this grade are not completed yet.",
    "top_section_not_ready": "⏳ Top in Section {} is not released yet because results for this section are not completed yet.",
    "section_not_released": "⏳ Results for Section {} have not been released yet.",
    "select_section": "🏫 Grade {} — Select a section or view Top in Grade:",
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
    context.user_data.pop("waiting_for_custom_count", None)
    context.user_data.pop("waiting_for_student_code", None)
    context.user_data.pop("waiting_for_feedback", None)
    context.user_data.pop("waiting_for_support", None)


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
    """Formats Top 1 to 10 ranking entries showing average, Maths, and English scores."""
    if not isinstance(entries, list) or not entries:
        return f"{title}\n\nNo ranking data available yet."

    sorted_entries = sorted(
        [e for e in entries if isinstance(e, dict)],
        key=lambda x: float(x.get("average", 0)),
        reverse=True,
    )[:10]

    lines = [title, ""]
    for rank, item in enumerate(sorted_entries, start=1):
        name = item.get("name", "Student")
        sec = item.get("section", "")
        sec_tag = f" ({sec})" if sec else ""
        avg = item.get("average", "N/A")
        math_score = item.get("math", "N/A")
        eng_score = item.get("eng", "N/A")
        lines.append(
            f"{rank}. {name}{sec_tag}\n"
            f"   Avg: {avg} | Maths: {math_score}/100 | English: {eng_score}/100"
        )
    return "\n".join(lines)


def build_review_text_from_record(record: dict) -> str:
    """Builds review text from a stored quiz attempt record."""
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
                f"{TEXTS['your_choice']}: {user_opt_txt}\n"
                f"💡 {exp_txt}"
            )
        else:
            lines.append(
                f"\n{TEXTS['wrong_label']} {q_txt}\n"
                f"{TEXTS['your_choice']}: {user_opt_txt}\n"
                f"{TEXTS['correct_answer']}: {correct_opt_txt}\n"
                f"💡 {exp_txt}"
            )
    return "\n".join(lines)


# ==========================================
# 5. COMMANDS & MAIN MENU
# ==========================================
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await delete_user_message(update)
    await show_main_menu(update, context)


async def show_main_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    clear_input_states(context)
    if update.effective_chat:
        await cleanup_prompt_message(context, update.effective_chat.id)

    user_name = update.effective_user.first_name if update.effective_user else "Student"
    keyboard = [
        [InlineKeyboardButton(TEXTS["btn_quiz"], callback_data="menu_quiz")],
        [InlineKeyboardButton(TEXTS["btn_result"], callback_data="menu_result")],
        [InlineKeyboardButton(TEXTS["btn_support"], callback_data="menu_support")],
        [InlineKeyboardButton(TEXTS["btn_about"], callback_data="menu_about")],
    ]
    if context.user_data.get("quiz_in_progress"):
        keyboard.insert(0, [InlineKeyboardButton(TEXTS["btn_resume"], callback_data="resume_quiz")])
        msg = f"{TEXTS['resume_quiz']}\n\n{TEXTS['welcome'].format(user_name)}"
    else:
        msg = TEXTS["welcome"].format(user_name)

    await edit_or_send(update, msg, InlineKeyboardMarkup(keyboard))


# ==========================================
# 6. QUIZ FLOW (PRESERVED & CLEAN)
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

    keyboard = [[InlineKeyboardButton(name, callback_data=f"sub_{code}")] for name, code in subjects]
    keyboard.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data=back_cb)])
    await edit_or_send(update, TEXTS["select_subject"], InlineKeyboardMarkup(keyboard))


async def open_unit_selection(update: Update, context: ContextTypes.DEFAULT_TYPE):
    grade = context.user_data.get("selected_grade")
    stream = context.user_data.get("selected_stream")
    sub_code = context.user_data.get("selected_sub")

    back_cb = f"stream_{stream}" if grade in ("11", "12") else "menu_quiz"
    unit_1_questions = fetch_unit_questions(grade, stream, sub_code, "unit_1")

    keyboard: list[list[InlineKeyboardButton]] = []
    if unit_1_questions:
        keyboard.append([InlineKeyboardButton("📖 Unit 1: Sequences & Series", callback_data="unit_unit_1")])
    else:
        keyboard.append([InlineKeyboardButton("⏳ Unit 1 (Not released yet)", callback_data="unit_empty")])

    keyboard.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data=back_cb)])
    await edit_or_send(update, TEXTS["select_unit"], InlineKeyboardMarkup(keyboard))


async def open_question_count_selection(update: Update, context: ContextTypes.DEFAULT_TYPE, unit_key: str):
    grade = context.user_data.get("selected_grade")
    stream = context.user_data.get("selected_stream")
    sub_code = context.user_data.get("selected_sub")

    questions = fetch_unit_questions(grade, stream, sub_code, unit_key)
    if not questions:
        keyboard = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="back_to_units")]]
        await edit_or_send(update, TEXTS["coming_soon"], InlineKeyboardMarkup(keyboard))
        return

    context.user_data["selected_unit"] = unit_key
    context.user_data["active_questions"] = questions
    context.user_data["available_total"] = len(questions)

    msg = TEXTS["available_q"].format(len(questions))
    keyboard = build_question_count_keyboard(len(questions))
    await edit_or_send(update, msg, InlineKeyboardMarkup(keyboard))


async def start_quiz_session(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    requested_count: int,
    prefix_notice: str | None = None,
):
    questions = context.user_data.get("active_questions", [])
    actual_count = min(requested_count, len(questions))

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
                f"{TEXTS['your_choice']}: {user_opt_txt}\n"
                f"💡 {exp_txt}"
            )
        else:
            review_lines.append(
                f"\n{TEXTS['wrong_label']} {q_txt}\n"
                f"{TEXTS['your_choice']}: {user_opt_txt}\n"
                f"{TEXTS['correct_answer']}: {correct_opt_txt}\n"
                f"💡 {exp_txt}"
            )

    percent = int((correct_count / q_count) * 100) if q_count > 0 else 0
    feedback = TEXTS["good_job"] if percent >= 75 else TEXTS["keep_trying"]
    header = TEXTS["quiz_finished"].format(correct_count, q_count, percent, feedback)

    user = update.effective_user
    if user and q_count > 0:
        sub_code = context.user_data.get("selected_sub", "math")
        unit_key = context.user_data.get("selected_unit", "unit_1")
        now_dt = datetime.utcnow()
        attempt_record = {
            "timestamp": now_dt.isoformat(),
            "date": now_dt.strftime("%Y-%m-%d %H:%M UTC"),
            "grade": context.user_data.get("selected_grade", ""),
            "stream": context.user_data.get("selected_stream", ""),
            "subject": sub_code,
            "subject_label": SUBJECT_NAME_MAP.get(sub_code, sub_code.upper()),
            "unit": unit_key,
            "unit_label": "Unit 1: Sequences & Series" if unit_key == "unit_1" else unit_key,
            "score": correct_count,
            "total": q_count,
            "percentage": percent,
            "review_items": review_items,
        }
        save_user_quiz_attempt(user.id, attempt_record)

    full_text = f"{header}\n" + "\n".join(review_lines)
    keyboard = [
        [InlineKeyboardButton(TEXTS["btn_try_again"], callback_data="back_to_qcount")],
        [InlineKeyboardButton(TEXTS["btn_main_menu"], callback_data="main_menu")],
    ]
    await send_long_text(update, full_text, InlineKeyboardMarkup(keyboard))


# ==========================================
# 7. RESULT FLOW (QUIZ HISTORY & GRADE RESULT)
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
        f"Total Quizzes: {total_quizzes} | Average: {avg_pct}% | Best: {best_pct}%",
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
    text = format_top_ranking_text("🏆 Top 1–10 in All (Overall)", top_all_list)
    await edit_or_send(update, text, InlineKeyboardMarkup(keyboard))


async def open_grade_sections_menu(update: Update, context: ContextTypes.DEFAULT_TYPE, grade: str):
    context.user_data["res_selected_grade"] = grade
    clear_input_states(context)
    if update.effective_chat:
        await cleanup_prompt_message(context, update.effective_chat.id)

    sections_data = db_get(f"/school_results/sections/grade_{grade}") or {}
    section_keys = sorted(sections_data.keys()) if isinstance(sections_data, dict) else []

    keyboard: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton(TEXTS["btn_top_in_grade"].format(grade), callback_data=f"res_top_grade_{grade}")]
    ]

    if section_keys:
        row: list[InlineKeyboardButton] = []
        for sec_code in section_keys:
            row.append(InlineKeyboardButton(f"Section {sec_code}", callback_data=f"res_sec_{grade}_{sec_code}"))
            if len(row) == 2:
                keyboard.append(row)
                row = []
        if row:
            keyboard.append(row)

    keyboard.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data="res_grade_menu")])
    await edit_or_send(update, TEXTS["select_section"].format(grade), InlineKeyboardMarkup(keyboard))


async def open_top_in_grade(update: Update, context: ContextTypes.DEFAULT_TYPE, grade: str):
    meta = db_get("/school_results/meta") or {}
    grades_closed = meta.get("grades_closed") or {}
    is_closed = bool(grades_closed.get(str(grade), False))

    keyboard = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"res_grade_{grade}")]]
    if not is_closed:
        await edit_or_send(update, TEXTS["top_grade_not_ready"].format(grade), InlineKeyboardMarkup(keyboard))
        return

    top_grade_list = db_get(f"/school_results/top_lists/by_grade/grade_{grade}")
    text = format_top_ranking_text(f"🏆 Top 1–10 in Grade {grade}", top_grade_list)
    await edit_or_send(update, text, InlineKeyboardMarkup(keyboard))


async def open_section_options(update: Update, context: ContextTypes.DEFAULT_TYPE, grade: str, sec_code: str):
    context.user_data["res_selected_grade"] = grade
    context.user_data["res_selected_section"] = sec_code
    clear_input_states(context)

    sec_data = db_get(f"/school_results/sections/grade_{grade}/{sec_code}")
    if not isinstance(sec_data, dict) or not sec_data.get("released", False):
        keyboard = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"res_grade_{grade}")]]
        await edit_or_send(update, TEXTS["section_not_released"].format(sec_code), InlineKeyboardMarkup(keyboard))
        return

    keyboard = [
        [InlineKeyboardButton(TEXTS["btn_top_in_class"].format(sec_code), callback_data=f"res_top_sec_{grade}_{sec_code}")],
        [
            InlineKeyboardButton(TEXTS["btn_each_subject"], callback_data=f"res_mode_each_{grade}_{sec_code}"),
            InlineKeyboardButton(TEXTS["btn_all_subjects"], callback_data=f"res_mode_all_{grade}_{sec_code}"),
        ],
        [InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"res_grade_{grade}")],
    ]
    await edit_or_send(update, f"📌 Grade {grade} — Section {sec_code}", InlineKeyboardMarkup(keyboard))


async def open_top_in_section(update: Update, context: ContextTypes.DEFAULT_TYPE, grade: str, sec_code: str):
    sec_data = db_get(f"/school_results/sections/grade_{grade}/{sec_code}") or {}
    is_closed = bool(sec_data.get("closed", False))

    keyboard = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"res_sec_{grade}_{sec_code}")]]
    if not is_closed:
        await edit_or_send(update, TEXTS["top_section_not_ready"].format(sec_code), InlineKeyboardMarkup(keyboard))
        return

    top_sec_list = db_get(f"/school_results/top_lists/by_section/{sec_code}")
    text = format_top_ranking_text(f"🏆 Top 1–10 in Class ({sec_code})", top_sec_list)
    await edit_or_send(update, text, InlineKeyboardMarkup(keyboard))


async def open_subject_picker_for_code(update: Update, context: ContextTypes.DEFAULT_TYPE, grade: str, sec_code: str):
    sec_data = db_get(f"/school_results/sections/grade_{grade}/{sec_code}") or {}
    subjects_map = sec_data.get("subjects") or {}
    avail_codes = list(subjects_map.keys()) if isinstance(subjects_map, dict) else []

    if not avail_codes:
        avail_codes = [code for _, code in GRADE_9_10_SUBJECTS]

    keyboard: list[list[InlineKeyboardButton]] = []
    for code in avail_codes:
        label = SUBJECT_NAME_MAP.get(code, code.upper())
        keyboard.append([InlineKeyboardButton(label, callback_data=f"res_pick_sub_{grade}_{sec_code}_{code}")])

    keyboard.append([InlineKeyboardButton(TEXTS["btn_back"], callback_data=f"res_sec_{grade}_{sec_code}")])
    await edit_or_send(update, f"📘 Section {sec_code} — Select a subject:", InlineKeyboardMarkup(keyboard))


async def prompt_4digit_code_input(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    grade: str,
    sec_code: str,
    mode: str,
    subject_code: str | None = None,
):
    clear_input_states(context)
    context.user_data["waiting_for_student_code"] = {
        "grade": grade,
        "section": sec_code,
        "mode": mode,
        "subject": subject_code,
    }
    back_cb = f"res_mode_each_{grade}_{sec_code}" if mode == "each" else f"res_sec_{grade}_{sec_code}"
    keyboard = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=back_cb)]]
    await edit_or_send(update, TEXTS["enter_4digit_code"], InlineKeyboardMarkup(keyboard))


async def lookup_and_show_student_result(update: Update, context: ContextTypes.DEFAULT_TYPE, code_str: str):
    ctx_info = context.user_data.get("waiting_for_student_code") or {}
    grade = ctx_info.get("grade")
    sec_code = ctx_info.get("section")
    mode = ctx_info.get("mode", "all")
    subject_code = ctx_info.get("subject")

    sec_data = db_get(f"/school_results/sections/grade_{grade}/{sec_code}") or {}
    students_map = sec_data.get("students") or {}
    student = students_map.get(code_str) if isinstance(students_map, dict) else None

    back_cb = f"res_sec_{grade}_{sec_code}"
    keyboard = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data=back_cb)]]

    if not isinstance(student, dict):
        await edit_or_send(update, TEXTS["code_not_found"].format(code_str), InlineKeyboardMarkup(keyboard))
        return

    context.user_data.pop("waiting_for_student_code", None)
    student_name = student.get("name", "Student")

    if mode == "each" and subject_code:
        subj_name = SUBJECT_NAME_MAP.get(subject_code, subject_code.upper())
        subj_records = (student.get("subjects") or {}).get(subject_code)
        lines = [
            f"👤 Student: {student_name} (Code: {code_str})",
            f"🏫 Grade {grade} • Section {sec_code} • {subj_name}",
            "",
        ]
        if isinstance(subj_records, list) and subj_records:
            for idx, entry in enumerate(subj_records, start=1):
                if isinstance(entry, dict):
                    exam_title = entry.get("exam", f"Assessment {idx}")
                    score_val = entry.get("score", "N/A")
                    lines.append(f"{idx}. {exam_title}: {score_val}")
                else:
                    lines.append(f"{idx}. Score: {entry}")
        elif subj_records is not None:
            lines.append(f"Score: {subj_records}")
        else:
            lines.append("No exam entries recorded for this subject yet.")

        await edit_or_send(update, "\n".join(lines), InlineKeyboardMarkup(keyboard))
    else:
        avg_val = student.get("average", "N/A")
        math_val = student.get("math", "N/A")
        eng_val = student.get("eng", "N/A")
        lines = [
            f"👤 Student: {student_name} (Code: {code_str})",
            f"🏫 Grade {grade} • Section {sec_code} — Overall Summary",
            "",
            f"📊 Overall Average: {avg_val}",
            f"📐 Maths: {math_val}",
            f"📖 English: {eng_val}",
        ]
        all_subj_scores = student.get("subjects")
        if isinstance(all_subj_scores, dict) and all_subj_scores:
            lines.append("\nSubject Breakdown:")
            for s_code, s_val in all_subj_scores.items():
                s_label = SUBJECT_NAME_MAP.get(s_code, s_code.upper())
                if isinstance(s_val, list):
                    latest = (
                        s_val[-1].get("score", s_val[-1])
                        if s_val and isinstance(s_val[-1], dict)
                        else (s_val[-1] if s_val else "N/A")
                    )
                    lines.append(f"• {s_label}: {latest}")
                else:
                    lines.append(f"• {s_label}: {s_val}")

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
    """Sends feedback (username + message) to ADMIN_CHAT_ID only."""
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
    """Sends support ticket (name, username, message) to ADMIN_CHAT_ID and maps message_id for direct admin reply."""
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
            # Store mapping in Firebase so replying to this message forwards the answer to the user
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
    """Forwards admin replies in ADMIN_CHAT_ID back to the student who submitted the support request."""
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
# 9. CALLBACK ROUTER & TEXT INPUT HANDLER
# ==========================================
async def handle_callbacks(update: Update, context: ContextTypes.DEFAULT_TYPE):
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
        unit_key = context.user_data.get("selected_unit", "unit_1")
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

    # --- Result Flow ---
    elif data == "menu_result":
        await open_result_menu(update, context)

    elif data == "res_history":
        await open_quiz_history(update, context)

    elif data.startswith("hist_view_"):
        idx = int(data.split("_")[2])
        await open_history_detail(update, context, idx)

    elif data == "res_grade_menu":
        await open_grade_result_menu(update, context)

    elif data == "res_top_all":
        await open_top_in_all(update, context)

    elif data.startswith("res_grade_"):
        grade = data.split("_")[2]
        await open_grade_sections_menu(update, context, grade)

    elif data.startswith("res_top_grade_"):
        grade = data.split("_")[3]
        await open_top_in_grade(update, context, grade)

    elif data.startswith("res_sec_"):
        parts = data.split("_")
        grade, sec_code = parts[2], parts[3]
        await open_section_options(update, context, grade, sec_code)

    elif data.startswith("res_top_sec_"):
        parts = data.split("_")
        grade, sec_code = parts[3], parts[4]
        await open_top_in_section(update, context, grade, sec_code)

    elif data.startswith("res_mode_each_"):
        parts = data.split("_")
        grade, sec_code = parts[3], parts[4]
        await open_subject_picker_for_code(update, context, grade, sec_code)

    elif data.startswith("res_mode_all_"):
        parts = data.split("_")
        grade, sec_code = parts[3], parts[4]
        await prompt_4digit_code_input(update, context, grade, sec_code, mode="all")

    elif data.startswith("res_pick_sub_"):
        parts = data.split("_")
        grade, sec_code, sub_code = parts[3], parts[4], parts[5]
        await prompt_4digit_code_input(update, context, grade, sec_code, mode="each", subject_code=sub_code)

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


async def handle_text_messages(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.text:
        return

    # If this message is an admin reply inside ADMIN_CHAT_ID, route it back to the student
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
            back_cb = f"res_mode_each_{grade}_{sec_code}" if mode == "each" else f"res_sec_{grade}_{sec_code}"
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


# ==========================================
# 10. MAIN ENTRY POINT
# ==========================================
def main():
    seed_initial_questions_if_empty()
    threading.Thread(target=run_web_server, daemon=True).start()

    token = os.environ.get("BOT_TOKEN")
    if not token:
        print("Error: BOT_TOKEN environment variable not set.")
        return

    app = ApplicationBuilder().token(token).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text_messages))
    app.add_handler(CallbackQueryHandler(handle_callbacks))

    print("FAF Quiz Bot (Quiz + Result + About Us + Support) is running...")
    app.run_polling()


if __name__ == "__main__":
    main()
