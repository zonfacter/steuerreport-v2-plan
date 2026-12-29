"""Lokale Crypto.com-Detailbelege, Blockchain-Auszüge und abgeschlossene Marktminuten.

Die Transkription ist eine menschlich prüfbare Eingabe. Ein Bild-Hash bindet die
Datei, er ersetzt weder das Lesen des Betrags noch eine Signatur des Anbieters.
"""

from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
import hashlib
import io
import json
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from steuerreport_v2.contracts.prices import PricePoint
from steuerreport_v2.contracts.tax_valuation import TaxPriceOrigin


SOURCE = "crypto_com_receipts"
FORMAT = "crypto-com-erc20-btc-v1"
# Netzwerk, Altvertrag und Präzision sind Teil der Identität, der Ticker allein genügt nicht.
ERC20 = {"MXC": ("0x5ca381bbfb58f0092df149bd3d243b08b9a8386e", 18)}
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
SHA = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Amount = Annotated[Decimal, Field(gt=0, max_digits=36, decimal_places=18, allow_inf_nan=False)]


def require(condition: object, reason: str) -> None:
    if not condition:
        raise ValueError(f"Crypto.com: {reason}")


def digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def utc(at: datetime) -> datetime:
    return at.replace(tzinfo=timezone.utc) if at.tzinfo is None else at.astimezone(timezone.utc)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Receipt(_Strict):
    format: Literal["crypto-com-erc20-btc-v1"]
    account: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,48}$")
    token: str = Field(pattern=r"^[A-Z0-9]{2,12}$")
    deposit_at: AwareDatetime
    deposited: Amount
    deposit_from: str = Field(pattern=r"^0x[a-fA-F0-9]{40}$")
    swap_at: AwareDatetime
    spent: Amount
    received_btc: Amount
    withdrawal_at: AwareDatetime
    sent_btc: Amount
    fee_btc: Amount
    total_btc: Amount
    destination: str = Field(pattern=r"^[A-Za-z0-9]{14,90}$")
    deposit_image: SHA
    swap_image: SHA
    withdrawal_image: SHA
    binance_deposit_file: SHA
    binance_statement_file: SHA

    @model_validator(mode="after")
    def check_amounts(self):
        require(self.token in ERC20, "Unbekannter Token-Vertrag.")
        require(self.deposit_at < self.swap_at < self.withdrawal_at, "Unplausible Belegzeiten.")
        require(self.deposited >= self.spent, "Verkauf übersteigt den Zugang.")
        with localcontext() as ctx:
            ctx.prec = 70
            require(self.received_btc == self.total_btc == self.sent_btc + self.fee_btc,
                    "BTC-Gutschrift, Versand, Gebühr und Gesamtbetrag stimmen nicht überein.")
            for n in (self.received_btc, self.sent_btc, self.fee_btc):
                require(n * 10**8 == int(n * 10**8), "Ungültige BTC-Präzision.")
        require(len({self.deposit_image, self.swap_image, self.withdrawal_image}) == 3,
                "Drei verschiedene Detailbelege erforderlich.")
        return self


class Quote(_Strict):
    asset: str
    close_at: AwareDatetime
    close: Amount
    currency: Literal["EUR", "USD"]
    market_sha256: SHA
    usd_per_eur: Amount | None = None
    ecb_sha256: SHA | None = None

    def snapshot(self) -> tuple[PricePoint, TaxPriceOrigin]:
        with localcontext() as ctx:
            ctx.prec = 60
            fx = Decimal(1) / self.usd_per_eur if self.usd_per_eur else None
            value = (self.close * (fx or Decimal(1))).quantize(Decimal("1e-18"))
        require(value > 0, "Kurs außerhalb der Genauigkeit.")
        point = PricePoint(
            price_id="receipt:" + digest(self.model_dump_json().encode()), asset=self.asset,
            price_eur=value, priced_at=self.close_at,
            source=f"crypto.com:exchange:{self.asset}_{self.currency}:1m_close" + (":ecb" if fx else ""),
        )
        return point, TaxPriceOrigin(
            price_observed_at=self.close_at, price_original_currency=self.currency,
            price_original_value=self.close, fx_rate_to_eur=fx,
            fx_source="ECB:EXR.D.USD.EUR.SP00.A" if fx else None, fx_date=self.close_at.date() if fx else None,
            source_sha256=[self.market_sha256] + ([self.ecb_sha256] if self.ecb_sha256 else []),
        )


class ChainProof(_Strict):
    eth_tx: str = Field(pattern=r"^0x[a-f0-9]{64}$")
    eth_at: AwareDatetime
    eth_log_index: int = Field(ge=0)
    eth_sha256: SHA
    btc_tx: SHA
    btc_at: AwareDatetime
    btc_output: int = Field(ge=0)
    btc_sha256: SHA


def one(rows, label: str):
    matches = list(rows)
    require(len(matches) == 1, f"{label} fehlt oder ist nicht eindeutig.")
    return matches[0]


def original(directory: Path, name: str) -> bytes:
    path = directory / name
    require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= 16_000_000,
            f"Originaldatei fehlt oder ist ungültig ({name}).")
    return path.read_bytes()


def read_receipt(directory: Path) -> Receipt:
    receipt = Receipt.model_validate_json(original(directory, "receipt.json"))
    for name in ("deposit", "swap", "withdrawal"):
        data = original(directory, name + ".jpg")
        require(data.startswith(b"\xff\xd8") and digest(data) == getattr(receipt, name + "_image"),
                f"Detailbeleg {name} stimmt nicht überein.")
    return receipt


def read_chains(directory: Path, r: Receipt) -> ChainProof:
    eth = original(directory, "eth.json")
    evidence = json.loads(eth)
    log, block = evidence["log"], evidence["block"]
    contract, precision = ERC20[r.token]
    require(log["address"].lower() == contract and log.get("removed") is False
            and log["blockHash"] == block["hash"] and log["blockNumber"] == block["number"]
            and len(log["topics"]) == 3 and log["topics"][0] == TRANSFER
            and log["topics"][1].lower() == "0x" + "0" * 24 + r.deposit_from[2:].lower(),
            "ERC-20-Transfer passt nicht zum Einzahlungsbeleg.")
    with localcontext() as ctx:
        ctx.prec = 80
        require(int(log["data"], 16) == r.deposited * 10**precision, "ERC-20-Menge weicht ab.")
    btc = original(directory, "tx.json")
    tx = json.loads(btc)
    require(tx["status"]["confirmed"] is True, "BTC-Transaktion ist unbestätigt.")
    index, output = one(((i, out) for i, out in enumerate(tx["vout"])
                         if out.get("scriptpubkey_address") == r.destination), "BTC-Ausgang")
    require(output["value"] == r.sent_btc * 10**8, "BTC-Netto stimmt nicht mit dem Ausgang überein.")
    return ChainProof(
        eth_tx=log["transactionHash"].lower(), eth_log_index=int(log["logIndex"], 16),
        eth_at=datetime.fromtimestamp(int(block["timestamp"], 16), timezone.utc), eth_sha256=digest(eth),
        btc_tx=tx["txid"].lower(), btc_output=index,
        btc_at=datetime.fromtimestamp(tx["status"]["block_time"], timezone.utc), btc_sha256=digest(btc),
    )


def quote(directory: Path, asset: str, at: datetime) -> Quote:
    """Letzte vollständig beendete Minute. Kein Auffüllen mit einer älteren Beobachtung."""
    end = utc(at).replace(second=0, microsecond=0)
    start = end - timedelta(minutes=1)
    currency = "EUR" if asset == "BTC" else "USD"
    instrument = f"{asset}_{currency}"
    data = original(directory, instrument + ".json")
    response = json.loads(data)
    result = response["result"]
    require(response["code"] == 0 and response["method"] == "public/get-candlestick"
            and result["instrument_name"] == instrument and result["interval"] == "1m",
            "Markt, Paar oder Intervall weicht ab.")
    candle = one((row for row in result["data"] if row["t"] == int(start.timestamp()) * 1000), instrument)
    close = Decimal(candle["c"])
    require(Decimal(candle["v"]) > 0 and Decimal(candle["l"]) <= close <= Decimal(candle["h"]),
            "Fehlendes Handelsvolumen oder unplausibler Schlusskurs.")
    rate = fx_sha = None
    if currency == "USD":
        fx = original(directory, "ecb.csv")
        rows = csv.DictReader(io.StringIO(fx.decode("utf-8-sig")))
        row = one((x for x in rows if x["KEY"] == "EXR.D.USD.EUR.SP00.A"
                   and x["TIME_PERIOD"] == end.date().isoformat()), "EZB-Referenzkurs")
        require(row["OBS_STATUS"] == "A" and row["CURRENCY"] == "USD" and row["CURRENCY_DENOM"] == "EUR",
                "EZB-Status oder Richtung weicht ab.")
        rate, fx_sha = Decimal(row["OBS_VALUE"]), digest(fx)
    return Quote(asset=asset, close_at=end, close=close, currency=currency,
                 market_sha256=digest(data), usd_per_eur=rate, ecb_sha256=fx_sha)
