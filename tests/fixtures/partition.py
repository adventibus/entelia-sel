"""A TCP proxy a test can cut and heal: a network partition between a Worker and the Engine.
While cut, every connection stays open and nothing passes either way (what a partition looks like
to the Worker: requests hang until their timeouts, nothing is refused at once); healed, the stalled
connections are closed and new ones pass again."""

from __future__ import annotations

import socket
import threading


class Partition:
    def __init__(self, target_host: str, target_port: int) -> None:
        self.target = (target_host, target_port)
        self.listener = socket.socket()
        self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(64)
        self.port = self.listener.getsockname()[1]
        self.cut_now = False
        self.lock = threading.Lock()
        self.conns: list[socket.socket] = []
        self.stopped = False
        threading.Thread(target=self._accept, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def cut(self) -> None:
        with self.lock:
            self.cut_now = True

    def heal(self) -> None:
        with self.lock:
            self.cut_now = False
            conns, self.conns = self.conns, []
        for c in conns:  # what was stalled is reset: the Worker reconnects
            try:
                c.close()
            except OSError:
                pass

    def close(self) -> None:
        self.stopped = True
        self.heal()
        self.listener.close()

    def _accept(self) -> None:
        while not self.stopped:
            try:
                client, _ = self.listener.accept()
            except OSError:
                return
            try:
                upstream = socket.create_connection(self.target, timeout=5)
            except OSError:
                client.close()
                continue
            upstream.settimeout(None)
            with self.lock:
                self.conns += [client, upstream]
            for a, b in ((client, upstream), (upstream, client)):
                threading.Thread(target=self._pipe, args=(a, b), daemon=True).start()

    def _pipe(self, src: socket.socket, dst: socket.socket) -> None:
        try:
            while True:
                data = src.recv(65536)
                if not data:
                    break
                with self.lock:
                    cut = self.cut_now
                if cut:
                    continue  # dropped: a partition loses what is in flight
                dst.sendall(data)
        except OSError:
            pass
        finally:
            for s in (src, dst):
                try:
                    s.close()
                except OSError:
                    pass
