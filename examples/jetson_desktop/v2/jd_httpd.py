#!/usr/bin/python3
# SPDX-License-Identifier: MIT
# Nano Reborn: local test web server for the browser steps.  Serves DIR on 127.0.0.1:PORT and appends
# every request line (path and query) to LOG, for SECONDS seconds.
#   jd_httpd.py DIR PORT LOG SECONDS
import functools
import http.server
import sys
import threading

root, port, log, secs = sys.argv[1], int(sys.argv[2]), sys.argv[3], float(sys.argv[4])


class H(http.server.SimpleHTTPRequestHandler):
    def log_message(self, fmt, *args):
        with open(log, 'a') as f:
            f.write('%s %s\n' % (self.command, self.path))


srv = http.server.ThreadingHTTPServer(('127.0.0.1', port), functools.partial(H, directory=root))
threading.Timer(secs, srv.shutdown).start()
srv.serve_forever()
