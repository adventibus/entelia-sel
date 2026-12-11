"""``python -m entelia_session gateway <config.json> <port>``: the user gateway."""

import json
import logging
import sys
from pathlib import Path

from .gateway import Gateway

if sys.argv[1:2] != ["gateway"] or len(sys.argv) != 4:
    sys.exit(__doc__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
server = Gateway(json.loads(Path(sys.argv[2]).read_text())).server(port=int(sys.argv[3]))
print(f"gateway on {server.server_address}", flush=True)
server.serve_forever()
