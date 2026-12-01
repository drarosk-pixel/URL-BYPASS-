# AroLinks Telegram bot

Koi bhi user bot ko private chat mein AroLinks URL bhej sakta hai. Bot har naye code ka apna page kholta hai aur Get Link ka destination usi chat mein bhejta hai. Resolved links 24 ghante cache hote hain. Fresh lookup ke liye `/fresh https://arolinks.com/<code>` bhejein.

## Chalayein

Python 3.11+, Chromium sandbox support aur graphical desktop chahiye. Telegram mein [@BotFather](https://t.me/BotFather) ka `/newbot` command use karke token lein. Repo ki directory mein ye chalayein.

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python -m playwright install chromium
python bot.py
```

Windows PowerShell mein environment activate karne ke liye `.venv\Scripts\Activate.ps1` use karein. Bot startup ke hidden prompt mein token daalein, ya host par `TELEGRAM_BOT_TOKEN` set karein. System Chromium use karne ke liye `CHROMIUM_PATH` mein uske executable ka full path dein. Linux par Chromium ki system libraries ke liye Playwright ka `python -m playwright install-deps chromium` command available hai. Hosting process aur desktop chalte rehne chahiye.

## Link kaise process hota hai

- Bot `https://arolinks.com/<code>`, optional `www.` aur `?st=1` se `?st=3` tak accept karta hai. Har lookup original short link se shuru hota hai.
- AroLinks, Pipe Fitter, Luresult, Techmint aur Onlinewish ke pehchane hue pages par visible controls follow hote hain. Site ka timer lag sakta hai. CAPTCHA aaye to operator ko usi hosting desktop par verification karni hogi. Paanch minute mein destination na mile to chat mein status aata hai.
- Naye ya badle hue layouts aur site ke network blocks lookup rok sakte hain. Bot doosri shortener services ke URLs input ke roop mein accept nahi karta.
- Ek waqt par ek browser lookup chalta hai. Chaar alag codes tak queue mein ho sakte hain. Same code ke liye wait kar rahe sabhi chats ko result milta hai. Har chat ka ek active lookup ho sakta hai.
- Token host par rehta hai. Local `links.sqlite3` mein short code aur uska destination save hota hai. Repo mein kisi channel ka invite ya pehle se bhara result shamil nahi hai.
