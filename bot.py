#!/usr/bin/env python3
"""
DeFi Radar v2 - Solana balina kopyalama botu (SANAL PARA)

Her GitHub Actions calismasi ~7,5 dakika surer ve bu surede dongu halinde:
  * acik pozisyonlari ~60 saniyede bir kontrol eder (balina satisi, kar alma, stoplar)
  * Solana'daki trend ve yeni havuzlari tarar, buyuk alim yapan cuzdanlari bulur
  * coin + cuzdan + giris fiyati filtrelerinden gecenlere guven puani verir
  * puana gore 6$ / 10$ / 15$ sanal alim yapar
  * elenen ve parasizliktan kacirilan sinyalleri 48 saat golgede izler (filtre karnesi)
  * her balinanin karnesini tutar; zarar ettiren balinayi bir daha kopyalamaz

Gercek para YOK, cuzdan anahtari YOK.
"""

import csv
import json
import math
import re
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
GT_HEADERS = {"Accept": "application/json;version=20230302", "User-Agent": "defi-radar/2.0"}
NETWORK = "solana"

SOL_MINT = "So11111111111111111111111111111111111111112"
USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
USDT_MINT = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"
QUOTE_MINTS = {SOL_MINT, USDC_MINT, USDT_MINT}

DEFAULT_CONFIG = {
    "baslangic_bakiye_usd": 100,
    # pozisyon buyuklugu (guven puanina gore)
    "islem_dusuk_usd": 6,
    "islem_orta_usd": 10,
    "islem_yuksek_usd": 15,
    "min_guven_puani": 40,
    "orta_guven_puani": 58,
    "yuksek_guven_puani": 75,
    "nakit_rezerv_yuzde": 15,
    "ekleme_usd": 5,
    "max_ekleme": 2,
    "max_acik_pozisyon": 6,
    # balina tanimi
    "min_balina_alim_usd": 5000,
    "min_balina_cuzdan_usd": 50000,
    "taze_cuzdan_gun": 14,
    "balina_son_alim_saat": 2,
    "max_balina_satis_orani": 0.35,
    "min_balina_tutma_orani": 0.7,
    # coin filtreleri
    "min_likidite_usd": 10000,
    "max_havuz_yasi_gun": 30,
    "max_top10_yuzde": 50,
    "max_gelistirici_yuzde": 15,
    "min_gt_puani": 15,
    "max_kovalama_yuzde": 50,
    "max_hacim_likidite_kat": 60,
    # cikislar
    "kar_al_kat": 2.0,
    "kar_al_oran": 0.5,
    "iz_suren_baslangic_kat": 1.6,
    "iz_suren_dusus_yuzde": 35,
    "stop_loss_yuzde": 50,
    "rug_likidite_dusus_yuzde": 60,
    "max_tutma_gun": 10,
    # masraf
    "komisyon_yuzde": 1.0,
    "sabit_islem_ucreti_usd": 0.05,
    # calisma
    "gt_istek_arasi_saniye": 6.5,
    "pozisyon_kontrol_saniye": 60,
    "havuz_yenileme_saniye": 240,
    "max_calisma_saniye": 450,
    "golge_takip_saat": 48,
    # izlenen cuzdanlar: gercek balinalari izle, bir sonraki alimlarinda erken gir
    "max_izlenen_cuzdan": 20,
    "izleme_kontrol_saniye": 90,
    "izlenen_min_alim_usd": 1500,
    "izleme_puan_bonusu": 15,
    "kendini_tetikle": True,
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
        v = float(x)
        return v if math.isfinite(v) else default
    except (TypeError, ValueError):
        return default


def parse_iso(s):
    if not s:
        return None
    try:
        return int(datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None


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
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    cfg.update(load_json(CONFIG_PATH, {}))
    return cfg


def time_left(cfg):
    return cfg["max_calisma_saniye"] - (time.time() - START_TIME)


def money(v):
    """Turkce para bicimi: 62.400$"""
    return f"{v:,.0f}$".replace(",", ".")


def money2(v):
    s = f"{abs(v):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return ("-" if v < 0 else "") + s + "$"


# ---------------------------------------------------------------- HTTP

class GT:
    """GeckoTerminal ucretsiz API: dakikada ~10 istek."""

    def __init__(self, gap):
        self.gap = gap
        self.last = 0.0
        self.calls = 0
        self.n429 = 0

    def get(self, path, params=None):
        for _ in range(3):
            wait = self.gap - (time.time() - self.last)
            if wait > 0:
                time.sleep(wait)
            self.last = time.time()
            self.calls += 1
            try:
                r = requests.get(GT_BASE + path, params=params, headers=GT_HEADERS, timeout=20)
            except requests.RequestException as e:
                log(f"GT ag hatasi: {e}")
                time.sleep(5)
                continue
            if r.status_code == 429:
                self.n429 += 1
                self.gap = min(12.0, self.gap + 1.5)
                log(f"GT limit (429), 20 sn bekleniyor (aralik {self.gap:.1f} sn)")
                time.sleep(20)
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
    """Solana RPC. Sirayla dener: ozel adres, Helius, Solana genel. Calismayani atlar."""

    def __init__(self):
        key = os.environ.get("HELIUS_API_KEY", "").strip()
        custom = os.environ.get("SOLANA_RPC_URL", "").strip()
        self.eps = []
        if custom:
            self.eps.append(("özel RPC", custom))
        if key:
            self.eps.append(("Helius", f"https://mainnet.helius-rpc.com/?api-key={key}"))
        self.eps.append(("Solana genel RPC", "https://api.mainnet-beta.solana.com"))
        self.i = 0
        self.calls = 0
        self.durum = {}

    def aktif(self):
        return self.eps[self.i][0] if self.i < len(self.eps) else "yok"

    def call(self, method, params):
        while self.i < len(self.eps):
            name, url = self.eps[self.i]
            res, err = self._try(url, method, params)
            if err is None:
                self.durum[name] = "çalışıyor"
                return res
            if err == "rpc":
                return None
            self.durum[name] = err
            log(f"RPC {name} calismiyor: {err}")
            self.i += 1
        return None

    def _try(self, url, method, params):
        last = "bilinmeyen hata"
        for attempt in range(3):
            self.calls += 1
            try:
                r = requests.post(url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, timeout=25)
            except requests.RequestException:
                last = "bağlantı hatası"
                time.sleep(2)
                continue
            if r.status_code == 429:
                last = "istek limiti (429)"
                time.sleep(3 * (attempt + 1))
                continue
            if r.status_code in (401, 403):
                return None, f"erişim reddedildi (HTTP {r.status_code}), API anahtarı hatalı olabilir"
            try:
                j = r.json()
            except ValueError:
                last = f"HTTP {r.status_code}: {r.text[:80].strip()}"
                time.sleep(2)
                continue
            if "error" in j:
                msg = str(j["error"])[:140]
                if "api key" in msg.lower() or "unauthorized" in msg.lower():
                    return None, f"API anahtarı reddedildi: {msg}"
                log(f"RPC hata {method}: {msg}")
                return None, "rpc"
            return j.get("result"), None
        return None, last

    def signatures(self, addr, limit=15, until=None):
        opt = {"limit": limit}
        if until:
            opt["until"] = until
        return self.call("getSignaturesForAddress", [addr, opt])

    def tx(self, sig):
        return self.call("getTransaction", [sig, {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 0}])

    def sol_balance(self, owner):
        res = self.call("getBalance", [owner])
        return res.get("value", 0) / 1e9 if res else None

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
        res = self.call("getSignaturesForAddress", [owner, {"limit": 1000}])
        if res is None:
            return None, None
        if len(res) >= 1000:
            return 1000, None
        return len(res), (res[-1].get("blockTime") if res else None)


# ---------------------------------------------------------------- Telegram

def telegram(text):
    token = os.environ.get("TELEGRAM_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        return
    try:
        requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                      json={"chat_id": chat, "text": text, "disable_web_page_preview": True}, timeout=15)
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
    return {
        "pool": a.get("address"),
        "name": a.get("name", ""),
        "base": rel_addr(item, "base_token"),
        "quote": rel_addr(item, "quote_token"),
        "dex": rel_addr(item, "dex") or "",
        "price": fnum(a.get("base_token_price_usd")),
        "liq": fnum(a.get("reserve_in_usd")),
        "vol24": fnum((a.get("volume_usd") or {}).get("h24")),
        "vol1": fnum((a.get("volume_usd") or {}).get("h1")),
        "created_ts": parse_iso(a.get("pool_created_at")),
    }


def price_impact(size_usd, liq_usd):
    if liq_usd <= 0:
        return 0.5
    return min(0.5, 2.0 * size_usd / liq_usd)


def short(addr):
    return f"{addr[:4]}...{addr[-4:]}" if addr and len(addr) > 10 else (addr or "?")


def authority_open(val):
    if val is None:
        return False
    return str(val).strip().lower() not in ("", "no", "none", "null", "false", "renounced", "0")


# ---------------------------------------------------------------- durum

def new_state(cfg):
    return {
        "surum": 2,
        "olusturma": iso(),
        "nakit_usd": cfg["baslangic_bakiye_usd"],
        "baslangic_usd": cfg["baslangic_bakiye_usd"],
        "acik": {}, "kapali": [], "balinalar": {}, "karne": {}, "izleme": {},
        "sinyaller": [], "golge": {}, "kontrol_cache": {},
        "havuz_sira": 0, "equity": [], "huni": {}, "log": [],
    }


def migrate(state, cfg):
    state.setdefault("surum", 1)
    for k, v in (("karne", {}), ("golge", {}), ("huni", {}), ("balinalar", {}), ("kontrol_cache", {}), ("izleme", {})):
        state.setdefault(k, v)
    for p in state["acik"].values():
        p.setdefault("guven", 50)
        p.setdefault("kar_alindi", False)
        p.setdefault("zirve_deger", p.get("maliyet_usd", 0))
        p.setdefault("ort_maliyet_fiyat", p.get("giris_fiyat", 0))
    state["surum"] = 2
    return state


def record_trade(row):
    os.makedirs(DATA_DIR, exist_ok=True)
    exists = os.path.exists(TRADES_CSV)
    with open(TRADES_CSV, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if not exists:
            w.writerow(["zaman", "islem", "coin", "mint", "token_miktar", "fiyat_usd", "tutar_usd", "kar_usd", "sebep"])
        w.writerow(row)


def add_signal(state, kind, text, extra=None, notify=True):
    s = {"zaman": iso(), "ts": now_ts(), "tur": kind, "mesaj": text}
    if extra:
        s.update(extra)
    state["sinyaller"].insert(0, s)
    state["sinyaller"] = state["sinyaller"][:400]
    log(text.split("\n")[0])
    if notify:
        telegram(text)


def funnel(state, key, n=1):
    state["huni"][key] = state["huni"].get(key, 0) + n


# ---------------------------------------------------------------- sanal islemler

def paper_buy(state, cfg, pos, usd, price, liq, reason):
    usd = min(usd, state["nakit_usd"])
    fee = cfg["sabit_islem_ucreti_usd"]
    if usd < 1 or price <= 0 or usd <= fee:
        return 0.0
    eff_price = price * (1 + cfg["komisyon_yuzde"] / 100 + price_impact(usd, liq))
    tokens = (usd - fee) / eff_price
    state["nakit_usd"] -= usd
    pos["tokens"] += tokens
    pos["toplam_alinan_token"] += tokens
    pos["maliyet_usd"] += usd
    pos["toplam_yatirilan"] += usd
    pos["ort_maliyet_fiyat"] = pos["maliyet_usd"] / pos["tokens"] if pos["tokens"] else eff_price
    pos["zirve_deger"] = max(pos.get("zirve_deger", 0), pos["tokens"] * price)
    record_trade([iso(), "AL", pos["sembol"], pos["mint"], f"{tokens:.6f}", f"{eff_price:.10g}", f"{usd:.2f}", "", reason])
    return tokens


def paper_sell(state, cfg, pos, tokens, price, liq, reason):
    tokens = min(tokens, pos["tokens"])
    if tokens <= 0:
        return 0.0
    gross = tokens * price
    net = gross * max(0.0, 1 - cfg["komisyon_yuzde"] / 100 - price_impact(gross, liq))
    net = max(0.0, net - cfg["sabit_islem_ucreti_usd"])
    share = tokens / pos["tokens"] if pos["tokens"] > 0 else 1
    cost_part = pos["maliyet_usd"] * share
    pnl = net - cost_part
    state["nakit_usd"] += net
    pos["tokens"] -= tokens
    pos["maliyet_usd"] -= cost_part
    pos["gerceklesen_kar"] += pnl
    pos["satis_usd"] += net
    record_trade([iso(), "SAT", pos["sembol"], pos["mint"], f"{tokens:.6f}",
                  f"{(net / tokens if tokens else 0):.10g}", f"{net:.2f}", f"{pnl:.2f}", reason])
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
        "guven": pos.get("guven"), "balinalar": list(pos["balinalar"].keys()), "sebep": reason,
    })
    state["kapali"] = state["kapali"][:500]
    # balina karnesi
    for w in pos["balinalar"]:
        k = state["karne"].setdefault(w, {"kazanc": 0, "kayip": 0, "kar_usd": 0.0})
        k["kazanc" if pnl > 0 else "kayip"] += 1
        k["kar_usd"] = round(k["kar_usd"] + pnl / max(1, len(pos["balinalar"])), 2)
    sign = "🟢" if pnl >= 0 else "🔴"
    add_signal(state, "kapat", f"{sign} KAPANDI {pos['sembol']}: {'+' if pnl >= 0 else ''}{money2(pnl)} ({reason})",
               {"mint": mint, "kar": round(pnl, 2)})


# ---------------------------------------------------------------- 1) acik pozisyonlar

def fetch_pools_dexscreener(pools):
    """Fiyat/likidite icin DexScreener (ucretsiz, GeckoTerminal limitini harcamaz)."""
    info = {}
    for i in range(0, len(pools), 30):
        chunk = pools[i:i+30]
        try:
            r = requests.get(f"https://api.dexscreener.com/latest/dex/pairs/solana/{','.join(chunk)}", timeout=20,
                             headers={"User-Agent": "defi-radar/2.1"})
            if r.status_code != 200:
                continue
            for pr in (r.json() or {}).get("pairs") or []:
                addr = pr.get("pairAddress")
                if addr:
                    info[addr] = {"pool": addr, "price": fnum(pr.get("priceUsd")),
                                  "liq": fnum((pr.get("liquidity") or {}).get("usd"))}
        except (requests.RequestException, ValueError):
            continue
    return info


def fetch_pools_multi(gt, pools):
    pools = [p for p in dict.fromkeys(pools) if p]
    info = fetch_pools_dexscreener(pools)
    missing = [p for p in pools if p not in info or info[p]["price"] <= 0]
    for i in range(0, len(missing), 30):
        res = gt.get(f"/networks/{NETWORK}/pools/multi/{','.join(missing[i:i+30])}")
        for item in (res or {}).get("data", []):
            p = parse_pool(item)
            info[p["pool"]] = p
    return info


def manage_positions(state, cfg, gt, rpc):
    shadow_pools = [g["havuz"] for g in state["golge"].values()]
    pos_pools = [p["havuz"] for p in state["acik"].values()]
    if not pos_pools and not shadow_pools:
        return
    info = fetch_pools_multi(gt, pos_pools + shadow_pools)
    update_shadows(state, cfg, info)

    for mint in list(state["acik"].keys()):
        pos = state["acik"][mint]
        p = info.get(pos["havuz"])
        if not p or p["price"] <= 0:
            continue
        price, liq = p["price"], p["liq"]
        pos.update({"son_fiyat": price, "son_likidite": liq, "guncelleme": iso()})
        value = pos["tokens"] * price
        pos["zirve_deger"] = max(pos.get("zirve_deger", 0), value)
        pos["zirve_fiyat"] = max(pos.get("zirve_fiyat", 0), price)

        # 1. rug
        if pos["giris_likidite"] > 0 and liq < pos["giris_likidite"] * (1 - cfg["rug_likidite_dusus_yuzde"] / 100):
            paper_sell(state, cfg, pos, pos["tokens"], price, liq, "likidite cekildi")
            close_position(state, mint, "likidite çekildi (rug şüphesi)")
            continue
        # 2. stop loss
        if cfg["stop_loss_yuzde"] > 0 and pos["maliyet_usd"] > 0 and value < pos["maliyet_usd"] * (1 - cfg["stop_loss_yuzde"] / 100):
            paper_sell(state, cfg, pos, pos["tokens"], price, liq, "stop loss")
            close_position(state, mint, f"stop-loss (%{cfg['stop_loss_yuzde']} zarar)")
            continue
        # 3. iz suren stop: buyuk kardan sonra zirveden sert dusus
        if (pos["zirve_fiyat"] >= pos["ort_maliyet_fiyat"] * cfg["iz_suren_baslangic_kat"]
                and price < pos["zirve_fiyat"] * (1 - cfg["iz_suren_dusus_yuzde"] / 100)):
            paper_sell(state, cfg, pos, pos["tokens"], price, liq, "iz suren stop")
            close_position(state, mint, f"zirveden %{cfg['iz_suren_dusus_yuzde']} düştü, kâr korundu")
            continue
        # 4. sure
        if now_ts() - pos["acilis_ts"] > cfg["max_tutma_gun"] * 86400:
            paper_sell(state, cfg, pos, pos["tokens"], price, liq, "sure doldu")
            close_position(state, mint, f"{cfg['max_tutma_gun']} gün doldu")
            continue
        # 5. kar al: fiyat maliyetin 2 katina cikinca yarisini sat (ana para cebe)
        if not pos["kar_alindi"] and price >= pos["ort_maliyet_fiyat"] * cfg["kar_al_kat"]:
            net = paper_sell(state, cfg, pos, pos["tokens"] * cfg["kar_al_oran"], price, liq, "kar al")
            pos["kar_alindi"] = True
            pos["toplam_alinan_token"] *= (1 - cfg["kar_al_oran"])
            add_signal(state, "karal", f"💰 KÂR ALINDI {pos['sembol']}: fiyat {cfg['kar_al_kat']:g} kat oldu, "
                                     f"yarısı satıldı → {money2(net)}. Kalanı balinayla devam ediyor.", {"mint": mint})

        # 6. balina takibi
        cur_sum = peak_sum = 0.0
        added, ok = False, True
        for w, wd in pos["balinalar"].items():
            bal = rpc.token_balance(w, mint)
            if bal is None:
                ok = False
                break
            if wd["zirve"] > 0 and bal > wd["zirve"] * 1.3:
                added = True
            wd["simdi"] = bal
            cur_sum += bal
            peak_sum += max(wd["zirve"], bal)
        if not ok or peak_sum <= 0:
            continue
        ratio = cur_sum / peak_sum
        pos["balina_oran"] = round(ratio, 3)

        if added and pos["ekleme_sayisi"] < cfg["max_ekleme"] and ratio > 0.9 and not pos["kar_alindi"]:
            if price <= pos["ort_maliyet_fiyat"] * (1 + cfg["max_kovalama_yuzde"] / 100) and free_cash(state, cfg) >= cfg["ekleme_usd"]:
                if paper_buy(state, cfg, pos, cfg["ekleme_usd"], price, liq, "balina ekleme yapti") > 0:
                    pos["ekleme_sayisi"] += 1
                    pos["toplam_alinan_token"] = pos["tokens"]
                    add_signal(state, "ekle", f"➕ EKLEME {pos['sembol']}: balina pozisyonunu büyüttü, bot {money2(cfg['ekleme_usd'])} ekledi", {"mint": mint})
            for wd in pos["balinalar"].values():
                wd["zirve"] = max(wd["zirve"], wd["simdi"])
            continue

        for wd in pos["balinalar"].values():
            wd["zirve"] = max(wd["zirve"], wd["simdi"])

        if ratio < 0.05:
            paper_sell(state, cfg, pos, pos["tokens"], price, liq, "balina cikti")
            close_position(state, mint, "balina tamamen çıktı")
            continue
        target = pos["toplam_alinan_token"] * ratio
        if target < pos["tokens"] * 0.97:
            sell = pos["tokens"] - target
            pct = 100 * sell / pos["tokens"]
            net = paper_sell(state, cfg, pos, sell, price, liq, f"balina satti %{100 * (1 - ratio):.0f}")
            add_signal(state, "sat", f"🔻 KISMİ SATIŞ {pos['sembol']}: balina sattı, bot da %{pct:.0f} sattı → {money2(net)}", {"mint": mint})


# ---------------------------------------------------------------- golge takip (filtre karnesi)

def add_shadow(state, cfg, p, sym, kind, reason, score=None):
    key = p["base"]
    if key in state["golge"] or key in state["acik"]:
        return
    state["golge"][key] = {"mint": key, "sembol": sym, "havuz": p["pool"], "tur": kind, "sebep": reason,
                           "ts": now_ts(), "fiyat": p["price"], "en_yuksek": p["price"], "en_dusuk": p["price"],
                           "son": p["price"], "guven": score}
    # en fazla 60 golge
    if len(state["golge"]) > 60:
        oldest = sorted(state["golge"].values(), key=lambda g: g["ts"])[0]["mint"]
        finish_shadow(state, oldest)


def update_shadows(state, cfg, info):
    for mint in list(state["golge"].keys()):
        g = state["golge"][mint]
        p = info.get(g["havuz"])
        if p and p["price"] > 0:
            g["son"] = p["price"]
            g["en_yuksek"] = max(g["en_yuksek"], p["price"])
            g["en_dusuk"] = min(g["en_dusuk"], p["price"])
        if now_ts() - g["ts"] > cfg["golge_takip_saat"] * 3600:
            finish_shadow(state, mint)


def finish_shadow(state, mint):
    g = state["golge"].pop(mint, None)
    if not g or g["fiyat"] <= 0:
        return
    hist = state.setdefault("golge_sonuc", [])
    hist.insert(0, {"sembol": g["sembol"], "tur": g["tur"], "sebep": g["sebep"], "ts": g["ts"], "guven": g.get("guven"),
                    "son_yuzde": round(100 * (g["son"] / g["fiyat"] - 1), 1),
                    "max_yuzde": round(100 * (g["en_yuksek"] / g["fiyat"] - 1), 1),
                    "min_yuzde": round(100 * (g["en_dusuk"] / g["fiyat"] - 1), 1)})
    state["golge_sonuc"] = hist[:200]


# ---------------------------------------------------------------- 2) tarama

DS_HEADERS = {"User-Agent": "defi-radar/2.3"}


def ds_get(url):
    try:
        r = requests.get(url, headers=DS_HEADERS, timeout=20)
        if r.status_code == 200:
            return r.json()
    except (requests.RequestException, ValueError):
        pass
    return None


def ds_pair(pr):
    created = pr.get("pairCreatedAt")
    return {"pool": pr["pairAddress"], "name": f"{(pr.get('baseToken') or {}).get('symbol', '?')} / {(pr.get('quoteToken') or {}).get('symbol', '?')}",
            "base": (pr.get("baseToken") or {}).get("address"), "quote": (pr.get("quoteToken") or {}).get("address"),
            "dex": pr.get("dexId") or "", "price": fnum(pr.get("priceUsd")), "liq": fnum((pr.get("liquidity") or {}).get("usd")),
            "vol24": fnum((pr.get("volume") or {}).get("h24")), "vol1": fnum((pr.get("volume") or {}).get("h1")),
            "created_ts": int(created / 1000) if created else None}


def find_pool(gt, mint):
    """Bir coinin en likit SOL/USDC/USDT havuzunu bul."""
    best = None
    for pr in ds_get(f"https://api.dexscreener.com/tokens/v1/solana/{mint}") or []:
        if not isinstance(pr, dict) or pr.get("chainId") != "solana" or not pr.get("pairAddress"):
            continue
        p = ds_pair(pr)
        if p["quote"] in QUOTE_MINTS and p["base"] == mint and (not best or p["liq"] > best["liq"]):
            best = p
    if best:
        return best
    res = gt.get(f"/networks/{NETWORK}/tokens/{mint}/pools")
    for item in (res or {}).get("data", []):
        p = parse_pool(item)
        if p["quote"] in QUOTE_MINTS and p["base"] == mint and (not best or p["liq"] > best["liq"]):
            best = p
    return best


def ds_discover(state):
    """DexScreener'dan yeni/ilgi goren Solana coinleri (GeckoTerminal limitini harcamaz)."""
    mints = []
    for url in ("https://api.dexscreener.com/token-profiles/latest/v1",
                "https://api.dexscreener.com/token-boosts/latest/v1",
                "https://api.dexscreener.com/token-boosts/top/v1"):
        for t in ds_get(url) or []:
            if isinstance(t, dict) and t.get("chainId") == "solana" and t.get("tokenAddress"):
                mints.append(t["tokenAddress"])
    mints = list(dict.fromkeys(mints))[:90]
    pools = {}
    for i in range(0, len(mints), 30):
        for pr in ds_get("https://api.dexscreener.com/tokens/v1/solana/" + ",".join(mints[i:i+30])) or []:
            if not isinstance(pr, dict) or pr.get("chainId") != "solana" or not pr.get("pairAddress"):
                continue
            p = ds_pair(pr)
            old = pools.get(p["pool"])
            if not old:
                pools[p["pool"]] = p
    funnel(state, "ds_havuz", len(pools))
    return pools


def refresh_pools(state, cfg, gt, cache):
    pools = ds_discover(state)
    all_sources = [
        (f"/networks/{NETWORK}/trending_pools", {"duration": "5m"}),
        (f"/networks/{NETWORK}/new_pools", {"page": 1}),
        (f"/networks/{NETWORK}/trending_pools", {"duration": "1h"}),
        (f"/networks/{NETWORK}/new_pools", {"page": 2}),
        (f"/networks/{NETWORK}/trending_pools", {"duration": "1h", "page": 2}),
        (f"/networks/{NETWORK}/new_pools", {"page": 3}),
        (f"/networks/{NETWORK}/trending_pools", {"duration": "6h"}),
        (f"/networks/{NETWORK}/pools", {"sort": "h24_tx_count_desc", "page": 1}),
        (f"/networks/{NETWORK}/pools", {"sort": "h24_volume_usd_desc", "page": 1}),
        (f"/networks/{NETWORK}/pools", {"sort": "h24_tx_count_desc", "page": 2}),
    ]
    k = state.get("kaynak_sira", 0)
    sources = [all_sources[k % len(all_sources)]]
    state["kaynak_sira"] = (k + 1) % len(all_sources)
    for path, params in sources:
        if time_left(cfg) < 30:
            break
        res = gt.get(path, params)
        for item in (res or {}).get("data", []):
            p = parse_pool(item)
            if p["pool"]:
                pools[p["pool"]] = p
    max_age = cfg["max_havuz_yasi_gun"] * 86400
    cands = []
    drop = {"cift": 0, "likidite": 0, "yas": 0}
    for p in pools.values():
        if p["quote"] not in QUOTE_MINTS or not p["base"] or p["base"] in QUOTE_MINTS:
            drop["cift"] += 1
            continue
        if p["liq"] < cfg["min_likidite_usd"]:
            drop["likidite"] += 1
            continue
        if p["created_ts"] and now_ts() - p["created_ts"] > max_age:
            drop["yas"] += 1
            continue
        if p["base"] in state["acik"]:
            continue
        # son 30 dk'da taranmis havuzu tekrar tarama
        last = cache.get(f"scan:{p['pool']}", {}).get("ts", 0)
        if now_ts() - last < 1200:
            continue
        cands.append(p)
    # once son 1 saatte hacmi en yuksek olanlar
    cands.sort(key=lambda x: (x["vol1"], x["vol24"]), reverse=True)
    funnel(state, "havuz", len(pools))
    funnel(state, "aday_havuz", len(cands))
    log(f"{len(pools)} havuz alindi, {len(cands)} taranacak aday (elenen: cift {drop['cift']}, likidite {drop['likidite']}, yas {drop['yas']})")
    return cands


def scan_pool(state, cfg, gt, rpc, p):
    cache = state["kontrol_cache"]
    cache[f"scan:{p['pool']}"] = {"ts": now_ts()}
    min_trade = max(1000, cfg["min_balina_alim_usd"] / 10)
    res = gt.get(f"/networks/{NETWORK}/pools/{p['pool']}/trades",
                 {"trade_volume_in_usd_greater_than": int(min_trade)})
    trades = (res or {}).get("data", [])
    funnel(state, "taranan_havuz")
    mint = p["base"]
    window_start = now_ts() - cfg["balina_son_alim_saat"] * 3600
    agg = {}
    for t in trades:
        a = t.get("attributes", {})
        w = a.get("tx_from_address")
        if not w:
            continue
        d = agg.setdefault(w, {"buy": 0.0, "sell": 0.0, "buy_tok": 0.0, "sell_tok": 0.0, "son_alim": 0, "n_buy": 0,
                               "pv_tok": 0.0, "sell24": 0.0})
        v = fnum(a.get("volume_in_usd"))
        ts = parse_iso(a.get("block_timestamp")) or 0
        if a.get("kind") != "buy":
            d["sell24"] += v
        # sadece taze islemler sayilir: balina SIMDI topluyor mu?
        if ts < window_start:
            continue
        if a.get("kind") == "buy":
            d["buy"] += v
            d["n_buy"] += 1
            d["son_alim"] = max(d["son_alim"], ts)
            if a.get("to_token_address") == mint:
                d["buy_tok"] += fnum(a.get("to_token_amount"))
                px = fnum(a.get("price_to_in_usd"))
                if px > 0:
                    d["pv_tok"] += v / px
        else:
            d["sell"] += v
            if a.get("from_token_address") == mint:
                d["sell_tok"] += fnum(a.get("from_token_amount"))
    whales = []
    for w, d in agg.items():
        if d["buy"] < cfg["min_balina_alim_usd"]:
            continue
        # balinanin ortalama giris fiyati: iki yoldan hesaplanir, guncel fiyata tutarli olan secilir
        cands = [x for x in ((d["buy"] / d["pv_tok"]) if d["pv_tok"] > 0 else 0,
                             (d["buy"] / d["buy_tok"]) if d["buy_tok"] > 0 else 0) if x > 0]
        d["vwap"] = min(cands, key=lambda x: abs(math.log(x / p["price"]))) if cands and p["price"] > 0 else 0
        d["veri_tutarsiz"] = bool(d["vwap"]) and not (1 / 15 < p["price"] / d["vwap"] < 15)
        whales.append((w, d))
    whales.sort(key=lambda x: x[1]["buy"], reverse=True)
    funnel(state, "balina_adayi", len(whales))
    if whales:
        log(f"{p['name']}: {len(trades)} buyuk islem, {len(whales)} balina adayi")
    n_whales = len(whales)
    for w, d in whales[:3]:
        if time_left(cfg) < 25:
            return
        if evaluate(state, cfg, gt, rpc, p, w, d, n_whales):
            return


def check_token(gt, mint, cache):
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
        "gelistirici_yuzde": fnum(a.get("developer_holding_percentage"), -1),
        "gt_puan": fnum(a.get("gt_score"), -1),
        "bulundu": bool(a),
    }
    cache[key] = {"ts": now_ts(), "v": v}
    return v


def free_cash(state, cfg):
    total = state["nakit_usd"] + sum(p["tokens"] * p.get("son_fiyat", 0) for p in state["acik"].values())
    reserve = total * cfg["nakit_rezerv_yuzde"] / 100
    return max(0.0, state["nakit_usd"] - reserve)


def score_signal(cfg, state, p, d, wallet_usd, fresh, n_whales, chase_pct, wallet):
    s = 0.0
    # balinanin bu coine bastigi para (20k -> 0, 250k+ -> 30)
    s += 30 * min(1, max(0, math.log10(d["buy"] / cfg["min_balina_alim_usd"]) / math.log10(12.5)))
    # cuzdan buyuklugu (200k -> 0, 5M+ -> 20)
    s += 20 * min(1, max(0, math.log10(wallet_usd / cfg["min_balina_cuzdan_usd"]) / math.log10(25)))
    if fresh:
        s += 10
    s += min(20, 10 * (n_whales - 1))
    # balinanin giris fiyatina yakinlik
    s += 10 * max(0, 1 - max(0, chase_pct) / max(1, cfg["max_kovalama_yuzde"]))
    if p["liq"] >= 200000:
        s += 10
    elif p["liq"] >= 80000:
        s += 5
    k = state["karne"].get(wallet)
    if k:
        s += 8 * k["kazanc"] - 15 * k["kayip"]
    return round(max(0, min(100, s)))


def token_reasons(tok, cfg, p, wallet):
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
        reasons.append(f"top10 cüzdan payı %{tok['top10']:.0f}")
    if tok["gelistirici_yuzde"] > cfg["max_gelistirici_yuzde"]:
        reasons.append(f"geliştirici %{tok['gelistirici_yuzde']:.0f} tutuyor")
    if 0 <= tok["gt_puan"] < cfg["min_gt_puani"]:
        reasons.append(f"GeckoTerminal puanı düşük ({tok['gt_puan']:.0f})")
    if tok["cg_id"] and p.get("created_ts") and now_ts() - p["created_ts"] > 7 * 86400:
        reasons.append("büyük ihtimalle borsada var")
    if tok["gelistirici"] and tok["gelistirici"] == wallet:
        reasons.append("balina = coinin yaratıcısı")
    return reasons


def count_reasons(state, reasons):
    funnel(state, "elenen")
    for r in reasons:
        funnel(state, "neden:" + re.sub(r"\s%?\d[\d.,]*%?\$?", "", r.split(" (")[0]).strip())


def add_watch(state, cfg, wallet, sym, reason, wallet_usd):
    w = state["izleme"].get(wallet)
    if w:
        w["son_gorulme"] = iso()
        return
    k = state["karne"].get(wallet)
    if k and k["kayip"] >= 2 and k["kazanc"] == 0:
        return
    state["izleme"][wallet] = {"eklenme": iso(), "eklenme_ts": now_ts(), "kaynak": sym, "neden": reason,
                               "cuzdan_usd": round(wallet_usd), "son_sig": None, "yakalanan": 0,
                               "son_alim": None, "son_gorulme": iso()}
    if len(state["izleme"]) > cfg["max_izlenen_cuzdan"]:
        def prio(item):
            kk = state["karne"].get(item[0], {"kazanc": 0, "kayip": 0})
            return (kk["kazanc"] - kk["kayip"], item[1].get("yakalanan", 0), item[1]["eklenme_ts"])
        worst = min(state["izleme"].items(), key=prio)[0]
        state["izleme"].pop(worst)
    funnel(state, "izlemeye_alinan")
    add_signal(state, "izle", f"👁 İZLEMEYE ALINDI {short(wallet)}: {sym} coininde gerçek balina ({reason}). "
                              f"Bir sonraki alımında bot dakikalar içinde girecek.", {"cuzdan": wallet}, notify=False)


def open_position(state, cfg, p, sym, wallet, held, score, buy_usd, whale_price, fresh, n_whales, wallet_usd, chase, kaynak):
    mint = p["base"]
    size = (cfg["islem_yuksek_usd"] if score >= cfg["yuksek_guven_puani"]
            else cfg["islem_orta_usd"] if score >= cfg["orta_guven_puani"] else cfg["islem_dusuk_usd"])
    if len(state["acik"]) >= cfg["max_acik_pozisyon"] or free_cash(state, cfg) < size:
        add_shadow(state, cfg, p, sym, "kaçırıldı", "yer/nakit yoktu", score)
        add_signal(state, "red", f"⏸ {sym}: iyi sinyal (puan {score}) ama boş yer ya da nakit yok, gölgede izleniyor",
                   {"mint": mint, "cuzdan": wallet}, notify=False)
        return False
    pos = {
        "mint": mint, "sembol": sym, "havuz": p["pool"], "dex": p["dex"],
        "acilis": iso(), "acilis_ts": now_ts(), "guven": score, "kaynak": kaynak,
        "giris_fiyat": p["price"], "giris_likidite": p["liq"], "balina_giris_fiyat": whale_price,
        "son_fiyat": p["price"], "son_likidite": p["liq"], "zirve_fiyat": p["price"], "zirve_deger": 0,
        "tokens": 0.0, "toplam_alinan_token": 0.0, "maliyet_usd": 0.0, "ort_maliyet_fiyat": 0,
        "toplam_yatirilan": 0.0, "gerceklesen_kar": 0.0, "satis_usd": 0.0,
        "ekleme_sayisi": 0, "balina_oran": 1.0, "kar_alindi": False,
        "balinalar": {wallet: {"zirve": held, "simdi": held}},
        "balina_alim_usd": round(buy_usd), "taze_cuzdan": fresh, "balina_sayisi": n_whales,
    }
    if paper_buy(state, cfg, pos, size, p["price"], p["liq"], f"balina {short(wallet)} {money(buy_usd)} aldi, puan {score}") <= 0:
        return False
    state["acik"][mint] = pos
    funnel(state, "alim")
    tag = ", TAZE cüzdan" if fresh else ""
    extra = f", {n_whales} balina birden" if n_whales > 1 else ""
    how = "İzlenen balina az önce" if kaynak == "izleme" else "Balina"
    add_signal(state, "al",
               f"🐋 ALIM {sym} (güven {score}/100): {how} {short(wallet)}{tag}{extra} {money(buy_usd)} aldı"
               f"{f', cüzdanı ~{money(wallet_usd)}' if wallet_usd else ''}. Bot sanal {money2(size)} ile girdi. "
               f"Balinanın girişine göre fiyat %{chase:+.0f}, likidite {money(p['liq'])}.\n"
               f"https://www.geckoterminal.com/solana/pools/{p['pool']}",
               {"mint": mint, "cuzdan": wallet})
    return True


def evaluate(state, cfg, gt, rpc, p, wallet, d, n_whales):
    mint = p["base"]
    cache = state["kontrol_cache"]
    ck = f"{wallet}:{mint}"
    if ck in cache and now_ts() - cache[ck]["ts"] < 6 * 3600:
        return False
    cache[ck] = {"ts": now_ts()}

    pool_sym = (p["name"].split(" / ")[0] or "?").strip()

    def reject(sym, reasons, shadow=True):
        count_reasons(state, reasons)
        add_signal(state, "red", f"❌ {sym}: {short(wallet)} {money(d['buy'])} aldı ama elendi → {', '.join(reasons)}",
                   {"mint": mint, "cuzdan": wallet}, notify=False)
        if shadow:
            add_shadow(state, cfg, p, sym, "elendi", ", ".join(reasons))
        return False

    k = state["karne"].get(wallet)
    if k and k["kayip"] >= 2 and k["kazanc"] == 0:
        return reject(pool_sym, ["bu balina daha önce 2 kez zarar ettirdi"], shadow=False)

    if d.get("veri_tutarsiz"):
        return reject(pool_sym, ["işlem fiyatları tutarsız (sahte hacim şüphesi)"])
    if p["liq"] > 0 and p["vol24"] / p["liq"] > cfg["max_hacim_likidite_kat"]:
        return reject(pool_sym, [f"hacim likiditenin {p['vol24'] / p['liq']:.0f} katı (sahte hacim şüphesi)"])
    if d["sell"] > d["buy"] * cfg["max_balina_satis_orani"] or d.get("sell24", 0) > d["buy"] * 1.5:
        return reject(pool_sym, ["balina zaten satıyor"])
    chase = (100 * (p["price"] / d["vwap"] - 1)) if d["vwap"] > 0 else 0
    late = chase > cfg["max_kovalama_yuzde"]

    tok = check_token(gt, mint, cache)
    sym = tok["sembol"] if tok["sembol"] != "?" else pool_sym
    reasons = token_reasons(tok, cfg, p, wallet)
    if reasons:
        if late:
            reasons.append(f"fiyat balinanın girişinden %{chase:,.0f} yukarıda".replace(",", "."))
        return reject(sym, reasons)

    # cuzdan (RPC)
    held = rpc.token_balance(wallet, mint)
    if held is None:
        cache.pop(ck, None)  # Solana baglantisi calismadi: sonra tekrar denenecek
        log(f"  {sym}: Solana baglantisi yok ({rpc.aktif()}), cuzdan kontrol edilemedi")
        funnel(state, "rpc_hatasi")
        return False
    if held <= 0:
        return reject(sym, ["balina coini artık tutmuyor (al-sat botu)"], shadow=False)
    if d["buy_tok"] > 0 and held < (d["buy_tok"] - d["sell_tok"]) * cfg["min_balina_tutma_orani"]:
        return reject(sym, ["balina aldığının çoğunu elden çıkarmış"])
    sol = rpc.sol_balance(wallet) or 0.0
    usdc = rpc.token_balance(wallet, USDC_MINT) or 0.0
    usdt = rpc.token_balance(wallet, USDT_MINT) or 0.0
    wallet_usd = sol * state.get("sol_fiyat", 0) + usdc + usdt + held * p["price"]
    n_tx, first_ts = rpc.wallet_age(wallet)
    age_days = (now_ts() - first_ts) / 86400 if first_ts else None
    fresh = age_days is not None and age_days <= cfg["taze_cuzdan_gun"]
    if wallet_usd < cfg["min_balina_cuzdan_usd"]:
        return reject(sym, [f"cüzdan küçük ({money(wallet_usd)})"])

    funnel(state, "gercek_balina")
    wrec = state["balinalar"].setdefault(wallet, {"ilk_gorulme": iso(), "coinler": []})
    wrec.update({"cuzdan_usd": round(wallet_usd), "sol": round(sol, 2), "stable": round(usdc + usdt),
                 "taze": fresh, "yas_gun": round(age_days, 1) if age_days is not None else None,
                 "islem_sayisi": n_tx, "son_gorulme": iso()})
    if mint not in wrec["coinler"]:
        wrec["coinler"].append(mint)

    # gec kalindiysa: girme ama cuzdani izlemeye al, bir sonraki alimini erken yakala
    if late:
        count_reasons(state, ["geç kalındı, cüzdan izlemeye alındı"])
        add_shadow(state, cfg, p, sym, "elendi", f"geç kalındı (%{chase:.0f})")
        add_watch(state, cfg, wallet, sym, f"{money(d['buy'])} aldı, fiyat çoktan %{chase:.0f} yükselmişti", wallet_usd)
        return False

    score = score_signal(cfg, state, p, d, wallet_usd, fresh, n_whales, chase, wallet)
    add_watch(state, cfg, wallet, sym, f"{money(d['buy'])} aldı", wallet_usd)
    if score < cfg["min_guven_puani"]:
        add_shadow(state, cfg, p, sym, "düşük puan", f"güven puanı {score}", score)
        add_signal(state, "red", f"❌ {sym}: gerçek balina ({short(wallet)}, {money(d['buy'])}) ama güven puanı düşük ({score})",
                   {"mint": mint, "cuzdan": wallet}, notify=False)
        funnel(state, "neden:güven puanı düşük")
        return False
    return open_position(state, cfg, p, sym, wallet, held, score, d["buy"], d["vwap"], fresh, n_whales, wallet_usd, chase, "tarama")


# ---------------------------------------------------------------- 3) izlenen cuzdanlar

def parse_swap(tx, wallet, sol_price):
    """Cuzdanin bu islemde SOL/USDC/USDT verip aldigi coini bul."""
    meta = tx.get("meta") or {}
    if meta.get("err"):
        return None
    try:
        keys = [k["pubkey"] if isinstance(k, dict) else k for k in tx["transaction"]["message"]["accountKeys"]]
    except (KeyError, TypeError):
        return None
    la = meta.get("loadedAddresses") or {}
    keys += (la.get("writable") or []) + (la.get("readonly") or [])
    sol_delta = 0.0
    if wallet in keys:
        i = keys.index(wallet)
        try:
            sol_delta = (meta["postBalances"][i] - meta["preBalances"][i]) / 1e9
            if i == 0:
                sol_delta += meta.get("fee", 0) / 1e9
        except (KeyError, IndexError):
            pass
    deltas = {}
    for lst, sign in ((meta.get("preTokenBalances"), -1), (meta.get("postTokenBalances"), 1)):
        for b in lst or []:
            if b.get("owner") != wallet:
                continue
            m = b.get("mint")
            deltas[m] = deltas.get(m, 0.0) + sign * fnum((b.get("uiTokenAmount") or {}).get("uiAmountString"))
    sol_delta += deltas.pop(SOL_MINT, 0.0)
    stable = deltas.pop(USDC_MINT, 0.0) + deltas.pop(USDT_MINT, 0.0)
    spent = max(0.0, -sol_delta) * sol_price + max(0.0, -stable)
    got = [(m, a) for m, a in deltas.items() if a > 0]
    if len(got) != 1 or spent <= 0:
        return None
    m, a = got[0]
    return {"mint": m, "tokens": a, "usd": spent, "price": spent / a, "ts": tx.get("blockTime")}


def monitor_watchlist(state, cfg, gt, rpc):
    sp = state.get("sol_fiyat", 0)
    if not sp or not state["izleme"]:
        return
    for wallet, w in list(state["izleme"].items()):
        if time_left(cfg) < 25:
            return
        sigs = rpc.signatures(wallet, 15, w.get("son_sig"))
        if sigs is None:
            return  # baglanti yok
        w["son_kontrol"] = now_ts()
        if not sigs:
            continue
        first = w.get("son_sig") is None
        w["son_sig"] = sigs[0].get("signature") or w.get("son_sig")
        for sg in reversed(sigs[:6]):
            if not sg.get("signature") or sg.get("err") or (sg.get("blockTime") and now_ts() - sg["blockTime"] > 900):
                continue
            # ilk kontrolde sadece izlemeye alindiktan sonraki islemlere bak
            if first and (sg.get("blockTime") or 0) < w.get("eklenme_ts", now_ts()):
                continue
            tx = rpc.tx(sg["signature"])
            if not tx:
                continue
            sw = parse_swap(tx, wallet, sp)
            if not sw or sw["mint"] in QUOTE_MINTS:
                continue
            if sw["mint"] in state["acik"]:
                pos = state["acik"][sw["mint"]]
                if wallet not in pos["balinalar"]:
                    bal = rpc.token_balance(wallet, sw["mint"])
                    pos["balinalar"][wallet] = {"zirve": bal or sw["tokens"], "simdi": bal or sw["tokens"]}
                    pos["balina_sayisi"] = len(pos["balinalar"])
                    add_signal(state, "balina", f"🐋🐋 {pos['sembol']}: izlenen ikinci balina da girdi ({short(wallet)}, {money(sw['usd'])})",
                               {"mint": sw["mint"], "cuzdan": wallet})
                continue
            if sw["usd"] < cfg["izlenen_min_alim_usd"]:
                continue
            w["son_alim"] = iso()
            w["yakalanan"] = w.get("yakalanan", 0) + 1
            funnel(state, "izlenen_alim")
            copy_watched_buy(state, cfg, gt, rpc, wallet, w, sw)


def copy_watched_buy(state, cfg, gt, rpc, wallet, w, sw):
    mint = sw["mint"]
    p = find_pool(gt, mint)
    if not p or p["price"] <= 0:
        log(f"  izlenen {short(wallet)} {short(mint)} aldi ama havuz bulunamadi")
        return
    sym = (p["name"].split(" / ")[0] or "?").strip()
    reasons = []
    if p["liq"] < cfg["min_likidite_usd"]:
        reasons.append(f"likidite düşük ({money(p['liq'])})")
    if p["created_ts"] and now_ts() - p["created_ts"] > cfg["max_havuz_yasi_gun"] * 86400:
        reasons.append("eski coin")
    ratio = p["price"] / sw["price"] if sw["price"] > 0 else 1
    chase = 100 * (ratio - 1)
    if not (1 / 15 < ratio < 15):
        reasons.append("fiyat verisi tutarsız")
    elif chase > cfg["max_kovalama_yuzde"]:
        reasons.append(f"fiyat balinanın alımından %{chase:.0f} yukarıda")
    if not reasons:
        tok = check_token(gt, mint, state["kontrol_cache"])
        if tok["sembol"] != "?":
            sym = tok["sembol"]
        reasons = token_reasons(tok, cfg, p, wallet)
    if reasons:
        count_reasons(state, reasons)
        add_signal(state, "red", f"❌ {sym}: izlenen balina {short(wallet)} {money(sw['usd'])} aldı ama elendi → {', '.join(reasons)}",
                   {"mint": mint, "cuzdan": wallet}, notify=False)
        add_shadow(state, cfg, p, sym, "elendi", ", ".join(reasons))
        return
    held = rpc.token_balance(wallet, mint) or sw["tokens"]
    d = {"buy": sw["usd"]}
    wallet_usd = max(w.get("cuzdan_usd", 0), cfg["min_balina_cuzdan_usd"])
    score = min(100, score_signal(cfg, state, p, d, wallet_usd, False, 1, chase, wallet) + cfg["izleme_puan_bonusu"])
    if score < cfg["min_guven_puani"]:
        add_shadow(state, cfg, p, sym, "düşük puan", f"güven puanı {score}", score)
        add_signal(state, "red", f"❌ {sym}: izlenen balina {short(wallet)} {money(sw['usd'])} aldı ama güven puanı düşük ({score})",
                   {"mint": mint, "cuzdan": wallet}, notify=False)
        return
    open_position(state, cfg, p, sym, wallet, held, score, sw["usd"], sw["price"], False, 1, w.get("cuzdan_usd", 0), chase, "izleme")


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
    if not state["equity"] or now_ts() - state["equity"][-1][0] >= 240:
        state["equity"].append([now_ts(), round(total, 2)])
    state["equity"] = state["equity"][-4000:]


def prune_cache(state):
    cutoff = now_ts() - 24 * 3600
    state["kontrol_cache"] = {k: v for k, v in state["kontrol_cache"].items() if v.get("ts", 0) > cutoff}


def persist(state, cfg, gt, rpc):
    snapshot(state)
    state["son_calisma"] = iso()
    state["son_calisma_ts"] = now_ts()
    state["ayarlar"] = cfg
    state["rpc"] = {"aktif": rpc.aktif(), "durum": rpc.durum}
    state["log"] = (LOG + ["---"] + state.get("log_eski", []))[:300]
    save_json(STATE_PATH, state)


def main():
    cfg = load_config()
    state = load_json(STATE_PATH, None)
    if "--sifirla" in sys.argv or not state:
        state = new_state(cfg)
        if os.path.exists(TRADES_CSV):
            os.remove(TRADES_CSV)
        log("Yeni sanal kasa: " + money2(cfg["baslangic_bakiye_usd"]))
    state = migrate(state, cfg)
    state["log_eski"] = [l for l in state.get("log", []) if l != "---"][:200]
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if state.get("huni_gun") != today:
        state["huni_dun"] = state.get("huni", {})
        state["huni"] = {}
        state["huni_gun"] = today

    gt = GT(cfg["gt_istek_arasi_saniye"])
    rpc = RPC()
    log(f"Basladi. Nakit {state['nakit_usd']:.2f}$, acik {len(state['acik'])}, golge {len(state['golge'])}")

    last_manage = 0.0
    last_refresh = 0.0
    last_watch = 0.0
    queue = []
    try:
        update_sol_price(state, gt)
        if rpc.call("getSlot", []) is None:
            log("UYARI: Solana baglantisi kurulamadi, balina cuzdanlari kontrol edilemeyecek")
        else:
            log(f"Solana baglantisi: {rpc.aktif()}")
        while time_left(cfg) > 20:
            if time.time() - last_manage >= cfg["pozisyon_kontrol_saniye"]:
                manage_positions(state, cfg, gt, rpc)
                last_manage = time.time()
                persist(state, cfg, gt, rpc)
                continue
            if state["izleme"] and time.time() - last_watch >= cfg["izleme_kontrol_saniye"]:
                monitor_watchlist(state, cfg, gt, rpc)
                last_watch = time.time()
                continue
            if not queue or time.time() - last_refresh >= cfg["havuz_yenileme_saniye"]:
                queue = refresh_pools(state, cfg, gt, state["kontrol_cache"])
                last_refresh = time.time()
                if not queue:
                    time.sleep(min(20, max(0, time_left(cfg) - 20)))
                continue
            p = queue.pop(0)
            if len(state["acik"]) >= cfg["max_acik_pozisyon"]:
                time.sleep(min(15, max(0, time_left(cfg) - 20)))
                continue
            scan_pool(state, cfg, gt, rpc, p)
    except Exception as e:  # durum her halukarda kaydedilsin
        import traceback
        log(f"HATA: {type(e).__name__}: {e}")
        traceback.print_exc()

    prune_cache(state)
    log(f"Bitti. GT {gt.calls} istek, RPC {rpc.calls} istek, toplam {state.get('toplam_deger')}$")
    persist(state, cfg, gt, rpc)
    state.pop("log_eski", None)
    save_json(STATE_PATH, state)


if __name__ == "__main__":
    main()
