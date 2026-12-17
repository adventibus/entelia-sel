"""One Worker process of ``bench_turns.py``; notes every commit's time and size."""
import json
import sys
import time
from pathlib import Path

import httpx
from entelia.client import EngineClient
from entelia_std.runtime import serve

from bench_programs import CLASSES

url, token, isolation, slots, cfg, out = sys.argv[1:]


class Notes(httpx.BaseTransport):
    def __init__(self):
        self.inner, self.f = httpx.HTTPTransport(limits=httpx.Limits(max_connections=64)), open(out, "a", buffering=1)

    def handle_request(self, request):
        t = time.perf_counter()
        r = self.inner.handle_request(request)
        body = r.read()
        self.f.write(json.dumps([time.time(), request.url.path.rsplit("/", 1)[1], (time.perf_counter() - t) * 1000,
                                 len(request.content), len(body)]) + "\n")
        return r


serve(url, token, [c() for c in CLASSES.values()], json.loads(Path(cfg).read_text()), worker_id="w", isolation=isolation,
      max_activations=int(slots), client=EngineClient(url, token, transport=Notes())).run()
