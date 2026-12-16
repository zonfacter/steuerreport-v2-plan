"""Jupiter-Perpetuals anhand abgeschlossener Positionsfolgen offline prüfen.

Ein rechnerischer Abgleich ist keine steuerliche Zuordnung. Dieses Modul hat
keinen Schreibzugriff auf den Bestand und lädt keine Daten von Anbietern.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections import Counter
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal as D
from decimal import localcontext
from hashlib import sha256
from io import StringIO
from pathlib import Path

from steuerreport_v2.domain.historical_fx import (
    FX_POLICY_ID,
    MAX_REFERENCE_AGE_DAYS,
    select_fx_reference,
)

ALPHA = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
PROG = "PERPHjGBqRHArX4DySjwM6UJHiR3sWAatqfdBS2qQJu"
SOL = "So11111111111111111111111111111111111111112"
BTC = "3NZ9JMVBmGAqocybic2c7LQCJScmgsAZ6vQqTDzcqmJh"
TOKEN = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
SYSTEM = "11111111111111111111111111111111"
TAG = bytes.fromhex("e445a52e51cb9a1d")
TYPEN = {
    sha256(("event:" + name + "Event").encode()).digest()[:8]: k
    for name, k in [
        ("IncreasePosition", "mehr"),
        ("DecreasePosition", "weniger"),
        ("LiquidateFullPosition", "liquidiert"),
        ("CreatePositionRequest", "auf"),
        ("ClosePositionRequest", "zu"),
        ("IncreasePositionPreSwap", "tausch"),
    ]
}
SPALTEN = [
    "Transaction ID",
    "Created at",
    "Asset",
    "Position",
    "Position change",
    "Order type",
    "Trade size ($)",
    "Execution price ($)",
    "Deposit / Withdraw ($)",
    "Profit / Loss ($)",
    "Trade fee ($)",
    "Liquidation fee ($)",
]
MIO = D(1000000)


class Abweichung(ValueError):
    """Prüfung ohne Summen beenden."""


def pruefe(wert, grund):
    if not wert:
        raise Abweichung(grund)


def einzeln(seq, grund):
    werte = list(seq)
    pruefe(len(werte) == 1, grund)
    return werte[0]


def dec(s, optional=False):
    s = str(s).strip()
    if optional and not s:
        return D(0)
    pruefe(re.fullmatch(r"[+-]?[0-9]{1,14}(?:[.,][0-9]{1,24})?", s), "Zahl nicht eindeutig")
    return D(s.replace(",", "."))


def b58(s):
    pruefe(isinstance(s, str) and 1 <= len(s) <= 620, "Base58-Länge")
    pruefe(all(c in ALPHA for c in s), "Base58-Zeichen")
    n = 0
    for c in s:
        n = n * 58 + ALPHA.index(c)
    return bytes(len(s) - len(s.lstrip("1"))) + n.to_bytes((n.bit_length() + 7) // 8, "big")


def enc(d):
    n = int.from_bytes(d, "big")
    chars = ""
    while n:
        n, i = divmod(n, 58)
        chars = ALPHA[i] + chars
    return (len(d) - len(d.lstrip(b"\0"))) * "1" + chars


# Der Export enthält englische Abkürzungen unabhängig von der Sprache
# des Desktop- oder Docker-Hosts. Ausschlaggebend ist der GMT-Offset.
_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
_DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def zeit(s: str) -> datetime:
    match = re.fullmatch(
        r"([A-Z][a-z]{2}) ([A-Z][a-z]{2}) (\d{1,2}) (\d{4}) "
        r"(\d{2}):(\d{2}):(\d{2}) GMT([+-])(\d{2}):?(\d{2})(?:\s+\([^()]*\))?",
        s,
    )
    pruefe(match, "Zeitstempel ohne eindeutigen GMT-Offset")
    wd, mon, day, year, hour, minute, second, sign, zh, zm = match.groups()
    pruefe(mon in _MONTHS and int(zm) < 60 and int(zh) <= 14, "Monat oder UTC-Offset")
    offset = timedelta(hours=int(zh), minutes=int(zm))
    pruefe(offset <= timedelta(hours=14), "UTC-Offset")
    zone = timezone(offset if sign == "+" else -offset)
    at = datetime(int(year), _MONTHS.index(mon) + 1, int(day), int(hour), int(minute), int(second), tzinfo=zone)
    pruefe(_DAYS[at.weekday()] == wd, "Wochentag")
    return at.astimezone(UTC)


def lese_csv(f):
    r = csv.reader(f, skipinitialspace=True, strict=True)
    spalten = [s.strip() for s in next(r)]
    pruefe(set(SPALTEN) <= set(spalten) and len(spalten) == len(set(spalten)), "CSV-Spalten")
    rows = {}
    for zeile in r:
        if not zeile:
            continue
        pruefe(len(zeile) == len(spalten) and len(rows) < 5000, "CSV-Zeilen")
        row = dict(zip(spalten, (s.strip() for s in zeile), strict=True))
        key = re.sub(r"^https://(?:solscan\.io|explorer\.solana\.com)/tx/", "", row["Transaction ID"])
        pruefe(key not in rows and len(b58(key)) == 64, "Doppelte oder ungültige CSV-Kennung")
        rows[key] = (r.line_num, row, zeit(row["Created at"]))
    pruefe(rows, "CSV ist leer")
    return rows


def ohne_doppel(pairs):
    pruefe(len(pairs) == len(dict(pairs)), "Doppeltes JSON-Feld")
    return dict(pairs)


def json_zeilen(f):
    for line in f:
        pruefe(1 <= len(line) <= 2_000_000, "JSON-Zeilenlänge")
        value = json.loads(line, object_pairs_hook=ohne_doppel, parse_constant=lambda _: dec("kein Wert"))
        if "result" in value:
            pruefe("error" not in value and "transaction" not in value, "Widersprüchliche RPC-Antwort")
            value = value["result"]
        yield value


def datum(s) -> date:
    pruefe(isinstance(s, str) and len(s) == 10 and date.fromisoformat(s).isoformat() == s, "FX-Datum")
    return date.fromisoformat(s)


def fx_kurse(raw: bytes, days: set[date]):
    """Eine ungerundete USD/EUR-Originalantwort im Frankfurter-v1-Format."""
    document = json.loads(
        raw.decode("utf-8-sig"),
        object_pairs_hook=ohne_doppel,
        parse_float=D,
        parse_constant=lambda _: dec("kein Wert"),
    )
    pruefe(
        isinstance(document, dict)
        and document.get("base") == "USD"
        and type(document.get("amount")) in (D, int)
        and document["amount"] == 1,
        "FX-Basis",
    )
    rates = document["rates"]
    if "date" in document:
        pruefe(not {"start_date", "end_date"}.intersection(document), "FX-Zeitraum")
        rates = {document["date"]: rates}
    if "start_date" in document or "end_date" in document:
        start, end = datum(document["start_date"]), datum(document["end_date"])
        pruefe(start <= end and all(start <= datum(k) <= end for k in rates), "FX-Zeitraum")
    pruefe(isinstance(rates, dict) and 0 < len(rates) <= 10000, "FX-Umfang")
    observed = {}
    for key, quotes in rates.items():
        rate = quotes["EUR"]
        pruefe(type(rate) in (D, int) and 0 < rate < 100 and D(rate).as_tuple().exponent >= -24, "FX-Kurs")
        observed[datum(key)] = {"base": "USD", "quote": "EUR", "date": key, "rate": rate, "source": "frankfurter"}
    result = {}
    for day in sorted(days):
        options = [
            observed[d] for i in range(MAX_REFERENCE_AGE_DAYS + 1) if (d := day - timedelta(days=i)) in observed
        ]
        ref = select_fx_reference(options, day)
        pruefe(ref is not None, "Kein gültiger USD/EUR-Quelltag für " + day.isoformat())
        result[day] = ref.rate_eur_per_usd, ref.reference_date
    return result


def konto(tx, nr):
    pruefe(type(nr) is int and 0 <= nr < len(tx["transaction"]["message"]["accountKeys"]), "Kontenindex")
    return tx["transaction"]["message"]["accountKeys"][nr]["pubkey"]


def saldo(tx, key):
    idx = einzeln(
        (i for i, v in enumerate(tx["transaction"]["message"]["accountKeys"]) if v["pubkey"] == key),
        "Fehlendes oder doppeltes Konto",
    )
    return tx["meta"]["preBalances"][idx], tx["meta"]["postBalances"][idx]


def token_delta(tx, owner):
    werte = Counter()
    seen = set()
    for sign, k in [(-1, "preTokenBalances"), (1, "postTokenBalances")]:
        for z in tx["meta"][k]:
            idx = z["accountIndex"]
            pruefe(
                type(idx) is int and (k, idx) not in seen and 0 <= idx < len(tx["meta"]["preBalances"]),
                "Tokenkonten",
            )
            seen.add((k, idx))
            if z["owner"] == owner:
                u = z["uiTokenAmount"]
                pruefe(
                    type(u["decimals"]) is int
                    and 0 <= u["decimals"] <= 255
                    and re.fullmatch(r"[0-9]{1,20}", u["amount"]),
                    "Tokenbetrag",
                )
                werte[z["mint"], u["decimals"]] += sign * int(u["amount"])
    return {mint: v for mint, v in werte.items() if v}


def ereignisse(tx):
    msg = tx["transaction"]["message"]
    meta = tx["meta"]
    pruefe(meta["err"] is None and type(tx["blockTime"]) is int, "Fehlgeschlagene oder undatierte Transaktion")
    n = len(msg["accountKeys"])
    pruefe(0 < n <= 256 and len(meta["preBalances"]) == len(meta["postBalances"]) == n, "Kontensalden")
    pruefe(all(type(a) is int and a >= 0 for k in ("preBalances", "postBalances") for a in meta[k]), "SOL-Beträge")
    keys = [k["pubkey"] for k in msg["accountKeys"]]
    pruefe(len(set(keys)) == n and all(len(b58(k)) == 32 for k in keys), "Kontenschlüssel")
    pruefe(msg["accountKeys"][0]["signer"] is True, "Gebührenzahler ohne Signatur")
    seen = set()
    events = []
    for gruppe in meta["innerInstructions"]:
        idx = gruppe["index"]
        pruefe(
            type(idx) is int and idx > max(seen, default=-1) and idx < len(msg["instructions"]),
            "Instruktionsindex",
        )
        seen.add(idx)
        for ix in gruppe["instructions"]:
            if ix.get("programId") != PROG:
                continue
            pruefe(
                msg["instructions"][idx].get("programId") == PROG and ix["stackHeight"] == 2,
                "Fremder Programmaufruf",
            )
            d = b58(ix["data"])
            pruefe(d[:8] == TAG and d[8:16] in TYPEN, "Unbekanntes Programmereignis")
            tag = TYPEN[d[8:16]]
            pruefe(tag != "tausch" or len(d) == 64, "Unbekannte Vorschaltversion")
            events.append((tag, d[16:]))
    # Ein Auftragspaar oder eine Ausführung mit Schluss kann auf mehrere
    # äußere Jupiter-Aufrufe verteilt sein. Andere Kombinationen bleiben offen.
    pruefe(
        tuple(k for k, _ in events)
        in {
            ("auf",),
            ("auf", "auf"),
            ("zu",),
            ("liquidiert",),
            ("mehr", "zu"),
            ("weniger", "zu"),
            ("tausch", "mehr", "zu"),
        },
        "Unbekannte Ereignisfolge",
    )
    yield from events


def lies_belege(iterable):
    belege, auftraege = {}, {}
    for tx in iterable:
        key = tx["transaction"]["signatures"][0]
        pruefe(
            len(b58(key)) == 64 and key not in belege and len(belege) < 15000, "Fehlende oder doppelte RPC-Kennung"
        )
        events = list(ereignisse(tx))
        pruefe(events, "RPC-Beleg ohne unterstütztes Programmereignis")
        belege[key] = tx, events
        for tag, d in events:
            if tag != "auf":
                continue
            pruefe(len(d) in (318, 326, 334), "Unbekannte Auftragsversion")
            ident = d[225:257]
            pruefe(ident not in auftraege, "Mehrfach belegter Auftrag")
            auftraege[ident] = key, d
    return belege, auftraege


def ui(d, p):
    pruefe(0 <= p <= len(d) - 8, "Abgeschnittenes Feld")
    return int.from_bytes(d[p : p + 8], "little")


def wert(d, p):
    return D(ui(d, p)) / MIO


def decode(tag, d):
    """Feste historische Längen. Unbekannte Varianten bleiben offen."""
    if tag == "liquidiert":
        pruefe(len(d) == 290 and d[169] in (0, 1), "Liquidationsversion")
        return {
            "owner": d[178:210],
            "mint": d[129:161],
            "ts": ui(d, 282),
            "fee": wert(d, 266),
            "liq": wert(d, 274),
            "pnl": wert(d, 170) * (1 if d[169] else -1),
            "flow": wert(d, 242),
            "qty": ui(d, 250),
            "size": wert(d, 161),
            "px": wert(d, 258),
            "rest": D(0),
        }
    if tag == "mehr":
        pruefe(len(d) == 341 and d[201:203] == b"\1\0", "Erhöhungsversion")
        return {
            "owner": d[211:243],
            "mint": d[105:137],
            "ts": ui(d, 332),
            "fee": wert(d, 324),
            "liq": D(0),
            "pnl": D(0),
            "flow": wert(d, 283),
            "qty": ui(d, 291),
            "size": wert(d, 275),
            "px": wert(d, 299),
            "rest": wert(d, 97),
        }
    pruefe(tag == "weniger" and len(d) in (327, 335) and d[203] in (0, 1) and d[292] == 1, "Reduktionsversion")
    pruefe(d[201] == 2 and (d[202], len(d)) in ((1, 327), (0, 335)), "Auftragsvariante")
    offset = len(d) - 17
    return {
        "owner": d[212:244],
        "mint": d[105:137],
        "ts": ui(d, offset + 8),
        "fee": wert(d, offset),
        "liq": D(0),
        "pnl": wert(d, 204) * (1 if d[203] else -1),
        "flow": wert(d, 284),
        "qty": ui(d, 293),
        "size": wert(d, 276),
        "px": wert(d, 301),
        "rest": wert(d, 97),
    }


def vergleich(row, t, tag, d, x):
    pruefe(x["ts"] == int(t.timestamp()), "Abweichende Ausführungszeit")
    pruefe({"SOL": SOL, "BTC": BTC}.get(row["Asset"].upper()) == enc(x["mint"]), "Marktidentität")
    pruefe({1: "long", 2: "short"}.get(d[32]) == row["Position"].lower(), "Richtung")
    pruefe(row["Position change"].lower() == ("increase" if tag == "mehr" else "decrease"), "Positionsänderung")
    typ = "liquidation" if tag == "liquidiert" else "market" if d[202] == 0 else "trigger"
    pruefe(row["Order type"].lower() == typ, "Auftragsart")
    pruefe(x["px"] > 0 and x["size"] >= 0, "Ausführungspreis oder Größe")
    werte = [x["size"], x["px"], -x["flow"] if tag == "mehr" else x["flow"], x["pnl"], x["fee"], x["liq"]]
    csvwerte = [dec(row[s], optional=i != 1) for i, s in enumerate(SPALTEN[6:])]
    for i, (a, b) in enumerate(zip(werte, csvwerte, strict=True)):
        grenze = D("0.01") if i == 3 else D("0.005")
        pruefe(a * b >= 0 and abs(a - b) <= grenze, "Abweichung im CSV-Betrag")
    return csvwerte[3] - csvwerte[4] - csvwerte[5]


def instructionen(tx):
    yield from tx["transaction"]["message"]["instructions"]
    for ixset in tx["meta"]["innerInstructions"]:
        yield from ixset["instructions"]


def gegenbeleg(tag, d, x, tx, events, belege, auftraege, genutzt):
    close = [b for label, b in events if label == "zu"]
    pos, owner = enc(d[:32]), enc(x["owner"])
    saldo(tx, pos)
    if tag == "liquidiert":
        pruefe(not close and x["qty"] == x["flow"] == 0, "Liquidation mit gesonderter Rückzahlung")
        return "keine", 0
    req = d[137:169]
    target, mint = enc(req), enc(d[169:201])
    pruefe(req not in genutzt and req in auftraege, "Auftrag fehlt oder wird mehrfach verwendet")
    genutzt.add(req)
    key, b = auftraege[req]
    start, _ = belege[key]
    pruefe(start["blockTime"] == ui(b, len(b) - 9) <= x["ts"], "Auftrag nach Ausführung")
    pruefe(
        (b[:32], b[64:96], b[96], b[97:129], b[257:289]) == (x["owner"], d[:32], d[32], x["mint"], d[169:201]),
        "Gegenbeleg oder Konten abweichend",
    )
    pruefe(
        konto(start, 0) == owner and start["transaction"]["message"]["accountKeys"][0]["signer"] is True,
        "Signierender Auftraggeber",
    )
    pruefe(konto(tx, 0) != owner, "Gesonderte Prüfung des Gebührenzahlers erforderlich")
    pruefe(saldo(start, target) == (0, 3062400) and saldo(tx, target) == (3062400, 0), "Kontoeinlage")
    c = einzeln(close, "Kein eindeutiger Kontoschluss")
    if len(c) == 109:
        pruefe(c[0] == 0, "Unbekanntes Schlusskennzeichen")
    pruefe(len(c) in (104, 109, 110) and c[-104:-8] == req + x["owner"] + d[169:201], "Schlussbeleg")
    pruefe(ui(c, len(c) - 8) == ui(b, 297), "Auftragsbetrag im Schlussbeleg")
    if len(c) > 104:
        pruefe(c[-108:-104] == bytes((1, d[201], d[202], d[32])), "Auftragsart im Kontoschluss")
        if len(c) == 110:
            pruefe(c[:2] == b"\x01\x01", "Positionsschluss")
    closes = []
    for ix in instructionen(tx):
        p = ix.get("parsed")
        if not isinstance(p, dict) or p.get("type") != "closeAccount" or ix.get("programId") != TOKEN:
            continue
        a = p["info"]
        if a["owner"] == target and a["destination"] == owner:
            closes.append(a["account"])
    konto_id = einzeln(closes, "Unklarer Rückweg der Kontoeinlage")
    vorher, nachher = saldo(tx, konto_id)
    pruefe(vorher >= 2039280 and nachher == 0, "Unklarer Saldo des geschlossenen Tokenkontos")
    pruefe(saldo(start, konto_id)[0] == 0 and saldo(start, konto_id)[1] == vorher, "Getrenntes Tokenkonto")

    # Bei der Eröffnung und der Ausführung muss dasselbe Zwischenkonto in
    # gleicher Währung und mit genau der unveränderten Reserve vorliegen.
    def reserve(z, column):
        q = einzeln((a for a in z["meta"][column] if konto(z, a["accountIndex"]) == konto_id), "Tokenreserve")
        pruefe(q["owner"] == target and q["mint"] == mint, "Empfänger der Sicherheit")
        return q["uiTokenAmount"]["amount"], q["uiTokenAmount"]["decimals"]

    am_start = reserve(start, "postTokenBalances")
    pruefe(reserve(tx, "preTokenBalances") == am_start, "Reserve geändert")
    pruefe(am_start[0] == str(0 if tag == "weniger" else ui(b, 297)), "Höhe der Reserve")
    if mint == SOL:
        pruefe(am_start[1] == 9 and vorher == 2039280 + int(am_start[0]), "Deckung der SOL-Reserve")
    else:
        pruefe(vorher == 2039280, "Hinterlegte Kontoeinlage")
    anfang, ende = saldo(tx, owner)
    aus = tag == "weniger"
    sol_aus = x["qty"] if aus and mint == SOL else 0
    pruefe(ende - anfang == 3062400 + 2039280 + sol_aus, "Nettorückzahlung in SOL")
    td = token_delta(tx, owner)
    if aus:
        pruefe(x["qty"] > 0 and x["flow"] > 0, "Kein positiver Auszahlungsbetrag")
        if mint == SOL:
            pruefe(not td, "Weitere Token, SOL-Auszahlung")
            return "sol", x["qty"]
        pruefe(
            len(td) == 1 and all(m == mint and n == x["qty"] for (m, _), n in td.items()),
            "Auszahlungsbetrag oder Token abweichend",
        )
        return "token", 0
    pruefe(not td, "Weiterer Zugang bei Positionserhöhung")
    eingang = ui(b, 297)
    pruefe(eingang > 0 and eingang == ui(d, 203), "Einlage im Programmbeleg")
    transfers = []
    for ix in instructionen(start):
        p = ix.get("parsed")
        if (
            ix.get("programId") == TOKEN
            and isinstance(p, dict)
            and p.get("type") in ("transfer", "transferChecked")
        ):
            info = p["info"]
            if info["destination"] == konto_id:
                transfers.append(info)
    zufluss = einzeln(transfers, "SPL-Zufluss zur Sicherheit")
    anzahl = zufluss["amount"] if "amount" in zufluss else zufluss["tokenAmount"]["amount"]
    pruefe(
        zufluss["authority"] == owner and zufluss.get("mint", mint) == mint and str(eingang) == anzahl,
        "Einlage stimmt nicht mit SPL-Transfer überein",
    )
    if mint == SOL:
        zwischen = zufluss["source"]
        pruefe(zwischen not in (konto_id, target, owner), "Fehlendes Zwischenkonto")
        schritte = []
        for ix in instructionen(start):
            p = ix.get("parsed")
            if not isinstance(p, dict):
                continue
            a = p.get("info", {})
            if ix.get("programId") == SYSTEM and p.get("type") == "transfer" and a.get("destination") == zwischen:
                pruefe(a["source"] == owner and a["lamports"] == eingang, "Finanzierung des Zwischenkontos")
                schritte.append("Einzahlung")
            if ix.get("programId") == TOKEN and a.get("account") == zwischen:
                if p.get("type") == "syncNative":
                    schritte.append("WSOL")
                if p.get("type") == "closeAccount":
                    pruefe(a["destination"] == owner and a["owner"] == owner, "Fremder SOL-Rückweg")
                    schritte.append("Schluss")
        pruefe(
            Counter(schritte) == Counter(["Einzahlung", "WSOL", "Schluss"]) and saldo(start, zwischen)[1] == 0,
            "SOL-Weiterleitung unvollständig",
        )
    else:
        eingangstoken = token_delta(start, owner)
        pruefe(
            len(eingangstoken) == 1 and all(m == mint and n == -eingang for (m, _), n in eingangstoken.items()),
            "Einzahlung in Token",
        )
    return "einzahlung", 0


def summiere(faelle, zeilen=False):
    pos = {}
    summen = Counter()
    details = []
    gruppen = Counter()
    offene = set()
    for f in sorted(faelle, key=lambda a: (a["ts"], a["nr"])):
        key, tag, x = f["key"], f["tag"], f["werte"]
        pruefe((key, f["ts"]) not in offene, "Zeitgleiche Positionsereignisse ohne belegte Reihenfolge")
        offene.add((key, f["ts"]))
        size, bestand = pos.get(key, (D(0), D(0)))
        if size == 0:
            pruefe(tag == "mehr" and x["size"] > 0 and bestand == 0, "Kein belegter Positionsanfang")
            gruppen["eroeffnet"] += 1
        size += x["size"] if tag == "mehr" else -x["size"]
        netto = x["pnl"] - x["fee"] - x["liq"]
        fluss = -x["flow"] if tag == "mehr" else x["flow"]
        bestand += netto - fluss
        pruefe(size == x["rest"] and size >= 0 and bestand >= 0, "Verlauf von Sicherheit oder Positionsgröße")
        pos[key] = size, bestand
        if size == 0:
            pruefe(bestand == 0, "Ungeklärter Rest am Positionsende")
            gruppen["geschlossen"] += 1
        gruppen[tag] += 1
        gruppen[f["art"]] += 1
        rate, von = f["fx"]
        gruppen["fx_quelltag" if von == f["datum"] else "fx_vortag"] += 1
        gruppen["fx_max_alter_tage"] = max(gruppen["fx_max_alter_tage"], (f["datum"] - von).days)
        summen["einzahlungen_usd" if fluss < 0 else "auszahlungen_usd"] += abs(fluss)
        summen["auszahlung_sol"] += D(f["lamports"]) / 10**9
        for k, v in [
            ("pnl", x["pnl"]),
            ("handelsgebuehr", x["fee"]),
            ("liquidationsgebuehr", x["liq"]),
            ("netto", netto),
            ("csv_netto", f["csv"]),
            ("zahlungsfluss", fluss),
        ]:
            summen[k + "_usd"] += v
            summen[k + "_eur"] += v * rate
        if zeilen:
            details.append(
                {
                    "csv_zeile": f["nr"],
                    "ausfuehrung_sha256": f["execution"],
                    "auftrag_sha256": f["order"],
                    "utc": datetime.fromtimestamp(f["ts"], UTC).isoformat(),
                    "vorgang": tag,
                    "markt": f["asset"],
                    "sicherheit_usd": fluss,
                    "pnl_usd": x["pnl"],
                    "gebuehr_usd": x["fee"],
                    "liquidation_usd": x["liq"],
                    "netto_usd": netto,
                    "fx_quelle": von,
                    "usd_eur": rate,
                    "netto_eur": netto * rate,
                    "csv_netto_eur": f["csv"] * rate,
                }
            )
    pruefe(pos and all(size == bestand == 0 for size, bestand in pos.values()), "Unvollständige Position")
    pruefe(summen["netto_usd"] == summen["zahlungsfluss_usd"], "Gesamtabgleich")
    result = {
        "ereignisse": len(faelle),
        "positionskonten": len(pos),
        "pruefzahlen": dict(gruppen),
        "betraege": {k: format(v, "f") for k, v in summen.items()},
    }
    if zeilen:
        result["zeilen"] = details
    return result


def zusatzschluesse(belege, auftraege, genutzt):
    """Nur gemeinsam erteilte, separat geschlossene Nullaufträge belegen."""
    schluesse = {}
    for key, (tx, events) in belege.items():
        if len(events) == 1 and events[0][0] == "zu":
            c = events[0][1]
            pruefe(len(c) == 110 and c[6:38] not in schluesse, "Unklarer Zusatzschluss")
            schluesse[c[6:38]] = (key, tx, c)
    pruefe(set(auftraege) - genutzt == set(schluesse), "Auftrag ohne passende Ausführung oder Zusatzschluss")
    for req, (_, tx, c) in schluesse.items():
        k, d = auftraege[req]
        start, events = belege[k]
        other = einzeln(
            (b for typ, b in events if typ == "auf" and b[225:257] in genutzt),
            "Zusatzauftrag ohne ausgeführten Partner",
        )
        pruefe(
            len(d) == len(other) == 318
            and d[:129] == other[:129]
            and d[257:289] == other[257:289]
            and ui(d, 289) == ui(d, 297) == ui(other, 297) == 0
            and ui(d, 309) == start["blockTime"] <= tx["blockTime"],
            "Abweichender Zusatzauftrag",
        )
        pruefe(
            c == bytes((1, 1, 0, 2, 1, d[96])) + req + d[:32] + d[257:289] + bytes(8)
            and saldo(start, enc(req)) == (0, 3062400)
            and saldo(tx, enc(req)) == (3062400, 0),
            "Zusatzschluss ohne passende Konten",
        )
    return {k for k, _, _ in schluesse.values()}


def pruefung(rows, belege, auftraege, fx, zeilen=False):
    genutzt, faelle, inhaber, positionen = set(), [], set(), {}
    for key, (nr, row, t) in rows.items():
        try:
            pruefe(key in belege, "Ausführungsbeleg fehlt")
            tx, events = belege[key]
            tag, d = einzeln(
                ((a, b) for a, b in events if a in ("mehr", "weniger", "liquidiert")), "Ausführung nicht eindeutig"
            )
            x = decode(tag, d)
            pruefe(x["ts"] == tx["blockTime"], "Transaktionszeit")
            req = None if tag == "liquidiert" else d[137:169]
            pruefe(not any(label == "auf" for label, _ in events), "Auftrag und Ausführung nicht getrennt")
            inhaber.add(x["owner"])
            asset = x["mint"], d[32]
            pruefe(positionen.setdefault(d[:32], asset) == asset, "Positionskonto mit wechselndem Markt")
            net = vergleich(row, t, tag, d, x)
            art, lamports = gegenbeleg(tag, d, x, tx, events, belege, auftraege, genutzt)
            order = auftraege[req][0] if req is not None else None
            faelle.append(
                {
                    "key": d[:32],
                    "execution": sha256(key.encode("ascii")).hexdigest(),
                    "order": sha256(order.encode("ascii")).hexdigest() if order else None,
                    "ts": x["ts"],
                    "nr": nr,
                    "datum": t.date(),
                    "asset": row["Asset"].upper(),
                    "tag": tag,
                    "werte": x,
                    "art": art,
                    "lamports": lamports,
                    "fx": fx[t.date()],
                    "csv": net,
                }
            )
        except Abweichung as exc:
            raise Abweichung("CSV-Zeile " + str(nr) + " · " + str(exc)) from exc
    pruefe(len(inhaber) == 1, "Mehrere Inhaber")
    extra = zusatzschluesse(belege, auftraege, genutzt)
    pruefe(set(belege) == set(rows) | extra | {k for k, _ in auftraege.values()}, "Überzähliger Beleg")
    pruefe(
        {
            key
            for key, (_, events) in belege.items()
            if any(tag in ("mehr", "weniger", "liquidiert") for tag, _ in events)
        }
        == set(rows),
        "Weitere Ausführungen außerhalb der CSV",
    )
    result = summiere(faelle, zeilen)
    result["pruefzahlen"]["zusatzschluesse"] = len(extra)
    return result


_LIMITS = {"csv": 4_000_000, "rpc": 150_000_000, "fx": 2_000_000}


def audit_jupiter_perps(csv_data: bytes, rpc_data: bytes, fx_data: bytes, *, include_rows: bool = False) -> dict:
    """Nur bei vollständiger Übereinstimmung einen JSON-fähigen Bericht liefern."""
    sources = {"csv": csv_data, "rpc": rpc_data, "fx": fx_data}
    for key, data in sources.items():
        pruefe(isinstance(data, bytes) and 0 < len(data) <= _LIMITS[key], "Dateigröße " + key)
    try:
        with localcontext() as ctx:
            ctx.prec = 60
            rows = lese_csv(StringIO(csv_data.decode("utf-8-sig"), newline=""))
            rates = fx_kurse(fx_data, {t.date() for _, _, t in rows.values()})
            data, orders = lies_belege(json_zeilen(StringIO(rpc_data.decode("utf-8-sig"))))
            result = pruefung(rows, data, orders, rates, include_rows)
            result.update(
                pruefverfahren="jupiter_perps_rpc_v1",
                fx_regel=FX_POLICY_ID,
                dateien_sha256={k: sha256(v).hexdigest() for k, v in sources.items()},
                rpc_belege=len(data),
                steuerliche_einordnung="offen",
                buchungen=0,
            )
            for row in result.get("zeilen", []):
                for name, value in row.items():
                    if isinstance(value, D):
                        row[name] = format(value, "f")
                    elif isinstance(value, date):
                        row[name] = value.isoformat()
            return result
    except Abweichung:
        raise
    except (
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        IndexError,
        csv.Error,
        OSError,
        ArithmeticError,
        StopIteration,
        RecursionError,
    ):
        raise Abweichung("Ungültige Eingabestruktur oder ungültiger Betrag") from None


def _read(path: Path, key: str) -> bytes:
    pruefe(not path.is_symlink() and path.is_file(), "Reguläre lokale Datei erforderlich")
    with path.open("rb") as stream:
        return stream.read(_LIMITS[key] + 1)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Jupiter-Perpetuals ohne Buchung und ohne Netzwerk prüfen")
    parser.add_argument("--csv", type=Path, required=True, help="Jupiter-Export")
    parser.add_argument("--rpc", type=Path, required=True, help="Archivierte Solana-Belege in JSONL")
    parser.add_argument("--fx", type=Path, required=True, help="USD/EUR-Originalantwort im Frankfurter-v1-Format")
    parser.add_argument("--zeilen", action="store_true", help="Auch Einzelwerte und Belegzuordnung ausgeben")
    args = parser.parse_args(argv)
    try:
        result = audit_jupiter_perps(
            _read(args.csv, "csv"), _read(args.rpc, "rpc"), _read(args.fx, "fx"), include_rows=args.zeilen
        )
    except Abweichung as exc:
        print("Keine vollständige Abstimmung. " + str(exc), file=sys.stderr)
        return 2
    except OSError:
        print("Eingabedatei nicht lesbar.", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
