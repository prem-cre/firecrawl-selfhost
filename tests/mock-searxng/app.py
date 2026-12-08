# Fake SearXNG: returns fixed JSON results pointing at the test site.
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse, parse_qs
import json
class H(BaseHTTPRequestHandler):
    def do_GET(self):
        u=urlparse(self.path); q=parse_qs(u.query)
        if u.path=='/search':
            mode=open('/mode').read().strip() if __import__('os').path.exists('/mode') else 'ok'
            if mode=='fail': self.send_response(500); self.end_headers(); return
            res=[] if mode=='empty' else [
              {"url":"http://acmerealty.com/","title":"Acme Realty Pune","content":"Real estate agents in Pune"},
              {"url":"http://acmerealty.com/listings/1.html","title":"2BHK in Baner","content":"Listing 1"},
              {"url":"http://acmerealty.com/about.html","title":"About Acme","content":"Founded 2009"}]
            body=json.dumps({"query":q.get('q',[''])[0],"results":res}).encode()
            self.send_response(200); self.send_header('Content-Type','application/json'); self.end_headers(); self.wfile.write(body)
        else: self.send_response(200); self.end_headers(); self.wfile.write(b'ok')
    def log_message(self,*a): pass
HTTPServer(('0.0.0.0',8080),H).serve_forever()
