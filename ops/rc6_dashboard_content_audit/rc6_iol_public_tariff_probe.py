"""Uncredentialed, bounded one-request source custody; no broker API or runtime."""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import unicodedata
from urllib.request import Request, build_opener, HTTPRedirectHandler

URL = "https://www.invertironline.com/tarifas"
MAX = 4 * 1024 * 1024

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

class PublicText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skip = 0
        self.parts = []
    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript"):
            self.skip += 1
    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript") and self.skip:
            self.skip -= 1
    def handle_data(self, data):
        if not self.skip and data.strip():
            self.parts.append(data)

def normalized(data):
    p = PublicText()
    p.feed(data.decode("utf-8", errors="strict"))
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", " ".join(p.parts))).strip()

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True, type=Path)
    out=ap.parse_args().out
    out.mkdir(parents=True, exist_ok=True)
    opener=build_opener(NoRedirect())
    with opener.open(Request(URL, method="GET", headers={"User-Agent":"POROTA-Source-Audit/1.0","Accept":"text/html"}), timeout=25) as r:
        if r.status!=200 or r.geturl()!=URL:
            raise ValueError("PUBLIC_SOURCE_IDENTITY")
        body=r.read(MAX+1)
        modified=r.headers.get("Last-Modified")
        content_type=r.headers.get("Content-Type","")
    captured_at=datetime.now(timezone.utc).isoformat()
    if not (0<len(body)<=MAX and "text/html" in content_type.lower()):
        raise ValueError("PUBLIC_SOURCE_BODY_SCOPE")
    text=normalized(body)
    lo=text.casefold()
    pos=lo.find("acciones, bonos, cedears, etfs, ons y opciones")
    if pos<0:
        raise ValueError("PUBLIC_SOURCE_TIER_SECTION_ABSENT")
    section=lo[pos:pos+650]
    rights=lo.find("derechos de mercado")
    rights_section=lo[rights:rights+1100] if rights>=0 else ""
    intraday=lo.find("operatoria intradiaria")
    intra_section=lo[intraday:intraday+1300] if intraday>=0 else ""
    checks={
        "equity_family_group": pos>=0,
        "gold_0_5_pct": bool(re.search(r"gold.{0,100}0[.,]5\s*%",section)),
        "platinum_0_3_pct": bool(re.search(r"platinum.{0,100}0[.,]3\s*%",section)),
        "black_0_1_pct": bool(re.search(r"black.{0,100}0[.,]1\s*%",section)),
        "equity_market_right_0_05_pct_plus_iva":bool(re.search(r"acciones y cedears.{0,50}0[.,]05\s*%\s*\+\s*iva",rights_section)),
        "intraday_equal_symbol_day_term_currency_and_qty": all(x in intra_section for x in ("mismo símbolo","mismo día","plazo de liquidación","moneda","cantidad igual o menor")),
        "vat_except_exempt": "iva salvo instrumentos exentos" in lo,
        "prev_month_volume": "mes anterior" in lo,
        "additional_custody_unquantified": "costo de custodia" in lo,
    }
    receipt={"schema":"rc6.iol.public-tariff-observation.v1","source_url":URL,"captured_at":captured_at,
             "http_status":200,"http_requests":1,"raw_body_sha256":sha256(body).hexdigest(),
             "normalized_text_sha256":sha256(text.encode()).hexdigest(),"body_bytes":len(body),
             "last_modified":modified,"checks":checks,"all_checks_passed":all(checks.values()),
             "account_tariff_verified":False,"historical_effective_at_verified":False,
             "operator_or_entry_authority":False,"real_orders_sent":0}
    (out/"public-source.html").write_bytes(body)
    (out/"receipt.json").write_text(json.dumps(receipt,sort_keys=True,indent=2)+"\n")
    print(json.dumps(receipt,sort_keys=True))
    if not receipt["all_checks_passed"]:
        raise SystemExit(3)

if __name__=="__main__":
    main()
