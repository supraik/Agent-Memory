import json, sys
dec = json.JSONDecoder()
def strings(x):
    if isinstance(x, str): yield x
    elif isinstance(x, dict):
        for v in x.values(): yield from strings(v)
    elif isinstance(x, list):
        for v in x: yield from strings(v)
found = None
for line in open(sys.argv[1], encoding="utf-8"):
    if '"R01"' not in line and '\\"R01\\"' not in line: continue
    try: o = json.loads(line)
    except Exception: continue
    for s in strings(o):
        i = s.find('{"id":"R01"')
        if i < 0: continue
        j = s.rfind('[', 0, i)
        try:
            arr, _ = dec.raw_decode(s, j)
            if len(arr) >= 10: found = arr
        except Exception as e:
            print("decode fail", e)
cases = found
json.dump(cases, open("cases.json","w",encoding="utf-8"), ensure_ascii=False, indent=1)
print(len(cases), [(c["id"], c["answer"], c["should_flag"]) for c in cases])
