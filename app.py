import os
import re
import ssl
import time
import smtplib
import threading
import logging
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from collections import defaultdict, deque

import requests
from flask import Flask, jsonify, request
from flask_cors import CORS

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("1neuro-feedback-api")

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 32 * 1024  # 32 KB max payload

# --- General ---
ALLOWED_ORIGINS = [
    o.strip().rstrip("/")
    for o in (os.getenv("ALLOWED_ORIGINS") or "https://1neuro.ru,https://www.1neuro.ru").split(",")
    if o.strip()
]
RATE_LIMIT_MAX = int(os.getenv("RATE_LIMIT_MAX") or "5")
RATE_LIMIT_WINDOW_SEC = int(os.getenv("RATE_LIMIT_WINDOW_SEC") or "600")

# --- Channel 1: SMTP Email (primary, works on Layero ports 465 and 587) ---
SMTP_HOST = (os.getenv("SMTP_HOST") or "").strip()
SMTP_PORT = int((os.getenv("SMTP_PORT") or "465").strip() or "465")
SMTP_USER = (os.getenv("SMTP_USER") or "").strip()
SMTP_PASSWORD = (os.getenv("SMTP_PASSWORD") or "").strip()
SMTP_FROM = (os.getenv("SMTP_FROM") or SMTP_USER).strip()
SMTP_FROM_NAME = (os.getenv("SMTP_FROM_NAME") or "1Neuro.ru Заявки").strip()
SMTP_TO = [
    addr.strip()
    for addr in (os.getenv("SMTP_TO") or SMTP_USER).split(",")
    if addr.strip()
]
_smtp_ssl_env = (os.getenv("SMTP_USE_SSL") or "").strip().lower()
_smtp_tls_env = (os.getenv("SMTP_USE_TLS") or "").strip().lower()
SMTP_USE_SSL = (_smtp_ssl_env in ("1", "true", "yes")) if _smtp_ssl_env else (SMTP_PORT == 465)
SMTP_USE_TLS = (_smtp_tls_env in ("1", "true", "yes")) if _smtp_tls_env else (not SMTP_USE_SSL and SMTP_PORT == 587)
SMTP_TIMEOUT = int((os.getenv("SMTP_TIMEOUT") or "12").strip() or "12")

# --- Channel 2: MAX Bot API (optional) ---
MAX_BOT_TOKEN = (os.getenv("MAX_BOT_TOKEN") or "").strip()
MAX_USER_ID = (os.getenv("MAX_USER_ID") or "").strip()
MAX_CHAT_ID = (os.getenv("MAX_CHAT_ID") or "").strip()
MAX_API_BASE = (os.getenv("MAX_API_BASE") or "https://platform-api2.max.ru").strip().rstrip("/")
MAX_CA_BUNDLE = (os.getenv("MAX_CA_BUNDLE") or "").strip()
MAX_TIMEOUT = int((os.getenv("MAX_TIMEOUT") or "8").strip() or "8")
MAX_TEXT_LEN = 4000

# --- Channel 3: Telegram Bot API (optional; may be throttled/blocked from RF) ---
TELEGRAM_BOT_TOKEN = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
TELEGRAM_CHAT_IDS = [
    cid.strip()
    for cid in (os.getenv("TELEGRAM_CHAT_ID") or "").split(",")
    if cid.strip()
]
TELEGRAM_API_BASE = (os.getenv("TELEGRAM_API_BASE") or "https://api.telegram.org").strip().rstrip("/")
TELEGRAM_PROXY = (os.getenv("TELEGRAM_PROXY") or "").strip()
TELEGRAM_TIMEOUT = int((os.getenv("TELEGRAM_TIMEOUT") or "5").strip() or "5")
TG_TEXT_LEN = 4000

CORS(
    app,
    resources={
        r"/api/*": {
            "origins": ALLOWED_ORIGINS,
            "methods": ["POST", "OPTIONS"],
            "allow_headers": ["Content-Type"],
            "max_age": 3600,
        }
    },
)

# --- In-memory rate limiter (single worker + threads) ---
_rate_lock = threading.Lock()
_rate_buckets: dict[str, deque[float]] = defaultdict(deque)

EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9.\-]{1,253}\.[A-Za-z]{2,24}$")


def get_client_ip() -> str:
    fwd = request.headers.get("X-Forwarded-For", "").strip()
    if fwd:
        first = fwd.split(",")[0].strip()
        if re.match(r"^[0-9a-fA-F:.]{3,45}$", first):
            return first
    return (request.remote_addr or "unknown").strip()


def is_rate_limited(ip: str) -> bool:
    now = time.monotonic()
    cutoff = now - RATE_LIMIT_WINDOW_SEC
    with _rate_lock:
        bucket = _rate_buckets[ip]
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        if len(bucket) >= RATE_LIMIT_MAX:
            return True
        bucket.append(now)
        if len(_rate_buckets) > 2000:
            stale = [k for k, v in _rate_buckets.items() if not v or v[-1] < cutoff]
            for k in stale:
                del _rate_buckets[k]
    return False


def clean_str(val, max_len: int) -> str:
    if val is None:
        return ""
    s = str(val).replace("\r\n", "\n").replace("\r", "\n").strip()
    return s[:max_len]


def clean_header(val: str, max_len: int = 120) -> str:
    return re.sub(r"[\r\n]+", " ", str(val or "")).strip()[:max_len]


def channels_status() -> dict[str, bool]:
    return {
        "smtp": bool(SMTP_HOST and SMTP_USER and SMTP_PASSWORD and SMTP_FROM and SMTP_TO),
        "max": bool(MAX_BOT_TOKEN and (MAX_USER_ID or MAX_CHAT_ID)),
        "telegram": bool(TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_IDS),
    }


def send_via_smtp(subject: str, body: str, reply_to_candidate: str = "") -> tuple[bool, str]:
    msg = EmailMessage()
    msg["Subject"] = clean_header(subject, 180)
    msg["From"] = formataddr((clean_header(SMTP_FROM_NAME, 60), clean_header(SMTP_FROM, 120)))
    msg["To"] = ", ".join(clean_header(a, 120) for a in SMTP_TO)
    msg["Message-ID"] = make_msgid()

    candidate = clean_header(reply_to_candidate, 120)
    if candidate and EMAIL_RE.match(candidate):
        msg["Reply-To"] = candidate

    msg.set_content(body, subtype="plain", charset="utf-8")
    ctx = ssl.create_default_context()

    try:
        if SMTP_USE_SSL:
            with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=SMTP_TIMEOUT, context=ctx) as server:
                server.login(SMTP_USER, SMTP_PASSWORD)
                server.send_message(msg)
        else:
            with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=SMTP_TIMEOUT) as server:
                server.ehlo()
                if SMTP_USE_TLS:
                    server.starttls(context=ctx)
                    server.ehlo()
                server.login(SMTP_USER, SMTP_PASSWORD)
                server.send_message(msg)
        return True, "ok"
    except smtplib.SMTPAuthenticationError as exc:
        log.error("SMTP auth error (check login/app password & active SMTP plan): %s", exc)
        return False, "smtp_auth_error"
    except (smtplib.SMTPException, OSError, ssl.SSLError) as exc:
        log.error("SMTP send error (%s:%s): %s", SMTP_HOST, SMTP_PORT, exc)
        return False, "smtp_error"


def send_via_max(text: str) -> tuple[bool, str]:
    params = {"user_id": MAX_USER_ID} if MAX_USER_ID else {"chat_id": MAX_CHAT_ID}
    url = f"{MAX_API_BASE}/messages"
    headers = {
        "Authorization": MAX_BOT_TOKEN,  # Raw token, NO 'Bearer ' prefix
        "Content-Type": "application/json",
    }
    verify_arg = MAX_CA_BUNDLE if MAX_CA_BUNDLE else True

    try:
        resp = requests.post(
            url,
            params=params,
            headers=headers,
            json={"text": text[:MAX_TEXT_LEN]},
            timeout=MAX_TIMEOUT,
            verify=verify_arg,
        )
    except requests.exceptions.SSLError as exc:
        log.error("MAX TLS error (check Russian Trusted Root CA): %s", exc)
        return False, "max_tls_error"
    except requests.RequestException as exc:
        log.error("MAX network error: %s", exc)
        return False, "max_network_error"

    if resp.status_code >= 400:
        log.error("MAX HTTP %s: %s", resp.status_code, resp.text[:300])
        return False, "max_http_error"

    try:
        payload = resp.json()
        if isinstance(payload, dict) and payload.get("success") is False:
            log.error("MAX refused message: %s", payload)
            return False, "max_api_refused"
    except ValueError:
        pass

    return True, "ok"


def send_via_telegram(text: str) -> tuple[bool, str]:
    url = f"{TELEGRAM_API_BASE}/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    proxies = {"http": TELEGRAM_PROXY, "https": TELEGRAM_PROXY} if TELEGRAM_PROXY else None
    safe_text = text[:TG_TEXT_LEN]
    any_ok = False
    last_err = "tg_error"

    for cid in TELEGRAM_CHAT_IDS:
        try:
            resp = requests.post(
                url,
                json={
                    "chat_id": cid,
                    "text": safe_text,
                    "disable_web_page_preview": True,
                },
                timeout=TELEGRAM_TIMEOUT,
                proxies=proxies,
            )
            if resp.status_code < 400:
                payload = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
                if payload.get("ok", True):
                    any_ok = True
                else:
                    log.error("Telegram refused chat_id=%s: %s", cid, payload)
                    last_err = "tg_refused"
            else:
                log.error("Telegram HTTP %s for chat_id=%s: %s", resp.status_code, cid, resp.text[:300])
                last_err = "tg_http_error"
        except requests.RequestException as exc:
            log.error("Telegram network/block error for chat_id=%s: %s", cid, exc)
            last_err = "tg_network_error"

    return (True, "ok") if any_ok else (False, last_err)


@app.get("/")
@app.get("/health")
def health():
    ch = channels_status()
    return jsonify(
        {
            "ok": True,
            "service": "1neuro-feedback-api",
            "version": "2.0",
            "configured": any(ch.values()),
            "channels": ch,
        }
    )


@app.post("/api/feedback")
def feedback():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"ok": False, "error": "Ожидался JSON-запрос."}), 400

    # Honeypot field for bots — pretend success silently
    if clean_str(data.get("website"), 200):
        return jsonify({"ok": True, "delivered": []})

    ch = channels_status()
    if not any(ch.values()):
        log.warning("Feedback received but NO delivery channel is configured.")
        return (
            jsonify(
                {
                    "ok": False,
                    "error": "Сервис отправки ещё не настроен (укажите SMTP, MAX или Telegram в переменных окружения).",
                }
            ),
            503,
        )

    if data.get("consent") is not True:
        return (
            jsonify({"ok": False, "error": "Отметьте согласие на обработку персональных данных."}),
            400,
        )

    contact = clean_str(data.get("contact"), 120)
    message = clean_str(data.get("message"), 2000)
    name = clean_str(data.get("name"), 80)
    service = clean_str(data.get("service"), 120)
    source = clean_str(data.get("source"), 32) or "widget"
    page_url = clean_str(data.get("page_url"), 300)

    if len(contact) < 3:
        return (
            jsonify({"ok": False, "error": "Укажите контакт для ответа (телефон, MAX, Telegram или email)."}),
            400,
        )
    if len(message) < 2:
        return jsonify({"ok": False, "error": "Напишите короткое сообщение или вопрос."}), 400

    ip = get_client_ip()
    if is_rate_limited(ip):
        return (
            jsonify({"ok": False, "error": "Слишком много сообщений подряд. Подождите немного и попробуйте снова."}),
            429,
        )

    source_labels = {
        "bot_widget": "Робот на сайте",
        "modal": "Окно «Обсудить задачу»",
        "inline": "Форма на странице",
    }
    source_label = source_labels.get(source, source)

    subject_topic = service or "Новое обращение"
    subject = f"[1Neuro.ru] {subject_topic} — {contact}"

    lines = [
        f"Новая заявка с сайта 1neuro.ru ({source_label})",
        f"Контакт: {contact}",
    ]
    if name:
        lines.append(f"Имя: {name}")
    if service:
        lines.append(f"Тема: {service}")
    lines.append("")
    lines.append("Сообщение:")
    lines.append(message)
    if page_url:
        lines.append("")
        lines.append(f"Страница: {page_url}")

    body_text = "\n".join(lines)

    delivered = []
    errors = {}

    # Priority order: SMTP (domestic, reliable) -> MAX (domestic) -> Telegram (optional fallback)
    if ch["smtp"]:
        ok, err = send_via_smtp(subject, body_text, reply_to_candidate=contact)
        if ok:
            delivered.append("smtp")
        else:
            errors["smtp"] = err

    if ch["max"]:
        ok, err = send_via_max(body_text)
        if ok:
            delivered.append("max")
        else:
            errors["max"] = err

    if ch["telegram"]:
        ok, err = send_via_telegram(body_text)
        if ok:
            delivered.append("telegram")
        else:
            errors["telegram"] = err

    if delivered:
        if errors:
            log.warning("Partial delivery: ok=%s failed=%s", delivered, errors)
        else:
            log.info("Delivered to: %s", delivered)
        return jsonify({"ok": True, "delivered": delivered})

    log.error("All configured channels failed: %s", errors)
    return (
        jsonify(
            {
                "ok": False,
                "error": "Не удалось доставить сообщение. Попробуйте позже или напишите напрямую в мессенджер.",
            }
        ),
        502,
    )


@app.errorhandler(413)
def too_large(_err):
    return jsonify({"ok": False, "error": "Сообщение слишком большое."}), 413


if __name__ == "__main__":
    port = int(os.getenv("PORT") or "5000")
    app.run(host="0.0.0.0", port=port, debug=False)
