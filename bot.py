#!/usr/bin/env python3
"""
DeFi Radar - Solana balina kopyalama botu (SANAL PARA)

Mantik:
  1. GeckoTerminal'den Solana'daki yeni ve trend havuzlari al.
  2. Bu havuzlarda buyuk alim yapan cuzdanlari bul.
  3. Cuzdani incele: ne kadar parasi var, ne kadar yeni, coini hala tutuyor mu.
  4. Coini incele: honeypot mu, mint/freeze yetkisi acik mi, top10 payi, likidite,
     CoinGecko'da (yani buyuk borsalarda) var mi.
  5. Hepsi gecerse SANAL para ile al.
  6. Her calismada balinanin elindeki coin miktarini kontrol et:
     balina %30 satarsa bot da %30 satar, hepsini satarsa bot da cikar.
     Balina ekleme yaparsa bot da (sinirli sayida) ekler.

GitHub Actions ile 10 dakikada bir calisir. Gercek para YOK, cuzdan anahtari YOK.
"""

import csv
import json
import os
import sys
import time
from datetime import datetime, timezone

import requests

ROOT = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(ROOT, "config.json")
DATA_DIR = os.path.join(ROOT, "docs", "data")
STATE_PATH = os.path.join(DATA_DIR, "state.json")
TRADES_CSV = os.path.join(DATA_DIR, "islemler.csv")

GT_BASE = "https://api.geckoterminal.com/api/v2"
GT_HEADERS = {"Accept": "application/json;version=20230302", "User-Agent": "defi-radar/1.0"}
NETWORK = "solana"

SOL_MINT = "So11111111111111111111111111111111111111112"
USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
USDT_MINT = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"
QUOTE_MINTS = {SOL_MINT, USDC_MINT, USDT_MINT}

DEFAULT_CONFIG = {
    "baslangic_bakiye_usd": 100,
    "islem_basi_usd": 50,
    "ekleme_usd": 25,
    "max_ekleme": 2,
    "max_acik_pozisyon": 10,
    "min_balina_alim_usd": 20000,
    "min_balina_cuzdan_usd": 200000,
    "taze_cuzdan_gun": 14,
    "min_likidite_usd": 30000,
    "max_havuz_yasi_gun": 30,
    "max_top10_yuzde": 60,
    "komisyon_yuzde": 1.0,
    "sabit_islem_ucreti_usd": 0.05,
    "max_tutma_gun": 14,
    "rug_likidite_dusus_yuzde": 70,
    "stop_loss_yuzde": 0,
    "havuz_tarama_sayisi": 4,
    "gt_istek_arasi_saniye": 6.5,
    "max_calisma_saniye": 420,
}

START_TIME = time.time()
LOG = []


def now_ts():
    return int(time.time())


def iso(ts=None):
    return datetime.fromtimestamp(ts or time.time(), tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def log(msg):
    line = f"[{datetime.now(timezone.utc).strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    LOG.append(line)


def fnum(x, default=0.0):
    try:
        if x is None:
            return default
        return float(x)
    except (TypeError, ValueError):
        return default


def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    cfg.update(load_json(CONFIG_PATH, {}))
    return cfg


# ---------------------------------------------------------------- HTTP

class GT:
    """GeckoTerminal - ucretsiz, dakikada ~10 istek. Istekler arasi bekler."""

    def __init__(self, gap):
        self.gap = gap
        self.last = 0.0
        self.calls = 0

    def get(self, path, params=None):
        for attempt in range(3):
            wait = self.gap - (time.time() - self.last)
            if wait > 0:
                time.sleep(wait)
            self.last = time.time()
            self.calls += 1
            try:
                r = requests.get(GT_BASE + path, params=params, headers=GT_HEADERS, timeout=20)
            except requests.RequestException as e:
                log(f"GT ag hatasi {path}: {e}")
                time.sleep(5)
                continue
            if r.status_code == 429:
                log("GT limit (429), 30 sn bekleniyor")
                time.sleep(30)
                continue
            if r.status_code == 404:
                return None
            if r.status_code != 200:
                log(f"GT {r.status_code} {path}")
                time.sleep(3)
                continue
            try:
                return r.json()
            except ValueError:
                return None
        return None


class RPC:
    def __init__(self):
        key = os.environ.get("HELIUS_API_KEY", "").strip()
        custom = os.environ.get("SOLANA_RPC_URL", "").strip()
        if custom:
            self.url = custom
        elif key:
            self.url = f"https://mainnet.helius-rpc.com/?api-key={key}"
        else:
            self.url = "https://api.mainnet-beta.solana.com"
        self.calls = 0

    def call(self, method, params):
        for attempt in range(3):
            self.calls += 1
            try:
                r = requests.post(self.url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, timeout=25)
                if r.status_code == 429:
                    time.sleep(4 * (attempt + 1))
                    continue
                j = r.json()
                if "error" in j:
                    log(f"RPC hata {method}: {j['error']}")
                    return None
                return j.get("result")
            except (requests.RequestException, ValueError) as e:
                log(f"RPC ag hatasi {method}: {e}")
                time.sleep(2)
        return None

    def sol_balance(self, owner):
        res = self.call("getBalance", [owner])
        if not res:
            return None
        return res.get("value", 0) / 1e9

    def token_balance(self, owner, mint):
        res = self.call("getTokenAccountsByOwner", [owner, {"mint": mint}, {"encoding": "jsonParsed"}])
        if res is None:
            return None
        total = 0.0
        for acc in res.get("value", []):
            try:
                total += fnum(acc["account"]["data"]["parsed"]["info"]["tokenAmount"]["uiAmountString"])
            except (KeyError, TypeError):
                pass
        return total

    def wallet_age(self, owner):
        """(islem_sayisi, ilk_islem_ts). 1000+ islemi varsa eski cuzdan say."""
        res = self.call("getSignaturesForAddress", [owner, {"limit": 1000}])
        if res is None:
            return None, None
        if len(res) >= 1000:
            return 1000, None
        first = res[-1].get("blockTime") if res else None
        return len(res), first


# ---------------------------------------------------------------- Telegram

def telegram(text):
    token = os.environ.get("TELEGRAM_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        return
    try:
        requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                      json={"chat_id": chat, "text": text, "parse_mode": "HTML",
                            "disable_web_page_preview": True}, timeout=15)
    except requests.RequestException:
        pass


# ---------------------------------------------------------------- yardimcilar

def rel_addr(item, key):
    try:
        rid = item["relationships"][key]["data"]["id"]
        return rid.split("_", 1)[1] if "_" in rid else rid
    except (KeyError, TypeError):
        return None


def parse_pool(item):
    a = item.get("attributes", {})
    created = a.get("pool_created_at")
    created_ts = None
    if created:
        try:
            created_ts = int(datetime.fromisoformat(created.replace("Z", "+00:00")).timestamp())
        except ValueError:
            pass
    return {
        "pool": a.get("address"),
        "name": a.get("name", ""),
        "base": rel_addr(item, "base_token"),
        "quote": rel_addr(item, "quote_token"),
        "dex": rel_addr(item, "dex") or "",
        "price": fnum(a.get("base_token_price_usd")),
        "liq": fnum(a.get("reserve_in_usd")),
        "vol24": fnum((a.get("volume_usd") or {}).get("h24")),
        "created_ts": created_ts,
    }


def price_impact(size_usd, liq_usd):
    if liq_usd <= 0:
        return 0.5
    return min(0.5, 2.0 * size_usd / liq_usd)


def short(addr):
    return f"{addr[:4]}...{addr[-4:]}" if addr and len(addr) > 10 else (addr or "?")


def solscan(addr):
    return f"https://solscan.io/account/{addr}"


# ---------------------------------------------------------------- durum

def new_state(cfg):
    return {
        "olusturma": iso(),
        "nakit_usd": cfg["baslangic_bakiye_usd"],
        "baslangic_usd": cfg["baslangic_bakiye_usd"],
        "acik": {},
        "kapali": [],
        "balinalar": {},
        "sinyaller": [],
        "kontrol_cache": {},
        "havuz_sira": 0,
        "equity": [],
        "son_calisma": None,
        "log": [],
    }


def record_trade(row):
    os.makedirs(DATA_DIR, exist_ok=True)
    exists = os.path.exists(TRADES_CSV)
    with open(TRADES_CSV, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if not exists:
            w.writerow(["zaman", "islem", "coin", "mint", "token_miktar", "fiyat_usd", "tutar_usd", "kar_usd", "sebep"])
        w.writerow(row)


def add_signal(state, kind, text, extra=None):
    s = {"zaman": iso(), "ts": now_ts(), "tur": kind, "mesaj": text}
    if extra:
        s.update(extra)
    state["sinyaller"].insert(0, s)
    state["sinyaller"] = state["sinyaller"][:300]


# ---------------------------------------------------------------- islemler (sanal)

def paper_buy(state, cfg, pos, usd, price, liq, reason):
    usd = min(usd, state["nakit_usd"])
    fee = cfg.get("sabit_islem_ucreti_usd", 0)
    if usd < 1 or price <= 0 or usd <= fee:
        return 0.0
    cost_factor = 1 + cfg["komisyon_yuzde"] / 100 + price_impact(usd, liq)
    eff_price = price * cost_factor
    tokens = (usd - fee) / eff_price
    state["nakit_usd"] -= usd
    pos["tokens"] += tokens
    pos["toplam_alinan_token"] += tokens
    pos["maliyet_usd"] += usd
    pos["toplam_yatirilan"] += usd
    record_trade([iso(), "AL", pos["sembol"], pos["mint"], f"{tokens:.6f}", f"{eff_price:.10g}", f"{usd:.2f}", "", reason])
    return tokens


def paper_sell(state, cfg, pos, tokens, price, liq, reason):
    tokens = min(tokens, pos["tokens"])
    if tokens <= 0:
        return 0.0
    gross = tokens * price
    net = gross * max(0.0, 1 - cfg["komisyon_yuzde"] / 100 - price_impact(gross, liq))
    net = max(0.0, net - cfg.get("sabit_islem_ucreti_usd", 0))
    share = tokens / pos["tokens"] if pos["tokens"] > 0 else 1
    cost_part = pos["maliyet_usd"] * share
    pnl = net - cost_part
    state["nakit_usd"] += net
    pos["tokens"] -= tokens
    pos["maliyet_usd"] -= cost_part
    pos["gerceklesen_kar"] += pnl
    pos["satis_usd"] += net
    eff = net / tokens if tokens else 0
    record_trade([iso(), "SAT", pos["sembol"], pos["mint"], f"{tokens:.6f}", f"{eff:.10g}", f"{net:.2f}", f"{pnl:.2f}", reason])
    return net


def close_position(state, mint, reason):
    pos = state["acik"].pop(mint)
    invested = pos["toplam_yatirilan"]
    pnl = pos["gerceklesen_kar"]
    state["kapali"].insert(0, {
        "mint": mint, "sembol": pos["sembol"], "havuz": pos["havuz"],
        "acilis": pos["acilis"], "kapanis": iso(), "acilis_ts": pos["acilis_ts"], "kapanis_ts": now_ts(),
        "yatirilan_usd": round(invested, 2), "donen_usd": round(pos["satis_usd"], 2),
        "kar_usd": round(pnl, 2), "kar_yuzde": round(100 * pnl / invested, 1) if invested else 0,
        "balinalar": list(pos["balinalar"].keys()), "sebep": reason,
    })
    state["kapali"] = state["kapali"][:500]
    emoji = "🟢" if pnl >= 0 else "🔴"
    msg = f"{emoji} KAPANDI {pos['sembol']}: {pnl:+.2f}$ ({reason})"
    add_signal(state, "kapat", msg, {"mint": mint})
    telegram(msg)
    log(msg)


# ---------------------------------------------------------------- 1) acik pozisyonlari yonet

def manage_positions(state, cfg, gt, rpc):
    if not state["acik"]:
        return
    mints = list(state["acik"].keys())
    pools = [state["acik"][m]["havuz"] for m in mints]
    info = {}
    for i in range(0, len(pools), 30):
        res = gt.get(f"/networks/{NETWORK}/pools/multi/{','.join(pools[i:i+30])}")
        for item in (res or {}).get("data", []):
            p = parse_pool(item)
            info[p["pool"]] = p

    for mint in mints:
        pos = state["acik"][mint]
        p = info.get(pos["havuz"])
        if not p or p["price"] <= 0:
            log(f"{pos['sembol']}: fiyat alinamadi, atlaniyor")
            continue
        price, liq = p["price"], p["liq"]
        pos["son_fiyat"] = price
        pos["son_likidite"] = liq
        pos["guncelleme"] = iso()

        # rug kontrolu: likidite cok dustuyse hemen cik
        if pos["giris_likidite"] > 0 and liq < pos["giris_likidite"] * (1 - cfg["rug_likidite_dusus_yuzde"] / 100):
            paper_sell(state, cfg, pos, pos["tokens"], price, liq, "likidite cekildi (rug)")
            close_position(state, mint, "likidite çekildi (rug şüphesi)")
            continue

        # stop loss (0 = kapali)
        value = pos["tokens"] * price
        if cfg["stop_loss_yuzde"] > 0 and pos["maliyet_usd"] > 0:
            if value < pos["maliyet_usd"] * (1 - cfg["stop_loss_yuzde"] / 100):
                paper_sell(state, cfg, pos, pos["tokens"], price, liq, "stop loss")
                close_position(state, mint, "stop loss")
                continue

        # max tutma suresi
        if now_ts() - pos["acilis_ts"] > cfg["max_tutma_gun"] * 86400:
            paper_sell(state, cfg, pos, pos["tokens"], price, liq, "sure doldu")
            close_position(state, mint, f"{cfg['max_tutma_gun']} gün doldu")
            continue

        # balinalarin bakiyesini kontrol et
        cur_sum, peak_sum, ok = 0.0, 0.0, True
        added = False
        for w, wd in pos["balinalar"].items():
            bal = rpc.token_balance(w, mint)
            if bal is None:
                ok = False
                break
            if bal > wd["zirve"] * 1.3 and wd["zirve"] > 0:
                added = True
            wd["simdi"] = bal
            cur_sum += bal
            peak_sum += max(wd["zirve"], bal)
        if not ok or peak_sum <= 0:
            continue

        ratio = cur_sum / peak_sum
        pos["balina_oran"] = round(ratio, 3)

        # balina ekleme yaptiysa bot da ekler
        if added and pos["ekleme_sayisi"] < cfg["max_ekleme"] and ratio > 0.9:
            got = paper_buy(state, cfg, pos, cfg["ekleme_usd"], price, liq, "balina ekleme yapti")
            if got > 0:
                pos["ekleme_sayisi"] += 1
                # yeni baz: bundan sonra balinanin yeni zirvesine gore oransal takip
                pos["toplam_alinan_token"] = pos["tokens"]
                msg = f"➕ EKLEME {pos['sembol']}: balina pozisyonunu büyüttü, {cfg['ekleme_usd']}$ eklendi"
                add_signal(state, "ekle", msg, {"mint": mint})
                telegram(msg)
                log(msg)
            for wd in pos["balinalar"].values():
                wd["zirve"] = max(wd["zirve"], wd["simdi"])
            continue

        for wd in pos["balinalar"].values():
            wd["zirve"] = max(wd["zirve"], wd["simdi"])

        # balina satisi -> ayni oranda sat
        if ratio < 0.05:
            paper_sell(state, cfg, pos, pos["tokens"], price, liq, "balina tamamen cikti")
            close_position(state, mint, "balina tamamen çıktı")
            continue

        target = pos["toplam_alinan_token"] * ratio
        if target < pos["tokens"] * 0.97:
            sell_tokens = pos["tokens"] - target
            pct = 100 * sell_tokens / pos["tokens"]
            net = paper_sell(state, cfg, pos, sell_tokens, price, liq, f"balina satti (%{100*(1-ratio):.0f})")
            msg = f"🔻 KISMİ SATIŞ {pos['sembol']}: balina sattı, bot da %{pct:.0f} sattı → {net:.2f}$"
            add_signal(state, "sat", msg, {"mint": mint})
            telegram(msg)
            log(msg)


# ---------------------------------------------------------------- 2) yeni balina ara

def discover(state, cfg, gt, rpc):
    if len(state["acik"]) >= cfg["max_acik_pozisyon"]:
        log("Maks acik pozisyon dolu, yeni tarama yok")
        return

    pools = {}
    for path in (f"/networks/{NETWORK}/trending_pools", f"/networks/{NETWORK}/new_pools"):
        res = gt.get(path, {"include": "base_token,quote_token"})
        for item in (res or {}).get("data", []):
            p = parse_pool(item)
            if p["pool"]:
                pools[p["pool"]] = p

    max_age = cfg["max_havuz_yasi_gun"] * 86400
    cands = []
    for p in pools.values():
        if p["quote"] not in QUOTE_MINTS or not p["base"] or p["base"] in QUOTE_MINTS:
            continue
        if p["liq"] < cfg["min_likidite_usd"]:
            continue
        if p["created_ts"] and now_ts() - p["created_ts"] > max_age:
            continue
        if p["base"] in state["acik"]:
            continue
        cands.append(p)
    cands.sort(key=lambda x: x["vol24"], reverse=True)
    log(f"{len(pools)} havuz alindi, {len(cands)} aday")
    if not cands:
        return

    n = cfg["havuz_tarama_sayisi"]
    start = state.get("havuz_sira", 0) % len(cands)
    picked = (cands[start:] + cands[:start])[:n]
    state["havuz_sira"] = start + n

    min_trade = max(1000, cfg["min_balina_alim_usd"] / 10)
    for p in picked:
        if time.time() - START_TIME > cfg["max_calisma_saniye"]:
            log("Sure siniri, tarama durduruldu")
            return
        if len(state["acik"]) >= cfg["max_acik_pozisyon"]:
            return
        res = gt.get(f"/networks/{NETWORK}/pools/{p['pool']}/trades",
                     {"trade_volume_in_usd_greater_than": int(min_trade)})
        trades = (res or {}).get("data", [])
        agg = {}
        for t in trades:
            a = t.get("attributes", {})
            w = a.get("tx_from_address")
            if not w:
                continue
            d = agg.setdefault(w, {"buy": 0.0, "sell": 0.0, "son": ""})
            v = fnum(a.get("volume_in_usd"))
            if a.get("kind") == "buy":
                d["buy"] += v
            else:
                d["sell"] += v
            d["son"] = max(d["son"], a.get("block_timestamp") or "")
        whales = [(w, d) for w, d in agg.items()
                  if d["buy"] >= cfg["min_balina_alim_usd"] and d["buy"] - d["sell"] >= cfg["min_balina_alim_usd"] * 0.7]
        whales.sort(key=lambda x: x[1]["buy"], reverse=True)
        log(f"{p['name']}: {len(trades)} buyuk islem, {len(whales)} balina adayi")
        for w, d in whales[:2]:
            if evaluate_and_copy(state, cfg, gt, rpc, p, w, d):
                break


def check_token(gt, cfg, mint, cache):
    key = f"tok:{mint}"
    c = cache.get(key)
    if c and now_ts() - c["ts"] < 6 * 3600:
        return c["v"]
    res = gt.get(f"/networks/{NETWORK}/tokens/{mint}/info")
    a = (res or {}).get("data", {}).get("attributes", {}) if res else {}
    v = {
        "sembol": a.get("symbol") or "?",
        "cg_id": a.get("coingecko_coin_id"),
        "honeypot": a.get("is_honeypot"),
        "mint_yetki": a.get("mint_authority"),
        "freeze_yetki": a.get("freeze_authority"),
        "top10": fnum(((a.get("holders") or {}).get("distribution_percentage") or {}).get("top_10"), -1),
        "gelistirici": a.get("developer_address"),
        "gt_score": fnum(a.get("gt_score"), -1),
        "bulundu": bool(a),
    }
    cache[key] = {"ts": now_ts(), "v": v}
    return v


def authority_open(val):
    if val is None:
        return False
    s = str(val).strip().lower()
    return s not in ("", "no", "none", "null", "false", "renounced", "0")


def evaluate_and_copy(state, cfg, gt, rpc, p, wallet, d):
    mint = p["base"]
    cache = state["kontrol_cache"]
    ck = f"{wallet}:{mint}"
    if ck in cache and now_ts() - cache[ck]["ts"] < 6 * 3600:
        return False
    cache[ck] = {"ts": now_ts(), "v": "kontrol"}

    tok = check_token(gt, cfg, mint, cache)
    reasons = []
    if not tok["bulundu"]:
        reasons.append("coin bilgisi yok")
    if tok["honeypot"] in (True, "yes", "true"):
        reasons.append("honeypot")
    if authority_open(tok["mint_yetki"]):
        reasons.append("mint yetkisi açık")
    if authority_open(tok["freeze_yetki"]):
        reasons.append("freeze yetkisi açık")
    if tok["top10"] > cfg["max_top10_yuzde"]:
        reasons.append(f"top10 %{tok['top10']:.0f}")
    if tok["cg_id"] and p["created_ts"] and now_ts() - p["created_ts"] > 7 * 86400:
        reasons.append("büyük ihtimalle borsada var (CoinGecko'da kayıtlı)")
    if tok["gelistirici"] and tok["gelistirici"] == wallet:
        reasons.append("balina = coinin yaratıcısı")

    sym = tok["sembol"]
    if reasons:
        log(f"  {sym} {short(wallet)} reddedildi: {', '.join(reasons)}")
        add_signal(state, "red", f"❌ {sym}: {short(wallet)} {d['buy']:,.0f}$ aldı ama elendi → {', '.join(reasons)}",
                   {"mint": mint, "cuzdan": wallet})
        return False

    # cuzdan kontrolu
    held = rpc.token_balance(wallet, mint)
    if not held or held <= 0:
        log(f"  {sym} {short(wallet)}: coini artik tutmuyor (al-sat botu)")
        return False
    sol = rpc.sol_balance(wallet) or 0.0
    usdc = rpc.token_balance(wallet, USDC_MINT) or 0.0
    usdt = rpc.token_balance(wallet, USDT_MINT) or 0.0
    sol_price = state.get("sol_fiyat", 0) or 0
    held_usd = held * p["price"]
    wallet_usd = sol * sol_price + usdc + usdt + held_usd
    n_tx, first_ts = rpc.wallet_age(wallet)
    age_days = (now_ts() - first_ts) / 86400 if first_ts else None
    fresh = age_days is not None and age_days <= cfg["taze_cuzdan_gun"]

    if wallet_usd < cfg["min_balina_cuzdan_usd"]:
        log(f"  {sym} {short(wallet)}: cuzdan {wallet_usd:,.0f}$ < esik")
        add_signal(state, "red", f"❌ {sym}: {short(wallet)} {d['buy']:,.0f}$ aldı ama cüzdanı küçük ({wallet_usd:,.0f}$)",
                   {"mint": mint, "cuzdan": wallet})
        return False

    # balinayi kaydet
    wrec = state["balinalar"].setdefault(wallet, {"ilk_gorulme": iso(), "coinler": []})
    wrec.update({"cuzdan_usd": round(wallet_usd), "sol": round(sol, 2), "stable": round(usdc + usdt),
                 "taze": fresh, "yas_gun": round(age_days, 1) if age_days is not None else None,
                 "islem_sayisi": n_tx, "son_gorulme": iso()})
    if mint not in wrec["coinler"]:
        wrec["coinler"].append(mint)

    # ayni coinde zaten pozisyon varsa (baska balina) ekle
    if mint in state["acik"]:
        pos = state["acik"][mint]
        if wallet not in pos["balinalar"]:
            pos["balinalar"][wallet] = {"zirve": held, "simdi": held}
            msg = f"🐋🐋 {sym}: ikinci balina da girdi ({short(wallet)}, {d['buy']:,.0f}$)"
            add_signal(state, "balina", msg, {"mint": mint, "cuzdan": wallet})
            telegram(msg)
        return True

    if state["nakit_usd"] < 5:
        log("Sanal nakit bitti")
        return False

    pos = {
        "mint": mint, "sembol": sym, "havuz": p["pool"], "dex": p["dex"],
        "acilis": iso(), "acilis_ts": now_ts(),
        "giris_fiyat": p["price"], "giris_likidite": p["liq"],
        "son_fiyat": p["price"], "son_likidite": p["liq"],
        "tokens": 0.0, "toplam_alinan_token": 0.0, "maliyet_usd": 0.0,
        "toplam_yatirilan": 0.0, "gerceklesen_kar": 0.0, "satis_usd": 0.0,
        "ekleme_sayisi": 0, "balina_oran": 1.0,
        "balinalar": {wallet: {"zirve": held, "simdi": held}},
        "balina_alim_usd": round(d["buy"]), "taze_cuzdan": fresh,
    }
    usd = min(cfg["islem_basi_usd"], state["nakit_usd"])
    got = paper_buy(state, cfg, pos, usd, p["price"], p["liq"], f"balina {short(wallet)} {d['buy']:,.0f}$ aldi")
    if got <= 0:
        return False
    state["acik"][mint] = pos
    tag = " (TAZE cüzdan)" if fresh else ""
    msg = (f"🐋 ALIM {sym}: balina {short(wallet)}{tag} {d['buy']:,.0f}$ aldı "
           f"(cüzdan ~{wallet_usd:,.0f}$). Bot sanal {usd:.0f}$ ile girdi. "
           f"Likidite {p['liq']:,.0f}$\nhttps://www.geckoterminal.com/solana/pools/{p['pool']}")
    add_signal(state, "al", msg, {"mint": mint, "cuzdan": wallet})
    telegram(msg)
    log(msg)
    return True


# ---------------------------------------------------------------- main

def update_sol_price(state, gt):
    res = gt.get(f"/simple/networks/{NETWORK}/token_price/{SOL_MINT}")
    try:
        price = fnum(res["data"]["attributes"]["token_prices"][SOL_MINT])
        if price > 0:
            state["sol_fiyat"] = price
    except (KeyError, TypeError):
        pass


def snapshot(state):
    pos_val = sum(p["tokens"] * p.get("son_fiyat", 0) for p in state["acik"].values())
    total = state["nakit_usd"] + pos_val
    state["toplam_deger"] = round(total, 2)
    state["pozisyon_degeri"] = round(pos_val, 2)
    state["equity"].append([now_ts(), round(total, 2)])
    state["equity"] = state["equity"][-3000:]


def prune_cache(state):
    cutoff = now_ts() - 24 * 3600
    state["kontrol_cache"] = {k: v for k, v in state["kontrol_cache"].items() if v.get("ts", 0) > cutoff}


def main():
    cfg = load_config()
    state = load_json(STATE_PATH, None) or new_state(cfg)
    if "--sifirla" in sys.argv:
        state = new_state(cfg)
        if os.path.exists(TRADES_CSV):
            os.remove(TRADES_CSV)
        log("Durum sifirlandi")

    gt = GT(cfg["gt_istek_arasi_saniye"])
    rpc = RPC()
    log(f"Basladi. Nakit {state['nakit_usd']:.2f}$, acik {len(state['acik'])}")

    try:
        update_sol_price(state, gt)
        manage_positions(state, cfg, gt, rpc)
        discover(state, cfg, gt, rpc)
    except Exception as e:  # durum her halukarda kaydedilsin
        log(f"HATA: {type(e).__name__}: {e}")

    prune_cache(state)
    snapshot(state)
    state["son_calisma"] = iso()
    state["son_calisma_ts"] = now_ts()
    state["ayarlar"] = cfg
    log(f"Bitti. GT {gt.calls} istek, RPC {rpc.calls} istek, toplam {state['toplam_deger']}$")
    state["log"] = (LOG + ["---"] + state.get("log", []))[:250]
    save_json(STATE_PATH, state)


if __name__ == "__main__":
    main()
