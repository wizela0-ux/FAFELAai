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
# 2. FIREBASE REALTIME DATABASE CONFIG & SEED
# ==========================================
FIREBASE_DB_URL = os.environ.get(
    "FIREBASE_DB_URL", "https://faf-quiz-default-rtdb.firebaseio.com"
).rstrip("/")

# Initial structured data for Grade 11 Maths Unit 1 (Sequences & Series)
# Can be seeded to Firebase RTDB and later edited/expanded via Admin Dashboard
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


def seed_initial_questions_if_empty():
    """Seeds Grade 11 common math unit_1 into Firebase RTDB if not already present."""
    path = "/quiz_bank/grade_11/common/math/units/unit_1.json"
    url = f"{FIREBASE_DB_URL}{path}"
    try:
        res = requests.get(url, timeout=8)
        if res.status_code == 200 and not res.json():
            requests.put(url, json=INITIAL_UNIT_1_DATA, timeout=8)
    except Exception as e:
        print(f"[Firebase Seed Warning] {e}")


def fetch_unit_questions(grade: str, stream: str | None, subject_code: str, unit_key: str) -> list[dict]:
    """Fetches ordered questions for a given grade, stream/common, subject, and unit from Firebase RTDB."""
    if grade in ("11", "12") and subject_code in ("math", "eng"):
        path = f"/quiz_bank/grade_{grade}/common/{subject_code}/units/{unit_key}/questions.json"
    elif grade in ("11", "12") and stream:
        path = f"/quiz_bank/grade_{grade}/{stream}/{subject_code}/units/{unit_key}/questions.json"
    else:
        path = f"/quiz_bank/grade_{grade}/{subject_code}/units/{unit_key}/questions.json"

    url = f"{FIREBASE_DB_URL}{path}"
    try:
        res = requests.get(url, timeout=8)
        if res.status_code == 200:
            data = res.json()
            if isinstance(data, dict):
                # Sort keys like q1, q2, ..., q10 naturally
                def sort_key(k: str):
                    num_part = "".join(ch for ch in k if ch.isdigit())
                    return (int(num_part) if num_part else 999999, k)

                ordered_items = [data[k] for k in sorted(data.keys(), key=sort_key) if isinstance(data[k], dict)]
                return ordered_items
            elif isinstance(data, list):
                return [item for item in data if isinstance(item, dict)]
    except Exception as e:
        print(f"[Firebase Fetch Error] {e}")

    # Fallback only if Firebase has grade_11 common math unit_1 and network/auth isn't ready yet
    if grade == "11" and subject_code == "math" and unit_key == "unit_1":
        q_map = INITIAL_UNIT_1_DATA["questions"]
        return [q_map[k] for k in sorted(q_map.keys(), key=lambda x: int(x[1:]))]
    return []


# ==========================================
# 3. UI TEXTS (ENGLISH ONLY)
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
    "btn_restart_quiz": "🔄 Start New",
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


# ==========================================
# 5. COMMANDS & MAIN MENU
# ==========================================
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await delete_user_message(update)
    await show_main_menu(update, context)


async def show_main_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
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


async def open_grade_selection(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.pop("waiting_for_custom_count", None)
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

    # Check Unit 1 from Firebase RTDB / structured store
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


# ==========================================
# 6. QUIZ START, NAVIGATION & SUMMARY
# ==========================================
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

    for idx in range(q_count):
        q_data = questions[idx]
        q_txt = q_data.get("question", "")
        options = q_data.get("options", [])
        correct_idx = q_data.get("correct", 0)
        exp_txt = q_data.get("explanation", "")
        user_idx = answers.get(idx)

        correct_opt_txt = options[correct_idx] if 0 <= correct_idx < len(options) else "N/A"
        user_opt_txt = options[user_idx] if isinstance(user_idx, int) and 0 <= user_idx < len(options) else "No answer"

        if user_idx == correct_idx:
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

    full_text = f"{header}\n" + "\n".join(review_lines)

    # Split safely if exceeding Telegram's 4096-character limit
    chunks = [full_text[i : i + 3900] for i in range(0, len(full_text), 3900)] or [full_text]

    keyboard = [
        [InlineKeyboardButton(TEXTS["btn_try_again"], callback_data="back_to_qcount")],
        [InlineKeyboardButton(TEXTS["btn_main_menu"], callback_data="main_menu")],
    ]

    if len(chunks) == 1:
        await edit_or_send(update, chunks[0], InlineKeyboardMarkup(keyboard))
    else:
        for part in chunks[:-1]:
            if update.callback_query and update.callback_query.message:
                await update.callback_query.message.reply_text(part)
            elif update.message:
                await update.message.reply_text(part)
        await edit_or_send(update, chunks[-1], InlineKeyboardMarkup(keyboard))


# ==========================================
# 7. CALLBACK ROUTER & CUSTOM TEXT INPUT
# ==========================================
async def handle_callbacks(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not query:
        return
    data = query.data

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
        context.user_data.pop("waiting_for_custom_count", None)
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

    elif data in ("menu_result", "menu_support", "menu_about"):
        # Placeholders to be designed in the next stages
        keyboard = [[InlineKeyboardButton(TEXTS["btn_back"], callback_data="main_menu")]]
        await edit_or_send(update, "⏳ This section will be built in the next step.", InlineKeyboardMarkup(keyboard))


async def handle_text_messages(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.text:
        return

    chat_id = update.effective_chat.id if update.effective_chat else None
    raw_text = update.message.text.strip()
    await delete_user_message(update)

    if not context.user_data.get("waiting_for_custom_count"):
        return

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


# ==========================================
# 8. MAIN ENTRY POINT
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

    print("FAF Quiz Bot (Quiz Module) is running...")
    app.run_polling()


if __name__ == "__main__":
    main()
