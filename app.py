from datetime import datetime
import json
import os
from flask import Flask, abort, jsonify, request
from linebot import LineBotApi, WebhookHandler
from linebot.exceptions import InvalidSignatureError
from linebot.models import (
    ImageSendMessage,
    LocationSendMessage,
    MessageEvent,
    StickerSendMessage,
    TextMessage,
    TextSendMessage,
    VideoSendMessage,
)
import requests

app = Flask(__name__)

LINE_CHANNEL_ACCESS_TOKEN = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN", "")
LINE_CHANNEL_SECRET = os.environ.get("LINE_CHANNEL_SECRET", "")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")

if not LINE_CHANNEL_ACCESS_TOKEN or not LINE_CHANNEL_SECRET:
    raise RuntimeError("請設定 LINE_CHANNEL_ACCESS_TOKEN 與 LINE_CHANNEL_SECRET 環境變數")

line_bot_api = LineBotApi(LINE_CHANNEL_ACCESS_TOKEN)
handler = WebhookHandler(LINE_CHANNEL_SECRET)


class HistoryStore:
    def __init__(self, filepath: str = "history.json"):
        self.filepath = filepath
        if not os.path.exists(self.filepath):
            self.write_all([])

    def read_all(self) -> list:
        try:
            with open(self.filepath, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data if isinstance(data, list) else []
        except (json.JSONDecodeError, OSError):
            return []

    def write_all(self, data: list) -> None:
        with open(self.filepath, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

    def append(self, user_id: str, user_msg: str, bot_reply: str) -> None:
        data = self.read_all()
        data.append({
            "user_id": user_id,
            "user_msg": user_msg,
            "bot_reply": bot_reply,
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        })
        self.write_all(data)

    def clear(self) -> None:
        self.write_all([])


class StockService:
    BASE_URL = "https://mis.twse.com.tw/stock/api/getStockInfo.jsp"

    def get_quote(self, stock_id: str) -> str:
        clean_id = stock_id.strip()
        if not clean_id:
            return "⚠️ 請輸入股票代碼，例如：查詢 2330"

        try:
            info = self._fetch_info(clean_id)
            if not info:
                return f"⚠️ 查無此股票代碼（{clean_id}），請確認是否正確（如：2330）"

            name = info.get("n", clean_id)
            open_price = info.get("o", "--")
            now_price = info.get("z", "--")
            yesterday_price = info.get("y", "--")

            if now_price in ("--", "") or yesterday_price in ("--", ""):
                return (
                    f"📈 {name} ({clean_id})\n"
                    f"- 開盤：{open_price} 元\n"
                    f"- 現價：{now_price} 元\n"
                    f"- ⚠️ 無法計算漲跌幅"
                )

            change_percent = ((float(now_price) - float(yesterday_price)) / float(yesterday_price)) * 100
            change_symbol = "+" if change_percent >= 0 else ""
            return (
                f"📈 {name} ({clean_id})\n"
                f"- 開盤：{open_price} 元\n"
                f"- 現價：{now_price} 元\n"
                f"- 漲跌幅：{change_symbol}{change_percent:.2f}%"
            )
        except (ValueError, ZeroDivisionError, requests.RequestException):
            return "⚠️ 無法取得股票資訊，請稍後再試"

    def _fetch_info(self, stock_id: str):
        for market in ("tse", "otc"):
            params = {"ex_ch": f"{market}_{stock_id}.tw", "json": "1", "delay": "0"}
            res = requests.get(self.BASE_URL, params=params, timeout=10)
            res.raise_for_status()
            msg_array = res.json().get("msgArray") or []
            if msg_array:
                return msg_array[0]
        return None


class GeminiService:
    def __init__(self, api_key: str, model: str):
        self.api_key = api_key
        self.model = model

    def reply(self, prompt: str) -> str:
        if not self.api_key:
            return "⚠️ 尚未設定 GEMINI_API_KEY，目前無法使用 AI 對話"

        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        params = {"key": self.api_key}
        payload = {"contents": [{"parts": [{"text": prompt}]}]}

        try:
            res = requests.post(url, params=params, json=payload, timeout=15)
            if res.status_code == 200:
                candidates = res.json().get("candidates") or []
                parts = candidates[0].get("content", {}).get("parts") or []
                return parts[0].get("text", "⚠️ 模型未回傳文字內容")
            return f"❌ Gemini API 錯誤：{res.status_code}"
        except requests.RequestException as exc:
            return f"❌ 網路或逾時錯誤：{exc}"


history_store = HistoryStore("history.json")
stock_service = StockService()
gemini_service = GeminiService(GEMINI_API_KEY, GEMINI_MODEL)


@app.route("/callback", methods=["POST"])
def callback():
    signature = request.headers.get("X-Line-Signature", "")
    body = request.get_data(as_text=True)
    try:
        handler.handle(body, signature)
    except InvalidSignatureError:
        abort(400)
    return "OK"


@handler.add(MessageEvent, message=TextMessage)
def handle_text_message(event):
    user_id = event.source.user_id
    raw_text = event.message.text.strip()
    lower_text = raw_text.lower()

    if raw_text.startswith("查詢"):
        stock_id = raw_text.replace("查詢", "", 1).strip()
        bot_reply = stock_service.get_quote(stock_id)
        line_bot_api.reply_message(event.reply_token, TextSendMessage(bot_reply))
        history_store.append(user_id, raw_text, bot_reply)

    elif lower_text in ["貼圖", "sticker"]:
        line_bot_api.reply_message(
            event.reply_token,
            StickerSendMessage(package_id="1", sticker_id="2"),
        )

    elif lower_text in ["圖片", "image"]:
        line_bot_api.reply_message(
            event.reply_token,
            ImageSendMessage(
                original_content_url="https://imagizer.imageshack.com/img924/1599/mdVSWW.jpg",
                preview_image_url="https://imagizer.imageshack.com/img924/1599/mdVSWW.jpg",
            ),
        )

    elif lower_text in ["影片", "video"]:
        line_bot_api.reply_message(
            event.reply_token,
            VideoSendMessage(
                original_content_url="https://download.samplelib.com/mp4/sample-5s.mp4",
                preview_image_url="https://i.imgur.com/G7PVYLF.jpg",
            ),
        )

    elif lower_text in ["位置", "location"]:
        line_bot_api.reply_message(
            event.reply_token,
            LocationSendMessage(
                title="台大資工系館",
                address="台北市大安區羅斯福路四段1號",
                latitude=25.0173405,
                longitude=121.5397519,
            ),
        )

    else:
        bot_reply = gemini_service.reply(raw_text)
        line_bot_api.reply_message(event.reply_token, TextSendMessage(bot_reply))
        history_store.append(user_id, raw_text, bot_reply)


@app.route("/history", methods=["GET", "DELETE"])
def manage_history():
    if request.method == "GET":
        return jsonify(history_store.read_all())
    history_store.clear()
    return jsonify({"message": "歷史紀錄已清空"}), 200


if __name__ == "__main__":
    app.run()
