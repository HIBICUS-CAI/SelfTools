#!/usr/bin/env python3
"""FastReplacer と ripgrep の検索速度比較。

usage: python3 bench_rg.py <FastReplacer> <rg> <作業フォルダ> [--files 10] [--size-gib 5] [--total-hits 18000000] [--runs 2]

各ファイルは 1 MiB のブロック (日本語+英語の文章、1 行あたり最大 1 件の「東京」) を繰り返したもの。
出力は全てヌルデバイスへ捨てて経過時間を測る (ファイルが RAM より大きい場合はディスク読み込みを含む)。
"""
import argparse
import os
import random
import re
import subprocess
import sys
import time

PAT = "東京"


def make_block(hits_per_block: int) -> bytes:
    rng = random.Random(7)
    words = ["the", "quick", "brown", "fox", "jumps", "over", "lazy", "dog", "日本語", "テキスト", "処理", "速度", "大阪", "京都"]
    lines = []
    size = 0
    limit = (1 << 20) - 200 - hits_per_block * (len(PAT.encode()) + 1)  # 一致を挿入する分を空けておく
    while size < limit:
        n = rng.randint(6, 14)
        ln = " ".join(rng.choice(words) for _ in range(n))
        lines.append(ln)
        size += len(ln.encode()) + 1
    assert PAT not in "".join(lines)
    # 一致を入れる行を選ぶ (1 行 1 件まで)
    idx = rng.sample(range(len(lines)), hits_per_block)
    for i in idx:
        w = lines[i].split(" ")
        w.insert(rng.randrange(len(w) + 1), PAT)
        lines[i] = " ".join(w)
    b = ("\n".join(lines) + "\n").encode()
    if len(b) > (1 << 20):
        raise SystemExit("block too large")
    b += b" " * ((1 << 20) - len(b) - 1) + b"\n"
    assert len(b) == 1 << 20 and b.count(PAT.encode()) == hits_per_block
    return b


def run(cmd, label, runs):
    ts = []
    for _ in range(runs):
        t0 = time.time()
        r = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        ts.append(time.time() - t0)
        if r.returncode not in (0, 1):
            print("  %s: rc=%d %s" % (label, r.returncode, r.stderr.decode("utf-8", "replace")[:300]))
    print("  %-42s %s  (best %.1f s)" % (label, " / ".join("%.1f s" % t for t in ts), min(ts)), flush=True)
    return min(ts)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("fr")
    ap.add_argument("rg")
    ap.add_argument("work")
    ap.add_argument("--files", type=int, default=10)
    ap.add_argument("--size-gib", type=float, default=5)
    ap.add_argument("--total-hits", type=int, default=18_000_000)
    ap.add_argument("--runs", type=int, default=2)
    a = ap.parse_args()

    d = os.path.join(a.work, "bench")
    os.makedirs(d, exist_ok=True)
    blocks = int(a.size_gib * 1024)
    per_block = round(a.total_hits / (a.files * blocks))
    block = make_block(per_block)
    expect = per_block * blocks * a.files
    t0 = time.time()
    for k in range(a.files):
        p = os.path.join(d, "f%02d.txt" % k)
        if os.path.exists(p) and os.path.getsize(p) == blocks << 20:
            continue
        with open(p, "wb") as f:
            for _ in range(blocks):
                f.write(block)
    total = a.files * (blocks << 20)
    print("data: %d files x %.1f GiB = %.1f GiB, hits %d (%d / MiB), generated in %.0f s" %
          (a.files, a.size_gib, total / 2**30, expect, per_block, time.time() - t0), flush=True)

    # 件数の確認 (rg -c / FastReplacer の見出し行)
    r = subprocess.run([a.rg, "-F", "-c", PAT, d], capture_output=True)
    rg_count = sum(int(x.rsplit(b":", 1)[1]) for x in r.stdout.splitlines() if x.strip())
    p = subprocess.Popen([a.fr, d, "-f", PAT, "-c", "-s", "-W", "120"], stdout=subprocess.PIPE)
    fr_count, tail = None, b""
    while True:
        chunk = p.stdout.read(1 << 24)
        if not chunk:
            break
        tail = (tail + chunk)[-4096:]
    p.wait()
    m = re.search(r"/ ([0-9]+) 件 /".encode(), tail)
    fr_count = int(m.group(1)) if m else None
    print("count check: expected %d / rg %d / FastReplacer %s" % (expect, rg_count, fr_count), flush=True)
    if rg_count != expect or fr_count != expect:
        sys.exit("COUNT MISMATCH")

    # ディスクの素の読み込み速度 (参考: 1 ファイルを 16 MiB ずつ順に読む)
    t0 = time.time()
    with open(os.path.join(d, "f00.txt"), "rb", buffering=0) as f:
        while f.read(16 << 20):
            pass
    print("raw sequential read (1 file, python): %.2f GB/s" % ((blocks << 20) / (time.time() - t0) / 1e9), flush=True)

    print("results (%d runs each):" % a.runs, flush=True)
    res = {}
    res["rg -c"] = run([a.rg, "-F", "-c", PAT, d], "rg -c            (件数のみ)", a.runs)
    res["rg -n"] = run([a.rg, "-F", "-n", PAT, d], "rg -n            (一致行を出力)", a.runs)
    res["rg -o -b -n"] = run([a.rg, "-F", "-o", "-b", "-n", PAT, d], "rg -o -b -n      (一致ごと・位置)", a.runs)
    res["fr"] = run([a.fr, d, "-f", PAT, "-c", "-s", "-W", "120"], "FastReplacer -s  (一致ごと・位置+前後文)", a.runs)
    res["fr seq"] = run([a.fr, d, "-f", PAT, "-c", "-s", "-W", "120", "--sequential"], "FastReplacer -s --sequential", a.runs)
    for k, v in res.items():
        print("SUMMARY %-12s %.1f s  %.2f GB/s" % (k, v, total / v / 1e9))


if __name__ == "__main__":
    main()
