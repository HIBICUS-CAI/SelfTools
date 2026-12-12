#include "Encoding.h"

#include <algorithm>
#include <cctype>

#include "Matcher.h"

namespace
{
#include "CodePageData.inc"

std::string Lower(std::string s)
{
    for (char& c : s) c = (char)std::tolower((unsigned char)c);
    return s;
}
}  // namespace

Codec::Codec(EncodingId id, const char* name, const uint16_t* single, const uint16_t* dbl, const uint16_t (*canon)[2], size_t canonCount)
    : id_(id), name_(name), single_(single), double_(dbl)
{
    if (id == EncodingId::Utf8) return;
    // 先行バイト・後続バイトの範囲
    for (int b = 0; b < 256; ++b)
    {
        bool lead, trail;
        if (id == EncodingId::ShiftJis)
        {
            lead = (b >= 0x81 && b <= 0x9F) || (b >= 0xE0 && b <= 0xFC);
            trail = (b >= 0x40 && b <= 0x7E) || (b >= 0x80 && b <= 0xFC);
        }
        else
        {
            lead = b >= 0x81 && b <= 0xFE;
            trail = (b >= 0x40 && b <= 0x7E) || (b >= 0x80 && b <= 0xFE);
        }
        cls_[b] = (uint8_t)((lead ? 1 : 0) | (trail ? 2 : 0));
    }
    // 逆引き表
    for (int b = 0; b < 256; ++b)
        if (!Lead((uint8_t)b) && single_[b] != 0xFFFF) all_[single_[b]].push_back((uint16_t)b);
    for (int l = 0x81; l <= 0xFE; ++l)
    {
        if (!Lead((uint8_t)l)) continue;
        for (int t = 0x40; t <= 0xFE; ++t)
        {
            if (!Trail((uint8_t)t)) continue;
            const uint16_t cp = double_[(l - 0x81) * 191 + (t - 0x40)];
            if (cp != 0xFFFF) all_[cp].push_back((uint16_t)(l << 8 | t));
        }
    }
    for (auto& kv : all_)
    {
        std::sort(kv.second.begin(), kv.second.end());
        canon_[kv.first] = kv.second.front();
    }
    for (size_t i = 0; i < canonCount; ++i)
        if (canon[i][0] != 0xFFFF) canon_[canon[i][0]] = canon[i][1];
}

const Codec& Codec::Utf8()
{
    static const Codec c(EncodingId::Utf8, "UTF-8", nullptr, nullptr, nullptr, 0);
    return c;
}

const Codec* Codec::Find(const std::string& name)
{
    static const Codec sjis(EncodingId::ShiftJis, "Shift_JIS", kSjisSingle, kSjisDouble, kSjisCanon, sizeof(kSjisCanon) / sizeof(kSjisCanon[0]));
    static const Codec gbk(EncodingId::Gbk, "GBK", kGbkSingle, kGbkDouble, kGbkCanon, sizeof(kGbkCanon) / sizeof(kGbkCanon[0]));
    const std::string s = Lower(name);
    if (s == "utf-8" || s == "utf8") return &Utf8();
    if (s == "shift_jis" || s == "shift-jis" || s == "sjis" || s == "cp932") return &sjis;
    if (s == "gbk" || s == "cp936" || s == "gb2312") return &gbk;
    return nullptr;
}

bool Codec::IsBoundary(const uint8_t* t, uint64_t n, uint64_t p) const
{
    if (p == 0) return true;
    // p の直前に続く「先行バイトになり得るバイト」の数。その手前は必ず文字の切れ目で、そこから 2 バイトずつ組になる
    uint64_t r = p;
    while (r > 0 && Lead(t[r - 1])) --r;
    if (((p - r) & 1) == 0) return true;
    return !(p < n && Trail(t[p]));  // 奇数なら p-1 は先行バイト。p が後続バイトなら組の途中
}

uint64_t Codec::PrevCharStart(const uint8_t* t, uint64_t n, uint64_t p) const
{
    if (p >= 2 && Lead(t[p - 2]) && Trail(t[p - 1]) && IsBoundary(t, n, p - 2)) return p - 2;
    return p - 1;
}

uint64_t Codec::CountChars(const uint8_t* t, uint64_t n, uint64_t a, uint64_t b) const
{
    uint64_t c = 0;
    for (uint64_t i = a; i < b; i += CharLen(t, n, i)) ++c;
    return c;
}

bool Codec::Encode(char32_t cp, std::string& out) const
{
    const auto it = canon_.find((uint32_t)cp);
    if (it == canon_.end()) return false;
    if (it->second < 0x100)
        out.push_back((char)it->second);
    else
    {
        out.push_back((char)(it->second >> 8));
        out.push_back((char)(it->second & 0xFF));
    }
    return true;
}

void Codec::AllEncodings(char32_t cp, std::vector<std::string>& out) const
{
    const auto it = all_.find((uint32_t)cp);
    if (it == all_.end()) return;
    for (uint16_t code : it->second)
    {
        std::string s;
        if (code < 0x100)
            s.push_back((char)code);
        else
        {
            s.push_back((char)(code >> 8));
            s.push_back((char)(code & 0xFF));
        }
        out.push_back(std::move(s));
    }
}

void Codec::AppendDisplayUtf8(const uint8_t* t, uint64_t n, uint64_t a, uint64_t b, std::string& out) const
{
    static const char kHex[] = "0123456789ABCDEF";
    // 1 バイトあたり最大 4 バイト ("\xHH" / 半角カナ 1 バイト -> UTF-8 3 バイト) なので先に確保して直接書く
    const size_t base = out.size();
    out.resize(base + (size_t)(b - a) * 4);
    char* d = out.data() + base;
    for (uint64_t i = a; i < b;)
    {
        const uint8_t c = t[i];
        if (c < 0x80)
        {
            *d++ = (char)c;  // ASCII (制御文字は表示側でエスケープする)
            ++i;
            continue;
        }
        uint32_t len;
        const char32_t cp = DecodeAt(t, n, i, len);
        if (cp == 0xFFFD || (cp >= 0x80 && cp <= 0x9F))
        {
            // 不正・未定義・C1 制御文字 (CP932 の 0x80 = U+0080 など): 元のバイトを \xHH で示す
            for (uint32_t k = 0; k < len; ++k)
            {
                const uint8_t x = t[i + k];
                *d++ = '\\';
                *d++ = 'x';
                *d++ = kHex[x >> 4];
                *d++ = kHex[x & 15];
            }
        }
        else if (cp < 0x800)
        {
            *d++ = (char)(0xC0 | (cp >> 6));
            *d++ = (char)(0x80 | (cp & 0x3F));
        }
        else
        {
            *d++ = (char)(0xE0 | (cp >> 12));
            *d++ = (char)(0x80 | ((cp >> 6) & 0x3F));
            *d++ = (char)(0x80 | (cp & 0x3F));
        }
        i += len;
    }
    out.resize((size_t)(d - out.data()));
}

uint64_t Codec::LeftWindowStart(const uint8_t* t, uint64_t pos, uint64_t maxBytes) const
{
    const uint64_t w = pos > maxBytes ? pos - maxBytes : 0;
    if (w == 0) return 0;
    // 窓内で最初の「先行バイトになり得ないバイト」の直後は文字の先頭
    for (uint64_t i = w; i < pos; ++i)
        if (!Lead(t[i])) return i + 1;
    // 窓内が全て先行バイトになり得るバイト: pos から 2 バイトずつ遡った位置が文字の先頭
    return pos - ((pos - w) & ~1ull);
}

uint64_t Codec::RightWindowEnd(const uint8_t* t, uint64_t n, uint64_t q, uint64_t maxBytes) const
{
    uint64_t e = q;
    while (e < n && e - q < maxBytes) e += CharLen(t, n, e);
    return e;
}
