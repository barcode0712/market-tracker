import os
from flask import Flask, request, abort, render_template
from linebot.v3 import WebhookHandler
from linebot.v3.exceptions import InvalidSignatureError
from linebot.v3.messaging import Configuration, ApiClient, MessagingApi, ReplyMessageRequest, PushMessageRequest, TextMessage
from linebot.v3.webhooks import MessageEvent, TextMessageContent
import yfinance as yf

app = Flask(__name__)

LINE_CHANNEL_SECRET = os.environ.get('LINE_CHANNEL_SECRET')
LINE_ACCESS_TOKEN = os.environ.get('LINE_ACCESS_TOKEN')
LINE_USER_ID = os.environ.get('LINE_USER_ID')

configuration = Configuration(access_token=LINE_ACCESS_TOKEN)
handler = WebhookHandler(LINE_CHANNEL_SECRET)

# 1. 首頁：顯示您原本的看盤網頁
@app.route("/")
def home():
    return render_template("index.html")

# 2. LINE 查詢接收端
@app.route("/callback", methods=['POST'])
def callback():
    signature = request.headers['X-Line-Signature']
    body = request.get_data(as_text=True)
    try:
        handler.handle(body, signature)
    except InvalidSignatureError:
        abort(400)
    return 'OK'

@handler.add(MessageEvent, message=TextMessageContent)
def handle_message(event):
    symbol = event.message.text.strip().upper()
    query_symbol = f"{symbol}.TW" if symbol.isdigit() else symbol
    try:
        price = yf.Ticker(query_symbol).fast_info['last_price']
        reply_text = f"📊 {query_symbol} 目前價格：{price:.2f}"
    except Exception:
        reply_text = f"找不到「{symbol}」的報價，請確認代號是否正確。"

    with ApiClient(configuration) as api_client:
        MessagingApi(api_client).reply_message(
            ReplyMessageRequest(reply_token=event.reply_token, messages=[TextMessage(text=reply_text)])
        )

# 3. 主動推播接口
@app.route("/push_alert")
def push_alert():
    if not LINE_USER_ID:
        return "尚未設定 LINE_USER_ID", 400
    with ApiClient(configuration) as api_client:
        MessagingApi(api_client).push_message(
            PushMessageRequest(to=LINE_USER_ID, messages=[TextMessage(text="🔔 市場追蹤定時推播通知！")])
        )
    return "推播成功"

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
