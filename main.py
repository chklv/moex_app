from datetime import timedelta
import re
import urllib3
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
import os
import json
import time
import requests
import uvicorn
from datetime import datetime
from zoneinfo import ZoneInfo
from bs4 import BeautifulSoup
from fastapi import FastAPI, Body
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from apscheduler.schedulers.background import BackgroundScheduler
from contextlib import asynccontextmanager
from concurrent.futures import ThreadPoolExecutor
import warnings
from bs4 import XMLParsedAsHTMLWarning

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)


BASE_URL = "https://smart-lab.ru"
SHARES_URL = BASE_URL + "/q/shares/"
DIVS_URL = BASE_URL + "/dividends/"
OFZ_URL = BASE_URL + "/q/ofz/"
CORP_URL = BASE_URL + "/q/bonds/"
ETF_URL = BASE_URL + "/q/etf/"  

DATA_FILE = "user_data.json"
HISTORY_FILE = "portfolio_history.json"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache"
}

quotes_cache = {"updated_at": "Ожидание...", "data": []}
divs_cache = {"updated_at": "Ожидание...", "data": []}
bonds_cache = {"updated_at": "Ожидание...", "ofz": [], "corp": []}
etf_cache = {"updated_at": "Ожидание...", "data": []} 
NEWS_FEEDS = [
    ("Мосбиржа", "https://moex.com" + "/export/news.aspx?cat=100"),
    ("Ведомости · Финансы", "https://vedomosti.ru" + "/rss/rubric/finance"),
    ("Ведомости · Экономика", "https://vedomosti.ru" + "/rss/rubric/economics"),
    ("Smart-Lab", "https://smart-lab.ru" + "/news/rss/"),
    ("Мировые рынки · Ъ", "https://kommersant.ru" + "/RSS/section-world.xml"),
    ("Мировые рынки · ТАСС", "https://tass.ru" + "/rss/v2.xml?sections=Ekonomika"),
]

news_cache = {"updated_at": "Ожидание...", "data": []}

macro_cache = {
    "updated_at": "Ожидание...",
    "imoex": {"val": "—", "chg": ""},
    "usdrub": {"val": "—", "chg": ""},
    "brent": {"val": "—", "chg": ""},
    "gold": {"val": "—", "chg": ""}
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

YEARLY_FILE = "yearly_cache.json"
yearly_cache = load_json(YEARLY_FILE, {"data": [], "updated_at": 0})

def parse_price(val: str) -> float:
    if not val:
        return 0.0
    cleaned = val.replace(" ", "").replace("\xa0", "").replace(",", ".")
    try:
        return float(cleaned)
    except ValueError:
        return 0.0


def fetch_soup(url: str):
    response = requests.get(url, headers=HEADERS, timeout=12)
    response.raise_for_status()
    response.encoding = "utf-8"
    return BeautifulSoup(response.text, "html.parser")


def record_portfolio_snapshot(quotes_list: list):
    user_data = load_json(DATA_FILE, {"favorites": [], "portfolio": {}})
    portfolio = user_data.get("portfolio", {})
    if not portfolio:
        return

    # Собираем цены акций, а затем добавляем цены фондов (БПИФ/ETF)
    prices = {q["ticker"]: parse_price(q["price"]) for q in quotes_list}
    for e in etf_cache.get("data", []):
        if e["ticker"] not in prices:
            prices[e["ticker"]] = parse_price(e["price"])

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

def fetch_moex_prices() -> dict:
    """Получает точный денежный оборот торгов (VALTODAY) и котировки с Мосбиржи (TQBR)."""
    base = "https://moex.com"
    path = "/iss/engines/stock/markets/shares/boards/TQBR/securities.json"
    query = (
        "?iss.meta=off&iss.only=marketdata,securities"
        "&securities.columns=SECID,PREVPRICE"
        "&marketdata.columns=SECID,LAST,LCURRENTPRICE,LASTTOPREVPRICE,VALTODAY,SYSTIME"
    )
    url = base + path + query
    try:
        resp = requests.get(url, headers=HEADERS, timeout=10, verify=False)
        resp.raise_for_status()
        js = resp.json()

        prev_map = {
            r[0]: r[1]
            for r in js.get("securities", {}).get("data", [])
            if r[1] is not None
        }
        moex_map = {}

        for r in js.get("marketdata", {}).get("data", []):
            secid, last, lcurrent, chg, val_today, systime = r
            price = last if last is not None else (lcurrent if lcurrent is not None else prev_map.get(secid))
            if price is not None:
                sign = "+" if (chg is not None and float(chg) > 0) else ""
                chg_str = f"{sign}{float(chg):.2f}%" if chg is not None else "0.00%"

                val_rub = float(val_today) if val_today is not None else 0.0
                vol_mln = f"{round(val_rub / 1_000_000):,}".replace(",", " ") if val_rub > 0 else "0"
                time_str = systime.split(" ")[1] if (systime and " " in systime) else ""

                moex_map[secid] = {
                    "price": str(price),
                    "prev_price": float(prev_map[secid]) if prev_map.get(secid) is not None else 0.0,  # <-- ВСТАВИТЬ СЮДА
                    "change_day": chg_str,
                    "volume": vol_mln,
                    "volume_rub": val_rub,
                    "time": time_str
                }
                
        return moex_map
    except Exception as e:
        print(f"Ошибка получения котировок MOEX: {e}")
        return {}

def parse_smartlab_volume_rub(vol_str: str) -> float:
    """Резервный парсер объёма со Smart-Lab (таблица показывает объём в млн руб)."""
    if not vol_str:
        return 0.0
    s = vol_str.lower().replace("\xa0", "").replace(" ", "").replace(",", ".")
    mult = 1_000_000.0
    if "млрд" in s:
        mult = 1_000_000_000.0
        s = s.replace("млрд", "")
    elif "млн" in s:
        mult = 1_000_000.0
        s = s.replace("млн", "")
    elif "тыс" in s:
        mult = 1_000.0
        s = s.replace("тыс", "")
    try:
        return float(s) * mult
    except ValueError:
        return 0.0

def update_quotes_job():
    try:
        msk_now = datetime.now(ZoneInfo("Europe/Moscow"))
        is_weekend = msk_now.weekday() in (5, 6)

        # Всегда забираем реальный оборот в рублях (VALTODAY) с Московской биржи
        moex_data = fetch_moex_prices()

        soup = fetch_soup(f"{SHARES_URL}?_={int(time.time())}")
        table = soup.find("table", class_="simple-little-table")
        if not table:
            tables = soup.find_all("table")
            if tables:
                table = max(tables, key=lambda t: len(t.find_all("tr")))
        if not table:
            return

        header_row = table.find("tr")
        headers = [th.get_text(" ", strip=True).lower() for th in header_row.find_all(["th", "td"])]

        def find_col(keywords, default_idx):
            for idx, h in enumerate(headers):
                if any(k in h for k in keywords):
                    return idx
            return default_idx

        idx_num = 0
        idx_name = find_col(["название"], 1)
        idx_ticker = find_col(["тикер"], 2)
        idx_price = find_col(["цена"], 3)
        idx_chg_day = find_col(["изм, %", "изм,%"], 4)
        idx_vol = find_col(["объем", "объём"], 5)
        idx_time = find_col(["время"], 6)
        idx_chg_week = find_col(["1 нед"], 7)
        idx_chg_month = find_col(["1 м"], 8)
        idx_cap = find_col(["капит-я млрд руб", "капит"], 11)

        parsed_data = []
        for row in table.find_all("tr")[1:]:
            cols = [col.get_text(" ", strip=True) for col in row.find_all(["td", "th"])]
            if len(cols) <= idx_price or not cols[idx_num].isdigit():
                continue

            def get_val(idx):
                return cols[idx] if 0 <= idx < len(cols) else ""

            ticker = get_val(idx_ticker)
            if not ticker:
                continue

            raw_price = get_val(idx_price)
            if "%" in raw_price or raw_price in ("", "—", "-"):
                price_clean = "0"
                chg_day = raw_price if "%" in raw_price else get_val(idx_chg_day)
            else:
                price_clean = raw_price
                chg_day = get_val(idx_chg_day)

            volume = get_val(idx_vol)
            volume_rub = parse_smartlab_volume_rub(volume)
            trade_time = get_val(idx_time)

            # Перезаписываем объём официальным оборотом Мосбиржи (с учётом лотов SBER и SBERP)
            if ticker in moex_data:
                if moex_data[ticker]["volume_rub"] > 0:
                    volume = moex_data[ticker]["volume"]
                    volume_rub = moex_data[ticker]["volume_rub"]
                if is_weekend:
                    price_clean = moex_data[ticker]["price"]
                    chg_day = moex_data[ticker]["change_day"]
                    if moex_data[ticker]["time"]:
                        trade_time = moex_data[ticker]["time"]

            parsed_data.append({
                "name": get_val(idx_name),
                "ticker": ticker,
                "price": price_clean,
                "prev_price": moex_data[ticker]["prev_price"] if ticker in moex_data else 0.0,
                "change_day": chg_day,
                "volume": volume,
                "volume_rub": volume_rub,
                "time": trade_time,
                "change_week": get_val(idx_chg_week),
                "change_month": get_val(idx_chg_month),
                "cap_rub": get_val(idx_cap)
            })

        if parsed_data:
            source_label = "MOEX (выходной)" if is_weekend else "MOEX + Smart-Lab (будни)"
            quotes_cache["data"] = parsed_data
            quotes_cache["updated_at"] = f"{time.strftime('%H:%M:%S')} · {source_label}"
            record_portfolio_snapshot(parsed_data)
            print(f"[{quotes_cache['updated_at']}] Акции: {len(parsed_data)}")
    except Exception as e:
        print(f"Ошибка парсинга акций: {e}")

def update_dividends_job():
    try:
        soup = fetch_soup(DIVS_URL)
        tables = soup.find_all("table")
        parsed_divs = []
        seen = set()

        for table in tables:
            headers = [th.get_text(" ", strip=True).lower() for th in table.find_all("th")]
            if not any("дивиденд" in h for h in headers):
                continue

            for row in table.find_all("tr")[1:]:
                cols = [td.get_text(" ", strip=True) for td in row.find_all("td")]
                if len(cols) < 8:
                    continue
                name = cols[0]
                ticker = cols[1]
                period = cols[2]
                div_rub = cols[3]
                div_yield = cols[4]
                buy_before = cols[6]
                reg_date = cols[7]
                pay_date = cols[8] if len(cols) > 8 else ""
                price = cols[9] if len(cols) > 9 else ""

                if not ticker or not div_rub:
                    continue
                key = f"{ticker}_{period}_{buy_before}"
                if key in seen:
                    continue
                seen.add(key)

                parsed_divs.append({
                    "name": name,
                    "ticker": ticker,
                    "period": period,
                    "div_rub": div_rub,
                    "div_yield": div_yield,
                    "buy_before": buy_before,
                    "reg_date": reg_date,
                    "pay_date": pay_date,
                    "price": price
                })

        if parsed_divs:
            divs_cache["data"] = parsed_divs
            divs_cache["updated_at"] = time.strftime("%H:%M:%S")
            print(f"[{divs_cache['updated_at']}] Дивиденды: {len(parsed_divs)}")
    except Exception as e:
        print(f"Ошибка парсинга дивидендов: {e}")


def parse_bonds_page(url: str):
    soup = fetch_soup(url)
    table = soup.find("table", class_="simple-little-table")
    if not table:
        tables = soup.find_all("table")
        if tables:
            table = max(tables, key=lambda t: len(t.find_all("tr")))
    if not table:
        return []

    header_row = table.find("tr")
    headers = [th.get_text(" ", strip=True).lower() for th in header_row.find_all(["th", "td"])]

    def find_col(keywords, default_idx=-1):
        for idx, h in enumerate(headers):
            if any(k in h for k in keywords):
                return idx
        return default_idx

    idx_name = find_col(["имя", "название"], 1)
    idx_mat = find_col(["погаш"], 2)
    idx_dur = find_col(["дюр"], 3)
    idx_ytm = find_col(["доходн"], 4)
    idx_coup_rate = find_col(["ставка"], 6)
    idx_rating = find_col(["рейт"], -1)
    idx_vol = find_col(["объем", "объём"], -1)
    idx_coup_rub = find_col(["купон, руб", "купон"], -1)
    idx_freq = find_col(["частота"], -1)
    idx_nkd = find_col(["нкд"], -1)
    idx_price = find_col(["цена"], -1)
    idx_coup_date = find_col(["дата купона"], -1)

    result = []
    for row in table.find_all("tr")[1:]:
        cols = [td.get_text(" ", strip=True) for td in row.find_all(["td", "th"])]
        if len(cols) < 6 or not cols[0].isdigit():
            continue

        def get_val(idx):
            return cols[idx] if 0 <= idx < len(cols) else ""

        result.append({
            "name": get_val(idx_name),
            "maturity": get_val(idx_mat),
            "duration": get_val(idx_dur),
            "ytm": get_val(idx_ytm),
            "coupon_rate": get_val(idx_coup_rate),
            "rating": get_val(idx_rating) if idx_rating != -1 else "ОФЗ",
            "coupon_rub": get_val(idx_coup_rub),
            "freq": get_val(idx_freq),
            "nkd": get_val(idx_nkd),
            "price": get_val(idx_price),
            "coupon_date": get_val(idx_coup_date),
            "volume": get_val(idx_vol)
        })
    return result
def update_bonds_job():
    try:
        ofz = parse_bonds_page(OFZ_URL)
        corp = parse_bonds_page(CORP_URL)
        if ofz:
            bonds_cache["ofz"] = ofz
        if corp:
            bonds_cache["corp"] = corp
        if ofz or corp:
            bonds_cache["updated_at"] = time.strftime("%H:%M:%S")
            print(f"[{bonds_cache['updated_at']}] ОФЗ: {len(ofz)}, Корп: {len(corp)}")
    except Exception as e:
        print(f"Ошибка парсинга облигаций: {e}")

def fetch_moex_etf_prices() -> dict:
    """Получает оборот (VALTODAY) и котировки фондов БПИФ/ETF с Мосбиржи (TQTF)."""
    base = "https://moex.com"
    path = "/iss/engines/stock/markets/shares/boards/TQTF/securities.json"
    query = (
        "?iss.meta=off&iss.only=marketdata,securities"
        "&securities.columns=SECID,PREVPRICE"
        "&marketdata.columns=SECID,LAST,LCURRENTPRICE,LASTTOPREVPRICE,VALTODAY,SYSTIME"
    )
    try:
        resp = requests.get(base + path + query, headers=HEADERS, timeout=10, verify=False)
        resp.raise_for_status()
        js = resp.json()

        prev_map = {r[0]: r[1] for r in js.get("securities", {}).get("data", []) if r[1] is not None}
        moex_map = {}

        for r in js.get("marketdata", {}).get("data", []):
            secid, last, lcurrent, chg, val_today, systime = r
            price = last if last is not None else (lcurrent if lcurrent is not None else prev_map.get(secid))
            if price is not None:
                sign = "+" if (chg is not None and float(chg) > 0) else ""
                chg_str = f"{sign}{float(chg):.2f}%" if chg is not None else "0.00%"
                val_rub = float(val_today) if val_today is not None else 0.0
                vol_mln = f"{round(val_rub / 1_000_000):,}".replace(",", " ") if val_rub > 0 else "0"
                time_str = systime.split(" ")[1] if (systime and " " in systime) else ""

                moex_map[secid] = {
                    "price": str(price),
                    "prev_price": float(prev_map[secid]) if prev_map.get(secid) is not None else 0.0,
                    "change_day": chg_str,
                    "volume": vol_mln,
                    "volume_rub": val_rub,
                    "time": time_str
                }
        return moex_map
    except Exception as e:
        print(f"Ошибка получения котировок ETF MOEX: {e}")
        return {}


def update_etf_job():
    try:
        msk_now = datetime.now(ZoneInfo("Europe/Moscow"))
        is_weekend = msk_now.weekday() in (5, 6)
        moex_etf = fetch_moex_etf_prices()

        soup = fetch_soup(f"{ETF_URL}?_={int(time.time())}")
        table = soup.find("table", class_="simple-little-table")
        if not table:
            tables = soup.find_all("table")
            if tables:
                table = max(tables, key=lambda t: len(t.find_all("tr")))
        if not table:
            return

        header_row = table.find("tr")
        headers = [th.get_text(" ", strip=True).lower() for th in header_row.find_all(["th", "td"])]

        def find_col(keywords, default_idx):
            for idx, h in enumerate(headers):
                if any(k in h for k in keywords):
                    return idx
            return default_idx

        idx_name = find_col(["имя", "название"], 1)
        idx_ticker = find_col(["тикер"], 2)
        idx_curr = find_col(["валюта"], 3)
        idx_price = find_col(["цена"], 4)
        idx_chg = find_col(["изм, %", "изм,%"], 5)
        idx_time = find_col(["время"], 6)
        idx_vol = find_col(["объем, млн", "объём, млн", "объем"], 7)

        parsed_etf = []
        for row in table.find_all("tr")[1:]:
            cols = [col.get_text(" ", strip=True) for col in row.find_all(["td", "th"])]
            if len(cols) <= idx_price or not cols[0].isdigit():
                continue

            def get_val(idx):
                return cols[idx] if 0 <= idx < len(cols) else ""

            ticker = get_val(idx_ticker)
            if not ticker:
                continue

            price_clean = get_val(idx_price)
            chg_day = get_val(idx_chg)
            if chg_day and not chg_day.endswith("%") and chg_day not in ("—", "-"):
                chg_day += "%"

            volume = get_val(idx_vol)
            volume_rub = parse_smartlab_volume_rub(volume)
            trade_time = get_val(idx_time)

            if ticker in moex_etf:
                if moex_etf[ticker]["volume_rub"] > 0:
                    volume = moex_etf[ticker]["volume"]
                    volume_rub = moex_etf[ticker]["volume_rub"]
                if is_weekend:
                    price_clean = moex_etf[ticker]["price"]
                    chg_day = moex_etf[ticker]["change_day"]
                    if moex_etf[ticker]["time"]:
                        trade_time = moex_etf[ticker]["time"]

            parsed_etf.append({
                "name": get_val(idx_name),
                "ticker": ticker,
                "currency": get_val(idx_curr) or "SUR",
                "price": price_clean,
                "prev_price": moex_etf[ticker]["prev_price"] if ticker in moex_etf else 0.0,
                "change_day": chg_day,
                "volume": volume,
                "volume_rub": volume_rub,
                "time": trade_time
            })

        if parsed_etf:
            etf_cache["data"] = parsed_etf
            etf_cache["updated_at"] = time.strftime("%H:%M:%S")
            print(f"[{etf_cache['updated_at']}] ETF/БПИФ: {len(parsed_etf)}")
    except Exception as e:
        print(f"Ошибка парсинга ETF: {e}")     

def update_news_job():
    items = []
    seen_titles = set()
    for source_name, url in NEWS_FEEDS:
        try:
            resp = requests.get(url, headers=HEADERS, timeout=12, verify=False)
            resp.raise_for_status()
            soup = BeautifulSoup(resp.content, "html.parser")
            found = soup.find_all("item")
            print(f"RSS {source_name}: найдено {len(found)} элементов")

            for item in found[:8]:
                title_el = item.find("title")
                if not title_el:
                    continue
                title = title_el.get_text(strip=True)
                if not title or title in seen_titles:
                    continue
                seen_titles.add(title)

                link = "#"
                link_el = item.find("link")
                if link_el:
                    txt = link_el.get_text(strip=True)
                    if txt.startswith("http"):
                        link = txt
                    elif link_el.next_sibling and str(link_el.next_sibling).strip().startswith("http"):
                        link = str(link_el.next_sibling).strip()

                ts = 0
                time_str = ""
                pub_el = item.find("pubdate")
                if pub_el and pub_el.get_text(strip=True):
                    try:
                        dt = parsedate_to_datetime(pub_el.get_text(strip=True))
                        ts = dt.timestamp()
                        time_str = dt.strftime("%H:%M")
                    except Exception:
                        pass

                items.append({
                    "source": source_name,
                    "title": title,
                    "link": link,
                    "time": time_str,
                    "ts": ts
                })
        except Exception as e:
            print(f"Ошибка RSS ({source_name}): {e}")

    if items:
        items.sort(key=lambda x: x["ts"], reverse=True)
        news_cache["data"] = items[:30]
        news_cache["updated_at"] = time.strftime("%H:%M:%S")
        print(f"[{news_cache['updated_at']}] Итого новостей в кэше: {len(news_cache['data'])}")

def update_macro_job():
    # 1. Индекс Мосбиржи (IMOEX) из MOEX ISS API
    try:
        r_idx = requests.get(
            "https://moex.com" + "/iss/engines/stock/markets/index/securities/IMOEX.json?iss.meta=off",
            headers=HEADERS,
            timeout=10,
            verify=False
        )
        r_idx.raise_for_status()
        md = r_idx.json().get("marketdata", {})
        cols = md.get("columns", [])
        data = md.get("data", [])
        if data and "CURRENTVALUE" in cols:
            row = data[0]
            val = row[cols.index("CURRENTVALUE")]
            chg = row[cols.index("LASTCHANGEPRC")] if "LASTCHANGEPRC" in cols else 0
            if val:
                sign = "+" if (chg and float(chg) > 0) else ""
                macro_cache["imoex"] = {
                    "val": f"{float(val):,.2f}".replace(",", " "),
                    "chg": f"{sign}{float(chg):.2f}%" if chg is not None else ""
                }
    except Exception as e:
        print(f"Ошибка IMOEX: {e}")

    # 2. Курс USD/RUB (ЦБ РФ)
    try:
        r_usd = requests.get("https://cbr-xml-daily.ru" + "/daily_json.js", headers=HEADERS, timeout=10)
        r_usd.raise_for_status()
        usd = r_usd.json().get("Valute", {}).get("USD", {})
        cur = usd.get("Value")
        prev = usd.get("Previous")
        if cur:
            chg_str = ""
            if prev and float(prev) > 0:
                pct = ((float(cur) - float(prev)) / float(prev)) * 100
                sign = "+" if pct > 0 else ""
                chg_str = f"{sign}{pct:.2f}%"
            macro_cache["usdrub"] = {
                "val": f"{float(cur):.2f} ₽",
                "chg": chg_str
            }
    except Exception as e:
        print(f"Ошибка USD/RUB: {e}")

     # 3. Нефть Brent и Золото (срочный рынок MOEX FORTS)
    try:
        r_fut = requests.get(
            "https://moex.com" + "/iss/engines/futures/markets/forts/securities.json?iss.meta=off&iss.only=marketdata,securities",
            headers=HEADERS,
            timeout=10,
            verify=False
        )
        r_fut.raise_for_status()
        js = r_fut.json()
        sec_cols = js["securities"]["columns"]
        sec_data = js["securities"]["data"]
        md_cols = js["marketdata"]["columns"]
        md_data = js["marketdata"]["data"]

        md_map = {}
        i_sec_md = md_cols.index("SECID")
        i_last = md_cols.index("LAST")
        i_chg = md_cols.index("LASTTOPREVPRICE")
        for r in md_data:
            if r[i_last] is not None:
                md_map[r[i_sec_md]] = (r[i_last], r[i_chg])

        i_sec = sec_cols.index("SECID")
        i_asset = sec_cols.index("ASSETCODE")
        i_exp = sec_cols.index("LASTTRADEDATE")

        def get_nearest_future(asset_code: str):
            contracts = [
                r for r in sec_data
                if r[i_asset] == asset_code and r[i_sec] in md_map
            ]
            contracts.sort(key=lambda r: r[i_exp] or "9999-99-99")
            if not contracts:
                return None
            price_val, chg_val = md_map[contracts[0][i_sec]]
            sign = "+" if (chg_val and float(chg_val) > 0) else ""
            return {
                "val": f"${float(price_val):,.2f}".replace(",", " "),
                "chg": f"{sign}{float(chg_val):.2f}%" if chg_val is not None else ""
            }

        brent_data = get_nearest_future("BR")
        if brent_data:
            macro_cache["brent"] = brent_data

        gold_data = get_nearest_future("GOLD")
        if gold_data:
            macro_cache["gold"] = gold_data

    except Exception as e:
        print(f"Ошибка FORTS (Brent/Gold): {e}")

    macro_cache["updated_at"] = time.strftime("%H:%M:%S")

def update_yearly_job():
    source_quotes = quotes_cache.get("data", [])
    if not source_quotes:
        return

    date_from = (datetime.now(ZoneInfo("Europe/Moscow")) - timedelta(days=365)).strftime("%Y-%m-%d")
    session = requests.Session()
    session.headers.update(HEADERS)
    host = ".".join(["iss", "moex", "com"])

    def fetch_one(item: dict):
        ticker = item.get("ticker")
        if not ticker:
            return None
        try:
            ows = []
            for start_idx in (0, 100, 200):
                url = (
                    f"https://{host}/iss/history/engines/stock/markets/shares/boards/TQBR/securities/{ticker}.json"
                    f"?from={date_from}&start={start_idx}&iss.meta=off&iss.only=history&history.columns=LOW,HIGH,VOLUME"
                )
                resp = session.get(url, timeout=10, verify=False)
                if resp.status_code != 200:
                    break
                chunk = resp.json().get("history", {}).get("data", [])
                if not chunk:
                    break
                rows.extend(chunk)
                if len(chunk) < 100:
                    break

            rows = resp.json().get("history", {}).get("data", [])
            valid_rows = [r for r in rows if len(r) >= 3 and r[2] is not None and float(r[2]) > 0]
            if not valid_rows:
                valid_rows = rows

            lows = [float(r[0]) for r in valid_rows if r[0] is not None and float(r[0]) > 0]
            highs = [float(r[1]) for r in valid_rows if r[1] is not None and float(r[1]) > 0]

            cur_price = parse_price(str(item.get("price", "0")))
            if cur_price > 0:
                lows.append(cur_price)
                highs.append(cur_price)

            if not lows or not highs:
                return None

            min_y = min(lows)
            max_y = max(highs)
            rng = max_y - min_y
            pos_pct = ((cur_price - min_y) / rng * 100) if (rng > 0 and cur_price > 0) else 0.0
            from_min_pct = ((cur_price - min_y) / min_y * 100) if (min_y > 0 and cur_price > 0) else 0.0
            to_max_pct = ((cur_price - max_y) / max_y * 100) if (max_y > 0 and cur_price > 0) else 0.0

            return {
                "name": item.get("name", ticker),
                "ticker": ticker,
                "price": cur_price,
                "min_year": round(min_y, 4),
                "max_year": round(max_y, 4),
                "pos_pct": round(pos_pct, 1),
                "from_min_pct": round(from_min_pct, 2),
                "to_max_pct": round(to_max_pct, 2),
                "volume_rub": item.get("volume_rub", 0)
            }
        except Exception:
            return None

    with ThreadPoolExecutor(max_workers=20) as pool:
        results = list(pool.map(fetch_one, source_quotes))

    clean = [r for r in results if r is not None]
    if clean:
        yearly_cache["data"] = clean
        yearly_cache["updated_at"] = time.time()
        save_json(YEARLY_FILE, yearly_cache)
        print(f"[{time.strftime('%H:%M:%S')}] Годовой диапазон обновлён и сохранён: {len(clean)} бумаг")


def serve_static_if_exists(filename: str, media_type: str = None):
    if os.path.exists(filename):
        return FileResponse(filename, media_type=media_type)
    return JSONResponse(status_code=404, content={"detail": f"File {filename} not found"})


scheduler = BackgroundScheduler()

@asynccontextmanager
async def lifespan(app: FastAPI):
    now = datetime.now()
    scheduler.add_job(update_quotes_job, "interval", seconds=30, next_run_time=now)
    scheduler.add_job(update_etf_job, "interval", seconds=30, next_run_time=now)
    scheduler.add_job(update_macro_job, "interval", minutes=1, next_run_time=now)
    scheduler.add_job(update_dividends_job, "interval", minutes=30, next_run_time=now)
    scheduler.add_job(update_bonds_job, "interval", minutes=15, next_run_time=now)
    scheduler.add_job(update_news_job, "interval", minutes=10, next_run_time=now)
    scheduler.add_job(update_yearly_job, "interval", hours=4, next_run_time=now + timedelta(seconds=5))
    scheduler.start()
    yield
    scheduler.shutdown()

app = FastAPI(lifespan=lifespan)

LOGO_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logo")
if os.path.isdir(LOGO_DIR):
    app.mount("/logo", StaticFiles(directory=LOGO_DIR), name="logo")

@app.get("/")
async def read_root():
    return FileResponse("index.html")


@app.get("/manifest.json")
async def get_manifest():
    return serve_static_if_exists("manifest.json", media_type="application/manifest+json")


@app.get("/sw.js")
async def get_sw():
    return serve_static_if_exists("sw.js", media_type="application/javascript")

@app.get("/icon-192.png")
async def get_icon_192():
    return serve_static_if_exists("icon-192.png", media_type="image/png")


@app.get("/icon-512.png")
async def get_icon_512():
    return serve_static_if_exists("icon-512.png", media_type="image/png")


@app.get("/api/quotes")
def get_quotes():
    existing_logos = {os.path.splitext(f)[0].upper() for f in os.listdir("logo")} if os.path.isdir("logo") else set()
    data = [{**q, "has_logo": q["ticker"].upper() in existing_logos} for q in quotes_cache["data"]]
    return {"updated_at": quotes_cache["updated_at"], "market_status": quotes_cache.get("market_status", ""), "data": data}


@app.get("/api/dividends")
async def get_dividends():
    return JSONResponse(content=divs_cache)

@app.get("/api/sectors")
async def get_sectors():
    return JSONResponse(content=load_json("sectors.json", {}))


@app.get("/api/bonds")
async def get_bonds():
    return JSONResponse(content=bonds_cache)

@app.get("/api/etf")
async def get_etf():
    return JSONResponse(content=etf_cache)

@app.get("/api/news")
async def get_news():
    return JSONResponse(content=news_cache)

@app.get("/api/macro")
async def get_macro():
    return JSONResponse(content=macro_cache)

@app.get("/api/user-data")
async def api_get_user_data():
    return JSONResponse(content=load_json(DATA_FILE, {"favorites": [], "portfolio": {}}))


@app.post("/api/user-data")
async def api_save_user_data(payload: dict = Body(...)):
    save_json(DATA_FILE, payload)
    if quotes_cache["data"]:
        record_portfolio_snapshot(quotes_cache["data"])
    return JSONResponse(content={"status": "ok"})

@app.get("/api/yearly-range")
def get_yearly_range():
    now_ts = time.time()
    if not yearly_cache.get("data"):
        update_yearly_job()
    elif now_ts - yearly_cache.get("updated_at", 0) > 14400:
        scheduler.add_job(update_yearly_job, next_run_time=datetime.now())

    cur_prices = {q["ticker"]: parse_price(str(q["price"])) for q in quotes_cache.get("data", [])}
    updated_list = []
    for row in yearly_cache.get("data", []):
        item = dict(row)
        cp = cur_prices.get(item["ticker"], item["price"])
        if cp > 0:
            item["price"] = cp
            item["min_year"] = min(item["min_year"], cp)
            item["max_year"] = max(item["max_year"], cp)
            rng = item["max_year"] - item["min_year"]
            item["pos_pct"] = round(((cp - item["min_year"]) / rng * 100), 1) if rng > 0 else 0.0
            item["from_min_pct"] = round(((cp - item["min_year"]) / item["min_year"] * 100), 2) if item["min_year"] > 0 else 0.0
            item["to_max_pct"] = round(((cp - item["max_year"]) / item["max_year"] * 100), 2) if item["max_year"] > 0 else 0.0
        updated_list.append(item)
    return {"data": updated_list}

    source_quotes = quotes_cache.get("data", [])
    if not source_quotes:
        return {"data": []}

    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(fetch_ticker_yearly_moex, source_quotes))

    clean = [r for r in results if r is not None]
    if clean:
        yearly_cache["data"] = clean
        yearly_cache["updated_at"] = now_ts
    return {"data": clean}

ticker_chart_cache = {}

@app.get("/api/chart/{ticker}")
def get_ticker_chart(ticker: str, days: int = 365):
    t_up = ticker.strip().upper()
    days = max(7, min(days, 1825))
    cache_key = f"{t_up}_{days}"
    now_ts = time.time()

    if cache_key in ticker_chart_cache and (now_ts - ticker_chart_cache[cache_key]["ts"] < 900):
        return JSONResponse(content=ticker_chart_cache[cache_key]["payload"])

    date_from = (datetime.now(ZoneInfo("Europe/Moscow")) - timedelta(days=days)).strftime("%Y-%m-%d")
    host = ".".join(["iss", "moex", "com"])
    points = []

    for board in ("TQBR", "TQTF"):
        start_idx = 0
        while start_idx < 1000:
            url = (
                f"https://{host}/iss/history/engines/stock/markets/shares/boards/{board}/securities/{t_up}.json"
                f"?from={date_from}&start={start_idx}&iss.meta=off&iss.only=history&history.columns=TRADEDATE,CLOSE,VOLUME"
            )
            try:
                resp = requests.get(url, headers=HEADERS, timeout=10, verify=False)
                if resp.status_code != 200:
                    break
                rows = resp.json().get("history", {}).get("data", [])
                if not rows:
                    break
                for r in rows:
                    if len(r) >= 2 and r[1] is not None and float(r[1]) > 0:
                        points.append({"date": r[0], "close": float(r[1])})
                if len(rows) < 100:
                    break
                start_idx += 100
            except Exception as e:
                print(f"Chart error {t_up} ({board}): {e}")
                break
        if points:
            break

    cur_item = next((q for q in quotes_cache.get("data", []) if q["ticker"] == t_up), None)
    if not cur_item:
        cur_item = next((e for e in etf_cache.get("data", []) if e["ticker"] == t_up), None)

    if cur_item:
        cur_p = parse_price(str(cur_item.get("price", "0")))
        today_str = datetime.now(ZoneInfo("Europe/Moscow")).strftime("%Y-%m-%d")
        if cur_p > 0:
            if points and points[-1]["date"] == today_str:
                points[-1]["close"] = cur_p
            else:
                points.append({"date": today_str, "close": cur_p})

    payload = {"ticker": t_up, "days": days, "points": points}
    if points:
        ticker_chart_cache[cache_key] = {"ts": now_ts, "payload": payload}
    return JSONResponse(content=payload)

@app.get("/api/history")
async def api_get_history():
    return JSONResponse(content=load_json(HISTORY_FILE, []))

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8000))
    uvicorn.run("main:app", host="0.0.0.0", port=port)