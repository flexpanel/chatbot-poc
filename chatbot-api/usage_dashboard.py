"""Bot usage tracking and the usage dashboard.

The chat window posts a snapshot of each conversation to /cb/api/usage/session.
The dashboard at /cb/dashboard reads those rows back. The dashboard shows names
and contact numbers, so it needs DASHBOARD_PASSWORD to be set and is switched
off while it is not.
"""
import hmac
import json
import logging
import os
import re
from functools import wraps

from flask import Blueprint, Response, jsonify, request, send_from_directory

logger = logging.getLogger("flexwork-chatbot-api")

ROLES = ["Freelancer", "Employer", "Student/Fresher/Upskill"]
SUBMIT_ANSWER = "Yes, submit my information"
PAGE_SIZE = 50
MAX_ANSWER_LENGTH = 2000
SESSION_ID_PATTERN = re.compile(r"^[A-Za-z0-9-]{8,36}$")

SUB_MENU_KEYS = {
    "Freelancer": "freelancer_category",
    "Employer": "employer_service",
    "Student/Fresher/Upskill": "student_option",
}

EMPLOYER_PATHS = ("consultant", "trainer", "panel", "multi")
EMPLOYER_QUESTIONS = [
    ("Project size", "employer_project_size_"),
    ("Professionals needed", "employer_headcount_"),
    ("Work mode", "employer_work_mode_"),
    ("Start", "employer_start_time_"),
]
EMPLOYER_DETAIL_KEYS = ("skills", "trainer_details", "panel_details", "multiple_hire_details")
STUDENT_DETAIL_KEYS = (
    "student_training", "student_internship", "student_project", "student_upskilling",
)

# Answers that are stored. Anything else the browser sends is dropped.
ANSWER_KEYS = {
    *SUB_MENU_KEYS.values(),
    *(prefix + path for _, prefix in EMPLOYER_QUESTIONS for path in EMPLOYER_PATHS),
    *EMPLOYER_DETAIL_KEYS,
    *STUDENT_DETAIL_KEYS,
}

CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS chat_usage_sessions (
  session_id VARCHAR(36) NOT NULL PRIMARY KEY,
  name VARCHAR(100) NOT NULL,
  email VARCHAR(255),
  phone VARCHAR(20),
  role VARCHAR(50),
  answers TEXT NOT NULL,
  submitted BOOLEAN NOT NULL DEFAULT FALSE,
  created_at DATETIME NOT NULL,
  updated_at DATETIME NOT NULL,
  INDEX (created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
"""


def _text(value, limit):
    return value.strip()[:limit] if isinstance(value, str) else ""


def _requirement(role, answers):
    """The details a user shared, as label/value pairs for the report."""
    if role == "Employer":
        items = [
            (label, answers.get(prefix + path))
            for label, prefix in EMPLOYER_QUESTIONS
            for path in EMPLOYER_PATHS
        ]
        items += [("Details", answers.get(key)) for key in EMPLOYER_DETAIL_KEYS]
    elif role == "Student/Fresher/Upskill":
        items = [("Interest", answers.get(key)) for key in STUDENT_DETAIL_KEYS]
    else:
        items = []
    return [{"label": label, "value": value} for label, value in items if value]


def _report_row(row):
    answers = json.loads(row["answers"])
    role = row["role"]
    return {
        "name": row["name"],
        "contact": row["phone"] or row["email"],
        "chatTime": row["created_at"].isoformat() + "Z",
        "service": role,
        "subMenu": answers.get(SUB_MENU_KEYS.get(role)),
        "requirement": _requirement(role, answers),
        "submitted": bool(row["submitted"]),
    }


def _login_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        password = os.getenv("DASHBOARD_PASSWORD")
        if not password:
            return Response("Dashboard is off: set DASHBOARD_PASSWORD on the server.", 503)
        user = os.getenv("DASHBOARD_USER", "admin")
        auth = request.authorization
        if not (
            auth
            and auth.type == "basic"
            and hmac.compare_digest((auth.username or "").encode(), user.encode())
            and hmac.compare_digest((auth.password or "").encode(), password.encode())
        ):
            return Response(
                "Login required", 401,
                {"WWW-Authenticate": 'Basic realm="FlexWork bot dashboard"'},
            )
        return view(*args, **kwargs)

    return wrapper


def create_usage_blueprint(get_db_connection):
    usage = Blueprint("usage", __name__)

    def run(query, params=(), fetch=False):
        conn = get_db_connection()
        if not conn:
            raise RuntimeError("Database connection failed")
        try:
            with conn.cursor() as cursor:
                cursor.execute(query, params)
                return cursor.fetchall() if fetch else None
        finally:
            conn.close()

    @usage.errorhandler(Exception)
    def on_error(error):
        logger.error(f"Usage dashboard error: {error}")
        return jsonify({"error": "Something went wrong"}), 500

    @usage.after_request
    def no_store(response):
        response.headers["Cache-Control"] = "no-store"
        return response

    @usage.route("/cb/api/usage/session", methods=["POST"])
    def save_session():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"error": "JSON body is required"}), 400

        session_id = data.get("sessionId")
        name = _text(data.get("name"), 100)
        email = _text(data.get("email"), 255).lower() or None
        phone = _text(data.get("phone"), 20) or None
        selections = data.get("selections")
        if (
            not isinstance(session_id, str)
            or not SESSION_ID_PATTERN.match(session_id)
            or not name
            or not (email or phone)
            or not isinstance(selections, dict)
        ):
            return jsonify({"error": "sessionId, name, contact and selections are required"}), 400

        role = selections.get("role")
        role = role if role in ROLES else None
        answers = {
            key: _text(value, MAX_ANSWER_LENGTH)
            for key, value in selections.items()
            if key in ANSWER_KEYS and _text(value, MAX_ANSWER_LENGTH)
        }
        submitted = selections.get("verify_selections") == SUBMIT_ANSWER

        run(
            """
            INSERT INTO chat_usage_sessions
              (session_id, name, email, phone, role, answers, submitted, created_at, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, UTC_TIMESTAMP(), UTC_TIMESTAMP())
            ON DUPLICATE KEY UPDATE
              role = VALUES(role), answers = VALUES(answers),
              submitted = VALUES(submitted), updated_at = UTC_TIMESTAMP()
            """,
            (session_id, name, email, phone, role,
             json.dumps(answers, ensure_ascii=False), submitted),
        )
        return jsonify({"status": "success"})

    @usage.route("/cb/dashboard", methods=["GET"])
    @_login_required
    def dashboard():
        return send_from_directory(os.path.dirname(os.path.abspath(__file__)), "dashboard.html")

    @usage.route("/cb/api/dashboard/summary", methods=["GET"])
    @_login_required
    def summary():
        totals = run(
            """
            SELECT COUNT(*) AS conversations, COUNT(DISTINCT COALESCE(phone, email)) AS users
            FROM chat_usage_sessions
            """,
            fetch=True,
        )[0]
        by_role = {
            row["role"]: row["total"]
            for row in run(
                "SELECT role, COUNT(*) AS total FROM chat_usage_sessions GROUP BY role",
                fetch=True,
            )
        }
        return jsonify({
            "users": totals["users"],
            "conversations": totals["conversations"],
            "services": [{"name": role, "count": by_role.get(role, 0)} for role in ROLES],
            "noChoice": by_role.get(None, 0),
        })

    @usage.route("/cb/api/dashboard/report", methods=["GET"])
    @_login_required
    def report():
        page = min(max(request.args.get("page", 1, type=int), 1), 1_000_000)
        total = run("SELECT COUNT(*) AS total FROM chat_usage_sessions", fetch=True)[0]["total"]
        rows = run(
            """
            SELECT name, email, phone, role, answers, submitted, created_at
            FROM chat_usage_sessions
            ORDER BY created_at DESC, session_id
            LIMIT %s OFFSET %s
            """,
            (PAGE_SIZE, (page - 1) * PAGE_SIZE),
            fetch=True,
        )
        return jsonify({
            "rows": [_report_row(row) for row in rows],
            "page": page,
            "pageSize": PAGE_SIZE,
            "total": total,
        })

    try:
        run(CREATE_TABLE)
    except Exception as e:
        logger.error(f"Could not create the usage table: {e}")

    return usage
