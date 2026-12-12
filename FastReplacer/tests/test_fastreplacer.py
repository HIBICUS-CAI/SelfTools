#!/usr/bin/env python3
"""FastReplacer の結果を Python の素朴な参照実装と突き合わせるランダムテスト。

usage: python3 test_fastreplacer.py <FastReplacer 実行ファイル> [--cases N] [--wine] [--encoding utf-8|sjis|gbk]
"""
import argparse
import bisect
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata


def fold(cp):
    ch = chr(cp)
    f = ch.casefold()
    if len(f) == 1:
        return ord(f)
    lo = ch.lower()
    if len(lo) == 1:
        return ord(lo)
    return cp


def is_word(cp):
    if cp is None or 0xD800 <= cp <= 0xDFFF:
        return False
    cat = unicodedata.category(chr(cp))
    return cat[0] == "L" or cat in ("Mn", "Nd", "Pc")


def eq_cp(a, b, match_case):
    if 0xD800 <= a <= 0xDFFF:
        return False
    if match_case:
        return a == b
    return (a < 0x80) == (b < 0x80) and fold(a) == fold(b)


class Dbcs:
    """Shift_JIS(CP932) / GBK(CP936) の参照実装 (ツールと同じ構造規則: 先行バイト + 後続バイトなら 2 バイト文字)"""

    def __init__(self, tool_name, codec):
        self.tool_name = tool_name
        self.codec = codec
        if codec == "cp932":
            self.lead = lambda b: 0x81 <= b <= 0x9F or 0xE0 <= b <= 0xFC
            self.trail = lambda b: 0x40 <= b <= 0x7E or 0x80 <= b <= 0xFC
            self.single_override = {}
        else:
            self.lead = lambda b: 0x81 <= b <= 0xFE
            self.trail = lambda b: 0x40 <= b <= 0x7E or 0x80 <= b <= 0xFE
            self.single_override = {0x80: 0x20AC}  # Windows CP936 の €

    def unit_cp(self, bs: bytes):
        if len(bs) == 1 and bs[0] in self.single_override:
            return self.single_override[bs[0]]
        if len(bs) == 1 and self.lead(bs[0]):
            return 0xFFFD
        try:
            s = bs.decode(self.codec)
            return ord(s) if len(s) == 1 else 0xFFFD
        except UnicodeDecodeError:
            return 0xFFFD

    def units(self, data: bytes):
        out, i, n = [], 0, len(data)
        while i < n:
            L = 2 if (self.lead(data[i]) and i + 1 < n and self.trail(data[i + 1])) else 1
            out.append((self.unit_cp(data[i:i + L]), i, L))
            i += L
        return out

    def encode(self, s: str):
        """表せなければ None (ツールより保守的: Python で表せるものだけ)"""
        try:
            return s.encode(self.codec)
        except UnicodeEncodeError:
            return None

    def disp(self, data: bytes, a: int, b: int, us=None):
        """[a, b) を表示用文字列に (ツールの変換 + エスケープ規則と同じ)"""
        out = []
        for cp, off, L in (us if us is not None else self.units(data[a:b])):
            raw = data[a + off:a + off + L] if us is None else data[off:off + L]
            if cp == 0xFFFD or 0x80 <= cp <= 0x9F:
                out.append("".join("\\x%02X" % x for x in raw))
            elif cp < 0x20 or cp == 0x7F:
                out.append({9: "\\t", 13: "\\r", 10: "\\n"}.get(cp, "\\x%02X" % cp))
            else:
                out.append(chr(cp))
        return "".join(out)


ENC = None  # None = UTF-8


def units(data: bytes):
    """(cp, byte_offset) の列"""
    if ENC:
        return [(cp, off) for cp, off, _ in ENC.units(data)]
    return units_utf8(data)


def units_utf8(data: bytes):
    """(cp, byte_offset) の列。不正バイトはサロゲートエスケープ。"""
    s = data.decode("utf-8", errors="surrogateescape")
    out, off = [], 0
    for ch in s:
        cp = ord(ch)
        if 0xDC80 <= cp <= 0xDCFF:
            out.append((cp, off))
            off += 1
        else:
            out.append((cp, off))
            off += len(ch.encode("utf-8"))
    assert off == len(data)
    return out


def ref_find(data: bytes, pats, match_case: bool, whole_word: bool):
    """最左一致、同位置なら最長 (同長なら先の番号)。戻り値 [(byte_off, byte_len, pat_idx)]"""
    us = units(data)
    n = len(us)
    cps = [[ord(c) for c in p] for p in pats]
    res = []
    i = 0
    while i < n:
        best = None
        for k, p in enumerate(cps):
            L = len(p)
            if i + L > n:
                continue
            if not all(eq_cp(us[i + j][0], p[j], match_case) for j in range(L)):
                continue
            if whole_word:
                if is_word(p[0]) and i > 0 and is_word(us[i - 1][0]):
                    continue
                if is_word(p[-1]) and i + L < n and is_word(us[i + L][0]):
                    continue
            b = us[i][1]
            e = us[i + L][1] if i + L < n else len(data)
            if best is None or e - b > best[1]:
                best = (b, e - b, k, L)
        if best:
            res.append(best[:3])
            i += best[3]
        else:
            i += 1
    return res


def line_col(data: bytes, pos: int):
    line = data.count(b"\n", 0, pos) + 1
    ls = data.rfind(b"\n", 0, pos) + 1
    if ENC:
        offs = [off for _, off, _ in ENC.units(data)]
        col = bisect.bisect_left(offs, pos) - bisect.bisect_left(offs, ls) + 1
    else:
        col = sum(1 for x in data[ls:pos] if (x & 0xC0) != 0x80) + 1
    return line, col


def ref_replace(data: bytes, matches, rep: bytes):
    out, p = [], 0
    for b, l, _ in matches:
        out.append(data[p:b])
        out.append(rep)
        p = b + l
    out.append(data[p:])
    return b"".join(out)


# ---------------------------------------------------------------------------
PIECES = [
    "a", "A", "aa", "ab", "abab", "the", "The", "THE", "word", "Word_1", "foo", "bar", "Straße", "STRASSE",
    "k", "K", "\u212a", "s", "S", "\u017f", "\u0131", "\u0130", "i", "I",
    "σ", "ς", "Σ", "θ", "ϑ", "Θ", "ϴ", "ι", "\u0345", "Ι", "\u1fbe", "Ω", "ω", "\u2126", "å", "Å", "\u212b",
    "こんにちは", "日本語", "テスト", "東京都", "ａｂｃ", "ＡＢＣ", "😀", "𝐀",
    " ", " ", "  ", "\n", "\r\n", "\t", ".", ",", "-", "_", "1", "23",
]
BAD = [b"\xff", b"\xe3\x81", b"\x80", b"\xf0\x9f\x98", b"\xc0\xaf", b"\xed\xa0\x80"]
# Shift_JIS / GBK 用: 後続バイトが ASCII と同じ値になる文字 (誤一致の検証)、同じ文字の別コード、不正・未定義のバイト列
DBCS_PIECES = {
    "cp932": ["ソ", "表", "能", "十", "ア", "イ", "予", "申", "ポ", "ｱｲｳ", "髙橋", "﨑", "￢", "∪", "Ⅰ", "ⅰ", "ア\\", "@ア[", "ＡＢＣ", "ａｂｃ", "σΣ", "Шш"],
    "gbk": ["乗", "表", "吣", "丂", "丄", "繁體", "简体", "中文", "髙", "ＡＢＣ", "ａｂｃ", "σΣ", "Шш", "@乗[", "\\"],
}
DBCS_RAW = {
    "cp932": [b"\xee\xe0", b"\xfa\x54", b"\x87\x9c", b"\xfa\x4a", b"\xee\xef"],  # 髙(NEC選定) ￢(IBM) ∪(NEC) Ⅰ(IBM) ⅰ(NEC選定)
    "gbk": [],
}
DBCS_BAD = {
    "cp932": [b"\x81", b"\x81\n", b"\x80", b"\xa0", b"\xfd", b"\x85\x40", b"\xfc"],
    "gbk": [b"\xff", b"\x81", b"\x81\n", b"\x80", b"\xa1\x40", b"\xfe"],
}


def rand_text(rng, nbytes):
    parts, size = [], 0
    if ENC:
        pieces = [x for x in PIECES + DBCS_PIECES[ENC.codec] if ENC.encode(x) is not None]
    while size < nbytes:
        if ENC:
            r = rng.random()
            if r < 0.03:
                b = rng.choice(DBCS_BAD[ENC.codec])
            elif r < 0.06 and DBCS_RAW[ENC.codec]:
                b = rng.choice(DBCS_RAW[ENC.codec])
            else:
                b = ENC.encode(rng.choice(pieces))
        elif rng.random() < 0.02:
            b = rng.choice(BAD)
        else:
            b = rng.choice(PIECES).encode("utf-8")
        parts.append(b)
        size += len(b)
    return b"".join(parts)


def text_of(data: bytes) -> str:
    """パターン抽出用の文字列 (不正部分は除く)"""
    if ENC:
        return "".join(chr(cp) for cp, _ in units(data) if cp != 0xFFFD and not (0x80 <= cp <= 0x9F))
    return data.decode("utf-8", errors="replace").replace("\ufffd", "")


def rand_pattern(rng, data: bytes):
    if rng.random() < 0.3:
        src = PIECES + (DBCS_PIECES[ENC.codec] if ENC else [])
        pat = "".join(rng.choice(src) for _ in range(rng.randint(1, 3)))
    else:
        s = text_of(data)
        if not s:
            return "a"
        a = rng.randrange(len(s))
        pat = s[a:a + rng.randint(1, 8)]
        pat = "".join(c.upper() if rng.random() < 0.3 and len(c.upper()) == 1 else c for c in pat)
    pat = pat.replace("\ufffd", "")
    if ENC:
        pat = "".join(c for c in pat if ENC.encode(c) is not None)
    return pat or "a"


def esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")


def disp_escape(bs: bytes) -> str:
    """ツールの表示用エスケープと同じ規則 (制御文字 \\t \\r \\n \\xHH、不正 UTF-8 は \\xHH)"""
    out, i = [], 0
    while i < len(bs):
        b = bs[i]
        if 0x20 <= b < 0x7F:
            out.append(chr(b)); i += 1; continue
        if b >= 0x80:
            for L in (2, 3, 4):
                try:
                    ch = bs[i:i + L].decode("utf-8")
                    if len(ch) == 1:
                        out.append(ch); i += L; break
                except UnicodeDecodeError:
                    pass
            else:
                out.append("\\x%02X" % b); i += 1
            continue
        out.append({9: "\\t", 13: "\\r", 10: "\\n"}.get(b, "\\x%02X" % b)); i += 1
    return "".join(out)


def char_width(c):
    o = ord(c)
    if o == 0x200B or 0x300 <= o <= 0x36F or 0x3099 <= o <= 0x309A or 0xFE00 <= o <= 0xFE0F:
        return 0
    for a, b in ((0x1100, 0x115F), (0x2E80, 0x303E), (0x3041, 0x33FF), (0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xA000, 0xA4CF),
                 (0xAC00, 0xD7A3), (0xF900, 0xFAFF), (0xFE30, 0xFE4F), (0xFF00, 0xFF60), (0xFFE0, 0xFFE6), (0x1F300, 0x1F64F),
                 (0x1F900, 0x1F9FF), (0x20000, 0x3FFFD)):
        if a <= o <= b:
            return 2
    return 1


def check_context(data: bytes, b: int, l: int, raw: str, W: int):
    """レポート 1 行の前後文が正しいか。問題があれば理由を返す"""
    lab = re.match(r"^  L\d+:C\d+  @\d+(?:  #\d+)?  ", raw)
    if not lab:
        return "ラベルの形式"
    rest = raw[lab.end():]
    if "【" not in rest or "】" not in rest:
        return "一致の囲みがない"
    i0 = rest.index("【")
    i1 = rest.rindex("】")
    left, match, right = rest[:i0], rest[i0 + 1:i1], rest[i1 + 1:]
    dsp = (lambda x, y: ENC.disp(data, x, y)) if ENC else (lambda x, y: disp_escape(data[x:y]))
    wm = dsp(b, b + l)
    if match != wm and not (match.endswith("..") and wm.startswith(match[:-2])):
        return "一致部分 %r != %r" % (match, wm)
    ls = data.rfind(b"\n", 0, b) + 1
    before = dsp(ls, b)
    if not before.endswith(left.lstrip(" ")):
        return "左の文脈が行の内容と一致しない"
    le = data.find(b"\n", b + l)
    le = len(data) if le < 0 else le
    if le > b + l and data[le - 1:le] == b"\r" and le < len(data):
        le -= 1
    after = dsp(b + l, le)
    if not after.startswith(right):
        return "右の文脈が行の内容と一致しない"
    w = sum(char_width(c) for c in raw)
    if w > max(W, len(lab.group(0)) + 12) and not match.endswith(".."):
        return "幅 %d > %d" % (w, W)
    return None


REPORT_RE = re.compile(r"^  L(\d+):C(\d+)  @(\d+)(?:  #(\d+))?(  .*)?$")


def run_tool(cmd_prefix, args):
    r = subprocess.run(cmd_prefix + args, capture_output=True)
    return r


def to_tool_path(p, wine):
    if not wine:
        return p
    return "Z:" + p.replace("/", "\\")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("exe")
    ap.add_argument("--cases", type=int, default=300)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--wine", action="store_true")
    ap.add_argument("--encoding", default="utf-8", choices=["utf-8", "sjis", "gbk"])
    a = ap.parse_args()
    global ENC
    if a.encoding == "sjis":
        ENC = Dbcs("sjis", "cp932")
    elif a.encoding == "gbk":
        ENC = Dbcs("gbk", "gbk")
    rng = random.Random(a.seed)
    prefix = (["/usr/lib/wine/wine64", a.exe] if a.wine else [a.exe])
    env_fail = 0
    total_matches = 0
    root = tempfile.mkdtemp(prefix="frtest_")
    try:
        for case in range(a.cases):
            d = os.path.join(root, "c%d" % case)
            os.makedirs(os.path.join(d, "sub"))
            files = {}
            for k in range(rng.randint(1, 5)):
                name = os.path.join(d, ("sub" if k == 2 else ""), "f%d.txt" % k)
                files[name] = rand_text(rng, rng.choice([0, 1, 5, 50, 300, 3000, 40000]))
            for name, data in files.items():
                with open(name, "wb") as f:
                    f.write(data)
            sample = max(files.values(), key=len)
            pats = [rand_pattern(rng, sample) for _ in range(rng.choice([1, 1, 2, 3]))]
            if len(pats) > 1 and rng.random() < 0.6:
                # 同じ位置で競合するパターン (接頭辞 / 延長) を混ぜて最長一致の選択を検証する
                txt = text_of(sample)
                if len(txt) > 4:
                    a0 = rng.randrange(len(txt) - 3)
                    base = txt[a0:a0 + rng.randint(2, 5)]
                    longer = txt[a0:a0 + len(base) + rng.randint(1, 3)]
                    group = [base[:-1] or base, base, longer]
                    rng.shuffle(group)
                    pats[:2] = group[:2] if len(pats) == 2 else group[:3]
            rep = rng.choice([x for x in ["", "X", "置換後", "longer-replacement", "\n", "a", "ソ\\表"] if ENC is None or ENC.encode(x) is not None])
            mc = rng.random() < 0.4
            ww = rng.random() < 0.4
            rec = rng.random() < 0.5
            cx = True  # 前後文は常に出力
            W = rng.choice([300, 300, 60, 40])
            chunk = rng.choice([1, 2, 3, 7, 16, 33, 64, 1000, 1 << 20])
            threads = rng.choice([1, 2, 3, 8])
            io = rng.choice([[], [], ["--sequential"]])
            flags = ["e"] + (["c"] if mc else []) + (["w"] if ww else []) + (["R"] if rec else [])
            rng.shuffle(flags)
            merge = rng.random() < 0.5

            def build(mode_flag, value_opt=None, value=None):
                """オプション列を生成 (まとめ指定・長い形式を混在させる)"""
                fl = flags + [mode_flag] if mode_flag else list(flags)
                args = []
                rest_pats = list(pats)
                if merge:
                    tok = "-" + "".join(fl)
                    vals = []
                    if rng.random() < 0.5:
                        tok += "f"
                        vals.append(esc(rest_pats.pop(0)))
                    if value_opt:
                        tok += value_opt
                        vals.append(value)
                    args += [tok] + vals
                else:
                    args += ["-" + x for x in fl]
                    if value_opt:
                        args += ["-" + value_opt, value]
                for p in rest_pats:
                    args += (["--find=" + esc(p)] if rng.random() < 0.3 else ["-f", esc(p)])
                enc_opt = (["-E", ENC.tool_name] if ENC else (["--encoding=utf-8"] if rng.random() < 0.2 else []))
                return args + ["-t", str(threads), "--chunk-size", str(chunk), "-W", str(W)] + io + enc_opt

            targets = [n for n in files if rec or os.path.dirname(n) == d]
            expect = {n: ref_find(files[n], pats, mc, ww) for n in targets}
            total_matches += sum(len(v) for v in expect.values())
            multi = len(pats) > 1

            # --- 検索 ---
            report = os.path.join(root, "rep%d.txt" % case)
            # -o なし → 標準出力 (非対話なので全件)、-o あり → ファイル
            use_stdout = rng.random() < 0.5
            sargs = build("s") + ([] if use_stdout else ["-o", to_tool_path(report, a.wine)])
            r = run_tool(prefix, [to_tool_path(d, a.wine)] + sargs)
            ctx = "case=%d pats=%r mc=%s ww=%s cx=%s chunk=%d threads=%d io=%s args=%r" % (case, pats, mc, ww, cx, chunk, threads, io, sargs)
            if r.returncode != 0:
                print("FAIL(search rc=%d) %s\n%s" % (r.returncode, ctx, r.stderr.decode("utf-8", "replace")))
                env_fail += 1
                continue
            got, cur = {}, None
            ctxs = {}
            if use_stdout:
                if [x for x in os.listdir(".") if x.startswith("FastReplacer_report_")]:
                    print("FAIL(report file created in stdout mode) %s" % ctx)
                    env_fail += 1
                text = r.stdout.decode("utf-8")
            else:
                with open(report, "rb") as f:
                    text = f.read().decode("utf-8")
            for raw in text.splitlines():
                if raw.startswith("=== "):
                    path = raw[4:raw.rindex("  (")]
                    cur = path.replace("Z:", "").replace("\\", "/") if a.wine else path
                    got[cur] = []
                m = REPORT_RE.match(raw)
                if m:
                    has_ctx = m.group(5) is not None
                    if has_ctx != cx:
                        got[cur].append("context-mismatch")
                    got[cur].append((int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)) if m.group(4) else None))
                    ctxs.setdefault(cur, []).append(raw)
            for n in targets:
                # 前後文: 一致部分・左右の文脈・行の幅を検証
                for (b, l, k), raw in zip(expect[n], ctxs.get(n, [])):
                    bad = check_context(files[n], b, l, raw, W)
                    if bad:
                        print("FAIL(context) %s file=%s off=%d: %s\n  %r" % (ctx, n, b, bad, raw))
                        env_fail += 1
                        break
                exp = [(line_col(files[n], b) + (b, (k + 1) if multi else None)) for b, _, k in expect[n]]
                if got.get(n, []) != exp:
                    print("FAIL(search) %s file=%s\n exp=%s\n got=%s" % (ctx, n, exp[:10], got.get(n, [])[:10]))
                    env_fail += 1
                    break

            # --- 置換 ---
            rargs = build(None, "r", esc(rep))
            r = run_tool(prefix, [to_tool_path(d, a.wine)] + rargs)
            if r.returncode != 0:
                print("FAIL(replace rc=%d) %s\n%s" % (r.returncode, ctx, r.stdout.decode("utf-8", "replace")))
                env_fail += 1
                continue
            for n, data in files.items():
                with open(n, "rb") as f:
                    now = f.read()
                want = ref_replace(data, expect[n], ENC.encode(rep) if ENC else rep.encode("utf-8")) if n in expect else data
                if now != want:
                    print("FAIL(replace) %s file=%s rargs=%r" % (ctx, n, rargs))
                    env_fail += 1
                    break
            leftovers = [x for x in os.listdir(d) if x.endswith(".frtmp")]
            if leftovers:
                print("FAIL(tmp left) %s" % ctx)
                env_fail += 1
            if (case + 1) % 50 == 0:
                print("... %d cases" % (case + 1), flush=True)
    finally:
        shutil.rmtree(root, ignore_errors=True)
    print("RESULT: %s (%d failures / %d cases, %d expected matches, encoding %s)" % ("OK" if env_fail == 0 else "NG", env_fail, a.cases, total_matches, a.encoding))
    sys.exit(1 if env_fail else 0)


if __name__ == "__main__":
    main()
