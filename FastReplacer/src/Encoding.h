#pragma once
#include <cstdint>
#include <string>
#include <unordered_map>
#include <vector>

// 対象ファイルの文字コード。UTF-8 は既存の処理をそのまま使い、ここでは Shift_JIS(CP932) / GBK(CP936) を扱う。
// どちらも 2 バイト文字は「先行バイト + 後続バイト」で、先行バイトの範囲は後続バイトの範囲に含まれる。
// 文字の切れ目は、先行バイトになり得ないバイトの直後から数えれば一意に決まる (IsBoundary)。
enum class EncodingId
{
    Utf8,
    ShiftJis,
    Gbk
};

class Codec
{
public:
    EncodingId Id() const { return id_; }
    const char* Name() const { return name_; }
    bool IsDbcs() const { return id_ != EncodingId::Utf8; }

    bool Lead(uint8_t b) const { return (cls_[b] & 1) != 0; }
    bool Trail(uint8_t b) const { return (cls_[b] & 2) != 0; }
    // i から始まる文字のバイト数 (1 / 2)。先行バイトの次が後続バイトなら 2 バイト文字 (未定義の組も含む)
    uint32_t CharLen(const uint8_t* t, uint64_t n, uint64_t i) const { return (Lead(t[i]) && i + 1 < n && Trail(t[i + 1])) ? 2u : 1u; }
    // i から始まる文字のコードポイント。不正・未定義は U+FFFD (len にバイト数)
    char32_t DecodeAt(const uint8_t* t, uint64_t n, uint64_t i, uint32_t& len) const
    {
        len = CharLen(t, n, i);
        const uint16_t cp = len == 2 ? double_[(t[i] - 0x81) * 191 + (t[i + 1] - 0x40)] : (Lead(t[i]) ? (uint16_t)0xFFFF : single_[t[i]]);
        return cp == 0xFFFF ? (char32_t)0xFFFD : (char32_t)cp;
    }
    // p が文字の先頭か
    bool IsBoundary(const uint8_t* t, uint64_t n, uint64_t p) const;
    // 文字の先頭 p (> 0) の直前の文字の先頭
    uint64_t PrevCharStart(const uint8_t* t, uint64_t n, uint64_t p) const;
    // [a, b) の文字数 (a は文字の先頭)
    uint64_t CountChars(const uint8_t* t, uint64_t n, uint64_t a, uint64_t b) const;

    // 書き込み用の正規のバイト列を out に追加。表せない文字なら false
    bool Encode(char32_t cp, std::string& out) const;
    // cp に復号されるすべてのバイト列 (同じ文字に複数のコードがある場合を含む)
    void AllEncodings(char32_t cp, std::vector<std::string>& out) const;

    // [a, b) (a は文字の先頭) を表示用の UTF-8 に変換して追加。不正・未定義のバイトは "\xHH" の文字列にする
    void AppendDisplayUtf8(const uint8_t* t, uint64_t n, uint64_t a, uint64_t b, std::string& out) const;
    // pos (文字の先頭) より前の最大 maxBytes バイトの範囲で、文字の先頭になる位置
    uint64_t LeftWindowStart(const uint8_t* t, uint64_t pos, uint64_t maxBytes) const;
    // q (文字の先頭) から最大 maxBytes バイトの範囲で、文字の切れ目になる終端
    uint64_t RightWindowEnd(const uint8_t* t, uint64_t n, uint64_t q, uint64_t maxBytes) const;

    // 名前 (utf-8 / shift_jis / gbk と別名、大小文字無視) から取得。不明なら nullptr
    static const Codec* Find(const std::string& name);
    static const Codec& Utf8();

private:
    Codec(EncodingId id, const char* name, const uint16_t* single, const uint16_t* dbl, const uint16_t (*canon)[2], size_t canonCount);

    EncodingId id_;
    const char* name_;
    uint8_t cls_[256] = {};
    const uint16_t* single_ = nullptr;  // 1 バイト文字 -> Unicode (0xFFFF = 不正)
    const uint16_t* double_ = nullptr;  // [(lead - 0x81) * 191 + (trail - 0x40)] -> Unicode (0xFFFF = 未定義)
    std::unordered_map<uint32_t, std::vector<uint16_t>> all_;  // Unicode -> コード (1 バイトは 0x00..0xFF)
    std::unordered_map<uint32_t, uint16_t> canon_;             // Unicode -> 書き込み用のコード
};
