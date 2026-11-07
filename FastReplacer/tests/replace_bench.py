#!/usr/bin/env python3
"""置換の負荷テスト (時間・書き込み速度・ピークメモリ・結果の全バイト照合)。

usage: python3 replace_bench.py <FastReplacer> <作業フォルダ> [--files 5] [--size-gib 3] [--runs 2]

各ファイルは 1 MiB ブロックの繰り返し:
  - 通常ブロック: 「東京」を 352 件含む (3 GiB で約 108 万件/ファイル)
  - 64 ブロックに 1 つ: 同じ長さで "brown " を "NEEDLE" にした目印ブロック
シナリオ:
  light : NEEDLE -> NEEDLF (同じ長さ・一致は 48 件/ファイル。ほぼ全体の書き直しのみ)
  heavy : 東京 -> TOKYO / TOKYO -> 東京 (長さが変わる・約 108 万件/ファイル)
"""
import argparse
import os
import random
import subprocess
import sys
import threading
import time

try:
    import psutil
except ImportError:
    psutil = None

JP = "東京".encode()
EN = b"TOKYO"


def make_blocks():
    rng = random.Random(11)
    words = ["the", "quick", "brown", "fox", "jumps", "over", "lazy", "dog", "日本語", "テキスト", "処理", "速度", "大阪", "京都"]
    hits = 352
    lines, size = [], 0
    limit = (1 << 20) - 400 - hits * (len(JP) + 1)
    while size < limit:
        ln = " ".join(rng.choice(words) for _ in range(rng.randint(6, 14)))
        lines.append(ln)
        size += len(ln.encode()) + 1
    for i in rng.sample(range(len(lines)), hits):
        w = lines[i].split(" ")
        w.insert(rng.randrange(len(w) + 1), "東京")
        lines[i] = " ".join(w)
    b = ("\n".join(lines) + "\n").encode()
    b += b" " * ((1 << 20) - len(b) - 1) + b"\n"
    assert len(b) == 1 << 20 and b.count(JP) == hits and b"NEEDLE" not in b and b"TOKYO" not in b
    k = b.index(b"brown ")
    nb = b[:k] + b"NEEDLE" + b[k + 6:]
    return b, nb


def expected_stream(blocks, base, needle, transform):
    """期待される内容を 1 ブロックずつ返す"""
    tb, tn = transform(base), transform(needle)
    for i in range(blocks):
        yield tn if i % 64 == 0 else tb


def verify(path, blocks, base, needle, transform):
    with open(path, "rb") as f:
        for i, want in enumerate(expected_stream(blocks, base, needle, transform)):
            got = f.read(len(want))
            if got != want:
                return "block %d differs" % i
        if f.read(1):
            return "trailing data"
    return None


def run(cmd):
    t0 = time.time()
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    peak = [0]

    def watch():
        if not psutil:
            return
        try:
            pr = psutil.Process(p.pid)
            while p.poll() is None:
                mi = pr.memory_info()
                peak[0] = max(peak[0], getattr(mi, "peak_wset", 0) or mi.rss)
                time.sleep(0.2)
        except Exception:
            pass

    th = threading.Thread(target=watch)
    th.start()
    out, err = p.communicate()
    th.join()
    dt = time.time() - t0
    if p.returncode != 0:
        print(out.decode("utf-8", "replace")[-2000:], err.decode("utf-8", "replace")[-2000:])
        sys.exit("FAIL rc=%d" % p.returncode)
    summary = [l for l in out.decode("utf-8", "replace").splitlines() if l.startswith("合計")]
    return dt, peak[0], (summary[-1] if summary else "")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("fr")
    ap.add_argument("work")
    ap.add_argument("--files", type=int, default=5)
    ap.add_argument("--size-gib", type=float, default=3)
    ap.add_argument("--runs", type=int, default=2)
    a = ap.parse_args()

    d = os.path.join(a.work, "rbench")
    os.makedirs(d, exist_ok=True)
    blocks = int(a.size_gib * 1024)
    base, needle = make_blocks()
    t0 = time.time()
    paths = []
    for k in range(a.files):
        p = os.path.join(d, "f%02d.txt" % k)
        paths.append(p)
        with open(p, "wb") as f:
            for i in range(blocks):
                f.write(needle if i % 64 == 0 else base)
    total = a.files * (blocks << 20)
    hits_heavy = a.files * blocks * 352
    hits_light = a.files * ((blocks + 63) // 64)
    gen = time.time() - t0
    print("data: %d files x %.1f GiB = %.1f GiB (written in %.0f s = %.2f GB/s), heavy hits %d, light hits %d" %
          (a.files, a.size_gib, total / 2**30, gen, total / gen / 1e9, hits_heavy, hits_light), flush=True)
    if not psutil:
        print("(psutil が無いためピークメモリは測定しない)")

    ident = lambda x: x
    light_fwd = lambda x: x.replace(b"NEEDLE", b"NEEDLF")
    heavy_fwd = lambda x: x.replace(JP, EN)

    def scenario(name, fwd_args, back_args, fwd_transform, seq):
        extra = ["--sequential"] if seq else []
        times = []
        for r in range(a.runs):
            dt, peak, summ = run([a.fr, d] + fwd_args + extra)
            if r == 0:
                for p in paths:
                    bad = verify(p, blocks, base, needle, fwd_transform)
                    if bad:
                        sys.exit("FAIL verify %s %s: %s" % (name, p, bad))
            times.append(dt)
            print("  %-34s run%d fwd  %6.1f s  %.2f GB/s  peak %s  | %s" %
                  (name + (" --sequential" if seq else ""), r + 1, dt, total / dt / 1e9,
                   ("%.0f MiB" % (peak / 2**20)) if peak else "-", summ), flush=True)
            dt2, peak2, summ2 = run([a.fr, d] + back_args + extra)
            times.append(dt2)
            print("  %-34s run%d back %6.1f s  %.2f GB/s  peak %s  | %s" %
                  (name + (" --sequential" if seq else ""), r + 1, dt2, total / dt2 / 1e9,
                   ("%.0f MiB" % (peak2 / 2**20)) if peak2 else "-", summ2), flush=True)
        for p in paths:  # 往復後は元に戻っているはず
            bad = verify(p, blocks, base, needle, ident)
            if bad:
                sys.exit("FAIL verify (round trip) %s %s: %s" % (name, p, bad))
        return min(times)

    print("results:", flush=True)
    res = {}
    res["light"] = scenario("light (NEEDLE, 少数)", ["-c", "-f", "NEEDLE", "-r", "NEEDLF"], ["-c", "-f", "NEEDLF", "-r", "NEEDLE"], light_fwd, False)
    res["light seq"] = scenario("light (NEEDLE, 少数)", ["-c", "-f", "NEEDLE", "-r", "NEEDLF"], ["-c", "-f", "NEEDLF", "-r", "NEEDLE"], light_fwd, True)
    res["heavy"] = scenario("heavy (東京<->TOKYO, 大量)", ["-c", "-f", "東京", "-r", "TOKYO"], ["-c", "-f", "TOKYO", "-r", "東京"], heavy_fwd, False)
    res["heavy seq"] = scenario("heavy (東京<->TOKYO, 大量)", ["-c", "-f", "東京", "-r", "TOKYO"], ["-c", "-f", "TOKYO", "-r", "東京"], heavy_fwd, True)
    if [x for x in os.listdir(d) if x.endswith(".frtmp")]:
        sys.exit("FAIL: .frtmp left")
    for k, v in res.items():
        print("SUMMARY %-10s best %.1f s  %.2f GB/s (read+write each %.1f GiB)" % (k, v, total / v / 1e9, total / 2**30))
    print("REPLACE BENCH RESULT: OK (all outputs verified byte-by-byte)")


if __name__ == "__main__":
    main()
