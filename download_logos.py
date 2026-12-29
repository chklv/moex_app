import os
import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

os.makedirs("logo", exist_ok=True)
headers = {"User-Agent": "Mozilla/5.0"}

sec_isin = {}
for board in ("TQBR", "TQTF"):
    url = (
        f"https://moex.com{board}/securities.json"
        "?iss.meta=off&iss.only=securities&securities.columns=SECID,ISIN"
    )
    r = requests.get(url, headers=headers, timeout=15, verify=False).json()
    for secid, isin in r.get("securities", {}).get("data", []):
        if secid and isin:
            sec_isin[secid.upper()] = isin.strip()

print(f"Найдено бумаг на MOEX: {len(sec_isin)}")

downloaded = 0
for ticker, isin in sec_isin.items():
    out_path = os.path.join("logo", f"{ticker}.png")
    if os.path.exists(out_path):
        continue

    img_url = f"https://cdn-tinkoff.ru{isin}x160.png"
    try:
        resp = requests.get(img_url, headers=headers, timeout=8)
        if resp.status_code == 200 and len(resp.content) > 500:
            with open(out_path, "wb") as f:
                f.write(resp.content)
            downloaded += 1
            print(f"[OK] {ticker} ({isin})")
    except Exception:
        pass

print(f"Готово! Скачано новых логотипов: {downloaded}")