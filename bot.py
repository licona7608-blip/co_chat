import os
import time
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler
import requests
from dotenv import load_dotenv
from google import genai
from telegram import Update
from telegram.ext import ApplicationBuilder, CommandHandler, MessageHandler, filters, ContextTypes

load_dotenv()

TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
ALLOWED_USER_ID = int(os.getenv("ALLOWED_USER_ID", "0"))
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
JB_AI_API_KEY = os.getenv("JB_AI_API_KEY")
JB_AI_ENDPOINT = os.getenv("JB_AI_ENDPOINT", "https://ai.jbe.go.kr/api/v1/chat/completions/")
JB_AI_MODEL = os.getenv("JB_AI_MODEL", "claude-sonnet-5-5")

gemini_client = genai.Client(
    vertexai=False,
    api_key=GEMINI_API_KEY,
)

# Render Web Service 포트 검사 통과용 더미 웹서버
class HealthCheckHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Bot is running")

    def log_message(self, format, *args):
        # UptimeRobot 5분 주기 접속 로그로 콘솔이 지저분해지는 것을 방지
        return

def run_dummy_server():
    port = int(os.environ.get("PORT", 10000))
    server = HTTPServer(("0.0.0.0", port), HealthCheckHandler)
    server.serve_forever()

def is_authorized(update: Update) -> bool:
    return update.effective_user and update.effective_user.id == ALLOWED_USER_ID

def ask_gemini(prompt: str) -> str:
    """
    gemini-3.5-flash-lite를 우선 호출하고,
    503(일시적 서버 과부하) 또는 오류 발생 시 예비 모델로 자동 재시도합니다.
    """
    candidate_models = [
        "gemini-3.5-flash-lite",
        "gemini-3.5-flash",
        "gemini-2.5-flash",
        "gemini-2.5-flash-lite",
    ]
    last_error = None

    for model_name in candidate_models:
        for attempt in range(2):
            try:
                response = gemini_client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                )
                return response.text
            except Exception as e:
                last_error = e
                error_str = str(e)
                # 503 과부하 시 1.5초 대기 후 재시도 또는 다음 모델로 전환
                if "503" in error_str or "UNAVAILABLE" in error_str:
                    time.sleep(1.5)
                    continue
                break

    raise RuntimeError(f"모든 Gemini 모델 호출 실패: {last_error}")

def ask_jb_ai(prompt: str) -> str:
    """
    전북AI API를 호출하며, 404 발생 시에도 숨기지 않고 실제 HTTP 상태코드와 응답 내용을 반환합니다.
    """
    headers = {
        "Authorization": f"Bearer {JB_AI_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": JB_AI_MODEL,
        "messages": [{"role": "user", "content": prompt}],
    }
    endpoints = [
        JB_AI_ENDPOINT,
        "https://ai.jbe.go.kr/api/v1/chat/completions",
        "https://ai.jbe.go.kr/v1/chat/completions",
    ]
    error_logs = []

    for url in dict.fromkeys(endpoints):
        try:
            res = requests.post(url, headers=headers, json=payload, timeout=30)
            if res.status_code == 200:
                return res.json()["choices"][0]["message"]["content"]
            error_logs.append(f"[{res.status_code}] {url} -> {res.text[:120]}")
        except Exception as e:
            error_logs.append(f"[연결오류] {url} -> {e}")

    raise RuntimeError("전북AI 호출 실패 상세:\n" + "\n".join(error_logs))

async def send_long_message(update: Update, text: str):
    for i in range(0, len(text), 4000):
        await update.message.reply_text(text[i:i+4000])

async def handle_gm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update):
        return
    prompt = " ".join(context.args)
    if not prompt:
        await update.message.reply_text("예시: /gm 오늘 할 일 정리해줘")
        return
    try:
        reply = ask_gemini(prompt)
        await send_long_message(update, f"[Gemini]\n{reply}")
    except Exception as e:
        await update.message.reply_text(f"Gemini 오류: {e}")

async def handle_jb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update):
        return
    prompt = " ".join(context.args)
    if not prompt:
        await update.message.reply_text("예시: /jb 가정통신문 초안 써줘")
        return
    try:
        reply = ask_jb_ai(prompt)
        await send_long_message(update, f"[전북AI · {JB_AI_MODEL}]\n{reply}")
    except Exception as e:
        await send_long_message(update, f"{e}")

async def handle_collab(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update):
        return
    prompt = " ".join(context.args)
    if not prompt:
        await update.message.reply_text("예시: /col 초등 4학년 AI 윤리 수업 지도안 짜줘")
        return

    await update.message.reply_text("🤝 AI들이 서로 의견을 주고받으며 답변을 작성 중입니다...")

    try:
        # 1단계: 전북AI 초안 시도, 해외 IP 차단 등으로 실패 시 제미나이(기획자 모드)로 자동 전환
        try:
            draft_source = "전북AI"
            draft = ask_jb_ai(f"다음 질문에 대해 핵심을 짚어 체계적인 1차 답변을 작성해줘:\n{prompt}")
        except Exception:
            draft_source = "Gemini(기획자)"
            draft = ask_gemini(f"당신은 체계적인 교육·기획 전문가입니다. 다음 질문에 대해 구조화된 1차 초안을 작성해줘:\n{prompt}")

        # 2단계: 제미나이(비평가 모드) 검토 피드백
        review_prompt = (
            f"사용자 질문: {prompt}\n\n"
            f"작성된 1차 답변:\n{draft}\n\n"
            "위 1차 답변을 냉철하게 검토해서 놓친 관점, 논리적 허점, 더 구체화할 아이디어를 간결하게 피드백해줘."
        )
        critique = ask_gemini(review_prompt)

        # 3단계: 최종 답변 도출 (전북AI 가능 시 전북AI가, 아니면 제미나이가 통합 완성)
        final_prompt = (
            f"사용자 질문: {prompt}\n\n"
            f"1차 답변:\n{draft}\n\n"
            f"검토 피드백:\n{critique}\n\n"
            "위 검토 피드백을 적극 반영하여 가장 완성도 높은 최종 답변을 작성해줘."
        )
        if draft_source == "전북AI":
            final_source = "전북AI"
            final_answer = ask_jb_ai(final_prompt)
        else:
            final_source = "Gemini(통합완성)"
            final_answer = ask_gemini(final_prompt)

        result = (
            f"💡 [1단계 · {draft_source} 초안 요약]\n{draft[:700]}{'...' if len(draft) > 700 else ''}\n\n"
            f"🔍 [2단계 · Gemini 보완 피드백]\n{critique[:700]}{'...' if len(critique) > 700 else ''}\n\n"
            f"✅ [3단계 · {final_source} 최종 답변]\n{final_answer}"
        )
        await send_long_message(update, result)

    except Exception as e:
        await update.message.reply_text(f"AI 협업 처리 중 오류 발생: {e}")

async def handle_default(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update):
        return
    try:
        reply = ask_gemini(update.message.text)
        await send_long_message(update, reply)
    except Exception as e:
        await update.message.reply_text(f"오류 발생: {e}")

if __name__ == "__main__":
    threading.Thread(target=run_dummy_server, daemon=True).start()
    app = ApplicationBuilder().token(TELEGRAM_TOKEN).build()
    app.add_handler(CommandHandler("gm", handle_gm))
    app.add_handler(CommandHandler("jb", handle_jb))
    app.add_handler(CommandHandler("col", handle_collab))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_default))
    print("전북AI + 제미나이 협업 텔레그램 비서가 실행되었습니다.")
    app.run_polling()
