#!/usr/bin/env python3
"""2 つの FastReplacer (変更前 / 変更後) の検索速度を同じ条件で比較する。

usage: python3 ab_bench.py <before.exe> <after.exe> <作業フォルダ> [--runs 3] [--big-files 4] [--big-gib 5]

データ (1 MiB ブロックの繰り返し。通常ブロックは「東京」を約 5,900 件/MiB 含む。100 ブロックに 1 つ "NEEDLE" 入り):
  one  : 3 GiB x 1      (RAM に載る = CPU 側の差を見る)
  many : 512 MiB x 6    (RAM に載る)
  big  : 5 GiB x 4      (RAM を超える = ディスク読みが上限)
検索パターン: zzzzq (一致なし) / NEEDLE (少数) / 東京 (大量。全件を出力)
各条件で before/after を交互に実行し、中央値を比較。検索結果の出力 (見出し行と一致行) が完全に同じことも確認する。
"""
import argparse
import hashlib
import os
import random
import statistics
import subprocess
import sys
import time

JP = "東京"


def make_blocks(hits_per_mib=5900):
    rng = random.Random(3)
    words = ["the", "quick", "brown", "fox", "jumps", "over", "lazy", "dog", "日本語", "テキスト", "処理", "速度", "大阪", "京都"]
    lines, size = [], 0
    limit = (1 << 20) - 400 - hits_per_mib * (len(JP.encode()) + 1)
    while size < limit:
        ln = " ".join(rng.choice(words) for _ in range(rng.randint(5, 12)))
        lines.append(ln)
        size += len(ln.encode()) + 1
    for i in rng.sample(range(len(lines)), min(hits_per_mib, len(lines))):
        w = lines[i].split(" ")
        w.insert(rng.randrange(len(w) + 1), JP)
        lines[i] = " ".join(w)
    b = ("\n".join(lines) + "\n").encode()
    b += b" " * ((1 << 20) - len(b) - 1) + b"\n"
    assert len(b) == 1 << 20 and b"NEEDLE" not in b and b"zzzzq" not in b
    k = b.index(b"brown ")
    return b, b[:k] + b"NEEDLE" + b[k + 6:]


def gen(dirpath, files, mib, base, needle):
    os.makedirs(dirpath, exist_ok=True)
    for f in range(files):
        p = os.path.join(dirpath, "f%02d.txt" % f)
        if os.path.exists(p) and os.path.getsize(p) == mib << 20:
            continue
        with open(p, "wb") as fp:
            for i in range(mib):
                fp.write(needle if i % 100 == 0 else base)


def timed(exe, d, pat):
    t0 = time.time()
    r = subprocess.run([exe, d, "-f", pat, "-c", "-s", "-W", "120"], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    if r.returncode not in (0, 1):
        sys.exit("FAIL rc=%d %s" % (r.returncode, r.stderr[:300]))
    return time.time() - t0


def result_hash(exe, d, pat):
    """出力のうち検索結果 (見出し行・一致行) だけのハッシュと件数"""
    p = subprocess.Popen([exe, d, "-f", pat, "-c", "-s", "-W", "120"], stdout=subprocess.PIPE)
    h, n, rest = hashlib.sha256(), 0, b""
    while True:
        chunk = p.stdout.read(1 << 24)
        if not chunk:
            break
        data = rest + chunk
        lines = data.split(b"\n")
        rest = lines.pop()
        for ln in lines:
            if ln.startswith(b"  L") or ln.startswith(b"=== "):
                h.update(ln + b"\n")
                n += ln.startswith(b"  L")
    p.wait()
    return h.hexdigest(), n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("before")
    ap.add_argument("after")
    ap.add_argument("work")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--big-files", type=int, default=4)
    ap.add_argument("--big-gib", type=int, default=5)
    ap.add_argument("--scale", type=int, default=1, help="動作確認用: サイズを 1/scale にする")
    a = ap.parse_args()

    base, needle = make_blocks()
    sets = [("one", "3GiB x1 (キャッシュ内)", 1, 3072 // a.scale), ("many", "512MiB x6 (キャッシュ内)", 6, 512 // a.scale),
            ("big", "%dGiB x%d (RAM超・ディスク読み)" % (a.big_gib, a.big_files), a.big_files, a.big_gib * 1024 // a.scale)]
    pats = [("zzzzq", "一致なし"), ("NEEDLE", "少数一致"), (JP, "大量一致・全件出力")]
    rows = []
    for key, label, files, mib in sets:
        d = os.path.join(a.work, "ab_" + key)
        t0 = time.time()
        gen(d, files, mib, base, needle)
        print("== %s  (生成 %.0f s)" % (label, time.time() - t0), flush=True)
        for pat, plabel in pats:
            if key == "big" and pat == "NEEDLE":
                continue  # 時間短縮 (ディスク律速で一致なしと同等)
            # 出力内容が前後で同じか
            hb, nb = result_hash(a.before, d, pat)
            ha, na = result_hash(a.after, d, pat)
            same = "同一" if (hb, nb) == (ha, na) else "不一致!"
            if (hb, nb) != (ha, na):
                print("  OUTPUT MISMATCH %s %s: before %d / after %d" % (key, pat, nb, na), flush=True)
            tb, ta = [], []
            for _ in range(a.runs):  # 交互に実行
                tb.append(timed(a.before, d, pat))
                ta.append(timed(a.after, d, pat))
            mb, ma = statistics.median(tb), statistics.median(ta)
            line = "  %-20s 件数 %9d  前 %7.2f s  後 %7.2f s  (後/前 %.2f)  出力 %s   [前 %s / 後 %s]" % (
                plabel, na, mb, ma, ma / mb, same, " ".join("%.2f" % x for x in tb), " ".join("%.2f" % x for x in ta))
            print(line, flush=True)
            rows.append((label, plabel, na, mb, ma, same))
        if key != "big":
            for f in os.listdir(d):  # 容量節約
                os.remove(os.path.join(d, f))
    print("\nSUMMARY")
    for label, plabel, n, mb, ma, same in rows:
        print("  %-28s %-18s %10d 件  前 %7.2f s  後 %7.2f s  後/前 %.2f  出力%s" % (label, plabel, n, mb, ma, ma / mb, same))
    if any(r[5] != "同一" for r in rows):
        sys.exit("OUTPUT MISMATCH")


if __name__ == "__main__":
    main()
