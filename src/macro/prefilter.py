"""F01-P04..P08: 0-Token 3-Stage Deterministic Telegram Prefilter & Deduplicator.

Stage 1 (F01-P04/P05): Strict ordered text normalization + ad regex + short-text filter.
Stage 2 (F01-P06/P07): 4h rolling window SHA256 + 64-bit SimHash (Hamming <= 6) +
                       numeric entity signature dedup with cross-channel corroboration &
                       impact elevation (3 -> 4 when corroboration_count hits 4).
Stage 3 (F01-P08): Clock-driven token bucket rate limiter + emergency quota (10/min) for
                   hard macro keywords & tier1_wire channels.
"""

from __future__ import annotations

import hashlib
import re
import time
import unicodedata
from collections import OrderedDict, deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

from src.core.clock import Clock, SystemClock
from src.core.config import TelegramChannelsConfig
from src.core.events import RawTelegramMessageEvent
from src.macro.models import PrefilterDecision, RawMessageRecord
from src.macro.store import MacroRepository

UTC = timezone.utc

# Ordered Level 1 normalization regexes (DD-F01 F01-P04)
_URL_RE = re.compile(r"(?i)\b(?:https?://\S+|t\.me/\S+|www\.\S+)")
_WIRE_PREFIX_RE = re.compile(r"^(?:【[^】]{2,16}】|(?:重要|快讯|突发|重磅)\s*)\s*")
_VIA_SUFFIX_RE = re.compile(r"(?i)\bVia\s+@\w+")
_LEADING_TIMESTAMP_RE = re.compile(r"^(?:(?:重要|快讯|突发|重磅)\s*)?\d{1,2}-\d{1,2}\s+\d{1,2}:\d{2}(?::\d{2})?\s*")
_TRAILING_WIRE_TAG_RE = re.compile(r"\s*\([a-zA-Z]\)\s*$")
_MULTI_WS_RE = re.compile(r"\s+")

# Traditional -> Simplified mapping for high-frequency financial/macro characters
_TRAD_TO_SIMP_TABLE = str.maketrans(
    {
        "財": "财",
        "報": "报",
        "關": "关",
        "稅": "税",
        "聯": "联",
        "準": "准",
        "會": "会",
        "農": "农",
        "債": "债",
        "億": "亿",
        "萬": "万",
        "輝": "辉",
        "達": "达",
        "標": "标",
        "納": "纳",
        "瓊": "琼",
        "漲": "涨",
        "跌": "跌",
        "預": "预",
        "產": "产",
        "業": "业",
        "經": "经",
        "濟": "济",
        "銀": "银",
        "價": "价",
        "開": "开",
        "盤": "盘",
        "後": "后",
        "國": "国",
        "際": "际",
        "資": "资",
        "訊": "讯",
        "網": "网",
        "股": "股",
        "市": "市",
        "場": "场",
        "點": "点",
        "數": "数",
        "據": "据",
        "錄": "录",
        "評": "评",
        "調": "调",
        "營": "营",
        "收": "收",
        "積": "积",
        "訂": "订",
        "單": "单",
        "創": "创",
        "宣": "宣",
        "佈": "布",
        "碼": "码",
        "統": "统",
        "計": "计",
        "顯": "显",
        "鮑": "鲍",
        "爾": "尔",
        "歐": "欧",
        "亞": "亚",
        "斷": "断",
        "體": "体",
        "軟": "软",
        "蘋": "苹",
        "衝": "冲",
        "擊": "击",
        "擴": "扩",
        "張": "张",
        "緩": "缓",
        "應": "应",
        "買": "买",
        "賣": "卖",
        "煉": "炼",
        "維": "维",
        "壓": "压",
        "縮": "缩",
        "減": "减",
        "轉": "转",
        "質": "质",
        "動": "动",
        "變": "变",
        "異": "异",
        "與": "与",
        "為": "为",
        "這": "这",
        "來": "来",
        "對": "对",
        "於": "于",
        "將": "将",
        "並": "并",
        "從": "从",
        "時": "时",
        "間": "间",
        "進": "进",
        "發": "发",
        "貨": "货",
        "廠": "厂",
        "機": "机",
        "電": "电",
        "腦": "脑",
        "無": "无",
        "總": "总",
        "執": "执",
        "長": "长",
        "設": "设",
        "備": "备",
        "銷": "销",
        "額": "额",
        "遠": "远",
        "擊": "击",
        "敗": "败",
        "識": "识",
        "飆": "飙",
        "壓": "压",
        "擬": "拟",
        "徵": "征",
        "恐": "恐",
        "終": "终",
        "翻": "翻",
        "紅": "红",
        "負": "负",
        "觀": "观",
        "核": "核",
        "風": "风",
        "險": "险",
        "氣": "气",
        "勢": "势",
        "優": "优",
        "實": "实",
        "務": "务",
        "運": "运",
        "轉": "转",
        "過": "过",
        "簡": "简",
        "個": "个",
        "兩": "两",
        "該": "该",
        "說": "说",
        "稱": "称",
        "讓": "让",
        "給": "给",
        "還": "还",
        "沒": "没",
        "們": "们",
        "這": "这",
        "裡": "里",
        "會": "会",
        "當": "当",
    }
)


def to_simplified_approx(text: str) -> str:
    """Lightweight 0-dependency Traditional-to-Simplified normalizer for cross-channel matching."""
    out = text.translate(_TRAD_TO_SIMP_TABLE)
    # Multi-character financial alias normalization
    out = (
        out.replace("联准会", "美联储")
        .replace("辉达", "英伟达")
        .replace("通膨", "通胀")
        .replace("殖利率", "收益率")
        .replace("那斯达克", "纳斯达克")
        .replace("升息", "加息")
    )
    return out


# Canonical macro & US equity entity dictionary (for Level 2 `entity_sig`)
_ENTITY_ALIASES: tuple[tuple[str, str], ...] = (
    ("CORE CPI", "CPI"),
    ("CPI", "CPI"),
    ("CORE PCE", "PCE"),
    ("PCE", "PCE"),
    ("PPI", "PPI"),
    ("NONFARM", "NFP"),
    ("NON-FARM", "NFP"),
    ("NFP", "NFP"),
    ("非农", "NFP"),
    ("FOMC", "FOMC"),
    ("美联储", "FED"),
    ("FED", "FED"),
    ("POWELL", "POWELL"),
    ("鲍威尔", "POWELL"),
    ("GDP", "GDP"),
    ("OPEC+", "OPEC"),
    ("OPEC", "OPEC"),
    ("关税", "TARIFF"),
    ("TARIFF", "TARIFF"),
    ("美债", "UST"),
    ("10Y", "UST"),
    ("NVDA", "NVDA"),
    ("NVIDIA", "NVDA"),
    ("英伟达", "NVDA"),
    ("AAPL", "AAPL"),
    ("APPLE", "AAPL"),
    ("苹果", "AAPL"),
    ("MSFT", "MSFT"),
    ("MICROSOFT", "MSFT"),
    ("微软", "MSFT"),
    ("META", "META"),
    ("AMZN", "AMZN"),
    ("AMAZON", "AMZN"),
    ("亚马逊", "AMZN"),
    ("GOOGL", "GOOGL"),
    ("GOOGLE", "GOOGL"),
    ("谷歌", "GOOGL"),
    ("TSLA", "TSLA"),
    ("TESLA", "TSLA"),
    ("特斯拉", "TSLA"),
    ("AMD", "AMD"),
    ("AVGO", "AVGO"),
    ("BROADCOM", "AVGO"),
    ("博通", "AVGO"),
    ("PLTR", "PLTR"),
    ("PALANTIR", "PLTR"),
    ("ORCL", "ORCL"),
    ("ORACLE", "ORCL"),
    ("甲骨文", "ORCL"),
    ("SPCX", "SPCX"),
    ("SPACEX", "SPCX"),
    ("ANTHROPIC", "ANT"),
    ("NBIS", "NBIS"),
    ("NEBIUS", "NBIS"),
    ("CRWV", "CRWV"),
    ("COREWEAVE", "CRWV"),
    ("SPY", "SPY"),
    ("标普", "SPY"),
    ("S&P", "SPY"),
    ("QQQ", "QQQ"),
    ("纳斯达克", "QQQ"),
    ("NASDAQ", "QQQ"),
    ("SMH", "SMH"),
    ("费城半导体", "SMH"),
    ("VIX", "VIX"),
    ("恐慌指数", "VIX"),
    ("DELL", "DELL"),
    ("戴尔", "DELL"),
)

_NUM_TOKEN_RE = re.compile(r"[+-]?\d+(?:\.\d+)?(?:\s*(?:%|bps|bp|B|M|万|亿))?", re.I)
_DATE_OR_QUARTER_RE = re.compile(
    r"(?i)\bQ[1-4]\b|\b\d{4}年(?:\d{1,2}月)?(?:\d{1,2}日)?|\d{1,2}月(?:\d{1,2}日)?|\b\d{1,2}/\d{1,2}\b|\b\d{1,2}:\d{2}\b"
)
_LATIN_WORD_RE = re.compile(r"[a-z0-9][a-z0-9.%+-]*")
_CJK_SEQ_RE = re.compile(r"[\u4e00-\u9fff]+")


def _strip_non_text_emoji(text: str) -> str:
    """Keep letters, digits, CJK ideographs, standard punctuation/symbols; strip pictographs/emojis."""
    out_chars: list[str] = []
    for ch in text:
        cp = ord(ch)
        if (
            0x1F300 <= cp <= 0x1FAFF
            or 0x2600 <= cp <= 0x27BF
            or 0xFE00 <= cp <= 0xFE0F
            or cp == 0x200D
        ):
            continue
        cat = unicodedata.category(ch)
        if cat in ("So", "Cs", "Co", "Cf"):
            continue
        out_chars.append(ch)
    return "".join(out_chars)


def normalize_telegram_text(raw_text: str) -> str:
    """F01-P04 strict ordered Level-1 text normalization pipeline."""
    # 1. Remove HTTP/HTTPS and t.me links
    text = _URL_RE.sub(" ", raw_text)
    # 2. Remove wire attribution prefixes/suffixes (strict DD-F01 pattern + wire timestamp/tag)
    text = _LEADING_TIMESTAMP_RE.sub("", text.strip())
    text = _WIRE_PREFIX_RE.sub("", text)
    text = _VIA_SUFFIX_RE.sub(" ", text)
    text = _TRAILING_WIRE_TAG_RE.sub("", text)
    # Strip inline Telegram hashtag markers (`#英伟达` -> `英伟达`) while keeping text intact
    text = re.sub(r"#(?=[\w\u4e00-\u9fff])", "", text)
    # 3. Unicode NFKC + strip non-text emoji symbols
    text = unicodedata.normalize("NFKC", text)
    text = _strip_non_text_emoji(text)
    # 4. Collapse whitespace & strip
    return _MULTI_WS_RE.sub(" ", text).strip()


def compute_content_sha256(normalized_text: str) -> str:
    canon = to_simplified_approx(normalized_text).lower()
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


def compute_simhash_64(normalized_text: str) -> int:
    """Compute signed 64-bit SimHash over mixed Chinese 2-grams and English word tokens."""
    canon = to_simplified_approx(normalized_text).lower()
    tokens: list[str] = []
    tokens.extend(_LATIN_WORD_RE.findall(canon))
    for seg in _CJK_SEQ_RE.findall(canon):
        if len(seg) == 1:
            tokens.append(seg)
        else:
            for i in range(len(seg) - 1):
                tokens.append(seg[i : i + 2])

    if not tokens:
        return 0

    weights = [0] * 64
    for tok in tokens:
        digest = hashlib.md5(tok.encode("utf-8")).digest()
        h64 = int.from_bytes(digest[:8], "big", signed=False)
        for bit in range(64):
            if (h64 >> bit) & 1:
                weights[bit] += 1
            else:
                weights[bit] -= 1

    unsigned_val = 0
    for bit in range(64):
        if weights[bit] > 0:
            unsigned_val |= 1 << bit

    # Convert to signed 64-bit integer safe for PostgreSQL BIGINT
    if unsigned_val >= (1 << 63):
        return unsigned_val - (1 << 64)
    return unsigned_val


def simhash_hamming_distance(a: int, b: int) -> int:
    mask = (1 << 64) - 1
    return ((a ^ b) & mask).bit_count()


_NUM_SPLIT_RE = re.compile(r"^([+-]?\d+(?:\.\d+)?)(.*)$")


def _canonicalize_num_token(raw: str) -> str:
    cleaned = re.sub(r"\s+", "", raw).lower()
    m = _NUM_SPLIT_RE.match(cleaned)
    if not m:
        return cleaned
    num_str, unit = m.group(1), m.group(2)
    if "." in num_str:
        num_str = num_str.rstrip("0").rstrip(".")
    return f"{num_str}{unit}"


def extract_entity_signature(normalized_text: str) -> Optional[str]:
    """Extract canonical `entity_sig` (e.g. `CPI|3.1%|3.4%`) if >=1 entity and >=1 numeric value."""
    canon_upper = to_simplified_approx(normalized_text).upper()
    entities: set[str] = set()
    for needle, canonical in _ENTITY_ALIASES:
        if needle.isascii():
            # Word boundary match for ASCII tickers/macros so 'FED' doesn't match 'FEDERATED'
            if re.search(rf"(?<![A-Z0-9]){re.escape(needle)}(?![A-Z0-9])", canon_upper):
                entities.add(canonical)
        else:
            if needle in canon_upper:
                entities.add(canonical)

    if not entities:
        return None

    stripped_dates = _DATE_OR_QUARTER_RE.sub(" ", canon_upper)
    nums: set[str] = set()
    for match in _NUM_TOKEN_RE.findall(stripped_dates):
        cleaned_num = _canonicalize_num_token(match)
        # Ignore bare 4-digit calendar years (2020..2035) as standalone numeric signatures
        if cleaned_num.isdigit() and 2020 <= int(cleaned_num) <= 2035:
            continue
        nums.add(cleaned_num)

    if not nums:
        return None

    parts = sorted(entities) + sorted(nums)
    return "|".join(parts)


def _entity_sigs_match(sig_a: Optional[str], sig_b: Optional[str]) -> bool:
    """Exact match OR cross-wire subset match when sharing >=1 macro entity and >=2 numeric prints."""
    if not sig_a or not sig_b:
        return False
    if sig_a == sig_b:
        return True
    parts_a = sig_a.split("|")
    parts_b = sig_b.split("|")
    ents_a = {p for p in parts_a if p.isupper() and p.isalpha()}
    ents_b = {p for p in parts_b if p.isupper() and p.isalpha()}
    nums_a = {p for p in parts_a if p not in ents_a}
    nums_b = {p for p in parts_b if p not in ents_b}
    if not (ents_a & ents_b):
        return False
    shared_nums = nums_a & nums_b
    return len(shared_nums) >= 2 and (shared_nums == nums_a or shared_nums == nums_b or len(shared_nums) >= 3)


@dataclass
class _WindowEntry:
    raw_id: int
    content_sha256: str
    simhash_64: int
    entity_sig: Optional[str]
    created_at_utc: datetime
    macro_event_id: Optional[int] = None


class TokenBucketRateLimiter:
    """Deterministic Clock-driven Level-3 token bucket with emergency quota (DD-F01 F01-P08)."""

    def __init__(
        self,
        capacity_per_min: int,
        clock: Clock,
        emergency_quota_per_min: int = 10,
    ):
        self._capacity = float(max(1, capacity_per_min))
        self._refill_per_sec = self._capacity / 60.0
        self._clock = clock
        self._tokens = self._capacity
        self._last_refill = clock.now_utc()
        self._emergency_cap = max(1, emergency_quota_per_min)
        self._emergency_timestamps: deque[datetime] = deque()

    def _refill(self, now: datetime) -> None:
        elapsed = max(0.0, (now - self._last_refill).total_seconds())
        if elapsed > 0:
            self._tokens = min(self._capacity, self._tokens + elapsed * self._refill_per_sec)
            self._last_refill = now
        cutoff = now - timedelta(seconds=60)
        while self._emergency_timestamps and self._emergency_timestamps[0] <= cutoff:
            self._emergency_timestamps.popleft()

    def acquire(self, is_priority: bool) -> tuple[bool, bool]:
        """Try to consume 1 token. Returns `(allowed, used_emergency_quota)`."""
        now = self._clock.now_utc()
        self._refill(now)
        if self._tokens >= 1.0:
            self._tokens -= 1.0
            return True, False
        if is_priority and len(self._emergency_timestamps) < self._emergency_cap:
            self._emergency_timestamps.append(now)
            return True, True
        return False, False


class TelegramPrefilter:
    """0-Token 3-stage deterministic filter & cross-channel deduplicator (F01-P04..P08)."""

    MAX_WINDOW_LRU = 5000

    def __init__(
        self,
        config: TelegramChannelsConfig,
        repo: MacroRepository,
        clock: Optional[Clock] = None,
    ):
        self._config = config
        self._gs = config.global_settings
        self._repo = repo
        self._clock = clock or SystemClock()

        self._ad_patterns = [re.compile(p) for p in self._gs.ad_block_patterns]
        self._hard_keywords = [to_simplified_approx(k).lower() for k in self._gs.hard_macro_keywords]
        self._channel_tiers = {c.id: c.tier for c in config.channels}

        self._window: OrderedDict[int, _WindowEntry] = OrderedDict()
        self._rate_limiter = TokenBucketRateLimiter(
            capacity_per_min=self._gs.max_messages_per_minute_llm,
            clock=self._clock,
            emergency_quota_per_min=10,
        )

    async def warm_start(self) -> int:
        """Rebuild the 4-hour in-memory fingerprint LRU cache from TBL-02 on startup."""
        cutoff = self._clock.now_utc() - timedelta(hours=self._gs.dedup_window_hours)
        rows = await self._repo.list_recent_passed_raw_messages(
            since_utc=cutoff, limit=self.MAX_WINDOW_LRU
        )
        self._window.clear()
        for raw_rec, event_id in rows:
            if raw_rec.id is not None:
                self._insert_window_entry(
                    _WindowEntry(
                        raw_id=raw_rec.id,
                        content_sha256=raw_rec.content_sha256,
                        simhash_64=raw_rec.simhash_64,
                        entity_sig=raw_rec.entity_sig,
                        created_at_utc=raw_rec.created_at_utc,
                        macro_event_id=event_id,
                    )
                )
        return len(self._window)

    def bind_event_id(self, raw_id: int, macro_event_id: int) -> None:
        """Bind a newly persisted TBL-03 `macro_event_id` to its originating window entry."""
        entry = self._window.get(raw_id)
        if entry is not None:
            entry.macro_event_id = macro_event_id

    async def record_injection_drop(self, event: RawTelegramMessageEvent) -> PrefilterDecision:
        """Persist suspected prompt injection directly as DROPPED_INJECTION without touching window/bucket."""
        t0 = time.perf_counter()
        now_utc = self._clock.now_utc()
        normalized = normalize_telegram_text(event.text)
        sha256_hex = compute_content_sha256(normalized)
        simhash_val = compute_simhash_64(normalized)
        entity_sig = extract_entity_signature(normalized)
        raw_id = await self._repo.insert_raw_message(
            RawMessageRecord(
                channel_id=event.channel_id,
                channel_alias=event.channel_alias,
                message_id=event.message_id,
                published_at_utc=event.published_at_utc,
                raw_text=event.text,
                normalized_text=normalized,
                content_sha256=sha256_hex,
                simhash_64=simhash_val,
                entity_sig=entity_sig,
                filter_status="DROPPED_INJECTION",
                created_at_utc=now_utc,
            )
        )
        return PrefilterDecision(
            raw_record_id=raw_id,
            filter_status="DROPPED_INJECTION",
            normalized_text=normalized,
            content_sha256=sha256_hex,
            simhash_64=simhash_val,
            entity_sig=entity_sig,
            match_reason="STATIC_INJECTION_GUARD",
            latency_ms=(time.perf_counter() - t0) * 1000.0,
        )

    def _evict_expired_window(self, now_utc: datetime) -> None:
        cutoff = now_utc - timedelta(hours=self._gs.dedup_window_hours)
        while self._window:
            first_key = next(iter(self._window))
            if self._window[first_key].created_at_utc < cutoff:
                self._window.popitem(last=False)
            else:
                break

    def _insert_window_entry(self, entry: _WindowEntry) -> None:
        self._window[entry.raw_id] = entry
        self._window.move_to_end(entry.raw_id)
        while len(self._window) > self.MAX_WINDOW_LRU:
            self._window.popitem(last=False)

    def _is_ad(self, raw_text: str, normalized_text: str) -> bool:
        for pat in self._ad_patterns:
            if pat.search(raw_text) or pat.search(normalized_text):
                return True
        return False

    def _matches_hard_macro_keyword(self, normalized_text: str) -> bool:
        low = to_simplified_approx(normalized_text).lower()
        return any(kw in low for kw in self._hard_keywords)

    def _find_window_duplicate(
        self,
        sha256_hex: str,
        simhash_val: int,
        entity_sig: Optional[str],
    ) -> tuple[Optional[_WindowEntry], Optional[str]]:
        """Decision Table R1..R4 (DD-F01 F01-P06)."""
        threshold = self._gs.simhash_hamming_threshold
        # Iterate newest-first for freshest event association
        for entry in reversed(self._window.values()):
            if entry.content_sha256 == sha256_hex:
                return entry, "R1_EXACT_SHA256"
            if simhash_hamming_distance(entry.simhash_64, simhash_val) <= threshold:
                return entry, "R2_SIMHASH"
            if _entity_sigs_match(entry.entity_sig, entity_sig):
                return entry, "R3_ENTITY_SIG"
        return None, None

    async def process(self, event: RawTelegramMessageEvent) -> PrefilterDecision:
        """Run full 0-Token 3-stage filter on one incoming `EV-001` message."""
        t0 = time.perf_counter()
        now_utc = self._clock.now_utc()
        self._evict_expired_window(now_utc)

        normalized = normalize_telegram_text(event.text)
        sha256_hex = compute_content_sha256(normalized)
        simhash_val = compute_simhash_64(normalized)
        entity_sig = extract_entity_signature(normalized)

        def _make_record(
            status: str, merged_event_id: Optional[int] = None
        ) -> RawMessageRecord:
            return RawMessageRecord(
                channel_id=event.channel_id,
                channel_alias=event.channel_alias,
                message_id=event.message_id,
                published_at_utc=event.published_at_utc,
                raw_text=event.text,
                normalized_text=normalized,
                content_sha256=sha256_hex,
                simhash_64=simhash_val,
                entity_sig=entity_sig,
                filter_status=status,  # type: ignore[arg-type]
                merged_into_event_id=merged_event_id,
                created_at_utc=now_utc,
            )

        # --- Level 1: Ad & Low-Quality Short Text Filter (F01-P05) ---
        if self._is_ad(event.text, normalized):
            raw_id = await self._repo.insert_raw_message(_make_record("DROPPED_AD"))
            return PrefilterDecision(
                raw_record_id=raw_id,
                filter_status="DROPPED_AD",
                normalized_text=normalized,
                content_sha256=sha256_hex,
                simhash_64=simhash_val,
                entity_sig=entity_sig,
                match_reason="L1_AD_PATTERN",
                latency_ms=(time.perf_counter() - t0) * 1000.0,
            )

        if len(normalized) < self._gs.min_text_length:
            raw_id = await self._repo.insert_raw_message(_make_record("DROPPED_IRRELEVANT"))
            return PrefilterDecision(
                raw_record_id=raw_id,
                filter_status="DROPPED_IRRELEVANT",
                normalized_text=normalized,
                content_sha256=sha256_hex,
                simhash_64=simhash_val,
                entity_sig=entity_sig,
                match_reason=f"L1_TOO_SHORT({len(normalized)}<{self._gs.min_text_length})",
                latency_ms=(time.perf_counter() - t0) * 1000.0,
            )

        # --- Level 2: 4-Hour Window Triple-Fingerprint Dedup & Corroboration (F01-P06/P07) ---
        dup_entry, dup_reason = self._find_window_duplicate(sha256_hex, simhash_val, entity_sig)
        if dup_entry is not None:
            elevated_event_id: Optional[int] = None
            target_eid = dup_entry.macro_event_id
            if target_eid is not None:
                raw_id, updated_ev, elevated = await self._repo.merge_duplicate_and_corroborate(
                    raw_record=_make_record("MERGED_DUP", merged_event_id=target_eid),
                    target_event_id=target_eid,
                    channel_weight=event.channel_weight,
                )
                if elevated and updated_ev is not None:
                    elevated_event_id = updated_ev.id
            else:
                raw_id = await self._repo.insert_raw_message(_make_record("MERGED_DUP"))

            return PrefilterDecision(
                raw_record_id=raw_id,
                filter_status="MERGED_DUP",
                normalized_text=normalized,
                content_sha256=sha256_hex,
                simhash_64=simhash_val,
                entity_sig=entity_sig,
                merged_into_event_id=target_eid,
                match_reason=dup_reason,
                elevated_event_id=elevated_event_id,
                latency_ms=(time.perf_counter() - t0) * 1000.0,
            )

        # --- Level 3: Token Bucket Rate Limiter & Storm Priority (F01-P08) ---
        is_hard_kw = self._matches_hard_macro_keyword(normalized)
        ch_tier = self._channel_tiers.get(event.channel_id)
        # Only hard-macro keywords or low-volume research channels consume emergency storm quota;
        # high-volume tier1_wire chatter without macro keywords must NOT starve research/alpha channels.
        is_priority = is_hard_kw or (ch_tier == "tier2_research")
        allowed, used_emergency = self._rate_limiter.acquire(is_priority=is_priority)

        if not allowed:
            raw_id = await self._repo.insert_raw_message(_make_record("DROPPED_RATE_LIMIT"))
            return PrefilterDecision(
                raw_record_id=raw_id,
                filter_status="DROPPED_RATE_LIMIT",
                normalized_text=normalized,
                content_sha256=sha256_hex,
                simhash_64=simhash_val,
                entity_sig=entity_sig,
                match_reason="L3_RATE_LIMIT",
                latency_ms=(time.perf_counter() - t0) * 1000.0,
            )

        # Passed all 3 stages -> persist TBL-02 (PASSED) and register in 4h dedup window
        raw_id = await self._repo.insert_raw_message(_make_record("PASSED"))
        if raw_id is None:
            # Exact (channel_id, message_id) already ingested previously -> idempotent duplicate
            return PrefilterDecision(
                raw_record_id=None,
                filter_status="MERGED_DUP",
                normalized_text=normalized,
                content_sha256=sha256_hex,
                simhash_64=simhash_val,
                entity_sig=entity_sig,
                match_reason="UK_CHANNEL_MSG_IDEMPOTENT",
                latency_ms=(time.perf_counter() - t0) * 1000.0,
            )

        self._insert_window_entry(
            _WindowEntry(
                raw_id=raw_id,
                content_sha256=sha256_hex,
                simhash_64=simhash_val,
                entity_sig=entity_sig,
                created_at_utc=now_utc,
                macro_event_id=None,
            )
        )
        return PrefilterDecision(
            raw_record_id=raw_id,
            filter_status="PASSED",
            normalized_text=normalized,
            content_sha256=sha256_hex,
            simhash_64=simhash_val,
            entity_sig=entity_sig,
            match_reason="R4_NEW_PASSED",
            used_emergency_quota=used_emergency,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
        )
