#!/usr/bin/env python3
"""Static file server with proper Content-Encoding for .gz files."""
import http.server
import socketserver
import os

PORT = 8000
DIRECTORY = '.'


class GzAwareHandler(http.server.SimpleHTTPRequestHandler):

    def translate_path(self, path):
        path = super().translate_path(path)
        return path

    def do_GET(self):
        path = self.translate_path(self.path)
        if path.endswith('.json.gz') and os.path.isfile(path):
            self.send_response(200)
            self.send_header('Content-Type', 'application/gzip')
            self.send_header('Content-Encoding', 'gzip')
            self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate')
            self.send_header('Pragma', 'no-cache')
            self.send_header('Expires', '0')
            self.end_headers()
            with open(path, 'rb') as f:
                self.wfile.write(f.read())
            return
        http.server.SimpleHTTPRequestHandler.do_GET(self)

    def log_message(self, format, *args):
        pass


if __name__ == '__main__':
    with socketserver.TCPServer(('', PORT), GzAwareHandler) as httpd:
        print(f'Serving at http://localhost:{PORT}')
        httpd.serve_forever()
