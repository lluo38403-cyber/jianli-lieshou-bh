"""v64：/activate 必须先把最小化的窗口恢复出来再激活标签。

根因：最小化用 Browser.setWindowBounds windowState 'minimized'，
恢复却只调 Target.activateTarget——激活标签不恢复窗口状态，开关
再怎么开、守望每 5 秒调 activate 也全是空操作，窗口永远不出来。

本测试用纯标准库起一个假 Chrome（HTTP /json/version + 最小
WebSocket 服务端），真实启动 cdp-proxy.mjs，真实发 HTTP 请求，
断言假 Chrome 收到的 CDP 消息顺序——不是断言“调了接口就完事”。
"""

import base64
import hashlib
import json
import os
import socket
import subprocess
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).parents[1]
PROXY = ROOT / "src" / "bosshunter" / "browser" / "runtime" / "cdp-proxy.mjs"

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def _free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class _Conn:
    """Buffered socket reader for one accepted connection."""

    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        self.buf = bytearray()

    def read_exact(self, n: int) -> bytes:
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("closed while reading")
            self.buf.extend(chunk)
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out

    def read_until(self, marker: bytes, limit: int = 65536) -> bytes:
        while marker not in self.buf:
            if len(self.buf) > limit:
                raise ConnectionError("header too large")
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("closed while reading headers")
            self.buf.extend(chunk)
        idx = self.buf.index(marker) + len(marker)
        out = bytes(self.buf[:idx])
        del self.buf[:idx]
        return out


def _ws_send(sock: socket.socket, payload: bytes, opcode: int = 0x1) -> None:
    header = bytearray([0x80 | opcode])
    n = len(payload)
    if n < 126:
        header.append(n)
    elif n < 65536:
        header.append(126)
        header += n.to_bytes(2, "big")
    else:
        header.append(127)
        header += n.to_bytes(8, "big")
    sock.sendall(bytes(header) + payload)


class FakeChrome:
    """Minimal fake Chrome: /json/version + a CDP WebSocket endpoint.

    Records every CDP method (and params) in arrival order. ``window_id``
    controls what Browser.getWindowForTarget returns; None simulates a
    target whose window cannot be found.
    """

    def __init__(self, window_id=7) -> None:
        self.window_id = window_id
        self.port = _free_port()
        self.methods = []  # list of (method, params)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._server.bind(("127.0.0.1", self.port))
        self._server.listen(16)
        self._server.settimeout(0.5)
        self._thread = threading.Thread(target=self._serve, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        try:
            self._server.close()
        except OSError:
            pass
        self._thread.join(timeout=5)
        return False

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._server.accept()
            except (socket.timeout, OSError):
                continue
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, sock: socket.socket) -> None:
        sock.settimeout(10)
        try:
            conn = _Conn(sock)
            head = conn.read_until(b"\r\n\r\n")
            lines = head.decode("latin1").split("\r\n")
            method, path, _ = lines[0].split(" ", 2)
            headers = {}
            for line in lines[1:]:
                if ": " in line:
                    key, value = line.split(": ", 1)
                    headers[key.lower()] = value
            if method == "GET" and path == "/json/version":
                body = json.dumps({
                    "Browser": "Chrome/120.0.0.0",
                    "webSocketDebuggerUrl": (
                        f"ws://127.0.0.1:{self.port}/devtools/browser/FAKE"
                    ),
                }).encode()
                sock.sendall(
                    b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                    + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
                    + body
                )
                return
            if headers.get("upgrade", "").lower() != "websocket":
                sock.sendall(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
                return
            key = headers["sec-websocket-key"]
            accept = base64.b64encode(
                hashlib.sha1((key + WS_GUID).encode()).digest()
            ).decode()
            sock.sendall(
                ("HTTP/1.1 101 Switching Protocols\r\n"
                 "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                 f"Sec-WebSocket-Accept: {accept}\r\n\r\n").encode()
            )
            self._ws_loop(conn)
        except (ConnectionError, OSError, ValueError, KeyError):
            pass
        finally:
            try:
                sock.close()
            except OSError:
                pass

    def _ws_loop(self, conn: _Conn) -> None:
        while not self._stop.is_set():
            try:
                first, second = conn.read_exact(2)
            except (ConnectionError, OSError):
                return
            opcode = first & 0x0F
            masked = second & 0x80
            length = second & 0x7F
            if length == 126:
                length = int.from_bytes(conn.read_exact(2), "big")
            elif length == 127:
                length = int.from_bytes(conn.read_exact(8), "big")
            mask = conn.read_exact(4) if masked else b""
            payload = conn.read_exact(length) if length else b""
            if masked:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if opcode == 0x8:  # close
                try:
                    _ws_send(conn.sock, payload, opcode=0x8)
                except OSError:
                    pass
                return
            if opcode == 0x9:  # ping -> pong
                _ws_send(conn.sock, payload, opcode=0xA)
                continue
            if opcode != 0x1:
                continue
            try:
                msg = json.loads(payload.decode())
            except ValueError:
                continue
            self._record(msg.get("method"), msg.get("params") or {})
            _ws_send(conn.sock, json.dumps({
                "id": msg.get("id"),
                "result": self._result_for(msg.get("method"), msg.get("params") or {}),
            }).encode())

    def _record(self, method, params) -> None:
        with self._lock:
            self.methods.append((method, params))

    def _result_for(self, method, params):
        if method == "Browser.getWindowForTarget":
            if self.window_id is None:
                return {}
            return {"windowId": self.window_id, "bounds": {"windowState": "minimized"}}
        if method == "Target.createTarget":
            return {"targetId": "T-NEW"}
        if method == "Target.attachToTarget":
            return {"sessionId": "S1"}
        if method == "Browser.getVersion":
            return {"product": "Chrome/120.0.0.0"}
        return {}

    def methods_named(self, name):
        with self._lock:
            return [params for m, params in self.methods if m == name]

    def method_order(self):
        with self._lock:
            return [m for m, _ in self.methods]


def _http_get(url, timeout=5):
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read().decode())


class ActivateRestoreTest(unittest.TestCase):
    def setUp(self):
        self.chrome = FakeChrome()
        self.chrome.__enter__()
        self.proxy_port = _free_port()
        env = dict(os.environ)
        env["BOSSHUNTER_BROWSER_PROXY_PORT"] = str(self.proxy_port)
        env["BOSSHUNTER_CHROME_PORTS"] = str(self.chrome.port)
        env["BOSSHUNTER_ENABLE_PORT_GUARD"] = "false"
        self.proc = subprocess.Popen(
            ["node", str(PROXY)],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        self.proxy_url = f"http://127.0.0.1:{self.proxy_port}"

    def tearDown(self):
        try:
            self.proc.terminate()
            self.proc.wait(timeout=5)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass
        self.chrome.__exit__()

    def _call(self, path, timeout=15):
        """Call a proxy endpoint, retrying while the proxy is still starting."""
        last = None
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                return _http_get(self.proxy_url + path, timeout=5)
            except (urllib.error.URLError, OSError, ValueError) as exc:
                last = exc
                time.sleep(0.5)
        out = ""
        try:
            out = self.proc.stdout.read() if self.proc.stdout else ""
        except Exception:
            pass
        raise AssertionError(f"proxy endpoint {path} never answered: {last}\n{out[-2000:]}")

    def test_activate_restores_minimized_window_before_activating(self):
        status, body = self._call("/activate?target=T1")
        self.assertEqual(status, 200)
        self.assertEqual(body, {"ok": True})
        order = self.chrome.method_order()
        self.assertIn("Browser.getWindowForTarget", order)
        self.assertIn("Browser.setWindowBounds", order)
        self.assertIn("Target.activateTarget", order)
        # 恢复必须发生在激活之前，且恢复用的是 windowState 'normal'。
        self.assertLess(
            order.index("Browser.setWindowBounds"),
            order.index("Target.activateTarget"),
        )
        self.assertLess(
            order.index("Browser.getWindowForTarget"),
            order.index("Browser.setWindowBounds"),
        )
        bounds_calls = self.chrome.methods_named("Browser.setWindowBounds")
        self.assertEqual(len(bounds_calls), 1)
        self.assertEqual(bounds_calls[0]["windowId"], 7)
        self.assertEqual(bounds_calls[0]["bounds"], {"windowState": "normal"})
        activate_calls = self.chrome.methods_named("Target.activateTarget")
        self.assertEqual(activate_calls, [{"targetId": "T1"}])

    def test_activate_still_activates_when_window_unknown(self):
        self.tearDown()
        self.chrome = FakeChrome(window_id=None)
        self.chrome.__enter__()
        self.setUp_proxy_only()
        status, body = self._call("/activate?target=T1")
        self.assertEqual(status, 200)
        self.assertEqual(body, {"ok": True})
        # 找不到窗口也不阻塞：仍激活标签，且不发 setWindowBounds。
        self.assertEqual(
            self.chrome.methods_named("Target.activateTarget"),
            [{"targetId": "T1"}],
        )
        self.assertEqual(self.chrome.methods_named("Browser.setWindowBounds"), [])

    def setUp_proxy_only(self):
        self.proxy_port = _free_port()
        env = dict(os.environ)
        env["BOSSHUNTER_BROWSER_PROXY_PORT"] = str(self.proxy_port)
        env["BOSSHUNTER_CHROME_PORTS"] = str(self.chrome.port)
        env["BOSSHUNTER_ENABLE_PORT_GUARD"] = "false"
        self.proc = subprocess.Popen(
            ["node", str(PROXY)],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        self.proxy_url = f"http://127.0.0.1:{self.proxy_port}"

    def test_new_foreground_tab_restores_window(self):
        status, body = self._call("/new?url=about:blank&background=0")
        self.assertEqual(status, 200)
        self.assertEqual(body, {"targetId": "T-NEW"})
        order = self.chrome.method_order()
        self.assertEqual(order[0], "Target.createTarget")
        self.assertIn("Browser.getWindowForTarget", order)
        self.assertIn("Browser.setWindowBounds", order)
        # 前台建标签：先恢复窗口，再绑会话。
        self.assertLess(
            order.index("Browser.setWindowBounds"),
            order.index("Target.attachToTarget"),
        )
        bounds_calls = self.chrome.methods_named("Browser.setWindowBounds")
        self.assertEqual(len(bounds_calls), 1)
        self.assertEqual(bounds_calls[0]["bounds"], {"windowState": "normal"})
        get_window_calls = self.chrome.methods_named("Browser.getWindowForTarget")
        self.assertEqual(get_window_calls, [{"targetId": "T-NEW"}])

    def test_new_background_tab_still_minimizes(self):
        status, body = self._call("/new?url=about:blank&background=1")
        self.assertEqual(status, 200)
        self.assertEqual(body, {"targetId": "T-NEW"})
        bounds_calls = self.chrome.methods_named("Browser.setWindowBounds")
        # 后台标签仍按老逻辑最小化（建完一次、绑完会话复核一次），
        # 且绝不发 windowState 'normal'。
        self.assertTrue(bounds_calls, "background tab must be minimized")
        for call in bounds_calls:
            self.assertEqual(call["bounds"], {"windowState": "minimized"})


if __name__ == "__main__":
    unittest.main()
