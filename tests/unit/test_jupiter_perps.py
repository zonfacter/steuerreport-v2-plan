"""Synthetische Solana-RPC-Belege, keine Netzabfragen oder realen Konten."""

import json
from copy import deepcopy
from datetime import UTC, datetime
from decimal import Decimal
from hashlib import sha256

import pytest

from steuerreport_v2.domain.jupiter_perps import (
    BTC,
    PROG,
    SOL,
    SPALTEN,
    SYSTEM,
    TAG,
    TOKEN,
    TYPEN,
    Abweichung,
    audit_jupiter_perps,
    b58,
    einzeln,
    enc,
    main,
    zeit,
)

FX = b'{"amount":1,"base":"USD","rates":{"2024-05-03":{"EUR":0.9}}}'


def sample():
    base = int(datetime(2024, 5, 5, 12, 0, 0, tzinfo=UTC).timestamp())

    def fake(i):
        return bytes([i]) * 32

    owner, pos, wo, markt, keeper = fake(1), fake(2), enc(fake(1)), b58(SOL), enc(fake(4))

    def ix(k, b):
        tag = einzeln((u for u, t in TYPEN.items() if t == k), "Testtyp")
        return {"programId": PROG, "stackHeight": 2, "data": enc(TAG + tag + b)}

    def trans(ts, sid, keys, anfang, ende, ixs):
        return {
            "blockTime": ts,
            "transaction": {
                "signatures": [enc(bytes([sid]) * 64)],
                "message": {
                    "accountKeys": [{"pubkey": k, "signer": i == 0} for i, k in enumerate(keys)],
                    "instructions": [{"programId": PROG}],
                },
            },
            "meta": {
                "err": None,
                "preBalances": anfang,
                "postBalances": ende,
                "preTokenBalances": [],
                "postTokenBalances": [],
                "innerInstructions": [{"index": 0, "instructions": ixs}],
            },
        }

    daten, csvtext = [], [",".join(SPALTEN)]
    for j in (0, 1):
        an, ts, req, ata = base + j * 600, base + j * 600 + 2, fake(6 + j), enc(fake(8 + j))
        a = bytearray(326)
        a[:32], a[64:96], a[96], a[97:129], a[225:257], a[257:289] = owner, pos, 1, markt, req, markt

        def put(b, i, v):
            b[i : i + 8] = v.to_bytes(8, "little")

        put(a, 317, an)
        put(a, 289, 1000000000)
        put(a, 297, 0 if j else 1000000000)
        pre = 2039280 + (0 if j else 1000000000)
        auf = [ix("auf", a)]
        temp = enc(fake(40))
        if not j:
            auf.extend(
                [
                    {
                        "programId": SYSTEM,
                        "parsed": {
                            "type": "transfer",
                            "info": {"source": wo, "lamports": 1000000000, "destination": temp},
                        },
                    },
                    {"programId": TOKEN, "parsed": {"type": "syncNative", "info": {"account": temp}}},
                    {
                        "programId": TOKEN,
                        "parsed": {
                            "type": "transfer",
                            "info": {"source": temp, "authority": wo, "amount": "1000000000", "destination": ata},
                        },
                    },
                    {
                        "programId": TOKEN,
                        "parsed": {
                            "type": "closeAccount",
                            "info": {"account": temp, "owner": wo, "destination": wo},
                        },
                    },
                ]
            )
        eroeffnung = trans(
            an,
            20 + j,
            [wo, enc(req), ata, temp],
            [3000000000, 0, 0, 0],
            [3000000000 - 3062400 - pre - 5000, 3062400, pre, 0],
            auf,
        )
        reserve = {"owner": enc(req), "mint": SOL, "uiTokenAmount": {"amount": str(pre - 2039280), "decimals": 9}}
        eroeffnung["meta"]["postTokenBalances"] = [dict(reserve, accountIndex=2)]
        daten.append(eroeffnung)
        c = bytearray(104)
        c[:32], c[32:64], c[64:96] = req, owner, markt
        put(c, 96, 0 if j else 1000000000)
        d = bytearray(335 if j else 341)
        d[:32], d[32], d[105:137], d[137:169], d[169:201], d[201] = pos, 1, markt, req, markt, j + 1
        put(d, 97, 0 if j else 1000000000)
        o = 212 if j else 211
        d[o : o + 32] = owner
        if j:
            d[203] = d[292] = 1
            put(d, 204, 4000000)
        else:
            put(d, 203, 1000000000)
        for of, v in [
            (276 if j else 275, 1000000000),
            (284 if j else 283, (100 + 2 * j) * 1000000),
            (293 if j else 291, 1000000000),
            (301 if j else 299, (100 + 2 * j) * 1000000),
            (318 if j else 324, 1000000),
            (326 if j else 332, ts),
        ]:
            put(d, of, v)
        zu = [
            ix("weniger" if j else "mehr", d),
            ix("zu", c),
            {
                "programId": TOKEN,
                "parsed": {"type": "closeAccount", "info": {"owner": enc(req), "destination": wo, "account": ata}},
            },
        ]
        tx = trans(
            ts,
            30 + j,
            [keeper, wo, enc(req), ata, enc(pos)],
            [50, 0, 3062400, pre, 10],
            [45, 5101680 + j * 1000000000, 0, 0, 10],
            zu,
        )
        tx["meta"]["preTokenBalances"] = [dict(reserve, accountIndex=3)]
        daten.append(tx)
        csvtext.append(
            ",".join(
                [
                    tx["transaction"]["signatures"][0],
                    "Sun May 05 2024 " + datetime.fromtimestamp(ts, UTC).strftime("%H:%M:%S GMT%z"),
                    "SOL",
                    "Long",
                    "Decrease" if j else "Increase",
                    "Market",
                    "1000",
                    str(100 + 2 * j),
                    "102" if j else "-100",
                    "4" if j else "0",
                    "1",
                    "0",
                ]
            )
        )
    text = "\n".join(csvtext)
    return text, daten


def rpc(data):
    return ("\n".join(json.dumps({"result": row}) for row in data)).encode()


@pytest.mark.parametrize("payout", [0, 1])
def test_liquidation_without_order_requires_zero_refund(payout):
    text, data = sample()
    text = text.replace("Market,1000,102,102,4,1,0", "Liquidation,1000,102,0,-97,1,1")
    tx = data[-1]
    d = bytearray(290)
    d[:32], d[32], d[129:161], d[178:210] = bytes([2]) * 32, 1, b58(SOL), bytes([1]) * 32
    for offset, amount in [
        (161, 1000_000_000),
        (170, 97_000_000),
        (250, payout),
        (258, 102_000_000),
        (266, 1_000_000),
        (274, 1_000_000),
        (282, tx["blockTime"]),
    ]:
        d[offset : offset + 8] = amount.to_bytes(8, "little")
    tag = next(t for t, v in TYPEN.items() if v == "liquidiert")
    tx["meta"].update(preTokenBalances=[], preBalances=[50, 0, 10], postBalances=[45, 0, 10])
    keys = tx["transaction"]["message"]["accountKeys"]
    keys[2:] = [keys[-1]]
    tx["meta"]["innerInstructions"][0]["instructions"] = [
        {"programId": PROG, "stackHeight": 2, "data": enc(TAG + tag + d)}
    ]
    raw = rpc([*data[:2], tx])
    if payout:
        with pytest.raises(Abweichung, match="Liquidation"):
            audit_jupiter_perps(text.encode(), raw, FX)
    else:
        report = audit_jupiter_perps(text.encode(), raw, FX, include_rows=True)
        assert Decimal(report["betraege"]["netto_usd"]) == -100
        assert Decimal(report["betraege"]["netto_eur"]) == -90
        assert report["zeilen"][-1]["auftrag_sha256"] is None


def test_perps_complete_cycle_and_file_fingerprints():
    text, data = sample()
    raw = rpc(data)
    report = audit_jupiter_perps(text.encode(), raw, FX, include_rows=True)
    assert report["ereignisse"] == 2 and report["rpc_belege"] == 4
    assert report["pruefzahlen"]["geschlossen"] == 1
    assert report["pruefzahlen"]["fx_max_alter_tage"] == 2
    assert report["dateien_sha256"] == {
        "csv": sha256(text.encode()).hexdigest(),
        "rpc": sha256(raw).hexdigest(),
        "fx": sha256(FX).hexdigest(),
    }
    assert report["buchungen"] == 0 and report["steuerliche_einordnung"] == "offen"
    sums = report["betraege"]
    assert Decimal(sums["netto_eur"]) == Decimal("1.8")
    assert Decimal(sums["pnl_usd"]) == 4
    assert Decimal(sums["handelsgebuehr_usd"]) == 2
    assert Decimal(sums["netto_usd"]) == Decimal(sums["zahlungsfluss_usd"]) == 2
    assert Decimal(sums["einzahlungen_usd"]) == 100
    assert Decimal(sums["auszahlungen_usd"]) == 102
    assert [r["csv_zeile"] for r in report["zeilen"]] == [2, 3]
    assert report["zeilen"][0]["fx_quelle"] == "2024-05-03"
    for i, row in enumerate(report["zeilen"]):
        for j, k in enumerate(("auftrag_sha256", "ausfuehrung_sha256")):
            key = data[i * 2 + j]["transaction"]["signatures"][0]
            assert row[k] == sha256(key.encode()).hexdigest()
            assert key not in json.dumps(report)
    shuffled = audit_jupiter_perps(text.encode(), rpc(data[::-1]), FX, include_rows=True)
    assert shuffled["zeilen"] == report["zeilen"] and shuffled["betraege"] == sums


def test_perps_rejects_bad_receipts_and_unsettled_sequences():
    text, daten = sample()

    def anders(teil, schluessel, wert):
        b = deepcopy(daten)
        e = b[teil]
        for k in schluessel[:-1]:
            e = e[k]
        e[schluessel[-1]] = wert
        return b

    def aendere(teil, offset):
        z = deepcopy(daten)
        e = z[teil]["meta"]["innerInstructions"][0]["instructions"][0]
        u = bytearray(b58(e["data"]))
        u[offset + 16] ^= 1
        e["data"] = enc(u)
        return z

    for dirty in (
        daten[:-1],
        daten[1:],
        daten + daten[:1],
        anders(1, ["meta", "err"], "Fehler"),
        anders(0, ["transaction", "message", "accountKeys", 0, "signer"], False),
        anders(3, ["meta", "postBalances", 1], 5101680),
        anders(3, ["transaction", "message", "instructions", 0, "programId"], SYSTEM),
        anders(3, ["meta", "innerInstructions", 0, "instructions", 0, "stackHeight"], 3),
        anders(0, ["blockTime"], 1714914000),
        anders(0, ["meta", "postTokenBalances", 0, "uiTokenAmount", "amount"], "1"),
        anders(0, ["meta", "postTokenBalances", 0, "accountIndex"], -2),
        anders(0, ["meta", "innerInstructions", 0, "instructions", 1, "parsed", "info", "lamports"], 50000),
        anders(
            0,
            ["meta", "innerInstructions", 0, "instructions", 3, "parsed", "info", "authority"],
            enc(bytes([55]) * 32),
        ),
        anders(
            0,
            ["meta", "innerInstructions", 0, "instructions", 4, "parsed", "info", "destination"],
            enc(bytes([51]) * 32),
        ),
        anders(1, ["meta", "preTokenBalances", 0, "mint"], BTC),
        aendere(1, 324),
        aendere(3, 212),
        aendere(2, 225),
        aendere(3, 204),
        aendere(3, 97),
    ):
        with pytest.raises(Abweichung):
            audit_jupiter_perps(text.encode(), rpc(dirty), FX)
    first = "\n".join(text.splitlines()[:2])
    with pytest.raises(Abweichung, match="Unvollständige Position"):
        audit_jupiter_perps(first.encode(), rpc(daten[:2]), FX)
    with pytest.raises(Abweichung):
        audit_jupiter_perps(first.encode(), rpc(daten), FX)


@pytest.mark.parametrize(
    "bad",
    [
        FX.replace(b"05-03", b"05-06"),
        FX.replace(b"05-03", b"04-27"),
        FX.replace(b"USD", b"EUR"),
        FX.replace(b"0.9", b"NaN"),
        FX.replace(b"0.9", b"-1"),
        FX.replace(b"0.9", b"true"),
        FX.replace(b"0.9", b'0.9,"EUR":0.8'),
        FX.replace(b"0.9", b'"0.9"'),
        FX.replace(b"0.9", b"1e-200"),
        FX.replace(b'"rates"', b'"start_date":"2024-05-04","end_date":"2024-05-05","rates"'),
    ],
)
def test_perps_rejects_missing_stale_or_invalid_fx(bad):
    text, data = sample()
    with pytest.raises(Abweichung):
        audit_jupiter_perps(text.encode(), rpc(data), bad)


def test_perps_rejects_mismatches_and_unknown_numbers():
    text, data = sample()
    for dirty in (
        text.replace("Decrease", "Increase"),
        text.replace("102,102,4", "102,102,-4"),
        text + "\n" + text.splitlines()[-1],
        text.replace("1000", "NaN"),
        text.replace("SOL", "BTC"),
        text.replace("Long", "Short"),
        text.replace("Sun", "Thu"),
        text.replace("GMT+0000", "GMT+0100"),
    ):
        assert dirty != text
        with pytest.raises(Abweichung):
            audit_jupiter_perps(dirty.encode(), rpc(data), FX)
    with pytest.raises(Abweichung):
        audit_jupiter_perps(text.encode(), b'{"result":1,"result":2}', FX)


def test_perps_utc_offset_and_other_year():
    assert zeit("Thu Jan 01 2026 00:20:00 GMT+0100 (CET)") == datetime(2025, 12, 31, 23, 20, tzinfo=UTC)
    text, data = sample()
    localized = text.replace("12:", "14:", 2).replace("GMT+0000", "GMT+0200")
    expected = audit_jupiter_perps(text.encode(), rpc(data), FX)
    assert audit_jupiter_perps(localized.encode(), rpc(data), FX)["betraege"] == expected["betraege"]


def test_perps_cli_is_read_only_and_fails_without_partial_totals(tmp_path, capsys):
    text, data = sample()
    inputs = {"csv": text.encode(), "rpc": rpc(data), "fx": FX}
    args = []
    for k, b in inputs.items():
        p = tmp_path / k
        p.write_bytes(b)
        args.extend(["--" + k, str(p)])
    assert main(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert "zeilen" not in report and report["ereignisse"] == 2
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == inputs
    (tmp_path / "fx").write_bytes(b"{}")
    assert main(args) == 2
    failure = capsys.readouterr()
    assert not failure.out and "Keine vollständige" in failure.err and str(tmp_path) not in failure.err


def test_jupiter_getrennte_aufrufe_und_verschachtelte_fremdprogramme():
    text, data = sample()
    tx = data[1]
    msg = tx["transaction"]["message"]
    msg["instructions"].append({"programId": PROG})
    groups = tx["meta"]["innerInstructions"]
    ix = groups[0]["instructions"]
    groups.append({"index": 1, "instructions": ix[1:]})
    groups[0]["instructions"] = ix[:1]
    assert audit_jupiter_perps(text.encode(), rpc(data), FX)["ereignisse"] == 2
    groups.reverse()
    with pytest.raises(Abweichung, match="Instruktionsindex"):
        audit_jupiter_perps(text.encode(), rpc(data), FX)
    groups.reverse()
    msg["instructions"][1]["programId"] = SYSTEM
    with pytest.raises(Abweichung, match="Fremder Programmaufruf"):
        audit_jupiter_perps(text.encode(), rpc(data), FX)
    msg["instructions"][1]["programId"] = PROG
    groups[1]["instructions"].append(ix[0])
    with pytest.raises(Abweichung, match="Unbekannte Ereignisfolge"):
        audit_jupiter_perps(text.encode(), rpc(data), FX)


def test_zusatzauftrag_erfordert_separaten_passenden_schluss():
    text, data = sample()
    tx = data[2]
    req = bytes([12]) * 32
    msg = tx["transaction"]["message"]
    msg["instructions"].append({"programId": PROG})
    msg["accountKeys"].append({"pubkey": enc(req), "signer": False})
    meta = tx["meta"]
    meta["preBalances"].append(0)
    meta["postBalances"].append(3062400)
    meta["postBalances"][0] -= 3062400
    ix = meta["innerInstructions"][0]["instructions"][0]
    d = bytearray(b58(ix["data"])[: 16 + 318])
    d[16 + 309 : 16 + 317] = tx["blockTime"].to_bytes(8, "little")
    ix["data"] = enc(d)
    d[16 + 225 : 16 + 257] = req
    d[16 + 289 : 16 + 297] = bytes(8)
    meta["innerInstructions"].append({"index": 1, "instructions": [{**ix, "data": enc(d)}]})
    with pytest.raises(Abweichung, match="Zusatzschluss"):
        audit_jupiter_perps(text.encode(), rpc(data), FX)
    close = deepcopy(data[3])
    close["transaction"]["signatures"] = [enc(bytes([42]) * 64)]
    close["transaction"]["message"]["accountKeys"][2]["pubkey"] = enc(req)
    c = close["meta"]["innerInstructions"][0]["instructions"][1]
    payload = b58(c["data"])[:16] + bytes((1, 1, 0, 2, 1, 1)) + req + bytes([1]) * 32 + b58(SOL) + bytes(8)
    c["data"] = enc(payload)
    close["meta"]["innerInstructions"][0]["instructions"] = [c]
    data.append(close)
    report = audit_jupiter_perps(text.encode(), rpc(data), FX)
    assert report["pruefzahlen"]["zusatzschluesse"] == 1
    assert report["ereignisse"] == 2
    c["data"] = enc(payload[:-1] + bytes([1]))
    with pytest.raises(Abweichung, match="Zusatzschluss"):
        audit_jupiter_perps(text.encode(), rpc(data), FX)
