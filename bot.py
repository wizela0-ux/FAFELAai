import os
import io
import csv
import json
import random
import logging
from datetime import datetime
from typing import Dict, Any, List, Optional, Tuple

import requests
from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ReplyKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardRemove,
)
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)

# ---------------------------------------------------------
# 1. CONFIGURATION & CONSTANTS
# ---------------------------------------------------------
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("FAF_QUIZ_BOT")

BOT_TOKEN = os.getenv("BOT_TOKEN", "YOUR_TELEGRAM_BOT_TOKEN")
FIREBASE_DB_URL = os.getenv(
    "FIREBASE_DB_URL", "https://your-project-default-rtdb.firebaseio.com"
).rstrip("/")
SUPER_ADMIN_ID = int(os.getenv("SUPER_ADMIN_ID", "0"))

GRADES = ["9", "10", "11", "12"]
STREAM_GRADES = {"11", "12"}
STREAMS = ["Natural Science", "Social Science"]

SUBJECTS_BY_GRADE_STREAM = {
    "9": [
        "Mathematics",
        "Physics",
        "Chemistry",
        "Biology",
        "English",
        "Amharic",
        "Geography",
        "History",
        "ICT",
        "Citizenship",
    ],
    "10": [
        "Mathematics",
        "Physics",
        "Chemistry",
        "Biology",
        "English",
        "Amharic",
        "Geography",
        "History",
        "ICT",
        "Citizenship",
    ],
    "11": {
        "Natural Science": [
            "Mathematics",
            "Physics",
            "Chemistry",
            "Biology",
            "English",
            "Agriculture",
            "ICT",
        ],
        "Social Science": [
            "Mathematics",
            "Geography",
            "History",
            "Economics",
            "English",
            "General Business",
            "ICT",
        ],
    },
    "12": {
        "Natural Science": [
            "Mathematics",
            "Physics",
            "Chemistry",
            "Biology",
            "English",
            "Agriculture",
            "ICT",
        ],
        "Social Science": [
            "Mathematics",
            "Geography",
            "History",
            "Economics",
            "English",
            "General Business",
            "ICT",
        ],
    },
}

DEFAULT_QUIZ_BANK = {
    "9": {
        "Mathematics": {
            "Unit 1": [
                {
                    "q": "What is the value of 3² + 4²?",
                    "options": ["7", "12", "25", "49"],
                    "ans": 2,
                },
                {
                    "q": "Simplify: 5x - 2x + 7",
                    "options": ["3x + 7", "7x + 7", "3x - 7", "10x"],
                    "ans": 0,
                },
            ]
        }
    },
    "10": {
        "Mathematics": {
            "Unit 1": [
                {
                    "q": "If f(x) = 2x + 3, what is f(4)?",
                    "options": ["8", "10", "11", "14"],
                    "ans": 2,
                }
            ]
        }
    },
    "11": {
        "Natural Science": {
            "Physics": {
                "Unit 1": [
                    {
                        "q": "SI unit of acceleration is:",
                        "options": ["m/s", "m/s²", "N", "J/s"],
                        "ans": 1,
                    }
                ]
            }
        },
        "Social Science": {
            "Economics": {
                "Unit 1": [
                    {
                        "q": "Scarcity in economics means:",
                        "options": [
                            "Unlimited resources",
                            "Unlimited wants vs limited resources",
                            "Zero production",
                            "High inflation only",
                        ],
                        "ans": 1,
                    }
                ]
            }
        },
    },
    "12": {
        "Natural Science": {
            "Biology": {
                "Unit 1": [
                    {
                        "q": "Which organelle is the powerhouse of the cell?",
                        "options": ["Ribosome", "Mitochondria", "Golgi body", "Nucleus"],
                        "ans": 1,
                    }
                ]
            }
        },
        "Social Science": {
            "History": {
                "Unit 1": [
                    {
                        "q": "Which period focuses on ancient human civilizations?",
                        "options": ["Ancient History", "Modern Era", "Digital Age", "Space Age"],
                        "ans": 0,
                    }
                ]
            }
        },
    },
}


# ---------------------------------------------------------
# 2. FIREBASE REST CLIENT
# ---------------------------------------------------------
class FirebaseClient:
    def __init__(self, base_url: str):
        self.base_url = base_url.rstrip("/")

    def _url(self, path: str) -> str:
        clean = path.strip("/")
        return f"{self.base_url}/{clean}.json" if clean else f"{self.base_url}/.json"

    def get(self, path: str) -> Any:
        try:
            r = requests.get(self._url(path), timeout=15)
            r.raise_for_status()
            return r.json()
        except Exception as e:
            logger.error(f"Firebase GET error [{path}]: {e}")
            return None

    def put(self, path: str, data: Any) -> bool:
        try:
            r = requests.put(self._url(path), json=data, timeout=15)
            r.raise_for_status()
            return True
        except Exception as e:
            logger.error(f"Firebase PUT error [{path}]: {e}")
            return False

    def patch(self, path: str, data: Dict[str, Any]) -> bool:
        try:
            r = requests.patch(self._url(path), json=data, timeout=15)
            r.raise_for_status()
            return True
        except Exception as e:
            logger.error(f"Firebase PATCH error [{path}]: {e}")
            return False

    def delete(self, path: str) -> bool:
        try:
            r = requests.delete(self._url(path), timeout=15)
            r.raise_for_status()
            return True
        except Exception as e:
            logger.error(f"Firebase DELETE error [{path}]: {e}")
            return False


db = FirebaseClient(FIREBASE_DB_URL)


# ---------------------------------------------------------
# 3. ROLE & PERMISSION HELPERS
# ---------------------------------------------------------
def get_all_admins() -> Dict[str, Dict[str, Any]]:
    data = db.get("admins") or {}
    return data if isinstance(data, dict) else {}


def get_admin_role_record(user_id: int) -> Optional[Dict[str, Any]]:
    if SUPER_ADMIN_ID and int(user_id) == int(SUPER_ADMIN_ID):
        return {
            "user_id": int(user_id),
            "role": "super_admin",
            "label": "Super Admin",
        }
    admins = get_all_admins()
    rec = admins.get(str(user_id))
    if isinstance(rec, dict):
        rec.setdefault("user_id", int(user_id))
        return rec
    return None


def is_any_admin(user_id: int) -> bool:
    return get_admin_role_record(user_id) is not None


def is_super_admin(user_id: int) -> bool:
    return SUPER_ADMIN_ID and int(user_id) == int(SUPER_ADMIN_ID)


def is_director(user_id: int) -> bool:
    rec = get_admin_role_record(user_id)
    return bool(rec and rec.get("role") in ("super_admin", "director"))


def can_manage_admins(user_id: int) -> bool:
    return is_director(user_id)


def can_remove_target_admin(actor_id: int, target_id: int) -> Tuple[bool, str]:
    if int(target_id) == int(SUPER_ADMIN_ID):
        return False, "👑 Super Adminን ማንም ማስወገድ አይችልም!"
    if is_super_admin(actor_id):
        return True, "OK"
    if is_director(actor_id):
        return True, "OK"
    return False, "❌ ይህን የማድረግ ስልጣን የለህም።"


def can_edit_subject(
    user_id: int,
    grade: str,
    section: str,
    subject: str,
    stream: Optional[str] = None,
) -> bool:
    rec = get_admin_role_record(user_id)
    if not rec:
        return False
    role = rec.get("role")
    if role in ("super_admin", "director"):
        return True
    if role == "homeroom":
        # ስምጠሪ በ Each Subject ውስጥ እጁን ማስገባት አይችልም!
        return False
    if role == "teacher":
        if str(rec.get("grade")) != str(grade):
            return False
        if stream and rec.get("stream") and str(rec.get("stream")) != str(stream):
            return False
        if str(rec.get("subject", "")).lower() != str(subject).lower():
            return False
        allowed_sections = rec.get("sections", [])
        if allowed_sections and str(section).upper() not in [
            str(s).upper() for s in allowed_sections
        ]:
            return False
        return True
    return False


def can_manage_section(
    user_id: int, grade: str, section: str, stream: Optional[str] = None
) -> bool:
    rec = get_admin_role_record(user_id)
    if not rec:
        return False
    role = rec.get("role")
    if role in ("super_admin", "director"):
        return True
    if role == "homeroom":
        if str(rec.get("grade")) != str(grade):
            return False
        if stream and rec.get("stream") and str(rec.get("stream")) != str(stream):
            return False
        if str(rec.get("section", "")).upper() != str(section).upper():
            return False
        return True
    return False


def register_user_activity(user) -> None:
    if not user:
        return
    uid = str(user.id)
    existing = db.get(f"users/{uid}") or {}
    payload = {
        "user_id": user.id,
        "first_name": user.first_name or "",
        "username": user.username or "",
        "last_seen": datetime.utcnow().isoformat(),
    }
    if not existing.get("joined_at"):
        payload["joined_at"] = datetime.utcnow().isoformat()
    db.patch(f"users/{uid}", payload)


# ---------------------------------------------------------
# 4. DATA PATHS & SCORING HELPERS
# ---------------------------------------------------------
def section_key(grade: str, section: str, stream: Optional[str] = None) -> str:
    sec = section.strip().upper()
    if grade in STREAM_GRADES and stream:
        st = stream.strip().replace(" ", "_")
        return f"G{grade}_{st}_{sec}"
    return f"G{grade}_{sec}"


def get_subjects_for(grade: str, stream: Optional[str] = None) -> List[str]:
    if grade in STREAM_GRADES:
        st = stream if stream in STREAMS else "Natural Science"
        return SUBJECTS_BY_GRADE_STREAM[grade][st]
    return SUBJECTS_BY_GRADE_STREAM.get(grade, [])


def generate_unique_4digit_code() -> str:
    existing_codes = set()
    sections = db.get("school_sections") or {}
    if isinstance(sections, dict):
        for sec_data in sections.values():
            if isinstance(sec_data, dict):
                students = sec_data.get("students") or {}
                if isinstance(students, dict):
                    for st in students.values():
                        if isinstance(st, dict) and st.get("code"):
                            existing_codes.add(str(st["code"]))

    results = db.get("school_results") or {}
    if isinstance(results, dict):
        for sec_res in results.values():
            if isinstance(sec_res, dict):
                by_code = sec_res.get("by_code") or {}
                if isinstance(by_code, dict):
                    existing_codes.update(str(k) for k in by_code.keys())

    for _ in range(500):
        code = str(random.randint(1000, 9999))
        if code not in existing_codes:
            return code
    return str(random.randint(1000, 9999))


def compute_subject_total_and_map(
    sec_results: Dict[str, Any], subject: str
) -> Tuple[Dict[str, float], List[str]]:
    """
    በአንድ ሴክሽን ስር ለአንድ ትምህርት የተመዘገቡ ፈተናዎችን ድምር (Total / Sum) ያሰላል።
    የተመለሰው: (code -> total_score, list_of_exam_titles)
    """
    by_code = sec_results.get("by_code") or {}
    exam_titles_order = sec_results.get("exam_titles") or []
    totals: Dict[str, float] = {}

    for code, entry in by_code.items():
        if not isinstance(entry, dict):
            continue
        subj_map = (entry.get("subjects") or {}).get(subject) or {}
        if isinstance(subj_map, dict):
            s_total = sum(float(v) for v in subj_map.values() if isinstance(v, (int, float)))
            totals[str(code)] = round(s_total, 2)
        else:
            totals[str(code)] = 0.0

    return totals, list(exam_titles_order)


def build_auto_roster_from_subjects(
    grade: str, section: str, stream: Optional[str] = None
) -> Dict[str, Any]:
    """
    Each Subject ውጤቶችን በመጠቀም በራሱ ጊዜ ሮስተር ያዘጋጃል።
    """
    s_key = section_key(grade, section, stream)
    sec_meta = db.get(f"school_sections/{s_key}") or {}
    students = sec_meta.get("students") or {}
    sec_results = db.get(f"school_results/{s_key}") or {}
    subjects = get_subjects_for(grade, stream)

    roster_rows = {}
    for code, st_info in students.items():
        if not isinstance(st_info, dict):
            continue
        name = st_info.get("name", f"Student_{code}")
        per_subj = {}
        grand_total = 0.0
        for subj in subjects:
            t_map, _ = compute_subject_total_and_map(sec_results, subj)
            val = t_map.get(str(code), 0.0)
            per_subj[subj] = val
            grand_total += val
        avg = round(grand_total / len(subjects), 2) if subjects else 0.0
        roster_rows[str(code)] = {
            "name": name,
            "subjects": per_subj,
            "total": round(grand_total, 2),
            "average": avg,
        }

    auto_roster = {
        "generated_at": datetime.utcnow().isoformat(),
        "section_key": s_key,
        "subjects": subjects,
        "students": roster_rows,
    }
    db.put(f"school_rosters/{s_key}/auto_roster", auto_roster)
    return auto_roster


def compare_rosters(
    auto_roster: Dict[str, Any], submitted_rows: List[Dict[str, Any]]
) -> Tuple[bool, List[str]]:
    """
    Auto Roster እና Homeroom Rosterን ያነጻጽራል።
    ልዩነት ወይም ክፍተት ካለ የትኛው ቦታ እንደሆነ ዝርዝር ይመልሳል።
    """
    mismatches: List[str] = []
    auto_students = auto_roster.get("students") or {}

    # Name -> code lookup
    name_to_code = {
        str(info.get("name", "")).strip().lower(): str(code)
        for code, info in auto_students.items()
    }

    for idx, row in enumerate(submitted_rows, start=1):
        raw_name = str(row.get("name", "")).strip()
        code = str(row.get("code", "")).strip()
        if not code and raw_name.lower() in name_to_code:
            code = name_to_code[raw_name.lower()]

        if not code or code not in auto_students:
            mismatches.append(
                f"• ረድፍ {idx} ({raw_name or code}): በAuto Roster ውስጥ ያልተመዘገበ ወይም ስሙ/ኮዱ ያልተመሳሰለ ተማሪ።"
            )
            continue

        auto_st = auto_students[code]
        if raw_name and raw_name.lower() != str(auto_st.get("name", "")).strip().lower():
            mismatches.append(
                f"• ኮድ {code} ({auto_st.get('name')}): የተገባው ስም '{raw_name}' ከተመዘገበው '{auto_st.get('name')}' ጋር አይመሳሰልም።"
            )

        # Subject-by-subject check if provided
        for subj, sub_val in (row.get("subjects") or {}).items():
            if subj in (auto_st.get("subjects") or {}):
                auto_val = float(auto_st["subjects"][subj])
                if abs(auto_val - float(sub_val)) > 0.01:
                    mismatches.append(
                        f"• {auto_st.get('name')} [{code}] - {subj}: Auto Roster = {auto_val}፣ የገባው = {sub_val}"
                    )

        if "total" in row and row["total"] is not None:
            auto_tot = float(auto_st.get("total", 0.0))
            if abs(auto_tot - float(row["total"])) > 0.01:
                mismatches.append(
                    f"• {auto_st.get('name')} [{code}] - Total: Auto Roster = {auto_tot}፣ የገባው = {row['total']}"
                )

    return (len(mismatches) == 0), mismatches


# ---------------------------------------------------------
# 5. KEYBOARDS (MAIN MENU & ADMIN DASHBOARD)
# ---------------------------------------------------------
def main_menu_keyboard(user_id: int) -> ReplyKeyboardMarkup:
    rows = [
        [KeyboardButton("📝 Quiz"), KeyboardButton("📊 Result")],
    ]
    if is_any_admin(user_id):
        rows.append([KeyboardButton("🛠 Admin Dashboard")])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


def admin_dashboard_inline(user_id: int) -> InlineKeyboardMarkup:
    buttons = [
        [
            InlineKeyboardButton("📊 Manage Result", callback_data="adm_menu:result"),
            InlineKeyboardButton("🏫 Manage Section", callback_data="adm_menu:section"),
        ],
        [
            InlineKeyboardButton("📚 Manage Quiz", callback_data="adm_menu:quiz"),
            InlineKeyboardButton("🔢 Manage Code", callback_data="adm_menu:code"),
        ],
    ]
    if can_manage_admins(user_id):
        buttons.append(
            [InlineKeyboardButton("👥 Manage Admin", callback_data="adm_menu:admin")]
        )
    buttons.append(
        [
            InlineKeyboardButton("📈 Status", callback_data="adm_menu:status"),
            InlineKeyboardButton("📢 Broadcast", callback_data="adm_menu:broadcast"),
        ]
    )
    return InlineKeyboardMarkup(buttons)


def grade_inline_keyboard(prefix: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Grade 9", callback_data=f"{prefix}:9"),
                InlineKeyboardButton("Grade 10", callback_data=f"{prefix}:10"),
            ],
            [
                InlineKeyboardButton("Grade 11", callback_data=f"{prefix}:11"),
                InlineKeyboardButton("Grade 12", callback_data=f"{prefix}:12"),
            ],
        ]
    )


def stream_inline_keyboard(prefix: str, grade: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "🔬 Natural Science",
                    callback_data=f"{prefix}:{grade}:Natural Science",
                ),
                InlineKeyboardButton(
                    "🌍 Social Science",
                    callback_data=f"{prefix}:{grade}:Social Science",
                ),
            ]
        ]
    )


# ---------------------------------------------------------
# 6. START & MAIN MENU HANDLERS
# ---------------------------------------------------------
async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    register_user_activity(user)
    context.user_data.clear()

    role_rec = get_admin_role_record(user.id)
    role_badge = ""
    if role_rec:
        role_badge = f"\n🔑 ደረጃ: *{role_rec.get('role', '').upper()}*"

    text = (
        f"👋 እንኳን ወደ *FAF Quiz & Academic Portal* በደህና መጡ፣ *{user.first_name}*!{role_badge}\n\n"
        "ከታች ካሉት አማራጮች የሚፈልጉትን ይምረጡ፦\n"
        "• *📝 Quiz*: የ9–12ኛ ክፍል ጥያቄዎችን መለማመድ\n"
        "• *📊 Result*: የQuiz ታሪክ ወይም በ4-digit code የክፍል ውጤት ማየት"
    )
    await update.message.reply_text(
        text, parse_mode="Markdown", reply_markup=main_menu_keyboard(user.id)
    )


async def text_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    register_user_activity(user)
    msg = (update.message.text or "").strip()
    state = context.user_data.get("state")

    # Top-level buttons
    if msg == "📝 Quiz":
        context.user_data.clear()
        await update.message.reply_text(
            "📚 *Quiz* ለመጀመር ክፍል ይምረጡ፦",
            parse_mode="Markdown",
            reply_markup=grade_inline_keyboard("qz_grade"),
        )
        return

    if msg == "📊 Result":
        context.user_data.clear()
        kb = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        "🕒 My Quiz History", callback_data="res_mode:quiz_hist"
                    )
                ],
                [
                    InlineKeyboardButton(
                        "🏫 Grade Result (4-Digit Code)",
                        callback_data="res_mode:grade_res",
                    )
                ],
            ]
        )
        await update.message.reply_text(
            "📊 የትኛውን ውጤት ማየት ይፈልጋሉ?",
            parse_mode="Markdown",
            reply_markup=kb,
        )
        return

    if msg == "🛠 Admin Dashboard":
        context.user_data.clear()
        if not is_any_admin(user.id):
            await update.message.reply_text("❌ የAdmin Dashboard መዳረሻ የለህም።")
            return
        rec = get_admin_role_record(user.id)
        await update.message.reply_text(
            f"🛠 *Admin Dashboard*\nደረጃህ: *{rec.get('role')}*",
            parse_mode="Markdown",
            reply_markup=admin_dashboard_inline(user.id),
        )
        return

    # State-driven text inputs
    if state == "awaiting_student_code_for_result":
        await handle_student_code_lookup(update, context, msg)
        return

    if state == "awaiting_exam_titles_in_order":
        await handle_exam_titles_input(update, context, msg)
        return

    if state == "awaiting_edit_title_name":
        await handle_edit_title_name(update, context, msg)
        return

    if state == "awaiting_find_code_query":
        await handle_find_code_query(update, context, msg)
        return

    if state == "awaiting_add_admin_id":
        await handle_add_admin_id(update, context, msg)
        return

    if state == "awaiting_teacher_sections":
        await handle_teacher_sections_input(update, context, msg)
        return

    if state == "awaiting_broadcast_message":
        await handle_broadcast_send(update, context, msg)
        return

    await update.message.reply_text(
        "እባክዎ ከታች ካሉት ቁልፎች አንዱን ይምረጡ ወይም `/start` ይጠቀሙ።",
        reply_markup=main_menu_keyboard(user.id),
    )


# ---------------------------------------------------------
# 7. STUDENT RESULT VIEW (WITH ALL = SUM OF EACH SUBJECT)
# ---------------------------------------------------------
async def handle_student_code_lookup(
    update: Update, context: ContextTypes.DEFAULT_TYPE, code_input: str
) -> None:
    code = code_input.strip()
    if not (code.isdigit() and len(code) == 4):
        await update.message.reply_text("⚠️ እባክዎ ትክክለኛ የ4-digit ኮድ ያስገቡ (ለምሳሌ `1042`)።")
        return

    grade = context.user_data.get("res_grade")
    stream = context.user_data.get("res_stream")
    section = context.user_data.get("res_section")
    s_key = section_key(grade, section, stream)

    sec_meta = db.get(f"school_sections/{s_key}") or {}
    students = sec_meta.get("students") or {}
    st_info = students.get(code)

    if not st_info:
        await update.message.reply_text(
            f"❌ በ *{s_key}* ውስጥ `{code}` በሚል ኮድ የተመዘገበ ተማሪ አልተገኘም።",
            parse_mode="Markdown",
        )
        return

    sec_results = db.get(f"school_results/{s_key}") or {}
    subjects = get_subjects_for(grade, stream)

    # All ሲመረጥ የእያንዳንዱ Each Subject ውጤት ድምር (Total / Sum) ብቻ ይቀመጣል
    lines = [
        f"🎓 *የተማሪ ውጤት ሪፖርት*",
        f"• ስም: *{st_info.get('name', 'N/A')}*",
        f"• ኮድ: `{code}` | ሴክሽን: *{s_key}*",
        "──────────────────────",
        "📌 *የእያንዳንዱ ትምህርት ድምር (Each Subject Total):*",
    ]

    grand_total = 0.0
    for subj in subjects:
        t_map, _ = compute_subject_total_and_map(sec_results, subj)
        subj_total = float(t_map.get(code, 0.0))
        grand_total += subj_total
        lines.append(f"• {subj}: *{subj_total:g}*")

    avg = round(grand_total / len(subjects), 2) if subjects else 0.0
    lines.append("──────────────────────")
    lines.append(f"🧮 *ጠቅላላ ድምር (Grand Total):* `{grand_total:g}`")
    lines.append(f"📊 *አማካኝ (Average):* `{avg}`")

    context.user_data.pop("state", None)
    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


# ---------------------------------------------------------
# 8. MANAGE RESULT: FILE UPLOAD, TITLES, EDIT & DELETE TITLE+SCORES, ROSTER CHECK
# ---------------------------------------------------------
async def handle_document_upload(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    user = update.effective_user
    if not is_any_admin(user.id):
        return

    doc = update.message.document
    if not doc:
        return

    mode = context.user_data.get("upload_mode")
    if mode not in ("each_subject_file", "homeroom_roster_file"):
        await update.message.reply_text(
            "⚠️ ፋይል ለማስገባት መጀመሪያ ከ *Manage Result* ውስጥ አማራጭ ይምረጡ።",
            parse_mode="Markdown",
        )
        return

    file_obj = await doc.get_file()
    raw_bytes = await file_obj.download_as_bytearray()
    text_data = raw_bytes.decode("utf-8-sig", errors="ignore")

    reader = csv.reader(io.StringIO(text_data))
    rows = [r for r in reader if any(cell.strip() for cell in r)]
    if not rows:
        await update.message.reply_text("❌ ፋይሉ ባዶ ነው ወይም ሊነበብ አልቻለም።")
        return

    grade = context.user_data["target_grade"]
    stream = context.user_data.get("target_stream")
    section = context.user_data["target_section"]
    s_key = section_key(grade, section, stream)

    if mode == "each_subject_file":
        subject = context.user_data["target_subject"]
        if not can_edit_subject(user.id, grade, section, subject, stream):
            await update.message.reply_text(
                f"❌ ለ *{s_key} - {subject}* ውጤት የማስገባት ስልጣን የለህም።",
                parse_mode="Markdown",
            )
            return

        # ፋይሉ ከላይ ያሉትን የውጤት አምዶች/ቁጥሮች ይለያል (Name/Code ከተለየ በኋላ ያሉት score columns)
        header = rows[0]
        score_col_indices = []
        for idx, col in enumerate(header):
            c_low = col.strip().lower()
            if c_low not in ("name", "student", "student_name", "code", "id", "no", "#"):
                score_col_indices.append(idx)

        parsed_entries = []
        for r in rows[1:]:
            if not r:
                continue
            ident = r[0].strip()
            scores = []
            for c_idx in score_col_indices:
                if c_idx < len(r) and r[c_idx].strip() != "":
                    try:
                        scores.append(float(r[c_idx].strip()))
                    except ValueError:
                        scores.append(0.0)
            parsed_entries.append({"ident": ident, "scores": scores})

        num_exams = len(score_col_indices)
        context.user_data["pending_subject_upload"] = {
            "s_key": s_key,
            "subject": subject,
            "entries": parsed_entries,
            "num_exams": num_exams,
        }
        context.user_data["state"] = "awaiting_exam_titles_in_order"

        await update.message.reply_text(
            f"✅ ፋይሉ ተነቧል (*{num_exams}* የውጤት አምዶች ተገኝተዋል)።\n"
            f"እባክዎ የፈተና ርዕሶችን **በቅደም ተከተል (in order)** በኮማ (`,`) ለይተው ያስገቡ\n"
            f"(ለምሳሌ: `Quiz 1, Mid Exam, Final Exam`):",
            parse_mode="Markdown",
        )
        return

    if mode == "homeroom_roster_file":
        if not can_manage_section(user.id, grade, section, stream):
            await update.message.reply_text(
                f"❌ ለ *{s_key}* ሮስተር የማስገባት ስልጣን የለህም።", parse_mode="Markdown"
            )
            return

        header = [h.strip() for h in rows[0]]
        submitted_rows = []
        for r in rows[1:]:
            row_obj: Dict[str, Any] = {
                "code": r[0].strip() if len(r) > 0 else "",
                "name": r[1].strip() if len(r) > 1 else "",
                "subjects": {},
            }
            for i in range(2, len(header)):
                h_name = header[i]
                if i < len(r) and r[i].strip() != "":
                    try:
                        val = float(r[i].strip())
                        if h_name.lower() in ("total", "grand_total"):
                            row_obj["total"] = val
                        else:
                            row_obj["subjects"][h_name] = val
                    except ValueError:
                        pass
            submitted_rows.append(row_obj)

        # በEach Subject ውጤቶች መሰረት ሮስተር በራሱ ይሰራል
        auto_roster = build_auto_roster_from_subjects(grade, section, stream)
        is_match, mismatches = compare_rosters(auto_roster, submitted_rows)

        db.put(f"school_rosters/{s_key}/homeroom_roster", submitted_rows)
        context.user_data.pop("upload_mode", None)

        if is_match:
            db.patch(
                f"school_rosters/{s_key}",
                {"status": "verified_matched", "updated_at": datetime.utcnow().isoformat()},
            )
            await update.message.reply_text(
                f"✅ *ሮስተሩ ተመሳሳይ ሆኗል!* ({s_key})\n"
                "በEach Subject ከተሰራው Auto Roster ጋር ሙሉ በሙሉ ይመሳሰላል፤ ውጤቱ ተረጋግጦ አድጓል።",
                parse_mode="Markdown",
            )
        else:
            db.patch(
                f"school_rosters/{s_key}",
                {"status": "mismatch_needs_verify", "updated_at": datetime.utcnow().isoformat()},
            )
            diff_preview = "\n".join(mismatches[:20])
            await update.message.reply_text(
                f"⚠️ *ልዩነት ወይም ክፍተት ተገኝቷል!* ({s_key})\n"
                "ከEach Subject Auto Roster ጋር የማይመሳሰሉ ቦታዎች፦\n"
                f"{diff_preview}\n\n"
                "👉 እባክዎ ከላይ የተጠቀሱትን ቦታዎች *አረጋግጥ (Verify)* እና እንደገና አስተካክል።",
                parse_mode="Markdown",
            )


async def handle_exam_titles_input(
    update: Update, context: ContextTypes.DEFAULT_TYPE, raw_titles: str
) -> None:
    pending = context.user_data.get("pending_subject_upload")
    if not pending:
        return

    titles = [t.strip() for t in raw_titles.split(",") if t.strip()]
    num_exams = pending["num_exams"]
    if len(titles) != num_exams:
        await update.message.reply_text(
            f"⚠️ በፋይሉ ውስጥ *{num_exams}* የውጤት አምዶች አሉ፤ እባክዎ በትክክል *{num_exams}* ርዕሶችን በቅደም ተከተል በኮማ ለይተው ያስገቡ።",
            parse_mode="Markdown",
        )
        return

    s_key = pending["s_key"]
    subject = pending["subject"]
    entries = pending["entries"]

    sec_meta = db.get(f"school_sections/{s_key}") or {}
    students = sec_meta.get("students") or {}
    name_to_code = {
        str(info.get("name", "")).strip().lower(): str(code)
        for code, info in students.items()
    }

    sec_results = db.get(f"school_results/{s_key}") or {"by_code": {}, "exam_titles": []}
    by_code = sec_results.get("by_code") or {}
    existing_titles = sec_results.get("exam_titles") or []

    for t in titles:
        if t not in existing_titles:
            existing_titles.append(t)

    unmatched = []
    over_hundred_warnings = []

    for item in entries:
        ident = item["ident"]
        code = ident if ident in students else name_to_code.get(ident.lower())
        if not code:
            unmatched.append(ident)
            continue

        by_code.setdefault(code, {"name": students[code].get("name", ""), "subjects": {}})
        by_code[code]["subjects"].setdefault(subject, {})

        for idx, title in enumerate(titles):
            if idx < len(item["scores"]):
                val = item["scores"][idx]
                if val > 100:
                    over_hundred_warnings.append(f"{students[code].get('name')} ({title}: {val})")
                by_code[code]["subjects"][subject][title] = val

    sec_results["by_code"] = by_code
    sec_results["exam_titles"] = existing_titles
    db.put(f"school_results/{s_key}", sec_results)

    # Auto Roster በራሱ እንዲዘጋጅ ማድረግ
    build_auto_roster_from_subjects(
        context.user_data["target_grade"],
        context.user_data["target_section"],
        context.user_data.get("target_stream"),
    )

    context.user_data.pop("pending_subject_upload", None)
    context.user_data.pop("upload_mode", None)
    context.user_data.pop("state", None)

    msg_lines = [
        f"✅ *{subject}* ውጤቶች በ *{s_key}* ተመዝግበዋል፤ Auto Roster ተዘጋጅቷል።",
        f"• የተመዘገቡ ርዕሶች: `{', '.join(titles)}`",
    ]
    if unmatched:
        msg_lines.append(
            f"⚠️ ያልተመዘገቡ/ያልተዛመዱ ስሞች: `{', '.join(unmatched[:15])}`"
        )
    if over_hundred_warnings:
        msg_lines.append(
            f"⚠️ ከ100 በላይ የሆኑ ውጤቶች ተስተውለዋል (በEdit Result መሰረዝ ይችላሉ): `{', '.join(over_hundred_warnings[:10])}`"
        )

    await update.message.reply_text("\n".join(msg_lines), parse_mode="Markdown")


async def show_edit_result_titles_menu(
    query, context: ContextTypes.DEFAULT_TYPE, s_key: str, subject: str
) -> None:
    """
    የፈተና ርዕሶችን በInline Keyboard ያሳያል፤ እያንዳንዱን ታይትል ማስተካከል ወይም
    ታይትሉንና በስሩ ያሉትን ውጤቶች በአንድ ጊዜ መሰረዝ (Delete Title & Scores) ይቻላል።
    """
    sec_results = db.get(f"school_results/{s_key}") or {}
    by_code = sec_results.get("by_code") or {}

    found_titles = []
    for entry in by_code.values():
        if isinstance(entry, dict):
            s_map = (entry.get("subjects") or {}).get(subject) or {}
            for t in s_map.keys():
                if t not in found_titles:
                    found_titles.append(t)

    if not found_titles:
        await query.edit_message_text(
            f"ℹ️ በ *{s_key} - {subject}* ስር የተመዘገበ የፈተና ታይትል የለም።",
            parse_mode="Markdown",
        )
        return

    kb_rows = []
    for idx, t in enumerate(found_titles):
        kb_rows.append(
            [
                InlineKeyboardButton(
                    f"✏️ Rename: {t}", callback_data=f"ed_t_ren:{s_key}:{subject}:{idx}"
                ),
                InlineKeyboardButton(
                    f"🗑 Del Title+Scores: {t}",
                    callback_data=f"ed_t_del:{s_key}:{subject}:{idx}",
                ),
            ]
        )

    context.user_data["edit_titles_list"] = found_titles
    await query.edit_message_text(
        f"🛠 *Edit Result ({s_key} - {subject})*\n"
        "ርዕስ ለመቀየር *Rename* ወይም የተሳሳተ/ከ100 በላይ የሆነ ታይትልን ከውጤቶቹ ጋር ሙሉ በሙሉ ለማጥፋት *Del Title+Scores* ይጫኑ፦",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(kb_rows),
    )


async def handle_edit_title_name(
    update: Update, context: ContextTypes.DEFAULT_TYPE, new_title: str
) -> None:
    new_title = new_title.strip()
    info = context.user_data.get("renaming_title_info")
    if not info or not new_title:
        return

    s_key = info["s_key"]
    subject = info["subject"]
    old_title = info["old_title"]

    sec_results = db.get(f"school_results/{s_key}") or {}
    by_code = sec_results.get("by_code") or {}

    for entry in by_code.values():
        if isinstance(entry, dict):
            s_map = (entry.get("subjects") or {}).get(subject)
            if isinstance(s_map, dict) and old_title in s_map:
                val = s_map.pop(old_title)
                s_map[new_title] = val

    titles_list = sec_results.get("exam_titles") or []
    sec_results["exam_titles"] = [
        new_title if t == old_title else t for t in titles_list
    ]
    sec_results["by_code"] = by_code
    db.put(f"school_results/{s_key}", sec_results)

    context.user_data.pop("renaming_title_info", None)
    context.user_data.pop("state", None)

    await update.message.reply_text(
        f"✅ የፈተና ርዕስ ከ *{old_title}* ወደ *{new_title}* ተቀይሯል።",
        parse_mode="Markdown",
    )


# ---------------------------------------------------------
# 9. MANAGE CODE HANDLERS
# ---------------------------------------------------------
def manage_code_inline() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("🔍 Find Code", callback_data="mc_act:find")],
            [
                InlineKeyboardButton(
                    "📋 View Section Codes", callback_data="mc_act:view_sec"
                )
            ],
            [
                InlineKeyboardButton(
                    "🔄 Regenerate Code", callback_data="mc_act:regen"
                )
            ],
        ]
    )


async def handle_find_code_query(
    update: Update, context: ContextTypes.DEFAULT_TYPE, query_text: str
) -> None:
    q = query_text.strip().lower()
    sections = db.get("school_sections") or {}
    matches = []

    if isinstance(sections, dict):
        for s_key, s_data in sections.items():
            if not isinstance(s_data, dict):
                continue
            students = s_data.get("students") or {}
            for code, st in students.items():
                if not isinstance(st, dict):
                    continue
                name = str(st.get("name", ""))
                if q in name.lower() or q == str(code).lower():
                    matches.append((s_key, str(code), name))

    context.user_data.pop("state", None)

    if not matches:
        await update.message.reply_text(
            f"❌ `{query_text}` በሚል ስም ወይም ኮድ የተመዘገበ ተማሪ አልተገኘም።",
            parse_mode="Markdown",
        )
        return

    lines = [f"🔍 *የፍለጋ ውጤት ('{query_text}'):*"]
    for s_key, code, name in matches[:25]:
        lines.append(f"• *{name}* — `{code}` ({s_key})")

    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


# ---------------------------------------------------------
# 10. MANAGE ADMIN HANDLERS (ROLES & SCOPES)
# ---------------------------------------------------------
def manage_admin_inline() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("➕ Add Admin", callback_data="ma_act:add")],
            [InlineKeyboardButton("📋 View Admins", callback_data="ma_act:list")],
            [InlineKeyboardButton("➖ Remove Admin", callback_data="ma_act:remove")],
        ]
    )


def admin_role_choices_inline() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("🏫 Director", callback_data="ma_role:director")],
            [
                InlineKeyboardButton(
                    "📘 Subject Teacher", callback_data="ma_role:teacher"
                )
            ],
            [
                InlineKeyboardButton(
                    "📌 Homeroom (ስምጠሪ)", callback_data="ma_role:homeroom"
                )
            ],
        ]
    )


async def handle_add_admin_id(
    update: Update, context: ContextTypes.DEFAULT_TYPE, raw_id: str
) -> None:
    target_id_str = raw_id.strip()
    if not target_id_str.isdigit():
        await update.message.reply_text("⚠️ እባክዎ ትክክለኛ የTelegram User ID (ቁጥር ብቻ) ያስገቡ።")
        return

    context.user_data["pending_new_admin_id"] = int(target_id_str)
    context.user_data.pop("state", None)

    await update.message.reply_text(
        f"👤 Target User ID: `{target_id_str}`\nየሚሰጠውን የስልጣን ደረጃ (Role) ይምረጡ፦",
        parse_mode="Markdown",
        reply_markup=admin_role_choices_inline(),
    )


async def handle_teacher_sections_input(
    update: Update, context: ContextTypes.DEFAULT_TYPE, sec_text: str
) -> None:
    """
    ለምሳሌ: `A, B, C` ወይም `A-C`
    """
    raw = sec_text.strip().upper()
    sections_list: List[str] = []

    if "-" in raw and len(raw) == 3:
        start_c, end_c = raw.split("-")
        if start_c.isalpha() and end_c.isalpha() and ord(start_c) <= ord(end_c):
            sections_list = [chr(c) for c in range(ord(start_c), ord(end_c) + 1)]

    if not sections_list:
        sections_list = [s.strip().upper() for s in raw.split(",") if s.strip()]

    if not sections_list:
        await update.message.reply_text("⚠️ እባክዎ ሴክሽን ያስገቡ (ለምሳሌ `A, B` ወይም `A-C`)።")
        return

    uid = context.user_data.pop("pending_new_admin_id")
    grade = context.user_data.pop("pending_teacher_grade")
    stream = context.user_data.pop("pending_teacher_stream", None)
    subject = context.user_data.pop("pending_teacher_subject")
    context.user_data.pop("state", None)

    record = {
        "user_id": uid,
        "role": "teacher",
        "grade": grade,
        "stream": stream,
        "subject": subject,
        "sections": sections_list,
        "assigned_by": update.effective_user.id,
        "assigned_at": datetime.utcnow().isoformat(),
    }
    db.put(f"admins/{uid}", record)

    await update.message.reply_text(
        f"✅ *Subject Teacher* ተመድቧል!\n"
        f"• User ID: `{uid}`\n"
        f"• Grade: *{grade}* {f'({stream})' if stream else ''}\n"
        f"• Subject: *{subject}*\n"
        f"• Sections: *{', '.join(sections_list)}*",
        parse_mode="Markdown",
    )


# ---------------------------------------------------------
# 11. STATUS & BROADCAST HANDLERS
# ---------------------------------------------------------
async def show_system_status(query) -> None:
    users = db.get("users") or {}
    admins = db.get("admins") or {}
    sections = db.get("school_sections") or {}

    total_users = len(users) if isinstance(users, dict) else 0
    total_admins = (len(admins) if isinstance(admins, dict) else 0) + (
        1 if SUPER_ADMIN_ID else 0
    )
    total_sections = len(sections) if isinstance(sections, dict) else 0
    total_students = 0
    if isinstance(sections, dict):
        for s in sections.values():
            if isinstance(s, dict):
                total_students += len(s.get("students") or {})

    text = (
        "📈 *የስርዓቱ ስታተስ (System Status)*\n"
        "──────────────────────\n"
        f"• የተመዘገቡ ተጠቃሚዎች: *{total_users}*\n"
        f"• የተመዘገቡ ተማሪዎች: *{total_students}*\n"
        f"• ሴክሽኖች: *{total_sections}*\n"
        f"• አድሚኖች (Super Admin ጨምሮ): *{total_admins}*"
    )
    await query.edit_message_text(text, parse_mode="Markdown")


async def handle_broadcast_send(
    update: Update, context: ContextTypes.DEFAULT_TYPE, broadcast_text: str
) -> None:
    context.user_data.pop("state", None)
    users = db.get("users") or {}
    if not isinstance(users, dict) or not users:
        await update.message.reply_text("ℹ️ መልዕክት የሚላክላቸው ተጠቃሚዎች አልተገኙም።")
        return

    sent = 0
    failed = 0
    for uid_str in users.keys():
        try:
            await context.bot.send_message(
                chat_id=int(uid_str),
                text=f"📢 *ማሳወቂያ:*\n\n{broadcast_text}",
                parse_mode="Markdown",
            )
            sent += 1
        except Exception:
            failed += 1

    await update.message.reply_text(
        f"✅ Broadcast ተጠናቋል።\n• የተላከላቸው: *{sent}*\n• ያልተላከላቸው: *{failed}*",
        parse_mode="Markdown",
    )


# ---------------------------------------------------------
# 12. QUIZ FLOW & MANAGE QUIZ ENTRY
# ---------------------------------------------------------
def get_quiz_questions(
    grade: str, subject: str, stream: Optional[str] = None
) -> List[Dict[str, Any]]:
    bank = db.get("quiz_bank") or DEFAULT_QUIZ_BANK
    if grade in STREAM_GRADES:
        st = stream if stream in STREAMS else "Natural Science"
        subj_units = (
            ((bank.get(grade) or {}).get(st) or {}).get(subject) or {}
        )
    else:
        subj_units = ((bank.get(grade) or {}).get(subject)) or {}

    questions: List[Dict[str, Any]] = []
    if isinstance(subj_units, dict):
        for q_list in subj_units.values():
            if isinstance(q_list, list):
                questions.extend(q_list)
    return questions


async def send_next_quiz_question(
    update_or_query, context: ContextTypes.DEFAULT_TYPE, edit: bool = False
) -> None:
    session = context.user_data.get("quiz_session")
    if not session:
        return

    idx = session["index"]
    questions = session["questions"]
    if idx >= len(questions):
        score = session["score"]
        total = len(questions)
        uid = session["user_id"]
        record = {
            "grade": session["grade"],
            "stream": session.get("stream"),
            "subject": session["subject"],
            "score": score,
            "total": total,
            "date": datetime.utcnow().isoformat(),
        }
        history = db.get(f"quiz_history/{uid}") or []
        if not isinstance(history, list):
            history = []
        history.append(record)
        db.put(f"quiz_history/{uid}", history)

        context.user_data.pop("quiz_session", None)
        summary = (
            f"🏁 *Quiz ተጠናቋል!*\n"
            f"• ትምህርት: *{session['subject']}* (Grade {session['grade']})\n"
            f"• ውጤት: *{score} / {total}*"
        )
        if edit:
            await update_or_query.edit_message_text(summary, parse_mode="Markdown")
        else:
            await update_or_query.message.reply_text(summary, parse_mode="Markdown")
        return

    q_item = questions[idx]
    buttons = []
    for opt_i, opt_txt in enumerate(q_item.get("options", [])):
        buttons.append(
            [InlineKeyboardButton(opt_txt, callback_data=f"qz_ans:{idx}:{opt_i}")]
        )

    text = f"❓ *ጥያቄ {idx + 1}/{len(questions)}:*\n{q_item.get('q')}"
    if edit:
        await update_or_query.edit_message_text(
            text, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(buttons)
        )
    else:
        await update_or_query.message.reply_text(
            text, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(buttons)
        )


# ---------------------------------------------------------
# 13. CENTRAL CALLBACK QUERY ROUTER
# ---------------------------------------------------------
async def callback_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    user = query.from_user
    data = query.data or ""
    parts = data.split(":")
    head = parts[0]

    # Quiz flow callbacks
    if head == "qz_grade":
        grade = parts[1]
        if grade in STREAM_GRADES:
            await query.edit_message_text(
                f"🎓 Grade *{grade}* — Stream ይምረጡ፦",
                parse_mode="Markdown",
                reply_markup=stream_inline_keyboard("qz_stream", grade),
            )
        else:
            subjects = get_subjects_for(grade)
            kb = [
                [
                    InlineKeyboardButton(
                        s, callback_data=f"qz_subj:{grade}:NONE:{i}"
                    )
                ]
                for i, s in enumerate(subjects)
            ]
            context.user_data["qz_subj_list"] = subjects
            await query.edit_message_text(
                f"📘 Grade *{grade}* — ትምህርት ይምረጡ፦",
                parse_mode="Markdown",
                reply_markup=InlineKeyboardMarkup(kb),
            )
        return

    if head == "qz_stream":
        grade, stream = parts[1], parts[2]
        subjects = get_subjects_for(grade, stream)
        st_code = "NS" if stream == "Natural Science" else "SS"
        kb = [
            [
                InlineKeyboardButton(
                    s, callback_data=f"qz_subj:{grade}:{st_code}:{i}"
                )
            ]
            for i, s in enumerate(subjects)
        ]
        context.user_data["qz_subj_list"] = subjects
        await query.edit_message_text(
            f"📘 Grade *{grade}* ({stream}) — ትምህርት ይምረጡ፦",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(kb),
        )
        return

    if head == "qz_subj":
        grade, st_code, idx_s = parts[1], parts[2], int(parts[3])
        stream = (
            "Natural Science"
            if st_code == "NS"
            else ("Social Science" if st_code == "SS" else None)
        )
        subjects = context.user_data.get("qz_subj_list") or get_subjects_for(
            grade, stream
        )
        subject = subjects[idx_s]
        questions = get_quiz_questions(grade, subject, stream)
        if not questions:
            await query.edit_message_text(
                f"ℹ️ ለ *{subject}* (Grade {grade}) የተዘጋጁ ጥያቄዎች በቅርቡ ይታከላሉ።",
                parse_mode="Markdown",
            )
            return

        context.user_data["quiz_session"] = {
            "user_id": user.id,
            "grade": grade,
            "stream": stream,
            "subject": subject,
            "questions": questions,
            "index": 0,
            "score": 0,
        }
        await send_next_quiz_question(query, context, edit=True)
        return

    if head == "qz_ans":
        session = context.user_data.get("quiz_session")
        if not session:
            return
        q_idx, chosen = int(parts[1]), int(parts[2])
        q_item = session["questions"][q_idx]
        if chosen == int(q_item.get("ans", 0)):
            session["score"] += 1
        session["index"] += 1
        await send_next_quiz_question(query, context, edit=True)
        return

    # Student Result callbacks
    if head == "res_mode":
        mode = parts[1]
        if mode == "quiz_hist":
            hist = db.get(f"quiz_history/{user.id}") or []
            if not hist:
                await query.edit_message_text("ℹ️ እስካሁን የተመዘገበ Quiz ታሪክ የለም።")
                return
            lines = ["🕒 *የQuiz ታሪክ (Last 10):*"]
            for h in hist[-10:]:
                lines.append(
                    f"• Grade {h.get('grade')} - {h.get('subject')}: *{h.get('score')}/{h.get('total')}*"
                )
            await query.edit_message_text("\n".join(lines), parse_mode="Markdown")
        elif mode == "grade_res":
            await query.edit_message_text(
                "🎓 የክፍል ውጤት ለማየት ክፍል ይምረጡ፦",
                parse_mode="Markdown",
                reply_markup=grade_inline_keyboard("res_grade"),
            )
        return

    if head == "res_grade":
        grade = parts[1]
        context.user_data["res_grade"] = grade
        if grade in STREAM_GRADES:
            await query.edit_message_text(
                f"🎓 Grade *{grade}* — Stream ይምረጡ፦",
                parse_mode="Markdown",
                reply_markup=stream_inline_keyboard("res_stream", grade),
            )
        else:
            context.user_data["res_stream"] = None
            context.user_data["res_section"] = "A"
            context.user_data["state"] = "awaiting_student_code_for_result"
            await query.edit_message_text(
                f"🔢 Grade *{grade}* — የ4-digit ኮድዎን ያስገቡ፦",
                parse_mode="Markdown",
            )
        return

    if head == "res_stream":
        grade, stream = parts[1], parts[2]
        context.user_data["res_grade"] = grade
        context.user_data["res_stream"] = stream
        kb = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        f"Section {sec}", callback_data=f"res_sec:{sec}"
                    )
                    for sec in ("A", "B", "C", "D")
                ]
            ]
        )
        await query.edit_message_text(
            f"🏫 Grade *{grade}* ({stream}) — ሴክሽን ይምረጡ፦",
            parse_mode="Markdown",
            reply_markup=kb,
        )
        return

    if head == "res_sec":
        context.user_data["res_section"] = parts[1]
        context.user_data["state"] = "awaiting_student_code_for_result"
        await query.edit_message_text(
            "🔢 የ4-digit ኮድዎን ያስገቡ፦", parse_mode="Markdown"
        )
        return

    # Admin Dashboard menu callbacks
    if head == "adm_menu":
        if not is_any_admin(user.id):
            await query.edit_message_text("❌ የAdmin መዳረሻ የለህም።")
            return
        section_choice = parts[1]

        if section_choice == "result":
            kb = InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            "📤 Upload Each Subject (File)",
                            callback_data="mr_act:up_subj",
                        )
                    ],
                    [
                        InlineKeyboardButton(
                            "📥 Upload Homeroom Roster (File)",
                            callback_data="mr_act:up_roster",
                        )
                    ],
                    [
                        InlineKeyboardButton(
                            "✏️ Edit Result / Del Title+Scores",
                            callback_data="mr_act:edit_res",
                        )
                    ],
                ]
            )
            await query.edit_message_text(
                "📊 *Manage Result*",
                parse_mode="Markdown",
                reply_markup=kb,
            )
        elif section_choice == "code":
            await query.edit_message_text(
                "🔢 *Manage Code*",
                parse_mode="Markdown",
                reply_markup=manage_code_inline(),
            )
        elif section_choice == "admin":
            if not can_manage_admins(user.id):
                await query.edit_message_text("❌ Manage Admin ስልጣን የለህም።")
                return
            await query.edit_message_text(
                "👥 *Manage Admin*",
                parse_mode="Markdown",
                reply_markup=manage_admin_inline(),
            )
        elif section_choice == "status":
            await show_system_status(query)
        elif section_choice == "broadcast":
            if not is_director(user.id):
                await query.edit_message_text("❌ Broadcast ስልጣን የለህም።")
                return
            context.user_data["state"] = "awaiting_broadcast_message"
            await query.edit_message_text(
                "📢 ለተጠቃሚዎች የሚላከውን የBroadcast መልዕክት ይጻፉ፦",
                parse_mode="Markdown",
            )
        elif section_choice == "quiz":
            await query.edit_message_text(
                "📚 *Manage Quiz*\nየQuiz ጥያቄ ባንክ አስተዳደር (በመጨረሻው የQuiz ዝርዝር ቅደም ተከተል ዝግጁ ነው)።",
                parse_mode="Markdown",
            )
        elif section_choice == "section":
            await query.edit_message_text(
                "🏫 *Manage Section*\nሴክሽኖችና የተማሪ ምዝገባ በ `school_sections` ይተዳደራሉ።",
                parse_mode="Markdown",
            )
        return

    # Manage Result sub-flows
    if head == "mr_act":
        act = parts[1]
        context.user_data["mr_action"] = act
        await query.edit_message_text(
            "🎓 ክፍል ይምረጡ፦",
            reply_markup=grade_inline_keyboard("mr_grade"),
        )
        return

    if head == "mr_grade":
        grade = parts[1]
        context.user_data["target_grade"] = grade
        if grade in STREAM_GRADES:
            await query.edit_message_text(
                f"🎓 Grade *{grade}* — Stream ይምረጡ፦",
                parse_mode="Markdown",
                reply_markup=stream_inline_keyboard("mr_stream", grade),
            )
        else:
            context.user_data["target_stream"] = None
            kb = InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            f"Sec {s}", callback_data=f"mr_sec:{s}"
                        )
                        for s in ("A", "B", "C", "D")
                    ]
                ]
            )
            await query.edit_message_text(
                f"🏫 Grade *{grade}* — ሴክሽን ይምረጡ፦",
                parse_mode="Markdown",
                reply_markup=kb,
            )
        return

    if head == "mr_stream":
        grade, stream = parts[1], parts[2]
        context.user_data["target_grade"] = grade
        context.user_data["target_stream"] = stream
        kb = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        f"Sec {s}", callback_data=f"mr_sec:{s}"
                    )
                    for s in ("A", "B", "C", "D")
                ]
            ]
        )
        await query.edit_message_text(
            f"🏫 Grade *{grade}* ({stream}) — ሴክሽን ይምረጡ፦",
            parse_mode="Markdown",
            reply_markup=kb,
        )
        return

    if head == "mr_sec":
        sec = parts[1]
        context.user_data["target_section"] = sec
        grade = context.user_data["target_grade"]
        stream = context.user_data.get("target_stream")
        act = context.user_data.get("mr_action")

        if act == "up_roster":
            context.user_data["upload_mode"] = "homeroom_roster_file"
            await query.edit_message_text(
                f"📥 ለ *{section_key(grade, sec, stream)}* የRoster ፋይል (`.csv`) ይላኩ፦",
                parse_mode="Markdown",
            )
            return

        subjects = get_subjects_for(grade, stream)
        context.user_data["mr_subj_list"] = subjects
        kb = [
            [InlineKeyboardButton(subj, callback_data=f"mr_subj:{i}")]
            for i, subj in enumerate(subjects)
        ]
        await query.edit_message_text(
            f"📘 *{section_key(grade, sec, stream)}* — ትምህርት ይምረጡ፦",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(kb),
        )
        return

    if head == "mr_subj":
        idx = int(parts[1])
        subjects = context.user_data.get("mr_subj_list") or []
        subject = subjects[idx]
        context.user_data["target_subject"] = subject
        grade = context.user_data["target_grade"]
        stream = context.user_data.get("target_stream")
        sec = context.user_data["target_section"]
        s_key = section_key(grade, sec, stream)
        act = context.user_data.get("mr_action")

        if not can_edit_subject(user.id, grade, sec, subject, stream):
            await query.edit_message_text(
                f"❌ ለ *{s_key} - {subject}* የመስራት ገደብ/ስልጣን የለህም።",
                parse_mode="Markdown",
            )
            return

        if act == "up_subj":
            context.user_data["upload_mode"] = "each_subject_file"
            await query.edit_message_text(
                f"📤 ለ *{s_key} - {subject}* የውጤት ፋይል (`.csv`) ይላኩ፦",
                parse_mode="Markdown",
            )
        elif act == "edit_res":
            await show_edit_result_titles_menu(query, context, s_key, subject)
        return

    if head == "ed_t_ren":
        s_key, subject, t_idx = parts[1], parts[2], int(parts[3])
        t_list = context.user_data.get("edit_titles_list") or []
        old_title = t_list[t_idx]
        context.user_data["renaming_title_info"] = {
            "s_key": s_key,
            "subject": subject,
            "old_title": old_title,
        }
        context.user_data["state"] = "awaiting_edit_title_name"
        await query.edit_message_text(
            f"✏️ የ *{old_title}* አዲሱን ስም ይጻፉ፦", parse_mode="Markdown"
        )
        return

    if head == "ed_t_del":
        s_key, subject, t_idx = parts[1], parts[2], int(parts[3])
        t_list = context.user_data.get("edit_titles_list") or []
        target_title = t_list[t_idx]

        sec_results = db.get(f"school_results/{s_key}") or {}
        by_code = sec_results.get("by_code") or {}

        for entry in by_code.values():
            if isinstance(entry, dict):
                s_map = (entry.get("subjects") or {}).get(subject)
                if isinstance(s_map, dict) and target_title in s_map:
                    del s_map[target_title]

        titles_list = sec_results.get("exam_titles") or []
        sec_results["exam_titles"] = [t for t in titles_list if t != target_title]
        sec_results["by_code"] = by_code
        db.put(f"school_results/{s_key}", sec_results)

        await query.edit_message_text(
            f"🗑 *{target_title}* እና በስሩ የተመዘገቡት ውጤቶች በ *{s_key} - {subject}* ሙሉ በሙሉ ተሰርዘዋል።",
            parse_mode="Markdown",
        )
        return

    # Manage Code callbacks
    if head == "mc_act":
        act = parts[1]
        if act == "find":
            context.user_data["state"] = "awaiting_find_code_query"
            await query.edit_message_text(
                "🔍 የተማሪውን ስም ወይም 4-digit ኮድ ያስገቡ፦", parse_mode="Markdown"
            )
        elif act == "view_sec":
            sections = db.get("school_sections") or {}
            if not sections:
                await query.edit_message_text("ℹ️ የተመዘገቡ ሴክሽኖች የሉም።")
                return
            lines = ["📋 *የሴክሽን ኮዶች:*"]
            for s_key, s_data in sections.items():
                students = (s_data or {}).get("students") or {}
                lines.append(f"\n🏫 *{s_key}* ({len(students)}):")
                for code, st in students.items():
                    lines.append(f"  • {st.get('name', 'N/A')}: `{code}`")
            await query.edit_message_text(
                "\n".join(lines)[:4000], parse_mode="Markdown"
            )
        elif act == "regen":
            context.user_data["state"] = "awaiting_find_code_query"
            context.user_data["regen_mode"] = True
            await query.edit_message_text(
                "🔄 ኮዱን እንደገና ለማመንጨት የተማሪውን 4-digit ኮድ ያስገቡ፦",
                parse_mode="Markdown",
            )
        return

    # Manage Admin callbacks
    if head == "ma_act":
        act = parts[1]
        if act == "add":
            context.user_data["state"] = "awaiting_add_admin_id"
            await query.edit_message_text(
                "➕ አዲሱን አድሚን ለመጨመር የTelegram User ID ያስገቡ፦",
                parse_mode="Markdown",
            )
        elif act == "list":
            admins = get_all_admins()
            lines = ["👥 *የአድሚኖች ዝርዝር:*"]
            if SUPER_ADMIN_ID:
                lines.append(f"• 👑 Super Admin: `{SUPER_ADMIN_ID}`")
            for uid_s, rec in admins.items():
                if int(uid_s) == int(SUPER_ADMIN_ID):
                    continue
                role_txt = rec.get("role", "unknown")
                extra = ""
                if role_txt == "teacher":
                    extra = f" [G{rec.get('grade')} | {rec.get('subject')} | Sec: {','.join(rec.get('sections') or [])}]"
                elif role_txt == "homeroom":
                    extra = f" [G{rec.get('grade')} | Sec: {rec.get('section')}]"
                lines.append(f"• `{uid_s}` — *{role_txt}*{extra}")
            await query.edit_message_text("\n".join(lines), parse_mode="Markdown")
        elif act == "remove":
            admins = get_all_admins()
            kb = []
            for uid_s, rec in admins.items():
                if int(uid_s) == int(SUPER_ADMIN_ID):
                    continue
                kb.append(
                    [
                        InlineKeyboardButton(
                            f"❌ {uid_s} ({rec.get('role')})",
                            callback_data=f"ma_rm:{uid_s}",
                        )
                    ]
                )
            if not kb:
                await query.edit_message_text("ℹ️ ለማስወገድ የተመዘገቡ ተጨማሪ አድሚኖች የሉም።")
                return
            await query.edit_message_text(
                "➖ ለማስወገድ አድሚን ይምረጡ፦",
                reply_markup=InlineKeyboardMarkup(kb),
            )
        return

    if head == "ma_rm":
        target_id = int(parts[1])
        allowed, reason = can_remove_target_admin(user.id, target_id)
        if not allowed:
            await query.edit_message_text(reason, parse_mode="Markdown")
            return
        db.delete(f"admins/{target_id}")
        await query.edit_message_text(
            f"✅ Admin `{target_id}` ተወግዷል።", parse_mode="Markdown"
        )
        return

    if head == "ma_role":
        role = parts[1]
        uid = context.user_data.get("pending_new_admin_id")
        if not uid:
            return
        if role == "director":
            db.put(
                f"admins/{uid}",
                {
                    "user_id": uid,
                    "role": "director",
                    "assigned_by": user.id,
                    "assigned_at": datetime.utcnow().isoformat(),
                },
            )
            context.user_data.pop("pending_new_admin_id", None)
            await query.edit_message_text(
                f"✅ User `{uid}` እንደ *Director* ተመድቧል።", parse_mode="Markdown"
            )
        elif role == "teacher":
            await query.edit_message_text(
                "📘 ለSubject Teacher ክፍል ይምረጡ፦",
                reply_markup=grade_inline_keyboard("ma_t_grade"),
            )
        elif role == "homeroom":
            await query.edit_message_text(
                "📌 ለHomeroom (ስምጠሪ) ክፍል ይምረጡ፦",
                reply_markup=grade_inline_keyboard("ma_h_grade"),
            )
        return

    if head == "ma_t_grade":
        grade = parts[1]
        context.user_data["pending_teacher_grade"] = grade
        if grade in STREAM_GRADES:
            await query.edit_message_text(
                f"🎓 Grade *{grade}* — Stream ይምረጡ፦",
                parse_mode="Markdown",
                reply_markup=stream_inline_keyboard("ma_t_stream", grade),
            )
        else:
            context.user_data["pending_teacher_stream"] = None
            subjects = get_subjects_for(grade)
            context.user_data["pending_t_subj_list"] = subjects
            kb = [
                [InlineKeyboardButton(s, callback_data=f"ma_t_subj:{i}")]
                for i, s in enumerate(subjects)
            ]
            await query.edit_message_text(
                f"📘 Grade *{grade}* — ትምህርት ይምረጡ፦",
                parse_mode="Markdown",
                reply_markup=InlineKeyboardMarkup(kb),
            )
        return

    if head == "ma_t_stream":
        grade, stream = parts[1], parts[2]
        context.user_data["pending_teacher_grade"] = grade
        context.user_data["pending_teacher_stream"] = stream
        subjects = get_subjects_for(grade, stream)
        context.user_data["pending_t_subj_list"] = subjects
        kb = [
            [InlineKeyboardButton(s, callback_data=f"ma_t_subj:{i}")]
            for i, s in enumerate(subjects)
        ]
        await query.edit_message_text(
            f"📘 Grade *{grade}* ({stream}) — ትምህርት ይምረጡ፦",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(kb),
        )
        return

    if head == "ma_t_subj":
        idx = int(parts[1])
        subjects = context.user_data.get("pending_t_subj_list") or []
        context.user_data["pending_teacher_subject"] = subjects[idx]
        context.user_data["state"] = "awaiting_teacher_sections"
        await query.edit_message_text(
            f"🏫 ለ *{subjects[idx]}* የተፈቀዱ ሴክሽኖችን ያስገቡ (ለምሳሌ `A, B` ወይም `A-C`)፦",
            parse_mode="Markdown",
        )
        return

    if head == "ma_h_grade":
        grade = parts[1]
        context.user_data["pending_hr_grade"] = grade
        if grade in STREAM_GRADES:
            await query.edit_message_text(
                f"🎓 Grade *{grade}* — Stream ይምረጡ፦",
                parse_mode="Markdown",
                reply_markup=stream_inline_keyboard("ma_h_stream", grade),
            )
        else:
            context.user_data["pending_hr_stream"] = None
            kb = InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            f"Sec {s}", callback_data=f"ma_h_sec:{s}"
                        )
                        for s in ("A", "B", "C", "D")
                    ]
                ]
            )
            await query.edit_message_text(
                "📌 የስምጠሪ ሴክሽን ይምረጡ፦", reply_markup=kb
            )
        return

    if head == "ma_h_stream":
        grade, stream = parts[1], parts[2]
        context.user_data["pending_hr_grade"] = grade
        context.user_data["pending_hr_stream"] = stream
        kb = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        f"Sec {s}", callback_data=f"ma_h_sec:{s}"
                    )
                    for s in ("A", "B", "C", "D")
                ]
            ]
        )
        await query.edit_message_text("📌 የስምጠሪ ሴክሽን ይምረጡ፦", reply_markup=kb)
        return

    if head == "ma_h_sec":
        sec = parts[1]
        uid = context.user_data.pop("pending_new_admin_id")
        grade = context.user_data.pop("pending_hr_grade")
        stream = context.user_data.pop("pending_hr_stream", None)

        db.put(
            f"admins/{uid}",
            {
                "user_id": uid,
                "role": "homeroom",
                "grade": grade,
                "stream": stream,
                "section": sec,
                "assigned_by": user.id,
                "assigned_at": datetime.utcnow().isoformat(),
            },
        )
        await query.edit_message_text(
            f"✅ User `{uid}` ለ *{section_key(grade, sec, stream)}* እንደ *Homeroom (ስምጠሪ)* ተመድቧል።",
            parse_mode="Markdown",
        )
        return


# ---------------------------------------------------------
# 14. APPLICATION BOOTSTRAP
# ---------------------------------------------------------
def main() -> None:
    if BOT_TOKEN == "YOUR_TELEGRAM_BOT_TOKEN":
        logger.warning("BOT_TOKEN is not set in environment variables.")

    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CallbackQueryHandler(callback_router))
    app.add_handler(MessageHandler(filters.Document.ALL, handle_document_upload))
    app.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, text_router)
    )

    logger.info("FAF Quiz Bot started successfully.")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
