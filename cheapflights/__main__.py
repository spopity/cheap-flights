import argparse
import logging
import os

from . import storage
from .web import make_server

a = argparse.ArgumentParser(prog="cheapflights")
a.add_argument("--host", default="0.0.0.0")
a.add_argument("--port", type=int, default=8091)
a.add_argument("--data", default="/var/lib/cheap-flights", help="folder for settings and saved searches")
a = a.parse_args()
logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
db = os.path.join(a.data, "cheap-flights.db")
storage.init(db)
logging.info("listening on %s:%s", a.host, a.port)
make_server(a.host, a.port, db).serve_forever()
