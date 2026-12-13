import time, statistics as s, httpx
x=httpx.Client()
for port in (8031,8032):
    xs=[]
    for i in range(200):
        a=time.perf_counter(); r=x.get(f"http://localhost:{port}/docs-list",headers={"Authorization":f"Bearer key-{i%200+1}"}); xs.append((time.perf_counter()-a)*1000)
    print(port, "median", round(s.median(xs),2), "p95", round(sorted(xs)[189],2), x.get(f"http://localhost:{port}/stats?reset=true").json())
