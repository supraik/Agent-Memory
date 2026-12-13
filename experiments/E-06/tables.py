"""Print markdown tables from results/*.json (copied into RESULT.md by hand)."""
import json, os
from common import RESULTS

J = lambda n: json.load(open(os.path.join(RESULTS, n)))
f = lambda x: f"{x:.2f}"


def part1():
    b = J("bench_pg.json")
    print(f"\nPart 1 latency, ms, one client, {b['warm']} warm-up + {b['timed']} timed requests per cell\n")
    for kind in ("keyword", "vector"):
        cells = [c for c in b["cells"] if c["kind"] == kind]
        fr = list(dict.fromkeys(c["fraction"] for c in cells))
        vs = list(dict.fromkeys(c["variant"] for c in cells))
        print(f"\n{kind}: median / p95 (mean rows returned)\n")
        print("| variant | " + " | ".join(fr) + " |"); print("|---" * (len(fr) + 1) + "|")
        for v in vs:
            row = []
            for fx in fr:
                c = next(c for c in cells if c["variant"] == v and c["fraction"] == fx)
                row.append(f"{f(c['median'])} / {f(c['p95'])} ({c['mean_rows']:.1f})")
            print(f"| {v} | " + " | ".join(row) + " |")
        if kind == "keyword":
            print("\nkeyword median by word band (ms):\n")
            bands = sorted(cells[0]["per_band_median"])
            print("| variant | fraction | " + " | ".join(bands) + " | mean rows per band |"); print("|---" * (len(bands) + 3) + "|")
            for c in cells:
                print(f"| {c['variant']} | {c['fraction']} | " + " | ".join(f(c['per_band_median'][x]) for x in bands)
                      + " | " + ", ".join(f"{c['per_band_mean_rows'][x]:.1f}" for x in bands) + " |")
    print("\nCTE alone (main tree):\n")
    for d, c in b["cte_alone"].items():
        print(f"| {d} | {c['user']} | {f(c['median'])} | {f(c['p95'])} | {c['n']} |")
    print("\ndocker:", *b["docker"], sep="\n")


def recall():
    r = J("recall.json")
    print(f"\nRecall: pgvector {r['pgvector_version']}, defaults {r['defaults']}, {r['nq']} queries per cell; exact crosscheck "
          f"{sum(x['match'] for x in r['exact_crosscheck'])}/{len(r['exact_crosscheck'])}\n")
    sets = list(dict.fromkeys(c["setting"] for c in r["cells"]))
    for st in sets:
        print(f"\n{st}: mean recall@10 / mean rows returned / queries with 10 rows / plan / median ms\n")
        cells = [c for c in r["cells"] if c["setting"] == st]
        fr = list(dict.fromkeys(c["fraction"] for c in cells))
        print("| variant | " + " | ".join(fr) + " |"); print("|---" * (len(fr) + 1) + "|")
        for v in dict.fromkeys(c["variant"] for c in cells):
            row = []
            for fx in fr:
                c = next(c for c in cells if c["variant"] == v and c["fraction"] == fx)
                row.append(f"{c['mean_recall']:.3f} / {c['mean_rows']:.1f} / {c['queries_with_10_rows']} / {'HNSW' if c['hnsw_in_plan'] else 'exact'} / {c['median_ms']:.1f}")
            print(f"| {v} | " + " | ".join(row) + " |")


def explain():
    for s in J("explain_summary.json"):
        print(f"| {s['kind']} | {s['fraction']} | {s['variant']} | {', '.join(i for i in s['indexes'] if i not in ('users_pkey','memberships_pkey'))} | "
              f"{', '.join(s['seq_scans']) or '-'} | {s['rows_removed_by_filter']} | {s['hnsw_rows_out']} | {s['rows_returned']} | {s['execution_ms']} |")


if __name__ == "__main__":
    import sys
    for p in sys.argv[1:]:
        globals()[p]()
