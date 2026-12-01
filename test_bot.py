import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from playwright.async_api import async_playwright

import bot
from egress import allowed, tunnel


class ChatTests(unittest.IsolatedAsyncioTestCase):
    async def test_same_new_code_delivers_to_two_chats_and_is_cached(self):
        tasks = []
        app = SimpleNamespace(bot=SimpleNamespace(send_message=AsyncMock()),
                              bot_data={"browser": SimpleNamespace(is_connected=lambda: True)})

        def create_task(coro, **kwargs):
            tasks.append(asyncio.create_task(coro))
        app.create_task = create_task

        def update(chat):
            return SimpleNamespace(effective_chat=SimpleNamespace(id=chat),
                                   effective_message=SimpleNamespace(text="https://arolinks.com/Fresh42", reply_text=AsyncMock()))

        first, second = update(1), update(2)
        with tempfile.TemporaryDirectory() as folder, patch.object(bot, "DB", Path(folder) / "test.sqlite3"):
            result = "https://example.org/target"
            with patch.object(bot, "resolve", new_callable=AsyncMock, return_value=result) as resolve:
                for item in (first, second):
                    await bot.handle(item, SimpleNamespace(application=app))
                await asyncio.gather(*tasks)
                resolve.assert_awaited_once()
                self.assertEqual({call.args for call in app.bot.send_message.await_args_list}, {(1, result), (2, result)})
                await bot.handle(second, SimpleNamespace(application=app))
                second.effective_message.reply_text.assert_awaited_with(result, disable_web_page_preview=True)
                self.assertEqual(len(tasks), 1)
                second.effective_message.text = "/fresh https://arolinks.com/Fresh42"
                await bot.handle(second, SimpleNamespace(application=app))
                await tasks[-1]
                self.assertEqual(resolve.await_count, 2)

    async def test_proxy_refuses_unrelated_and_loopback(self):
        self.assertFalse(allowed("arolinks.com.example.org"))
        server = await asyncio.start_server(tunnel, "127.0.0.1", 0)
        async with server:
            for host in ("127.0.0.1", "example.org"):
                reader, writer = await asyncio.open_connection("127.0.0.1", server.sockets[0].getsockname()[1])
                writer.write(f"CONNECT {host}:443 HTTP/1.1\r\n\r\n".encode())
                await writer.drain()
                self.assertIn(b"403", await reader.read())
                writer.close()
                await writer.wait_closed()


class ChromiumTests(unittest.IsolatedAsyncioTestCase):
    async def test_fresh_code_and_network_block(self):
        pages = {
            "https://arolinks.com/New42": '<a href="https://pipefitter.in/step">Continue</a>',
            "https://pipefitter.in/step": '<a target="_blank" href="https://luresult.in/step">Continue</a>',
            "https://luresult.in/step": '<a href="https://example.org/promo">Join Our Telegram Channel</a>'
                                        '<a href="https://example.org/result">Get Link</a>',
            "https://arolinks.com/Blocked42": "<title>Proxy / VPN detected</title>",
        }

        async def route(request):
            html = pages.get(request.request.url)
            if html is None:
                return await request.abort()
            await request.fulfill(content_type="text/html", body=html)

        async with async_playwright() as pw:
            # The fixture routes every network request to local HTML.
            browser = await pw.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH") or None)
            async def new_context(**kwargs):
                ctx = await browser.new_context(**kwargs)
                await ctx.route("**/*", route)
                return ctx

            wrapped = SimpleNamespace(new_context=new_context, is_connected=browser.is_connected)
            try:
                self.assertEqual(await asyncio.wait_for(bot.resolve(wrapped, "New42", AsyncMock()), 15),
                                 "https://example.org/result")
                with self.assertRaisesRegex(RuntimeError, "Proxy / VPN detected"):
                    await asyncio.wait_for(bot.resolve(wrapped, "Blocked42", AsyncMock()), 10)
            finally:
                await browser.close()


if __name__ == "__main__":
    unittest.main()
