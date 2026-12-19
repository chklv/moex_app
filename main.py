import os
import json
import time
import requests
from datetime import datetime
from bs4 import BeautifulSoup
from fastapi import FastAPI, Body
from fastapi.responses import FileResponse, JSONResponse
from apscheduler.schedulers.background import BackgroundScheduler
from contextlib import asynccontextmanager

BASE_URL = "https://smart-lab.ru"
FULL_URL = BASE_URL + "/q/shares/"
DATA_FILE = "user_data.json"
HISTORY_FILE = "portfolio_history.json"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
}

quotes_cache = {
    "updated_at": "Ожидание первого обновления...",
    "data": []
}

def load_json(path: str, default):
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            print(f"Ошибка чтения {path}: {e}")
    return default

def save_json(path: str, data):
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"Ошибка записи {path}: {e}")

def parse_price(val: str) -> float:
    if not val:
        return 0.0
    cleaned = val.replace(" ", "").replace("\xa0", "").replace(",", ".")
    try:
        return float(cleaned)
    except ValueError:
        return 0.0

def record_portfolio_snapshot(quotes_list: list):
    user_data = load_json(DATA_FILE, {"favorites": [], "portfolio": {}})
    portfolio = user_data.get("portfolio", {})
    if not portfolio:
        return

    prices = {q["ticker"]: parse_price(q["price"]) for q in quotes_list}
    total_val = 0.0
    total_inv = 0.0
    has_positions = False

    for ticker, pos in portfolio.items():
        qty = float(pos.get("qty", 0))
        avg = float(pos.get("avg", 0))
        cur_price = prices.get(ticker, 0.0)
        if qty > 0 and cur_price > 0:
            has_positions = True
            total_val += qty * cur_price
            if avg > 0:
                total_inv += qty * avg

    if not has_positions:
        return

    today_str = datetime.now().strftime("%Y-%m-%d")
    history = load_json(HISTORY_FILE, [])
    
    snapshot = {
        "date": today_str,
        "value": round(total_val, 2),
        "invested": round(total_inv, 2),
        "pnl": round(total_val - total_inv, 2) if total_inv > 0 else 0.0
    }

    if history and history[-1]["date"] == today_str:
        history[-1] = snapshot
    else:
        history.append(snapshot)

    save_json(HISTORY_FILE, history)

def update_quotes_job():
    try:
        response = requests.get(FULL_URL, headers=HEADERS, timeout=10)
        response.raise_for_status()
        response.encoding = 'utf-8'
        soup = BeautifulSoup(response.text, "html.parser")
        
        table = soup.find("table", class_="simple-little-table")
        if not table:
            tables = soup.find_all("table")
            if tables:
                table = max(tables, key=lambda t: len(t.find_all("tr")))
        
        if not table:
            return

        parsed_data = []
        for row in table.find_all("tr")[1:]:
            raw_cols = [col.get_text(strip=True) for col in row.find_all(["td", "th"])]
            cols = [c for c in raw_cols if c != ""]
            
            if len(cols) >= 10 and cols[0].isdigit():
                parsed_data.append({
                    "name": cols[1],
                    "ticker": cols[2],
                    "price": cols[3],
                    "change_day": cols[4],
                    "volume": cols[5],
                    "time": cols[6],
                    "change_week": cols[7],
                    "change_month": cols[8],
                    "cap_rub": cols[11] if len(cols) > 11 else ""
                })
        
        if parsed_data:
            quotes_cache["data"] = parsed_data
            quotes_cache["updated_at"] = time.strftime("%H:%M:%S")
            record_portfolio_snapshot(parsed_data)
            print(f"[{quotes_cache['updated_at']}] Обновлено {len(parsed_data)} котировок")
            
    except Exception as e:
        print(f"Ошибка при парсинге: {e}")

@asynccontextmanager
async def lifespan(app: FastAPI):
    update_quotes_job()
    scheduler = BackgroundScheduler()
    scheduler.add_job(update_quotes_job, 'interval', seconds=30)
    scheduler.start()
    yield
    scheduler.shutdown()

app = FastAPI(title="MOEX Quotes Service", lifespan=lifespan)

@app.get("/")
async def read_root():
    return FileResponse("index.html")

@app.get("/api/quotes")
async def get_quotes():
    return JSONResponse(content=quotes_cache)

@app.get("/api/user-data")
async def api_get_user_data():
    return JSONResponse(content=load_json(DATA_FILE, {"favorites": [], "portfolio": {}}))

@app.post("/api/user-data")
async def api_save_user_data(payload: dict = Body(...)):
    save_json(DATA_FILE, payload)
    if quotes_cache["data"]:
        record_portfolio_snapshot(quotes_cache["data"])
    return JSONResponse(content={"status": "ok"})

@app.get("/api/history")
async def api_get_history():
    return JSONResponse(content=load_json(HISTORY_FILE, []))