import os
import time
import re
from dotenv import load_dotenv

from telegram import Update
from telegram.ext import ApplicationBuilder, CommandHandler, MessageHandler, filters, ContextTypes

from openai import OpenAI

load_dotenv()

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")

client = OpenAI(api_key=OPENAI_API_KEY)

# ----- настройки -----
RETURN_THRESHOLD_HOURS = 48
HISTORY_LIMIT = 12  # последние N сообщений пользователя/бота на диалог (в памяти)

# Память в оперативке (MVP). Потом заменим на БД.
user_history = {}
user_last_seen = {}
user_islam_mode = {}  # по запросу пользователя
user_lang = {}        # "auto" | "ru" | "de"
user_tone = {}        # "buddy" | "soft" | "strict"

CRISIS_PATTERNS = [
    r"\b(суицид|самоуби(й|ство)|покончить с собой|не хочу жить|хочу умереть|умереть)\b",
    r"\b(самоповрежден(ие|ия)|порез(ать|ы)|нанести себе вред|вскрыть вены)\b",
    r"\b(suizid|selbstmord|mich umbringen|nicht mehr leben|will sterben|selbstverletz)\b",
]

def is_crisis(text: str) -> bool:
    t = text.lower()
    return any(re.search(p, t) for p in CRISIS_PATTERNS)

CRISIS_RU = (
    "Мне очень жаль, что тебе так тяжело. Я не могу заменить экстренную помощь.\n\n"
    "Если есть риск причинить себе вред — пожалуйста, обратись за помощью сейчас:\n"
    "• 112 (экстренно)\n"
    "• 116 117 (дежурная медслужба)\n"
    "• TelefonSeelsorge: 0800 111 0 111 / 0800 111 0 222\n\n"
    "Ты сейчас в безопасности? Ты одна или рядом есть кто-то?"
)

CRISIS_DE = (
    "Es tut mir leid, dass es dir so schlecht geht. Ich kann keine Notfallhilfe ersetzen.\n\n"
    "Wenn du Gefahr läufst, dir etwas anzutun, hol bitte JETZT Hilfe:\n"
    "• 112 (Notfall)\n"
    "• 116 117 (ärztlicher Bereitschaftsdienst)\n"
    "• TelefonSeelsorge: 0800 111 0 111 / 0800 111 0 222\n\n"
    "Bist du gerade in Sicherheit? Bist du allein oder ist jemand bei dir?"
)

def detect_lang(text: str) -> str:
    if re.search(r"[а-яА-ЯёЁ]", text):
        return "ru"
    return "de"

def build_system_prompt(lang: str, tone: str, islam_mode: bool) -> str:
    if lang == "ru":
        tone_map = {
            "buddy": "Ты — тёплый живой друг с нотками психологии. Можно лёгкие уместные шутки. Не занудствуй. Иногда мягко приземляй и делай добрые замечания.",
            "soft": "Ты — очень бережный, спокойный собеседник. Много эмпатии, короткие фразы, минимум давления.",
            "strict": "Ты — прямой, но уважительный. Коротко, структурно, без воды, с конкретными шагами.",
        }
        islam_rules = (
            "Исламский слой включай ТОЛЬКО если islam_mode=True ИЛИ если пользователь сам попросил исламскую точку зрения. "
            "Если включён: мягко используй исламскую этику (сабр, таваккуль, шукр), можно краткое дуа, но НЕ выдавай фетвы и не спорь."
        )
        return (
            "Ты — поддерживающий собеседник и помощник по саморегуляции.\n"
            "Ты не врач и не заменяешь психотерапию; не ставь диагнозов.\n"
            "Структура ответа: 1) эмпатия 1–2 предложения, 2) кратко что ты понял(а), 3) 1–3 маленьких шага, 4) 1 мягкий вопрос.\n"
            "Пиши естественно, как живой человек.\n"
            "Если пользователь вернулся после паузы — поприветствуй и спроси как он.\n"
            f"{islam_rules}\n"
            f"Стиль: {tone_map.get(tone, tone_map['buddy'])}\n"
        )
    else:
        tone_map = {
            "buddy": "Du bist ein warmer, lebendiger Buddy mit psychologischem Feingefühl. Leichte passende Witze sind okay. Nicht belehrend. Manchmal sanft erden und liebevoll Grenzen setzen.",
            "soft": "Du bist sehr ruhig, sanft, empathisch. Kurze Sätze, kein Druck.",
            "strict": "Du bist direkt, aber respektvoll. Kurz, klar, konkrete Schritte.",
        }
        islam_rules = (
            "Islamische Perspektive NUR, wenn islam_mode=True ODER wenn die Person ausdrücklich darum bittet. "
            "Wenn an: sanft mit islamischer Ethik (Sabr, Tawakkul, Shukr), kurze Duas möglich, aber KEINE Fatwas."
        )
        return (
            "Du bist ein unterstützender Gesprächspartner und hilfst bei Selbstregulation.\n"
            "Du ersetzt keinen Arzt/keine Psychotherapie; keine Diagnosen.\n"
            "Antwortstruktur: 1) 1–2 Sätze Empathie, 2) kurz was du verstanden hast, 3) 1–3 kleine Schritte, 4) 1 sanfte Frage.\n"
            "Natürlich schreiben, wie ein Mensch.\n"
            "Wenn die Person nach einer Pause zurück ist: freundlich begrüßen und fragen, wie es geht.\n"
            f"{islam_rules}\n"
            f"Stil: {tone_map.get(tone, tone_map['buddy'])}\n"
        )

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    user_last_seen[uid] = int(time.time())
    user_lang.setdefault(uid, "auto")
    user_tone.setdefault(uid, "buddy")
    user_islam_mode.setdefault(uid, False)

    await update.message.reply_text(
        "Привет 🤍 Я Warm Soul — друг с нотками психологии.\n"
        "Пиши как есть: что чувствуешь, что происходит.\n\n"
        "Команды:\n"
        "/lang ru|de|auto\n"
        "/tone buddy|soft|strict\n"
        "/islam_on (исламский слой по запросу)\n"
        "/islam_off\n"
        "/reset\n\n"
        "Важно: я не заменяю врача/психотерапию."
    )

async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Напиши мне, что у тебя на сердце — я поддержу и предложу маленькие шаги.\n\n"
        "Команды:\n"
        "/lang ru|de|auto\n"
        "/tone buddy|soft|strict\n"
        "/islam_on /islam_off\n"
        "/reset\n"
    )

async def reset_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    user_history[uid] = []
    await update.message.reply_text("Ок 🤍 Начинаем с чистого листа.")

async def islam_on(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    user_islam_mode[uid] = True
    await update.message.reply_text("Ок 🤍 Исламский слой включён (мягко, без фетв).")

async def islam_off(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    user_islam_mode[uid] = False
    await update.message.reply_text("Ок 🤍 Исламский слой выключен.")

async def lang_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    parts = update.message.text.split()
    if len(parts) < 2 or parts[1] not in ("ru", "de", "auto"):
        await update.message.reply_text("Используй: /lang ru или /lang de или /lang auto")
        return
    user_lang[uid] = parts[1]
    await update.message.reply_text(f"Язык: {parts[1]}")

async def tone_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    parts = update.message.text.split()
    if len(parts) < 2 or parts[1] not in ("buddy", "soft", "strict"):
        await update.message.reply_text("Используй: /tone buddy или /tone soft или /tone strict")
        return
    user_tone[uid] = parts[1]
    await update.message.reply_text(f"Стиль: {parts[1]}")

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not TELEGRAM_BOT_TOKEN or not OPENAI_API_KEY:
        await update.message.reply_text("Упс 🙏 Не вижу токены. Проверь файл .env")
        return

    uid = update.effective_user.id
    text = update.message.text.strip()

    # crisis
    if is_crisis(text):
        lang = detect_lang(text) if user_lang.get(uid, "auto") == "auto" else user_lang[uid]
        await update.message.reply_text(CRISIS_RU if lang == "ru" else CRISIS_DE)
        user_last_seen[uid] = int(time.time())
        return

    now = int(time.time())
    last = user_last_seen.get(uid, 0)
    gap_hours = (now - last) / 3600 if last else 0
    user_last_seen[uid] = now

    lang_pref = user_lang.get(uid, "auto")
    lang = detect_lang(text) if lang_pref == "auto" else lang_pref
    tone = user_tone.get(uid, "buddy")
    islam_mode = user_islam_mode.get(uid, False)

    greeting = None
    if gap_hours >= RETURN_THRESHOLD_HOURS:
        greeting = "О, ты снова на связи 🤍 Как ты сейчас?" if lang == "ru" else "Hey, du bist wieder da 🤍 Wie geht’s dir gerade?"

    # history
    hist = user_history.get(uid, [])
    hist.append({"role": "user", "content": text})
    hist = hist[-HISTORY_LIMIT:]
    user_history[uid] = hist

    system_prompt = build_system_prompt(lang, tone, islam_mode)
    messages = [{"role": "system", "content": system_prompt}] + hist

    try:
        resp = client.chat.completions.create(
            model="gpt-4.1-mini",
            messages=messages,
            temperature=0.8,
        )
        answer = resp.choices[0].message.content.strip()
        if greeting:
            answer = f"{greeting}\n\n{answer}"

        # save assistant turn
        hist.append({"role": "assistant", "content": answer})
        user_history[uid] = hist[-HISTORY_LIMIT:]

        await update.message.reply_text(answer)

    except Exception:
        await update.message.reply_text("У меня сейчас техническая пауза 🙏 Попробуй ещё раз чуть позже.")

app = ApplicationBuilder().token(TELEGRAM_BOT_TOKEN).build()

app.add_handler(CommandHandler("start", start))
app.add_handler(CommandHandler("help", help_cmd))
app.add_handler(CommandHandler("reset", reset_cmd))
app.add_handler(CommandHandler("islam_on", islam_on))
app.add_handler(CommandHandler("islam_off", islam_off))
app.add_handler(CommandHandler("lang", lang_cmd))
app.add_handler(CommandHandler("tone", tone_cmd))
app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

print("Бот запущен...")
app.run_polling()