import asyncio
import os
import re
import sqlite3
import time
from contextlib import closing
from getpass import getpass
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from playwright.async_api import Error as BrowserError, async_playwright
from telegram.error import TelegramError
from telegram.ext import Application, MessageHandler, filters

from egress import FLOW_HOSTS as HOSTS, tunnel

SHORT = re.compile(r"https://(?:www\.)?arolinks\.com/([A-Za-z0-9_-]{1,128})/?(?:\?st=[1-3])?")
FINAL = re.compile(r"^(?:Get (?:Your )?Link|Download File Now(?:\s*⬇️?)?)$", re.I)
ACTION = re.compile(r"^(?:Open Continue(?:\s*🚀)?|Click To Continue|Continue(?:\s*➜)?|Verify|Click To Verify)$", re.I)
INVITE = re.compile(r"tg://join\?invite=([A-Za-z0-9_-]+)")
DB = Path(__file__).with_name("links.sqlite3")
TTL = 24 * 3600
pending = {}
active_chats = set()
worker = asyncio.Lock()


def host(url):
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


def destination(url):
    match = INVITE.fullmatch(url)
    if match:
        return "https://t.me/+" + match[1]
    if not url or any(c.isspace() or ord(c) < 32 for c in url) or "\\" in url:
        return None
    try:
        p = urlsplit(url)
    except ValueError:
        return None
    if p.scheme in {"https", "http"} and p.hostname and not p.username and not p.password and host(url) not in HOSTS:
        return url
    return None


def cache(code, save=None):
    with closing(sqlite3.connect(DB)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS links (code TEXT PRIMARY KEY, url TEXT, stamp REAL)")
        if save:
            db.execute("INSERT OR REPLACE INTO links VALUES (?,?,?)", (code, save, time.time()))
        row = db.execute("SELECT url, stamp FROM links WHERE code=?", (code,)).fetchone()
        if row is None:
            return None
        return row[0] if time.time() - row[1] < TTL else None


async def follow_download(ctx, source, href):
    # The site's final GET link may redirect to HTTPS or to a Telegram app URI.
    tab = await ctx.new_page()
    result = asyncio.get_running_loop().create_future()
    try:
        session = await ctx.new_cdp_session(tab)
        await session.send("Page.enable")
        tree = await session.send("Page.getFrameTree")
        frame = tree["frameTree"]["frame"]["id"]

        def observe(url):
            value = destination(url)
            if value and not result.done():
                result.set_result(value)

        def requested(event):
            if event.get("frameId") == frame:
                observe(event["url"])

        def response_received(response):
            if response.request.is_navigation_request() and response.frame == tab.main_frame:
                location = response.headers.get("location")
                if 300 <= response.status < 400 and location:
                    observe(urljoin(response.url, location))

        session.on("Page.frameRequestedNavigation", requested)
        tab.on("response", response_received)
        tab.on("framenavigated", lambda f: observe(f.url) if f == tab.main_frame else None)
        try:
            await tab.goto(href, referer=source, wait_until="commit", timeout=15000)
        except BrowserError:
            if not result.done():
                raise
        try:
            return await asyncio.wait_for(result, timeout=15)
        except TimeoutError:
            raise RuntimeError("Download File Now khula, lekin final redirect nahi mila.") from None
    finally:
        await tab.close()


async def resolve(browser, code, notify):
    ctx = await browser.new_context(accept_downloads=False, service_workers="block")
    attempted = {}
    warned = False
    final_clicks = set()
    final_url = asyncio.get_running_loop().create_future()

    def final_clicked(source):
        page = source["page"]
        if source["frame"] == page.main_frame and host(page.url) in HOSTS:
            final_clicks.add(page)

    def requested(request):
        if not request.is_navigation_request() or final_url.done():
            return
        try:
            frame = request.frame
        except BrowserError:  # A new popup may not have a frame yet.
            return
        if frame.parent_frame is None and frame.page in final_clicks:
            final_clicks.discard(frame.page)
            value = destination(request.url)
            if value:
                final_url.set_result(value)

    try:
        ctx.on("request", requested)
        await ctx.expose_binding("recordFinalClick", final_clicked)
        # The operator can also click Get Link after interactive verification.
        await ctx.add_init_script(r"""document.addEventListener('click', e => {
            const node = e.target.closest?.('button, a, [role="button"]');
            if (e.isTrusted && node && /^(get (your )?link|download file now(?:\s*⬇️?)?)$/i.test(node.innerText.trim())) {
                window.recordFinalClick();
            }
        }, true);""")
        page = await ctx.new_page()
        key = "https://arolinks.com/" + code
        try:
            response = await page.goto(key, wait_until="domcontentloaded", timeout=25000)
        except BrowserError:
            if host(page.url) not in HOSTS:
                raise
            response = None
        if response is not None and response.status >= 400:
            raise RuntimeError(f"AroLinks ne HTTP {response.status} diya.")
        if response is not None and response.request.redirected_from and destination(response.url):
            return destination(response.url)
        async with asyncio.timeout(300):
            while True:
                if final_url.done():
                    return final_url.result()
                pages = [p for p in ctx.pages if host(p.url) in HOSTS]
                if not pages:
                    raise RuntimeError("Shortener se koi supported page nahi mila.")
                page = pages[-1]
                try:
                    if re.search(r"proxy\s*/\s*vpn detected", await page.title(), re.I):
                        raise RuntimeError("AroLinks ne bot ke network par 'Proxy / VPN detected' dikhaya. Final link nahi mila.")
                    challenge = page.locator("iframe[src*='challenges.cloudflare.com'], iframe[src*='recaptcha/api2/bframe'], iframe[src*='hcaptcha.com']")
                    manual_final = host(page.url) == "arolinks.com" and await page.get_by_role("button", name=re.compile("refresh captcha", re.I)).is_visible()
                    human = page.get_by_role("button", name=re.compile(r"^I Am Not (?:a )?Robot$", re.I))
                    if manual_final or await challenge.first.is_visible() or await human.first.is_visible():
                        if not warned:
                            await notify("Site ko human verification chahiye. Bot ka operator Chromium mein ise poora kar sakta hai. Aap apne browser mein bhi original URL khol sakte hain.")
                            warned = True
                        await asyncio.sleep(0.6)
                        continue
                    warned = False
                    link = page.get_by_role("link", name=FINAL).first
                    if await link.is_visible() and await link.is_enabled():
                        href = urljoin(page.url, await link.get_attribute("href") or "")
                        found = destination(href)
                        if found:
                            return found
                        if (host(page.url) == "luresult.in" and host(href) == host(page.url)
                                and href != page.url and "download file now" in (await link.inner_text()).lower()):
                            return await follow_download(ctx, page.url, href)

                    controls = page.get_by_role("button", name=ACTION).or_(page.get_by_role("link", name=ACTION))
                    controls = controls.or_(page.get_by_role("button", name=FINAL)).or_(link)
                    for item in await controls.all():
                        if not await item.is_visible() or not await item.is_enabled():
                            continue
                        label = (await item.inner_text()).strip()
                        marker = (page, page.url, label, await item.get_attribute("href"))
                        tries, last = attempted.get(marker, (0, 0))
                        if tries >= 2 or (tries and time.monotonic() - last < 6):
                            continue
                        if FINAL.fullmatch(label):
                            final_clicks.add(page)
                        await item.click(timeout=1200)
                        attempted[marker] = (tries + 1, time.monotonic())
                        break
                except BrowserError:
                    if not browser.is_connected():
                        raise RuntimeError("Chromium band ho gaya.")
                await asyncio.sleep(0.6)
    finally:
        await ctx.close()


async def broadcast(job, app, text):
    async def send(chat):
        try:
            await app.bot.send_message(chat, text, disable_web_page_preview=True)
        except TelegramError:
            pass  # A disconnected chat must not stop delivery to the others.

    await asyncio.gather(*(send(chat) for chat in tuple(job)))


async def run_job(code, app):
    chats = pending[code]
    data = app.bot_data
    try:
        async with worker:
            browser = data.get("browser")
            if browser is None or not browser.is_connected():
                browser = await data["pw"].chromium.launch(
                    headless=False, chromium_sandbox=True,
                    executable_path=os.getenv("CHROMIUM_PATH") or None,
                    proxy={"server": data["proxy_url"], "bypass": "<-loopback>"},
                    args=["--disable-quic", "--force-webrtc-ip-handling-policy=disable_non_proxied_udp"],
                )
                data["browser"] = browser
            result = await resolve(browser, code, lambda text: broadcast(chats, app, text))
            cache(code, result)
        reply = result
    except TimeoutError:
        reply = "5 minute mein site ne final link nahi diya. Original URL browser mein khol sakte hain."
    except RuntimeError as exc:
        reply = str(exc)
    except (BrowserError, OSError, sqlite3.Error):
        reply = "Bot abhi link resolve nahi kar saka. Thodi der baad dobara try karein."
    finally:
        pending.pop(code, None)
        active_chats.difference_update(chats)
    await broadcast(chats, app, reply)


async def handle(update, context):
    message = update.effective_message
    chat = update.effective_chat.id
    text = message.text.strip()
    fresh = text.startswith("/fresh ")
    match = SHORT.fullmatch(text.removeprefix("/fresh ").strip())
    if not match:
        await message.reply_text("AroLinks ka HTTPS link is chat mein bhejein. Dobara check karne ke liye /fresh URL bhejein.")
        return
    code = match[1]
    if not fresh and (saved := cache(code)):
        await message.reply_text(saved, disable_web_page_preview=True)
        return
    if chat in active_chats:
        await message.reply_text("Aapka ek link process ho raha hai. Uska reply aane ke baad agla link bhejein.")
        return
    if code not in pending and len(pending) >= 4:
        await message.reply_text("Queue full hai. Thodi der mein dobara bhejein.")
        return

    existing = code in pending
    pending.setdefault(code, set()).add(chat)
    active_chats.add(chat)
    if not existing:
        context.application.create_task(run_job(code, context.application), update=update)
    await message.reply_text("Link process ho raha hai. Result isi chat mein aayega.")


async def start(app):
    proxy = await asyncio.start_server(tunnel, "127.0.0.1", 0, limit=8192)
    app.bot_data["proxy"] = proxy
    app.bot_data["proxy_url"] = f"http://127.0.0.1:{proxy.sockets[0].getsockname()[1]}"
    app.bot_data["pw"] = await async_playwright().start()


async def stop(app):
    if "browser" in app.bot_data:
        await app.bot_data["browser"].close()
    await app.bot_data["pw"].stop()
    app.bot_data["proxy"].close()
    await app.bot_data["proxy"].wait_closed()


if __name__ == "__main__":
    token = os.getenv("TELEGRAM_BOT_TOKEN") or getpass("BotFather token: ")
    app = Application.builder().token(token.strip()).post_init(start).post_shutdown(stop).build()
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.TEXT, handle))
    app.run_polling()
