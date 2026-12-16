"""A Worker process hosting only the given program types (tests): ``python type_worker.py <engine>
<token file> <config.json> <worker id> <type>…``. ``entelia-worker`` hosts whole packages; the
recovery tests need two types of one package on Workers that fail separately."""

import json
import sys
from pathlib import Path

from entelia.packages import program
from entelia_std.runtime import serve

engine, token_file, config, name, *types = sys.argv[1:]
cfg = json.loads(Path(config).read_text())
kw = {k: cfg[k] for k in ("lease_ms", "wait_ms") if k in cfg}
serve(engine, Path(token_file).read_text().strip(), [program(t)() for t in types], cfg, worker_id=name, **kw).run()
