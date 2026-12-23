"""Static indicators of network calls. No sockets or HTTP clients are loaded."""

import ast
from dataclasses import dataclass


@dataclass(frozen=True)
class Network:
    source: str = "?"
    api: str = ""
    site: str = ""
    version: str = ""

    @property
    def bonus(self) -> int:
        return 5 if self.api else 0


HTTP = {"get", "post", "put", "patch", "delete", "head", "options", "request"}
CLIENTS = {
    "requests.Session": HTTP | {"send"},
    "requests.session": HTTP | {"send"},
    "requests.sessions.Session": HTTP | {"send"},
    "httpx.Client": HTTP | {"send", "stream"},
    "httpx.AsyncClient": HTTP | {"send", "stream"},
    "aiohttp.ClientSession": HTTP | {"ws_connect"},
    "urllib3.PoolManager": {"request", "urlopen"},
    "urllib.request.build_opener": {"open"},
    "http.client.HTTPConnection": {"request", "connect"},
    "http.client.HTTPSConnection": {"request", "connect"},
    "socket.socket": {"connect", "connect_ex", "sendto", "listen"},
    "ftplib.FTP": {"connect"},
    "ftplib.FTP_TLS": {"connect"},
    "smtplib.SMTP": {"connect"},
    "smtplib.SMTP_SSL": {"connect"},
}
CALLS = {
    "urllib.request.urlopen",
    "urllib.request.urlretrieve",
    "urllib3.request",
    "aiohttp.request",
    "socket.create_connection",
    "socket.create_server",
    "socket.getaddrinfo",
    "socket.gethostbyname",
    "socket.gethostbyname_ex",
    "socket.gethostbyaddr",
    "asyncio.open_connection",
    "asyncio.start_server",
    "websocket.create_connection",
    "websockets.connect",
    "websockets.serve",
    "httpx.stream",
} | {f"{module}.{verb}" for module in ("requests", "requests.api", "httpx") for verb in HTTP}


def is_network_call(api: str, node: ast.Call) -> bool:
    if api in {"ftplib.FTP", "ftplib.FTP_TLS", "smtplib.SMTP", "smtplib.SMTP_SSL"}:
        host = (
            node.args[0]
            if node.args
            else next((kw.value for kw in node.keywords if kw.arg == "host"), None)
        )
        return host is not None and not (isinstance(host, ast.Constant) and not host.value)
    if api in {
        "urllib.request.urlopen",
        "urllib.request.urlretrieve",
        "urllib.request.build_opener().open",
    }:
        url = (
            node.args[0]
            if node.args
            else next((kw.value for kw in node.keywords if kw.arg in {"url", "fullurl"}), None)
        )
        if (
            isinstance(url, ast.Constant)
            and isinstance(url.value, str)
            and url.value.strip().lower().startswith(("file:", "data:"))
        ):
            return False
    client, _, method = api.partition("().")
    return api in CALLS or method in CLIENTS.get(client, ())
