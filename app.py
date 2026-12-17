import os
import io
import time
import matplotlib
matplotlib.use('Agg')  # 設定無螢幕繪圖模式，避免在 Render 伺服器上報錯
import mplfinance as mpf
import yfinance as yf
from flask import Flask, request, abort, render_template, send_file
from linebot.v3 import WebhookHandler
from linebot.v3.exceptions import InvalidSignatureError
from linebot.v3.messaging import (
    Configuration, ApiClient, MessagingApi,
    ReplyMessageRequest, PushMessageRequest,
    TextMessage, ImageMessage
)
from linebot.v3.webhooks import MessageEvent, TextMessageContent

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

# 動態產生 K 線圖的網址接口（供 LINE 伺服器讀取圖片）
@app.route("/chart/<symbol>.png")
def stock_chart(symbol):
    ticker = yf.Ticker(symbol)
    hist = ticker.history(period="3mo")  # 抓取近 3 個月日 K 資料
    if hist.empty:
        abort(404)

    # 設定台灣看盤習慣：紅漲綠跌
    mc = mpf.make_marketcolors(up='#ef5350', down='#26a69a', inherit=True)
    s = mpf.make_mpf_style(marketcolors=mc, gridstyle=':', y_on_right=True)

    buf = io.BytesIO()
    mpf.plot(
        hist,
        type='candle',
        mav=(5, 20),       # 顯示 5 日與 20 日均線
        volume=True,       # 顯示下方成交量
        title=f"\n{symbol} Daily K-Line (3M)",
        style=s,
        savefig=dict(fname=buf, dpi=120, bbox_inches='tight')
    )
    buf.seek(0)
    return send_file(buf, mimetype='image/png')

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
        return None, None

    current = hist['Close'].iloc[-1]
    prev = hist['Close'].iloc[-2] if len(hist) >= 2 else current
    change = current - prev
    pct = (change / prev * 100) if prev != 0 else 0
    high = hist['High'].iloc[-1]
    low = hist['Low'].iloc[-1]
    volume = int(hist['Volume'].iloc[-1])

    trend = "🔺" if change > 0 else ("💚" if change < 0 else "➖")
    text = (
        f"📊 {query_symbol} 即時行情\n"
        f"━━━━━━━━━━━━\n"
        f"現價：{current:.2f}\n"
        f"當日漲跌：{trend} {change:+.2f} ({pct:+.2f}%)\n"
        f"最高：{high:.2f} ｜ 最低：{low:.2f}\n"
        f"成交量：{volume:,}\n"
        f"📈 附圖：近3個月日K線 (紅MA5 / 藍MA20)"
    )
    return text, query_symbol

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
    messages = []

    if text in ["?", "？", "HELP", "幫助", "說明", "指令"]:
        reply_text = (
            "🤖 市場追蹤機器人指令表\n"
            "━━━━━━━━━━━━\n"
            "1️⃣ 查股價與K線圖：直接輸入代號\n"
            "   (例：2330、0050、AAPL、NVDA)\n"
            "2️⃣ 查美元匯率：輸入「匯率」或「USD」\n"
            "3️⃣ 查個股新聞：輸入「新聞 代號」\n"
            "   (例：新聞 2330 或 新聞 TSLA)"
        )
        messages.append(TextMessage(text=reply_text))

    elif text in ["匯率", "USD", "美金", "美元"]:
        messages.append(TextMessage(text=get_usd_twd()))

    elif text.startswith("新聞 "):
        target = text.replace("新聞 ", "").strip()
        messages.append(TextMessage(text=get_stock_news(target)))

    else:
        detail_text, resolved_symbol = get_stock_detail(text)
        if detail_text and resolved_symbol:
            messages.append(TextMessage(text=detail_text))
            # 組合 HTTPS K線圖網址，加上時間戳記避免 LINE 快取舊圖
            base_url = request.host_url.replace("http://", "https://").rstrip("/")
            chart_url = f"{base_url}/chart/{resolved_symbol}.png?t={int(time.time())}"
            messages.append(
                ImageMessage(
                    original_content_url=chart_url,
                    preview_image_url=chart_url
                )
            )
        else:
            messages.append(TextMessage(text=f"找不到「{text}」的資料，請確認代號是否正確（輸入「說明」查看指令）。"))

    with ApiClient(configuration) as api_client:
        MessagingApi(api_client).reply_message(
            ReplyMessageRequest(
                reply_token=event.reply_token,
                messages=messages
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
