# Котировки и Портфель ММВБ

Локальное веб-приложение на FastAPI для парсинга котировок Московской биржи, учёта портфеля и отслеживания его стоимости по дням.

## Установка зависимостей (если переносится на новый Mac)
pip install fastapi uvicorn requests beautifulsoup4 apscheduler

## Запуск приложения
cd /Users/sergej/Desktop/moex_app
python3 -m uvicorn main:app --reload

После запуска открыть в браузере: http://127.0.0.1:8000

## Файлы данных (не удалять)
- `user_data.json` — избранные тикеры и позиции портфеля
- `portfolio_history.json` — история стоимости портфеля по дням