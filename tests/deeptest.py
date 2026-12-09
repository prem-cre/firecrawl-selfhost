import json, time, urllib.request, concurrent.futures as cf, sys
FC=__import__("os").environ.get("FC","http://127.0.0.1:3002")
def post(path, body, t=120):
    r=urllib.request.Request(FC+path, json.dumps(body).encode(), {"Content-Type":"application/json"})
    t0=time.time()
    try:
        with urllib.request.urlopen(r, timeout=t) as x: return json.load(x), time.time()-t0
    except urllib.error.HTTPError as e: return json.loads(e.read() or b'{}') | {"_status":e.code}, time.time()-t0
def get(path):
    with urllib.request.urlopen(FC+path, timeout=60) as x: return json.load(x)
res=[]
def check(name, ok, detail=""):
    res.append((name, ok)); print(("PASS" if ok else "FAIL"), name, "-", detail)

# 1 static scrape, boilerplate removal
d,t=post("/v2/scrape",{"url":"http://acmerealty.com/","formats":["markdown","links","html"],"onlyMainContent":True})
md=(d.get("data") or {}).get("markdown","")
check("scrape static page", d.get("success") and "Acme Realty Pune" in md, f"{t:.2f}s")
check("main content only (footer removed)", "Cookie settings" not in md, md.replace("\n"," ")[:80])
check("links extracted", len((d.get("data") or {}).get("links",[]))>=5, str(len((d.get('data') or {}).get('links',[]))))
meta=(d.get("data") or {}).get("metadata",{})
check("metadata title", meta.get("title")=="Acme Realty - Home", meta.get("title"))

# 2 JS-rendered page
d,t=post("/v2/scrape",{"url":"http://acmerealty.com/js.html","formats":["markdown"],"waitFor":2000})
md=(d.get("data") or {}).get("markdown","")
check("JavaScript page rendered (Playwright)", "RENDERED_BY_JS" in md.replace("\\",""), f"{t:.2f}s engine={((d.get('data') or {}).get('metadata') or {}).get('scrapeEngine')}")

# 3 404 handling
d,t=post("/v2/scrape",{"url":"http://acmerealty.com/nope.html","formats":["markdown"]})
sc=((d.get("data") or {}).get("metadata") or {}).get("statusCode")
check("404 reported", sc==404, f"statusCode={sc} success={d.get('success')}")

# 4 unreachable host: Firecrawl returns success=true with metadata.error set
d,t=post("/v2/scrape",{"url":"http://doesnotexist.invalid/","formats":["markdown"],"timeout":15000})
m=((d.get("data") or {}).get("metadata") or {})
check("bad host reported in metadata.error", bool(m.get("error")) or (not d.get("success")) and bool(d.get("error")), f"{t:.1f}s status={m.get('statusCode')}")

# 5 map (sitemap + links)
d,t=post("/v2/map",{"url":"http://acmerealty.com/"})
links=[l if isinstance(l,str) else l.get("url") for l in (d.get("links") or [])]
check("map finds all 6 pages", len(set(links))>=6, f"{len(set(links))} urls {t:.2f}s")

# 6 crawl
d,_=post("/v2/crawl",{"url":"http://acmerealty.com/","limit":10,"scrapeOptions":{"formats":["markdown"]}})
cid=d.get("id"); t0=time.time(); st={}
while cid and time.time()-t0<180:
    st=get(f"/v2/crawl/{cid}")
    if st.get("status") in ("completed","failed","cancelled"): break
    time.sleep(2)
check("crawl completes", st.get("status")=="completed", f"status={st.get('status')} pages={st.get('completed')}/{st.get('total')} {time.time()-t0:.1f}s")
check("crawl got all 6 pages", (st.get("completed") or 0)>=6)

# 7 search -> scrape (fake SearXNG via mock)
d,t=post("/v2/search",{"query":"acme realty","limit":3,"scrapeOptions":{"formats":["markdown"]}})
web=(d.get("data") or {}).get("web",[])
check("search + scrape results", len(web)>0 and any("markdown" in w for w in web), f"{len(web)} results {t:.2f}s")

# 8 concurrency
urls=[f"http://acmerealty.com/listings/{i%3+1}.html" for i in range(30)]
t0=time.time()
with cf.ThreadPoolExecutor(30) as ex: outs=list(ex.map(lambda u: post("/v2/scrape",{"url":u,"formats":["markdown"]}), urls))
ok=sum(1 for o,_ in outs if "Agent: Priya Shah" in ((o.get("data") or {}).get("markdown") or "")); lat=sorted(t for _,t in outs)
check("30 parallel scrapes", ok==30, f"{ok}/30 ok, total {time.time()-t0:.1f}s, p50 {lat[15]:.2f}s, max {lat[-1]:.2f}s")

# 9 JSON-LD present in raw html
d,_=post("/v2/scrape",{"url":"http://acmerealty.com/","formats":["rawHtml"]})
check("structured data (JSON-LD) available", "RealEstateAgent" in (d.get("data") or {}).get("rawHtml",""))

# 10 real internet scrape
d,t=post("/v2/scrape",{"url":"https://example.com","formats":["markdown"]})
check("real site scrape (example.com)", ((d.get("data") or {}).get("metadata") or {}).get("statusCode")==200 and "This domain is for use in documentation" in ((d.get("data") or {}).get("markdown") or ""), f"{t:.2f}s")
print(f"\n{sum(o for _,o in res)}/{len(res)} passed")
sys.exit(0 if all(o for _,o in res) else 1)
