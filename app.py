import os
from flask import Flask, request, abort, render_template
from linebot.v3 import WebhookHandler
from linebot.v3.exceptions import InvalidSignatureError
from linebot.v3.messaging import Configuration, ApiClient, MessagingApi, ReplyMessageRequest, PushMessageRequest, TextMessage
from linebot.v3.webhooks import MessageEvent, TextMessageContent
import yfinance as yf

# 設定從最外層讀取 index.html 與靜態檔案，解決首頁找不到畫面的問題
app = Flask(__name__, template_folder='.', static_folder='.', static_url_path='')

LINE_CHANNEL_SECRET = os.environ.get('LINE_CHANNEL_SECRET')
LINE_ACCESS_TOKEN = os.environ.get('LINE_ACCESS_TOKEN')
LINE_USER_ID = os.environ.get('LINE_USER_ID')

configuration = Configuration(access_token=LINE_ACCESS_TOKEN)
handler = WebhookHandler(LINE_CHANNEL_SECRET)

@app.route("/")
def home():
    return render_template("index.html")

@app.route("/healthz")
def healthz():
    return "OK", 200

@app.route("/callback", methods=['POST'])
def callback():
    signature = request.headers['X-Line-Signature']
    body = request.get_data(as_text=True)
    try:
        handler.handle(body, signature)
    except InvalidSignatureError:
        abort(400)
    return 'OK'

def get_stock_detail(symbol):
    query_symbol = f"{symbol}.TW" if symbol.isdigit() else symbol
    ticker = yf.Ticker(query_symbol)
    hist = ticker.history(period="5d")
    
    # 若台股上市(.TW)查無資料，自動嘗試上櫃(.TWO)
    if hist.empty and symbol.isdigit():
        query_symbol = f"{symbol}.TWO"
        ticker = yf.Ticker(query_symbol)
        hist = ticker.history(period="5d")
        
    if hist.empty:
        return None

    current = hist['Close'].iloc[-1]
    prev = hist['Close'].iloc[-2] if len(hist) >= 2 else current
    change = current - prev
    pct = (change / prev * 100) if prev != 0 else 0
    high = hist['High'].iloc[-1]
    low = hist['Low'].iloc[-1]
    volume = int(hist['Volume'].iloc[-1])

    trend = "🔺" if change > 0 else ("💚" if change < 0 else "➖")
    return (
        f"📊 {query_symbol} 即時行情\n"
        f"━━━━━━━━━━━━\n"
        f"現價：{current:.2f}\n"
        f"漲跌：{trend} {change:+.2f} ({pct:+.2f}%)\n"
        f"最高：{high:.2f} ｜ 最低：{low:.2f}\n"
        f"成交量：{volume:,}"
    )

def get_usd_twd():
    ticker = yf.Ticker("TWD=X")
    hist = ticker.history(period="2d")
    if hist.empty:
        return "暫時無法取得美元匯率，請稍後再試。"
    rate = hist['Close'].iloc[-1]
    return f"💵 美元兌台幣 (USD/TWD)\n目前參考匯率：{rate:.3f} 元"

def get_stock_news(symbol):
    query_symbol = f"{symbol}.TW" if symbol.isdigit() else symbol
    ticker = yf.Ticker(query_symbol)
    news_list = ticker.news
    if not news_list:
        return f"目前找不到 {query_symbol} 的最新新聞。"
    
    lines = [f"📰 {query_symbol} 最新消息："]
    for item in news_list[:3]:
        content = item.get('content', item)
        title = content.get('title', '無標題')
        link = content.get('canonicalUrl', {}).get('url') or item.get('link', '')
        lines.append(f"\n• {title}\n{link}")
    return "\n".join(lines)

@handler.add(MessageEvent, message=TextMessageContent)
def handle_message(event):
    text = event.message.text.strip().upper()

    if text in ["?", "？", "HELP", "幫助", "說明", "指令"]:
        reply_text = (
            "🤖 市場追蹤機器人指令表\n"
            "━━━━━━━━━━━━\n"
            "1️⃣ 查股價與漲跌：直接輸入代號\n"
            "   (例：2330、0050、AAPL、NVDA)\n"
            "2️⃣ 查美元匯率：輸入「匯率」或「USD」\n"
            "3️⃣ 查個股新聞：輸入「新聞 代號」\n"
            "   (例：新聞 2330 或 新聞 TSLA)"
        )
    elif text in ["匯率", "USD", "美金", "美元"]:
        reply_text = get_usd_twd()
    elif text.startswith("新聞 "):
        target = text.replace("新聞 ", "").strip()
        reply_text = get_stock_news(target)
    else:
        res = get_stock_detail(text)
        reply_text = res if res else f"找不到「{text}」的資料，請確認代號是否正確（輸入「說明」查看指令）。"

    with ApiClient(configuration) as api_client:
        MessagingApi(api_client).reply_message(
            ReplyMessageRequest(
                reply_token=event.reply_token,
                messages=[TextMessage(text=reply_text)]
            )
        )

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

