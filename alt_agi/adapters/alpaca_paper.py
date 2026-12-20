"""Read a paper account. Positions, cash, and fills already reported. No orders.

The only host this client calls is the Alpaca paper API. A live host is refused
by the caller before any request. Option fills are kept only when the activity
already names an open or close side; a plain buy or sell on an option is skipped.
"""

from __future__ import annotations

import hashlib
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

import httpx
from pydantic import ValidationError

from alt_agi.contracts.book import BookFill, BookPosition, EquityBook, OptionContract

_OCC = re.compile(r"^([A-Z]{1,6})(\d{6})([CP])(\d{8})$")
_EQUITY_SIDES = frozenset({"buy", "sell", "sell_short", "buy_to_cover"})
_OPTION_SIDES = frozenset({"buy_to_open", "sell_to_close", "sell_to_open", "buy_to_close"})
_PAPER_HOST = "paper-api.alpaca.markets"
_HTTP_OK = 200
_MAX_FILL_ID = 80  # BookFill.fill_id max length; longer broker ids are hashed


class PaperReadError(RuntimeError):
    """The paper account could not be read. No book is stored."""


class BookUnreadable(ValueError):
    """A holding could not be represented without dropping it. No book is stored."""


def paper_host(base_url: str) -> str:
    host = httpx.URL(base_url).host or ""
    return host


def is_paper_host(base_url: str) -> bool:
    return paper_host(base_url) == _PAPER_HOST


def book_from_paper(
    account: dict[str, Any], positions: list[dict[str, Any]], fills: list[dict[str, Any]]
) -> EquityBook:
    """Map a paper account payload into an equity book. Raises BookUnreadable rather than omit a holding."""
    try:
        return EquityBook(
            cash=_decimal(account.get("cash"), "cash"),
            positions=[_position(row) for row in positions if not _flat(row)],
            fills=[fill for row in fills[:100] if (fill := _fill(row)) is not None],
        )
    except ValidationError as exc:
        msg = "the paper book is not a valid equity book"
        raise BookUnreadable(msg) from exc


async def fetch_paper_account(base_url: str, key: str, secret: str) -> tuple[dict[str, Any], list[Any], list[Any]]:
    """GET the account, its positions, and the latest fills. Never places an order."""
    headers = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}
    base = base_url.rstrip("/")
    async with httpx.AsyncClient(timeout=15.0) as client:
        account = await _get(client, f"{base}/v2/account", headers)
        positions = await _get(client, f"{base}/v2/positions", headers)
        fills = await _get(
            client,
            f"{base}/v2/account/activities/FILL",
            headers,
            {"page_size": "100", "direction": "desc"},
        )
    if not isinstance(account, dict) or not isinstance(positions, list) or not isinstance(fills, list):
        msg = "paper account response was not the expected shape"
        raise PaperReadError(msg)
    return account, positions, fills


async def _get(
    client: httpx.AsyncClient, url: str, headers: dict[str, str], params: dict[str, str] | None = None
) -> Any:
    response = await client.get(url, headers=headers, params=params)
    if response.status_code != _HTTP_OK:
        msg = f"paper account read failed ({response.status_code})"
        raise PaperReadError(msg)
    return response.json()


def _position(row: dict[str, Any]) -> BookPosition:
    kind = str(row.get("asset_class") or "us_equity")
    symbol = str(row.get("symbol") or "")
    if kind == "us_option":
        contract = _contract(symbol)
        if contract is None:
            msg = f"option position {symbol} is not a listed contract"
            raise BookUnreadable(msg)
        return _held(contract.underlying, row, contract)
    if kind != "us_equity":
        msg = f"position {symbol} is {kind}, which this book does not store"
        raise BookUnreadable(msg)
    return _held(symbol, row, None)


def _held(symbol: str, row: dict[str, Any], contract: OptionContract | None) -> BookPosition:
    side: Literal["long", "short"] = "short" if str(row.get("side") or "long") == "short" else "long"
    mark = _mark(row.get("current_price"))
    return BookPosition(symbol=symbol, quantity=_qty(row), side=side, contract=contract, mark=mark)


def _fill(row: dict[str, Any]) -> BookFill | None:
    symbol = str(row.get("symbol") or "")
    side = str(row.get("side") or "")
    contract = _contract(symbol)
    if contract is not None:
        if side not in _OPTION_SIDES:
            return None
        held = contract.underlying
    elif side in _EQUITY_SIDES:
        held = symbol
    else:
        return None
    when = row.get("transaction_time")
    if not isinstance(when, str):
        return None
    fill_id = str(row.get("id") or "")
    if len(fill_id) > _MAX_FILL_ID:
        fill_id = hashlib.sha256(fill_id.encode()).hexdigest()[:32]
    if not fill_id:
        return None
    try:
        return BookFill(
            fill_id=fill_id,
            symbol=held,
            side=side,  # type: ignore[arg-type]
            quantity=_decimal(row.get("qty"), "qty"),
            price=_decimal(row.get("price"), "price"),
            filled_at=datetime.fromisoformat(when.replace("Z", "+00:00")),
            contract=contract,
        )
    except (BookUnreadable, ValueError):
        return None


def _contract(symbol: str) -> OptionContract | None:
    matched = _OCC.match(symbol)
    if matched is None:
        return None
    root, yymmdd, right, raw_strike = matched.groups()
    try:
        expiry = date(2000 + int(yymmdd[:2]), int(yymmdd[2:4]), int(yymmdd[4:6]))
    except ValueError as exc:
        msg = f"option {symbol} has no expiry"
        raise BookUnreadable(msg) from exc
    return OptionContract(
        occ_symbol=symbol,
        underlying=root,
        expiry=expiry,
        right="call" if right == "C" else "put",
        strike=Decimal(raw_strike) / Decimal(1000),
    )


def _flat(row: dict[str, Any]) -> bool:
    try:
        return _decimal(row.get("qty"), "qty") == 0
    except BookUnreadable:
        return False


def _qty(row: dict[str, Any]) -> Decimal:
    quantity = _decimal(row.get("qty"), "qty")
    if quantity <= 0:
        msg = "a position needs a positive quantity"
        raise BookUnreadable(msg)
    return quantity


def _mark(value: Any) -> Decimal | None:
    if value in (None, ""):
        return None
    price = _decimal(value, "current_price")
    return price if price > 0 else None


def _decimal(value: Any, label: str) -> Decimal:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        msg = f"{label} is not a number"
        raise BookUnreadable(msg) from exc
    if not number.is_finite():
        msg = f"{label} is not a finite number"
        raise BookUnreadable(msg)
    return number
