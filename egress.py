"""Loopback HTTPS tunnel for the bot's isolated Chromium sessions."""
import asyncio
import ipaddress
import socket

FLOW_HOSTS = frozenset({"arolinks.com", "pipefitter.in", "luresult.in", "techmint.in", "onlinewish.in"})
# Providers used for page assets and interactive verification.
ASSET_DOMAINS = (
    "challenges.cloudflare.com", "cloudflareinsights.com", "hcaptcha.com",
    "recaptcha.net", "google.com", "gstatic.com", "googleapis.com",
    "googlesyndication.com", "doubleclick.net", "jsdelivr.net", "cdnjs.cloudflare.com",
)


def allowed(host):
    return (host.removeprefix("www.") in FLOW_HOSTS or
            any(host == domain or host.endswith("." + domain) for domain in ASSET_DOMAINS))


async def connect_public(host):
    loop = asyncio.get_running_loop()
    addresses = await loop.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    for family, _, _, _, address in addresses:
        ip = ipaddress.ip_address(address[0])
        if not ip.is_global or ip.is_multicast:
            continue
        try:
            return await asyncio.open_connection(str(ip), 443, family=family)
        except OSError:
            continue
    raise OSError("No reachable public address")


async def relay(reader, writer):
    while data := await reader.read(65536):
        writer.write(data)
        await writer.drain()


async def tunnel(reader, client):
    remote = None
    tasks = []
    try:
        async with asyncio.timeout(12):
            header = await reader.readuntil(b"\r\n\r\n")
            method, target, _ = header.split(b"\r\n", 1)[0].decode("ascii").split()
            host, _, port = target.lower().rpartition(":")
            if method != "CONNECT" or port != "443" or not allowed(host):
                client.write(b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n")
                await client.drain()
                return
            upstream, remote = await connect_public(host)
        client.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        await client.drain()
        tasks = [asyncio.create_task(relay(reader, remote)),
                 asyncio.create_task(relay(upstream, client))]
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED, timeout=340)
    except (OSError, ValueError, TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
        pass
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if remote:
            remote.close()
        client.close()
